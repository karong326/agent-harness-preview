"""Exercise the public two-user conversation and verified Run boundary end to end.

The test composes real FastAPI/auth/Run routers and a real Harness filesystem ledger,
while replacing external PostgreSQL, Redis and model services. It checks multiple
conversation ownership, cursor replay, artifact access and cross-user denial.
"""
from contextlib import asynccontextmanager
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

from agent_harness.app.api import create_app
from agent_harness.auth.service import AuthService
from agent_harness.engine.runtime import Harness
from test_conversation_api import (CheckpointerSpy, ConversationServiceStub,
    EventBusStub, MemoryConversationRepository, service_settings)
from test_harness import ScriptModel, action, settings, task


def test_two_users_keep_conversations_runs_events_and_artifacts_isolated(tmp_path):
    repo, saver = MemoryConversationRepository(), CheckpointerSpy()
    from auth_store import RevocationStore
    auth = AuthService(service_settings(), repository=None, store=RevocationStore())
    harness = Harness(settings(tmp_path), lambda: ScriptModel(responses=[
        action("write_text", {"path": "result.txt", "content": "accepted"}, "w1"),
        AIMessage(content="完成"),
    ]))

    @asynccontextmanager
    async def resources():
        yield SimpleNamespace(repository=repo, auth_service=auth, checkpointer=saver,
            conversation_service=ConversationServiceStub(repo), event_bus=EventBusStub())

    alice, bob = uuid4(), uuid4()
    ah={"Authorization":f"Bearer {auth.issue_token(alice,'alice@test.local')}"}
    bh={"Authorization":f"Bearer {auth.issue_token(bob,'bob@test.local')}"}
    with TestClient(create_app(harness, service_settings(), resource_context=resources)) as client:
        alice_ids=[client.post('/api/conversations',json={'title':f'A{i}'},headers=ah).json()['id'] for i in range(2)]
        bob_ids=[client.post('/api/conversations',json={'title':f'B{i}'},headers=bh).json()['id'] for i in range(2)]
        assert {x['id'] for x in client.get('/api/conversations',headers=ah).json()}==set(alice_ids)
        assert {x['id'] for x in client.get('/api/conversations',headers=bh).json()}==set(bob_ids)
        assert client.get(f'/api/conversations/{alice_ids[0]}',headers=bh).status_code==404
        payload=task().model_dump(mode='json',by_alias=True)
        payload.pop('user_id'); run_id=client.post('/runs',json=payload,headers=ah).json()['run_id']
        assert harness.execute(run_id)['status']=='succeeded'
        replay=client.get(f'/runs/{run_id}/events?after=1',headers=ah)
        assert replay.status_code==200 and 'id: 1\n' not in replay.text
        assert client.get(f'/runs/{run_id}/artifacts/result.txt',headers=ah).text=='accepted'
        assert client.get(f'/runs/{run_id}/artifacts/result.txt',headers=bh).status_code==404
