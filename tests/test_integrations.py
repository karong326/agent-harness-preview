"""验证多 Agent 委派、真实 MCP 通信、技能快照与不确定写入恢复。

这里复用生产图和持久化，在测试替身模型驱动下验证跨组件行为；MCP 使用真实
子进程通信。技能快照测试证明任务恢复不受全局技能变化影响，权限测试检查
子 Agent 无权调用未分配工具，避免仅依赖提示词约定。
"""
import asyncio
import sys
import subprocess
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage

from agent_harness.tasks.contracts import AgentConfig, MCPConfig
from agent_harness.extensions.mcp import load_mcp
from agent_harness.engine.runtime import Harness
from agent_harness.extensions.skills import import_skill, snapshot_skills
from test_harness import ScriptModel, action, authenticated_app, settings, task


def test_real_subagent_delegation(tmp_path):
    cfg = settings(tmp_path, agents=[AgentConfig(name="worker", description="Write requested artifacts",
                                                instructions="Use tools to write the requested artifact", tools=["write_text"])])
    model = ScriptModel(responses=[
        action("task", {"description": "Write accepted into result.txt", "subagent_type": "worker"}, "delegate"),
        action("write_text", {"path": "result.txt", "content": "accepted"}, "child-write"),
        AIMessage(content="Created result.txt"), AIMessage(content="Complete")])
    h = Harness(cfg, lambda: model)
    run_id = h.create(task())
    assert h.execute(run_id)["status"] == 'succeeded'
    events = h.ledger.events(run_id)
    assert any(e["type"] == "tool_start" and e["data"]["agent"] == "worker" for e in events)


def test_mcp_stdio_exact_names_and_invocation(tmp_path):
    server = Path(__file__).parent / "fixtures" / "mcp_server.py"
    cfg = settings(tmp_path, mcp={"local": MCPConfig(
        connection={"transport": "stdio", "command": sys.executable, "args": [str(server)]}, tools=["echo"])})
    tools, approvals = asyncio.run(load_mcp(cfg, lambda *a, **k: None))
    assert approvals == {"echo"}
    assert "protocol-ok" in str(tools[0].invoke({"text": "protocol-ok"}))
    cfg.mcp["local"].tools = ["ech"]
    with pytest.raises(ValueError, match='精确匹配的工具名'):
        asyncio.run(load_mcp(cfg, lambda *a, **k: None))


def test_skill_snapshot_and_import_idempotence(tmp_path):
    src = tmp_path / "source" / "review"
    src.mkdir(parents=True)
    original = "---\nname: review\ndescription: Review task artifacts\n---\nRead the evidence.\n"
    (src / "SKILL.md").write_text(original, encoding="utf-8")
    dest = tmp_path / "frozen"
    first = snapshot_skills(src.parent, dest)
    assert import_skill(src, dest)["sha256"] == first[0]["sha256"]
    (src / "SKILL.md").write_text(original + "Changed.", encoding="utf-8")
    assert (dest / "review" / "SKILL.md").read_text(encoding="utf-8") == original
    with pytest.raises(ValueError, match='内容不同'):
        import_skill(src, dest)


def test_uncertain_write_waits_for_recovery_decision(tmp_path):
    cfg = settings(tmp_path, max_revisions=0)
    h = Harness(cfg, lambda: ScriptModel(responses=[action("write_text", {"path": "result.txt", "content": "accepted"}, "w")]))
    run_id = h.create(task())
    h.ledger.receipt(run_id, "coordinator:w", "processing")
    assert h.execute(run_id)["status"] == "waiting"
    assert not (h.ledger.artifact_root(run_id) / "result.txt").exists()
    again = Harness(cfg, lambda: ScriptModel(responses=[AIMessage(content="Finished")]))
    assert again.execute(run_id, resume=True, decision="retry")["status"] == 'succeeded'


def test_approval_rejection_does_not_write(tmp_path):
    cfg = settings(tmp_path, approve_tools=["write_text"], max_revisions=0)
    h = Harness(cfg, lambda: ScriptModel(responses=[action("write_text", {"path": "result.txt", "content": "accepted"}, "w")]))
    run_id = h.create(task())
    assert h.execute(run_id)["status"] == "waiting"
    again = Harness(cfg, lambda: ScriptModel(responses=[AIMessage(content="Rejected")]))
    assert again.execute(run_id, resume=True, decision="reject")["status"] == "failed"
    assert again.inspect(run_id)["status"] == "failed"
    assert not (h.ledger.artifact_root(run_id) / "result.txt").exists()


