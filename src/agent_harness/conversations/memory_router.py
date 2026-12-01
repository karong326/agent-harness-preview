'经认证的显式账户记忆管理，不向模型工具开放。'
from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator

from agent_harness.auth.contracts import AuthenticatedUser
from agent_harness.auth.router import require_user
from agent_harness.conversations.router import repository

class CreateMemory(BaseModel):
    model_config = ConfigDict(extra='forbid')
    key: str = Field(min_length=1, max_length=113)
    category: Literal['preference', 'long_term']
    value: str = Field(min_length=1, max_length=4000)
    status: Literal['active', 'inactive'] = 'active'

    @field_validator('key', 'value')
    @classmethod
    def non_blank(cls, value):
        if not value.strip():
            raise ValueError('不能为空')
        return value.strip()

class UpdateMemory(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_version: int = Field(ge=1)
    category: Literal['preference', 'long_term'] | None = None
    value: str | None = Field(default=None, min_length=1, max_length=4000)
    status: Literal['active', 'inactive'] | None = None

class MemoryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    key: str
    category: str
    value: str
    status: str
    version: int
    source_turn_id: UUID | None
    created_at: datetime
    updated_at: datetime


def create_account_memory_router():
    router = APIRouter(prefix='/api/account/memories', tags=['account-memory'])

    async def result(call):
        try:
            item = await call
        except ValueError as exc:
            raise HTTPException(409 if '冲突' in str(exc) or '已存在' in str(exc) else 422, str(exc)) from exc
        if item is None:
            raise HTTPException(404, '记忆不存在')
        return item

    @router.get('', response_model=list[MemoryResponse])
    async def listing(user: AuthenticatedUser = Depends(require_user), repo=Depends(repository)):
        return await repo.list_account_memories(user.id)

    @router.post('', status_code=201, response_model=MemoryResponse)
    async def create(body: CreateMemory, user: AuthenticatedUser = Depends(require_user), repo=Depends(repository)):
        return await result(repo.create_account_memory(user.id, **body.model_dump()))

    @router.patch('/{memory_id}', response_model=MemoryResponse)
    async def update(memory_id: UUID, body: UpdateMemory, user: AuthenticatedUser = Depends(require_user), repo=Depends(repository)):
        return await result(repo.update_account_memory(user.id, memory_id, **body.model_dump(exclude_none=True)))

    @router.delete('/{memory_id}', response_model=MemoryResponse)
    async def delete(memory_id: UUID, expected_version: int, user: AuthenticatedUser = Depends(require_user), repo=Depends(repository)):
        if expected_version < 1:
            raise HTTPException(422, 'expected_version 必须为正数')
        return await result(repo.update_account_memory(user.id, memory_id, expected_version, status='deleted'))

    return router
