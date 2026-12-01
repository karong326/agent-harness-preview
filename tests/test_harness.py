"""真实图执行的自动回归测试（模型响应为显式测试替身）。

测试使用与生产相同的 DeepAgents、LangGraph、SQLite、文件工具、验证器和 API；
仅替换网络模型，构造可重复的失败、修正、审批与恢复情形。替身仅存在 tests，
生产入口不支持脚本模型，也不将测试通过等同于真实模型推理能力通过。
"""
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import PrivateAttr, ValidationError

from agent_harness.app.api import create_app
from agent_harness.auth.service import AuthService
from agent_harness.tasks.contracts import Check, CommandConfig, ModelConfig, Settings, Task
from agent_harness.tooling.commands import run_command
from agent_harness.engine.runtime import Harness
from agent_harness.infrastructure.config import ServiceSettings
from agent_harness.infrastructure.storage import Ledger, console_line, redact
from agent_harness.artifacts.workspace import Workspace


class ScriptModel(BaseChatModel):
    responses: list[Any]
    _position: int = PrivateAttr(default=0)

    @property
    def _llm_type(self):
        return "test-script"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        if self._position >= len(self.responses):
            raise RuntimeError("test model exhausted")
        message = self.responses[self._position]
        self._position += 1
        return ChatResult(generations=[ChatGeneration(message=message)])


def action(name, args, call_id):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": call_id, "type": "tool_call"}])


def settings(tmp_path, **kwargs):
    return Settings(data_dir=str(tmp_path), skills_dir=str(tmp_path / "skills"),
                    model=ModelConfig(model="test", base_url="http://localhost/v1"),
                    console_events=False, **kwargs)


def task():
    return Task(user_id="alice", objective="Write accepted text to result.txt",
                checks=[Check(kind="contains", path="result.txt", expected="accepted")])


def authenticated_app(harness, *, tracing=None):
    """Compose a protected test app without opening production network resources."""
    configuration = ServiceSettings(
        postgres_dsn="postgresql+asyncpg://unused", redis_url="redis://unused",
        jwt_secret="shared-test-secret-with-sufficient-length", jwt_algorithm="HS256",
        jwt_hours=24, access_login_enabled=True, access_code="correct",
        email_login_enabled=False, smtp_host=None, smtp_port=465,
        smtp_username=None, smtp_password=None, smtp_sender=None,
    )
    from auth_store import RevocationStore
    auth = AuthService(configuration, repository=None, store=RevocationStore())

    class Checkpointer:
        async def adelete_thread(self, _thread_id):
            return None

    @asynccontextmanager
    async def resources():
        yield SimpleNamespace(repository=SimpleNamespace(), auth_service=auth,
                              checkpointer=Checkpointer())

    user_id = uuid4()
    headers = {"Authorization": f"Bearer {auth.issue_token(user_id, 'test@example.test')}"}
    return create_app(harness, configuration, resource_context=resources, tracing=tracing), headers


def test_actual_repair_loop_and_delivery(tmp_path):
    model = ScriptModel(responses=[action("write_text", {"path": "result.txt", "content": "wrong"}, "one"),
                                   AIMessage(content="Ready"),
                                   action("write_text", {"path": "result.txt", "content": "accepted"}, "two"),
                                   AIMessage(content="Corrected")])
    harness = Harness(settings(tmp_path), lambda: model)
    run_id = harness.create(task())
    result = harness.execute(run_id)
    assert result["status"] == 'succeeded'
    assert (harness.ledger.artifact_root(run_id) / "result.txt").read_text() == "accepted"
    reviews = [e["data"]["passed"] for e in harness.ledger.events(run_id) if e["type"] == "review_result"]
    assert reviews == [False, True]
    assert Ledger(tmp_path).run(run_id)["status"] == 'succeeded'
    with pytest.raises(ValueError, match='终态'):
        harness.execute(run_id)


def test_failed_acceptance_never_reports_success(tmp_path):
    harness = Harness(settings(tmp_path, max_revisions=1), lambda: ScriptModel(responses=[AIMessage(content="Done")] * 4))
    run_id = harness.create(task())
    assert harness.execute(run_id)["status"] == "failed_acceptance"


