"""Exercise the PostgreSQL conversation repository against isolated real schemas.

Each test creates a uniquely named PostgreSQL schema, points the Task 1 ``Database``
session factory at that schema, and removes only that schema during teardown.  The
suite verifies persistence, idempotency, ordering, soft deletion, provenance, and
cross-user isolation.  API authentication and conversation orchestration are left
to their adjacent later-task modules.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotenv import dotenv_values
from sqlalchemy import event, inspect, text
from sqlalchemy.ext.asyncio import create_async_engine

from agent_harness.conversations.repository import (
    ConversationRepository,
    initialize_conversation_schema,
)
from agent_harness.conversations.models import Base
from agent_harness.infrastructure.database import Database


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]


def _postgres_dsn(repository_root: Path = REPOSITORY_ROOT) -> str:
    """Load the test DSN from the process or repository-relative configuration."""
    from postgres_support import resolve_postgres_dsn
    return resolve_postgres_dsn(repository_root)


def test_postgres_dsn_prefers_process_environment(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text(
        "HARNESS_TEST_POSTGRES_DSN=postgresql+asyncpg://file-value/suite\n",
        encoding="utf-8",
    )
    monkeypatch.setenv(
        "HARNESS_TEST_POSTGRES_DSN", "postgresql+asyncpg://process-value/suite"
    )

    assert _postgres_dsn(tmp_path) == "postgresql+asyncpg://process-value/suite"


def test_postgres_dsn_falls_back_to_repository_configuration(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text(
        "HARNESS_TEST_POSTGRES_DSN=postgresql+asyncpg://repository-value/suite\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("HARNESS_TEST_POSTGRES_DSN", raising=False)

    assert _postgres_dsn(tmp_path) == "postgresql+asyncpg://repository-value/suite"


def test_postgres_tests_derive_a_separate_database_and_reject_live_target(tmp_path,monkeypatch):
    monkeypatch.setenv('HARNESS_POSTGRES_DSN','postgresql+asyncpg://localhost/app')
    monkeypatch.delenv('HARNESS_TEST_POSTGRES_DSN',raising=False)
    assert _postgres_dsn(tmp_path)=='postgresql+asyncpg://localhost/app_test'
    monkeypatch.setenv('HARNESS_TEST_POSTGRES_DSN','postgresql+asyncpg://other_user@localhost/app')
    with pytest.raises(ValueError,match='live service'):_postgres_dsn(tmp_path)


@pytest.fixture
def anyio_backend() -> str:
    """Run async integration tests on asyncio, the backend required by asyncpg."""
    return "asyncio"


@pytest.fixture
async def repo() -> ConversationRepository:
    """Yield a repository isolated by a disposable, uniquely named schema."""
    from postgres_support import require_postgres_dsn
    dsn = require_postgres_dsn(REPOSITORY_ROOT)

    schema = f"conversation_test_{uuid4().hex}"
    admin_engine = create_async_engine(str(dsn), pool_pre_ping=True)
    async with admin_engine.begin() as connection:
        await connection.execute(text(f'CREATE SCHEMA "{schema}"'))

    database = Database(str(dsn))

    @event.listens_for(database.engine.sync_engine, "connect")
    def set_test_search_path(dbapi_connection, _connection_record) -> None:
        dbapi_connection.run_async(
            lambda driver_connection: driver_connection.execute(
                f'SET search_path TO "{schema}"'
            )
        )

    repository = ConversationRepository(database)
    try:
        await initialize_conversation_schema(database)
        yield repository
    finally:
        await database.close()
        async with admin_engine.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await admin_engine.dispose()


@pytest.fixture
async def users(repo: ConversationRepository) -> SimpleNamespace:
    """Create two distinct owners through the public email-user operation."""
    alice = await repo.get_or_create_email_user("alice@example.test")
    bob = await repo.get_or_create_email_user("bob@example.test")
    return SimpleNamespace(alice=alice, bob=bob)


@pytest.mark.anyio
async def test_structured_task_requirements_are_atomic_frozen_and_publicly_bounded(repo,users):
    from agent_harness.conversations.router import TurnResponse
    conversation=await repo.create_conversation(users.alice.id)
    summary={'task_requirements':{'objective':'核对文件','inputs':['source.txt'],'outputs':[{'path':'out.txt','condition':'exists'}]},
             '_request_task':{'inputs':{'source.txt':'PRIVATE_INPUT_BODY'}},
             '_planning_request':'只更新费用汇总','_supplied_input_paths':['source.txt']}
    first=await repo.allocate_turn(users.alice.id,conversation.id,'req-task','核对文件',execution_summary=summary)
    retry=await repo.allocate_turn(users.alice.id,conversation.id,'req-task','替换目标',execution_summary={'task_requirements':{'objective':'替换'}})
    assert retry.question==first.question=='核对文件'
    assert retry.execution_summary==summary
    await repo.complete_turn(users.alice.id,first.id,'完成',execution_summary={'status':'succeeded'})
    _,turns,_=await repo.snapshot(users.alice.id,conversation.id)
    assert turns[0].execution_summary['_request_task']==summary['_request_task']
    assert turns[0].execution_summary['_planning_request']=='只更新费用汇总'
    assert turns[0].execution_summary['_supplied_input_paths']==['source.txt']
    public=TurnResponse.model_validate(turns[0]).model_dump(mode='json')
    assert public['execution_summary']['task_requirements']==summary['task_requirements']
    assert 'PRIVATE_INPUT_BODY' not in str(public)


@pytest.mark.anyio
async def test_compiled_intake_freezes_once_and_progress_survives_completion(repo,users):
    conversation=await repo.create_conversation(users.alice.id)
    turn=await repo.allocate_turn(users.alice.id,conversation.id,'freeze-first','目标',
        execution_summary={'_request_requirements':{'objective':'目标'}})
    assert await repo.freeze_task(users.bob.id,turn.id,{'objective':'替换'}, {}) is None
    assert await repo.freeze_task(users.alice.id,turn.id,{'objective':'首次'}, {'outputs':['out.txt']})=={'objective':'首次'}
    assert await repo.freeze_task(users.alice.id,turn.id,{'objective':'再次'}, {})=={'objective':'首次'}
    progress={'stage':'respond','status':'completed','title':'完成','at':'2026-10-09T03:00:00Z'}
    await repo.append_turn_progress(users.bob.id,turn.id,{'title':'错误所有者'})
    await repo.append_turn_progress(users.alice.id,turn.id,progress)
    await repo.complete_turn(users.alice.id,turn.id,'完成',execution_summary={'artifacts':[]})
    stored=await repo.get_owned_turn(users.alice.id,turn.id)
    assert stored.execution_summary['_request_requirements']=={'objective':'目标'}
    assert stored.execution_summary['_request_task']=={'objective':'首次'}
    assert stored.execution_summary['progress']==[progress]


@pytest.mark.anyio
async def test_initializer_is_idempotent_and_creates_only_business_tables(repo):
    await initialize_conversation_schema(repo.database)

    async with repo.database.engine.connect() as connection:
        table_names = await connection.run_sync(
            lambda sync_connection: inspect(sync_connection).get_table_names()
        )

    assert set(table_names) == set(Base.metadata.tables)


@pytest.mark.anyio
async def test_user_lookup_is_idempotent_for_email_and_access_identity(repo):
    first_email = await repo.get_or_create_email_user("  Alice@Example.Test ")
    repeated_email = await repo.get_or_create_email_user("alice@example.test")
    first_access = await repo.get_or_create_access_user("a" * 64)
    repeated_access = await repo.get_or_create_access_user("a" * 64)

    assert first_email.id == repeated_email.id
    assert first_email.email == "alice@example.test"
    assert first_access.id == repeated_access.id
    assert first_access.auth_type == "access_token"
    assert first_access.visitor_key_hash == "a" * 64


@pytest.mark.anyio
async def test_turn_allocation_is_owned_ordered_and_idempotent(repo, users):
    conversation = await repo.create_conversation(users.alice.id)
    first = await repo.allocate_turn(users.alice.id, conversation.id, "req-1", "hello")
    repeated = await repo.allocate_turn(users.alice.id, conversation.id, "req-1", "hello")
    second = await repo.allocate_turn(users.alice.id, conversation.id, "req-2", "again")

    assert first is not None
    assert repeated is not None
    assert second is not None
    assert (first.id, first.turn_number) == (repeated.id, 1)
    assert second.turn_number == 2
    assert await repo.get_owned_conversation(users.bob.id, conversation.id) is None
    assert await repo.allocate_turn(users.bob.id, conversation.id, "req-3", "intrude") is None


@pytest.mark.anyio
async def test_first_question_titles_default_conversation_once(repo, users):
    conversation = await repo.create_conversation(users.alice.id)
    question = "请检查这个 Harness 任务 " + "细节" * 40
    await repo.allocate_turn(users.alice.id, conversation.id, "req-1", question)
    renamed = await repo.get_owned_conversation(users.alice.id, conversation.id)
    assert renamed.title == question[:50]
    await repo.allocate_turn(users.alice.id, conversation.id, "req-2", "第二个问题")
    assert (await repo.get_owned_conversation(users.alice.id, conversation.id)).title == question[:50]

    custom = await repo.create_conversation(users.alice.id, title="自定义标题")
    await repo.allocate_turn(users.alice.id, custom.id, "req-3", "不要覆盖")
    assert (await repo.get_owned_conversation(users.alice.id, custom.id)).title == "自定义标题"


@pytest.mark.anyio
async def test_concurrent_retries_allocate_one_turn(repo, users):
    conversation = await repo.create_conversation(users.alice.id)
    async with repo.database.engine.begin() as connection:
        await connection.execute(
            text(
                """
                CREATE FUNCTION delay_chat_turn_insert() RETURNS trigger AS $$
                BEGIN
                    PERFORM pg_sleep(0.2);
                    RETURN NEW;
                END;
                $$ LANGUAGE plpgsql
                """
            )
        )
        await connection.execute(
            text(
                """
                CREATE TRIGGER delay_chat_turn_insert
                BEFORE INSERT ON chat_turns
                FOR EACH ROW EXECUTE FUNCTION delay_chat_turn_insert()
                """
            )
        )

    first, repeated = await asyncio.gather(
        repo.allocate_turn(users.alice.id, conversation.id, "same-request", "hello"),
        repo.allocate_turn(users.alice.id, conversation.id, "same-request", "hello"),
    )
    next_turn = await repo.allocate_turn(
        users.alice.id, conversation.id, "next-request", "again"
    )

    assert first is not None
    assert repeated is not None
    assert next_turn is not None
    assert first.id == repeated.id
    assert next_turn.turn_number == 2


@pytest.mark.anyio
async def test_conversation_listing_and_soft_delete_are_owner_scoped(repo, users):
    first = await repo.create_conversation(users.alice.id, title="first")
    second = await repo.create_conversation(users.alice.id, title="second")
    await repo.create_conversation(users.bob.id, title="bob-only")

    assert [item.id for item in await repo.list_owned_conversations(users.alice.id)] == [
        second.id,
        first.id,
    ]
    assert await repo.soft_delete(users.bob.id, first.id) is False
    assert await repo.soft_delete(users.alice.id, first.id) is True
    assert await repo.get_owned_conversation(users.alice.id, first.id) is None
    assert [item.id for item in await repo.list_owned_conversations(users.alice.id)] == [
        second.id
    ]
    assert await repo.allocate_turn(users.alice.id, first.id, "late", "hidden") is None


@pytest.mark.anyio
async def test_turn_updates_require_the_conversation_owner(repo, users):
    conversation = await repo.create_conversation(users.alice.id)
    turn = await repo.allocate_turn(users.alice.id, conversation.id, "req-1", "hello")
    assert turn is not None

    assert await repo.set_turn_run(users.bob.id, turn.id, "run-1") is None
    queued = await repo.set_turn_run(users.alice.id, turn.id, "run-1")
    assert queued is not None
    assert (queued.run_id, queued.status) == ("run-1", "queued")
    assert await repo.complete_turn(users.bob.id, turn.id, "stolen") is None

    completed = await repo.complete_turn(
        users.alice.id,
        turn.id,
        "answer",
        evidence_snapshot=[{"source": "fixture"}],
        execution_summary={"verified": True},
    )
    assert completed is not None
    assert completed.answer == "answer"
    assert completed.status == "succeeded"
    assert completed.answer_at is not None
    assert completed.evidence_snapshot == [{"source": "fixture"}]
    assert completed.execution_summary == {"verified": True}


@pytest.mark.anyio
async def test_events_are_ordered_idempotent_and_owner_isolated(repo, users):
    conversation = await repo.create_conversation(users.alice.id)
    turn = await repo.allocate_turn(users.alice.id, conversation.id, "req-1", "hello")
    assert turn is not None

    chat_event = await repo.append_event(
        users.alice.id, conversation.id, turn.id, "answer_delta", {"text": "hello"}
    )
    projected = await repo.append_event(
        users.alice.id,
        conversation.id,
        turn.id,
        "tool",
        {"name": "search"},
        "run-1",
        7,
    )
    repeated = await repo.append_event(
        users.alice.id,
        conversation.id,
        turn.id,
        "tool",
        {"name": "ignored"},
        "run-1",
        7,
    )
    unauthorized = await repo.append_event(
        users.bob.id,
        conversation.id,
        turn.id,
        "tool",
        {"name": "intrude"},
        "run-1",
        7,
    )

    assert chat_event is not None
    assert projected is not None
    assert repeated is not None
    assert unauthorized is None
    assert repeated.seq == projected.seq
    assert [item.seq for item in await repo.events_after(users.alice.id, conversation.id)] == [
        chat_event.seq,
        projected.seq,
    ]
    assert [
        item.seq
        for item in await repo.events_after(
            users.alice.id, conversation.id, after=chat_event.seq
        )
    ] == [projected.seq]
    assert await repo.events_after(users.bob.id, conversation.id) == []


@pytest.mark.anyio
async def test_snapshot_returns_owned_turns_and_replay_cursor(repo, users):
    conversation = await repo.create_conversation(users.alice.id)
    turn = await repo.allocate_turn(users.alice.id, conversation.id, "request-1", "hello")
    assert turn is not None
    first = await repo.append_event(users.alice.id, conversation.id, turn.id, "answer_delta", {"content": "A"})
    assert first is not None

    snapshot = await repo.snapshot(users.alice.id, conversation.id)
    assert snapshot is not None
    item, turns, cursor = snapshot
    assert item.id == conversation.id
    assert [row.id for row in turns] == [turn.id]
    assert turns[0].answer == "A"
    assert cursor == first.seq
    assert (await repo.get_owned_turn(users.alice.id, turn.id)).answer is None
    assert await repo.snapshot(users.bob.id, conversation.id) is None

    human = await repo.append_event(users.alice.id, conversation.id, turn.id, 'human_response',
        {'request_type':'question','decision':'chosen content'})
    assert human is not None
    restored = await repo.snapshot(users.alice.id, conversation.id)
    assert restored[1][0].human_responses == [{'id':human.seq,'request_type':'question','decision':'chosen content'}]
    cursor = human.seq

    next_event = await repo.append_event(users.alice.id, conversation.id, turn.id, "answer_completed", {"status": "succeeded"})
    assert next_event is not None
    assert [event.seq for event in await repo.events_after(users.alice.id, conversation.id, after=cursor)] == [next_event.seq]


@pytest.mark.anyio
async def test_concurrent_appends_commit_in_event_cursor_order(repo, users):
    conversation = await repo.create_conversation(users.alice.id)
    turn = await repo.allocate_turn(users.alice.id, conversation.id, "request-1", "hello")
    assert turn is not None
    async with repo.database.engine.begin() as connection:
        await connection.execute(text("""
            CREATE FUNCTION delay_first_event() RETURNS trigger AS $$
            BEGIN
                IF NEW.kind = 'slow' THEN PERFORM pg_sleep(0.5); END IF;
                RETURN NEW;
            END;
            $$ LANGUAGE plpgsql
        """))
        await connection.execute(text("""
            CREATE TRIGGER delay_first_event BEFORE INSERT ON conversation_events
            FOR EACH ROW EXECUTE FUNCTION delay_first_event()
        """))
    slow = asyncio.create_task(repo.append_event(users.alice.id, conversation.id, turn.id, "slow", {}))
    await asyncio.sleep(0.05)
    fast = asyncio.create_task(repo.append_event(users.alice.id, conversation.id, turn.id, "fast", {}))
    await asyncio.sleep(0.1)
    assert not fast.done(), "the second event must wait for the first conversation lock"
    first, second = await asyncio.gather(slow, fast)
    assert first is not None and second is not None
    assert first.seq < second.seq
    snapshot = await repo.snapshot(users.alice.id, conversation.id)
    assert snapshot is not None
    assert snapshot[2] == second.seq


@pytest.mark.anyio
async def test_run_event_duplicate_lookup_is_scoped_to_owner_and_parent(repo, users):
    alice_first = await repo.create_conversation(users.alice.id)
    alice_first_turn = await repo.allocate_turn(
        users.alice.id, alice_first.id, "alice-first", "hello"
    )
    alice_second = await repo.create_conversation(users.alice.id)
    alice_second_turn = await repo.allocate_turn(
        users.alice.id, alice_second.id, "alice-second", "again"
    )
    bob_conversation = await repo.create_conversation(users.bob.id)
    bob_turn = await repo.allocate_turn(
        users.bob.id, bob_conversation.id, "bob-first", "hello"
    )
    assert alice_first_turn is not None
    assert alice_second_turn is not None
    assert bob_turn is not None

    original = await repo.append_event(
        users.alice.id,
        alice_first.id,
        alice_first_turn.id,
        "tool",
        {"owner": "alice"},
        "shared-run",
        4,
    )
    wrong_parent = await repo.append_event(
        users.alice.id,
        alice_second.id,
        alice_second_turn.id,
        "tool",
        {"owner": "alice-other-parent"},
        "shared-run",
        4,
    )
    wrong_owner = await repo.append_event(
        users.bob.id,
        bob_conversation.id,
        bob_turn.id,
        "tool",
        {"owner": "bob"},
        "shared-run",
        4,
    )

    assert original is not None
    assert wrong_parent is None
    assert wrong_owner is None


@pytest.mark.anyio
async def test_concurrent_run_event_projection_is_idempotent(repo, users):
    conversation = await repo.create_conversation(users.alice.id)
    turn = await repo.allocate_turn(users.alice.id, conversation.id, "req-1", "hello")
    assert turn is not None
    async with repo.database.engine.begin() as connection:
        await connection.execute(
            text(
                """
                CREATE FUNCTION delay_conversation_event_insert() RETURNS trigger AS $$
                BEGIN
                    PERFORM pg_sleep(0.2);
                    RETURN NEW;
                END;
                $$ LANGUAGE plpgsql
                """
            )
        )
        await connection.execute(
            text(
                """
                CREATE TRIGGER delay_conversation_event_insert
                BEFORE INSERT ON conversation_events
                FOR EACH ROW EXECUTE FUNCTION delay_conversation_event_insert()
                """
            )
        )

    first, repeated = await asyncio.gather(
        repo.append_event(
            users.alice.id,
            conversation.id,
            turn.id,
            "tool",
            {"attempt": 1},
            "run-concurrent",
            9,
        ),
        repo.append_event(
            users.alice.id,
            conversation.id,
            turn.id,
            "tool",
            {"attempt": 2},
            "run-concurrent",
            9,
        ),
    )

    assert first is not None
    assert repeated is not None
    assert first.seq == repeated.seq
    assert len(await repo.events_after(users.alice.id, conversation.id)) == 1


@pytest.mark.anyio
async def test_projection_cursor_uses_only_owned_committed_run_events(repo, users):
    """Restart must resume after the last committed source ID, not coalesce old tokens again."""
    conversation = await repo.create_conversation(users.alice.id)
    turn = await repo.allocate_turn(users.alice.id, conversation.id, "cursor-1", "hello")
    assert turn is not None
    assert await repo.last_projected_run_event_id(users.alice.id, conversation.id, "run-1") == 0
    await repo.append_event(users.alice.id, conversation.id, turn.id,
                            "answer_delta", {"content": "A"}, "run-1", 1)
    await repo.append_event(users.alice.id, conversation.id, turn.id,
                            "tool_start", {"tool": "search"}, "run-1", 3)
    assert await repo.last_projected_run_event_id(users.alice.id, conversation.id, "run-1") == 3
    assert await repo.last_projected_run_event_id(users.bob.id, conversation.id, "run-1") == 0
    assert await repo.last_projected_run_event_id(users.alice.id, conversation.id, "run-2") == 0


@pytest.mark.anyio
async def test_research_projection_retry_query_is_owned_and_excludes_successful_replays(repo, users):
    conversation = await repo.create_conversation(users.alice.id)
    pending = await repo.allocate_turn(users.alice.id, conversation.id, "projection-pending", "research")
    complete = await repo.allocate_turn(users.alice.id, conversation.id, "projection-complete", "research")
    assert pending is not None and complete is not None
    await repo.set_turn_run(users.alice.id, pending.id, "run-pending", status="running")
    await repo.set_turn_run(users.alice.id, complete.id, "run-complete", status="running")
    await repo.complete_turn(users.alice.id, pending.id, "verified", status="succeeded")
    await repo.complete_turn(users.alice.id, complete.id, "verified", status="succeeded")
    await repo.append_event(
        users.alice.id, conversation.id, complete.id, "research_projected", {"result": "already_projected"}
    )

    retries = await repo.list_research_projection_retries()

    assert [(owner, turn.id) for owner, turn in retries] == [(users.alice.id, pending.id)]


@pytest.mark.anyio
async def test_event_payload_is_redacted_before_persistence(repo, users, monkeypatch):
    monkeypatch.setenv("HARNESS_API_KEY", "environment-secret-value")
    conversation = await repo.create_conversation(users.alice.id)
    turn = await repo.allocate_turn(users.alice.id, conversation.id, "req-1", "hello")
    assert turn is not None

    event = await repo.append_event(
        users.alice.id,
        conversation.id,
        turn.id,
        "tool",
        {
            "authorization": "Bearer visible-secret",
            "access_token": "visible-token",
            "refresh_token": "visible-refresh-token",
            "postgres_dsn": "postgresql://user:password@database.example/app",
            "db_password": "visible-password",
            "prompt_tokens": 120,
            "completion_tokens": 45,
            "token_count": 165,
            "nested": {
                "message": "prefix environment-secret-value suffix",
                "url": "postgresql://user:password@database.example/app",
                "safe": "visible",
            },
        },
    )
    persisted = await repo.events_after(users.alice.id, conversation.id)

    assert event is not None
    assert len(persisted) == 1
    assert persisted[0].payload == {
        "authorization": "[REDACTED]",
        "access_token": "[REDACTED]",
        "refresh_token": "[REDACTED]",
        "postgres_dsn": "[REDACTED]",
        "db_password": "[REDACTED]",
        "prompt_tokens": 120,
        "completion_tokens": 45,
        "token_count": 165,
        "nested": {
            "message": "prefix [REDACTED] suffix",
            "url": "postgresql://[REDACTED]@database.example/app",
            "safe": "visible",
        },
    }


@pytest.mark.anyio
async def test_memory_has_source_versioning_and_user_isolation(repo, users):
    conversation = await repo.create_conversation(users.alice.id)
    alice_turn = await repo.allocate_turn(
        users.alice.id, conversation.id, "req-1", "remember this"
    )
    assert alice_turn is not None

    first = await repo.save_memory(
        users.alice.id, "budget", "preference", "5000 CNY", alice_turn.id
    )
    second = await repo.save_memory(
        users.alice.id, "budget", "preference", "6000 CNY", alice_turn.id
    )

    assert first is not None
    assert second is not None
    assert second.source_turn_id == alice_turn.id
    assert second.version == 2
    assert [item.value for item in await repo.active_memories(users.alice.id)] == [
        "6000 CNY"
    ]
    assert await repo.active_memories(users.bob.id) == []
    assert (
        await repo.save_memory(
            users.bob.id, "budget", "preference", "stolen", alice_turn.id
        )
        is None
    )


@pytest.mark.anyio
async def test_context_queries_bound_turns_advance_summary_and_isolate_active_run(repo, users):
    conversation = await repo.create_conversation(users.alice.id)
    turns = []
    for number in range(1, 11):
        turn = await repo.allocate_turn(
            users.alice.id, conversation.id, f"req-{number}", f"question-{number}"
        )
        assert turn is not None
        turns.append(turn)
        await repo.complete_turn(users.alice.id, turn.id, f"answer-{number}")

    recent = await repo.recent_completed_turns(users.alice.id, conversation.id, limit=8)
    candidates = await repo.unsummarized_completed_turns(
        users.alice.id, conversation.id, limit=8
    )
    assert [item.turn_number for item in recent] == list(range(3, 11))
    assert [item.turn_number for item in candidates] == list(range(1, 9))
    assert await repo.recent_completed_turns(users.bob.id, conversation.id) == []
    assert await repo.append_summary(
        users.alice.id,
        conversation.id,
        expected_through=0,
        through_turn=8,
        addition="first batch",
    ) is True
    assert await repo.append_summary(
        users.alice.id,
        conversation.id,
        expected_through=0,
        through_turn=8,
        addition="stale overwrite",
    ) is False
    remaining = await repo.unsummarized_completed_turns(
        users.alice.id, conversation.id, limit=8
    )
    assert [item.turn_number for item in remaining] == [9, 10]

    active = await repo.allocate_turn(
        users.alice.id, conversation.id, "req-active", "continue work"
    )
    assert active is not None
    await repo.set_turn_run(users.alice.id, active.id, "run-active", status="running")
    found = await repo.latest_active_run(users.alice.id, conversation.id)
    assert found is not None and found.run_id == "run-active"
    assert await repo.latest_active_run(users.bob.id, conversation.id) is None


@pytest.mark.anyio
async def test_owned_turn_lookup_listing_and_route_fields_are_bounded(repo, users):
    conversation = await repo.create_conversation(users.alice.id)
    turn = await repo.allocate_turn(
        users.alice.id, conversation.id, "route-request", "please research"
    )
    assert turn is not None
    decision = SimpleNamespace(
        route="execute", reason="needs evidence", capability="shopping_research",
        missing_fields=[], task_turn_id=None, ignored="must not persist",
    )
    updated = await repo.set_turn_route(users.alice.id, turn.id, decision)
    assert updated is not None
    assert (updated.route, updated.route_reason, updated.capability, updated.status) == (
        "execute", "needs evidence", "shopping_research", "running",
    )
    assert [item.id for item in await repo.list_owned_turns(users.alice.id, conversation.id)] == [turn.id]
    assert await repo.get_owned_turn(users.alice.id, turn.id, conversation.id) is not None
    assert await repo.get_owned_turn(users.bob.id, turn.id, conversation.id) is None
    assert await repo.list_owned_turns(users.bob.id, conversation.id) == []

@pytest.mark.anyio
async def test_task_followups_keep_root_link_after_completion_and_cannot_cross_conversations(repo,users):
    from agent_harness.conversations.contracts import RouteDecision
    c=await repo.create_conversation(users.alice.id)
    root=await repo.allocate_turn(users.alice.id,c.id,'root','分析订单',execution_summary={'task_requirements':{'objective':'分析订单'}})
    child=await repo.allocate_turn(users.alice.id,c.id,'child','你要什么信息？')
    decision=RouteDecision(route='clarify',reason='确认口径',task_turn_id=str(root.id))
    await repo.set_turn_route(users.alice.id,child.id,decision,status='clarifying')
    await repo.complete_turn(users.alice.id,child.id,'请确认退款口径')
    saved=await repo.get_owned_turn(users.alice.id,child.id)
    assert saved.execution_summary['task_of']['turn_id']==str(root.id)
    follow=await repo.allocate_turn(users.alice.id,c.id,'follow','按实际退款日期')
    await repo.set_turn_route(users.alice.id,follow.id,decision.model_copy(update={'task_turn_id':str(child.id)}))
    assert (await repo.get_owned_turn(users.alice.id,follow.id)).execution_summary['task_of']['turn_id']==str(root.id)
    other=await repo.create_conversation(users.alice.id)
    alien=await repo.allocate_turn(users.alice.id,other.id,'alien','别的任务')
    await repo.set_turn_route(users.alice.id,alien.id,decision)
    assert not (alien.execution_summary or {}).get('task_of')

@pytest.mark.anyio
async def test_work_anchor_survives_chat_window_and_ignores_new_intake(repo,users):
    c=await repo.create_conversation(users.alice.id)
    root=await repo.allocate_turn(users.alice.id,c.id,'root','分析订单',execution_summary={'task_requirements':{'objective':'分析订单'}})
    await repo.complete_turn(users.alice.id,root.id,'调用失败',status='failed')
    for n in range(10):
        t=await repo.allocate_turn(users.alice.id,c.id,f'chat-{n}','补充交流',execution_summary={'task_requirements':{'objective':'补充交流'}})
        from agent_harness.conversations.contracts import RouteDecision
        await repo.set_turn_route(users.alice.id,t.id,RouteDecision(route='respond',reason='查询当前进度'))
        await repo.complete_turn(users.alice.id,t.id,'回复')
    await repo.allocate_turn(users.alice.id,c.id,'routing','正在判断',execution_summary={'task_requirements':{'objective':'正在判断'}})
    assert (await repo.latest_work_turn(users.alice.id,c.id)).id==root.id
    assert await repo.latest_work_turn(users.bob.id,c.id) is None

@pytest.mark.anyio
async def test_pending_clarification_is_owned_single_consume_and_keeps_inputs(repo, users):
    conversation = await repo.create_conversation(users.alice.id)
    raw = {'objective':'Analyse uploaded orders', 'inputs':[{'name':'orders.csv','content':'id,value\n1,5'}]}
    turn = await repo.allocate_turn(users.alice.id, conversation.id, 'pending-test', 'Analyse uploaded orders', execution_summary={'_request_requirements':raw})
    pending = {'id':'question-1','value':{'type':'question','question':'Which refund month?'}}
    await repo.complete_turn(users.alice.id, turn.id, pending['value']['question'], status='waiting', execution_summary={'pending_input':pending})
    assert await repo.consume_clarification(users.bob.id, conversation.id, turn.id, 'question-1', 'paid') is None
    assert await repo.consume_clarification(users.alice.id, conversation.id, turn.id, 'obsolete', 'paid') is None
    results = await asyncio.gather(*[repo.consume_clarification(users.alice.id, conversation.id, turn.id, 'question-1', 'paid') for _ in range(2)])
    assert sum(item is not None for item in results) == 1
    saved = await repo.get_owned_turn(users.alice.id, turn.id)
    assert saved.status == 'routing'
    assert saved.execution_summary['_request_requirements'] == raw
    assert saved.execution_summary['_clarification_answers'][0]['answer'] == 'paid'
    assert saved.execution_summary['_intake_resume_pending'] is True
    await repo.complete_turn(users.alice.id, turn.id, 'done')
    final = await repo.get_owned_turn(users.alice.id, turn.id)
    assert '_intake_resume_pending' not in final.execution_summary
    assert len(await repo.list_owned_turns(users.alice.id, conversation.id)) == 1

@pytest.mark.anyio
async def test_clarification_files_and_constraints_merge_atomically(repo,users):
    from agent_harness.conversations.task_requirements import TaskRequirements
    c=await repo.create_conversation(users.alice.id)
    raw=TaskRequirements(objective='Analyse inventory',inputs={'stock.csv':'old','rules.md':'original'},outputs=[{'path':'report.md'}]).model_dump(mode='json')
    t=await repo.allocate_turn(users.alice.id,c.id,'merge-pending','Analyse inventory',execution_summary={'_request_requirements':raw})
    await repo.complete_turn(users.alice.id,t.id,'Budget?',status='waiting',execution_summary={'pending_input':{'id':'q','value':{'question':'Budget?'}}})
    patch=TaskRequirements(objective='Budget 120000',inputs={'stock.csv':'new'},quality_requirements='Do not order')
    assert await repo.consume_clarification(users.alice.id,c.id,t.id,'stale','answer',requirements=patch) is None
    unchanged=await repo.get_owned_turn(users.alice.id,t.id)
    assert unchanged.execution_summary['_request_requirements']==raw
    result=await repo.consume_clarification(users.alice.id,c.id,t.id,'q','Budget 120000',requirements=patch)
    saved=result.execution_summary['_request_requirements']
    assert saved['objective']=='Analyse inventory'
    assert saved['inputs']=={'stock.csv':'new','rules.md':'original'}
    assert saved['outputs']==raw['outputs']
    assert saved['quality_requirements']=='Do not order'
    assert result.execution_summary['requirements_version']==2
    assert await repo.consume_clarification(users.alice.id,c.id,t.id,'q','again',requirements=patch) is None

@pytest.mark.anyio
async def test_invalid_combined_supplement_keeps_pending_question_and_original_inputs(repo,users):
    from agent_harness.conversations.task_requirements import TaskRequirements
    c=await repo.create_conversation(users.alice.id)
    raw=TaskRequirements(objective='Analyse',inputs={f'{i}.txt':'x' for i in range(20)}).model_dump(mode='json')
    t=await repo.allocate_turn(users.alice.id,c.id,'bounded-pending','Analyse',execution_summary={'_request_requirements':raw})
    pending={'id':'q','value':{'question':'Budget?'}}
    await repo.complete_turn(users.alice.id,t.id,'Budget?',status='waiting',execution_summary={'pending_input':pending})
    with pytest.raises(ValueError):
        await repo.consume_clarification(users.alice.id,c.id,t.id,'q','120000',requirements=TaskRequirements(objective='120000',inputs={'extra.txt':'x'}))
    saved=await repo.get_owned_turn(users.alice.id,t.id)
    assert saved.status=='waiting'
    assert saved.execution_summary['pending_input']==pending
    assert saved.execution_summary['_request_requirements']==raw

@pytest.mark.anyio
async def test_run_answer_is_atomically_owned_durable_and_single_consumer(repo,users):
    conversation=await repo.create_conversation(users.alice.id)
    turn=await repo.allocate_turn(users.alice.id,conversation.id,'durable-answer','Work')
    await repo.set_turn_run(users.alice.id,turn.id,'run-durable',status='waiting')
    assert await repo.claim_run_resume(users.bob.id,conversation.id,turn.id,{'q':'wrong'}) is None
    results=await asyncio.gather(*[repo.claim_run_resume(users.alice.id,conversation.id,turn.id,{'q':'120000'}) for _ in range(2)])
    assert sum(item is not None for item in results)==1
    stored=await repo.get_owned_turn(users.alice.id,turn.id)
    assert stored.execution_summary['_run_resume']['decision']=={'q':'120000'}
    await repo.set_turn_run(users.alice.id,turn.id,'run-durable',status='running')
    assert (await repo.get_owned_turn(users.alice.id,turn.id)).execution_summary['_run_resume']
    await repo.complete_turn(users.alice.id,turn.id,'Next question',status='waiting')
    assert '_run_resume' not in ((await repo.get_owned_turn(users.alice.id,turn.id)).execution_summary or {})

@pytest.mark.anyio
async def test_linked_pre_execution_question_keeps_original_attachments_on_answer(repo,users):
    conversation=await repo.create_conversation(users.alice.id)
    source=await repo.allocate_turn(users.alice.id,conversation.id,'source-linked','Analyse stock',
        execution_summary={'_request_requirements':{'objective':'Analyse stock','mode':'task',
            'inputs':{'stock.csv':'qty\n100'},'outputs':[{'path':'report.md'}]}})
    await repo.complete_turn(users.alice.id,source.id,'Planning failed',status='failed')
    turn=await repo.allocate_turn(users.alice.id,conversation.id,'linked-retry','重试')
    await repo.complete_turn(users.alice.id,turn.id,'Include in transit?',status='waiting',execution_summary={
        'task_of':{'turn_id':str(source.id)},'pending_input':{'id':'q','value':{'question':'Include in transit?'}}})
    accepted=await repo.consume_clarification(users.alice.id,conversation.id,turn.id,'q','Yes')
    assert accepted.execution_summary['_request_requirements']['inputs']=={'stock.csv':'qty\n100'}
    assert accepted.execution_summary['_request_requirements']['objective']=='Analyse stock'
    assert accepted.execution_summary['_clarification_answers'][-1]['answer']=='Yes'

@pytest.mark.anyio
async def test_revision_and_pre_execution_stop_marker_commit_together(repo,users):
    conversation=await repo.create_conversation(users.alice.id)
    old=await repo.allocate_turn(users.alice.id,conversation.id,'planning','Original',execution_summary={'_request_requirements':{'objective':'Original'}})
    new=await repo.allocate_turn(users.alice.id,conversation.id,'update','Budget changed',execution_summary={
        'revision_of':{'turn_id':str(old.id)},'_request_requirements':{'objective':'Budget changed'}})
    stored=await repo.get_owned_turn(users.alice.id,old.id)
    assert stored.execution_summary['_superseded_by']==str(new.id)
    assert stored.run_id is None
@pytest.mark.anyio
async def test_linked_question_inherits_latest_revision_when_root_has_no_intake(repo, users):
    c = await repo.create_conversation(users.alice.id)
    root = await repo.allocate_turn(users.alice.id, c.id, 'plain-root', 'Analyse orders')
    latest = await repo.allocate_turn(users.alice.id, c.id, 'actual-intake', '重试', execution_summary={
        'task_of': {'turn_id': str(root.id)}, '_request_requirements': {
            'objective': 'Analyse orders with separate currencies', 'mode': 'task',
            'inputs': {'orders.csv': 'updated'}, 'outputs': [{'path': 'report.md'}]},
        '_clarification_answers': [{'question':'Currency?', 'answer':'Separate'}]})
    pending = await repo.allocate_turn(users.alice.id, c.id, 'conflict-question', 'Check conflicts')
    await repo.complete_turn(users.alice.id, pending.id, 'Conflict?', status='waiting', execution_summary={
        'task_of': {'turn_id': str(root.id)}, 'pending_input': {'id':'q', 'value': {'question':'Conflict?'}}})
    resumed = await repo.consume_clarification(users.alice.id, c.id, pending.id, 'q', 'Exclude conflict')
    raw = resumed.execution_summary['_request_requirements']
    assert raw['inputs'] == {'orders.csv':'updated'}
    assert raw['outputs'] == [{'path':'report.md'}]
    assert 'Analyse orders' in raw['objective'] and 'Separate' in raw['objective']


@pytest.mark.anyio
async def test_latest_family_source_keeps_failed_planning_requirements_and_ownership(repo,users):
    conversation=await repo.create_conversation(users.alice.id)
    root=await repo.allocate_turn(users.alice.id,conversation.id,'root-family','Original')
    await repo.set_turn_run(users.alice.id,root.id,'root-run')
    family={'task_of':{'turn_id':str(root.id),'turn_number':root.turn_number}}
    latest=await repo.allocate_turn(users.alice.id,conversation.id,'latest-family','Revision',execution_summary=family)
    await repo.set_turn_run(users.alice.id,latest.id,'latest-run')
    other=await repo.allocate_turn(users.alice.id,conversation.id,'other-family','Different work')
    await repo.set_turn_run(users.alice.id,other.id,'other-run')
    no_run=await repo.allocate_turn(users.alice.id,conversation.id,'no-run-family','Pending',execution_summary=family)
    current=await repo.allocate_turn(users.alice.id,conversation.id,'current-family','Current',execution_summary=family)
    future=await repo.allocate_turn(users.alice.id,conversation.id,'future-family','Later',execution_summary=family)
    await repo.set_turn_run(users.alice.id,future.id,'future-run')
    selected=await repo.latest_family_source(users.alice.id,conversation.id,root,current.turn_number)
    assert selected.id==latest.id
    await repo.update_intake(users.alice.id,no_run.id,
        {'objective':'Customer copy without personal hours','mode':'task','inputs':{},'outputs':[]},
        {'objective':'Customer copy without personal hours','inputs':[],'outputs':[]})
    await repo.complete_turn(users.alice.id,no_run.id,'Planning failed',status='failed')
    selected=await repo.latest_family_source(users.alice.id,conversation.id,root,current.turn_number)
    assert selected.id==no_run.id
    assert selected.execution_summary['_request_requirements']['objective']=='Customer copy without personal hours'
    assert await repo.latest_family_source(users.bob.id,conversation.id,root,current.turn_number) is None


@pytest.mark.anyio
async def test_action_confirmation_is_specific_to_target_and_current_version(repo, users):
    from agent_harness.conversations.task_requirements import TaskRequirements
    from agent_harness.conversations.confirmations import confirmation_items
    user=users.alice.id
    conversation=await repo.create_conversation(user)
    raw=TaskRequirements(objective="Wait for my approval before sending prices.csv to finance.").model_dump(mode="json")
    turn=await repo.allocate_turn(user,conversation.id,"action-scope",raw["objective"],
        execution_summary={"_request_requirements":raw})
    items=confirmation_items(turn)
    item=items[0]
    pending={"id":"q","value":{"type":"question","question":item["question"]},
             "confirmation_id":item["id"],"requirements_version":1,"action_scope":item["action_scope"]}
    await repo.complete_turn(user,turn.id,item["question"],status="waiting",
        execution_summary={"pending_input":pending,"_confirmation_items":items})
    assert await repo.consume_clarification(user,conversation.id,turn.id,"q","not yet") is None
    saved=await repo.consume_clarification(user,conversation.id,turn.id,"q","approve",
        requirements=TaskRequirements(objective="approve",inputs={"prices.csv":"price: 99"}))
    assert saved.execution_summary["requirements_version"]==2
    assert confirmation_items(saved)[0]["status"]=="pending"
    assert await repo.consume_clarification(user,conversation.id,turn.id,"q","approve") is None


@pytest.mark.anyio
async def test_denial_is_single_use_and_durable_without_intake_restart(repo,users):
    from agent_harness.conversations.confirmations import confirmation_items
    user=users.alice.id
    c=await repo.create_conversation(user)
    t=await repo.allocate_turn(user,c.id,'deny-scope','执行前请和我确认首批范围，得到我的同意后再运行。')
    items=confirmation_items(t)
    item=items[0]
    pending={"id":"q","value":{"type":"question","question":item["question"]},"confirmation_id":item["id"],
             "confirmation_kind":"action","requirements_version":1,"action_scope":item.get("action_scope")}
    await repo.complete_turn(user,t.id,item["question"],status="waiting",execution_summary={"_confirmation_items":items,"pending_input":pending})
    result=await repo.consume_clarification(user,c.id,t.id,"q","不同意，先别执行。")
    assert result.status=="cancelled" and result.run_id is None
    assert result.execution_summary["confirmation_denial"]["answer"]=="不同意，先别执行。"
    assert result.execution_summary["_confirmation_items"][0]["status"]=="denied"
    assert not result.execution_summary.get("_intake_resume_pending") and not result.execution_summary.get("pending_input")

@pytest.mark.anyio
async def test_progress_update_does_not_wait_on_the_conversation_event_lock(repo, users):
    from agent_harness.conversations.models import Conversation

    user = users.alice.id
    conversation = await repo.create_conversation(user)
    turn = await repo.allocate_turn(user, conversation.id, "stop-progress", "Stop this run")
    payload = {"stage": "control", "status": "completed"}
    async with repo.database.sessions.begin() as event_transaction:
        await event_transaction.get(Conversation, conversation.id, with_for_update=True)
        await asyncio.wait_for(repo.append_turn_progress(user, turn.id, payload), timeout=2)

    saved = await repo.get_owned_turn(user, turn.id, conversation.id)
    assert saved.execution_summary["progress"] == [payload]
