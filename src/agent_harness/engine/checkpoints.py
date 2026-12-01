"""管理应用生命周期内的PostgreSQL LangGraph检查点上下文。FastAPI启动时在业务表就绪后打开一次保存器，供会话编排使用；会话使用UUID作为thread_id，原有Harness任务保留自身账本和检查点标识，两种恢复范围相互独立。"""
from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver


def psycopg_connection_string(dsn: str) -> str:
    for prefix in ("postgresql+asyncpg://", "postgresql+psycopg://"):
        if dsn.startswith(prefix):
            return "postgresql://" + dsn[len(prefix):]
    return dsn


@asynccontextmanager
async def open_checkpointer(dsn: str) -> AsyncIterator[AsyncPostgresSaver]:
    """在应用生命周期内打开、初始化并关闭一个异步检查点保存器。"""
    psycopg_dsn = psycopg_connection_string(dsn)
    async with AsyncPostgresSaver.from_conn_string(psycopg_dsn) as saver:
        await saver.setup()
        yield saver
