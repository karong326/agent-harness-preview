"""独立管理后台接口；所有读写均要求已验证的管理员身份。"""
from __future__ import annotations

import asyncio
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from agent_harness.auth.contracts import AuthenticatedUser
from agent_harness.auth.router import require_admin
from agent_harness.infrastructure.logger import setup_logger

logger = setup_logger(__name__)


class PromptUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str = Field(min_length=1, max_length=128)
    prompts: dict[str, str] = Field(min_length=1, max_length=20)


class UserUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool


def create_admin_router() -> APIRouter:
    router = APIRouter(prefix="/api/admin", tags=["管理员"])

    def prompts(request: Request):
        value = getattr(request.app.state, "prompt_store", None)
        if value is None:
            raise HTTPException(503, "提示词管理服务未就绪")
        return value

    def users(request: Request):
        value = getattr(request.app.state, "admin_users", None)
        if value is None:
            raise HTTPException(503, "访问令牌用户管理服务未就绪")
        return value

    @router.get("/prompts")
    async def get_prompts(request: Request, _: AuthenticatedUser = Depends(require_admin)):
        try:
            return await asyncio.to_thread(prompts(request).load)
        except (ValueError, OSError):
            raise HTTPException(503, "提示词配置读取失败，请检查配置记录后重试") from None

    @router.put("/prompts")
    async def update_prompts(body: PromptUpdate, request: Request,
                             admin: AuthenticatedUser = Depends(require_admin)):
        from agent_harness.admin.prompts import PromptVersionConflict
        try:
            result = await asyncio.to_thread(prompts(request).save, body.prompts, body.version)
        except PromptVersionConflict:
            raise HTTPException(409, "提示词已被更新；当前编辑内容未保存，请重新加载后合并修改") from None
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
        except OSError:
            raise HTTPException(503, "提示词保存失败，原配置保留，请稍后重试") from None
        logger.info("管理员更新提示词：admin=%s version=%s", admin.id, result.get("version"))
        return result

    async def call_users(action, *args, **kwargs):
        from agent_harness.admin.users import AdminUsersError
        try:
            return await action(*args, **kwargs)
        except AdminUsersError as error:
            raise HTTPException(error.status_code, error.detail) from None

    @router.get("/access-users")
    async def list_users(request: Request, offset: int = Query(0, ge=0, le=1_000_000),
                         limit: int = Query(50, ge=1, le=100),
                         _: AuthenticatedUser = Depends(require_admin)):
        return await call_users(users(request).list_users, offset=offset, limit=limit)

    @router.patch("/access-users/{user_id}")
    async def update_user(user_id: UUID, body: UserUpdate, request: Request,
                          admin: AuthenticatedUser = Depends(require_admin)):
        result = await call_users(users(request).set_enabled, user_id, body.enabled)
        logger.info("管理员设置访问账号：admin=%s user=%s enabled=%s", admin.id, user_id, body.enabled)
        return result

    @router.delete("/access-users/{user_id}")
    async def delete_user(user_id: UUID, request: Request,
                          admin: AuthenticatedUser = Depends(require_admin)):
        result = await call_users(users(request).delete_user, user_id)
        logger.info("管理员删除访问账号：admin=%s user=%s", admin.id, user_id)
        return result

    @router.delete("/access-users")
    async def clear_users(request: Request, admin: AuthenticatedUser = Depends(require_admin)):
        result = await call_users(users(request).clear_users)
        logger.info("管理员清理访问账号：admin=%s deleted=%s", admin.id, result.get("deleted"))
        return result

    return router
