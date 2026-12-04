"""Authenticated HTTP flow with real PostgreSQL, Redis and Run checkpoints.

Only the external models are replaced. The normal app lifespan owns the real
storage adapters, and a fresh database plus Redis namespace isolates each test.
Offline runs skip this file; the real-storage CI job requires its services.
"""
from contextlib import asynccontextmanager
import asyncio
import hashlib
import json
import os
import time
from uuid import UUID, uuid4

import psycopg
from psycopg import sql
import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from langgraph.checkpoint.postgres import PostgresSaver
from redis import Redis
from sqlalchemy.engine import make_url

import agent_harness.app.api as api
from agent_harness.engine.checkpoints import psycopg_connection_string
from agent_harness.engine.runtime import Harness
from agent_harness.infrastructure.config import ServiceSettings
from test_harness import ScriptModel, action, settings


@pytest.fixture
def real_storage_app(tmp_path, monkeypatch):
    required = os.getenv("HARNESS_REAL_STORAGE_REQUIRED") == "1"
    names = ("HARNESS_TEST_POSTGRES_DSN", "HARNESS_REDIS_URL")
    missing = [name for name in names if not os.getenv(name)]
    if missing:
        message = "Real-storage tests require " + ", ".join(missing)
        if required:
            pytest.fail(message)
        pytest.skip(message)

    # Explicit test configuration only: never derive a target from the local .env.
    from postgres_support import resolve_postgres_dsn
    base_dsn = resolve_postgres_dsn(tmp_path)
    database_name = "harness_http_test_" + uuid4().hex
    dsn = make_url(base_dsn).set(database=database_name).render_as_string(hide_password=False)
    redis_url = os.environ["HARNESS_REDIS_URL"]
    namespace = "agent_harness:http_test:" + uuid4().hex
    monkeypatch.setenv("HARNESS_HTTP_TEST_POSTGRES_DSN", dsn)
    monkeypatch.setenv("HARNESS_OTEL_ENABLED", "false")
    # App startup constructs routing/answer models; explicit outputs avoid using
    # them. An accidental invocation fails locally instead of contacting a model.
    monkeypatch.setattr(api, "create_model", lambda *args, **kwargs: ScriptModel(responses=[]))
    configuration = ServiceSettings(
        postgres_dsn=dsn, database_name=database_name, redis_url=redis_url,
        jwt_secret="isolated-http-fixture-secret-at-least-32-bytes",
        jwt_algorithm="HS256", jwt_hours=1, access_login_enabled=True,
        access_code="http-fixture-user", admin_access_code="http-fixture-admin",
        email_login_enabled=False, smtp_host=None, smtp_port=465,
        smtp_username=None, smtp_password=None, smtp_sender=None,
    )

    @asynccontextmanager
    async def resources(harness, requirements_provider):
        async with api.open_service_resources(configuration, harness) as opened:
            opened.auth_store.namespace = namespace
            # This test supplies exact output requirements. It exercises an
            # execution question without depending on optional intake planning.
            opened.conversation_service.requirements_provider = requirements_provider
            yield opened

    def application(model, requirements_provider=None):
        harness = Harness(settings(tmp_path / "runtime", checkpoint="postgres",
            postgres_dsn_env="HARNESS_HTTP_TEST_POSTGRES_DSN"), lambda: model)
        return api.create_app(harness, configuration,
            resource_context=lambda: resources(harness, requirements_provider))

    admin_dsn = psycopg_connection_string(base_dsn)
    with psycopg.connect(admin_dsn, autocommit=True) as connection:
        connection.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database_name)))
    try:
        yield application, psycopg_connection_string(dsn)
    finally:
        # Delete only this fixture's keys; never flush a Redis database.
        try:
            with Redis.from_url(redis_url, decode_responses=True) as client:
                for key in client.scan_iter(match=namespace + ":*"):
                    client.delete(key)
        finally:
            with psycopg.connect(admin_dsn, autocommit=True) as connection:
                connection.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(
                    sql.Identifier(database_name)))


