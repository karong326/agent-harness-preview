"""组合认证会话服务、受保护 Run API 与可重放 SSE 接口。

应用 lifespan 独占 PostgreSQL、Redis 和 LangGraph checkpointer，并将仓储及认证服务
注入路由。浏览器 JWT 决定会话和 Run 所有权；客户端 user_id 永不作为授权依据。
现有 Harness SQLite 账本继续保存 Run 审计，SSE 断线可按事件 ID 重放。
"""
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import AsyncContextManager

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.responses import FileResponse, JSONResponse
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from fastapi.staticfiles import StaticFiles
from redis.asyncio import from_url

from agent_harness.auth.redis_store import RedisAuthStore
from agent_harness.auth.router import create_auth_router
from agent_harness.auth.service import AuthService, build_smtp_sender
from agent_harness.app.runs import create_run_router
from agent_harness.engine.checkpoints import open_checkpointer
from agent_harness.conversations.repository import ConversationRepository, initialize_conversation_schema
from agent_harness.conversations.router import create_conversation_router
from agent_harness.conversations.capabilities import default_capability_registry
from agent_harness.conversations.context import ConversationContextBuilder
from agent_harness.conversations.chat_research import build_research_responder, create_chat_tools
from agent_harness.conversations.events import ConversationEventBus, RunEventProjector
from agent_harness.conversations.memory import MemoryService
from agent_harness.conversations.routing import RouteClassifier
from agent_harness.conversations.service import (
    ConversationService,
    build_model_route_provider,
    build_model_requirements_provider,
)
from agent_harness.infrastructure.database import Database
from agent_harness.engine.models import create_model,intake_model_config
from agent_harness.research.repository import ResearchRepository
from agent_harness.research.projector import ResearchProjector
from agent_harness.research.router import create_research_router
from agent_harness.engine.runtime import Harness
from agent_harness.infrastructure.config import ServiceSettings
from agent_harness.app.assets import built_web_root, web_build_ready
from agent_harness.infrastructure.tracing import TraceHandle, TraceSettings, open_tracing


@dataclass
class ServiceResources:
    """在应用生命周期内安装到 app.state 的资源。"""

    repository: ConversationRepository
    auth_service: AuthService
    checkpointer: object
    database: Database | None = None
    auth_store: RedisAuthStore | None = None
    conversation_service: ConversationService | None = None
    event_bus: ConversationEventBus | None = None
    research_repository: ResearchRepository | None = None


@asynccontextmanager
async def open_service_resources(settings: ServiceSettings, harness: Harness):
    """打开具体服务依赖，并按资源归属的逆序关闭。"""
    settings.validate_database_target()
    database = Database(settings.postgres_dsn)
    store = None
    try:
        from agent_harness.admin.prompts import PromptStore
        prompt_store = PromptStore(harness.settings.data_dir)
        await initialize_conversation_schema(database, require_dedicated=True)
        redis_client = from_url(settings.redis_url, decode_responses=True)
        store = RedisAuthStore(redis_client)
        await store.ping()
        repository = ConversationRepository(database)
        research_repository = ResearchRepository(database)
        async with open_checkpointer(settings.postgres_dsn) as saver:
            event_bus = ConversationEventBus(repository)
            route_config=intake_model_config(harness.settings.model)
            route_model = create_model(route_config, streaming=False)
            answer_model = create_model(harness.settings.model, streaming=True)
            conversation_service = ConversationService(
                repository=repository,
                harness=harness,
                classifier=RouteClassifier(build_model_route_provider(route_model,timeout_seconds=harness.settings.intake_timeout_seconds, prompt_store=prompt_store)),
                requirements_provider=build_model_requirements_provider(
                    route_model, timeout_seconds=harness.settings.intake_timeout_seconds, prompt_store=prompt_store),
                context_builder=ConversationContextBuilder(repository),
                memory_service=MemoryService(repository),
                capabilities=default_capability_registry(),
                event_bus=event_bus,
                research_projector=ResearchProjector(harness, research_repository),
                projector=RunEventProjector(event_bus, harness.ledger),
                responder=build_research_responder(answer_model, lambda: create_chat_tools(harness.settings), prompt_store=prompt_store),
                checkpointer=saver,
            )
            resources = ServiceResources(
                repository=repository,
                auth_service=AuthService(
                    settings, repository, store, email_sender=build_smtp_sender(settings)
                ),
                checkpointer=saver,
                database=database,
                auth_store=store,
                conversation_service=conversation_service,
                event_bus=event_bus,
                research_repository=research_repository,
            )
            try:
                yield resources
            finally:
                await conversation_service.jobs.close()
    finally:
        if store is not None:
            await store.close()
        await database.close()


