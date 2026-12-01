"""Verify the conversation database bootstrap refuses foreign or stale schemas.

The API lifespan calls ``initialize_conversation_schema`` before opening Redis and
LangGraph. These SQLite-backed tests exercise that real initializer against a fresh
database and two incompatible layouts; a rejected layout must remain untouched.
PostgreSQL-specific persistence is separately covered by repository tests.
"""

import asyncio

import pytest
from sqlalchemy import MetaData, Text, UniqueConstraint, inspect, text

from agent_harness.conversations.repository import initialize_conversation_schema
from agent_harness.conversations.models import Base
from agent_harness.infrastructure.database import Database


def test_explicit_research_upgrade_preserves_existing_users(tmp_path):
    from agent_harness.conversations.models import User
    from sqlalchemy import select
    from uuid import uuid4
    research = {'research_tasks', 'product_candidates', 'evidence_sources',
                'price_observations', 'purchase_reports'}
    async def exercise():
        database = Database(f"sqlite+aiosqlite:///{tmp_path / 'legacy.sqlite'}")
        user_id = uuid4()
        try:
            async with database.engine.begin() as conn:
                await conn.run_sync(lambda c: Base.metadata.create_all(
                    c, tables=[t for t in Base.metadata.sorted_tables if t.name not in research]))
                await conn.execute(User.__table__.insert().values(id=user_id, auth_type='access_code', email='upgrade@example.invalid'))
            with pytest.raises(ValueError, match='缺少会话表'):
                await initialize_conversation_schema(database)
            await initialize_conversation_schema(database, upgrade_research=True)
            await initialize_conversation_schema(database, upgrade_research=True)
            async with database.engine.connect() as conn:
                assert await conn.scalar(select(User.id)) == user_id
                names = await conn.run_sync(lambda c: set(inspect(c).get_table_names()))
                assert names == set(Base.metadata.tables)
        finally:
            await database.close()
    asyncio.run(exercise())


@pytest.mark.parametrize('upgrade_research', [False, True])
def test_initializer_rejects_foreign_tables_without_adding_harness_tables(tmp_path, upgrade_research):
    """A shared database with unrelated tables cannot be silently claimed."""
    async def exercise():
        database = Database(f"sqlite+aiosqlite:///{tmp_path / 'foreign.sqlite'}")
        try:
            async with database.engine.begin() as connection:
                await connection.execute(text("CREATE TABLE documents (id integer PRIMARY KEY)"))
            with pytest.raises(ValueError, match='专用数据库'):
                await initialize_conversation_schema(database, upgrade_research=upgrade_research)
            async with database.engine.connect() as connection:
                names = await connection.run_sync(lambda sync: inspect(sync).get_table_names())
            assert names == ["documents"]
        finally:
            await database.close()
    asyncio.run(exercise())


@pytest.mark.parametrize('upgrade_research', [False, True])
def test_initializer_rejects_incomplete_existing_conversations_table(tmp_path, upgrade_research):
    """A colliding legacy table must fail before creating the missing tables."""
    async def exercise():
        database = Database(f"sqlite+aiosqlite:///{tmp_path / 'stale.sqlite'}")
        try:
            async with database.engine.begin() as connection:
                await connection.execute(text("CREATE TABLE conversations (id text PRIMARY KEY)"))
            with pytest.raises(ValueError, match='结构不兼容'):
                await initialize_conversation_schema(database, upgrade_research=upgrade_research)
            async with database.engine.connect() as connection:
                names = await connection.run_sync(lambda sync: inspect(sync).get_table_names())
            assert names == ["conversations"]
        finally:
            await database.close()
    asyncio.run(exercise())


def test_initializer_rejects_checkpoint_only_database_before_creating_tables(tmp_path):
    """An unrelated table named checkpoints is not proof of an owned database."""
    async def exercise():
        database = Database(f"sqlite+aiosqlite:///{tmp_path / 'checkpoint-only.sqlite'}")
        try:
            async with database.engine.begin() as connection:
                await connection.execute(text("CREATE TABLE checkpoints (id text)"))
            with pytest.raises(ValueError, match='结构不兼容'):
                await initialize_conversation_schema(database)
            async with database.engine.connect() as connection:
                names = await connection.run_sync(lambda sync: inspect(sync).get_table_names())
            assert names == ["checkpoints"]
        finally:
            await database.close()
    asyncio.run(exercise())


def test_initializer_rejects_business_tables_without_primary_keys(tmp_path):
    """Matching column names alone do not make a legacy schema compatible."""
    async def exercise():
        database = Database(f"sqlite+aiosqlite:///{tmp_path / 'missing-keys.sqlite'}")
        try:
            async with database.engine.begin() as connection:
                for table in Base.metadata.sorted_tables:
                    columns = ", ".join(f'"{column.name}" TEXT' for column in table.columns)
                    await connection.execute(text(f'CREATE TABLE "{table.name}" ({columns})'))
            with pytest.raises(ValueError, match='结构不兼容'):
                await initialize_conversation_schema(database)
        finally:
            await database.close()
    asyncio.run(exercise())


