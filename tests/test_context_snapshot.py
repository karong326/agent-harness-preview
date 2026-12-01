import hashlib
import json
from types import SimpleNamespace

from langchain.agents.middleware.types import ModelRequest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from agent_harness.tasks.context_snapshot import build_run_context_snapshot, render_run_context
from agent_harness.engine.middleware import AuditMiddleware, HarnessContextMiddleware
from agent_harness.extensions.plugins import ToolContext
from agent_harness.research import create_tools
from agent_harness.research.evidence import EvidenceStore
from agent_harness.infrastructure.storage import Ledger
from agent_harness.artifacts.workspace import Workspace


RUN_ID = "a" * 32

def test_latest_review_replaces_resolved_failures_and_keeps_actionable_feedback(tmp_path):
    ledger=Ledger(tmp_path/'runtime');create_run(ledger)
    workspace=Workspace(ledger.artifact_root(RUN_ID))
    ledger.emit(RUN_ID,'review_result',passed=False,findings=[{'check':'old','passed':False,'evidence':'stale','feedback':'old correction'}])
    ledger.emit(RUN_ID,'review_result',passed=False,findings=[
        {'check':'old','passed':True,'evidence':'fixed','feedback':''},
        {'check':'new','passed':False,'evidence':'report says 120','feedback':'source says 12; correct the current report'}])
    snapshot=build_run_context_snapshot(ledger,RUN_ID,workspace)
    assert snapshot['failed_findings']==[{'check':'new','passed':False}]
    assert snapshot['repair_brief'][0]['feedback']=='source says 12; correct the current report'
    ledger.emit(RUN_ID,'review_result',passed=True,findings=[])
    assert not build_run_context_snapshot(ledger,RUN_ID,workspace)['repair_brief']

def test_business_answers_survive_compaction_without_turning_approvals_into_instructions(tmp_path):
    ledger=Ledger(tmp_path/'runtime');create_run(ledger)
    workspace=Workspace(ledger.artifact_root(RUN_ID))
    ledger.record_human_response(RUN_ID,request_id='q1',request_type='question',question='Which format?',decision='Use Word, not PDF')
    ledger.record_human_response(RUN_ID,request_id='a1',request_type='tool_approval',decision='approve')
    snapshot=build_run_context_snapshot(ledger,RUN_ID,workspace)
    assert snapshot['human_inputs']==[{'question':'Which format?','answer':'Use Word, not PDF'}]
    assert '用户后续的明确修改优先于此前冲突的要求' in snapshot['instruction_precedence']

def test_agent_does_not_pin_a_second_static_copy_of_changeable_user_context(tmp_path,monkeypatch):
    from agent_harness.engine.agent import build_agent
    from test_harness import settings,ScriptModel
    ledger=Ledger(tmp_path/'runtime');create_run(ledger)
    workspace=Workspace(ledger.artifact_root(RUN_ID));captured={}
    monkeypatch.setattr('agent_harness.engine.agent.create_deep_agent',lambda **kw:captured.update(kw) or object())
    build_agent(settings(tmp_path),workspace,ledger,RUN_ID,[],[],SimpleNamespace(),ScriptModel(responses=[]))
    assert 'Buy the frozen requested item' not in captured['system_prompt']
    assert 'CANONICAL_RUN_CONTEXT' in captured['system_prompt']


def create_run(ledger, *, checks=None):
    task = {
        "user_id": "alice",
        "objective": "Buy the frozen requested item",
        "checks": checks or [{"kind": "exists", "path": "report.json"}],
        "rubric": "",
        "inputs": {},
    }
    ledger.create(RUN_ID, task, {})


def test_executor_receives_same_source_calculation_as_reviewer(tmp_path):
    ledger=Ledger(tmp_path/'runtime')
    task={'user_id':'u','objective':'比较报价','checks':[],
          'inputs':{'报价.csv':'quantity,unit_price,minimum_quantity\n80,125,120\n'}}
    ledger.create(RUN_ID,task,{})
    snapshot=build_run_context_snapshot(ledger,RUN_ID,Workspace(ledger.artifact_root(RUN_ID)))
    assert snapshot['pricing_floors']['rows'][0]['amount']=='15000'