def login(client):
    captcha = client.get("/api/auth/captcha")
    assert captcha.status_code == 200
    store = client.app.state.auth_service.store
    challenge = captcha.json()["challenge_id"]
    # Read this test's challenge from real Redis instead of mocking captcha
    # verification or trying to infer characters from the generated image.
    answer = client.portal.call(store.client.get, store.key("human_challenge", challenge))
    human = client.post("/api/auth/human-check", json={"challenge_id": challenge, "answer": answer})
    assert human.status_code == 200, human.text
    login = client.post("/api/auth/login/access-token", json={
        "access_code": "http-fixture-user", "visitor_id": "http-test-" + uuid4().hex,
        "human_token": human.json()["human_token"],
    })
    assert login.status_code == 200, login.text
    token = login.json()["access_token"]
    headers = {"Authorization": "Bearer " + token}
    owner = client.get("/api/auth/me", headers=headers)
    assert owner.status_code == 200, owner.text
    user_id = UUID(owner.json()["user_id"])
    return headers, user_id


def wait_for_turn(client, conversation_id, turn_id, headers, status, *, question=None):
    deadline = time.monotonic() + 30
    latest = None
    while time.monotonic() < deadline:
        response = client.get(f"/api/conversations/{conversation_id}/turns", headers=headers)
        assert response.status_code == 200, response.text
        latest = next((item for item in response.json() if item["id"] == turn_id), None)
        if latest and latest["status"] == status:
            pending = (latest.get("execution_summary") or {}).get("pending_input") or {}
            if question is None or question in pending.get("value", {}).get("question", ""):
                return latest
        if latest and latest["status"] in {"failed", "cancelled"}:
            pytest.fail(f"Turn failed before {status}: {latest}")
        time.sleep(0.05)
    pytest.fail(f"Turn never reached {status}: {latest}")


