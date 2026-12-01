"""定义用户、会话、轮次、事件与记忆的 PostgreSQL 业务表。

应用启动时通过本模块共享的 Base 元数据创建表，随后仓储负责分配轮次和筛选所属用户。模型保留重放游标、运行链接、软删除状态及记忆来源；任务一负责连接，后续认证、编排与 API 模块负责策略。"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from agent_harness.conversations.contracts import JsonObject

if TYPE_CHECKING:
    from agent_harness.research.models import ResearchTask


def utc_now() -> datetime:
    '为应用写入的记录返回带时区的 UTC 时间戳。'
    return datetime.now(UTC)


JSON_DOCUMENT = JSON().with_variant(JSONB, "postgresql")


class Base(DeclarativeBase):
    '仅收集会话服务业务表的元数据。'


class User(Base):
    '表示一个邮箱身份或稳定访问码访客身份。'

    __tablename__ = "users"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False)
    auth_type: Mapped[str] = mapped_column(String(30), default="email", nullable=False)
    visitor_key_hash: Mapped[str | None] = mapped_column(
        String(64), unique=True, nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
    last_login_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )

    conversations: Mapped[list[Conversation]] = relationship(back_populates="user")
    memories: Mapped[list[UserMemory]] = relationship(back_populates="user")
    research_tasks: Mapped[list[ResearchTask]] = relationship(back_populates="user")


class Conversation(Base):
    '持有隔离的轮次序列与可重放公开事件。'

    __tablename__ = "conversations"
    __table_args__ = (
        Index("ix_conversations_user_updated", "user_id", "updated_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id"), index=True, nullable=False
    )
    title: Mapped[str] = mapped_column(String(120), default="新会话", nullable=False)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    summary_through_turn: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    next_turn_number: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="active", nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    checkpoint_deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    user: Mapped[User] = relationship(back_populates="conversations")
    turns: Mapped[list[ChatTurn]] = relationship(back_populates="conversation")
    events: Mapped[list[ConversationEvent]] = relationship(back_populates="conversation")
    research_tasks: Mapped[list[ResearchTask]] = relationship(
        back_populates="conversation"
    )


class ChatTurn(Base):
    '持久保存按顺序幂等分配的用户消息及处理结果。'

    __tablename__ = "chat_turns"
    __table_args__ = (
        UniqueConstraint(
            "conversation_id", "turn_number", name="uq_chat_turn_conversation_number"
        ),
        UniqueConstraint(
            "conversation_id",
            "client_request_id",
            name="uq_chat_turn_conversation_request",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    conversation_id: Mapped[UUID] = mapped_column(
        ForeignKey("conversations.id"), index=True, nullable=False
    )
    turn_number: Mapped[int] = mapped_column(Integer, nullable=False)
    client_request_id: Mapped[str] = mapped_column(String(120), nullable=False)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    route: Mapped[str | None] = mapped_column(String(24), nullable=True)
    route_reason: Mapped[str | None] = mapped_column(String(300), nullable=True)
    capability: Mapped[str | None] = mapped_column(String(120), nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="routing", nullable=False)
    answer: Mapped[str | None] = mapped_column(Text, nullable=True)
    run_id: Mapped[str | None] = mapped_column(String(120), index=True, nullable=True)
    evidence_snapshot: Mapped[list[JsonObject] | None] = mapped_column(
        JSON_DOCUMENT, nullable=True
    )
    execution_summary: Mapped[JsonObject | None] = mapped_column(
        JSON_DOCUMENT, nullable=True
    )
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    question_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
    answer_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )

    conversation: Mapped[Conversation] = relationship(back_populates="turns")
    events: Mapped[list[ConversationEvent]] = relationship(back_populates="turn")
    research_tasks: Mapped[list[ResearchTask]] = relationship(back_populates="turn")


class UserMemory(Base):
    '保留带来源或由账户显式管理（来源为 NULL）的记忆版本。'

    __tablename__ = "user_memories"
    __table_args__ = (
        UniqueConstraint("user_id", "key", "version", name="uq_user_memory_version"),
        Index("ix_user_memories_active", "user_id", "status", "updated_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    key: Mapped[str] = mapped_column(String(120), nullable=False)
    category: Mapped[str] = mapped_column(String(80), nullable=False)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    source_turn_id: Mapped[UUID | None] = mapped_column(ForeignKey("chat_turns.id"), nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="active", nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )

    user: Mapped[User] = relationship(back_populates="memories")


class ConversationEvent(Base):
    '在单调递增游标后保存持久公开事件。'

    __tablename__ = "conversation_events"
    __table_args__ = (
        UniqueConstraint("run_id", "run_event_id", name="uq_conversation_run_event"),
        Index("ix_conversation_events_cursor", "conversation_id", "seq"),
    )

    seq: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    conversation_id: Mapped[UUID] = mapped_column(
        ForeignKey("conversations.id"), nullable=False
    )
    turn_id: Mapped[UUID] = mapped_column(ForeignKey("chat_turns.id"), nullable=False)
    kind: Mapped[str] = mapped_column(String(80), nullable=False)
    payload: Mapped[JsonObject] = mapped_column(JSON_DOCUMENT, nullable=False)
    run_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    run_event_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )

    conversation: Mapped[Conversation] = relationship(back_populates="events")
    turn: Mapped[ChatTurn] = relationship(back_populates="events")
