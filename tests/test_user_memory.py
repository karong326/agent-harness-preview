"""Verify explicit, sourced, user-owned long-term memory commands.

Natural language parsing only recognizes explicit remember instructions. Processing
persists accepted non-sensitive keys through the owner-safe repository and publishes
either ``memory_saved`` or ``memory_rejected`` without placing secret values in events.
"""
from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest

from agent_harness.conversations.memory import MemoryService


class MemoryRepository:
    def __init__(self):
        self.saved = []
        self.events = []

    async def save_memory(self, user_id, key, category, value, source_turn_id):
        self.saved.append((user_id, key, category, value, source_turn_id))
        return SimpleNamespace(key=key, category=category, value=value,
                               source_turn_id=source_turn_id, version=1)

    async def append_event(self, user_id, conversation_id, turn_id, kind, payload):
        self.events.append((user_id, conversation_id, turn_id, kind, payload))
        return SimpleNamespace(kind=kind, payload=payload)


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def memory_parts():
    repo = MemoryRepository()
    turn = SimpleNamespace(id=uuid4(), conversation_id=uuid4())
    return MemoryService(repo), repo, uuid4(), turn


@pytest.mark.anyio
async def test_memory_requires_explicit_instruction(memory_parts):
    service, _, _, turn = memory_parts
    assert service.extract("我预算五千", turn) == []
    writes = service.extract("请记住我的预算是五千元", turn)
    assert writes[0].key == "budget"
    assert writes[0].value == "五千元"
    assert writes[0].source_turn_id == turn.id


@pytest.mark.anyio
async def test_explicit_generic_key_value_is_saved_with_source_event(memory_parts):
    service, repo, user_id, turn = memory_parts
    writes = await service.process(user_id, turn, "请记住：preferred_brand=联想")
    assert writes[0].key == "preferred_brand"
    assert repo.saved == [(user_id, "preferred_brand", "preference", "联想", turn.id)]
    assert repo.events[0][3] == "memory_saved"
    assert repo.events[0][4]["source_turn_id"] == str(turn.id)


@pytest.mark.anyio
async def test_sensitive_memory_key_is_rejected_without_persisting_value(memory_parts):
    service, repo, user_id, turn = memory_parts
    assert await service.process(user_id, turn, "请记住：api_key=do-not-store") == []
    assert repo.saved == []
    assert repo.events[0][3] == "memory_rejected"
    assert "do-not-store" not in str(repo.events[0][4])


def test_non_command_and_malformed_command_do_not_create_memory(memory_parts):
    service, _, _, turn = memory_parts
    assert service.extract("以后可以买联想", turn) == []
    assert service.extract("请记住：没有分隔符", turn) == []


@pytest.mark.anyio
async def test_natural_explicit_preference_is_persisted_with_original_source(memory_parts):
    service, repo, user_id, turn = memory_parts
    message = '我以后更喜欢先看结论再看明细，预算写清楚，能记住这个习惯吗？'
    writes = await service.process(user_id, turn, message)
    assert len(writes) == 1
    assert writes[0].value == '我以后更喜欢先看结论再看明细，预算写清楚'
    assert repo.saved[0][-1] == turn.id
    assert repo.events[0][3] == 'memory_saved'


def test_memory_request_must_not_capture_quotation_or_negation(memory_parts):
    service, _, _, turn = memory_parts
    for text in ['别记住这个习惯，我以后先看结论。',
                 '同事说“我喜欢先看结论，能记住这个习惯吗？”',
                 '我喜欢先看结论，暂时不要记住这个习惯。']:
        assert service.extract(text, turn) == []
