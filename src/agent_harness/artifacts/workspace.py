"""任务工作目录和可追溯产物。

runtime 为每个 run 创建独立目录；工具和 verification 共用本模块解析路径。
拒绝越界、驱动器路径和符号链接逃逸；写入采用同目录原子替换；交付扫描产生
稳定内容哈希、大小与相对路径。工作区限制仅约束文件工具，不冒充进程沙箱。
"""
from __future__ import annotations

import hashlib
import os
import tempfile
import time
from pathlib import Path


class Workspace:
    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def path(self, name: str) -> Path:
        normalized = name.replace("\\", "/")
        if any(part.startswith('.harness-tmp-') for part in normalized.split('/')):
            raise ValueError('临时工作区名称为系统保留')
        if ":" in normalized or normalized.startswith("//") or ".." in normalized.split("/"):
            raise ValueError("路径必须位于任务工作区内")
        result = (self.root / normalized.lstrip("/")).resolve()
        if not result.is_relative_to(self.root):
            raise ValueError("路径超出任务工作区")
        return result

    def write(self, name: str, content: str) -> dict:
        return self.write_bytes(name, content.encode("utf-8"))

    def write_bytes(self, name: str, content: bytes) -> dict:
        self.assert_mutable(name)
        path = self.path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".harness-tmp-")
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            for attempt in range(5):
                try:
                    os.replace(temp, path)
                    break
                except OSError as error:
                    # Windows可能将临时替换冲突报告为
                    # 拒绝访问（5），而不仅是共享或锁冲突。
                    # 限制重试次数；不得修改访问控制或删除旧文件。
                    if getattr(error, 'winerror', None) not in {5, 32, 33} or attempt == 4:
                        raise
                    time.sleep(0.05 * (attempt + 1))
        finally:
            if os.path.exists(temp):
                try:
                    os.unlink(temp)
                except OSError:
                    # Windows仍占用临时文件时，保留最初的写入错误；
                    # 临时文件绝不作为交付产物。
                    pass
        return self.describe(path)

    def assert_mutable(self, name: str) -> None:
        from agent_harness.tasks.work_contract import policy_path
        import json
        relative=self.path(name).relative_to(self.root).as_posix().casefold()
        policy=policy_path(self)
        if policy.exists():
            protected=json.loads(policy.read_text(encoding='utf-8')).get('preserved',{})
            if relative in {p.casefold() for p in protected}:
                raise PermissionError('本轮要求保持不变，不能修改、移动或删除该文件：'+name)

    def describe(self, path: Path) -> dict:
        path = self.path(str(path.relative_to(self.root)))
        return {"path": path.relative_to(self.root).as_posix(),
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "bytes": path.stat().st_size}

    def manifest(self) -> list[dict]:
        return [self.describe(p) for p in sorted(self.root.rglob("*"))
                if p.is_file() and not p.is_symlink() and not p.name.startswith('.harness-tmp-')]
