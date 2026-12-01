"""加载会话服务独有的环境配置并在启动边界完成条件校验。

调用方从所选 Harness YAML 旁取得明确的 ``.env`` 路径并传给 ``from_env``；本模块
只加载该路径，不根据当前工作目录推断配置。随后它读取 PostgreSQL、Redis、JWT、访问码
和可选 SMTP 设置，返回不可变快照。后续 auth、conversations 与 API 装配模块消费该
快照；现有 runtime 和任务执行配置保持独立。
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy.exc import ArgumentError
from sqlalchemy.engine import make_url


def required(name: str) -> str:
    """返回去除首尾空白的必填环境变量值，缺失时指出变量名。"""
    value = os.getenv(name, "").strip()
    if not value:
        raise ValueError(f"缺少环境变量 {name}")
    return value


def flag(name: str, default: bool) -> bool:
    """读取兼容多种写法的环境布尔值，并保留显式默认值。"""
    raw = os.getenv(name)
    return default if raw is None else raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class ServiceSettings:
    """用于会话持久化与认证的不可变启动配置。"""

    postgres_dsn: str
    redis_url: str
    jwt_secret: str
    jwt_algorithm: str
    jwt_hours: int
    access_login_enabled: bool
    access_code: str | None
    email_login_enabled: bool
    smtp_host: str | None
    smtp_port: int
    smtp_username: str | None
    smtp_password: str | None
    smtp_sender: str | None
    database_name: str | None = None
    admin_access_code: str | None = None

    def validate_database_target(self) -> None:
        """保护所有真实服务入口，包括直接构造配置的入口。"""
        if not self.database_name:
            raise ValueError("缺少环境变量 HARNESS_DATABASE_NAME")
        try:
            configured_database = make_url(self.postgres_dsn).database
        except (ArgumentError, ValueError):
            raise ValueError("HARNESS_POSTGRES_DSN必须是有效的数据库连接地址") from None
        if configured_database != self.database_name:
            raise ValueError("HARNESS_POSTGRES_DSN中的数据库与HARNESS_DATABASE_NAME不一致")

    @classmethod
    def from_env(cls, env_file: Path) -> "ServiceSettings":
        """加载调用方选择的环境文件，并校验已启用的服务功能。"""
        load_dotenv(env_file.resolve(), override=False)
        postgres_dsn = required("HARNESS_POSTGRES_DSN")
        database_name = required("HARNESS_DATABASE_NAME")
        redis_url = required("HARNESS_REDIS_URL")
        jwt_secret = required("HARNESS_JWT_SECRET")
        access_enabled = flag("HARNESS_ACCESS_LOGIN_ENABLED", True)
        email = flag("HARNESS_EMAIL_LOGIN_ENABLED", False)
        access_code = required("HARNESS_ACCESS_CODE") if access_enabled else None
        admin_access_code = required("HARNESS_ADMIN_ACCESS_CODE") if access_enabled else None
        if access_enabled and access_code == admin_access_code:
            raise ValueError("普通访问码与管理员访问码必须不同")
        if len(jwt_secret.encode("utf-8")) < 32:
            raise ValueError("HARNESS_JWT_SECRET 必须至少包含32字节")
        smtp_host = required("HARNESS_SMTP_HOST") if email else None
        settings = cls(
            postgres_dsn,
            redis_url,
            jwt_secret,
            "HS256",
            24,
            access_enabled,
            access_code,
            email,
            smtp_host,
            int(os.getenv("HARNESS_SMTP_PORT", "465")),
            os.getenv("HARNESS_SMTP_USERNAME"),
            os.getenv("HARNESS_SMTP_PASSWORD"),
            os.getenv("HARNESS_SMTP_SENDER"),
            database_name,
            admin_access_code,
        )
        settings.validate_database_target()
        return settings
