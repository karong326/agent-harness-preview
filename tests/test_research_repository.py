"""Verify the Stage 2 research schema before transactional projection exists.

These tests inspect the real shared SQLAlchemy metadata and exercise the existing
dedicated-database initializer.  They intentionally stop at Task 1's boundary:
repository projection, owner-filtered reads, artifact loading, and HTTP APIs belong
to later tasks in ``2026-09-15-research-persistence.md``.
"""
from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from dotenv import dotenv_values
from sqlalchemy import DateTime, Numeric, UniqueConstraint, Uuid, event, func, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from agent_harness.conversations.models import Base
from agent_harness.conversations.repository import initialize_conversation_schema
from agent_harness.infrastructure.database import Database
from agent_harness.research.models import (
    EvidenceSource,
    PriceObservation,
    ProductCandidate,
    PurchaseReport,
    ResearchTask,
)
from agent_harness.research.repository import (
    EVIDENCE_EXCERPT_MAX_CHARS,
    EvidenceProjection,
    PriceProjection,
    ProductCandidateProjection,
    PurchaseReportProjection,
    ResearchProjection,
    ResearchRepository,
)
from agent_harness.conversations.models import ChatTurn, Conversation, User, utc_now


RESEARCH_TABLES = {
    "research_tasks",
    "evidence_sources",
    "product_candidates",
    "price_observations",
    "purchase_reports",
}
REPOSITORY_ROOT = Path(__file__).resolve().parents[1]


def _postgres_dsn_or_skip() -> str:
    """Reuse the repository's process-then-.env DSN lookup for live regressions."""
    from postgres_support import require_postgres_dsn
    return require_postgres_dsn(REPOSITORY_ROOT)


def _unique_column_sets(table) -> set[frozenset[str]]:
    return {
        frozenset(constraint.columns.keys())
        for constraint in table.constraints
        if isinstance(constraint, UniqueConstraint)
    }


def test_research_models_share_metadata_and_required_unique_constraints():
    assert RESEARCH_TABLES <= set(Base.metadata.tables)
    assert {ResearchTask, EvidenceSource, ProductCandidate, PriceObservation, PurchaseReport}

    assert frozenset({"run_id"}) in _unique_column_sets(ResearchTask.__table__)
    assert frozenset({"research_task_id", "evidence_id"}) in _unique_column_sets(
        EvidenceSource.__table__
    )
    assert frozenset({"research_task_id", "ordinal"}) in _unique_column_sets(
        ProductCandidate.__table__
    )
    assert frozenset({"research_task_id", "version"}) in _unique_column_sets(
        PurchaseReport.__table__
    )


def test_research_schema_uses_uuid_foreign_keys_numeric_prices_and_timezone_timestamps():
    task = ResearchTask.__table__
    assert isinstance(task.c.id.type, Uuid)
    assert {
        (column.name, next(iter(column.foreign_keys)).target_fullname)
        for column in (task.c.user_id, task.c.conversation_id, task.c.turn_id)
    } == {
        ("user_id", "users.id"),
        ("conversation_id", "conversations.id"),
        ("turn_id", "chat_turns.id"),
    }

    for model in (EvidenceSource, ProductCandidate, PriceObservation, PurchaseReport):
        assert isinstance(model.__table__.c.id.type, Uuid)
    assert isinstance(EvidenceSource.__table__.c.research_task_id.type, Uuid)
    assert isinstance(ProductCandidate.__table__.c.research_task_id.type, Uuid)
    assert isinstance(ProductCandidate.__table__.c.evidence_source_id.type, Uuid)
    assert isinstance(PriceObservation.__table__.c.product_candidate_id.type, Uuid)
    assert isinstance(PurchaseReport.__table__.c.research_task_id.type, Uuid)

    amount = PriceObservation.__table__.c.amount
    assert isinstance(amount.type, Numeric)
    assert amount.type.asdecimal is True

    timestamp_columns = {
        "research_tasks": {"created_at", "updated_at", "completed_at"},
        "evidence_sources": {"created_at", "observed_at"},
        "product_candidates": {"created_at"},
        "price_observations": {"created_at", "observed_at"},
        "purchase_reports": {"created_at", "generated_at"},
    }
    for table_name, column_names in timestamp_columns.items():
        table = Base.metadata.tables[table_name]
        for column_name in column_names:
            column_type = table.c[column_name].type
            assert isinstance(column_type, DateTime)
            assert column_type.timezone is True