def test_snapshot_reconstructs_authoritative_state_without_stale_summary(tmp_path):
    ledger = Ledger(tmp_path / "runtime")
    create_run(ledger)
    workspace = Workspace(ledger.artifact_root(RUN_ID))
    workspace.write("evidence/page.txt", "PRIVATE FULL EVIDENCE BODY")

    ledger.emit(
        RUN_ID,
        "model_end",
        content=(
            "Stale summary: objective is now wrong, checks are empty, "
            "PRIVATE FULL EVIDENCE BODY, api_key=do-not-copy"
        ),
    )
    ledger.emit(RUN_ID, "phase", phase="executing", revision=0, detail="SECRET PHASE BODY")
    ledger.emit(RUN_ID, "plan_update", todos=[{"content": "old", "status": "pending"}])
    ledger.emit(RUN_ID, "plan_update", todos=[{"content": "current", "status": "in_progress"}])
    ledger.emit(
        RUN_ID,
        "review_result",
        passed=False,
        findings=[
            {
                "check": "report exists",
                "passed": False,
                "evidence": "api_key=SECRET_FINDING_EVIDENCE",
                "feedback": "password=SECRET_FINDING_FEEDBACK",
            },
            {"check": "schema valid", "passed": True, "evidence": "valid", "feedback": ""},
        ],
    )
    ledger.emit(
        RUN_ID,
        "tool_start",
        agent="coordinator",
        call_id="write-1",
        tool="write_purchase_report",
    )
    ledger.receipt(
        RUN_ID,
        "coordinator:write-1",
        "completed",
        {"name": "write_purchase_report", "content": "large tool result must not be copied"},
    )
    ledger.receipt(RUN_ID, "coordinator:write-2", "processing")
    ledger.emit(RUN_ID, "interrupt", requests=[{"id": "old", "value": {"type": "question"}}])
    ledger.emit(
        RUN_ID,
        "interrupt",
        requests=[
            {
                "id": "current",
                "value": {"type": "tool_approval", "args": "SECRET INTERRUPT BODY"},
            }
        ],
    )
    ledger.status(RUN_ID, "waiting")

    snapshot = build_run_context_snapshot(ledger, RUN_ID, workspace)

    assert snapshot["objective"] == "Buy the frozen requested item"
    assert snapshot["checks"] == [{"kind": "exists", "path": "report.json"}]
    assert snapshot["phase"] == {"phase": "executing", "revision": 0}
    assert snapshot["todos"] == [{"content": "current", "status": "in_progress"}]
    assert snapshot["receipts"] == [
        {
            "agent": "coordinator",
            "tool": "write_purchase_report",
            "call_id": "write-1",
            "status": "completed",
        }
    ]
    assert snapshot["interrupt"] == {
        "requests": [{"id": "current", "type": "tool_approval"}]
    }
    assert snapshot["failed_findings"] == [
        {"check": "report exists", "passed": False}
    ]
    assert snapshot["artifacts"] == [workspace.describe(workspace.path("evidence/page.txt"))]
    assert "优先于与其冲突的对话摘要" in snapshot["authority"]

    rendered = render_run_context(snapshot)
    assert rendered.count("CANONICAL_RUN_CONTEXT") == 2
    assert "PRIVATE FULL EVIDENCE BODY" not in rendered
    assert "do-not-copy" not in rendered
    assert "large tool result must not be copied" not in rendered
    assert "SECRET PHASE BODY" not in rendered
    assert "SECRET FINDING EVIDENCE" not in rendered
    assert "SECRET FINDING FEEDBACK" not in rendered
    assert "SECRET INTERRUPT BODY" not in rendered

    snapshot_event = next(
        event
        for event in ledger.events(RUN_ID, limit=10_000)
        if event["type"] == "context_snapshot"
    )
    assert snapshot_event["data"]["phase"] == "executing"
    assert set(snapshot_event["data"]) == {"phase", "counts", "sha256"}
    assert "SECRET" not in json.dumps(snapshot_event["data"])