def test_login_clarification_and_verified_download_survive_real_storage_restart(real_storage_app):
    """Catch lost auth, resume/checkpoint state, or unverified delivery at HTTP boundaries."""
    application, checkpoint_dsn = real_storage_app
    model = ScriptModel(responses=[
        action("ask_user", {"question": "Confirm the release label for result.txt."}, "label"),
    ])
    # psycopg async connections require SelectorEventLoop on Windows. TestClient
    # owns the loop, so select it here rather than changing global loop policy.
    backend_options = {"loop_factory": asyncio.SelectorEventLoop}
    with TestClient(application(model), backend_options=backend_options) as client:
        ready = client.get("/health/ready")
        assert ready.status_code == 200, ready.text
        assert ready.json()["components"]["postgresql"] is True
        assert ready.json()["components"]["redis"] is True
        assert ready.json()["components"]["checkpointer"] is True
        assert client.get("/api/conversations").status_code == 401

        headers, user_id = login(client)
        conversation = client.post("/api/conversations", json={"title": "Real storage"}, headers=headers)
        assert conversation.status_code == 201, conversation.text
        conversation_id = conversation.json()["id"]
        submitted = client.post(f"/api/conversations/{conversation_id}/tasks", headers=headers, json={
            "client_request_id": "one-task", "objective": "Create result.txt with the release label.",
            "mode": "task", "outputs": [{"path": "result.txt", "condition": "exact", "expected": "approved"}],
        })
        assert submitted.status_code == 202, submitted.text
        turn_id = submitted.json()["id"]
        waiting = wait_for_turn(client, conversation_id, turn_id, headers, "waiting")
        run_id = waiting["run_id"]
        assert run_id
        inspected = client.get(f"/runs/{run_id}", headers=headers)
        assert inspected.status_code == 200, inspected.text
        assert inspected.json()["status"] == "waiting"
        replay = client.get(f"/runs/{run_id}/events", headers=headers)
        assert replay.status_code == 200
        events = [json.loads(line.removeprefix("data: "))
            for line in replay.text.splitlines() if line.startswith("data: ")]
        interrupt = next(event for event in reversed(events) if event["type"] == "interrupt")
        question = next(item for item in interrupt["data"]["requests"] if item["value"]["type"] == "question")
        with PostgresSaver.from_conn_string(checkpoint_dsn) as reopened:
            assert reopened.get_tuple({"configurable": {"thread_id": run_id}}) is not None

    # Restart before answering: the original model instance and application
    # resources are gone, so resuming has to load the waiting checkpoint.
    restarted = ScriptModel(responses=[
        action("write_text", {"path": "result.txt", "content": "approved"}, "write"),
        AIMessage(content="Completed result.txt"),
    ])
    with TestClient(application(restarted), backend_options=backend_options) as client:
        waiting = wait_for_turn(client, conversation_id, turn_id, headers, "waiting")
        assert waiting["run_id"] == run_id
        resumed = client.post(f"/api/conversations/{conversation_id}/turns/{turn_id}/resume",
            headers=headers, json={"decision": {question["id"]: "approved"}})
        assert resumed.status_code == 202, resumed.text
        completed = wait_for_turn(client, conversation_id, turn_id, headers, "succeeded")
        assert completed["run_id"] == run_id
        detail = client.get(f"/runs/{run_id}", headers=headers).json()
        assert detail["status"] == "succeeded" and detail["review"]["passed"] is True
        expected_hash = hashlib.sha256(b"approved").hexdigest()
        artifact = next(item for item in detail["artifacts"] if item["path"] == "result.txt")
        assert artifact["sha256"] == expected_hash
        downloaded = client.get(f"/runs/{run_id}/artifacts/result.txt", headers=headers)
        assert downloaded.status_code == 200 and downloaded.content == b"approved"
        assert client.get(f"/runs/{run_id}/artifacts/result.txt").status_code == 401
        with PostgresSaver.from_conn_string(checkpoint_dsn) as reopened:
            checkpoint = reopened.get_tuple({"configurable": {"thread_id": run_id}})
            assert checkpoint.checkpoint["channel_values"]["phase"] == "succeeded"
        stored = client.portal.call(client.app.state.conversation_repository.get_owned_turn,
            user_id, UUID(turn_id), UUID(conversation_id))
        assert stored.status == "succeeded" and stored.run_id == run_id

    # Recreate the whole application/resource lifecycle over the same isolated
    # storage, with no remaining model responses available to recreate the work.
    with TestClient(application(ScriptModel(responses=[])), backend_options=backend_options) as client:
        assert client.get("/health/ready").status_code == 200
        turns = client.get(f"/api/conversations/{conversation_id}/turns", headers=headers)
        assert turns.status_code == 200 and len(turns.json()) == 1
        assert turns.json()[0]["id"] == turn_id and turns.json()[0]["status"] == "succeeded"
        replay = client.get(f"/api/conversations/{conversation_id}/events", headers=headers)
        assert replay.status_code == 200
        events = [json.loads(line.removeprefix("data: "))
            for line in replay.text.splitlines() if line.startswith("data: ")]
        assert any(event["type"] == "human_response"
            and event["data"].get("request_id") == question["id"]
            and event["data"].get("decision") == "approved" for event in events)
        assert any(event["type"] == "review_result" and event["data"]["passed"] for event in events)
        downloaded = client.get(f"/runs/{run_id}/artifacts/result.txt", headers=headers)
        assert downloaded.status_code == 200 and downloaded.content == b"approved"
        assert client.post("/api/auth/logout", headers=headers).status_code == 204
        assert client.get("/api/auth/me", headers=headers).status_code == 401


def assert_no_execution(client, turn):
    assert turn["run_id"] is None
    ledger = client.app.state.conversation_service.harness.ledger
    with ledger.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0
    assert not list(ledger.root.rglob("result.txt"))