def test_approval_and_restart_resume(tmp_path):
    cfg = settings(tmp_path, approve_tools=["write_text"])
    first = Harness(cfg, lambda: ScriptModel(responses=[action("write_text", {"path": "result.txt", "content": "accepted"}, "write-1")]))
    run_id = first.create(task())
    assert first.execute(run_id)["status"] == "waiting"
    assert not (first.ledger.artifact_root(run_id) / "result.txt").exists()
    restarted = Harness(cfg, lambda: ScriptModel(responses=[AIMessage(content="Ready")]))
    assert restarted.execute(run_id, resume=True, decision="approve")["status"] == 'succeeded'
    response = restarted.ledger.latest_event_of_kind(run_id, 'human_response')
    assert response['data']['request_type'] == 'tool_approval'
    assert response['data']['decision'] == 'approve'
    assert len([e for e in restarted.ledger.events(run_id) if e["type"] == "tool_start"]) == 1


def test_rejected_approval_stops_run_without_reasking_or_writing(tmp_path):
    cfg = settings(tmp_path, approve_tools=["write_text"])
    first = Harness(cfg, lambda: ScriptModel(responses=[
        action("write_text", {"path": "result.txt", "content": "accepted"}, "write-1"),
    ]))
    run_id = first.create(task())
    assert first.execute(run_id)["status"] == "waiting"

    resumed_model = ScriptModel(responses=[
        action("write_text", {"path": "result.txt", "content": "accepted"}, "write-2"),
    ])
    restarted = Harness(cfg, lambda: resumed_model)
    assert restarted.execute(run_id, resume=True, decision="reject")["status"] == "failed"
    assert restarted.ledger.latest_event_of_kind(run_id, 'human_response')['data']['decision'] == 'reject'
    assert restarted.inspect(run_id)["status"] == "failed"
    assert resumed_model._position == 0
    assert not (restarted.ledger.artifact_root(run_id) / "result.txt").exists()
    assert sum(e["type"] == "interrupt" for e in restarted.ledger.events(run_id)) == 1
    assert any(e["type"] == "done" and e["data"].get("reason") == "approval_rejected"
               for e in restarted.ledger.events(run_id))
    with pytest.raises(ValueError, match='终态'):
        restarted.execute(run_id, resume=True, decision="approve")
    assert resumed_model._position == 0


def test_model_budget_is_enforced(tmp_path):
    harness = Harness(settings(tmp_path, max_model_calls=1), lambda: ScriptModel(responses=[AIMessage(content="Done")]))
    run_id = harness.create(task())
    with pytest.raises(RuntimeError, match='预算'):
        harness.execute(run_id)
    assert harness.inspect(run_id)["status"] == "failed"


@pytest.mark.parametrize("name", ["../secret", "C:/secret", "//host/share", "a/../../secret"])
def test_path_boundary(tmp_path, name):
    with pytest.raises(ValueError):
        Workspace(tmp_path).write(name, "no")


def test_memory_and_event_isolation(tmp_path):
    ledger = Ledger(tmp_path)
    ledger.remember("alice", "format", "markdown")
    ledger.remember("alice", "language", "zh")
    assert ledger.memories("bob") == {}
    assert len(Ledger(tmp_path).memories("alice")) == 2
    one = ledger.emit("a", "first", value=1)
    ledger.emit("b", "other")
    ledger.emit("a", "second")
    assert [e["type"] for e in ledger.events("a", after=one["id"])] == ["second"]


def test_project_logger_is_colored_and_does_not_duplicate_handlers(capsys):
    """工程 Logger 应复用同名实例，且输出等级、模块名和正文。"""
    from agent_harness.infrastructure.logger import setup_logger
    name = "agent_harness.tests.unique_logger"
    logger = setup_logger(name, level="INFO")
    first_handlers = list(logger.handlers)
    assert logger is setup_logger(name, level="DEBUG")
    assert logger.handlers == first_handlers and logger.propagate is False
    logger.info("logger smoke message")
    output = capsys.readouterr().err
    assert "INFO" in output and name in output and "logger smoke message" in output
    logging.getLogger(name).handlers.clear()


def test_console_log_streams_joined_text_and_hides_raw_tool_payload(tmp_path, capsys):
    """模型文本逐段拼接；工具原始大载荷不进入终端。"""
    ledger = Ledger(tmp_path, console=True)
    ledger.emit("a" * 32, "token", content="正在")
    ledger.emit("a" * 32, "token", content="拼接文本")
    ledger.emit("a" * 32, "tool_start", tool="write_text", args={"content": "x" * 5000})
    ledger.emit("a" * 32, "tool_end", tool="write_text", failed=False, seconds=0.01,
                result={"content": "x" * 5000})
    ledger.emit("a" * 32, "review_result", passed=True, findings=[{"passed": True}])
    output = capsys.readouterr().out
    assert "正在拼接文本\n" in output and "x" * 100 not in output
    assert "write_text" in output and "验收：通过（1/1）" in output
    assert len(output.splitlines()) == 4
    assert console_line({"run_id": "a" * 32, "type": "model_end", "data": {}}) is None


