"""Verify protected conversation CRUD, Run ownership, and app resource lifetime.

The test application injects deterministic in-memory service resources while retaining
the real FastAPI routers and JWT decoder. Repository persistence itself is covered by
the PostgreSQL suite; these tests isolate HTTP ownership and lifecycle composition.
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from agent_harness.app.api import create_app
from agent_harness.auth.service import AuthService
from agent_harness.engine.checkpoints import open_checkpointer
from agent_harness.engine.runtime import Harness
from agent_harness.infrastructure.config import ServiceSettings
from test_harness import ScriptModel, settings as harness_settings, task


class MemoryConversationRepository:
    def __init__(self):
        self.items: dict[UUID, SimpleNamespace] = {}
        self.turns: dict[UUID, SimpleNamespace] = {}
        self.requests: dict[tuple[UUID, str], SimpleNamespace] = {}

    async def create_conversation(self, user_id, *, title="新会话"):
        now = datetime.now(UTC)
        item = SimpleNamespace(id=uuid4(), user_id=user_id, title=title, summary=None,
                               status="active", created_at=now, updated_at=now,
                               deleted_at=None)
        self.items[item.id] = item
        return item

    async def list_owned_conversations(self, user_id):
        return [item for item in self.items.values()
                if item.user_id == user_id and item.deleted_at is None]

    async def get_owned_conversation(self, user_id, conversation_id):
        item = self.items.get(conversation_id)
        if item is None or item.user_id != user_id or item.deleted_at is not None:
            return None
        return item

    async def snapshot(self, user_id, conversation_id):
        item = await self.get_owned_conversation(user_id, conversation_id)
        if item is None:
            return None
        return item, await self.list_owned_turns(user_id, conversation_id), 0

    async def soft_delete(self, user_id, conversation_id):
        item = await self.get_owned_conversation(user_id, conversation_id)
        if item is None:
            return False
        item.deleted_at = datetime.now(UTC)
        item.status = "deleted"
        return True

    async def allocate_turn(self, user_id, conversation_id, client_request_id, question):
        if await self.get_owned_conversation(user_id, conversation_id) is None:
            return None
        key = (conversation_id, client_request_id)
        if key in self.requests:
            return self.requests[key]
        now = datetime.now(UTC)
        turn = SimpleNamespace(
            id=uuid4(), conversation_id=conversation_id,
            turn_number=1 + len([item for item in self.turns.values()
                                 if item.conversation_id == conversation_id]),
            client_request_id=client_request_id, question=question,
            route=None, route_reason=None, capability=None, status="routing",
            answer=None, run_id=None, evidence_snapshot=None, execution_summary=None,
            error=None, question_at=now, answer_at=None,
        )
        self.turns[turn.id] = turn
        self.requests[key] = turn
        return turn

    async def list_owned_turns(self, user_id, conversation_id):
        if await self.get_owned_conversation(user_id, conversation_id) is None:
            return []
        return [turn for turn in self.turns.values()
                if turn.conversation_id == conversation_id]

    async def get_owned_turn(self, user_id, turn_id, conversation_id=None):
        turn = self.turns.get(turn_id)
        if turn is None:
            return None
        if conversation_id is not None and turn.conversation_id != conversation_id:
            return None
        if await self.get_owned_conversation(user_id, turn.conversation_id) is None:
            return None
        return turn


class CheckpointerSpy:
    def __init__(self):
        self.deleted: list[str] = []

    async def adelete_thread(self, thread_id: str):
        self.deleted.append(thread_id)


class ConversationServiceStub:
    def __init__(self, repository):
        self.repository = repository

    async def submit_turn(self, user_id, conversation_id, client_request_id, question, mode):
        from agent_harness.conversations.service import ConversationNotFound
        turn = await self.repository.allocate_turn(
            user_id, conversation_id, client_request_id, question
        )
        if turn is None:
            raise ConversationNotFound
        return turn

    async def resume_turn(self, user_id, conversation_id, turn_id, decision):
        from agent_harness.conversations.service import TurnNotFound
        turn = await self.repository.get_owned_turn(user_id, turn_id, conversation_id)
        if turn is None or turn.status != "waiting":
            raise TurnNotFound
        return turn

    async def submit_task(self, user_id, conversation_id, client_request_id, requirements):
        return await self.submit_turn(user_id, conversation_id, client_request_id,
                                      requirements.display_question(), 'task')


class EventBusStub:
    async def stream_after(self, user_id, conversation_id, *, after=0, follow=False,
                           heartbeat_interval=None):
        if follow:
            yield None


def service_settings() -> ServiceSettings:
    return ServiceSettings(
        postgres_dsn="postgresql+asyncpg://unused", redis_url="redis://unused",
        jwt_secret="task-four-secret-with-sufficient-length", jwt_algorithm="HS256",
        jwt_hours=24, access_login_enabled=True, access_code="correct",
        email_login_enabled=False, smtp_host=None, smtp_port=465,
        smtp_username=None, smtp_password=None, smtp_sender=None,
    )


@pytest.fixture
def app_parts(tmp_path):
    configuration = service_settings()
    repository = MemoryConversationRepository()
    checkpointer = CheckpointerSpy()
    from auth_store import RevocationStore
    auth_service = AuthService(configuration, repository=None, store=RevocationStore())
    conversation_service = ConversationServiceStub(repository)
    lifetime = {"entered": 0, "exited": 0}

    @asynccontextmanager
    async def resources():
        lifetime["entered"] += 1
        yield SimpleNamespace(
            repository=repository, auth_service=auth_service,
            checkpointer=checkpointer, conversation_service=conversation_service,
            event_bus=EventBusStub(),
        )
        lifetime["exited"] += 1

    harness = Harness(harness_settings(tmp_path), lambda: ScriptModel(responses=[]))
    app = create_app(harness, configuration, resource_context=resources)
    return app, harness, auth_service, repository, checkpointer, lifetime


@pytest.fixture
def app_client(app_parts):
    app, *_ = app_parts
    with TestClient(app) as client:
        yield client


def test_conversation_snapshot_includes_turns_cursor_and_owner_404(app_client, identities):
    conversation_id = app_client.post(
        "/api/conversations", headers=identities.alice_headers
    ).json()["id"]
    response = app_client.get(
        f"/api/conversations/{conversation_id}/snapshot", headers=identities.alice_headers
    )
    assert response.status_code == 200
    assert response.json()["conversation"]["id"] == conversation_id
    assert response.json()["turns"] == []
    assert response.json()["event_cursor"] == 0
    foreign = app_client.get(
        f"/api/conversations/{conversation_id}/snapshot", headers=identities.bob_headers
    )
    assert foreign.status_code == 404


def test_conversation_event_stream_has_no_cache_and_comment_heartbeat(app_client, identities):
    conversation_id = app_client.post(
        "/api/conversations", headers=identities.alice_headers
    ).json()["id"]
    response = app_client.get(
        f"/api/conversations/{conversation_id}/events?follow=true",
        headers=identities.alice_headers,
    )
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["x-accel-buffering"] == "no"
    assert response.text == ": heartbeat\n\n"


@pytest.fixture
def identities(app_parts):
    _, _, auth, *_ = app_parts
    alice = uuid4()
    bob = uuid4()
    return SimpleNamespace(
        alice=alice,
        bob=bob,
        alice_headers={"Authorization": f"Bearer {auth.issue_token(alice, 'alice@example.test')}"},
        bob_headers={"Authorization": f"Bearer {auth.issue_token(bob, 'bob@example.test')}"},
    )


def test_foreign_and_missing_conversation_both_return_404(app_client, identities):
    conversation_id = app_client.post(
        "/api/conversations", headers=identities.alice_headers
    ).json()["id"]
    assert app_client.get(
        f"/api/conversations/{conversation_id}", headers=identities.bob_headers
    ).status_code == 404
    assert app_client.get(
        "/api/conversations/00000000-0000-0000-0000-000000000001",
        headers=identities.bob_headers,
    ).status_code == 404


def test_task_requirements_endpoint_is_owned_and_validation_does_not_echo_inputs(app_client, identities):
    cid = app_client.post('/api/conversations', headers=identities.alice_headers).json()['id']
    body = {'client_request_id':'task-1','objective':'读取资料',
            'outputs':[{'path':'summary.md'}], 'inputs':{'source.txt':'private-content'}}
    response = app_client.post(f'/api/conversations/{cid}/tasks', json=body, headers=identities.alice_headers)
    assert response.status_code == 202
    assert 'summary.md' in response.json()['question']
    assert app_client.post(f'/api/conversations/{cid}/tasks', json=body,
                           headers=identities.bob_headers).status_code == 404
    invalid = app_client.post(f'/api/conversations/{cid}/tasks',
        json={**body,'outputs':[{'path':'../escape.txt'}]}, headers=identities.alice_headers)
    assert invalid.status_code == 422
    assert isinstance(invalid.json()['detail'], str)
    assert 'private-content' not in invalid.text


def test_owned_create_list_get_and_delete_calls_checkpoint_cleanup(
    app_client, identities, app_parts
):
    *_, checkpointer, _ = app_parts
    created = app_client.post(
        "/api/conversations", json={"title": "采购讨论"}, headers=identities.alice_headers
    )
    assert created.status_code == 201
    conversation_id = created.json()["id"]
    assert app_client.get("/api/conversations", headers=identities.bob_headers).json() == []
    assert app_client.get("/api/conversations", headers=identities.alice_headers).json()[0]["title"] == "采购讨论"
    assert app_client.get(
        f"/api/conversations/{conversation_id}", headers=identities.alice_headers
    ).status_code == 200
    deleted = app_client.delete(
        f"/api/conversations/{conversation_id}", headers=identities.alice_headers
    )
    assert deleted.status_code == 204
    assert checkpointer.deleted == [conversation_id]
    assert app_client.get(
        f"/api/conversations/{conversation_id}", headers=identities.alice_headers
    ).status_code == 404


def test_unauthenticated_run_and_conversation_routes_return_401(app_client):
    assert app_client.get("/api/conversations").status_code == 401
    assert app_client.post("/runs", json={}).status_code == 401


def test_run_owner_comes_from_bearer_identity(app_client, identities, app_parts):
    _, harness, *_ = app_parts
    payload = task().model_dump(mode="json", by_alias=True)
    payload.pop("user_id")
    response = app_client.post("/runs", json=payload, headers=identities.alice_headers)
    assert response.status_code == 201
    assert harness.inspect(response.json()["run_id"])["task"]["user_id"] == str(identities.alice)
    assert app_client.get(
        f"/runs/{response.json()['run_id']}", headers=identities.bob_headers
    ).status_code == 404
    payload["user_id"] = "client-selected-owner"
    assert app_client.post("/runs", json=payload, headers=identities.alice_headers).status_code == 422


def test_injected_resources_follow_application_lifespan(app_parts):
    app, *_, lifetime = app_parts
    assert lifetime == {"entered": 0, "exited": 0}
    with TestClient(app):
        assert lifetime == {"entered": 1, "exited": 0}
    assert lifetime == {"entered": 1, "exited": 1}


def test_turn_endpoints_are_idempotent_and_owner_scoped(app_client, identities):
    conversation_id = app_client.post(
        "/api/conversations", headers=identities.alice_headers
    ).json()["id"]
    body = {"client_request_id": "browser-1", "question": "你好", "mode": "chat"}
    first = app_client.post(
        f"/api/conversations/{conversation_id}/turns",
        json=body,
        headers=identities.alice_headers,
    )
    repeated = app_client.post(
        f"/api/conversations/{conversation_id}/turns",
        json=body,
        headers=identities.alice_headers,
    )
    assert first.status_code == repeated.status_code == 202
    assert first.json()["id"] == repeated.json()["id"]
    assert len(app_client.get(
        f"/api/conversations/{conversation_id}/turns",
        headers=identities.alice_headers,
    ).json()) == 1
    assert app_client.get(
        f"/api/conversations/{conversation_id}/turns",
        headers=identities.bob_headers,
    ).status_code == 404
    assert app_client.get(
        f"/api/conversations/{conversation_id}/events",
        headers=identities.bob_headers,
    ).status_code == 404
    assert app_client.post(
        f"/api/conversations/{conversation_id}/turns/{first.json()['id']}/resume",
        json={"decision": "继续"},
        headers=identities.bob_headers,
    ).status_code == 404


@pytest.mark.anyio
async def test_checkpointer_converts_driver_dsn_and_runs_setup(monkeypatch):
    calls = []

    class Saver:
        async def setup(self):
            calls.append("setup")

    class Context:
        async def __aenter__(self):
            calls.append("enter")
            return Saver()

        async def __aexit__(self, *_args):
            calls.append("exit")

    def from_conn_string(dsn):
        calls.append(dsn)
        return Context()

    monkeypatch.setattr(
        "agent_harness.engine.checkpoints.AsyncPostgresSaver.from_conn_string", from_conn_string
    )
    async with open_checkpointer("postgresql+asyncpg://db.example/app") as saver:
        assert isinstance(saver, Saver)
        assert calls == ["postgresql://db.example/app", "enter", "setup"]
    assert calls[-1] == "exit"
