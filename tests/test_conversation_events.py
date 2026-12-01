"""Verify committed replay, chunk coalescing, projection identity, and follow streams.

The in-memory repository mirrors the persistence contract while existing PostgreSQL
tests cover table constraints. These tests focus on event-bus ordering, notification
after commit, deterministic Run source de-duplication, and bounded answer chunks.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from uuid import uuid4

import pytest

from agent_harness.conversations.events import AnswerChunker, ConversationEventBus, RunEventProjector


class EventRepository:
    def __init__(self):
        self.rows = []
        self.sources = {}

    async def append_event(self, user_id, conversation_id, turn_id, kind, payload,
                           run_id=None, run_event_id=None):
        source = (run_id, run_event_id) if run_id is not None else None
        if source in self.sources:
            return self.sources[source]
        row = SimpleNamespace(
            seq=len(self.rows) + 1, conversation_id=conversation_id, turn_id=turn_id,
            kind=kind, payload=payload, run_id=run_id, run_event_id=run_event_id,
        )
        self.rows.append((user_id, row))
        if source is not None:
            self.sources[source] = row
        return row

    async def events_after(self, user_id, conversation_id, *, after=0):
        return [row for owner, row in self.rows
                if owner == user_id and row.conversation_id == conversation_id and row.seq > after]


class Ledger:
    def __init__(self, events):
        self._events = events

    def events(self, run_id, after=0):
        return [event for event in self._events
                if event["run_id"] == run_id and event["id"] > after][:1000]


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def event_parts():
    repository = EventRepository()
    return repository, ConversationEventBus(repository), uuid4(), uuid4(), uuid4()


@pytest.mark.anyio
async def test_candidate_result_reports_are_not_public_until_delivery(event_parts):
    repo,bus,user,conversation,turn=event_parts
    ledger=Ledger([{'id':1,'run_id':'run','type':'public_report','data':{'summary':'UNACCEPTED_DRAFT'}},
                   {'id':2,'run_id':'run','type':'phase','data':{'phase':'revising'}}])
    await RunEventProjector(bus,ledger).project_run_events(user,conversation,turn,'run')
    assert 'UNACCEPTED_DRAFT' not in str(repo.rows)


@pytest.mark.anyio
async def test_replay_after_cursor_is_ordered_and_owner_isolated(event_parts):
    _, bus, user_id, conversation_id, turn_id = event_parts
    first = await bus.publish(user_id, conversation_id, turn_id, "answer_delta", {"content": "你"})
    await bus.publish(user_id, conversation_id, turn_id, "answer_delta", {"content": "好"})
    replay = await bus.replay(user_id, conversation_id, after=first.seq)
    assert [event.payload["content"] for event in replay] == ["好"]
    assert await bus.replay(uuid4(), conversation_id) == []


def test_answer_chunker_flushes_on_size_time_and_completion():
    chunker = AnswerChunker(min_chars=4, max_delay=0.1)
    assert chunker.push("ab", now=1.0) is None
    assert chunker.push("cd", now=1.01) == "abcd"
    assert chunker.push("x", now=2.0) is None
    assert chunker.push("y", now=2.11) == "xy"
    assert chunker.push("尾", now=3.0) is None
    assert chunker.flush() == "尾"
    assert chunker.flush() is None


@pytest.mark.anyio
async def test_projecting_same_run_twice_is_deduplicated_and_flushes_residual(event_parts):
    repository, bus, user_id, conversation_id, turn_id = event_parts
    ledger = Ledger([
        {"id": 1, "run_id": "run-1", "type": "token", "data": {"content": "你"}},
        {"id": 2, "run_id": "run-1", "type": "token", "data": {"content": "好"}},
        {"id": 3, "run_id": "run-1", "type": "tool_start", "data": {"tool": "search"}},
        {"id": 4, "run_id": "run-1", "type": "review_result", "data": {"passed": True}},
        {"id": 5, "run_id": "run-1", "type": "done", "data": {"status": "succeeded"}},
    ])
    projector = RunEventProjector(bus, ledger, chunk_chars=80, publish_answer_tokens=True)
    assert await projector.project_run_events(
        user_id, conversation_id, turn_id, "run-1"
    ) == 5
    await projector.project_run_events(user_id, conversation_id, turn_id, "run-1")
    rows = [row for _, row in repository.rows]
    assert [(row.kind, row.payload) for row in rows] == [
        ("answer_delta", {"content": "你好"}),
        ("tool_start", {"tool": "search"}),
        ("review_result", {"passed": True}),
        ("answer_completed", {"status": "succeeded"}),
    ]


@pytest.mark.anyio
async def test_task_projection_keeps_progress_without_publishing_agent_working_text(event_parts):
    repository, bus, user_id, conversation_id, turn_id = event_parts
    ledger = Ledger([
        {'id':1,'run_id':'task-run','type':'token','data':{'content':'internal acceptance reasoning'}},
        {'id':2,'run_id':'task-run','type':'interrupt','data':{'requests':[]}},
    ])
    cursor = await RunEventProjector(bus, ledger).project_run_events(user_id, conversation_id, turn_id, 'task-run')
    assert cursor == 2
    assert [row.kind for _, row in repository.rows] == ['interrupt']


@pytest.mark.anyio
async def test_follow_stream_wakes_only_after_committed_publish(event_parts):
    _, bus, user_id, conversation_id, turn_id = event_parts
    stream = bus.stream_after(user_id, conversation_id, after=0, follow=True)
    pending = asyncio.create_task(anext(stream))
    await asyncio.sleep(0)
    published = await bus.publish(
        user_id, conversation_id, turn_id, "plan_update", {"step": 1}
    )
    assert await asyncio.wait_for(pending, timeout=1) is published
    await stream.aclose()


@pytest.mark.anyio
async def test_follow_stream_heartbeat_keeps_cursor_and_replays_next_event(event_parts):
    _, bus, user_id, conversation_id, turn_id = event_parts
    stream = bus.stream_after(
        user_id, conversation_id, after=0, follow=True, heartbeat_interval=0.01
    )
    assert await asyncio.wait_for(anext(stream), timeout=1) is None
    published = await bus.publish(
        user_id, conversation_id, turn_id, "answer_delta", {"content": "ready"}
    )
    assert await asyncio.wait_for(anext(stream), timeout=1) is published
    await stream.aclose()


@pytest.mark.anyio
async def test_projector_drains_more_than_one_ledger_page(event_parts):
    """A fast Run can finish before polling, but its terminal event must still arrive."""
    repository, bus, user_id, conversation_id, turn_id = event_parts
    ledger = Ledger([
        {"id": n, "run_id": "paged", "type": "tool_start", "data": {"number": n}}
        for n in range(1, 1002)
    ] + [{"id": 1002, "run_id": "paged", "type": "done",
          "data": {"status": "succeeded"}}])
    cursor = await RunEventProjector(bus, ledger).project_run_events(
        user_id, conversation_id, turn_id, "paged"
    )
    rows = [row for _, row in repository.rows]
    assert cursor == 1002
    assert len(rows) == 1002
    assert rows[-1].kind == "answer_completed"
