"""Verify every advanced Run surface applies the same authenticated ownership rule.

The suite creates one real Harness ledger Run through Alice's JWT, then probes status,
events, execution, resume, upload, and artifact download as Bob. Missing and foreign
IDs remain indistinguishable, and the public create DTO rejects any owner field.
"""
from __future__ import annotations

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from agent_harness.app.runs import require_owned_run
from agent_harness.engine.runtime import Harness
from test_harness import ScriptModel, authenticated_app, settings, task


@pytest.fixture
def run_client(tmp_path):
    harness = Harness(settings(tmp_path), lambda: ScriptModel(responses=[]))
    app, alice_headers = authenticated_app(harness)
    auth = None
    with TestClient(app) as client:
        auth = app.state.auth_service
        bob_headers = {
            "Authorization": f"Bearer {auth.issue_token(uuid4(), 'bob@example.test')}"
        }
        payload = task().model_dump(mode="json", by_alias=True)
        payload.pop("user_id")
        response = client.post("/runs", json=payload, headers=alice_headers)
        assert response.status_code == 201
        yield client, harness, alice_headers, bob_headers, response.json()["run_id"], payload


def test_foreign_run_surfaces_are_uniform_404(run_client):
    client, _, _, bob_headers, run_id, _ = run_client
    assert client.get(f"/runs/{run_id}", headers=bob_headers).status_code == 404
    assert client.get(f"/runs/{run_id}/events", headers=bob_headers).status_code == 404
    assert client.get(
        f"/runs/{run_id}/artifacts/result.txt", headers=bob_headers
    ).status_code == 404
    assert client.post(
        f"/runs/{run_id}/resume", headers=bob_headers, json={"decision": "approve"}
    ).status_code == 404
    assert client.post(f"/runs/{run_id}/execute", headers=bob_headers).status_code == 404
    assert client.put(
        f"/runs/{run_id}/artifacts/input.txt", headers=bob_headers, content=b"foreign"
    ).status_code == 404


def test_missing_and_foreign_run_are_indistinguishable(run_client):
    client, _, alice_headers, bob_headers, run_id, _ = run_client
    missing = "0" * 32
    assert client.get(f"/runs/{run_id}", headers=bob_headers).json() == client.get(
        f"/runs/{missing}", headers=alice_headers
    ).json()


def test_advanced_create_rejects_client_owner_and_uses_jwt(run_client):
    client, harness, alice_headers, _, run_id, payload = run_client
    owner = harness.inspect(run_id)["task"]["user_id"]
    payload["user_id"] = "attacker-selected"
    assert client.post("/runs", headers=alice_headers, json=payload).status_code == 422
    assert owner != "attacker-selected"


def test_run_routes_require_authentication(run_client):
    client, _, _, _, run_id, _ = run_client
    assert client.get(f"/runs/{run_id}").status_code == 401
    assert client.post(f"/runs/{run_id}/execute").status_code == 401


def test_owned_lookup_helper_raises_uniform_404(run_client):
    _, harness, _, _, run_id, _ = run_client
    from agent_harness.auth.contracts import AuthenticatedUser
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as caught:
        require_owned_run(
            harness, run_id,
            AuthenticatedUser(id=uuid4(), email="foreign@example.test"),
        )
    assert (caught.value.status_code, caught.value.detail) == (404, '找不到任务')
