"""为已完成且有证据支持的研究定义可复用PostgreSQL记录。会话服务管理Base及数据库启动；导入本模块会注册五张通用研究表，并由initialize_conversation_schema在独立项目数据库中创建或校验。投影器在事务中将已成功、经内容指纹核验的任务产物映射为这些记录。只存规范化元数据及有限片段，完整页面正文保留在任务工作区，价格使用Decimal对应的Numeric，不添加商家或商品类别专用字段。"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import DateTime, ForeignKey, Integer, Numeric, String, Text, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column, relationship

from agent_harness.conversations.contracts import JsonObject
from agent_harness.conversations.models import Base, JSON_DOCUMENT, utc_now


class ResearchTask(Base):
    '保存一次会话运行中可复用的研究投影。'

    __tablename__ = "research_tasks"
    __table_args__ = (UniqueConstraint("run_id", name="uq_research_task_run"),)

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), index=True, nullable=False)
    conversation_id: Mapped[UUID] = mapped_column(
        ForeignKey("conversations.id"), index=True, nullable=False
    )
    turn_id: Mapped[UUID] = mapped_column(ForeignKey("chat_turns.id"), nullable=False)
    run_id: Mapped[str] = mapped_column(String(120), nullable=False)
    query: Mapped[str] = mapped_column(Text, nullable=False)
    requested_quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    completed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )

    user: Mapped[object] = relationship("User", back_populates="research_tasks")
    conversation: Mapped[object] = relationship(
        "Conversation", back_populates="research_tasks"
    )
    turn: Mapped[object] = relationship("ChatTurn", back_populates="research_tasks")
    evidence_sources: Mapped[list[EvidenceSource]] = relationship(
        back_populates="research_task", cascade="all, delete-orphan"
    )
    candidates: Mapped[list[ProductCandidate]] = relationship(
        back_populates="research_task", cascade="all, delete-orphan"
    )
    reports: Mapped[list[PurchaseReport]] = relationship(
        back_populates="research_task", cascade="all, delete-orphan"
    )


class EvidenceSource(Base):
    '保留来源标识、核验元数据和大小受限的摘录。'

    __tablename__ = "evidence_sources"
    __table_args__ = (
        UniqueConstraint(
            "research_task_id", "evidence_id", name="uq_evidence_source_task_evidence"
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    research_task_id: Mapped[UUID] = mapped_column(
        ForeignKey("research_tasks.id"), index=True, nullable=False
    )
    evidence_id: Mapped[str] = mapped_column(String(120), nullable=False)
    requested_url: Mapped[str] = mapped_column(Text, nullable=False)
    final_url: Mapped[str] = mapped_column(Text, nullable=False)
    source_status: Mapped[str] = mapped_column(String(24), nullable=False)
    page_title: Mapped[str | None] = mapped_column(Text, nullable=True)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    workspace_path: Mapped[str] = mapped_column(Text, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    excerpt: Mapped[str | None] = mapped_column(Text, nullable=True)
    reading_limitations: Mapped[list[str]] = mapped_column(
        JSON_DOCUMENT, default=list, nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )

    research_task: Mapped[ResearchTask] = relationship(back_populates="evidence_sources")
    candidates: Mapped[list[ProductCandidate]] = relationship(
        back_populates="evidence_source"
    )


class ProductCandidate(Base):
    '保存标准化的候选项及其确定性的纳入决策。'

    __tablename__ = "product_candidates"
    __table_args__ = (
        UniqueConstraint(
            "research_task_id", "ordinal", name="uq_product_candidate_task_ordinal"
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    research_task_id: Mapped[UUID] = mapped_column(
        ForeignKey("research_tasks.id"), index=True, nullable=False
    )
    evidence_source_id: Mapped[UUID] = mapped_column(
        ForeignKey("evidence_sources.id"), nullable=False
    )
    title: Mapped[str] = mapped_column(Text, nullable=False)
    attributes: Mapped[JsonObject] = mapped_column(JSON_DOCUMENT, default=dict, nullable=False)
    decision: Mapped[str] = mapped_column(String(24), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    source_quote: Mapped[str] = mapped_column(Text, nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )

    research_task: Mapped[ResearchTask] = relationship(back_populates="candidates")
    evidence_source: Mapped[EvidenceSource] = relationship(back_populates="candidates")
    price_observations: Mapped[list[PriceObservation]] = relationship(
        back_populates="candidate", cascade="all, delete-orphan"
    )


class PriceObservation(Base):
    '表示针对候选项观察到的精确十进制价格。'

    __tablename__ = "price_observations"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    product_candidate_id: Mapped[UUID] = mapped_column(
        ForeignKey("product_candidates.id"), index=True, nullable=False
    )
    amount: Mapped[Decimal] = mapped_column(Numeric(20, 4), nullable=False)
    currency: Mapped[str] = mapped_column(String(8), nullable=False)
    price_status: Mapped[str] = mapped_column(String(24), nullable=False)
    conditions: Mapped[JsonObject] = mapped_column(JSON_DOCUMENT, default=dict, nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )

    candidate: Mapped[ProductCandidate] = relationship(back_populates="price_observations")


class PurchaseReport(Base):
    '索引本次运行中经核验报告产物的一个不可变版本。'

    __tablename__ = "purchase_reports"
    __table_args__ = (
        UniqueConstraint(
            "research_task_id", "version", name="uq_purchase_report_task_version"
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    research_task_id: Mapped[UUID] = mapped_column(
        ForeignKey("research_tasks.id"), index=True, nullable=False
    )
    json_path: Mapped[str] = mapped_column(Text, nullable=False)
    json_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    markdown_path: Mapped[str] = mapped_column(Text, nullable=False)
    markdown_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    html_path: Mapped[str] = mapped_column(Text, nullable=False)
    html_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    report_status: Mapped[str] = mapped_column(String(24), nullable=False)
    warning: Mapped[str] = mapped_column(Text, nullable=False)
    generated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    schema_version: Mapped[str] = mapped_column(String(40), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )

    research_task: Mapped[ResearchTask] = relationship(back_populates="reports")