def test_strict_initializer_rejects_tables_in_another_schema(tmp_path):
    """Service startup must not claim a database used by another schema."""
    async def exercise():
        database = Database(f"sqlite+aiosqlite:///{tmp_path / 'another-schema.sqlite'}")
        try:
            async with database.engine.begin() as connection:
                await connection.execute(text("ATTACH DATABASE ':memory:' AS other"))
                await connection.execute(text("CREATE TABLE other.documents (id integer)"))
            with pytest.raises(ValueError, match='专用数据库'):
                await initialize_conversation_schema(database, require_dedicated=True)
        finally:
            await database.close()
    asyncio.run(exercise())


def test_strict_initializer_rejects_views_in_another_schema(tmp_path):
    """A schema used only for views is still another project's data."""
    async def exercise():
        database = Database(f"sqlite+aiosqlite:///{tmp_path / 'another-view.sqlite'}")
        try:
            async with database.engine.begin() as connection:
                await connection.execute(text("ATTACH DATABASE ':memory:' AS other"))
                await connection.execute(text("CREATE VIEW other.report AS SELECT 1 AS id"))
            with pytest.raises(ValueError, match='专用数据库'):
                await initialize_conversation_schema(database, require_dedicated=True)
        finally:
            await database.close()
    asyncio.run(exercise())


def test_strict_initializer_rejects_unrelated_view_in_default_schema(tmp_path):
    """A view-only default schema is not an empty dedicated database."""
    async def exercise():
        database = Database(f"sqlite+aiosqlite:///{tmp_path / 'default-view.sqlite'}")
        try:
            async with database.engine.begin() as connection:
                await connection.execute(text("CREATE VIEW report AS SELECT 1 AS id"))
            with pytest.raises(ValueError, match='专用数据库'):
                await initialize_conversation_schema(database, require_dedicated=True)
        finally:
            await database.close()
    asyncio.run(exercise())


@pytest.mark.parametrize("checkpoint_tables", [
    ["checkpoints"],
    ["checkpoints", "checkpoint_blobs", "checkpoint_writes", "checkpoint_migrations"],
])
def test_initializer_rejects_incomplete_checkpoint_layout(tmp_path, checkpoint_tables):
    """A named-but-invalid checkpointer schema cannot be trusted at startup."""
    async def exercise():
        database = Database(f"sqlite+aiosqlite:///{tmp_path / 'bad-checkpoints.sqlite'}")
        try:
            async with database.engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
                for table_name in checkpoint_tables:
                    await connection.execute(text(f'CREATE TABLE "{table_name}" (id text)'))
            with pytest.raises(ValueError, match='结构不兼容'):
                await initialize_conversation_schema(database)
        finally:
            await database.close()
    asyncio.run(exercise())


def test_initializer_rejects_missing_user_identity_uniqueness(tmp_path):
    """Without the email uniqueness constraint, identity upsert is unsafe."""
    async def exercise():
        database = Database(f"sqlite+aiosqlite:///{tmp_path / 'missing-unique.sqlite'}")
        try:
            schema = MetaData()
            for original in Base.metadata.sorted_tables:
                original.to_metadata(schema)
            users = schema.tables["users"]
            for constraint in tuple(users.constraints):
                if isinstance(constraint, UniqueConstraint) and set(constraint.columns.keys()) == {"email"}:
                    users.constraints.remove(constraint)
            async with database.engine.begin() as connection:
                await connection.run_sync(schema.create_all)
            with pytest.raises(ValueError, match='结构不兼容'):
                await initialize_conversation_schema(database)
        finally:
            await database.close()
    asyncio.run(exercise())


def test_initializer_rejects_wrong_business_column_type(tmp_path):
    """A colliding users table with TEXT IDs must not be accepted as UUID IDs."""
    async def exercise():
        database = Database(f"sqlite+aiosqlite:///{tmp_path / 'wrong-type.sqlite'}")
        try:
            schema = MetaData()
            for original in Base.metadata.sorted_tables:
                original.to_metadata(schema)
            schema.tables["users"].c.id.type = Text()
            async with database.engine.begin() as connection:
                await connection.run_sync(schema.create_all)
            with pytest.raises(ValueError, match='结构不兼容'):
                await initialize_conversation_schema(database)
        finally:
            await database.close()
    asyncio.run(exercise())


def test_initializer_rejects_checkpoint_tables_without_primary_keys(tmp_path):
    """Checkpoint tables with familiar names and columns cannot be arbitrary heaps."""
    async def exercise():
        database = Database(f"sqlite+aiosqlite:///{tmp_path / 'checkpoint-keys.sqlite'}")
        layouts = {
            "checkpoints": "thread_id, checkpoint_ns, checkpoint_id, checkpoint, metadata",
            "checkpoint_blobs": "thread_id, checkpoint_ns, channel, version, blob",
            "checkpoint_writes": "thread_id, checkpoint_ns, checkpoint_id, task_id, idx, blob",
            "checkpoint_migrations": "v",
        }
        try:
            async with database.engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
                for name, fields in layouts.items():
                    columns = ", ".join(f'"{field.strip()}" TEXT' for field in fields.split(","))
                    await connection.execute(text(f'CREATE TABLE "{name}" ({columns})'))
            with pytest.raises(ValueError, match='结构不兼容'):
                await initialize_conversation_schema(database)
        finally:
            await database.close()
    asyncio.run(exercise())
