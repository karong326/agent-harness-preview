"""验证会话服务配置与异步数据库资源的边界契约。

测试通过隔离进程环境确认调用方指定的 ``.env`` 文件是唯一配置来源，并覆盖访问码
登录、邮件登录及默认值的条件校验。数据库测试不连接外部 PostgreSQL，而是在资源所有者
边界替换 SQLAlchemy 工厂，验证会话上下文和关闭流程；相邻的 API 与 Harness 运行时不在
本任务中装配这些资源。
"""
from __future__ import annotations

import asyncio
import os
from dataclasses import FrozenInstanceError
from pathlib import Path
from unittest.mock import patch

import pytest

import agent_harness.infrastructure.database as database_module
from agent_harness.infrastructure.config import ServiceSettings


SERVICE_ENV_NAMES = (
    "HARNESS_POSTGRES_DSN",
    "HARNESS_DATABASE_NAME",
    "HARNESS_REDIS_URL",
    "HARNESS_JWT_SECRET",
    "HARNESS_ACCESS_LOGIN_ENABLED",
    "HARNESS_ACCESS_CODE",
    "HARNESS_ADMIN_ACCESS_CODE",
    "HARNESS_EMAIL_LOGIN_ENABLED",
    "HARNESS_SMTP_HOST",
    "HARNESS_SMTP_PORT",
    "HARNESS_SMTP_USERNAME",
    "HARNESS_SMTP_PASSWORD",
    "HARNESS_SMTP_SENDER",
)


@pytest.fixture(autouse=True)
def clean_service_environment(monkeypatch, tmp_path):
    """Keep tests independent of the developer's environment and real .env."""
    monkeypatch.chdir(tmp_path)
    for name in SERVICE_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def valid_env(monkeypatch):
    """Install the minimum environment required by default login settings."""
    monkeypatch.setenv("HARNESS_POSTGRES_DSN", "postgresql+asyncpg://db.example/app")
    monkeypatch.setenv("HARNESS_DATABASE_NAME", "app")
    monkeypatch.setenv("HARNESS_REDIS_URL", "redis://cache.example/0")
    monkeypatch.setenv("HARNESS_JWT_SECRET", "test-jwt-secret-0123456789-0123456789")
    monkeypatch.setenv("HARNESS_ACCESS_CODE", "test-access-code")
    monkeypatch.setenv("HARNESS_ADMIN_ACCESS_CODE", "test-admin-code")


def test_access_login_requires_redis_jwt_and_code(monkeypatch):
    for name in (
        "HARNESS_POSTGRES_DSN",
        "HARNESS_REDIS_URL",
        "HARNESS_JWT_SECRET",
        "HARNESS_ACCESS_CODE",
    ):
        monkeypatch.delenv(name, raising=False)

    with pytest.raises(ValueError, match="HARNESS_POSTGRES_DSN"):
        ServiceSettings.from_env(Path(".env"))


def test_smtp_is_not_required_when_email_login_is_disabled(valid_env, monkeypatch):
    monkeypatch.setenv("HARNESS_EMAIL_LOGIN_ENABLED", "false")

    settings = ServiceSettings.from_env(Path(".env"))

    assert settings.email_login_enabled is False
    assert settings.smtp_host is None


