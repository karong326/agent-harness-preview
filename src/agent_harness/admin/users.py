"""访问码账号管理；先停用，再可重试清理所属项目的数据。"""
from __future__ import annotations

import asyncio
import hashlib
import re
import shutil
from contextlib import asynccontextmanager, ExitStack
from pathlib import Path
from uuid import UUID

from filelock import FileLock, Timeout


class AdminUsersError(ValueError):
    def __init__(self, status_code, detail):
        super().__init__(detail)
        self.status_code, self.detail = status_code, detail


class AdminUsers:
    def __init__(self, repository, harness, checkpointer, conversation_service, material_service):
        self.repository, self.harness, self.checkpointer = repository, harness, checkpointer
        self.conversation_service, self.material_service = conversation_service, material_service
        self._locks = {}
        self._requests = {}

    @asynccontextmanager
    async def request_guard(self, user_id):
        """普通请求并发通行；删除期间等待，已在途请求阻止删除。"""
        key = str(UUID(str(user_id)))
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            self._requests[key] = self._requests.get(key, 0) + 1
        try:
            yield
        finally:
            async with lock:
                self._requests[key] -= 1
                if not self._requests[key]:
                    self._requests.pop(key, None)

    @asynccontextmanager
    async def user_guard(self, user_id):
        key = str(UUID(str(user_id)))
        async with self._locks.setdefault(key, asyncio.Lock()):
            if self._requests.get(key):
                raise AdminUsersError(409, "用户仍有请求正在处理，请稍后重试")
            yield

    async def list_users(self, offset=0, limit=50):
        if offset < 0 or not 1 <= limit <= 200:
            raise AdminUsersError(400, "分页参数无效")
        return await self.repository.list_access_users(offset, limit)

    async def _access_user(self, user_id):
        try:
            user_id = UUID(str(user_id))
        except ValueError as exc:
            raise AdminUsersError(400, "用户 ID 无效") from exc
        user = await self.repository.get_user(user_id)
        if user is None or user.auth_type not in {"access_token", "access_token_disabled"}:
            raise AdminUsersError(404, "访问码用户不存在")
        return user

    async def set_enabled(self, user_id, enabled):
        async with self.user_guard(user_id):
            user = await self._access_user(user_id)
            if not await self.repository.set_access_user_enabled(user.id, enabled):
                raise AdminUsersError(404, "访问码用户不存在")
            return {"id": str(user.id), "enabled": enabled}

    def _safe(self, target):
        root = Path(self.harness.settings.data_dir).resolve()
        target = Path(target).resolve()
        if target == root or not target.is_relative_to(root):
            raise ValueError("清理路径超出本项目数据目录")
        return target

    def _remove(self, target):
        target = self._safe(target)
        if target.is_dir():
            shutil.rmtree(target)
        elif target.exists():
            target.unlink()

    def _ledger_inventory(self, user_id):
        with self.harness.ledger.connect() as db:
            return [(row[0], row[1]) for row in db.execute(
                "SELECT id,status FROM runs WHERE user_id=?", (str(user_id),))]

    async def delete_user(self, user_id):
        async with self.user_guard(user_id):
            user = await self._access_user(user_id)
            conversations, turns = await self.repository.access_user_inventory(user.id)
            runs = self._ledger_inventory(user.id)
            tasks = getattr(getattr(self.conversation_service, "jobs", None), "tasks", {})
            if any(turn.status in {"routing", "queued", "running", "waiting"} or
                   (str(turn.id) in tasks and not tasks[str(turn.id)].done()) for turn in turns):
                raise AdminUsersError(409, "用户仍有活动会话或后台任务，请先停止任务")
            if any(status in {"created", "running", "waiting"} for _, status in runs):
                raise AdminUsersError(409, "用户仍有活动运行，请先停止任务")
            materials = self.material_service.store.list_owned(str(user.id)) if self.material_service else []
            material_tasks = getattr(getattr(self.material_service, "jobs", None), "tasks", {})
            if any(row["status"] in {"queued", "parsing"} or
                   (row["id"] in material_tasks and not material_tasks[row["id"]].done()) for row in materials):
                raise AdminUsersError(409, "用户仍有资料正在上传或解析")
            root = Path(self.harness.settings.data_dir).resolve()
            run_ids = sorted({run_id for run_id, _ in runs} | {turn.run_id for turn in turns if turn.run_id})
            # 会话关联不能单独授权清理运行；仍须核验权威账本归属。
            with self.harness.ledger.connect() as db:
                for run_id in run_ids:
                    if not re.fullmatch(r"[0-9a-f]{32}", run_id):
                        raise AdminUsersError(409, "运行关联记录异常，尚未删除任何数据，请先核查")
                    owner = db.execute("SELECT user_id FROM runs WHERE id=?", (run_id,)).fetchone()
                    if owner is not None and owner[0] != str(user.id):
                        raise AdminUsersError(409, "运行归属与账号不一致，尚未删除任何数据，请先核查")
            try:
                # 运行器持有同一文件锁；不删除锁文件，避免另一个进程持有旧 inode。
                with ExitStack() as locks:
                    for run_id in run_ids:
                        self._safe(root / "runs" / run_id)
                        locks.enter_context(FileLock(str(self._safe(root / f"{run_id}.lock")), timeout=0))
                    await self.repository.set_access_user_enabled(user.id, False)
                    for conversation_id in conversations:
                        await self.checkpointer.adelete_thread(str(conversation_id))
                    # Harness 的运行检查点与会话检查点可以使用不同后端。
                    if run_ids:
                        with self.harness.saver(self.harness.settings) as saver:
                            for run_id in run_ids:
                                saver.delete_thread(run_id)
                    identity = hashlib.sha256(str(user.id).encode()).hexdigest()
                    for target in (root / "user-skills" / identity, root / "user-mcp" / identity):
                        self._remove(target)
                    if self.material_service:
                        self._remove(self.material_service.store.root / str(user.id))
                        self.material_service.store.delete_owned(str(user.id))
                    for run_id in run_ids:
                        self._remove(root / "runs" / run_id)
                    with self.harness.ledger.connect() as db:
                        for run_id in run_ids:
                            for table in ("calls", "events"):
                                db.execute(f"DELETE FROM {table} WHERE run_id=?", (run_id,))
                        db.execute("DELETE FROM runs WHERE user_id=?", (str(user.id),))
                        db.execute("DELETE FROM memories WHERE user_id=?", (str(user.id),))
                    await self.repository.delete_access_user_data(user.id)
            except Timeout as exc:
                raise AdminUsersError(409, "用户运行仍被执行器占用") from exc
            except AdminUsersError:
                raise
            except Exception as exc:
                raise AdminUsersError(500, "清理未完成；账号保持禁用，可重试删除") from exc
            return {"id": str(user.id), "deleted": True}

    async def clear_users(self):
        # 固定快照，避免删除后分页游标跳过账号。
        ids, offset = [], 0
        while True:
            page = await self.list_users(offset, 200)
            ids.extend(item["id"] for item in page["items"])
            offset += len(page["items"])
            if offset >= page["total"] or not page["items"]:
                break
        deleted, skipped = 0, []
        for user_id in ids:
            try:
                await self.delete_user(user_id)
                deleted += 1
            except AdminUsersError as exc:
                skipped.append({"id": user_id, "reason": exc.detail})
        return {"deleted": deleted, "skipped": skipped}
