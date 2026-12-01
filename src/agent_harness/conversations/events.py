"""持久化、重放、合并和投影可观测会话事件。

ConversationEventBus 先通过仓储提交事件，再唤醒订阅者，因此 SSE 始终是可重放视图，不负责持有执行任务。AnswerChunker 按大小或经过时间合并模型片段。RunEventProjector 复制不可变的 Harness 账本事件并保留来源 ID，借助数据库唯一约束安全重试，同时保留工具、计划、复核与终态记录。"""
from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Callable


class AnswerChunker:
    def __init__(
        self,
        *,
        min_chars: int = 80,
        max_delay: float = 0.1,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.min_chars = max(min_chars, 1)
        self.max_delay = max(max_delay, 0.001)
        self.clock = clock
        self.parts: list[str] = []
        self.started_at: float | None = None

    def push(self, content: str, *, now: float | None = None) -> str | None:
        if not content:
            return None
        moment = self.clock() if now is None else now
        if self.started_at is None:
            self.started_at = moment
        self.parts.append(content)
        if sum(map(len, self.parts)) >= self.min_chars or moment - self.started_at >= self.max_delay:
            return self.flush()
        return None

    def flush(self) -> str | None:
        if not self.parts:
            return None
        content = "".join(self.parts)
        self.parts.clear()
        self.started_at = None
        return content


class ConversationEventBus:
    def __init__(self, repository):
        self.repository = repository
        self._conditions: dict[object, asyncio.Condition] = {}

    def _condition(self, conversation_id) -> asyncio.Condition:
        return self._conditions.setdefault(conversation_id, asyncio.Condition())

    async def publish(
        self,
        user_id,
        conversation_id,
        turn_id,
        kind: str,
        payload: dict[str, object],
        run_id: str | None = None,
        run_event_id: int | None = None,
    ):
        event = await self.repository.append_event(
            user_id, conversation_id, turn_id, kind, payload, run_id, run_event_id
        )
        if event is None:
            raise KeyError('会话或轮次不存在')
        condition = self._condition(conversation_id)
        async with condition:
            condition.notify_all()
        return event

    async def replay(self, user_id, conversation_id, *, after: int = 0):
        return await self.repository.events_after(user_id, conversation_id, after=after)

    async def stream_after(
        self, user_id, conversation_id, *, after: int = 0, follow: bool = False,
        heartbeat_interval: float | None = None,
    ) -> AsyncIterator[object | None]:
        if heartbeat_interval is not None and heartbeat_interval <= 0:
            raise ValueError('heartbeat_interval 必须为正数')
        cursor = after
        condition = self._condition(conversation_id)
        while True:
            rows = await self.replay(user_id, conversation_id, after=cursor)
            if rows:
                for event in rows:
                    cursor = event.seq
                    yield event
                continue
            if not follow:
                return
            timed_out = False
            async with condition:
                # 在同一通知锁内消除重放与等待之间的竞态。
                if await self.replay(user_id, conversation_id, after=cursor):
                    continue
                if heartbeat_interval is None:
                    await condition.wait()
                else:
                    try:
                        await asyncio.wait_for(condition.wait(), heartbeat_interval)
                    except TimeoutError:
                        timed_out = True
            if timed_out:
                # 向较慢客户端交付数据前先释放通知锁。
                # SSE 注释没有事件 ID，不能推进重放游标。
                yield None


class RunEventProjector:
    def __init__(
        self,
        event_bus: ConversationEventBus,
        ledger,
        *,
        chunk_chars: int = 80,
        chunk_delay: float = 0.1,
        publish_answer_tokens: bool = False,
    ):
        self.event_bus = event_bus
        self.ledger = ledger
        self.chunk_chars = chunk_chars
        self.chunk_delay = chunk_delay
        self.publish_answer_tokens = publish_answer_tokens

    async def project_run_events(
        self, user_id, conversation_id, turn_id, run_id: str, after: int = 0
    ) -> int:
        cursor = after
        chunker = AnswerChunker(min_chars=self.chunk_chars, max_delay=self.chunk_delay)
        pending_source_id = None

        async def flush() -> None:
            nonlocal pending_source_id
            content = chunker.flush()
            if content is not None and pending_source_id is not None:
                await self.event_bus.publish(
                    user_id, conversation_id, turn_id, "answer_delta",
                    {"content": content}, run_id, pending_source_id,
                )
            pending_source_id = None

        while True:
            batch = self.ledger.events(run_id, cursor)
            if not batch:
                break
            for event in batch:
                cursor = event["id"]
                if event['type']=='public_report':
                    continue  # 候选报告只有通过验收交付后才会公开。
                if event["type"] == "token":
                    if not self.publish_answer_tokens:
                        continue
                    content = event["data"].get("content")
                    if isinstance(content, str) and content:
                        pending_source_id = event["id"]
                        chunk = chunker.push(content)
                        if chunk is not None:
                            await self.event_bus.publish(
                                user_id, conversation_id, turn_id, "answer_delta",
                                {"content": chunk}, run_id, event["id"],
                            )
                            pending_source_id = None
                    continue
                await flush()
                kind = "answer_completed" if event["type"] == "done" else event["type"]
                await self.event_bus.publish(
                    user_id, conversation_id, turn_id, kind,
                    event["data"], run_id, event["id"],
                )
            if len(batch) < 1000:
                break
        await flush()
        return cursor
