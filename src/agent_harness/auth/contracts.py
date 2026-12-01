"""定义经过验证的认证请求、响应与身份契约。

FastAPI 路由使用这些 Pydantic 模型验证不可信浏览器输入；service 返回 TokenResponse，router 注入 AuthenticatedUser。契约不包含数据库、Redis、SMTP 或模型领域行为。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from email_validator import EmailNotValidError, validate_email
from pydantic import BaseModel, ConfigDict, Field, field_validator


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


@dataclass(frozen=True)
class AuthenticatedUser:
    id: UUID
    email: str
    role: Literal["user", "admin"] = "user"


class TokenResponse(Strict):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    role: Literal["user", "admin"] = "user"
    user_id: UUID


class EmailRequest(Strict):
    email: str = Field(min_length=3, max_length=320)

    @field_validator("email")
    @classmethod
    def valid_email(cls, value: str) -> str:
        candidate = value.strip()
        try:
            validate_email(candidate, check_deliverability=False)
        except EmailNotValidError as exc:
            raise ValueError("邮箱格式不正确") from exc
        return candidate


class HumanTokenRequest(Strict):
    human_token: str = Field(min_length=1, max_length=200)


class EmailCodeRequest(EmailRequest, HumanTokenRequest):
    pass


class EmailLoginRequest(EmailRequest):
    code: str = Field(min_length=1, max_length=12)


class HumanCheckRequest(Strict):
    challenge_id: str = Field(min_length=1, max_length=200)
    answer: str = Field(min_length=1, max_length=20)


class AccessLoginRequest(HumanTokenRequest):
    access_code: str = Field(min_length=1, max_length=200)
    visitor_id: str = Field(min_length=16, max_length=200)