def test_pre_run_confirmation_survives_restart_without_losing_remaining_item(real_storage_app):
    application, _ = real_storage_app
    options = {"loop_factory": asyncio.SelectorEventLoop}
    no_execution = ScriptModel(responses=[])
    with TestClient(application(no_execution), backend_options=options) as client:
        headers, _ = login(client)
        conversation = client.post("/api/conversations", json={"title": "Pre-run recovery"}, headers=headers)
        assert conversation.status_code == 201
        cid = conversation.json()["id"]
        submitted = client.post(f"/api/conversations/{cid}/tasks", headers=headers, json={
            "client_request_id": "pre-run-recovery",
            "objective": "生成 result.txt。先问一下我的阈值，我回复后再执行。"
                         "Before starting, ask me for the reporting period and wait for my reply.",
            "mode": "task", "outputs": [{"path": "result.txt", "condition": "exact", "expected": "accepted"}],
        })
        assert submitted.status_code == 202, submitted.text
        tid = submitted.json()["id"]
        waiting = wait_for_turn(client, cid, tid, headers, "waiting", question="阈值")
        assert_no_execution(client, waiting)
        first = waiting["execution_summary"]["pending_input"]["id"]
        resume = f"/api/conversations/{cid}/turns/{tid}/resume"
        reply = client.post(resume, headers=headers, json={"decision": {first: "5"}})
        assert reply.status_code == 202, reply.text
        waiting = wait_for_turn(client, cid, tid, headers, "waiting", question="reporting period")
        second = waiting["execution_summary"]["pending_input"]["id"]
        assert second != first
        assert_no_execution(client, waiting)

    success = ScriptModel(responses=[
        action("write_text", {"path": "result.txt", "content": "accepted"}, "write"),
        AIMessage(content="Completed result.txt"),
    ])
    with TestClient(application(success), backend_options=options) as client:
        waiting = wait_for_turn(client, cid, tid, headers, "waiting", question="reporting period")
        assert waiting["execution_summary"]["pending_input"]["id"] == second
        assert_no_execution(client, waiting)
        old = client.post(resume, headers=headers, json={"decision": {first: "approve"}})
        assert old.status_code == 409, old.text
        assert old.json()["detail"]["code"] == "confirmation_duplicate"
        accepted = client.post(resume, headers=headers, json={"decision": {second: "2026 Q1"}})
        assert accepted.status_code == 202, accepted.text
        done = wait_for_turn(client, cid, tid, headers, "succeeded")
        ledger = client.app.state.conversation_service.harness.ledger
        with ledger.connect() as connection:
            assert connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
        artifact = client.get(f"/runs/{done['run_id']}/artifacts/result.txt", headers=headers)
        assert artifact.status_code == 200 and artifact.content == b"accepted"


def test_exact_scope_refusal_is_visible_without_starting_run(real_storage_app):
    application, _ = real_storage_app
    model = ScriptModel(responses=[])
    with TestClient(application(model), backend_options={"loop_factory": asyncio.SelectorEventLoop}) as client:
        headers, _ = login(client)
        conversation = client.post("/api/conversations", json={"title": "Explicit refusal"}, headers=headers)
        assert conversation.status_code == 201
        cid = conversation.json()["id"]
        submitted = client.post(f"/api/conversations/{cid}/tasks", headers=headers, json={
            "client_request_id": "explicit-refusal",
            "objective": "生成 result.txt。执行前请和我确认首批范围，得到我的同意后再运行。",
            "mode": "task", "outputs": [{"path": "result.txt", "condition": "exact", "expected": "accepted"}],
        })
        assert submitted.status_code == 202, submitted.text
        tid = submitted.json()["id"]
        waiting = wait_for_turn(client, cid, tid, headers, "waiting", question="首批范围")
        assert_no_execution(client, waiting)
        request_id = waiting["execution_summary"]["pending_input"]["id"]
        refused = client.post(f"/api/conversations/{cid}/turns/{tid}/resume", headers=headers,
            json={"decision": {request_id: "不同意，先别执行。"}})
        assert refused.status_code == 202, refused.text
        turn = refused.json()
        assert turn["status"] == "cancelled" and "拒绝" in turn["answer"]
        assert_no_execution(client, turn)