def test_from_env_loads_the_explicit_file_independent_of_cwd(tmp_path, monkeypatch):
    config_dir = tmp_path / "selected-harness"
    config_dir.mkdir()
    env_file = config_dir / ".env"
    env_file.write_text(
        "HARNESS_POSTGRES_DSN=postgresql+asyncpg://selected/app\n"
        "HARNESS_DATABASE_NAME=app\n"
        "HARNESS_REDIS_URL=redis://selected/0\n"
        "HARNESS_JWT_SECRET=selected-secret-0123456789-0123456789\n"
        "HARNESS_ACCESS_CODE=selected-code\n"
        "HARNESS_ADMIN_ACCESS_CODE=selected-admin-code\n",
        encoding="utf-8",
    )
    unrelated_dir = tmp_path / "unrelated-cwd"
    unrelated_dir.mkdir()
    (unrelated_dir / ".env").write_text(
        "HARNESS_POSTGRES_DSN=postgresql+asyncpg://wrong/app\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(unrelated_dir)

    with patch.dict(os.environ):
        settings = ServiceSettings.from_env(env_file)

        assert settings.postgres_dsn == "postgresql+asyncpg://selected/app"
        assert settings.redis_url == "redis://selected/0"


def test_email_login_requires_smtp_host_without_disclosing_values(valid_env, monkeypatch):
    monkeypatch.setenv("HARNESS_EMAIL_LOGIN_ENABLED", "true")
    monkeypatch.setenv("HARNESS_SMTP_PASSWORD", "must-not-appear")

    with pytest.raises(ValueError) as error:
        ServiceSettings.from_env(Path(".env"))

    assert str(error.value) == '缺少环境变量 HARNESS_SMTP_HOST'
    assert "must-not-appear" not in str(error.value)


def test_service_rejects_dsn_for_a_different_database_without_disclosing_credentials(valid_env, monkeypatch):
    """A copied DSN must not silently point the conversation service at another project."""
    monkeypatch.setenv("HARNESS_POSTGRES_DSN", "postgresql+asyncpg://owner:private@db.example/other")

    with pytest.raises(ValueError, match="HARNESS_DATABASE_NAME") as error:
        ServiceSettings.from_env(Path(".env"))

    assert 'private' not in str(error.value)


def test_service_requires_an_explicit_database_name(valid_env, monkeypatch):
    """A configured DSN alone is not consent to initialize tables in that database."""
    monkeypatch.delenv("HARNESS_DATABASE_NAME")

    with pytest.raises(ValueError, match="HARNESS_DATABASE_NAME"):
        ServiceSettings.from_env(Path(".env"))


def test_malformed_database_url_does_not_expose_credential(valid_env, monkeypatch):
    """Startup errors must identify the bad key without echoing its raw contents."""
    monkeypatch.setenv("HARNESS_POSTGRES_DSN", "not-a-url-private-credential")

    with pytest.raises(ValueError) as error:
        ServiceSettings.from_env(Path(".env"))

    assert "HARNESS_POSTGRES_DSN" in str(error.value)
    assert "private-credential" not in str(error.value)


def test_direct_service_settings_cannot_skip_database_name_check(valid_env):
    """Non-CLI callers must pass the same database ownership check."""
    settings = ServiceSettings(
        postgres_dsn="postgresql+asyncpg://owner@db.example/app",
        redis_url="redis://cache.example/0", jwt_secret="test-secret",
        jwt_algorithm="HS256", jwt_hours=24, access_login_enabled=True,
        access_code="test-code", email_login_enabled=False, smtp_host=None,
        smtp_port=465, smtp_username=None, smtp_password=None, smtp_sender=None,
    )

    with pytest.raises(ValueError, match="HARNESS_DATABASE_NAME"):
        settings.validate_database_target()


def test_disabled_access_login_uses_service_defaults(valid_env, monkeypatch):
    monkeypatch.setenv("HARNESS_ACCESS_LOGIN_ENABLED", "off")
    monkeypatch.delenv("HARNESS_ACCESS_CODE")
    monkeypatch.delenv("HARNESS_ADMIN_ACCESS_CODE")

    settings = ServiceSettings.from_env(Path(".env"))

    assert settings.access_login_enabled is False
    assert settings.access_code is None
    assert settings.jwt_algorithm == "HS256"
    assert settings.jwt_hours == 24
    assert settings.smtp_port == 465
    with pytest.raises(FrozenInstanceError):
        settings.jwt_hours = 12


def test_database_owns_session_context_and_engine_disposal(monkeypatch):
    events = []

    class FakeEngine:
        async def dispose(self):
            events.append("disposed")

    class FakeSession:
        async def __aenter__(self):
            events.append("entered")
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            events.append("exited")

    fake_engine = FakeEngine()
    monkeypatch.setattr(
        database_module,
        "create_async_engine",
        lambda dsn, **options: fake_engine,
    )
    monkeypatch.setattr(
        database_module,
        "async_sessionmaker",
        lambda engine, **options: FakeSession,
    )

    async def exercise_database():
        database = database_module.Database("postgresql+asyncpg://db.example/app")
        async with database.session() as session:
            assert isinstance(session, FakeSession)
            events.append("yielded")
        await database.close()

    asyncio.run(exercise_database())
    assert events == ["entered", "yielded", "exited", "disposed"]