def create_app(
    harness: Harness,
    service_settings: ServiceSettings,
    *,
    resource_context: Callable[[], AsyncContextManager[object]] | None = None,
    tracing: TraceHandle | None = None,
):
    """构建带认证的服务；测试可注入隔离的资源上下文。"""
    selected_context = resource_context or (
        lambda: open_service_resources(service_settings, harness)
    )
    owned_tracing = tracing is None
    tracing = tracing or open_tracing(TraceSettings.from_env())
    harness.tracing = tracing

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.readiness = {"status": "starting", "components": {}}
        from agent_harness.materials.service import MaterialService
        app.state.material_service = MaterialService(Path(harness.settings.data_dir) / 'materials')
        app.state.material_service.store.recover()
        async with selected_context() as resources:
            app.state.conversation_repository = resources.repository
            app.state.auth_service = resources.auth_service
            app.state.checkpointer = resources.checkpointer
            app.state.conversation_service = getattr(resources, "conversation_service", None)
            app.state.conversation_event_bus = getattr(resources, "event_bus", None)
            app.state.research_repository = getattr(resources, "research_repository", None)
            app.state.harness = harness
            from agent_harness.admin.prompts import PromptStore
            from agent_harness.admin.users import AdminUsers
            app.state.prompt_store = PromptStore(harness.settings.data_dir)
            app.state.admin_users = AdminUsers(
                resources.repository, harness, resources.checkpointer,
                getattr(resources, "conversation_service", None), app.state.material_service,
            )
            service = getattr(resources, "conversation_service", None)
            if service is not None:
                service.material_service = app.state.material_service
            if service is not None and hasattr(service, "recover_on_startup"):
                await service.recover_on_startup()
            components = {
                "checkpointer": resources.checkpointer is not None,
                "conversation_recovery": True,
                "frontend_build": web_build_ready(built_web_root()),
            }
            if getattr(resources, "database", None) is not None:
                components["postgresql"] = True
            if getattr(resources, "auth_store", None) is not None:
                components["redis"] = True
            app.state.readiness = {
                "status": "ready" if all(components.values()) else "not_ready",
                "components": components,
            }
            try:
                yield
            finally:
                app.state.readiness = {"status": "stopping", "components": components}
                await app.state.material_service.jobs.close()
                tracing.force_flush()
                if owned_tracing:
                    tracing.shutdown()

    app = FastAPI(title="Agent Harness", version="0.2.0", lifespan=lifespan)

    @app.middleware("http")
    async def account_management_boundary(request, call_next):
        """协调账号删除与并发请求，SSE响应建立后释放请求占用。"""
        from agent_harness.auth.service import AuthenticationError
        auth = getattr(request.app.state, "auth_service", None)
        manager = getattr(request.app.state, "admin_users", None)
        authorization = request.headers.get("authorization", "").split()
        if auth is not None and manager is not None and len(authorization) == 2 and authorization[0].lower() == "bearer":
            try:
                identity = auth.decode_token(authorization[1])
            except AuthenticationError:
                identity = None
            if identity is not None and identity.role == "user":
                async with manager.request_guard(identity.id):
                    return await call_next(request)
        return await call_next(request)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        if request.url.path.endswith('/tasks'):
            labels = {'objective': '任务目标', 'outputs': '交付文件', 'inputs': '输入资料',
                      'quality_requirements': '补充约束', 'client_request_id': '提交标识'}
            messages = []
            for error in exc.errors()[:3]:
                if error['type'] == 'value_error':
                    messages.append(error['msg'].removeprefix('Value error, '))
                else:
                    location = error.get('loc', ())
                    label = labels.get(location[1] if len(location) > 1 else '', '任务要求')
                    messages.append(f'{label}不完整或超出允许范围，请检查后重试')
            return JSONResponse({'detail': '；'.join(messages)}, status_code=422)
        return await request_validation_exception_handler(request, exc)
    if tracing.provider is not None:
        def safe_request_span(span, _scope):
            if span is not None and span.is_recording():
                for key in ("http.url", "http.target", "url.full", "http.user_agent", "user_agent.original"):
                    span.set_attribute(key, "[redacted]")

        FastAPIInstrumentor.instrument_app(
            app, tracer_provider=tracing.provider, server_request_hook=safe_request_span,
        )
    app.state.readiness = {"status": "starting", "components": {}}
    web_root = built_web_root().parent
    app.mount("/assets", StaticFiles(directory=built_web_root() / "assets", check_dir=False), name="assets")
    from agent_harness.materials.router import create_material_router
    app.include_router(create_material_router())
    app.include_router(create_auth_router())
    from agent_harness.admin.router import create_admin_router
    app.include_router(create_admin_router())
    app.include_router(create_conversation_router())
    from agent_harness.conversations.memory_router import create_account_memory_router
    app.include_router(create_account_memory_router())
    app.include_router(create_research_router())
    app.include_router(create_run_router(harness))

    @app.get("/", include_in_schema=False)
    def index():
        return vue_page()

    @app.get("/templates/shopping-task.json", include_in_schema=False)
    def shopping_task_template():
        return FileResponse(web_root / "shopping-task.json", media_type="application/json")

    @app.get("/chat", include_in_schema=False)
    @app.get("/login", include_in_schema=False)
    @app.get("/admin", include_in_schema=False)
    def vue_page():
        entry = built_web_root() / "index.html"
        if not web_build_ready(built_web_root()):
            return JSONResponse({"detail": "前端构建不可用"}, status_code=503)
        return FileResponse(entry, headers={"Cache-Control": "no-cache"})

    @app.get("/health")
    def health():
        return {"status": "ok", "component": "harness-api"}

    @app.get("/health/live")
    def liveness():
        return {"status": "alive", "component": "harness-api"}

    @app.get("/health/ready")
    def readiness():
        state = app.state.readiness
        return JSONResponse(state, status_code=200 if state["status"] == "ready" else 503)

    return app