def test_research_relationships_cover_ownership_and_child_records():
    assert ResearchTask.user.property.back_populates == "research_tasks"
    assert ResearchTask.conversation.property.back_populates == "research_tasks"
    assert ResearchTask.turn.property.back_populates == "research_tasks"
    assert ResearchTask.evidence_sources.property.back_populates == "research_task"
    assert ResearchTask.candidates.property.back_populates == "research_task"
    assert ResearchTask.reports.property.back_populates == "research_task"
    assert ProductCandidate.evidence_source.property.back_populates == "candidates"
    assert PriceObservation.candidate.property.back_populates == "price_observations"


def test_initializer_creates_research_tables_in_shared_dedicated_database(tmp_path):
    async def exercise() -> None:
        database = Database(f"sqlite+aiosqlite:///{tmp_path / 'research.sqlite'}")
        try:
            await initialize_conversation_schema(database)
            async with database.engine.connect() as connection:
                names = await connection.run_sync(
                    lambda sync: set(inspect(sync).get_table_names())
                )
            assert RESEARCH_TABLES <= names
        finally:
            await database.close()

    asyncio.run(exercise())


def test_initializer_rejects_existing_schema_missing_research_tables(tmp_path):
    async def exercise() -> None:
        database = Database(f"sqlite+aiosqlite:///{tmp_path / 'legacy.sqlite'}")
        try:
            legacy_names = {
                "users",
                "conversations",
                "chat_turns",
                "user_memories",
                "conversation_events",
            }
            async with database.engine.begin() as connection:
                for table in Base.metadata.sorted_tables:
                    if table.name in legacy_names:
                        await connection.run_sync(table.create)
            with pytest.raises(ValueError, match='缺少会话表'):
                await initialize_conversation_schema(database)
        finally:
            await database.close()

    asyncio.run(exercise())


def _projection(*, run_id: str = "research-run-1", excerpt: str = "quoted source") -> ResearchProjection:
    observed_at = datetime(2026, 9, 16, tzinfo=UTC)
    return ResearchProjection(
        run_id=run_id,
        query="DDR5 32GB",
        requested_quantity=200,
        status="research_only",
        completed_at=observed_at,
        evidence_sources=[
            EvidenceProjection(
                evidence_id="a" * 32,
                requested_url="https://example.test/requested",
                final_url="https://example.test/product",
                source_status="ok",
                page_title="Example DDR5",
                observed_at=observed_at,
                workspace_path=".evidence/web/example.json",
                sha256="b" * 64,
                excerpt=excerpt,
                reading_limitations=["stock must be confirmed"],
            )
        ],
        candidates=[
            ProductCandidateProjection(
                evidence_id="a" * 32,
                title="Example DDR5 32GB",
                attributes={"generation": "DDR5", "capacity": "32GB"},
                decision="included",
                reason="matches the requested generation and capacity",
                source_quote="Example DDR5 32GB, unit price 699 CNY.",
                quantity=200,
                ordinal=1,
                prices=[
                    PriceProjection(
                        amount=Decimal("699.00"),
                        currency="CNY",
                        price_status="page_displayed",
                        conditions={"promotion": "page price"},
                        observed_at=observed_at,
                    )
                ],
            )
        ],
        reports=[
            PurchaseReportProjection(
                json_path="purchase-list.json",
                json_sha256="c" * 64,
                markdown_path="purchase-report.md",
                markdown_sha256="d" * 64,
                html_path="purchase-report.html",
                html_sha256="e" * 64,
                report_status="research_only",
                warning="Displayed prices require final checkout confirmation.",
                generated_at=observed_at,
                schema_version="1",
                version=1,
            )
        ],
    )


