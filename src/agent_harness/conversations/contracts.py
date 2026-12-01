"""定义持久会话状态与仓储输入输出共享的类型契约。

模型及仓储方法通过这些别名描述持久化 JSON 载荷和受限生命周期值，避免调用方依赖 SQLAlchemy 内部实现。后续路由、服务与 API 模块可在此基础上构建更丰富的 Pydantic 数据传输对象；认证与 HTTP 验证保留在相邻模块。"""
from __future__ import annotations

from typing import Literal, TypeAlias
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

JsonObject: TypeAlias = dict[str, object]
TurnStatus: TypeAlias = Literal[
    "routing",
    "clarifying",
    "queued",
    "running",
    "waiting",
    "succeeded",
    "failed",
    "cancelled",
]
ConversationStatus: TypeAlias = Literal["active", "deleted"]
MemoryStatus: TypeAlias = Literal["active", "inactive", "deleted"]
RouteMode: TypeAlias = Literal["auto", "chat", "task"]


class Strict(BaseModel):
    '在接收模型或浏览器客户端数据的边界拒绝未声明字段。'

    model_config = ConfigDict(extra="forbid")


class RouteDecision(Strict):
    route: Literal["respond", "clarify", "execute", "continue"]
    reason: str = Field(min_length=1, max_length=300)
    capability: str | None = Field(default=None, max_length=120)
    missing_fields: list[str] = Field(default_factory=list, max_length=20)
    clarification_question: str = Field(default="", max_length=1000)
    task_turn_id: str | None = Field(default=None, max_length=36)


class ActiveRun(Strict):
    turn_id: UUID
    run_id: str
    status: str


class DisplayTurn(Strict):
    id: UUID
    turn_number: int
    question: str
    answer: str | None
    status: str
    run_id: str | None = None
    evidence: list[JsonObject] = Field(default_factory=list)
    task_requirements: JsonObject | None = None
    human_inputs: list[JsonObject] = Field(default_factory=list, max_length=20)


class MemoryView(Strict):
    key: str
    category: str
    value: str
    source_turn_id: UUID | None
    version: int


class ConversationContext(Strict):
    work_state: JsonObject | None = None
    current_work: DisplayTurn | None = None
    summary: str = ""
    recent_turns: list[DisplayTurn] = Field(default_factory=list, max_length=8)
    memories: list[MemoryView] = Field(default_factory=list)
    active_run: ActiveRun | None = None
    task_requirements: JsonObject | None = None
    attachments: dict[str, str] = Field(default_factory=dict)


class MemoryWrite(Strict):
    key: str = Field(min_length=1, max_length=120)
    category: str = Field(min_length=1, max_length=80)
    value: str = Field(min_length=1, max_length=4000)
    source_turn_id: UUID
