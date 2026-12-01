"""Verify authentication primitives, service rules, and HTTP identity recovery.

The tests drive Redis-style one-time records, JWT expiry, stable visitor identities,
email rollback, and Bearer dependencies before the application lifespan composes them.
Task 3 owns these units; later API tests reuse the same public contracts and service.
"""
from __future__ import annotations

import asyncio
import os
import smtplib
from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
import jwt
from redis.asyncio import from_url
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from agent_harness.auth.redis_store import RedisAuthStore
from agent_harness.auth.contracts import AuthenticatedUser
from agent_harness.auth.router import create_auth_router, require_user
from agent_harness.auth.service import AuthenticationError, AuthService, build_smtp_sender
from agent_harness.infrastructure.config import ServiceSettings


class FakeRedis:
    def __init__(self):
        self.values: dict[str, str] = {}

    async def set(self, key, value, *, ex=None, nx=False):
        if nx and key in self.values:
            return False
        self.values[key] = value
        return True

    async def setex(self, key, seconds, value):
        self.values[key] = value

    async def get(self, key):
        return self.values.get(key)

    async def getdel(self, key):
        return self.values.pop(key, None)

    async def eval(self, script, numkeys, key, failures_key, code, max_failures):
        assert numkeys == 2
        expected = self.values.get(key)
        if expected is None:
            return 0
        if expected != code:
            failures = int(self.values.get(failures_key, 0)) + 1
            self.values[failures_key] = str(failures)
            if failures >= max_failures:
                self.values.pop(key)
                self.values.pop(failures_key)
                return 3
            return 1
        self.values.pop(key)
        self.values.pop(failures_key, None)
        return 2

    async def delete(self, *keys):
        for key in keys:
            self.values.pop(key, None)

    async def ping(self):
        return True

    async def aclose(self):
        return None


class FakeRepository:
    def __init__(self):
        self.access = {}
        self.email = {}

    async def get_or_create_access_user(self, visitor_hash):
        return self.access.setdefault(visitor_hash, SimpleNamespace(
            id=uuid4(), email=f"access-{visitor_hash[:8]}@local"))

    async def get_or_create_email_user(self, email):
        return self.email.setdefault(email.lower(), SimpleNamespace(id=uuid4(), email=email.lower()))


def settings() -> ServiceSettings:
    return ServiceSettings(
        postgres_dsn="postgresql+asyncpg://unused", redis_url="redis://unused",
        jwt_secret="unit-test-secret-with-sufficient-length", jwt_algorithm="HS256",
        jwt_hours=24, access_login_enabled=True, access_code="correct",
        email_login_enabled=True, smtp_host="smtp.test", smtp_port=465,
        smtp_username=None, smtp_password=None, smtp_sender="sender@example.test",
        admin_access_code="admin-correct")


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def auth_parts():
    redis = FakeRedis()
    store = RedisAuthStore(redis, namespace="agent_harness:test:unit")
    sent = []
    service = AuthService(settings(), FakeRepository(), store,
                          email_sender=lambda address, subject, body: sent.append((address, subject, body)) or True,
                          code_factory=lambda: "123456")
    return service, store, redis, sent


@pytest.mark.anyio
async def test_human_token_is_consumed_once(auth_parts):
    _, store, redis, _ = auth_parts
    redis.values[store.key("human_verified", "once")] = "verified"
    assert await store.consume_human_token("once") is True
    assert await store.consume_human_token("once") is False


@pytest.mark.anyio
async def test_cooldown_is_atomic(auth_parts):
    _, store, _, _ = auth_parts
    assert await store.start_email_cooldown("a@example.test") is True
    assert await store.start_email_cooldown("a@example.test") is False


def test_expired_jwt_is_rejected(auth_parts):
    service, _, _, _ = auth_parts
    user_id = uuid4()
    token = service.issue_token(user_id, "a@example.test", expires_in=timedelta(seconds=-1))
    with pytest.raises(AuthenticationError):
        service.decode_token(token)


def test_signed_jwt_without_expiry_is_rejected(auth_parts):
    service, _, _, _ = auth_parts
    token = jwt.encode({"sub": str(uuid4()), "email": "a@example.test", "role": "user"},
                       service.settings.jwt_secret, algorithm=service.settings.jwt_algorithm)
    with pytest.raises(AuthenticationError):
        service.decode_token(token)


def test_smtp_sender_uses_configured_transport_without_exposing_credentials(monkeypatch):
    calls = []

    class SMTP:
        def __init__(self, host, port, timeout):
            calls.append(("connect", host, port, timeout))

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def login(self, username, password):
            calls.append(("login", username, password))

        def send_message(self, message):
            calls.append(("message", message["To"], message["Subject"], message.get_content()))

    configuration = settings()
    configuration = ServiceSettings(**{
        **configuration.__dict__, "smtp_username": "sender-user",
        "smtp_password": "smtp-secret", "smtp_sender": "sender@example.test",
    })
    monkeypatch.setattr("agent_harness.auth.service.smtplib.SMTP_SSL", SMTP)
    sender = build_smtp_sender(configuration)
    assert sender is not None
    assert sender("person@example.test", "Login", "code body") is True
    assert calls[0] == ("connect", "smtp.test", 465, 20)
    assert calls[1] == ("login", "sender-user", "smtp-secret")
    assert calls[2][1:3] == ("person@example.test", "Login")