def test_real_command_exit_and_timeout(tmp_path):
    ws = Workspace(tmp_path)
    spec = CommandConfig(argv=["{python}", "-c", "print('real output'); raise SystemExit(3)"], approval=False)
    result = run_command(spec, ws)
    assert result["exit_code"] == 3 and "real output" in result["output"]
    assert ws.path(result["evidence"]["path"]).is_file()
    timeout = CommandConfig(argv=["{python}", "-c", "import time; time.sleep(10)"], timeout=0.1)
    assert run_command(timeout, ws)["timed_out"]


def test_json_contract_rejects_missing_fields():
    with pytest.raises(ValidationError):
        Task(user_id="a", objective="do work", checks=[])
    with pytest.raises(ValidationError):
        Check(kind="json_schema", path="x.json")
    with pytest.raises(ValidationError):
        Check(kind="contains", path="x.txt", invented=True)


def test_api_replays_events_and_blocks_traversal(tmp_path):
    h = Harness(settings(tmp_path), lambda: ScriptModel(responses=[]))
    app, headers = authenticated_app(h)
    with TestClient(app) as client:
        payload = task().model_dump(mode="json", by_alias=True)
        payload.pop("user_id")
        response = client.post("/runs", json=payload, headers=headers)
        assert response.status_code == 201
        run_id = response.json()["run_id"]
        events = client.get(f"/runs/{run_id}/events", headers=headers)
        assert "event: created" in events.text and "id: " in events.text
        assert client.get("/runs/unknown", headers=headers).status_code == 404
        assert client.get(f"/runs/{run_id}/artifacts/C:/secret", headers=headers).status_code == 404
        assert client.get("/health").status_code == 200
        assert client.put(f"/runs/{run_id}/artifacts/sample.bin", content=b"\x00\x01", headers=headers).status_code == 200
        assert client.get(f"/runs/{run_id}/artifacts/sample.bin", headers=headers).content == b"\x00\x01"


def test_redaction(monkeypatch):
    monkeypatch.setenv("HARNESS_API_KEY", "test-secret-value")
    assert "test-secret-value" not in str(redact({"text": "value test-secret-value", "password": "anything"}))


def test_redaction_distinguishes_token_credentials_from_metrics():
    assert redact(
        {
            "token": "credential",
            "access_token": "credential",
            "refresh_token": "credential",
            "auth_token": "credential",
            "bearer_token": "credential",
            "prompt_tokens": 120,
            "completion_tokens": 45,
            "token_count": 165,
        }
    ) == {
        "token": "[REDACTED]",
        "access_token": "[REDACTED]",
        "refresh_token": "[REDACTED]",
        "auth_token": "[REDACTED]",
        "bearer_token": "[REDACTED]",
        "prompt_tokens": 120,
        "completion_tokens": 45,
        "token_count": 165,
    }


def test_llm_configuration_requires_explicit_selection(tmp_path, monkeypatch):
    from agent_harness.tasks.contracts import load_settings
    path = tmp_path / "config.yaml"
    path.write_text("model:\n  model: ${HARNESS_MODEL}\n  base_url: ${HARNESS_BASE_URL}\n", encoding="utf-8")
    monkeypatch.delenv("HARNESS_MODEL", raising=False)
    with pytest.raises(ValueError, match="HARNESS_MODEL"):
        load_settings(path)
    monkeypatch.setenv("HARNESS_MODEL", "selected-llm")
    monkeypatch.setenv("HARNESS_BASE_URL", "http://localhost:9000/v1")
    cfg = load_settings(path)
    assert cfg.model.model == "selected-llm"
    assert not hasattr(cfg, "vision")


def test_load_settings_reads_sibling_dotenv_without_overriding_shell(tmp_path, monkeypatch):
    """项目 .env 应补充未设置配置，但 PowerShell 环境变量优先。"""
    from agent_harness.tasks.contracts import load_settings
    path = tmp_path / "harness.yaml"
    path.write_text("model:\n  model: ${HARNESS_MODEL}\n  base_url: ${HARNESS_BASE_URL}\n", encoding="utf-8")
    (tmp_path / ".env").write_text(
        "HARNESS_MODEL=dotenv-model\nHARNESS_BASE_URL='http://127.0.0.1:11434/v1'\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("HARNESS_MODEL", raising=False)
    monkeypatch.delenv("HARNESS_BASE_URL", raising=False)
    assert load_settings(path).model.model == "dotenv-model"
    monkeypatch.setenv("HARNESS_MODEL", "shell-model")
    assert load_settings(path).model.model == "shell-model"
