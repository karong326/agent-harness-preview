import pytest
from sqlalchemy import select
from agent_harness.conversations.models import UserMemory
from test_conversation_repository import repo, users, anyio_backend

@pytest.mark.anyio
async def test_manual_memories_are_owned_versioned_and_never_automatically_overwritten(repo, users):
    alice, bob = users.alice.id, users.bob.id
    item = await repo.create_account_memory(alice, '回答风格', 'preference', '简洁')
    assert item.source_turn_id is None
    assert await repo.list_account_memories(bob) == []
    assert await repo.update_account_memory(bob, item.id, 1, value='泄露') is None
    changed = await repo.update_account_memory(alice, item.id, 1, value='详细', status='inactive')
    assert changed.version == 2
    assert await repo.active_memories(alice) == []
    with pytest.raises(ValueError, match='记忆版本冲突'):
        await repo.update_account_memory(alice, item.id, 1, value='旧版本覆盖')
    enabled = await repo.update_account_memory(alice, changed.id, 2, status='active')
    assert (await repo.active_memories(alice))[0].value == '详细'
    conversation = await repo.create_conversation(alice)
    turn = await repo.allocate_turn(alice, conversation.id, 'memory-source', '请记住')
    assert await repo.save_memory(alice, item.key, 'preference', '静默覆盖', turn.id) is None
    assert await repo.save_memory(alice, 'ordinary', 'preference', '无来源', None) is None
    deleted = await repo.update_account_memory(alice, enabled.id, 3, status='deleted')
    assert deleted.version == 4
    assert await repo.list_account_memories(alice) == []
    assert await repo.active_memories(alice) == []
    async with repo.database.session() as session:
        rows = list(await session.scalars(select(UserMemory).where(UserMemory.key == item.key)))
    assert len(rows) == 4
    assert rows[-1].status == 'deleted'

@pytest.mark.anyio
async def test_manual_key_duplicate_is_conflict(repo, users):
    await repo.create_account_memory(users.alice.id, '语言', 'preference', '中文')
    with pytest.raises(ValueError, match='记忆已存在'):
        await repo.create_account_memory(users.alice.id, '语言', 'preference', '英文')

def test_account_memory_startup_requires_explicit_upgrade(tmp_path):
    import asyncio
    from sqlalchemy import MetaData, inspect
    from agent_harness.conversations.repository import initialize_conversation_schema
    from agent_harness.conversations.models import Base
    from agent_harness.infrastructure.database import Database
    async def exercise():
        database = Database(f"sqlite+aiosqlite:///{tmp_path / 'memory-legacy.sqlite'}")
        legacy = MetaData()
        for table in Base.metadata.sorted_tables:
            table.to_metadata(legacy)
        legacy.tables['user_memories'].c.source_turn_id.nullable = False
        try:
            async with database.engine.begin() as conn:
                await conn.run_sync(legacy.create_all)
            with pytest.raises(ValueError, match='migrate-account-memory'):
                await initialize_conversation_schema(database)
            async with database.engine.connect() as conn:
                columns = await conn.run_sync(lambda c: inspect(c).get_columns('user_memories'))
                assert next(c for c in columns if c['name'] == 'source_turn_id')['nullable'] is False
        finally:
            await database.close()
    asyncio.run(exercise())

@pytest.mark.anyio
async def test_explicit_memory_upgrade_preserves_foreign_keys_and_existing_rows(repo, users):
    from sqlalchemy import inspect, text
    from agent_harness.conversations.repository import initialize_conversation_schema
    conversation = await repo.create_conversation(users.alice.id)
    turn = await repo.allocate_turn(users.alice.id, conversation.id, 'legacy-memory', 'remember')
    memory = await repo.save_memory(users.alice.id, 'style', 'preference', 'brief', turn.id)
    async with repo.database.engine.begin() as conn:
        await conn.execute(text('ALTER TABLE user_memories ALTER COLUMN source_turn_id SET NOT NULL'))
    with pytest.raises(ValueError, match='migrate-account-memory'):
        await initialize_conversation_schema(repo.database)
    await initialize_conversation_schema(repo.database, upgrade_account_memory=True)
    await initialize_conversation_schema(repo.database, upgrade_account_memory=True)
    persisted = (await repo.active_memories(users.alice.id))[0]
    assert persisted.id == memory.id and persisted.source_turn_id == turn.id
    async with repo.database.engine.connect() as conn:
        fks = await conn.run_sync(lambda c: inspect(c).get_foreign_keys('user_memories'))
    assert any(f['referred_table'] == 'chat_turns' for f in fks)
    assert await repo.create_account_memory(users.alice.id, 'new', 'long_term', 'fact')

@pytest.mark.anyio
async def test_account_memory_http_auth_owner_and_stale_version(repo, users):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from agent_harness.auth.router import require_user
    from agent_harness.auth.contracts import AuthenticatedUser
    from agent_harness.conversations.memory_router import create_account_memory_router
    app = FastAPI()
    app.state.conversation_repository = repo
    app.include_router(create_account_memory_router())
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        assert (await client.get('/api/account/memories')).status_code == 401
        app.dependency_overrides[require_user] = lambda: AuthenticatedUser(users.alice.id, users.alice.email)
        created = await client.post('/api/account/memories', json={'key':'language','category':'preference','value':'Chinese'})
        assert created.status_code == 201
        item = created.json()
        assert item['source_turn_id'] is None
        path = '/api/account/memories/' + item['id']
        app.dependency_overrides[require_user] = lambda: AuthenticatedUser(users.bob.id, users.bob.email)
        assert (await client.get('/api/account/memories')).json() == []
        assert (await client.patch(path, json={'expected_version':1,'value':'stolen'})).status_code == 404
        assert (await client.delete(path + '?expected_version=1')).status_code == 404
        app.dependency_overrides[require_user] = lambda: AuthenticatedUser(users.alice.id, users.alice.email)
        changed = await client.patch(path, json={'expected_version':1,'status':'inactive'})
        assert changed.status_code == 200 and changed.json()['version'] == 2
        assert (await client.patch(path, json={'expected_version':1,'value':'stale'})).status_code == 409
        assert (await client.post('/api/account/memories', json={'key':'bad','category':'other','value':'x'})).status_code == 422
        assert (await client.delete('/api/account/memories/' + changed.json()['id'] + '?expected_version=2')).status_code == 200
        assert (await client.get('/api/account/memories')).json() == []

@pytest.mark.anyio
async def test_account_memory_migration_refuses_foreign_database_without_mutation(tmp_path):
    from sqlalchemy import inspect, text
    from agent_harness.infrastructure.database import Database
    from agent_harness.conversations.repository import initialize_conversation_schema
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'foreign-memory.sqlite'}")
    try:
        async with database.engine.begin() as conn:
            await conn.execute(text('CREATE TABLE unrelated (id INTEGER PRIMARY KEY)'))
        with pytest.raises(ValueError, match='会话服务需要专用数据库'):
            await initialize_conversation_schema(database, require_dedicated=True, upgrade_account_memory=True)
        async with database.engine.connect() as conn:
            names = await conn.run_sync(lambda c: inspect(c).get_table_names())
        assert names == ['unrelated']
    finally:
        await database.close()