async def _seed_projection_parent(database: Database, *, email: str):
    user = User(email=email, created_at=utc_now(), last_login_at=utc_now())
    async with database.session() as session:
        async with session.begin():
            session.add(user)
            await session.flush()
            conversation = Conversation(user_id=user.id, title="Research", updated_at=utc_now())
            session.add(conversation)
            await session.flush()
            turn = ChatTurn(
                conversation_id=conversation.id,
                turn_number=1,
                client_request_id=f"request-{email}",
                question="research DDR5",
                status="succeeded",
                answer="done",
                question_at=utc_now(),
                answer_at=utc_now(),
                updated_at=utc_now(),
            )
            session.add(turn)
            await session.flush()
            return user, conversation, turn


@pytest.fixture
async def research_repository(tmp_path):
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'research-repository.sqlite'}")
    try:
        await initialize_conversation_schema(database)
        yield ResearchRepository(database), database
    finally:
        await database.close()


@pytest.fixture
async def postgres_research_repository():
    """Use one disposable PostgreSQL schema for the real concurrency regression."""
    dsn = _postgres_dsn_or_skip()
    schema = f"research_concurrency_{uuid4().hex}"
    admin_engine = create_async_engine(dsn, pool_pre_ping=True)
    async with admin_engine.begin() as connection:
        await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    database = Database(dsn)

    @event.listens_for(database.engine.sync_engine, "connect")
    def set_test_search_path(dbapi_connection, _connection_record) -> None:
        dbapi_connection.run_async(
            lambda driver_connection: driver_connection.execute(
                f'SET search_path TO "{schema}"'
            )
        )

    try:
        await initialize_conversation_schema(database)
        yield ResearchRepository(database), database
    finally:
        await database.close()
        async with admin_engine.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await admin_engine.dispose()


@pytest.mark.anyio
async def test_repository_projects_all_records_once_and_uses_decimal_and_bounded_excerpts(
    research_repository,
):
    repository, database = research_repository
    user, conversation, turn = await _seed_projection_parent(database, email="owner@example.test")

    task = await repository.project(
        user.id,
        conversation.id,
        turn.id,
        _projection(excerpt="x" * (EVIDENCE_EXCERPT_MAX_CHARS + 20)),
    )

    assert task.run_id == "research-run-1"
    assert len(task.evidence_sources) == 1
    assert len(task.candidates) == 1
    assert len(task.reports) == 1
    persisted = await repository.get_task(user.id, task.id)
    assert persisted is not None
    evidence = persisted.evidence_sources[0]
    candidate = persisted.candidates[0]
    assert evidence.excerpt == "x" * EVIDENCE_EXCERPT_MAX_CHARS
    assert candidate.price_observations[0].amount == Decimal("699.0000")
    assert len(persisted.reports) == 1


@pytest.mark.anyio
async def test_repository_replay_of_same_run_is_idempotent(research_repository):
    repository, database = research_repository
    user, conversation, turn = await _seed_projection_parent(database, email="replay@example.test")
    projection = _projection()

    first = await repository.project(user.id, conversation.id, turn.id, projection)
    replay = await repository.project(user.id, conversation.id, turn.id, projection)

    assert replay.id == first.id
    async with database.session() as session:
        assert await session.scalar(select(func.count()).select_from(ResearchTask)) == 1
        assert await session.scalar(select(func.count()).select_from(EvidenceSource)) == 1
        assert await session.scalar(select(func.count()).select_from(ProductCandidate)) == 1
        assert await session.scalar(select(func.count()).select_from(PriceObservation)) == 1
        assert await session.scalar(select(func.count()).select_from(PurchaseReport)) == 1


@pytest.mark.anyio
async def test_repository_propagates_non_run_integrity_errors_and_rolls_back(research_repository):
    repository, database = research_repository
    user, conversation, turn = await _seed_projection_parent(database, email="integrity@example.test")
    projection = _projection()
    duplicate_evidence = projection.evidence_sources[0]
    invalid = projection.model_copy(
        update={"evidence_sources": [duplicate_evidence, duplicate_evidence]}
    )

    with pytest.raises(IntegrityError):
        await repository.project(user.id, conversation.id, turn.id, invalid)

    async with database.session() as session:
        assert await session.scalar(select(func.count()).select_from(ResearchTask)) == 0


