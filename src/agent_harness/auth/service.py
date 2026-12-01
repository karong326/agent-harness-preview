"""基于 Redis 状态与 PostgreSQL 用户身份执行认证策略。

路由将图形验证码、访问码、邮箱验证码和 JWT 操作委托到此处。服务在调用仓储前散列访客 ID，将注入的同步邮件发送移出事件循环，并在发送失败时回滚 Redis 验证码与冷却状态。"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import secrets
import smtplib
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from types import SimpleNamespace
from uuid import UUID

import jwt

from agent_harness.auth.contracts import AuthenticatedUser, TokenResponse
from agent_harness.infrastructure.config import ServiceSettings


class AuthenticationError(ValueError):
    pass


class EmailRecipientError(ValueError):
    pass


def build_smtp_sender(settings: ServiceSettings) -> Callable[[str, str, str], bool] | None:
    '构建启动时注入 AuthService 的同步 SMTP 边界。'
    if not settings.email_login_enabled:
        return None
    sender_address = settings.smtp_sender or settings.smtp_username
    if not settings.smtp_host or not sender_address:
        raise ValueError('邮箱登录需要配置 HARNESS_SMTP_HOST 和 HARNESS_SMTP_SENDER')

    def send(address: str, subject: str, body: str) -> bool:
        message = EmailMessage()
        message["From"] = sender_address
        message["To"] = address
        message["Subject"] = subject
        message.set_content(body)
        if settings.smtp_port == 465:
            connection = smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=20)
        else:
            connection = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20)
        try:
            with connection as smtp:
                if settings.smtp_port != 465:
                    smtp.starttls()
                if settings.smtp_username and settings.smtp_password:
                    smtp.login(settings.smtp_username, settings.smtp_password)
                smtp.send_message(message)
        except smtplib.SMTPRecipientsRefused as exc:
            raise EmailRecipientError("收件邮箱不存在或无法投递，请检查邮箱地址") from exc
        except smtplib.SMTPDataError as exc:
            if exc.smtp_code == 550:
                raise EmailRecipientError("收件邮箱不存在或无法投递，请检查邮箱地址") from exc
            raise
        return True

    return send


class AuthService:
    def __init__(self, settings: ServiceSettings, repository, store,
                 *, email_sender: Callable[[str, str, str], bool] | None = None,
                 code_factory: Callable[[], str] | None = None):
        self.settings = settings
        self.repository = repository
        self.store = store
        self.email_sender = email_sender
        self.code_factory = code_factory or (lambda: f"{secrets.randbelow(1_000_000):06d}")

    def issue_token(self, user_id: UUID, email: str, role: str = "user",
                    *, expires_in: timedelta | None = None) -> str:
        expiry = datetime.now(UTC) + (expires_in or timedelta(hours=self.settings.jwt_hours))
        return jwt.encode({"sub": str(user_id), "email": email, "role": role,
                           "exp": expiry, "jti": secrets.token_urlsafe(16)},
                          self.settings.jwt_secret, algorithm=self.settings.jwt_algorithm)

    def _decode_payload(self, token: str) -> dict:
        try:
            payload = jwt.decode(token, self.settings.jwt_secret,
                                 algorithms=[self.settings.jwt_algorithm],
                                 options={"require": ["exp"]})
            role = payload.get("role", "user")
            if role not in {"user", "admin"}:
                raise ValueError('角色无效')
            email = payload["email"]
            if not isinstance(email, str) or not email:
                raise ValueError('邮箱无效')
            UUID(payload["sub"])
            return payload
        except (jwt.InvalidTokenError, KeyError, TypeError, ValueError) as exc:
            raise AuthenticationError("未登录或登录已过期") from exc

    def decode_token(self, token: str) -> AuthenticatedUser:
        payload = self._decode_payload(token)
        return AuthenticatedUser(UUID(payload["sub"]), payload["email"], payload.get("role", "user"))

    async def authenticate_token(self, token: str) -> AuthenticatedUser:
        user = self.decode_token(token)
        if await self.store.is_token_revoked(token):
            raise AuthenticationError("未登录或登录已过期")
        if user.role == "admin":
            if user.id != UUID("00000000-0000-0000-0000-000000005145") or user.email != "admin@local" or not self.settings.admin_access_code:
                raise AuthenticationError("未登录或登录已过期")
        elif hasattr(self.repository, "get_user"):
            saved = await self.repository.get_user(user.id)
            if saved is None or saved.email != user.email or saved.auth_type not in {"email", "access_token"}:
                raise AuthenticationError("账号已禁用或不存在，请重新登录")
        return user

    async def revoke_token(self, token: str) -> None:
        payload = self._decode_payload(token)
        ttl_seconds = max(1, int(payload["exp"] - datetime.now(UTC).timestamp()) + 1)
        await self.store.revoke_token(token, ttl_seconds)

    def token_response(self, user, role: str = "user") -> TokenResponse:
        return TokenResponse(access_token=self.issue_token(user.id, user.email, role),
                             role=role, user_id=user.id)

    async def login_access(self, access_code: str, visitor_id: str) -> TokenResponse:
        if not self.settings.access_login_enabled:
            raise AuthenticationError("访问码不正确")
        if self.settings.admin_access_code and hmac.compare_digest(
                access_code, self.settings.admin_access_code):
            admin_id = UUID("00000000-0000-0000-0000-000000005145")
            return self.token_response(SimpleNamespace(id=admin_id, email="admin@local"), "admin")
        if not self.settings.access_code or not hmac.compare_digest(
                access_code, self.settings.access_code):
            raise AuthenticationError("访问码不正确")
        digest = hmac.new(self.settings.jwt_secret.encode(), visitor_id.encode(), hashlib.sha256).hexdigest()
        user = await self.repository.get_or_create_access_user(digest)
        if getattr(user, "auth_type", "access_token") != "access_token":
            raise AuthenticationError("账号已禁用")
        return self.token_response(user)

    async def send_email_code(self, email: str, human_token: str) -> None:
        if not self.settings.email_login_enabled or self.email_sender is None:
            raise AuthenticationError("邮箱登录未配置")
        if not await self.store.consume_human_token(human_token):
            raise AuthenticationError("请先完成人机验证")
        if not await self.store.start_email_cooldown(email):
            raise AuthenticationError("验证码已发送，请稍后再试")
        code = self.code_factory()
        await self.store.save_email_code(email, code)
        body = (f"您好！您的 Agent Harness 登录验证码是：\n\n{code}\n\n"
                "验证码两分钟内有效，请勿泄露给他人。")
        try:
            sent = await asyncio.to_thread(self.email_sender, email, "Agent Harness 登录验证码", body)
        except EmailRecipientError as exc:
            await self._rollback_email(email)
            raise AuthenticationError(str(exc)) from exc
        except Exception as exc:
            await self._rollback_email(email)
            raise AuthenticationError("验证码邮件发送失败") from exc
        if not sent:
            await self._rollback_email(email)
            raise AuthenticationError("验证码邮件发送失败")

    async def _rollback_email(self, email: str) -> None:
        await self.store.delete_email_code(email)
        await self.store.clear_email_cooldown(email)

    async def login_email(self, email: str, code: str) -> TokenResponse:
        if len(code) != 6 or not code.isascii() or not code.isdecimal():
            raise AuthenticationError("请输入 6 位数字验证码")
        result = await self.store.verify_email_code(email, code)
        if result == 0:
            raise AuthenticationError("验证码已过期或不存在")
        if result == 3:
            raise AuthenticationError("验证码错误次数过多，请重新获取验证码")
        if result != 2:
            raise AuthenticationError("验证码不正确")
        return self.token_response(await self.repository.get_or_create_email_user(email))
