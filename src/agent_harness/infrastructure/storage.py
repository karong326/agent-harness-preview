"""持久化运行账本、事件、显式记忆与工具回执。

runtime 写入 run 元数据；middleware 按调用 ID 记录工具状态；API/CLI 用游标读取
事件。SQLite WAL 是单机元数据账本，图的 checkpoint 另由官方 SQLite/PostgresSaver
处理。事件是追加记录且提交后才通知观察者；敏感配置值在日志边界统一遮蔽。
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def redact(value):
    if isinstance(value, dict):
        return {k: "[REDACTED]" if re.search(r"api.?key|password|secret|authorization|dsn|^(?:token|(?:access|refresh|auth|bearer)[_-]?token)\Z", k, re.I)
                else redact(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    if isinstance(value, str):
        for key, secret in os.environ.items():
            if len(secret) >= 8 and re.search(r"API.?KEY|PASSWORD|SECRET|TOKEN|DSN", key, re.I):
                value = value.replace(secret, "[REDACTED]")
        return re.sub(r"(postgres(?:ql)?(?:\+[A-Za-z0-9_]+)?://)[^@\s]+@", r"\1[REDACTED]@", value)
    return value


def console_line(event: dict) -> str | None:
    """将少量关键事件变成稳定的终端摘要；其余事件只保存在账本。"""
    prefix = f"[{event['run_id'][:8]}]"
    kind, data = event["type"], event["data"]
    if kind == "created":
        return f"{prefix} 已创建：{len(data.get('checks', []))} 项验收条件"
    if kind == "service":
        return f"{prefix} {'恢复执行' if data.get('action') == 'resume' else '开始执行'}"
    if kind == "phase":
        names = {"executing": "执行", "reviewing": "验收", "revising": "修正", "succeeded": "交付成功", "failed": "执行失败"}
        phase = names.get(data.get("phase"))
        return f"{prefix} 阶段：{phase}（第 {data.get('revision', 0) + 1} 轮）" if phase else None
    if kind == "plan_update":
        todos = data.get("todos", [])
        counts = {status: sum(t.get("status") == status for t in todos) for status in ("in_progress", "pending", "completed")}
        return f"{prefix} 计划：进行中 {counts['in_progress']}，待办 {counts['pending']}，完成 {counts['completed']}"
    if kind == "tool_start":
        return f"{prefix} 工具：{data.get('tool')}（开始）"
    if kind == "tool_end":
        result = "失败" if data.get("failed") else "完成"
        return f"{prefix} 工具：{data.get('tool')}（{result}，{data.get('seconds', 0)} 秒）"
    if kind == "check_result":
        result = "通过" if data.get("passed") else "未通过"
        return f"{prefix} 检查：{data.get('check')}（{result}）"
    if kind == "review_result":
        findings = data.get("findings", [])
        passed = sum(bool(f.get("passed")) for f in findings)
        return f"{prefix} 验收：{'通过' if data.get('passed') else '未通过'}（{passed}/{len(findings)}）"
    if kind == "interrupt":
        return f"{prefix} 已暂停：等待人工决策"
    if kind == "error":
        return f"{prefix} 错误：{data.get('error_type')}：{data.get('message')}"
    if kind == "done":
        return f"{prefix} 结束：{data.get('status')}，产物 {len(data.get('artifacts', []))} 个"
    return None


class Ledger:
    def __init__(self, root: str | Path, console=False):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "ledger.sqlite"
        self.console = console
        self._stream_open = False
        with self.connect() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY, user_id TEXT NOT NULL, task TEXT NOT NULL,
                    config TEXT NOT NULL, status TEXT NOT NULL, created TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
                    kind TEXT NOT NULL, payload TEXT NOT NULL, created TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS events_run ON events(run_id, seq);
                CREATE TABLE IF NOT EXISTS memories (
                    user_id TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL,
                    PRIMARY KEY(user_id, key));
                CREATE TABLE IF NOT EXISTS calls (
                    run_id TEXT NOT NULL, call_id TEXT NOT NULL, status TEXT NOT NULL,
                    result TEXT, PRIMARY KEY(run_id, call_id));
            """)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def create(self, run_id, task, config):
        with self.connect() as db:
            db.execute("INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?)",
                       (run_id, task["user_id"], json.dumps(task), json.dumps(config), "created", now()))

    def run(self, run_id):
        with self.connect() as db:
            row = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise KeyError("找不到任务")
        result = dict(row)
        result["task"] = json.loads(result["task"])
        result["config"] = json.loads(result["config"])
        return result

    def run_for_user(self, run_id, user_id):
        """仅在保存的所属用户匹配时返回不可变任务记录。"""
        try:
            record = self.run(run_id)
        except KeyError:
            return None
        return record if record["user_id"] == user_id else None

    def status(self, run_id, status):
        with self.connect() as db:
            db.execute("UPDATE runs SET status=? WHERE id=?", (status, run_id))

    def request_stop(self, run_id):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT status FROM runs WHERE id=?', (run_id,)).fetchone()
            if row is None:
                raise KeyError('找不到任务')
            if row['status'] == 'cancelled':
                return
            if row['status'] not in {'created', 'running', 'waiting'}:
                raise ValueError('任务已经结束，无法停止。')
            if not db.execute("SELECT 1 FROM events WHERE run_id=? AND kind='cancel_requested'",
                              (run_id,)).fetchone():
                db.execute('INSERT INTO events(run_id,kind,payload,created) VALUES(?,?,?,?)',
                    (run_id, 'cancel_requested', json.dumps({'reason': 'user_requested'}), now()))

    def finish_status(self, run_id, status):
        """将终态写入与同时发生的停止请求串行化。"""
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute("SELECT 1 FROM events WHERE run_id=? AND kind='cancel_requested'",
                          (run_id,)).fetchone():
                status = 'cancelled'
            db.execute('UPDATE runs SET status=? WHERE id=?', (status, run_id))
        return status

    def emit(self, run_id, kind, **payload):
        payload = redact(payload)
        stamp = now()
        with self.connect() as db:
            seq = db.execute("INSERT INTO events(run_id,kind,payload,created) VALUES(?,?,?,?)",
                             (run_id, kind, json.dumps(payload, ensure_ascii=False, default=str), stamp)).lastrowid
        event = {"id": seq, "run_id": run_id, "type": kind, "time": stamp, "data": payload}
        if self.console:
            if kind == "token" and isinstance(payload.get("content"), str) and payload["content"]:
                # 事件仍逐 token 落盘/SSE 推送；终端只把可见文本连续拼接。
                print(payload["content"], end="", flush=True)
                self._stream_open = True
            else:
                line = console_line(event)
                if line:
                    if self._stream_open:
                        print()
                        self._stream_open = False
                    print(line, flush=True)
        return event

    def record_human_response(self, run_id, **payload):
        """每次中断只保存一份持久答复回执，包括状态切为运行前崩溃的情况。"""
        payload = redact(payload)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            previous = db.execute("SELECT payload FROM events WHERE run_id=? AND kind='human_response' AND json_extract(payload,'$.request_id')=? LIMIT 1",
                (run_id,payload['request_id'])).fetchone()
            if previous:
                if json.loads(previous['payload']).get('decision') != payload.get('decision'):
                    raise ValueError('已接收的人工答复不能重复替换')
                return False
            db.execute('INSERT INTO events(run_id,kind,payload,created) VALUES(?,?,?,?)',
                (run_id,'human_response',json.dumps(payload,ensure_ascii=False,default=str),now()))
        return True

    def events(self, run_id, after=0, limit=1000):
        with self.connect() as db:
            rows = db.execute("SELECT * FROM events WHERE run_id=? AND seq>? ORDER BY seq LIMIT ?",
                              (run_id, after, limit)).fetchall()
        return [{"id": r["seq"], "run_id": r["run_id"], "type": r["kind"],
                 "time": r["created"], "data": json.loads(r["payload"])} for r in rows]

    def latest_event_of_kind(self, run_id, kind, *, call_key=None):
        """读取最新的一条指定事件内容，不扫描整个长任务。"""
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM events WHERE run_id=? AND kind=?"
                + (" AND json_extract(payload,'$.call_key')=?" if call_key is not None else '')
                + " ORDER BY seq DESC LIMIT 1",
                (run_id, kind, call_key) if call_key is not None else (run_id, kind),
            ).fetchone()
        if row is None:
            return None
        return {"id": row["seq"], "run_id": row["run_id"], "type": row["kind"],
                "time": row["created"], "data": json.loads(row["payload"])}

    def context_events(self, run_id, batch_size=1000):
        """按顺序读取全部承载上下文的事件，查询内存占用受限。"""
        kinds = ("phase", "plan_update", "interrupt", "review_result", "human_response")
        placeholders = ",".join("?" for _ in kinds)
        after = 0
        while True:
            with self.connect() as db:
                rows = db.execute(
                    f"SELECT * FROM events WHERE run_id=? AND seq>? AND kind IN ({placeholders}) "
                    "ORDER BY seq LIMIT ?",
                    (run_id, after, *kinds, batch_size),
                ).fetchall()
            if not rows:
                return
            for row in rows:
                yield {
                    "id": row["seq"],
                    "run_id": row["run_id"],
                    "type": row["kind"],
                    "time": row["created"],
                    "data": json.loads(row["payload"]),
                }
            after = rows[-1]["seq"]

    def remember(self, user_id, key, value):
        with self.connect() as db:
            db.execute("INSERT INTO memories VALUES(?,?,?) ON CONFLICT(user_id,key) DO UPDATE SET value=excluded.value",
                       (user_id, key, json.dumps(value, ensure_ascii=False)))

    def memories(self, user_id):
        with self.connect() as db:
            return {r["key"]: json.loads(r["value"]) for r in db.execute(
                "SELECT key,value FROM memories WHERE user_id=?", (user_id,))}

    def call(self, run_id, call_id):
        with self.connect() as db:
            row = db.execute("SELECT * FROM calls WHERE run_id=? AND call_id=?", (run_id, call_id)).fetchone()
        return dict(row) if row else None

    def completed_tool_receipts(self, run_id, limit=30):
        """按精确的Agent内调用标识关联并返回受数量限制的工具元数据。"""
        with self.connect() as db:
            rows = db.execute(
                "WITH completed AS ("
                "SELECT MIN(e.seq) execution_seq, json_extract(e.payload,'$.agent') agent, "
                "json_extract(e.payload,'$.call_id') call_id, "
                "json_extract(e.payload,'$.tool') tool, c.status status "
                "FROM events e JOIN calls c ON c.run_id=e.run_id AND c.call_id=("
                "json_extract(e.payload,'$.agent') || ':' || json_extract(e.payload,'$.call_id')) "
                "WHERE e.run_id=? AND e.kind='tool_start' AND c.status='completed' "
                "GROUP BY c.call_id), latest AS ("
                "SELECT * FROM completed ORDER BY execution_seq DESC LIMIT ?) "
                "SELECT agent,call_id,tool,status FROM latest ORDER BY execution_seq",
                (run_id, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def receipt(self, run_id, call_id, status, result=None):
        with self.connect() as db:
            db.execute("INSERT INTO calls VALUES(?,?,?,?) ON CONFLICT(run_id,call_id) DO UPDATE SET status=excluded.status,result=excluded.result",
                       (run_id, call_id, status, json.dumps(result, ensure_ascii=False, default=str)))

    def artifact_root(self, run_id):
        # run_id 由 runtime 生成；从 API 读入时也必须先查账本。
        self.run(run_id)
        if not re.fullmatch(r"[0-9a-f]{32}", run_id):
            raise ValueError("任务编号无效")
        return self.root / "runs" / run_id / "workspace"