def test_recovery_in_a_separate_process(tmp_path):
    script = Path(__file__).parent / "fixtures" / "recovery_process.py"
    first = subprocess.run([sys.executable, "-X", "utf8", str(script), "start", str(tmp_path)], capture_output=True, text=True, encoding="utf-8", timeout=30, check=True)
    run_id = first.stdout.strip().splitlines()[-1]
    second = subprocess.run([sys.executable, "-X", "utf8", str(script), "resume", str(tmp_path), run_id], capture_output=True, text=True, encoding="utf-8", timeout=30, check=True)
    assert second.stdout.strip() == 'succeeded'


def test_approval_checkpoint_recovers_after_forced_process_kill(tmp_path):
    script = Path(__file__).parent / 'fixtures' / 'recovery_process.py'
    first = subprocess.Popen([sys.executable, '-X', 'utf8', str(script), 'wait-for-kill', str(tmp_path)],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8')
    try:
        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor() as executor:
            run_id = executor.submit(first.stdout.readline).result(timeout=30).strip()
        assert len(run_id)==32
        first.kill()
        first.wait(timeout=10)
        assert first.returncode!=0
        second=subprocess.run([sys.executable,'-X','utf8',str(script),'resume',str(tmp_path),run_id],
                              capture_output=True,text=True,encoding='utf-8',timeout=30,check=True)
        assert second.stdout.strip()=='succeeded'
        h=Harness(settings(tmp_path), lambda: ScriptModel(responses=[]))
        assert (h.ledger.artifact_root(run_id)/'result.txt').read_text()=='accepted'
        writes=[e for e in h.ledger.events(run_id) if e['type']=='tool_end' and e['data'].get('tool')=='write_text']
        assert len(writes)==1
    finally:
        if first.poll() is None:
            first.kill(); first.wait(timeout=10)


def test_configured_tool_factory(tmp_path, monkeypatch):
    import types
    from langchain_core.tools import tool
    from agent_harness.extensions.plugins import ToolContext, load_plugins
    from agent_harness.infrastructure.storage import Ledger
    from agent_harness.artifacts.workspace import Workspace
    module = types.ModuleType("test_local_tools")

    @tool
    def ping() -> str:
        """Return a connectivity marker."""
        return "plugin-ok"

    module.create_tools = lambda context: [ping]
    monkeypatch.setitem(sys.modules, "test_local_tools", module)
    cfg = settings(tmp_path, tool_factories=["test_local_tools:create_tools"])
    tools = load_plugins(cfg, ToolContext(Workspace(tmp_path / "work"), Ledger(tmp_path), "r", "u"))
    assert tools[0].invoke({}) == "plugin-ok"


def test_readonly_child_cannot_write(tmp_path):
    cfg = settings(tmp_path, max_revisions=0, agents=[AgentConfig(
        name="inspector", description="Inspect artifacts", instructions="Read only", tools=["read_text"])])
    model = ScriptModel(responses=[
        action("task", {"description": "Inspect files", "subagent_type": "inspector"}, "d"),
        action("write_text", {"path": "result.txt", "content": "accepted"}, "forbidden"),
        AIMessage(content="Cannot write"), AIMessage(content="Finished"),
        AIMessage(content="Still cannot deliver"), AIMessage(content="No authorized output")])
    h = Harness(cfg, lambda: model)
    run_id = h.create(task())
    assert h.execute(run_id)["status"] == "failed_acceptance"
    assert not (h.ledger.artifact_root(run_id) / "result.txt").exists()


def test_api_background_execution_and_replay(tmp_path):
    import time
    from fastapi.testclient import TestClient
    model = ScriptModel(responses=[action("write_text", {"path": "result.txt", "content": "accepted"}, "w"), AIMessage(content="Done")])
    h = Harness(settings(tmp_path), lambda: model)
    app, headers = authenticated_app(h)
    with TestClient(app) as client:
        payload = task().model_dump(by_alias=True)
        payload.pop("user_id")
        run_id = client.post("/runs", json=payload, headers=headers).json()["run_id"]
        assert client.post(f"/runs/{run_id}/execute", headers=headers).status_code == 202
        deadline = time.monotonic() + 10
        while h.inspect(run_id)["status"] in {"created", "running"} and time.monotonic() < deadline:
            time.sleep(0.05)
        assert h.inspect(run_id)["status"] == 'succeeded'
        assert "event: done" in client.get(f"/runs/{run_id}/events", headers=headers).text
        assert client.post(f"/runs/{run_id}/execute", headers=headers).status_code == 409
        assert client.put(f"/runs/{run_id}/artifacts/new.bin", content=b"no", headers=headers).status_code == 409


def test_json_output_tool_and_real_schema(tmp_path):
    from agent_harness.tasks.contracts import Task, Check
    model = ScriptModel(responses=[action("write_text", {"path": "data.json", "content": {"value": 42}}, "json"), AIMessage(content="Done")])
    h = Harness(settings(tmp_path), lambda: model)
    contract = Task(user_id="u", objective="Write JSON data", checks=[Check(kind="json_schema", path="data.json", schema={
        "type": "object", "required": ["value"], "properties": {"value": {"const": 42}}})])
    assert h.execute(h.create(contract))["status"] == 'succeeded'

def test_output_limit_without_action_stops_before_artifact_revisions(tmp_path):
    from agent_harness.validation.diagnostics import ModelOutputLimitError
    model = ScriptModel(responses=[AIMessage(content='',
        response_metadata={'finish_reason':'length'},
        usage_metadata={'input_tokens':100,'output_tokens':8192,'total_tokens':8292})])
    h = Harness(settings(tmp_path), lambda: model)
    run_id = h.create(task())
    with pytest.raises(ModelOutputLimitError, match='未生成完整操作'):
        h.execute(run_id)
    assert h.inspect(run_id)['status'] == 'failed'
    kinds = [e['type'] for e in h.ledger.events(run_id)]
    assert kinds.count('model_end') == 1
    assert 'review_result' not in kinds


def test_invalid_csv_write_can_be_corrected_in_the_same_execution(tmp_path):
    from agent_harness.tasks.contracts import Task, Check
    model = ScriptModel(responses=[
        action('write_text', {'path':'result.csv','content':'name,total\nA,12,extra\n'}, 'bad'),
        action('write_text', {'path':'result.csv','content':'name,total\nA,12\n'}, 'fixed'),
        AIMessage(content='Corrected the table and completed the output')])
    h = Harness(settings(tmp_path, max_revisions=0), lambda: model)
    run_id = h.create(Task(user_id='u', objective='Generate table',
        checks=[Check(kind='contains',path='result.csv',expected='A,12')]))
    assert h.execute(run_id)['status'] == 'succeeded'
    assert (h.ledger.artifact_root(run_id)/'result.csv').read_text(encoding='utf-8') == 'name,total\nA,12\n'
    failures = [e for e in h.ledger.events(run_id) if e['type']=='tool_end' and e['data'].get('failed')]
    assert len(failures) == 1

def test_mcp_failure_keeps_error_status_through_synchronous_wrapper(tmp_path):
    from agent_harness.artifacts.workspace import Workspace
    area=Workspace(tmp_path/'workspace')
    area.path('drafts').mkdir()
    cfg=settings(tmp_path,mcp={'files':MCPConfig(connection={'transport':'stdio','command':'@harness-python',
        'args':['-m','agent_harness.tooling.file_server']},workspace_env='HARNESS_MCP_WORKSPACE',tools=['move_file'],approval=False)})
    tools,_=asyncio.run(load_mcp(cfg,lambda *a,**k:None,area))
    failed=tools[0].invoke({'type':'tool_call','id':'directory','name':'move_file',
        'args':{'source':'drafts','destination':'archive/drafts'}})
    assert failed.status=='error'
    assert area.path('drafts').is_dir()
    assert not area.path('archive/drafts').exists()
    area.write('draft.md','content')
    passed=tools[0].invoke({'type':'tool_call','id':'file','name':'move_file',
        'args':{'source':'draft.md','destination':'archive/draft.md'}})
    assert passed.status=='success'
    assert area.path('archive/draft.md').read_text(encoding='utf-8')=='content'
