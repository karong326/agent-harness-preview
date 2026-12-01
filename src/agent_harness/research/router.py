"""对已持久化研究提供有限且按所属用户过滤的读取视图。本路由位于证据核验投影边界之后，不读取任务工作区，不接受浏览器提供的用户编号；归属来自JWT认证身份，仓储只返回活跃会话。响应仅包含报告元数据和有限证据片段，完整正文、工作区路径、内容指纹及任意候选JSON不对外暴露。"""
from __future__ import annotations

from base64 import urlsafe_b64decode, urlsafe_b64encode
from binascii import Error as BinasciiError
from datetime import datetime
from decimal import Decimal
from typing import Generic, TypeVar
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from agent_harness.auth.contracts import AuthenticatedUser
from agent_harness.auth.router import require_user


TITLE_MAX_CHARS = 512
TEXT_MAX_CHARS = 600
LIMITATION_MAX_CHARS = 160
LIMITATIONS_MAX_ITEMS = 10
EVIDENCE_SOURCES_MAX_ITEMS = 20
CANDIDATES_MAX_ITEMS = 20
REPORTS_MAX_ITEMS = 10
PRICES_MAX_ITEMS = 10
RESEARCH_LIST_DEFAULT_LIMIT = 20
RESEARCH_LIST_MAX_LIMIT = 100
T = TypeVar("T")


class _Response(BaseModel):
    '明确声明响应数据结构，拒绝意外添加的响应字段。'

    model_config = ConfigDict(extra="forbid")


class BoundedCollection(_Response, Generic[T]):
    '明确展示集合数量上限，不静默丢弃记录。'

    items: list[T]
    total: int = Field(ge=0)
    returned: int = Field(ge=0)
    truncated: bool


class ResearchListItemResponse(_Response):
    id: UUID
    conversation_id: UUID
    turn_id: UUID
    run_id: str
    query: str
    requested_quantity: int
    status: str
    completed_at: datetime
    created_at: datetime
    updated_at: datetime
    evidence_count: int
    candidate_count: int
    report_count: int


class ResearchListResponse(_Response):
    '向调用方明确展示列表响应边界的游标分页结果。'

    items: list[ResearchListItemResponse]
    total: int = Field(ge=0)
    returned: int = Field(ge=0)
    truncated: bool
    next_cursor: str | None


class EvidenceResponse(_Response):
    evidence_id: str
    requested_url: str
    final_url: str
    source_status: str
    page_title: str | None
    observed_at: datetime
    excerpt: str | None
    reading_limitations: list[str]


class PriceResponse(_Response):
    amount: Decimal
    currency: str
    price_status: str


class CandidateResponse(_Response):
    ordinal: int
    title: str
    decision: str
    reason: str
    quantity: int
    prices: BoundedCollection[PriceResponse]


class ReportResponse(_Response):
    report_status: str
    warning: str
    generated_at: datetime
    schema_version: str
    version: int


class ResearchDetailResponse(ResearchListItemResponse):
    evidence_sources: BoundedCollection[EvidenceResponse]
    candidates: BoundedCollection[CandidateResponse]
    reports: BoundedCollection[ReportResponse]


def research_repository(request: Request):
    '获取应用持有的仓储，不接受客户端提供的后端。'
    value = getattr(request.app.state, "research_repository", None)
    if value is None:
        raise HTTPException(503, "研究历史服务未就绪")
    return value


def _truncate(value: object | None, maximum: int) -> str | None:
    return None if value is None else str(value)[:maximum]


def _list_item(task) -> ResearchListItemResponse:
    return ResearchListItemResponse(
        id=task.id,
        conversation_id=task.conversation_id,
        turn_id=task.turn_id,
        run_id=task.run_id,
        query=_truncate(task.query, TEXT_MAX_CHARS) or "",
        requested_quantity=task.requested_quantity,
        status=task.status,
        completed_at=task.completed_at,
        created_at=task.created_at,
        updated_at=task.updated_at,
        evidence_count=len(task.evidence_sources),
        candidate_count=len(task.candidates),
        report_count=len(task.reports),
    )


def _bounded_collection(values, maximum: int, response_type, projector):
    '最多投影 ``maximum`` 条记录，并明确展示省略的记录数量。'
    source = list(values)
    displayed = source[:maximum]
    return BoundedCollection[response_type](
        items=[projector(value) for value in displayed],
        total=len(source),
        returned=len(displayed),
        truncated=len(source) > len(displayed),
    )


