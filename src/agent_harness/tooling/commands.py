"""执行可信配置中注册的命令，返回可直接验收的进程回执。

tools 与 verification 共用 run_command，模型只能选 profile 名，不能拼接 shell。
local 模式是受信任命令执行器；docker 模式每次创建独立容器，限制网络/资源，
超时清理该次容器且不降级到本机。标准输出落盘，退出码、哈希和耗时进入反馈。
"""
from __future__ import annotations

import subprocess
import sys
import time
import uuid

from agent_harness.tasks.contracts import CommandConfig
from agent_harness.infrastructure.logger import setup_logger
from agent_harness.artifacts.workspace import Workspace

logger = setup_logger(__name__)


def run_command(spec: CommandConfig, workspace: Workspace) -> dict:
    argv = [sys.executable if part == "{python}" else part for part in spec.argv]
    container = "harness-" + uuid.uuid4().hex
    if spec.backend == "docker":
        argv = ["docker", "run", "--rm", "--name", container, "--network", "none",
                "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                "--memory", "512m", "--cpus", "1", "--pids-limit", "128",
                "--tmpfs", "/tmp:rw,nosuid,size=64m", "--mount",
                f"type=bind,source={workspace.root},target=/workspace", "-w", "/workspace",
                spec.image, *["python" if x == "{python}" else x for x in spec.argv]]
    started = time.monotonic()
    # 直接写文件避免超大 stdout 占满内存。失败和超时也保留证据。
    log_name = f".evidence/command-{uuid.uuid4().hex}.log"
    log = workspace.path(log_name)
    log.parent.mkdir(parents=True, exist_ok=True)
    timed_out = False
    with log.open("wb") as stream:
        process = subprocess.Popen(argv, cwd=workspace.root, stdout=stream,
                                   stderr=subprocess.STDOUT, shell=False)
        try:
            code = process.wait(timeout=spec.timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            logger.warning("命令超时，准备终止：backend=%s，timeout=%s", spec.backend, spec.timeout)
            if spec.backend == "docker":
                subprocess.run(["docker", "rm", "-f", container], capture_output=True, timeout=15)
            elif sys.platform == "win32":
                subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                               capture_output=True, timeout=15)
            process.kill()
            process.wait(timeout=10)
            code = -1
    with log.open("rb") as stream:
        output = stream.read(16000).decode("utf-8", errors="replace")
    return {"exit_code": code, "timed_out": timed_out,
            "seconds": round(time.monotonic() - started, 3), "output": output,
            "evidence": workspace.describe(log)}