def test_scope_information_requires_fresh_separate_consent(real_storage_app):
    from concurrent.futures import ThreadPoolExecutor

    application, _ = real_storage_app
    model = ScriptModel(responses=[
        action("write_text", {"path": "result.txt", "content": "accepted"}, "write"),
        AIMessage(content="Completed result.txt"),
    ])
    with TestClient(application(model), backend_options={"loop_factory": asyncio.SelectorEventLoop}) as client:
        headers, _ = login(client)
        conversation = client.post("/api/conversations", json={"title": "Versioned consent"}, headers=headers)
        assert conversation.status_code == 201
        cid = conversation.json()["id"]
        submitted = client.post(f"/api/conversations/{cid}/tasks", headers=headers, json={
            "client_request_id": "separate-consent",
            "objective": "生成 result.txt。执行前请和我确认首批范围，得到我的同意后再运行。",
            "mode": "task", "outputs": [{"path": "result.txt", "condition": "exact", "expected": "accepted"}],
        })
        assert submitted.status_code == 202, submitted.text
        tid = submitted.json()["id"]
        waiting = wait_for_turn(client, cid, tid, headers, "waiting", question="首批范围")
        pending = waiting["execution_summary"]["pending_input"]
        assert pending["confirmation_kind"] == "information"
        resume = f"/api/conversations/{cid}/turns/{tid}/resume"

        def send(request_id, answer):
            return client.post(resume, headers=headers, json={"decision": {request_id: answer}})

        invalid_scope = send(pending["id"], "同意")
        assert invalid_scope.status_code == 422 and invalid_scope.json()["detail"]["code"] == "confirmation_ambiguous"
        assert_no_execution(client, waiting)
        scoped = send(pending["id"], "首批仅覆盖试点地区")
        assert scoped.status_code == 202, scoped.text
        waiting = wait_for_turn(client, cid, tid, headers, "waiting", question="操作标识")
        approval = waiting["execution_summary"]["pending_input"]
        assert approval["confirmation_kind"] == "action" and "首批仅覆盖试点地区" in approval["value"]["question"]
        assert_no_execution(client, waiting)
        stale = send("older-unrecognized-request", "批准")
        assert stale.status_code == 409 and stale.json()["detail"]["code"] == "confirmation_stale"
        unclear = send(approval["id"], "暂时再看看")
        assert unclear.status_code == 422 and unclear.json()["detail"]["code"] == "confirmation_ambiguous"
        assert_no_execution(client, waiting)
        with ThreadPoolExecutor(max_workers=2) as responses:
            first = responses.submit(send, approval["id"], "批准")
            second = responses.submit(send, approval["id"], "批准")
            replies = sorted([first.result(), second.result()], key=lambda response: response.status_code)
        assert [response.status_code for response in replies] == [202, 409]
        assert replies[1].json()["detail"]["code"] == "confirmation_duplicate"
        done = wait_for_turn(client, cid, tid, headers, "succeeded")
        ledger = client.app.state.conversation_service.harness.ledger
        with ledger.connect() as connection:
            assert connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
        delivered = client.get(f"/runs/{done['run_id']}/artifacts/result.txt", headers=headers)
        assert delivered.status_code == 200 and delivered.content == b"accepted"



def test_explicit_plan_is_displayed_before_run_and_approves_the_frozen_task(real_storage_app):
    application, _ = real_storage_app
    objective = "请生成 planned.txt。先给我看计划，等我批准后再执行。"

    def plan(_):
        return {
            "outputs": [{"path": "planned.txt", "condition": "exact", "expected": "ready"}],
            "work_delta": {
                "requirements": [{"topic": "生成审批后的文件", "quote": "请生成 planned.txt"}],
                "file_changes": [{"path": "planned.txt", "mode": "create", "quote": "请生成 planned.txt"}],
            },
        }

    plan.supports_work_contract = True
    model = ScriptModel(responses=[
        action("write_text", {"path": "planned.txt", "content": "ready"}, "write"),
        AIMessage(content="Completed planned.txt"),
    ])
    with TestClient(application(model, plan), backend_options={"loop_factory": asyncio.SelectorEventLoop}) as client:
        headers, _ = login(client)
        cid = client.post("/api/conversations", headers=headers, json={"title": "Explicit plan"}).json()["id"]
        submitted = client.post(f"/api/conversations/{cid}/tasks", headers=headers, json={
            "client_request_id": "show-plan", "objective": objective, "mode": "task",
        })
        assert submitted.status_code == 202, submitted.text
        turn_id = submitted.json()["id"]
        waiting = wait_for_turn(client, cid, turn_id, headers, "waiting")
        assert waiting["run_id"] is None
        pending = waiting["execution_summary"]["pending_input"]
        assert pending["confirmation_kind"] == "plan"
        assert len(pending["plan_digest"]) == 64
        preview = pending["value"]["plan"]
        assert preview["outputs"] == ["planned.txt"]
        assert all(preview[name] for name in ("goal", "steps", "acceptance"))
        resumed = client.post(f"/api/conversations/{cid}/turns/{turn_id}/resume", headers=headers,
            json={"decision": {pending["id"]: "批准"}})
        assert resumed.status_code == 202, resumed.text
        completed = wait_for_turn(client, cid, turn_id, headers, "succeeded")
        artifact = client.get(f'/runs/{completed["run_id"]}/artifacts/planned.txt', headers=headers)
        assert artifact.status_code == 200 and artifact.content == b"ready"


