"""任务生命周期入口：创建、独占执行、恢复、状态查询。

CLI/API 只调用 Harness；每次执行按 run 保存的配置重建 agent 与 graph，再通过
同一 thread_id 恢复 checkpoint。文件锁防止两个进程重复运行同一任务；SQLite
元数据、官方 checkpoint 与 artifacts 分开保存。外部错误留下 failed 状态和证据，
只有显式 resume 才继续，已有终态不可重复提交执行。
"""
from __future__ import annotations

import asyncio
import contextvars
import json
import os
import uuid
import time
from contextlib import contextmanager
from pathlib import Path

from filelock import FileLock
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command
from opentelemetry.trace.status import Status, StatusCode

from agent_harness.engine.agent import build_agent
from agent_harness.tasks.contracts import Settings, Task
from agent_harness.engine.graph import build_graph
from agent_harness.extensions.mcp import load_mcp
from agent_harness.engine.middleware import Budget
from agent_harness.engine.models import create_model
from agent_harness.extensions.plugins import ToolContext, load_plugins
from agent_harness.infrastructure.storage import Ledger, redact
from agent_harness.infrastructure.logger import setup_logger
from agent_harness.extensions.skills import snapshot_skills
from agent_harness.tooling.builtin import build_tools
from agent_harness.infrastructure.tracing import TraceHandle
from agent_harness.artifacts.workspace import Workspace
from agent_harness.engine.control import RunCancelled, check_stop

logger = setup_logger(__name__)


class TokenEvents(BaseCallbackHandler):
    raise_error = True

    def __init__(self, emit, budget):
        self.emit = emit
        self.budget = budget
        self.calls = {}

    def on_chat_model_start(self, serialized, messages, *, run_id, **kwargs):
        self.budget.take("model")
        stage='summarization' if kwargs.get('metadata',{}).get('lc_source')=='summarization' else 'model'
        self.calls[str(run_id)]=(time.monotonic(),stage)
        self.emit("model_start", model_call=str(run_id), messages=sum(len(m) for m in messages),
                  stage=stage,message_chars=sum(len(str(message.content)) for batch in messages for message in batch),
                  node=kwargs.get("metadata", {}).get("langgraph_node"))

    def on_llm_end(self, response, *, run_id, **kwargs):
        started,stage=self.calls.pop(str(run_id),(time.monotonic(),'model'))
        self.emit("model_usage", model_call=str(run_id), usage=response.llm_output,
                  stage=stage,elapsed_seconds=round(time.monotonic()-started,3))

    def on_llm_error(self, error, *, run_id, **kwargs):
        from agent_harness.validation.diagnostics import describe_failure
        started,stage=self.calls.pop(str(run_id),(time.monotonic(),'model'))
        self.emit('model_call_failed',model_call=str(run_id),stage=stage,
                  elapsed_seconds=round(time.monotonic()-started,3),**describe_failure(error))

    def on_llm_new_token(self, token, *, run_id, **kwargs):
        if token:
            self.emit("token", model_call=str(run_id), content=token)