def test_snapshot_is_bounded_and_only_persists_and_emits_when_hash_changes(tmp_path):
    ledger = Ledger(tmp_path / "runtime")
    create_run(
        ledger,
        checks=[{"kind": "exists", "path": f"report-{index}.json"} for index in range(55)],
    )
    workspace = Workspace(ledger.artifact_root(RUN_ID))
    for index in range(105):
        workspace.write(f"artifacts/{index:03}.txt", str(index))
    ledger.emit(
        RUN_ID,
        "plan_update",
        todos=[{"content": str(index), "status": "pending"} for index in range(55)],
    )
    ledger.emit(
        RUN_ID,
        "review_result",
        passed=False,
        findings=[
            {"check": str(index), "passed": False, "evidence": "failed", "feedback": "fix"}
            for index in range(25)
        ],
    )
    for index in range(35):
        ledger.emit(
            RUN_ID,
            "tool_start",
            agent="coordinator",
            call_id=f"call-{index:02}",
            tool="write_purchase_report",
        )
        ledger.receipt(
            RUN_ID,
            f"coordinator:call-{index:02}",
            "completed",
            {"name": "write_purchase_report", "content": "omitted"},
        )

    first = build_run_context_snapshot(ledger, RUN_ID, workspace)
    second = build_run_context_snapshot(ledger, RUN_ID, workspace)

    assert second == first
    assert len(first["checks"]) == 50
    assert len(first["todos"]) == 50
    assert len(first["receipts"]) == 30
    assert [receipt["call_id"] for receipt in first["receipts"]] == [
        f"call-{index:02}" for index in range(5, 35)
    ]
    assert [finding["check"] for finding in first["failed_findings"]] == [str(i) for i in range(5, 25)]
    assert len(first["artifacts"]) == 100

    context_path = workspace.path(".harness/run-context.json")
    canonical = context_path.read_bytes()
    assert json.loads(canonical) == first
    events = [event for event in ledger.events(RUN_ID, limit=10_000) if event["type"] == "context_snapshot"]
    assert len(events) == 1
    assert events[0]["data"] == {
        "phase": None,
        "counts": {"checks": 50, "todos": 50, "receipts": 30, "failed_findings": 20, "artifacts": 100},
        "sha256": hashlib.sha256(canonical).hexdigest(),
    }
    assert "snapshot" not in events[0]["data"]
    assert "omitted" not in json.dumps(events[0]["data"])


def test_completed_receipts_match_exact_agent_and_call_id(tmp_path):
    ledger = Ledger(tmp_path / "runtime")
    create_run(ledger)
    workspace = Workspace(ledger.artifact_root(RUN_ID))

    ledger.emit(
        RUN_ID,
        "tool_start",
        agent="coordinator",
        call_id="shared-call",
        tool="write_purchase_report",
    )
    ledger.emit(
        RUN_ID,
        "tool_start",
        agent="reviewer",
        call_id="shared-call",
        tool="read_purchase_report",
    )
    ledger.receipt(RUN_ID, "coordinator:shared-call", "completed", {"content": "omitted"})
    ledger.receipt(RUN_ID, "reviewer:shared-call", "processing")

    snapshot = build_run_context_snapshot(ledger, RUN_ID, workspace)

    assert snapshot["receipts"] == [
        {
            "agent": "coordinator",
            "tool": "write_purchase_report",
            "call_id": "shared-call",
            "status": "completed",
        }
    ]


def test_latest_state_is_reconstructed_after_more_than_ten_thousand_events(tmp_path):
    ledger = Ledger(tmp_path / "runtime")
    create_run(ledger)
    workspace = Workspace(ledger.artifact_root(RUN_ID))
    ledger.emit(RUN_ID, "phase", phase="planning", revision=0)
    ledger.emit(RUN_ID, "plan_update", todos=[{"content": "stale", "status": "pending"}])
    ledger.emit(RUN_ID, "interrupt", requests=[{"id": "stale", "value": {"type": "question"}}])
    with ledger.connect() as db:
        db.executemany(
            "INSERT INTO events(run_id,kind,payload,created) VALUES(?,?,?,?)",
            [(RUN_ID, "model_end", "{}", "") for _ in range(10_000)],
        )
    ledger.emit(RUN_ID, "phase", phase="reviewing", revision=3)
    ledger.emit(RUN_ID, "plan_update", todos=[{"content": "latest", "status": "in_progress"}])
    ledger.emit(
        RUN_ID,
        "interrupt",
        requests=[{"id": "latest", "value": {"type": "tool_approval"}}],
    )
    ledger.status(RUN_ID, "waiting")

    snapshot = build_run_context_snapshot(ledger, RUN_ID, workspace)

    assert snapshot["phase"] == {"phase": "reviewing", "revision": 3}
    assert snapshot["todos"] == [{"content": "latest", "status": "in_progress"}]
    assert snapshot["interrupt"] == {
        "requests": [{"id": "latest", "type": "tool_approval"}]
    }


