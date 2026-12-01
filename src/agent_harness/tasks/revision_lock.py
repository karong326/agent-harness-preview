'为本地共享运行目录中的跨进程更新排序。'
import asyncio
from contextlib import asynccontextmanager
import hashlib
from pathlib import Path
import time
from filelock import FileLock,Timeout


@asynccontextmanager
async def revision_guard(data_dir,user_id,conversation_id,timeout=30):
    if data_dir is None:
        yield
        return
    root=Path(data_dir)/'.revision-locks';root.mkdir(parents=True,exist_ok=True)
    identity=hashlib.sha256(f'{user_id}:{conversation_id}'.encode()).hexdigest()
    lock=FileLock(str(root/f'{identity}.lock'),timeout=0)
    deadline=time.monotonic()+timeout
    while True:
        try:
            lock.acquire(timeout=0)
            break
        except Timeout:
            if time.monotonic()>=deadline:raise ValueError('当前任务更新正在处理中，请稍后重试；原任务保持不变') from None
            await asyncio.sleep(.02)
    try:yield
    finally:lock.release()
