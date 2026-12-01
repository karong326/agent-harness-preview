"""在所属用户范围内，以单一数据库事务保存已完成的研究投影。本模块位于任务投影器下层，不读取工作区，不启动Agent任务；调用方提供已校验、有界的研究数据和认证会话身份。仓储核对归属，在一次事务中写入所有研究表，同一run_id重放不重复写入。后续阶段负责映射产物和通过HTTP暴露按用户过滤的读取。"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, func, insert, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import selectinload

from agent_harness.conversations.models import ChatTurn, Conversation
from agent_harness.infrastructure.database import Database
from agent_harness.research.models import (
    EvidenceSource,
    PriceObservation,
    ProductCandidate,
    PurchaseReport,
    ResearchTask,
)


EVIDENCE_EXCERPT_MAX_CHARS = 600


@dataclass(frozen=True)
class ResearchTaskPage:
    '按所属用户过滤并使用键集分页的研究任务页。'

    items: list[ResearchTask]
    total: int
    truncated: bool
    next_cursor: tuple[datetime, UUID] | None


class _ProjectionModel(BaseModel):
    '持久化前拒绝未声明类型的投影字段。'

    model_config = ConfigDict(extra="forbid")


class EvidenceProjection(_ProjectionModel):
    evidence_id: str = Field(min_length=1, max_length=120)
    requested_url: str = Field(min_length=1, max_length=4000)
    final_url: str = Field(min_length=1, max_length=4000)
    source_status: str = Field(min_length=1, max_length=24)
    page_title: str | None = Field(default=None, max_length=4000)
    observed_at: datetime
    workspace_path: str = Field(min_length=1, max_length=4000)
    sha256: str = Field(min_length=1, max_length=64)
    excerpt: str | None = None
    reading_limitations: list[str] = Field(default_factory=list, max_length=30)


class PriceProjection(_ProjectionModel):
    amount: Decimal = Field(ge=0, max_digits=20, decimal_places=4)
    currency: str = Field(min_length=1, max_length=8)
    price_status: str = Field(min_length=1, max_length=24)
    conditions: dict[str, object] = Field(default_factory=dict)
    observed_at: datetime


class ProductCandidateProjection(_ProjectionModel):
    evidence_id: str = Field(min_length=1, max_length=120)
    title: str = Field(min_length=1, max_length=4000)
    attributes: dict[str, object] = Field(default_factory=dict)
    decision: str = Field(min_length=1, max_length=24)
    reason: str = Field(min_length=1, max_length=4000)
    source_quote: str = Field(min_length=1, max_length=4000)
    quantity: int = Field(ge=1)
    ordinal: int = Field(ge=0)
    prices: list[PriceProjection] = Field(default_factory=list)


class PurchaseReportProjection(_ProjectionModel):
    json_path: str = Field(min_length=1, max_length=4000)
    json_sha256: str = Field(min_length=1, max_length=64)
    markdown_path: str = Field(min_length=1, max_length=4000)
    markdown_sha256: str = Field(min_length=1, max_length=64)
    html_path: str = Field(min_length=1, max_length=4000)
    html_sha256: str = Field(min_length=1, max_length=64)
    report_status: str = Field(min_length=1, max_length=24)
    warning: str = Field(min_length=1, max_length=4000)
    generated_at: datetime
    schema_version: str = Field(min_length=1, max_length=40)
    version: int = Field(ge=1)


class ResearchProjection(_ProjectionModel):
    '由投影器生成、类型明确的成功运行输入。'

    run_id: str = Field(min_length=1, max_length=120)
    query: str = Field(min_length=1, max_length=4000)
    requested_quantity: int = Field(ge=1)
    status: str = Field(min_length=1, max_length=24)
    completed_at: datetime
    evidence_sources: list[EvidenceProjection] = Field(default_factory=list)
    candidates: list[ProductCandidateProjection] = Field(default_factory=list)
    reports: list[PurchaseReportProjection] = Field(default_factory=list)


class ResearchRepository:
    '仅通过已认证的归属信息读写研究记录。'

    def __init__(self, database: Database):
        self.database = database

    async def project(
        self,
        user_id: UUID,
        conversation_id: UUID,
        turn_id: UUID,
        projection: ResearchProjection,
    ) -> ResearchTask:
        """创建完整投影，或返回完全相同的既有重放结果。父级校验与子表写入在同一事务内完成；run_id属于其他会话或用户时视为硬冲突，不更新任何现有记录。"""
        async with self.database.session() as session:
            async with session.begin():
                parent = await session.scalar(
                    select(ChatTurn)
                    .join(Conversation)
                    .where(
                        ChatTurn.id == turn_id,
                        ChatTurn.conversation_id == conversation_id,
                        Conversation.user_id == user_id,
                        Conversation.deleted_at.is_(None),
                    )
                    .with_for_update()
                )
                if parent is None:
                    raise ValueError('研究投影的父级记录不属于当前用户')

                task_id = await session.scalar(
                    self._task_insert_statement(
                        session, user_id, conversation_id, turn_id, projection
                    )
                )
                if task_id is None:
                    existing = await session.scalar(
                        self._task_statement()
                        .where(ResearchTask.run_id == projection.run_id)
                        .with_for_update()
                    )
                    if existing is None:
                        raise RuntimeError('运行标识冲突后未找到已有研究任务')
                    if (
                        existing.user_id != user_id
                        or existing.conversation_id != conversation_id
                        or existing.turn_id != turn_id
                    ):
                        raise ValueError('该研究运行属于其他用户')
                    return existing

                task = await session.scalar(
                    self._task_statement().where(ResearchTask.id == task_id)
                )
                if task is None:
                    raise RuntimeError('无法重新加载已插入的研究任务')

                sources: dict[str, EvidenceSource] = {}
                for source_input in projection.evidence_sources:
                    source = EvidenceSource(
                        research_task_id=task.id,
                        evidence_id=source_input.evidence_id,
                        requested_url=source_input.requested_url,
                        final_url=source_input.final_url,
                        source_status=source_input.source_status,
                        page_title=source_input.page_title,
                        observed_at=source_input.observed_at,
                        workspace_path=source_input.workspace_path,
                        sha256=source_input.sha256,
                        excerpt=self._bounded_excerpt(source_input.excerpt),
                        reading_limitations=source_input.reading_limitations,
                    )
                    session.add(source)
                    sources[source_input.evidence_id] = source
                await session.flush()

                for candidate_input in projection.candidates:
                    source = sources.get(candidate_input.evidence_id)
                    if source is None:
                        raise ValueError('候选项引用了当前投影之外的证据')
                    candidate = ProductCandidate(
                        research_task_id=task.id,
                        evidence_source_id=source.id,
                        title=candidate_input.title,
                        attributes=candidate_input.attributes,
                        decision=candidate_input.decision,
                        reason=candidate_input.reason,
                        source_quote=candidate_input.source_quote,
                        quantity=candidate_input.quantity,
                        ordinal=candidate_input.ordinal,
                    )
                    session.add(candidate)
                    await session.flush()
                    for price_input in candidate_input.prices:
                        session.add(
                            PriceObservation(
                                product_candidate_id=candidate.id,
                                amount=price_input.amount,
                                currency=price_input.currency,
                                price_status=price_input.price_status,
                                conditions=price_input.conditions,
                                observed_at=price_input.observed_at,
                            )
                        )

                for report_input in projection.reports:
                    session.add(
                        PurchaseReport(
                            research_task_id=task.id,
                            json_path=report_input.json_path,
                            json_sha256=report_input.json_sha256,
                            markdown_path=report_input.markdown_path,
                            markdown_sha256=report_input.markdown_sha256,
                            html_path=report_input.html_path,
                            html_sha256=report_input.html_sha256,
                            report_status=report_input.report_status,
                            warning=report_input.warning,
                            generated_at=report_input.generated_at,
                            schema_version=report_input.schema_version,
                            version=report_input.version,
                        )
                    )
                await session.flush()
                return await session.scalar(
                    self._task_statement()
                    .execution_options(populate_existing=True)
                    .where(ResearchTask.id == task.id)
                ) or task

    async def get_task(self, user_id: UUID, task_id: UUID) -> ResearchTask | None:
        '仅在任务所属会话活跃且归当前用户所有时返回该任务。'
        async with self.database.session() as session:
            return await session.scalar(
                self._task_statement()
                .join(Conversation)
                .where(
                    ResearchTask.id == task_id,
                    ResearchTask.user_id == user_id,
                    Conversation.user_id == user_id,
                    Conversation.deleted_at.is_(None),
                )
            )

    async def list_tasks(
        self,
        user_id: UUID,
        conversation_id: UUID,
    ) -> list[ResearchTask]:
        """为内部调用方保留原仓储列表接口。HTTP路由使用有数量限制的list_tasks_page；旧辅助方法继续供已有服务与测试使用。"""
        page = await self.list_tasks_page(user_id, conversation_id, limit=1_000_000)
        return page.items

    async def list_tasks_page(
        self,
        user_id: UUID,
        conversation_id: UUID,
        limit: int,
        cursor: tuple[datetime, UUID] | None = None,
    ) -> ResearchTaskPage:
        '使用稳定的时间顺序键集，列出活跃会话中所属用户的研究记录。'
        filters = (
            ResearchTask.user_id == user_id,
            ResearchTask.conversation_id == conversation_id,
            Conversation.user_id == user_id,
            Conversation.deleted_at.is_(None),
        )
        async with self.database.session() as session:
            total = await session.scalar(
                select(func.count(ResearchTask.id)).join(Conversation).where(*filters)
            )
            statement = self._task_statement().join(Conversation).where(*filters)
            if cursor is not None:
                created_at, task_id = cursor
                statement = statement.where(
                    or_(
                        ResearchTask.created_at > created_at,
                        and_(ResearchTask.created_at == created_at, ResearchTask.id > task_id),
                    )
                )
            rows = await session.scalars(
                statement.order_by(ResearchTask.created_at.asc(), ResearchTask.id.asc()).limit(limit + 1)
            )
            visible = list(rows.unique())
            items = visible[:limit]
            truncated = len(visible) > limit
            next_cursor = (items[-1].created_at, items[-1].id) if truncated else None
            return ResearchTaskPage(
                items=items,
                total=total or 0,
                truncated=truncated,
                next_cursor=next_cursor,
            )

    @staticmethod
    def _bounded_excerpt(value: str | None) -> str | None:
        return value[:EVIDENCE_EXCERPT_MAX_CHARS] if value is not None else None

    @staticmethod
    def _task_statement():
        return select(ResearchTask).options(
            selectinload(ResearchTask.evidence_sources),
            selectinload(ResearchTask.candidates).selectinload(ProductCandidate.price_observations),
            selectinload(ResearchTask.reports),
        )

    @staticmethod
    def _task_insert_statement(
        session,
        user_id: UUID,
        conversation_id: UUID,
        turn_id: UUID,
        projection: ResearchProjection,
    ):
        '以原子操作占用 ``run_id``，不吞掉无关冲突。'
        values = {
            "user_id": user_id,
            "conversation_id": conversation_id,
            "turn_id": turn_id,
            "run_id": projection.run_id,
            "query": projection.query,
            "requested_quantity": projection.requested_quantity,
            "status": projection.status,
            "completed_at": projection.completed_at,
        }
        # 支持的服务和测试数据库方言均只处理 run_id 唯一约束。
        # 子记录唯一约束及其他完整性错误仍由外层事务正常抛出。
        dialect_name = session.bind.dialect.name if session.bind is not None else ""
        statement = (
            pg_insert(ResearchTask)
            if dialect_name == "postgresql"
            else sqlite_insert(ResearchTask)
            if dialect_name == "sqlite"
            else insert(ResearchTask)
        ).values(**values)
        if dialect_name in {"postgresql", "sqlite"}:
            statement = statement.on_conflict_do_nothing(index_elements=[ResearchTask.run_id])
        return statement.returning(ResearchTask.id)