def _evidence_response(item) -> EvidenceResponse:
    return EvidenceResponse(
        evidence_id=item.evidence_id,
        requested_url=_truncate(item.requested_url, TEXT_MAX_CHARS) or "",
        final_url=_truncate(item.final_url, TEXT_MAX_CHARS) or "",
        source_status=item.source_status,
        page_title=_truncate(item.page_title, TITLE_MAX_CHARS),
        observed_at=item.observed_at,
        excerpt=_truncate(item.excerpt, TEXT_MAX_CHARS),
        reading_limitations=[
            _truncate(value, LIMITATION_MAX_CHARS) or ""
            for value in item.reading_limitations[:LIMITATIONS_MAX_ITEMS]
        ],
    )


def _price_response(item) -> PriceResponse:
    return PriceResponse(amount=item.amount, currency=item.currency, price_status=item.price_status)


def _candidate_response(item) -> CandidateResponse:
    return CandidateResponse(
        ordinal=item.ordinal,
        title=_truncate(item.title, TITLE_MAX_CHARS) or "",
        decision=item.decision,
        reason=_truncate(item.reason, TEXT_MAX_CHARS) or "",
        quantity=item.quantity,
        prices=_bounded_collection(
            item.price_observations, PRICES_MAX_ITEMS, PriceResponse, _price_response
        ),
    )


def _report_response(item) -> ReportResponse:
    return ReportResponse(
        report_status=item.report_status,
        warning=_truncate(item.warning, TEXT_MAX_CHARS) or "",
        generated_at=item.generated_at,
        schema_version=item.schema_version,
        version=item.version,
    )


def _detail_item(task) -> ResearchDetailResponse:
    base = _list_item(task).model_dump()
    return ResearchDetailResponse(
        **base,
        evidence_sources=_bounded_collection(
            task.evidence_sources, EVIDENCE_SOURCES_MAX_ITEMS, EvidenceResponse, _evidence_response
        ),
        candidates=_bounded_collection(
            task.candidates, CANDIDATES_MAX_ITEMS, CandidateResponse, _candidate_response
        ),
        reports=_bounded_collection(
            task.reports, REPORTS_MAX_ITEMS, ReportResponse, _report_response
        ),
    )


def _reject_client_user_id(request: Request) -> None:
    '尝试覆盖归属信息时直接拒绝，不静默忽略。'
    if "user_id" in request.query_params:
        raise HTTPException(422, 'user_id 由认证身份确定')


def _encode_cursor(cursor: tuple[datetime, UUID]) -> str:
    created_at, task_id = cursor
    payload = f"{created_at.isoformat()}|{task_id}".encode()
    return urlsafe_b64encode(payload).decode().rstrip("=")


def _decode_cursor(value: str | None) -> tuple[datetime, UUID] | None:
    if value is None:
        return None
    try:
        payload = urlsafe_b64decode(value + "=" * (-len(value) % 4)).decode()
        created_at, task_id = payload.rsplit("|", maxsplit=1)
        return datetime.fromisoformat(created_at), UUID(task_id)
    except (BinasciiError, UnicodeDecodeError, ValueError):
        raise HTTPException(422, '游标无效') from None


def create_research_router() -> APIRouter:
    '构建以已认证身份为依据的研究历史接口。'
    router = APIRouter(prefix="/api/research", tags=["research"])

    @router.get("", response_model=ResearchListResponse)
    async def list_research(
        conversation_id: UUID,
        limit: int = Query(RESEARCH_LIST_DEFAULT_LIMIT, ge=1, le=RESEARCH_LIST_MAX_LIMIT),
        cursor: str | None = None,
        _no_client_owner: None = Depends(_reject_client_user_id),
        user: AuthenticatedUser = Depends(require_user),
        repo=Depends(research_repository),
    ):
        page = await repo.list_tasks_page(user.id, conversation_id, limit, _decode_cursor(cursor))
        return ResearchListResponse(
            items=[_list_item(task) for task in page.items],
            total=page.total,
            returned=len(page.items),
            truncated=page.truncated,
            next_cursor=_encode_cursor(page.next_cursor) if page.next_cursor else None,
        )

    @router.get("/{task_id}", response_model=ResearchDetailResponse)
    async def research_detail(
        task_id: UUID,
        _no_client_owner: None = Depends(_reject_client_user_id),
        user: AuthenticatedUser = Depends(require_user),
        repo=Depends(research_repository),
    ):
        task = await repo.get_task(user.id, task_id)
        if task is None:
            raise HTTPException(404, '未找到研究任务')
        return _detail_item(task)

    return router