@pytest.mark.anyio
async def test_repository_conflicting_run_ownership_rolls_back_without_mutating_existing_data(
    research_repository,
):
    repository, database = research_repository
    owner, conversation, turn = await _seed_projection_parent(database, email="owner-conflict@example.test")
    intruder, intruder_conversation, intruder_turn = await _seed_projection_parent(
        database, email="intruder-conflict@example.test"
    )
    original = await repository.project(owner.id, conversation.id, turn.id, _projection())

    with pytest.raises(ValueError, match='属于其他用户'):
        await repository.project(
            intruder.id,
            intruder_conversation.id,
            intruder_turn.id,
            _projection(),
        )

    fetched = await repository.get_task(owner.id, original.id)
    assert fetched is not None
    assert fetched.user_id == owner.id
    assert await repository.get_task(intruder.id, original.id) is None
    assert [item.id for item in await repository.list_tasks(owner.id, conversation.id)] == [original.id]


@pytest.mark.anyio
async def test_repository_reads_are_owner_scoped_and_hide_soft_deleted_conversations(
    research_repository,
):
    repository, database = research_repository
    owner, conversation, turn = await _seed_projection_parent(database, email="hidden@example.test")
    other, _, _ = await _seed_projection_parent(database, email="other@example.test")
    task = await repository.project(owner.id, conversation.id, turn.id, _projection())

    assert await repository.get_task(other.id, task.id) is None
    async with database.session() as session:
        async with session.begin():
            row = await session.get(Conversation, conversation.id)
            assert row is not None
            row.deleted_at = utc_now()
    assert await repository.get_task(owner.id, task.id) is None
    assert await repository.list_tasks(owner.id, conversation.id) == []


@pytest.mark.anyio
async def test_postgres_concurrent_same_run_projection_is_one_idempotent_record_set(
    postgres_research_repository,
):
    """A real concurrent replay must not leak an IntegrityError or duplicate children."""
    repository, database = postgres_research_repository
    user, conversation, turn = await _seed_projection_parent(database, email="race@example.test")
    projection = _projection(run_id="same-run-concurrently")

    first, second = await asyncio.gather(
        repository.project(user.id, conversation.id, turn.id, projection),
        repository.project(user.id, conversation.id, turn.id, projection),
    )

    assert first.id == second.id
    async with database.session() as session:
        assert await session.scalar(select(func.count()).select_from(ResearchTask)) == 1
        assert await session.scalar(select(func.count()).select_from(EvidenceSource)) == 1
        assert await session.scalar(select(func.count()).select_from(ProductCandidate)) == 1
        assert await session.scalar(select(func.count()).select_from(PriceObservation)) == 1
        assert await session.scalar(select(func.count()).select_from(PurchaseReport)) == 1


@pytest.mark.anyio
async def test_postgres_concurrent_different_turns_conflict_at_run_reservation(
    postgres_research_repository,
):
    """Distinct parent row locks must not conceal the run_id ownership conflict."""
    repository, database = postgres_research_repository
    user, conversation, first_turn = await _seed_projection_parent(
        database, email="reservation-race@example.test"
    )
    async with database.session() as session:
        async with session.begin():
            second_turn = ChatTurn(
                conversation_id=conversation.id,
                turn_number=2,
                client_request_id="second-reservation-request",
                question="same Run ID from another valid turn",
                status="succeeded",
                answer="done",
                question_at=utc_now(),
                answer_at=utc_now(),
                updated_at=utc_now(),
            )
            session.add(second_turn)
            await session.flush()

    projection = _projection(run_id="same-run-different-turns")
    results = await asyncio.gather(
        repository.project(user.id, conversation.id, first_turn.id, projection),
        repository.project(user.id, conversation.id, second_turn.id, projection),
        return_exceptions=True,
    )

    successes = [result for result in results if isinstance(result, ResearchTask)]
    conflicts = [result for result in results if isinstance(result, ValueError)]
    assert len(successes) == 1
    assert len(conflicts) == 1
    assert str(conflicts[0]) == "该研究运行属于其他用户"
    async with database.session() as session:
        assert await session.scalar(select(func.count()).select_from(ResearchTask)) == 1
        assert await session.scalar(select(func.count()).select_from(EvidenceSource)) == 1
        assert await session.scalar(select(func.count()).select_from(ProductCandidate)) == 1
        assert await session.scalar(select(func.count()).select_from(PriceObservation)) == 1
        assert await session.scalar(select(func.count()).select_from(PurchaseReport)) == 1
