"""使用隔离 SQLite 业务库验证账号边界及可重试清理。"""
import asyncio
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, select

from agent_harness.admin.users import AdminUsers, AdminUsersError
from agent_harness.auth.router import require_admin
from agent_harness.auth.service import AuthenticationError, AuthService
from agent_harness.conversations.models import Base, ChatTurn, Conversation, ConversationEvent, User, UserMemory
from agent_harness.conversations.repository import ConversationRepository
from agent_harness.infrastructure.database import Database
from agent_harness.materials.service import MaterialService
from agent_harness.infrastructure.storage import Ledger


@pytest.fixture
def anyio_backend():
    return "asyncio"


class Saver:
    def __init__(self):
        self.deleted = []
        self.fail = False

    async def adelete_thread(self, key):
        if self.fail:
            raise RuntimeError("unavailable")
        self.deleted.append(key)

    def delete_thread(self, key):
        self.deleted.append(key)


@pytest.fixture
async def parts(tmp_path):
    db = Database(f"sqlite+aiosqlite:///{tmp_path / 'business.sqlite'}")
    @event.listens_for(db.engine.sync_engine, 'connect')
    def enable_foreign_keys(connection, _record):
        connection.execute('PRAGMA foreign_keys=ON')
    async with db.engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    repository = ConversationRepository(db)
    saver = Saver()

    @contextmanager
    def run_saver(settings):
        yield saver

    harness = SimpleNamespace(settings=SimpleNamespace(data_dir=str(tmp_path)),
        ledger=Ledger(tmp_path), saver=run_saver)
    materials = MaterialService(tmp_path / "materials")
    service = AdminUsers(repository, harness, saver, SimpleNamespace(jobs=SimpleNamespace(tasks={})), materials)
    async with db.sessions.begin() as session:
        user = User(email="access-test@local", auth_type="access_token", visitor_key_hash="abc")
        email = User(email="person@example.test", auth_type="email")
        session.add_all([user, email])
    yield service, repository, user, email, saver
    await db.close()


@pytest.mark.anyio
async def test_listing_and_email_protection(parts):
    service, repository, user, email, _ = parts
    page = await service.list_users()
    assert page["total"] == 1 and page["items"][0]["id"] == str(user.id)
    for operation in (service.delete_user(email.id), service.set_enabled(email.id, False)):
        with pytest.raises(AdminUsersError) as error:
            await operation
        assert error.value.status_code == 404
    assert (await repository.get_user(email.id)).auth_type == "email"


@pytest.mark.anyio
async def test_disabled_and_deleted_identity_invalidates_existing_jwt(parts):
    service, repository, user, _, _ = parts
    async def not_revoked(token):
        return False
    settings = SimpleNamespace(jwt_secret="testing-secret-that-is-at-least-32-bytes", jwt_algorithm="HS256", jwt_hours=1, admin_access_code="fixture-admin-code")
    auth = AuthService(settings, repository, SimpleNamespace(is_token_revoked=not_revoked))
    token = auth.issue_token(user.id, user.email)
    assert (await auth.authenticate_token(token)).id == user.id
    await service.set_enabled(user.id, False)
    with pytest.raises(AuthenticationError):
        await auth.authenticate_token(token)
    await service.set_enabled(user.id, True)
    assert (await auth.authenticate_token(token)).id == user.id
    await service.delete_user(user.id)
    with pytest.raises(AuthenticationError):
        await auth.authenticate_token(token)


