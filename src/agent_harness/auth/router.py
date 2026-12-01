"""提供认证 HTTP 路由，并从 Bearer JWT 恢复可信用户。

FastAPI 应用组装时将 AuthService 安装到应用状态；这些路由验证公开数据传输对象，并将策略错误转换为 HTTP 响应。会话与运行路由复用 require_user，因此任何接口都不接受客户端提供的所属用户 ID。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from agent_harness.auth.contracts import (AccessLoginRequest, AuthenticatedUser,
    EmailCodeRequest, EmailLoginRequest, HumanCheckRequest, TokenResponse)
from agent_harness.auth.service import AuthenticationError, AuthService

bearer = HTTPBearer(auto_error=False)


def service(request: Request) -> AuthService:
    value = getattr(request.app.state, "auth_service", None)
    if value is None:
        raise HTTPException(503, "认证服务未就绪")
    return value


async def require_user(request: Request,
                       credentials: HTTPAuthorizationCredentials | None = Depends(bearer)) -> AuthenticatedUser:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(401, "未登录或登录已过期", headers={"WWW-Authenticate": "Bearer"})
    try:
        return await service(request).authenticate_token(credentials.credentials)
    except AuthenticationError as exc:
        raise HTTPException(401, str(exc), headers={"WWW-Authenticate": "Bearer"}) from exc


async def require_admin(user: AuthenticatedUser = Depends(require_user)) -> AuthenticatedUser:
    if user.role != "admin":
        raise HTTPException(403, "需要管理员权限")
    return user


def create_auth_router() -> APIRouter:
    router = APIRouter(prefix="/api/auth", tags=["authentication"])

    @router.get("/me")
    async def me(user: AuthenticatedUser = Depends(require_user)):
        return {"user_id": str(user.id), "email": user.email, "role": user.role}

    @router.get("/config")
    async def config(auth: AuthService = Depends(service)):
        return {
            "access_login_enabled": auth.settings.access_login_enabled,
            "email_login_enabled": auth.settings.email_login_enabled and auth.email_sender is not None,
        }

    @router.get("/captcha")
    async def captcha(auth: AuthService = Depends(service)):
        return await auth.store.create_human_challenge()

    @router.post("/human-check")
    async def human_check(body: HumanCheckRequest, auth: AuthService = Depends(service)):
        token = await auth.store.verify_human_challenge(body.challenge_id, body.answer)
        if token is None:
            raise HTTPException(400, "人机验证答案不正确或已过期")
        return {"human_token": token}

    @router.post("/email-code")
    async def email_code(body: EmailCodeRequest, auth: AuthService = Depends(service)):
        try:
            await auth.send_email_code(body.email, body.human_token)
            return {"message": "验证码已发送"}
        except AuthenticationError as exc:
            status = 429 if "稍后" in str(exc) else 400
            raise HTTPException(status, str(exc)) from exc

    @router.post("/login/email", response_model=TokenResponse)
    async def login_email(body: EmailLoginRequest, auth: AuthService = Depends(service)):
        try:
            return await auth.login_email(body.email, body.code)
        except AuthenticationError as exc:
            raise HTTPException(400, str(exc)) from exc

    @router.post("/login/access-token", response_model=TokenResponse)
    async def login_access(body: AccessLoginRequest, auth: AuthService = Depends(service)):
        if not await auth.store.consume_human_token(body.human_token):
            raise HTTPException(400, "请先完成人机验证")
        try:
            return await auth.login_access(body.access_code, body.visitor_id)
        except AuthenticationError as exc:
            raise HTTPException(401, str(exc)) from exc

    @router.post("/logout", status_code=204)
    async def logout(request: Request, _user: AuthenticatedUser = Depends(require_user),
                     credentials: HTTPAuthorizationCredentials = Depends(bearer)):
        await service(request).revoke_token(credentials.credentials)
        return Response(status_code=204)

    return router