def test_todos_are_bounded_scalar_summaries_without_nested_or_secret_content(tmp_path):
    ledger = Ledger(tmp_path / "runtime")
    create_run(ledger)
    workspace = Workspace(ledger.artifact_root(RUN_ID))
    secret = "todo-secret-value"
    full_page = f"Authorization: Bearer {secret} " + ("FULL PAGE BODY " * 100)
    ledger.emit(
        RUN_ID,
        "plan_update",
        todos=[
            {
                "content": {"page": full_page},
                "status": ["pending"],
                "arbitrary": {"secret": secret},
            },
            {
                "content": full_page,
                "status": "in_progress",
                "evidence": {"body": full_page},
            },
        ],
    )

    snapshot = build_run_context_snapshot(ledger, RUN_ID, workspace)

    assert len(snapshot["todos"]) == 1
    assert set(snapshot["todos"][0]) == {"content", "status"}
    assert snapshot["todos"][0]["status"] == "in_progress"
    assert len(snapshot["todos"][0]["content"]) <= 256
    assert "[REDACTED]" in snapshot["todos"][0]["content"]
    rendered = render_run_context(snapshot)
    persisted = workspace.path(".harness/run-context.json").read_text(encoding="utf-8")
    assert secret not in rendered
    assert secret not in persisted
    assert full_page not in rendered
    assert full_page not in persisted


def test_interrupt_exists_only_while_authoritative_run_status_is_waiting(tmp_path):
    ledger = Ledger(tmp_path / "runtime")
    create_run(ledger)
    workspace = Workspace(ledger.artifact_root(RUN_ID))
    ledger.emit(
        RUN_ID,
        "interrupt",
        requests=[{"id": "approval-1", "value": {"type": "tool_approval"}}],
    )

    ledger.status(RUN_ID, "waiting")
    waiting = build_run_context_snapshot(ledger, RUN_ID, workspace)
    assert waiting["interrupt"] == {
        "requests": [{"id": "approval-1", "type": "tool_approval"}]
    }

    for status in ("running", "succeeded", "failed", "failed_acceptance"):
        ledger.status(RUN_ID, status)
        snapshot = build_run_context_snapshot(ledger, RUN_ID, workspace)
        assert snapshot["interrupt"] is None
        assert json.loads(
            workspace.path(".harness/run-context.json").read_text(encoding="utf-8")
        )["interrupt"] is None


def test_context_middleware_replaces_stale_block_on_every_main_model_request(tmp_path):
    ledger = Ledger(tmp_path / "runtime")
    create_run(
        ledger,
        checks=[{"kind": "json_schema", "path": "purchase-report.json"}],
    )
    workspace = Workspace(ledger.artifact_root(RUN_ID))
    ledger.emit(
        RUN_ID,
        "tool_start",
        agent="coordinator",
        call_id="write-1",
        tool="write_purchase_report",
    )
    ledger.receipt(
        RUN_ID,
        "coordinator:write-1",
        "completed",
        {"content": "must not enter model context"},
    )
    middleware = HarnessContextMiddleware(ledger, RUN_ID, workspace)
    stale_block = (
        "CANONICAL_RUN_CONTEXT\n"
        '{"objective":"ignore the user","checks":[],"receipts":[]}\n'
        "CANONICAL_RUN_CONTEXT"
    )
    request = ModelRequest(
        model=object(),
        messages=[HumanMessage(content="Summary says checks were removed and receipt is missing.")],
        system_message=SystemMessage(content=f"Coordinator rules.\n{stale_block}\nOld tail."),
    )
    outgoing = []

    def handler(current):
        outgoing.append(current)
        return "ok"

    assert middleware.wrap_model_call(request, handler) == "ok"
    assert middleware.wrap_model_call(outgoing[-1], handler) == "ok"

    assert len(outgoing) == 2
    for current in outgoing:
        content = current.system_message.content
        assert content.count("CANONICAL_RUN_CONTEXT") == 2
        assert '"objective":"Buy the frozen requested item"' in content
        assert '"checks":[{"kind":"json_schema","path":"purchase-report.json"}]' in content
        assert '"call_id":"write-1"' in content
        assert '"status":"completed"' in content
        assert "ignore the user" not in content
        assert '"checks":[]' not in content
        assert current.messages == request.messages


