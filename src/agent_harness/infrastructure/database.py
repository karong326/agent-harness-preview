"""拥有会话服务的异步 SQLAlchemy 引擎与短生命周期数据库会话。

API 应用启动时以服务配置中的 PostgreSQL DSN 创建一个 ``Database``，仓储层通过
``session`` 上下文按操作借用 ``AsyncSession``，应用关闭时调用 ``close`` 释放连接池。
本模块不定义业务表或事务策略；相邻的 conversations 模型与仓储负责数据语义，现有
Harness SQLite 运行账本仍由 storage 模块独立管理。
"""
from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import anyio
import sys

from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)


class Database:
    """管理应用生命周期内的异步数据库引擎与会话工厂。"""

    def __init__(self, dsn: str):
        self.engine = create_async_engine(dsn, pool_pre_ping=True, echo=False)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        """提供一个受管理的数据库会话，并在操作完成时关闭。"""
        manager = self.sessions()
        session = await manager.__aenter__()
        try:
            yield session
        finally:
            # SSE断连引发的取消不得中断数据库连接归还。
            with anyio.CancelScope(shield=True):
                await manager.__aexit__(*sys.exc_info())

    async def close(self) -> None:
        """释放所管理的数据库引擎及全部连接池连接。"""
        await self.engine.dispose()