def test_revision_download_uses_accepted_current_run_and_keeps_history(real_storage_app):
    application, _ = real_storage_app
    original = "交付 old.md。"
    change = "取消上一轮的 old.md 交付要求，本次只交付 revised.md。"

    def plan(payload):
        revision = payload["contract_context"]["current_request"] == change
        quote = change if revision else original
        outputs = [{"path": "old.md", "condition": "exact", "expected": "old"}]
        files = [{"path": "old.md", "mode": "preserve" if revision else "create", "quote": quote}]
        if revision:
            outputs.append({"path": "revised.md", "condition": "exact", "expected": "revised"})
            files.append({"path": "revised.md", "mode": "create", "quote": change})
        return {"outputs": outputs, "work_delta": {
            "requirements": [{"topic": "交付", "quote": quote}], "file_changes": files}}

    plan.supports_work_contract = True
    model = ScriptModel(responses=[
        action("write_text", {"path": "old.md", "content": "old"}, "old"),
        AIMessage(content="Completed old.md"),
        action("write_text", {"path": "revised.md", "content": "revised"}, "new"),
        AIMessage(content="Completed revised.md"),
    ])
    with TestClient(application(model, plan), backend_options={"loop_factory": asyncio.SelectorEventLoop}) as client:
        headers, _ = login(client)
        cid = client.post("/api/conversations", headers=headers, json={"title": "Revision delivery"}).json()["id"]
        first = client.post(f"/api/conversations/{cid}/tasks", headers=headers, json={
            "client_request_id": "old", "objective": original, "mode": "task",
        })
        assert first.status_code == 202, first.text
        old = wait_for_turn(client, cid, first.json()["id"], headers, "succeeded")
        revision = client.post(f"/api/conversations/{cid}/turns/{old['id']}/revise", headers=headers, json={
            "client_request_id": "revised", "objective": change, "mode": "task",
        })
        assert revision.status_code == 202, revision.text
        new = wait_for_turn(client, cid, revision.json()["id"], headers, "succeeded")
        assert new["run_id"] != old["run_id"]
        listed = client.get(f"/api/conversations/{cid}/snapshot", headers=headers).json()["turns"]
        current = next(row for row in listed if row["id"] == new["id"])
        historical = next(row for row in listed if row["id"] == old["id"])
        assert current["run_id"] == new["run_id"]
        assert [row["path"] for row in current["delivery_artifacts"]] == ["revised.md"]
        assert [row["path"] for row in historical["delivery_artifacts"]] == ["old.md"]
        assert [row["path"] for row in current["execution_summary"]["task_requirements"]["outputs"]] == ["revised.md"]
        response = client.get(f"/runs/{new['run_id']}/artifacts/revised.md", headers=headers)
        assert response.status_code == 200 and response.content == b"revised"
        assert hashlib.sha256(response.content).hexdigest() == current["delivery_artifacts"][0]["sha256"]
        assert client.get(f"/runs/{new['run_id']}/artifacts/old.md", headers=headers).status_code == 404
        old_response = client.get(f"/runs/{old['run_id']}/artifacts/old.md", headers=headers)
        assert old_response.status_code == 200 and old_response.content == b"old"
        assert client.get(f"/runs/{new['run_id']}/artifacts/revised.md").status_code == 401
        from agent_harness.artifacts.workspace import Workspace
        ledger = client.app.state.conversation_service.harness.ledger
        area = Workspace(ledger.artifact_root(new["run_id"]))
        area.path("revised.md").write_bytes(b"changed after acceptance")
        assert client.get(f"/runs/{new['run_id']}/artifacts/revised.md", headers=headers).status_code == 409
