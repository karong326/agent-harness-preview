"""解析并持久化明确且带来源的长期记忆指令。

只有明确请求保存的表达会转换为命令；普通偏好表述不会静默修改记忆。接受的写入通过仓储版本管理，并发布带来源的保存回执。"""
from __future__ import annotations

import re

from agent_harness.conversations.contracts import MemoryWrite


EXPLICIT_PAIR = re.compile(
    r"^\s*请记住\s*[：:]\s*(?P<key>[A-Za-z][A-Za-z0-9_.-]{0,79}|[\u4e00-\u9fff]{1,20})"
    r"\s*(?:=|是|为)\s*(?P<value>.+?)\s*$"
)
EXPLICIT_NATURAL = re.compile(
    r"^\s*请记住我的(?P<key>[\u4e00-\u9fffA-Za-z0-9_.-]{1,40}?)(?:是|为)"
    r"(?P<value>.+?)\s*$"
)
EXPLICIT_PREFERENCE = re.compile(
    r'^\s*(?P<value>我(?:以后|平时|通常)?(?:更)?(?:喜欢|偏好|习惯)[^\n“”"「」]{1,500}?)'
    r'[，,。；;]\s*(?:请帮我记住(?:这个)?(?:习惯|偏好)|(?:你)?能(?:帮我)?记住(?:这个)?(?:习惯|偏好)吗)[？?。！!]*\s*$'
)
SENSITIVE_KEY = re.compile(r"password|secret|token|api.?key|authorization", re.IGNORECASE)
DEFAULT_KEY_ALIASES = {"预算": "budget", "品牌偏好": "preferred_brand", "称呼": "preferred_name"}


class MemoryService:
    def __init__(self, repository, *, key_aliases: dict[str, str] | None = None):
        self.repository = repository
        self.key_aliases = {**DEFAULT_KEY_ALIASES, **(key_aliases or {})}

    def _candidate(self, message: str, turn):
        match = EXPLICIT_PAIR.match(message) or EXPLICIT_NATURAL.match(message)
        if match is None:
            match = EXPLICIT_PREFERENCE.fullmatch(message)
            if match is None or re.search(r'不要|别记|不必|不用|暂时|密码|令牌|密钥|api.?key|token', message, re.I):
                return None
            raw_key = '答复偏好'
        else:
            raw_key = match.group("key").strip()
        key = self.key_aliases.get(raw_key, raw_key.lower())
        value = match.group("value").strip()
        if not key or not value:
            return None
        return key, value, MemoryWrite(
            key=key,
            category="preference",
            value=value,
            source_turn_id=turn.id,
        )

    def extract(self, message: str, turn) -> list[MemoryWrite]:
        '仅返回明确且非敏感的命令，不修改持久状态。'
        candidate = self._candidate(message, turn)
        if candidate is None or SENSITIVE_KEY.search(candidate[0]):
            return []
        return [candidate[2]]

    async def process(self, user_id, turn, message: str) -> list[MemoryWrite]:
        '持久化已接受命令，并发布可审计的接受或拒绝事件。'
        candidate = self._candidate(message, turn)
        if candidate is None:
            return []
        key, _value, write = candidate
        if SENSITIVE_KEY.search(key):
            await self.repository.append_event(
                user_id,
                turn.conversation_id,
                turn.id,
                "memory_rejected",
                {"key": key, "reason": "sensitive_key", "source_turn_id": str(turn.id)},
            )
            return []
        stored = await self.repository.save_memory(
            user_id, write.key, write.category, write.value, write.source_turn_id
        )
        if stored is None:
            return []
        await self.repository.append_event(
            user_id,
            turn.conversation_id,
            turn.id,
            "memory_saved",
            {
                "key": stored.key,
                "category": stored.category,
                "version": stored.version,
                "source_turn_id": str(stored.source_turn_id),
            },
        )
        return [write]
