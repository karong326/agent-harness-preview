"""提供按所属用户隔离的会话集合与单项 HTTP 接口。

认证提供可信用户 UUID；处理器仅调用按所属用户过滤的仓储方法。删除时先提交 PostgreSQL 删除标记，再移除 LangGraph 线程；若检查点清理失败，保留隐藏且可重试的记录。轮次提交、重放和恢复路由由编排任务接入。"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, computed_field, field_serializer

from agent_harness.auth.contracts import AuthenticatedUser
from agent_harness.auth.router import require_user
from agent_harness.conversations.confirmations import ConfirmationError
from agent_harness.conversations.service import ConversationNotFound, TurnNotFound
from agent_harness.conversations.task_requirements import TaskRequirements


class CreateConversationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(default="新会话", min_length=1, max_length=120)


class ConversationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    title: str
    summary: str | None
    status: str
    created_at: datetime
    updated_at: datetime


class CreateTurnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_request_id: str = Field(min_length=1, max_length=120)
    question: str = Field(min_length=1, max_length=20000)
    mode: Literal["auto", "chat", "task"] = "auto"


class ResumeTurnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: str | dict | None = None
    requirements: TaskRequirements | None = None


class CreateTaskRequest(TaskRequirements):
    client_request_id: str = Field(min_length=1, max_length=120)


class ReviseTaskRequest(CreateTaskRequest):
    inherit_inputs: bool = True


class TurnResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    conversation_id: UUID
    turn_number: int
    client_request_id: str
    question: str
    route: str | None
    route_reason: str | None
    capability: str | None
    status: str
    answer: str | None
    run_id: str | None
    evidence_snapshot: list[dict[str, object]] | None
    execution_summary: dict[str, object] | None
    error: str | None
    question_at: datetime
    answer_at: datetime | None
    human_responses: list[dict[str, object]] = Field(default_factory=list)

    @computed_field
    @property
    def delivery_artifacts(self) -> list[dict[str, object]] | None:
        summary = self.execution_summary or {}
        if self.status != 'succeeded' or not self.run_id or summary.get('run_id') != self.run_id:
            return None
        return summary.get('artifacts')

    @field_serializer('execution_summary')
    def public_execution_summary(self,value):
        return {key:item for key,item in value.items() if not key.startswith('_')} if value else value


class ConversationSnapshotResponse(BaseModel):
    conversation: ConversationResponse
    turns: list[TurnResponse]
    event_cursor: int = Field(ge=0)


def repository(request: Request):
    value = getattr(request.app.state, "conversation_repository", None)
    if value is None:
        raise HTTPException(503, "会话服务未就绪")
    return value


def checkpointer(request: Request):
    value = getattr(request.app.state, "checkpointer", None)
    if value is None:
        raise HTTPException(503, "会话恢复服务未就绪")
    return value


def conversation_service(request: Request):
    value = getattr(request.app.state, "conversation_service", None)
    if value is None:
        raise HTTPException(503, "会话执行服务未就绪")
    return value


def event_bus(request: Request):
    value = getattr(request.app.state, "conversation_event_bus", None)
    if value is None:
        raise HTTPException(503, "会话事件服务未就绪")
    return value


def create_conversation_router() -> APIRouter:
    router = APIRouter(prefix="/api/conversations", tags=["conversations"])

    @router.post("", status_code=201, response_model=ConversationResponse)
    async def create_conversation(
        body: CreateConversationRequest | None = None,
        user: AuthenticatedUser = Depends(require_user),
        repo=Depends(repository),
    ):
        return await repo.create_conversation(user.id, title=(body.title if body else "新会话"))

    @router.get("", response_model=list[ConversationResponse])
    async def list_conversations(
        user: AuthenticatedUser = Depends(require_user), repo=Depends(repository)
    ):
        return await repo.list_owned_conversations(user.id)

    @router.get("/{conversation_id}", response_model=ConversationResponse)
    async def get_conversation(
        conversation_id: UUID,
        user: AuthenticatedUser = Depends(require_user),
        repo=Depends(repository),
    ):
        item = await repo.get_owned_conversation(user.id, conversation_id)
        if item is None:
            raise HTTPException(404, '会话不存在')
        return item

    @router.get("/{conversation_id}/snapshot", response_model=ConversationSnapshotResponse)
    async def snapshot(
        conversation_id: UUID,
        user: AuthenticatedUser = Depends(require_user),
        repo=Depends(repository),
    ):
        result = await repo.snapshot(user.id, conversation_id)
        if result is None:
            raise HTTPException(404, '会话不存在')
        conversation, turns, event_cursor = result
        return ConversationSnapshotResponse(
            conversation=ConversationResponse.model_validate(conversation),
            turns=[TurnResponse.model_validate(turn) for turn in turns],
            event_cursor=event_cursor,
        )

    @router.delete("/{conversation_id}", status_code=204)
    async def delete_conversation(
        conversation_id: UUID,
        user: AuthenticatedUser = Depends(require_user),
        repo=Depends(repository),
        service=Depends(conversation_service),
        saver=Depends(checkpointer),
    ):
        if not await repo.soft_delete(user.id, conversation_id):
            raise HTTPException(404, '会话不存在')
        if hasattr(service, "cleanup_checkpoint"):
            await service.cleanup_checkpoint(conversation_id)
        else:  # 轻量注入服务保留原有检查点契约。
            await saver.adelete_thread(str(conversation_id))
        return Response(status_code=204)

    @router.post("/{conversation_id}/turns", status_code=202, response_model=TurnResponse)
    async def submit_turn(
        conversation_id: UUID,
        body: CreateTurnRequest,
        user: AuthenticatedUser = Depends(require_user),
        service=Depends(conversation_service),
    ):
        try:
            return await service.submit_turn(
                user.id, conversation_id, body.client_request_id, body.question, body.mode
            )
        except ConversationNotFound as exc:
            raise HTTPException(404, '会话不存在') from exc
        except ValueError as exc:
            raise HTTPException(422, '补充未应用，请检查要求和资料；原任务仍保留。') from exc

    @router.get("/{conversation_id}/turns", response_model=list[TurnResponse])
    async def list_turns(
        conversation_id: UUID,
        user: AuthenticatedUser = Depends(require_user),
        repo=Depends(repository),
    ):
        if await repo.get_owned_conversation(user.id, conversation_id) is None:
            raise HTTPException(404, '会话不存在')
        return await repo.list_owned_turns(user.id, conversation_id)

    @router.post("/{conversation_id}/tasks", status_code=202, response_model=TurnResponse)
    async def submit_task(
        conversation_id: UUID, body: CreateTaskRequest,
        user: AuthenticatedUser = Depends(require_user), service=Depends(conversation_service),
    ):
        try:
            requirements = TaskRequirements.model_validate(
                body.model_dump(exclude={'client_request_id'})
            )
            return await service.submit_task(user.id, conversation_id,
                body.client_request_id, requirements)
        except ConversationNotFound as exc:
            raise HTTPException(404, '会话不存在') from exc
        except ValueError as exc:
            raise HTTPException(422, '资料不存在、尚未就绪或任务要求不符合限制，请检查后重试。') from exc

    @router.get("/{conversation_id}/events")
    async def events(
        conversation_id: UUID,
        after: int = 0,
        follow: bool = False,
        user: AuthenticatedUser = Depends(require_user),
        repo=Depends(repository),
        bus=Depends(event_bus),
    ):
        if after < 0:
            raise HTTPException(422, 'after 不能为负数')
        if await repo.get_owned_conversation(user.id, conversation_id) is None:
            raise HTTPException(404, '会话不存在')

        async def stream():
            async for event in bus.stream_after(
                user.id, conversation_id, after=after, follow=follow,
                heartbeat_interval=15.0 if follow else None,
            ):
                if event is None:
                    yield ": heartbeat\n\n"
                    continue
                payload = {
                    "id": event.seq,
                    "type": event.kind,
                    "data": event.payload,
                    "turn_id": str(event.turn_id),
                    "run_id": event.run_id,
                }
                yield (
                    f"id: {event.seq}\nevent: {event.kind}\n"
                    f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
                )

        return StreamingResponse(
            stream(), media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @router.post(
        "/{conversation_id}/turns/{turn_id}/resume",
        status_code=202,
        response_model=TurnResponse,
    )
    async def resume_turn(
        conversation_id: UUID,
        turn_id: UUID,
        body: ResumeTurnRequest,
        user: AuthenticatedUser = Depends(require_user),
        service=Depends(conversation_service),
    ):
        try:
            if body.requirements is not None:
                return await service.resume_turn(user.id, conversation_id, turn_id,
                    body.decision, requirements=body.requirements)
            return await service.resume_turn(user.id, conversation_id, turn_id, body.decision)
        except ConfirmationError as exc:
            status = 422 if exc.code == 'confirmation_ambiguous' else 409
            raise HTTPException(status, {'code':exc.code,'message':str(exc)}) from exc
        except TurnNotFound as exc:
            raise HTTPException(404, '未找到等待中的轮次') from exc
        except ValueError as exc:
            raise HTTPException(422, '补充未应用，请检查资料和交付要求；原任务仍保留。') from exc

    @router.post('/{conversation_id}/turns/{turn_id}/stop', status_code=202)
    async def stop_turn(conversation_id: UUID, turn_id: UUID,
                        user: AuthenticatedUser = Depends(require_user),
                        service=Depends(conversation_service)):
        try:
            return await service.stop_turn(user.id, conversation_id, turn_id)
        except TurnNotFound as exc:
            raise HTTPException(404, '任务不存在') from exc
        except ValueError as exc:
            raise HTTPException(409, '任务已经结束，请直接补充或调整要求。') from exc

    @router.post('/{conversation_id}/turns/{turn_id}/revise', status_code=202, response_model=TurnResponse)
    async def revise_turn(conversation_id: UUID, turn_id: UUID, body: ReviseTaskRequest,
                          user: AuthenticatedUser = Depends(require_user),
                          service=Depends(conversation_service)):
        try:
            requirements = TaskRequirements.model_validate(body.model_dump(
                exclude={'client_request_id', 'inherit_inputs'}))
            return await service.revise_turn(user.id, conversation_id, turn_id,
                body.client_request_id, requirements, inherit_inputs=body.inherit_inputs)
        except TurnNotFound as exc:
            raise HTTPException(404, '任务不存在') from exc
        except ValueError as exc:
            raise HTTPException(422, '调整后的要求或资料不符合限制，请检查文件名和资料大小。') from exc

    return router