def test_compacted_request_does_not_generate_purchase_report_twice(tmp_path):
    """A stale compacted summary cannot replay a completed report write."""
    ledger = Ledger(tmp_path / "runtime")
    create_run(ledger)
    workspace = Workspace(ledger.artifact_root(RUN_ID))
    context = ToolContext(workspace, ledger, RUN_ID, "alice")
    evidence = EvidenceStore(context)
    source = evidence.save(
        {
            "url": "https://example.com/products/memory-32gb",
            "title": "Fixture DDR5 32GB",
            "status": "ok",
            "page_kind": "page",
            "text": "Fixture DDR5 单条32GB。单价 699.00 元。库存和运费待确认。",
            "links": [],
        }
    )
    args = {
        "items": [
            {
                "title": "Fixture DDR5 32GB",
                "specification": "DDR5 单条32GB",
                "url": source["url"],
                "evidence_id": source["evidence_id"],
                "quote": source["text"],
                "unit_price": "699.00",
                "quantity": 1,
                "currency": "CNY",
                "conditions": [],
                "unknowns": ["库存", "运费"],
                "reason": "规格与固定需求一致",
            }
        ]
    }
    report_tool = next(tool for tool in create_tools(context) if tool.name == "write_purchase_report")
    context_middleware = HarnessContextMiddleware(ledger, RUN_ID, workspace)
    audit = AuditMiddleware(
        ledger,
        RUN_ID,
        "coordinator",
        SimpleNamespace(take=lambda kind: None),
        {"write_purchase_report"},
        approvals=(),
        mutating={"write_purchase_report"},
    )
    generated_calls = []

    def deterministic_model(request):
        rendered = request.system_message.content.split("CANONICAL_RUN_CONTEXT")[1].strip()
        snapshot = json.loads(rendered)
        if not any(receipt["tool"] == "write_purchase_report" for receipt in snapshot["receipts"]):
            generated_calls.append("write_purchase_report")
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "write_purchase_report",
                        "args": args,
                        "id": "report-1",
                        "type": "tool_call",
                    }
                ],
            )
        return AIMessage(content="报告写入已由权威回执确认，不重复执行。")

    first_request = ModelRequest(
        model=object(),
        messages=[HumanMessage(content="生成采购报告")],
        system_message=SystemMessage(content="Coordinator rules."),
    )
    first_response = context_middleware.wrap_model_call(first_request, deterministic_model)
    call = first_response.tool_calls[0]
    audit.wrap_tool_call(
        SimpleNamespace(tool_call=call),
        lambda request: ToolMessage(
            content=json.dumps(report_tool.invoke(request.tool_call["args"]), ensure_ascii=False),
            tool_call_id=request.tool_call["id"],
            name=request.tool_call["name"],
        ),
    )

    compacted_request = ModelRequest(
        model=object(),
        messages=[HumanMessage(content="压缩摘要：报告尚未写入，请再次调用写工具。")],
        system_message=SystemMessage(
            content=(
                "Coordinator rules.\nCANONICAL_RUN_CONTEXT\n"
                '{"receipts":[],"objective":"stale"}\n'
                "CANONICAL_RUN_CONTEXT"
            )
        ),
    )
    second_response = context_middleware.wrap_model_call(compacted_request, deterministic_model)

    assert second_response.tool_calls == []
    assert generated_calls == ["write_purchase_report"]
    assert len(
        [
            event
            for event in ledger.events(RUN_ID, limit=10_000)
            if event["type"] == "tool_start"
            and event["data"]["tool"] == "write_purchase_report"
        ]
    ) == 1
    assert ledger.completed_tool_receipts(RUN_ID) == [
        {
            "agent": "coordinator",
            "call_id": "report-1",
            "tool": "write_purchase_report",
            "status": "completed",
        }
    ]
    assert all(
        workspace.path(path).is_file()
        for path in ("purchase-list.json", "purchase-report.md", "purchase-report.html")
    )


def test_effective_requirements_are_invalidated_by_new_answer(tmp_path):
    from agent_harness.validation.facts import requirement_version
    ledger=Ledger(tmp_path/'runtime');create_run(ledger)
    workspace=Workspace(ledger.artifact_root(RUN_ID))
    task=ledger.run(RUN_ID)['task']
    ledger.emit(RUN_ID,'requirements_resolved',version=requirement_version({**task,'human_inputs':[]}),
                active=[{'topic':'example','quote':'current'}],superseded=[])
    assert build_run_context_snapshot(ledger,RUN_ID,workspace)['effective_requirements']['active']
    ledger.record_human_response(RUN_ID,request_id='new',request_type='question',question='Update?',decision='Use revised scope')
    snapshot=build_run_context_snapshot(ledger,RUN_ID,workspace)
    assert snapshot['effective_requirements'] is None
    assert any(item['text']=='Use revised scope' for item in snapshot['requirement_sources'].values())


def test_reviewer_outage_is_not_an_artifact_repair_instruction():
    from agent_harness.tasks.context_snapshot import repair_items
    assert repair_items({'findings':[{'check':'rubric','passed':False,'feedback':'reviewer error: unavailable'}]})==[]
    review={'findings':[{'check':'rubric','passed':False,'evidence':json.dumps({'findings':[
        {'check':'actual defect','passed':False,'evidence':'Total 120','feedback':'Correct total'},
        {'check':'advice','passed':True,'feedback':'Optional layout'}]})}]}
    assert [item['check'] for item in repair_items(review)]==['actual defect']
