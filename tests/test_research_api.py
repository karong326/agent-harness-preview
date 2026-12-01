"""Specify authenticated, bounded read access to persisted research history.

The HTTP layer must never trust a user identifier supplied by the browser.  These
tests use the real JWT decoder and a small owner-filtering repository double, so
they exercise routing, response projection, and the privacy boundary together.
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from agent_harness.app.api import create_app
from agent_harness.app import api
from agent_harness.auth.service import AuthService
from agent_harness.engine.runtime import Harness
from agent_harness.infrastructure.config import ServiceSettings
from test_harness import ScriptModel, settings as harness_settings


def _settings() -> ServiceSettings:
    return ServiceSettings(
        postgres_dsn="postgresql+asyncpg://unused/unused", redis_url="redis://unused",
        jwt_secret="research-history-test-secret-with-sufficient-length", jwt_algorithm="HS256",
        jwt_hours=24, access_login_enabled=True, access_code="correct",
        email_login_enabled=False, smtp_host=None, smtp_port=465,
        smtp_username=None, smtp_password=None, smtp_sender=None, database_name="unused",
    )


class ResearchRepositoryStub:
    """An owner-filtered repository double with a soft-delete visibility rule."""

    def __init__(self, task):
        self.tasks = [task]

    @property
    def task(self):
        return self.tasks[0]

    async def list_tasks_page(self, user_id: UUID, conversation_id: UUID, limit: int, cursor=None):
        if (
            user_id != self.task.user_id
            or conversation_id != self.task.conversation_id
            or self.task.conversation.deleted_at is not None
        ):
            return SimpleNamespace(items=[], total=0, truncated=False, next_cursor=None)
        tasks = sorted(self.tasks, key=lambda task: (task.created_at, task.id))
        if cursor is not None:
            tasks = [task for task in tasks if (task.created_at, task.id) > cursor]
        page = tasks[:limit]
        return SimpleNamespace(
            items=page,
            total=len(self.tasks),
            truncated=len(tasks) > limit,
            next_cursor=(page[-1].created_at, page[-1].id) if len(tasks) > limit else None,
        )

    async def get_task(self, user_id: UUID, task_id: UUID):
        if (
            user_id != self.task.user_id
            or task_id != self.task.id
            or self.task.conversation.deleted_at is not None
        ):
            return None
        return self.task


def _research_task(user_id: UUID, conversation_id: UUID, *, sequence: int = 1):
    now = datetime(2026, 1, sequence, tzinfo=UTC)
    conversation = SimpleNamespace(deleted_at=None)
    source = SimpleNamespace(
        evidence_id="source-1", requested_url="https://example.test/item",
        final_url="https://example.test/item?final=1", source_status="readable",
        page_title="A" * 1_000, observed_at=now, sha256="a" * 64,
        excerpt="quoted evidence " * 100, reading_limitations=["limited " * 100],
        workspace_path="evidence/full-page-body.txt",
    )
    price = SimpleNamespace(amount="123.4500", currency="CNY", price_status="displayed")
    candidate = SimpleNamespace(
        ordinal=0, title="B" * 1_000, decision="included", reason="C" * 1_000,
        quantity=2, price_observations=[price], source_quote="full source body " * 500,
        attributes={"unbounded": "x" * 10_000},
    )
    report = SimpleNamespace(
        report_status="research_only", warning="D" * 1_000, generated_at=now,
        schema_version="purchase-list/v1", version=1,
        json_path="purchase-list.json", json_sha256="b" * 64,
    )
    return SimpleNamespace(
        id=uuid4(), user_id=user_id, conversation_id=conversation_id, turn_id=uuid4(),
        run_id=f"research-run-{sequence}", query=f"DDR5 32GB #{sequence}", requested_quantity=2,
        status="research_only", completed_at=now, created_at=now, updated_at=now,
        conversation=conversation, evidence_sources=[source], candidates=[candidate], reports=[report],
    )


@pytest.fixture
def research_client(tmp_path):
    config = _settings()
    alice, bob, conversation_id = uuid4(), uuid4(), uuid4()
    research_repository = ResearchRepositoryStub(_research_task(alice, conversation_id))
    from auth_store import RevocationStore
    auth = AuthService(config, repository=None, store=RevocationStore())
    harness = Harness(harness_settings(tmp_path), lambda: ScriptModel(responses=[]))

    @asynccontextmanager
    async def resources():
        yield SimpleNamespace(
            repository=SimpleNamespace(), research_repository=research_repository,
            auth_service=auth, checkpointer=SimpleNamespace(), conversation_service=None,
            event_bus=None,
        )

    app = create_app(harness, config, resource_context=resources)
    headers = {
        "alice": {"Authorization": f"Bearer {auth.issue_token(alice, 'alice@example.test')}"},
        "bob": {"Authorization": f"Bearer {auth.issue_token(bob, 'bob@example.test')}"},
    }
    with TestClient(app) as client:
        yield client, research_repository, conversation_id, headers


def test_list_returns_jwt_owned_page_metadata_and_cursor_continuation(research_client):
    client, repo, conversation_id, headers = research_client
    repo.tasks.extend(
        [_research_task(repo.task.user_id, conversation_id, sequence=2),
         _research_task(repo.task.user_id, conversation_id, sequence=3)]
    )

    response = client.get(
        f"/api/research?conversation_id={conversation_id}&limit=2", headers=headers["alice"]
    )

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 3
    assert body["returned"] == 2
    assert body["truncated"] is True
    assert body["items"][0]["query"] == "DDR5 32GB #1"
    assert body["items"][0]["candidate_count"] == 1
    assert "evidence_sources" not in body["items"][0]
    assert body["next_cursor"]

    next_page = client.get(
        f"/api/research?conversation_id={conversation_id}&limit=2&cursor={body['next_cursor']}",
        headers=headers["alice"],
    ).json()
    assert next_page == {
        "total": 3,
        "returned": 1,
        "truncated": False,
        "next_cursor": None,
        "items": next_page["items"],
    }
    assert [item["query"] for item in next_page["items"]] == ["DDR5 32GB #3"]
    assert client.get(
        f"/api/research?conversation_id={conversation_id}", headers=headers["bob"]
    ).json() == {"items": [], "total": 0, "returned": 0, "truncated": False, "next_cursor": None}


@pytest.mark.parametrize("query", ("limit=0", "limit=101", "cursor=not-a-cursor"))
def test_list_rejects_out_of_bounds_limits_and_invalid_cursor(research_client, query):
    client, _repo, conversation_id, headers = research_client

    assert client.get(f"/api/research?conversation_id={conversation_id}&{query}", headers=headers["alice"]).status_code == 422


def test_detail_is_owner_scoped_and_contains_only_bounded_fields(research_client):
    client, repo, _conversation_id, headers = research_client

    response = client.get(f"/api/research/{repo.task.id}", headers=headers["alice"])

    assert response.status_code == 200
    body = response.json()
    assert len(body["evidence_sources"]["items"][0]["excerpt"]) == 600
    assert len(body["evidence_sources"]["items"][0]["page_title"]) == 512
    assert len(body["candidates"]["items"][0]["title"]) == 512
    assert len(body["candidates"]["items"][0]["reason"]) == 600
    assert "workspace_path" not in body["evidence_sources"]["items"][0]
    assert "source_quote" not in body["candidates"]["items"][0]
    assert "attributes" not in body["candidates"]["items"][0]
    assert "json_path" not in body["reports"]["items"][0]
    assert client.get(f"/api/research/{repo.task.id}", headers=headers["bob"]).status_code == 404


def test_soft_deleted_research_is_absent_and_user_id_query_is_rejected(research_client):
    client, repo, conversation_id, headers = research_client
    repo.task.conversation.deleted_at = datetime.now(UTC)

    assert client.get(
        f"/api/research?conversation_id={conversation_id}", headers=headers["alice"]
    ).json() == {"items": [], "total": 0, "returned": 0, "truncated": False, "next_cursor": None}
    assert client.get(f"/api/research/{repo.task.id}", headers=headers["alice"]).status_code == 404
    assert client.get(
        f"/api/research?conversation_id={conversation_id}&user_id={uuid4()}",
        headers=headers["alice"],
    ).status_code == 422


def test_detail_bounds_every_collection_and_reports_truncation(research_client):
    client, repo, _conversation_id, headers = research_client
    source = repo.task.evidence_sources[0]
    candidate = repo.task.candidates[0]
    report = repo.task.reports[0]
    repo.task.evidence_sources *= 25
    repo.task.candidates *= 25
    repo.task.reports *= 25
    candidate.price_observations *= 25

    body = client.get(f"/api/research/{repo.task.id}", headers=headers["alice"]).json()

    for field, limit in (("evidence_sources", 20), ("candidates", 20), ("reports", 10)):
        collection = body[field]
        assert collection["total"] == 25
        assert collection["returned"] == limit
        assert collection["truncated"] is True
        assert len(collection["items"]) == limit
    prices = body["candidates"]["items"][0]["prices"]
    assert prices == {"total": 25, "returned": 10, "truncated": True, "items": prices["items"]}
    assert len(prices["items"]) == 10


@pytest.mark.anyio
async def test_real_service_resources_share_research_repository_with_app_state(monkeypatch, tmp_path):
    """Exercise production resource composition, not only an injected router stub."""
    created_repositories = []

    class FakeDatabase:
        def __init__(self, _dsn):
            pass

        async def close(self):
            pass

    class FakeResearchRepository:
        def __init__(self, database):
            self.database = database
            created_repositories.append(self)

    class FakeResearchProjector:
        def __init__(self, _harness, repository):
            self.repository = repository

    class FakeJobs:
        async def close(self):
            pass

    class FakeConversationService:
        def __init__(self, **kwargs):
            self.research_projector = kwargs["research_projector"]
            self.jobs = FakeJobs()

    class FakeStore:
        def __init__(self, _client):
            pass

        async def ping(self):
            pass

        async def close(self):
            pass

    @asynccontextmanager
    async def fake_checkpointer(_dsn):
        yield SimpleNamespace()

    async def fake_schema(*_args, **_kwargs):
        pass

    monkeypatch.setattr(api, "Database", FakeDatabase)
    monkeypatch.setattr(api, "ResearchRepository", FakeResearchRepository)
    monkeypatch.setattr(api, "ResearchProjector", FakeResearchProjector)
    monkeypatch.setattr(api, "ConversationService", FakeConversationService)
    monkeypatch.setattr(api, "RedisAuthStore", FakeStore)
    monkeypatch.setattr(api, "from_url", lambda *_args, **_kwargs: SimpleNamespace())
    monkeypatch.setattr(api, "open_checkpointer", fake_checkpointer)
    monkeypatch.setattr(api, "initialize_conversation_schema", fake_schema)
    monkeypatch.setattr(api, "create_model", lambda *_args, **_kwargs: SimpleNamespace())
    monkeypatch.setattr(api, "build_model_route_provider", lambda _model, **_kwargs: SimpleNamespace())
    monkeypatch.setattr(api, "build_research_responder", lambda _model, _factory, *, prompt_store: SimpleNamespace(prompt_store=prompt_store))

    harness = Harness(harness_settings(tmp_path), lambda: ScriptModel(responses=[]))
    app = create_app(harness, _settings())
    async with app.router.lifespan_context(app):
        assert isinstance(app.state.research_repository, FakeResearchRepository)
        assert app.state.conversation_service.research_projector.repository is app.state.research_repository
    assert len(created_repositories) == 1