class Harness:
    def __init__(self, settings: Settings, model_factory=None, *, tracing: TraceHandle | None = None):
        self.settings = settings
        self.ledger = Ledger(settings.data_dir, settings.console_events)
        # 测试可注入模型；生产 CLI/API 总是使用真实模型工厂。
        self.model_factory = model_factory
        self.tracing = tracing or TraceHandle()

    def create(self, task: Task) -> str:
        task=Task.model_validate(task.model_dump(by_alias=True))
        from agent_harness.tasks.effective_sources import effective_inputs,effective_source_paths
        current_sources=effective_inputs(task.inputs,task.work_contract)
        for check in task.checks:
            if check.kind == "command" and check.command not in self.settings.commands:
                raise ValueError(f"未知的验证命令：{check.command}")
        run_id = uuid.uuid4().hex
        frozen = self.settings.model_copy(deep=True)
        from agent_harness.admin.prompts import PromptStore
        prompt_snapshot = PromptStore(self.settings.data_dir).snapshot()
        frozen.prompt_version = prompt_snapshot["version"]
        frozen.prompt_snapshot = prompt_snapshot["prompts"]
        from agent_harness.extensions.mcp_management import MCPPreferences
        frozen.mcp_authority=self.settings.mcp
        frozen.mcp=MCPPreferences(self.settings.data_dir,task.user_id).apply(self.settings.mcp)
        if task.rubric and frozen.reviewer is None:
            # 独立调用复核，默认沿用已配置的模型提供方；
            # 将其设置与任务一并冻结，确保恢复时可复现。
            frozen.reviewer = frozen.model.model_copy(update={'temperature':0}, deep=True)
        frozen.skills_dir = str(Path(self.settings.data_dir) / "runs" / run_id / "skills")
        skills = snapshot_skills(Path(self.settings.skills_dir), Path(frozen.skills_dir))
        from agent_harness.extensions.skill_management import personal_library,snapshot_personal_skills
        skills += snapshot_personal_skills(personal_library(self.settings.data_dir,task.user_id),Path(frozen.skills_dir))
        self.ledger.create(run_id, task.model_dump(mode="json", by_alias=True), frozen.model_dump(mode="json"))
        workspace = Workspace(self.ledger.artifact_root(run_id))
        try:
            for check in task.checks:
                if check.path:
                    workspace.path(check.path)
            if sum(len(v.encode()) for v in task.inputs.values()) > 8_000_000:
                raise ValueError('任务输入超过 8 MB')
            for path, content in task.inputs.items():
                workspace.write(path, content)
            for source,path in effective_source_paths(task.work_contract).items():
                if path in task.inputs or path in {c.path for c in task.checks}:
                    raise ValueError('生效来源视图路径与输入或交付物冲突')
                workspace.write(path,current_sources[source])
            if task.work_contract.get('source_updates'):
                self.ledger.emit(run_id,'source_values_updated',updates=task.work_contract['source_updates'],
                                 views=effective_source_paths(task.work_contract))
        except Exception:
            self.ledger.status(run_id, "failed")
            raise
        self.ledger.emit(run_id, "created", objective=task.objective,
                         checks=[c.model_dump(by_alias=True) for c in task.checks], skills=skills,
                         prompt_version=frozen.prompt_version)
        logger.info("任务已创建：run=%s，验收项=%d", run_id, len(task.checks))
        return run_id

    @contextmanager
    def saver(self, settings):
        if settings.checkpoint == "postgres":
            from langgraph.checkpoint.postgres import PostgresSaver
            dsn = os.getenv(settings.postgres_dsn_env)
            if not dsn:
                raise ValueError(f"缺少 {settings.postgres_dsn_env}")
            from agent_harness.engine.checkpoints import psycopg_connection_string
            with PostgresSaver.from_conn_string(psycopg_connection_string(dsn)) as saver:
                saver.setup()
                yield saver
        else:
            with SqliteSaver.from_conn_string(str(Path(settings.data_dir) / "checkpoints.sqlite")) as saver:
                yield saver

    def execute(self, run_id: str, *, resume=False, decision=None):
        with self.ledger.connect() as db:
            attempt = db.execute(
                "SELECT COUNT(*) FROM events WHERE run_id=? AND kind='service'", (run_id,)
            ).fetchone()[0] + 1
        with self.tracing.tracer.start_as_current_span(
            "harness.run.attempt",
            attributes={"harness.run_id": run_id, "harness.attempt": attempt},
            record_exception=False, set_status_on_exception=False,
        ) as span:
            try:
                result = self._execute_impl(run_id, resume=resume, decision=decision)
                span.set_attribute("harness.status", result["status"])
                return result
            except Exception as error:
                span.set_attribute("error.type", type(error).__name__)
                span.set_status(Status(StatusCode.ERROR))
                raise

    def _execute_impl(self, run_id: str, *, resume=False, decision=None):
        record = self.ledger.run(run_id)
        settings = Settings.model_validate(record["config"])
        # Execution policy is frozen, but storage belongs to this controller's
        # current root. A restored run must not reopen its original checkpoint
        # database or recreate locks in the pre-backup machine path.
        settings.data_dir = str(self.ledger.root)
        settings.skills_dir = str(self.ledger.root / "runs" / run_id / "skills")
        lock = FileLock(str(Path(settings.data_dir) / f"{run_id}.lock"), timeout=0)
        with lock:
            record = self.ledger.run(run_id)
            done = self.ledger.latest_event_of_kind(run_id, "done")
            rejected = bool(done and done["data"].get("reason") == "approval_rejected")
            reverify=resume and decision=='reverify' and self.inspect(run_id).get('review_retryable',False)
            if (record["status"] in {"succeeded", "failed_acceptance", "cancelled"} and not reverify) or rejected:
                raise ValueError('任务已处于终态；如需变更契约，请创建新任务')
            approval_rejected = False
            if resume and record['status'] == 'waiting' and decision is not None:
                pending = self.ledger.latest_event_of_kind(run_id, 'interrupt')
                requests = (pending or {}).get('data', {}).get('requests', [])
                choices = decision if isinstance(decision, dict) else {
                    item['id']: decision for item in requests if len(requests) == 1
                }
                if not choices or not set(choices).issubset({item['id'] for item in requests}):
                    raise ValueError('恢复时必须指定当前中断的 ID')
                for item in requests:
                    if item['id'] not in choices:
                        continue
                    kind = item.get('value', {}).get('type', 'question')
                    choice = choices[item['id']]
                    self.ledger.record_human_response(run_id, request_id=item['id'],
                                     request_type=kind, decision=choice,
                                     question=str(item.get('value', {}).get('question', ''))[:2000],
                                     steps=item.get('value',{}).get('steps',[]))
                    if kind in {'tool_approval', 'command_approval', 'verification_command_approval'} and choice == 'reject':
                        approval_rejected = True
            if resume and approval_rejected:
                if record["status"] != "waiting":
                    raise ValueError('只有等待中的任务可以被拒绝')
                self.ledger.status(run_id, "failed")
                self.ledger.emit(run_id, "tool_rejected", reason="approval_rejected")
                self.ledger.emit(run_id, "done", status="failed", reason="approval_rejected")
                return self.inspect(run_id)
            if not resume and record["status"] != "created":
                raise ValueError('现有任务必须显式恢复')
            task = Task.model_validate(record["task"])
            from agent_harness.tasks.work_state import active_task,refresh_source_views
            task=active_task(task,self.ledger,run_id)
            workspace = Workspace(self.ledger.artifact_root(run_id))
            emit = lambda kind, **data: self.ledger.emit(run_id, kind, **data)
            self.ledger.status(run_id, "running")
            emit("service", action="resume" if resume else "execute")
            logger.info("任务开始%s：run=%s", "恢复" if resume else "执行", run_id)
            try:
                check_stop(self.ledger, run_id)
                refresh_source_views(task,workspace)
                from agent_harness.tasks.work_contract import install_file_policy
                install_file_policy(workspace,task.work_contract,source_paths=task.inputs)
                if task.work_contract and not self.ledger.latest_event_of_kind(run_id,'work_contract_frozen'):
                    emit('work_contract_frozen',revision=task.work_contract['revision'],
                        requirements=list(dict.fromkeys(x.get('topic') or x.get('quote','') for x in task.work_contract.get('active',[]))),
                        requirement_details=task.work_contract.get('active',[]),
                        deferred_checks=task.work_contract.get('deferred_checks',[]),
                        files=task.work_contract.get('files',{}))
                budget = Budget(self.ledger, run_id, settings.max_model_calls, settings.max_tool_calls)
                agent=None
                if not reverify:
                    tools = build_tools(settings, workspace, self.ledger, task.user_id, run_id)
                    plugins = load_plugins(settings, ToolContext(workspace, self.ledger, run_id, task.user_id, settings))
                    tools.extend(plugins)
                    mcp_tools, approvals = asyncio.run(load_mcp(settings, emit, workspace))
                    approvals.update(t.name for t in plugins if not (t.metadata or {}).get("readonly", False))
                    tools.extend(mcp_tools)
                    model = self.model_factory() if self.model_factory else None
                    agent = build_agent(settings, workspace, self.ledger, run_id, tools, approvals, budget, model,
                                        tracer=self.tracing.tracer)
                review_config=settings.reviewer or settings.model
                # invoke_review 已负责有限重试，避免叠加
                # SDK 重试，或继承长得多的执行超时。
                review_config=review_config.model_copy(update={
                    'timeout':min(review_config.timeout,settings.review_request_timeout),'max_retries':0})
                if task.rubric and 'enable_thinking' in review_config.extra_body:
                    review_config=review_config.model_copy(update={'extra_body':{**review_config.extra_body,'enable_thinking':False}})
                    emit('reviewer_mode',detail='结构化复核关闭显式思考输出；计算和内容检查仍保留。')
                reviewer = create_model(review_config, streaming=False) if task.rubric else None
                with self.saver(settings) as saver:
                    graph = build_graph(agent, task, workspace, settings, emit, saver, reviewer,
                                        ledger=self.ledger, run_id=run_id, tracer=self.tracing.tracer)
                    config = {"configurable": {"thread_id": run_id}, "recursion_limit": 250,
                              "callbacks": [TokenEvents(emit, budget)]}
                    if resume:
                        saved = graph.get_state(config)
                        if not saved.values:
                            raise ValueError('恢复检查点不存在，已停止；未重新执行任何工具')
                        elif reverify:
                            graph.update_state(config,{'phase':'reviewing','review_resume_count':0,'review_service_exhausted':False},as_node='execute')
                            emit('review_resume',attempt=0,detail='仅重新加载并复核已有文件；不重新执行任务。')
                            current_input=None
                        else:
                            # 崩溃可能发生在检查点已消耗、
                            # 对话回执尚未清理的间隙。绝不能将旧答复
                            # 注入下一问题或正在执行的节点。
                            pending_ids = {i.id for i in getattr(saved, 'interrupts', ())}
                            if isinstance(decision, dict) and not set(decision).issubset(pending_ids):
                                decision = None
                            current_input = Command(resume=decision) if decision is not None and pending_ids else None
                    else:
                        current_input = self.initial(task)
                    result = graph.invoke(current_input, config=config)
                    interruptions = result.get("__interrupt__", ())
                    if interruptions:
                        check_stop(self.ledger, run_id)
                        if self.ledger.finish_status(run_id, "waiting") == 'cancelled':
                            emit('done', status='cancelled', reason='user_requested')
                            return self.inspect(run_id)
                        from agent_harness.tasks.public_work import current_steps
                        emit("interrupt", requests=[{"id": i.id, "value": {**i.value,
                            "steps":current_steps(self.ledger,run_id)}} for i in interruptions])
                    else:
                        phase = result.get("phase", "failed")
                        final_status = self.ledger.finish_status(run_id, "failed_acceptance" if phase == "failed" else phase)
                        emit("done", status=final_status, review=result.get("review"), artifacts=result.get("artifacts", []))
                result = self.inspect(run_id)
                logger.info("任务结束：run=%s，status=%s", run_id, result["status"])
                return result
            except RunCancelled:
                self.ledger.finish_status(run_id, 'cancelled')
                emit('done', status='cancelled', reason='user_requested')
                return self.inspect(run_id)
            except Exception as error:
                if self.ledger.finish_status(run_id, "failed") == 'cancelled':
                    emit('done', status='cancelled', reason='user_requested')
                    return self.inspect(run_id)
                from agent_harness.validation.diagnostics import describe_failure
                emit("error", **describe_failure(error))
                logger.error("任务异常：run=%s，%s", run_id, redact(str(error)))
                raise

    def request_stop(self, run_id):
        '向运行中的工作发送停止信号；仅在执行锁空闲时结束任务。'
        self.ledger.request_stop(run_id)
        record = self.ledger.run(run_id)
        settings = Settings.model_validate(record['config'])
        lock = FileLock(str(self.ledger.root / f'{run_id}.lock'), timeout=0)
        from filelock import Timeout
        try:
            with lock:
                if self.ledger.run(run_id)['status'] != 'cancelled':
                    self.ledger.finish_status(run_id, 'cancelled')
                    self.ledger.emit(run_id, 'done', status='cancelled', reason='user_requested')
        except Timeout:
            pass  # 进行中的操作持有执行锁，将在下一个边界停止。
        return self.inspect(run_id)

    async def aexecute(self, run_id: str, *, resume=False, decision=None, executor=None):
        '执行受锁保护的同步 Harness，同时避免阻塞 API 事件循环。'
        loop = asyncio.get_running_loop()
        context = contextvars.copy_context()
        return await loop.run_in_executor(
            executor, lambda: context.run(
                self.execute, run_id, resume=resume, decision=decision
            )
        )

    def initial(self, task):
        return {"messages": [HumanMessage(content=json.dumps({
            "objective": task.objective, "acceptance_checks": [c.model_dump(by_alias=True) for c in task.checks],
            "input_files": list(task.inputs), "memories": self.ledger.memories(task.user_id),
            "user_preferences": task.user_memory,
            "preference_priority": '账号偏好仅作为上下文；当前目标、明确要求、权限和验收检查具有更高优先级。',
        }, ensure_ascii=False))], "phase": "planning", "revision": 0}

    def inspect(self, run_id):
        record = self.ledger.run(run_id)
        candidate=self.ledger.latest_event_of_kind(run_id,'public_report')
        report=candidate['data'] if candidate else None
        if candidate:
            for event in self.ledger.context_events(run_id):
                if event['id']>candidate['id'] and event['type']=='phase' and event['data'].get('phase')=='executing':
                    report=None
                    break
        review=self.ledger.latest_event_of_kind(run_id,'review_result')
        phase=self.ledger.latest_event_of_kind(run_id,'phase')
        exhausted=self.ledger.latest_event_of_kind(run_id,'review_retry_exhausted')
        deferred=self.ledger.latest_event_of_kind(run_id,'review_unavailable')
        if deferred and (not exhausted or deferred['id']>exhausted['id']):exhausted=deferred
        retryable=record['status']=='failed_acceptance' and bool(review and exhausted and exhausted['id']>review['id'] and any(
            item.get('check')=='rubric' and item.get('feedback','').startswith('reviewer error:') for item in review['data'].get('findings',[])))
        if record['status']=='succeeded' and not report and phase and phase['data'].get('phase')=='succeeded':
            from agent_harness.delivery.reports import artifact_report
            report=artifact_report(Task.model_validate(record['task']),Workspace(self.ledger.artifact_root(run_id)))
            self.ledger.emit(run_id,'public_report',**report)
        failure=self.ledger.latest_event_of_kind(run_id,'error')
        verified = None
        if record['status']=='succeeded' and phase and phase['data'].get('phase')=='succeeded':
            snapshot = phase['data'].get('verified_artifacts', phase['data'].get('artifacts'))
            required = {item['path'] for item in record['task']['checks'] if item.get('path')}
            if snapshot is not None:
                verified = [item for item in snapshot if item.get('path') in required]
        return {"run_id": run_id, "status": record["status"], "task": record["task"],
                "failure":(failure or {}).get('data'),
                "artifacts": Workspace(self.ledger.artifact_root(run_id)).manifest(),
                "verified_artifacts": verified,
                "public_report":report if record['status']=='succeeded' else None,
                "review_retryable":retryable,
                "review":(review or {}).get('data')}