@pytest.mark.anyio
async def test_cleans_owned_records_and_preserves_other_user(parts):
    service, repository, user, email, saver = parts
    conversation = await repository.create_conversation(user.id)
    turn = await repository.allocate_turn(user.id, conversation.id, "request", "question")
    async with repository.database.sessions.begin() as session:
        saved = await session.get(ChatTurn, turn.id)
        saved.status = "completed"
        saved.run_id = "a" * 32
        session.add(ConversationEvent(seq=1, conversation_id=conversation.id, turn_id=turn.id, kind="answer", payload={}))
        session.add(UserMemory(user_id=user.id, key="one", category="test", value="secret", source_turn_id=turn.id))
    ledger = service.harness.ledger
    ledger.create("a" * 32, {"user_id": str(user.id)}, {})
    ledger.status("a" * 32, "succeeded")
    artifact = ledger.artifact_root("a" * 32)
    artifact.mkdir(parents=True)
    (artifact / "private.txt").write_text("private")
    material = service.material_service.store.create(str(user.id), "file.txt")
    directory = service.material_service.store.directory(material)
    service.material_service.store.update(material["id"], status="ready")
    await service.delete_user(user.id)
    assert await repository.get_user(user.id) is None
    assert await repository.get_user(email.id) is not None
    assert str(conversation.id) in saver.deleted and "a" * 32 in saver.deleted
    assert not artifact.exists() and not directory.exists()
    assert not service.material_service.store.list_owned(str(user.id))
    async with repository.database.session() as session:
        for model in (Conversation, ChatTurn, ConversationEvent, UserMemory):
            assert not list(await session.scalars(select(model)))
    with ledger.connect() as db:
        assert db.execute("SELECT count(*) FROM runs").fetchone()[0] == 0


@pytest.mark.anyio
async def test_active_user_is_skipped_and_failure_stays_disabled(parts):
    service, repository, user, _, saver = parts
    conversation = await repository.create_conversation(user.id)
    turn = await repository.allocate_turn(user.id, conversation.id, "request", "question")
    result = await service.clear_users()
    assert result["deleted"] == 0 and len(result["skipped"]) == 1
    async with repository.database.sessions.begin() as session:
        (await session.get(ChatTurn, turn.id)).status = "completed"
    saver.fail = True
    with pytest.raises(AdminUsersError) as failure:
        await service.delete_user(user.id)
    assert failure.value.status_code == 500
    assert (await repository.get_user(user.id)).auth_type == "access_token_disabled"
    saver.fail = False
    assert (await service.clear_users())["deleted"] == 1


def test_regular_user_receives_403():
    from agent_harness.auth.contracts import AuthenticatedUser
    from agent_harness.auth.router import require_user
    app = FastAPI()
    app.dependency_overrides[require_user] = lambda: AuthenticatedUser(uuid4(), "access@local", "user")
    @app.get("/admin")
    def admin(user=Depends(require_admin)):
        return {}
    with TestClient(app) as client:
        assert client.get("/admin").status_code == 403

@pytest.mark.anyio
async def test_cross_account_run_link_cannot_delete_another_users_artifact(parts):
    service, repository, user, other, _ = parts
    conversation = await repository.create_conversation(user.id)
    turn = await repository.allocate_turn(user.id, conversation.id, 'request', 'question')
    run_id = 'b' * 32
    async with repository.database.sessions.begin() as session:
        saved = await session.get(ChatTurn, turn.id)
        saved.status, saved.run_id = 'completed', run_id
    ledger = service.harness.ledger
    ledger.create(run_id, {'user_id': str(other.id)}, {})
    ledger.status(run_id, 'succeeded')
    artifact = ledger.artifact_root(run_id)
    artifact.mkdir(parents=True)
    (artifact / 'other.txt').write_text('belongs to another account')
    with pytest.raises(AdminUsersError) as error:
        await service.delete_user(user.id)
    assert error.value.status_code == 409
    assert (artifact / 'other.txt').exists()
    assert await repository.get_user(user.id) is not None

@pytest.mark.anyio
async def test_normal_requests_are_concurrent_but_block_account_deletion(parts):
    service, repository, user, _, _ = parts
    async with service.request_guard(user.id):
        async def second_request():
            async with service.request_guard(user.id):
                return True
        assert await asyncio.wait_for(second_request(), 1)
        with pytest.raises(AdminUsersError) as error:
            await service.delete_user(user.id)
        assert error.value.status_code == 409
    assert await repository.get_user(user.id) is not None
    assert (await service.delete_user(user.id))['deleted']
