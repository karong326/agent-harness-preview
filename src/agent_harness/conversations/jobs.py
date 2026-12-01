"""Focused conversation responsibility extracted from orchestration."""
from __future__ import annotations
import asyncio


class ApplicationJobs:
    '由应用持有进程内异步任务，使其独立于 HTTP 请求生命周期。'

    def __init__(self):
        self.tasks: dict[str, asyncio.Task] = {}

    def start_once(self, key: str, coroutine_factory) -> asyncio.Task:
        current = self.tasks.get(key)
        if current is not None and not current.done():
            return current
        task = asyncio.create_task(coroutine_factory(), name=f"conversation-{key}")
        self.tasks[key] = task
        return task

    async def wait(self, key: str) -> None:
        task = self.tasks.get(key)
        if task is not None:
            await asyncio.shield(task)

    async def close(self) -> None:
        pending = [task for task in self.tasks.values() if not task.done()]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
