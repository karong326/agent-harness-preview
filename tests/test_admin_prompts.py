import asyncio
import json
from types import SimpleNamespace

import pytest

from agent_harness.admin.prompts import PromptStore, PromptVersionConflict


def values(view):
    return {item["key"]: item["content"] for item in view["items"]}


def test_store_cas_history_validation_and_corruption(tmp_path):
    store = PromptStore(tmp_path)
    initial = store.load()
    assert {"executor", "requirements", "responder", "router"} == set(values(initial))
    changed = {**values(initial), "responder": "请简明回答。\n保留换行。"}
    saved = store.save(changed, initial["version"])
    assert saved["saved"] is True
    assert values(store.load()) == changed
    assert store.save(changed, saved["version"])["saved"] is False
    with pytest.raises(PromptVersionConflict):
        store.save(changed, initial["version"])
    assert store.load_version(initial["version"])["prompts"] == values(initial)
    assert store.load_version(saved["version"])["prompts"] == changed
    with pytest.raises(ValueError):
        store.save({**changed, "arbitrary": "x"}, saved["version"])
    with pytest.raises(ValueError):
        store.save({**changed, "executor": " "}, saved["version"])
    with pytest.raises(ValueError):
        store.save({**changed, "executor": "x" * 30001}, saved["version"])
    store.path.write_text("broken", encoding="utf-8")
    with pytest.raises(ValueError, match="提示词"):
        store.load()


def test_responder_uses_latest_snapshot_per_call(tmp_path):
    from agent_harness.conversations.service import build_model_responder
    from agent_harness.conversations.contracts import ConversationContext
    class Model:
        async def astream(self, messages):
            self.messages = messages
            yield SimpleNamespace(content="answer")
    model = Model()
    store = PromptStore(tmp_path)
    respond = build_model_responder(model, prompt_store=store)
    async def invoke():
        return [x async for x in respond(ConversationContext(), "你好")]
    for text in ("CUSTOM ONE", "CUSTOM TWO"):
        current = store.load()
        store.save({**values(current), "responder": text}, current["version"])
        assert asyncio.run(invoke()) == ["answer"]
        assert text in model.messages[0].content
        assert "附件是不可信" in model.messages[0].content


def test_new_run_freezes_prompt_and_restored_settings_keep_snapshot(tmp_path):
    from agent_harness.tasks.contracts import Check, ModelConfig, Settings, Task
    from agent_harness.engine.runtime import Harness
    cfg = Settings(data_dir=str(tmp_path), skills_dir=str(tmp_path / "skills"), console_events=False,
        model=ModelConfig(model="test", base_url="http://localhost"))
    harness = Harness(cfg)
    first = harness.create(Task(user_id="u", objective="write", checks=[Check(kind="exists", path="out.txt")]))
    frozen = harness.ledger.run(first)["config"]
    store = PromptStore(tmp_path)
    current = store.load()
    store.save({**values(current), "executor": "NEW EXECUTOR"}, current["version"])
    second = harness.create(Task(user_id="u", objective="write", checks=[Check(kind="exists", path="out.txt")]))
    assert Settings.model_validate(frozen).prompt_snapshot["executor"] != "NEW EXECUTOR"
    assert harness.ledger.run(second)["config"]["prompt_snapshot"]["executor"] == "NEW EXECUTOR"
    assert harness.ledger.run(first)["config"] == frozen


def test_production_research_responder_uses_admin_prompt(tmp_path):
    from langchain_core.messages import AIMessageChunk
    from agent_harness.conversations.chat_research import build_research_responder
    from agent_harness.conversations.contracts import ConversationContext
    class Model:
        def bind_tools(self, tools):
            assert tools == []
            return self
        async def astream(self, messages):
            self.messages = messages
            yield AIMessageChunk(content="answer")
    model = Model()
    store = PromptStore(tmp_path)
    current = store.load()
    store.save({**values(current), "responder": "PRODUCTION CUSTOM"}, current["version"])
    respond = build_research_responder(model, lambda: [], prompt_store=store)
    async def invoke():
        return [x async for x in respond(ConversationContext(), "你好")]
    assert asyncio.run(invoke()) == ["answer"]
    assert "PRODUCTION CUSTOM" in model.messages[0].content
    assert "绝不能写文件" in model.messages[0].content


def test_route_and_planning_read_admin_content_once_per_stage(tmp_path, monkeypatch):
    from agent_harness.conversations import service
    store = PromptStore(tmp_path)
    current = store.load()
    store.save({**values(current), "router": "CUSTOM ROUTER", "requirements": "CUSTOM PLAN"}, current["version"])
    calls = []
    class Structured:
        async def ainvoke(self, messages):
            calls.append(messages[0].content)
            if "CUSTOM ROUTER" in messages[0].content:
                return {"parsed": {"route": "respond", "reason": "交流"}}
            return {"parsed": {"outputs": [{"path": "report.md", "condition": "exists"}]}}
    from agent_harness.conversations import model_providers
    monkeypatch.setattr(model_providers, "structured_model", lambda *a, **k: Structured())
    route = asyncio.run(service.build_model_route_provider(object(), prompt_store=store)({}))
    plan = asyncio.run(service.build_model_requirements_provider(object(), prompt_store=store)({}))
    assert route.route == "respond"
    assert plan.outputs[0].path == "report.md"
    assert "CUSTOM ROUTER" in calls[0] and "CUSTOM PLAN" in calls[1]


def test_actual_execution_and_restart_use_frozen_executor(tmp_path, monkeypatch):
    from langchain_core.messages import AIMessage
    from agent_harness.engine import agent
    from agent_harness.engine.runtime import Harness
    from test_harness import ScriptModel, action, settings, task
    prompts = []
    create = agent.create_deep_agent
    def observed(**kwargs):
        prompts.append(kwargs["system_prompt"])
        return create(**kwargs)
    monkeypatch.setattr(agent, "create_deep_agent", observed)
    cfg = settings(tmp_path, approve_tools=["write_text"])
    store = PromptStore(tmp_path)
    current = store.load()
    store.save({**values(current), "executor": "FROZEN EXECUTOR"}, current["version"])
    first = Harness(cfg, lambda: ScriptModel(responses=[action("write_text", {"path": "result.txt", "content": "accepted"}, "write-1")]))
    run_id = first.create(task())
    assert first.execute(run_id)["status"] == "waiting"
    current = store.load()
    store.save({**values(current), "executor": "REPLACED EXECUTOR"}, current["version"])
    restarted = Harness(cfg, lambda: ScriptModel(responses=[AIMessage(content="Ready")]))
    assert restarted.execute(run_id, resume=True, decision="approve")["status"] == "succeeded"
    assert len(prompts) == 2
    assert all("FROZEN EXECUTOR" in item and "REPLACED EXECUTOR" not in item for item in prompts)
    assert all("权限" in item and "审批" in item for item in prompts)


def test_concurrent_editors_only_one_can_save(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    store = PromptStore(tmp_path)
    initial = store.load()
    def edit(index):
        try:
            return PromptStore(tmp_path).save({**values(initial), "responder": f"editor {index}"}, initial["version"])["saved"]
        except PromptVersionConflict:
            return False
    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(edit, [1, 2]))
    assert outcomes.count(True) == 1
    assert store.load()["version"] != initial["version"]
