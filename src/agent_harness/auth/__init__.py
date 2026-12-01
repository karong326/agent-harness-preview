"""公开 FastAPI 服务使用的认证边界。

本包分离公开请求契约、Redis 一次性状态、身份与 JWT 策略以及 HTTP 路由。会话与运行 API 仅使用 AuthenticatedUser 和 require_user，不直接依赖 Redis 或 JWT 内部实现。"""

from agent_harness.auth.contracts import AuthenticatedUser, TokenResponse
from agent_harness.auth.router import create_auth_router, require_user
from agent_harness.auth.service import AuthenticationError, AuthService

__all__ = ["AuthenticatedUser", "TokenResponse", "AuthenticationError", "AuthService",
           "create_auth_router", "require_user"]
