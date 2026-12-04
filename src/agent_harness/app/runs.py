"""在统一所属用户边界后提供现有Harness任务控制。浏览器只能创建、执行、恢复、查看、重放、上传及下载JWT身份所属的任务。复用现有执行器、账本、工作区及SSE，不增加第二套执行或审计存储。"""
from __future__ import annotations

import asyncio
import contextvars
import json
import threading
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, StreamingResponse
from filelock import FileLock, Timeout
from pydantic import BaseModel, ConfigDict, Field

from agent_harness.auth.contracts import AuthenticatedUser
from agent_harness.auth.router import require_user
from agent_harness.tasks.contracts import Check, Task
from agent_harness.infrastructure.logger import setup_logger
from agent_harness.infrastructure.storage import redact
from agent_harness.artifacts.workspace import Workspace

logger = setup_logger(__name__)


class ResumeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: str | dict | None = None


class RunCreateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    objective: str = Field(min_length=1, max_length=20000)
    current_request: str = Field(default="", max_length=0)
    checks: list[Check] = Field(min_length=1, max_length=50)
    rubric: str = Field(default="", max_length=12000)
    inputs: dict[str, str] = Field(default_factory=dict)
    # 浏览器可能序列化空的Task字段；记忆由服务端管理。
    user_memory: list[dict] = Field(default_factory=list, max_length=0)
    work_contract: dict = Field(default_factory=dict, max_length=0)

    def owned_task(self, user_id: str) -> Task:
        return Task(user_id=user_id, **self.model_dump(mode="python", by_alias=True))


def require_owned_run(harness, run_id: str, user: AuthenticatedUser) -> dict:
    if harness.ledger.run_for_user(run_id, str(user.id)) is None:
        raise HTTPException(404, "找不到任务")
    try:
        return harness.inspect(run_id)
    except (KeyError, ValueError):
        raise HTTPException(404, "找不到任务") from None


def create_run_router(harness) -> APIRouter:
    router = APIRouter(tags=["runs"])
    active: set[str] = set()
    lock = threading.Lock()

    @router.post("/runs", status_code=201)
    def create(body: RunCreateBody, user: AuthenticatedUser = Depends(require_user)):
        try:
            run_id = harness.create(body.owned_task(str(user.id)))
            logger.info("API 已创建任务：run=%s", run_id)
            return {"run_id": run_id}
        except ValueError as error:
            raise HTTPException(422, str(error)) from error

    def start(run_id: str, user: AuthenticatedUser, *, resume=False, decision=None):
        status = require_owned_run(harness, run_id, user)["status"]
        if status in {"succeeded", "failed_acceptance"} or (not resume and status != "created"):
            raise HTTPException(409, "任务需要恢复，或已经处于终态")
        with lock:
            if run_id in active:
                raise HTTPException(409, "任务正在运行")
            active.add(run_id)

        def work():
            try:
                harness.execute(run_id, resume=resume, decision=decision)
            except Exception as error:
                logger.error("API 后台任务异常：run=%s，%s", run_id, redact(str(error)))
            finally:
                with lock:
                    active.discard(run_id)

        context = contextvars.copy_context()
        threading.Thread(target=lambda: context.run(work), daemon=True,
                         name=f"harness-{run_id}").start()
        return {"run_id": run_id, "accepted": True}

    @router.post("/runs/{run_id}/execute", status_code=202)
    def execute(run_id: str, user: AuthenticatedUser = Depends(require_user)):
        return start(run_id, user)

    @router.post("/runs/{run_id}/resume", status_code=202)
    def resume(run_id: str, body: ResumeBody,
               user: AuthenticatedUser = Depends(require_user)):
        return start(run_id, user, resume=True, decision=body.decision)

    @router.get("/runs/{run_id}")
    def inspect_run(run_id: str, user: AuthenticatedUser = Depends(require_user)):
        return require_owned_run(harness, run_id, user)

    @router.get("/runs/{run_id}/events")
    def events(run_id: str, after: int = Query(default=0, ge=0), follow: bool = False,
               user: AuthenticatedUser = Depends(require_user)):
        require_owned_run(harness, run_id, user)

        async def stream():
            cursor = after
            while True:
                batch = harness.ledger.events(run_id, cursor)
                for event in batch:
                    cursor = event["id"]
                    yield f"id: {cursor}\nevent: {event['type']}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
                if len(batch) == 1000:
                    continue
                if not follow or harness.ledger.run(run_id)["status"] not in {"created", "running"}:
                    break
                yield ": heartbeat\n\n"
                await asyncio.sleep(0.5)

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache"})

    @router.get("/runs/{run_id}/artifacts/{path:path}")
    def artifact(run_id: str, path: str,
                 user: AuthenticatedUser = Depends(require_user)):
        inspected = require_owned_run(harness, run_id, user)
        try:
            workspace = Workspace(harness.ledger.artifact_root(run_id))
            file = workspace.path(path)
            if not file.is_file():
                raise ValueError("找不到文件")
        except ValueError as error:
            raise HTTPException(404, str(error)) from error
        if inspected.get('verified_artifacts') is not None:
            relative_path = file.relative_to(workspace.root).as_posix()
            accepted = next((item for item in inspected['verified_artifacts'] if item.get('path') == relative_path), None)
            if accepted and accepted.get('sha256') != workspace.describe(file)['sha256']:
                raise HTTPException(409, "文件与验收时的指纹不一致")
        return FileResponse(file, filename=file.name)

    @router.put("/runs/{run_id}/artifacts/{path:path}")
    async def upload(run_id: str, path: str, request: Request,
                     user: AuthenticatedUser = Depends(require_user)):
        require_owned_run(harness, run_id, user)
        data = bytearray()
        async for chunk in request.stream():
            data.extend(chunk)
            if len(data) > 20_000_000:
                raise HTTPException(413, "上传文件超过20 MB")
        try:
            with FileLock(str(Path(harness.settings.data_dir) / f"{run_id}.lock"), timeout=0):
                if require_owned_run(harness, run_id, user)["status"] != "created":
                    raise HTTPException(409, "仅允许在执行前上传文件")
                artifact = Workspace(harness.ledger.artifact_root(run_id)).write_bytes(path, bytes(data))
                harness.ledger.emit(run_id, "artifact_uploaded", **artifact)
                return artifact
        except Timeout:
            raise HTTPException(409, "任务正在运行") from None
        except ValueError as error:
            raise HTTPException(422, str(error)) from error

    return router