@pytest.mark.anyio
async def test_rejected_recipient_gets_specific_error_and_can_request_again(monkeypatch, auth_parts):
    service, store, redis, _ = auth_parts

    class SMTP:
        def __init__(self, *_args, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def send_message(self, _message):
            raise smtplib.SMTPRecipientsRefused({"person@example.com": (550, b"rejected")})

    monkeypatch.setattr("agent_harness.auth.service.smtplib.SMTP_SSL", SMTP)
    service.email_sender = build_smtp_sender(settings())
    redis.values[store.key("human_verified", "human")] = "verified"
    with pytest.raises(AuthenticationError, match="收件邮箱不存在或无法投递"):
        await service.send_email_code("person@example.com", "human")
    assert await store.get_email_code("person@example.com") is None
    assert await store.start_email_cooldown("person@example.com") is True


@pytest.mark.anyio
async def test_access_visitor_is_stable_and_isolated(auth_parts):
    service, _, _, _ = auth_parts
    first = await service.login_access("correct", "visitor-a-12345678")
    again = await service.login_access("correct", "visitor-a-12345678")
    other = await service.login_access("correct", "visitor-b-12345678")
    assert first.user_id == again.user_id
    assert first.user_id != other.user_id
    with pytest.raises(AuthenticationError):
        await service.login_access("wrong", "visitor-a-12345678")


@pytest.mark.anyio
async def test_admin_access_code_issues_admin_role_without_visitor_identity(auth_parts):
    service, _, _, _ = auth_parts
    response = await service.login_access("admin-correct", "visitor-a-12345678")
    assert response.role == "admin"
    assert response.user_id == UUID("00000000-0000-0000-0000-000000005145")


@pytest.mark.anyio
async def test_email_code_consumes_human_token_and_cannot_be_reused(auth_parts):
    service, store, redis, sent = auth_parts
    redis.values[store.key("human_verified", "human")] = "verified"
    await service.send_email_code("Person@Example.test", "human")
    assert len(sent) == 1
    result = await service.login_email("Person@Example.test", "123456")
    assert result.token_type == "bearer"
    with pytest.raises(AuthenticationError):
        await service.login_email("Person@Example.test", "123456")


@pytest.mark.anyio
async def test_wrong_email_code_can_be_corrected_within_its_validity(auth_parts):
    service, store, _, _ = auth_parts
    await store.save_email_code("retry@example.test", "123456")
    with pytest.raises(AuthenticationError, match="验证码不正确"):
        await service.login_email("retry@example.test", "654321")
    assert await store.get_email_code("retry@example.test") == "123456"
    result = await service.login_email("retry@example.test", "123456")
    assert result.token_type == "bearer"
    assert await store.get_email_code("retry@example.test") is None


@pytest.mark.anyio
async def test_short_email_code_gives_clear_error_without_consuming_code(auth_parts):
    service, store, _, _ = auth_parts
    await store.save_email_code("short@example.test", "123456")
    with pytest.raises(AuthenticationError, match="请输入 6 位数字验证码"):
        await service.login_email("short@example.test", "123")
    assert await store.get_email_code("short@example.test") == "123456"


@pytest.mark.anyio
async def test_retries_are_bounded_before_email_code_is_invalidated(auth_parts):
    service, store, _, _ = auth_parts
    await store.save_email_code("limited@example.test", "123456")
    for _ in range(4):
        with pytest.raises(AuthenticationError, match="验证码不正确"):
            await service.login_email("limited@example.test", "654321")
    assert await store.get_email_code("limited@example.test") == "123456"
    with pytest.raises(AuthenticationError, match="错误次数过多"):
        await service.login_email("limited@example.test", "654321")
    assert await store.get_email_code("limited@example.test") is None


@pytest.mark.anyio
async def test_email_code_is_consumed_only_once_even_with_concurrent_login(auth_parts):
    service, store, _, _ = auth_parts
    await store.save_email_code("atomic@example.test", "123456")
    results = await asyncio.gather(
        service.login_email("atomic@example.test", "123456"),
        service.login_email("atomic@example.test", "123456"),
        return_exceptions=True,
    )
    assert sum(isinstance(result, AuthenticationError) for result in results) == 1
    assert sum(hasattr(result, "access_token") for result in results) == 1


@pytest.mark.anyio
async def test_email_code_message_uses_readable_med_evidence_format(auth_parts):
    service, store, redis, sent = auth_parts
    redis.values[store.key("human_verified", "human")] = "verified"
    await service.send_email_code("person@example.test", "human")
    assert sent[0][1] == "Agent Harness 登录验证码"
    assert "\n\n123456\n\n" in sent[0][2]
    assert "两分钟内有效，请勿泄露给他人" in sent[0][2]


def test_short_email_code_http_response_is_actionable(auth_parts):
    service, _, _, _ = auth_parts
    app = FastAPI()
    app.state.auth_service = service
    app.include_router(create_auth_router())
    response = TestClient(app).post("/api/auth/login/email", json={
        "email": "person@example.com", "code": "123",
    })
    assert response.status_code == 400
    assert response.json()["detail"] == "请输入 6 位数字验证码"


@pytest.mark.anyio
async def test_email_failure_removes_code_and_cooldown(auth_parts):
    service, store, redis, _ = auth_parts
    service.email_sender = lambda address, subject, body: False
    redis.values[store.key("human_verified", "human")] = "verified"
    with pytest.raises(AuthenticationError, match="发送失败"):
        await service.send_email_code("a@example.test", "human")
    assert await store.get_email_code("a@example.test") is None
    assert await store.start_email_cooldown("a@example.test") is True


def test_bearer_dependency_recovers_user_and_rejects_missing_token(auth_parts):
    service, _, _, _ = auth_parts
    app = FastAPI()
    app.state.auth_service = service
    app.include_router(create_auth_router())
    client = TestClient(app)

    @app.get("/protected")
    async def protected(user: AuthenticatedUser = Depends(require_user)):
        return {"email": user.email}

    assert client.get("/protected").status_code == 401
    token = service.issue_token(uuid4(), "a@example.test")
    response = client.get("/protected", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    assert response.json()["email"] == "a@example.test"


def test_logout_revokes_only_the_presented_token(auth_parts):
    service, store, redis, _ = auth_parts
    app = FastAPI()
    app.state.auth_service = service
    app.include_router(create_auth_router())

    @app.get("/protected")
    async def protected(user: AuthenticatedUser = Depends(require_user)):
        return {"email": user.email}

    client = TestClient(app)
    user_id = uuid4()
    old_token = service.issue_token(user_id, "a@example.test")
    other_token = service.issue_token(user_id, "a@example.test")
    assert old_token != other_token
    assert client.get("/protected", headers={"Authorization": f"Bearer {old_token}"}).status_code == 200
    response = client.post("/api/auth/logout", headers={"Authorization": f"Bearer {old_token}"})
    assert response.status_code == 204
    assert redis.values[store.revoked_key(old_token)] == "revoked"
    assert old_token not in store.revoked_key(old_token)
    assert client.get("/protected", headers={"Authorization": f"Bearer {old_token}"}).status_code == 401
    assert client.get("/protected", headers={"Authorization": f"Bearer {other_token}"}).status_code == 200


def test_public_auth_configuration_exposes_only_available_login_modes(auth_parts):
    service, _, _, _ = auth_parts
    app = FastAPI()
    app.state.auth_service = service
    app.include_router(create_auth_router())
    client = TestClient(app)

    assert client.get("/api/auth/config").json() == {
        "access_login_enabled": True,
        "email_login_enabled": True,
    }


@pytest.mark.anyio
async def test_real_redis_preserves_atomic_one_time_and_cooldown_contracts():
    """Exercise the production Redis commands without touching another test namespace."""
    redis_url = os.getenv("HARNESS_REDIS_URL")
    if not redis_url:
        pytest.skip("HARNESS_REDIS_URL is required for the real Redis integration check")
    client = from_url(redis_url, decode_responses=True)
    namespace = f"agent_harness:test:{uuid4().hex}"
    store = RedisAuthStore(client, namespace=namespace)
    human_token = "one-time"
    email = "redis-integration@example.test"
    human_key = store.key("human_verified", human_token)
    cooldown_key = store.key("email_cooldown", store.email_id(email))
    email_code_key = store.key("email_code", store.email_id(email))
    email_failures_key = store.key("email_failures", store.email_id(email))
    revoked_token = f"test-token-{uuid4().hex}"
    revoked_key = store.revoked_key(revoked_token)
    try:
        await client.setex(human_key, store.HUMAN_TTL, "verified")
        assert await store.consume_human_token(human_token) is True
        assert await store.consume_human_token(human_token) is False
        assert await store.start_email_cooldown(email) is True
        assert await store.start_email_cooldown(email) is False
        assert 0 < await client.ttl(cooldown_key) <= store.EMAIL_COOLDOWN_TTL
        await store.save_email_code(email, "123456")
        assert await store.verify_email_code(email, "654321") == 1
        assert await client.get(email_code_key) == "123456"
        assert await store.verify_email_code(email, "123456") == 2
        assert await store.verify_email_code(email, "123456") == 0
        await store.save_email_code(email, "123456")
        for _ in range(4):
            assert await store.verify_email_code(email, "654321") == 1
        assert 0 < await client.ttl(email_failures_key) <= store.EMAIL_CODE_TTL
        assert await store.verify_email_code(email, "654321") == 3
        assert await store.get_email_code(email) is None
        assert await store.is_token_revoked(revoked_token) is False
        await store.revoke_token(revoked_token, 30)
        assert await store.is_token_revoked(revoked_token) is True
        assert 0 < await client.ttl(revoked_key) <= 30
    finally:
        await client.delete(human_key, cooldown_key, email_code_key, email_failures_key, revoked_key)
        await store.close()
