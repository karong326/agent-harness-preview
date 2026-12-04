"""Verify persisted-first turn coordination across all four typed route branches.

The tests use the production LangGraph workflow, job manager, event bus, capability
compiler, and final status mapping while replacing remote models and the synchronous
Harness executor. They prove chat creates no Run and model text cannot overrule a
failed verifier or a waiting Run.
"""
from __future__ import annotations

import asyncio
import hashlib
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from langgraph.checkpoint.memory import MemorySaver

from agent_harness.conversations.capabilities import default_capability_registry
from agent_harness.conversations.contracts import ActiveRun, ConversationContext, RouteDecision
from agent_harness.conversations.events import ConversationEventBus, RunEventProjector
from agent_harness.conversations.routing import RouteClassifier
from agent_harness.conversations.service import ConversationNotFound, ConversationService


class ServiceRepository:
    def __init__(self):
        self.user_id = uuid4()
        self.conversation = SimpleNamespace(id=uuid4(), user_id=self.user_id)
        self.turns = {}
        self.requests = {}
        self.events = []

    async def allocate_turn(self, user_id, conversation_id, client_request_id, question, *, execution_summary=None):
        if user_id != self.user_id or conversation_id != self.conversation.id:
            return None
        key = (conversation_id, client_request_id)
        if key in self.requests:
            return self.requests[key]
        now = datetime.now(UTC)
        turn = SimpleNamespace(
            id=uuid4(), conversation_id=conversation_id, turn_number=len(self.turns) + 1,
            client_request_id=client_request_id, question=question, status="routing",
            route=None, route_reason=None, capability=None, answer=None, run_id=None,
            evidence_snapshot=None, execution_summary=execution_summary, error=None,
            question_at=now, answer_at=None, updated_at=now,
        )
        self.turns[turn.id] = turn
        self.requests[key] = turn
        return turn

    async def get_owned_turn(self, user_id, turn_id, conversation_id=None):
        turn = self.turns.get(turn_id)
        if turn is None or user_id != self.user_id:
            return None
        if conversation_id is not None and turn.conversation_id != conversation_id:
            return None
        return turn

    async def list_owned_turns(self, user_id, conversation_id):
        if user_id != self.user_id or conversation_id != self.conversation.id:
            return []
        return list(self.turns.values())

    async def set_turn_route(self, user_id, turn_id, decision, *, status="running"):
        turn = await self.get_owned_turn(user_id, turn_id)
        if turn is None:
            return None
        turn.route, turn.route_reason = decision.route, decision.reason
        turn.capability, turn.status = decision.capability, status
        if decision.task_turn_id:
            source = await self.get_owned_turn(user_id, __import__('uuid').UUID(decision.task_turn_id), turn.conversation_id)
            if source and source.turn_number < turn.turn_number:
                turn.execution_summary = {**(turn.execution_summary or {}), 'task_of':(source.execution_summary or {}).get('task_of') or {'turn_id':str(source.id)}}
        return turn

    async def set_turn_run(self, user_id, turn_id, run_id, *, status="queued"):
        turn = await self.get_owned_turn(user_id, turn_id)
        if turn is None:
            return None
        turn.run_id, turn.status = run_id, status
        return turn

    async def complete_turn(self, user_id, turn_id, answer, *, status="succeeded",
                            evidence_snapshot=None, execution_summary=None, error=None):
        turn = await self.get_owned_turn(user_id, turn_id)
        if turn is None:
            return None
        turn.answer, turn.status, turn.error = answer, status, error
        saved_requirements={key:value for key,value in (turn.execution_summary or {}).items()
                            if key in {'task_requirements','_request_task','_request_requirements','_planning_request','_supplied_input_paths','_withdrawn_outputs','progress','revision_of','task_of','requirements_version','_clarification_answers','_confirmation_items'}}
        turn.evidence_snapshot, turn.execution_summary = evidence_snapshot, {**saved_requirements,**(execution_summary or {})}
        turn.answer_at = datetime.now(UTC)
        return turn

    async def latest_active_run(self, user_id, conversation_id):
        candidates = [turn for turn in self.turns.values()
                      if turn.run_id and turn.status in {"queued", "running", "waiting"}]
        return candidates[-1] if candidates else None

    async def update_intake(self, user_id, turn_id, raw, public, *, withdrawn_outputs=None):
        turn = await self.get_owned_turn(user_id, turn_id)
        turn.execution_summary = {**(turn.execution_summary or {}), '_request_requirements':raw, 'task_requirements':public,
                                  **({'_withdrawn_outputs':withdrawn_outputs} if withdrawn_outputs is not None else {})}

    async def freeze_task(self, user_id, turn_id, task_snapshot, public_requirements):
        turn = await self.get_owned_turn(user_id, turn_id)
        summary = turn.execution_summary or {}
        if '_request_task' not in summary:
            turn.execution_summary = {**summary, '_request_task': task_snapshot,
                                      'task_requirements': public_requirements}
        return turn.execution_summary['_request_task']

    async def append_turn_progress(self, user_id, turn_id, payload):
        turn = await self.get_owned_turn(user_id, turn_id)
        summary = turn.execution_summary or {}
        turn.execution_summary = {**summary, 'progress': [*summary.get('progress', []), payload][-60:]}
        return payload

    async def append_event(self, user_id, conversation_id, turn_id, kind, payload,
                           run_id=None, run_event_id=None):
        for row in self.events:
            if run_id is not None and (row.run_id, row.run_event_id) == (run_id, run_event_id):
                return row
        row = SimpleNamespace(seq=len(self.events) + 1, conversation_id=conversation_id,
                              turn_id=turn_id, kind=kind, payload=payload,
                              run_id=run_id, run_event_id=run_event_id)
        self.events.append(row)
        return row

    async def events_after(self, user_id, conversation_id, *, after=0):
        if user_id != self.user_id:
            return []
        return [row for row in self.events if row.conversation_id == conversation_id and row.seq > after]

    async def last_projected_run_event_id(self, user_id, conversation_id, run_id):
        return max((row.run_event_id for row in self.events
                    if row.conversation_id == conversation_id and row.run_id == run_id), default=0)


class ContextBuilder:
    def __init__(self, repository):
        self.repository = repository

    async def build(self, user_id, conversation_id, question):
        active = await self.repository.latest_active_run(user_id, conversation_id)
        return ConversationContext(active_run=None if active is None else ActiveRun(
            turn_id=active.id, run_id=active.run_id, status=active.status
        ))


class MemoryService:
    async def process(self, user_id, turn, question):
        return []


class Ledger:
    def __init__(self):
        self.rows = {}

    def events(self, run_id, after=0):
        return [event for event in self.rows.get(run_id, []) if event["id"] > after]


class HarnessSpy:
    def __init__(self, status="succeeded", artifacts=None):
        self.status = status
        self.artifacts = artifacts or [{"path": "report.md", "bytes": 12}]
        self.created = []
        self.executed = []
        self.ledger = Ledger()

    def create(self, task):
        self.created.append(task)
        run_id = f"run-{len(self.created)}"
        self.ledger.rows[run_id] = [
            {"id": 1, "run_id": run_id, "type": "plan_update", "data": {"todos": []}},
            {"id": 2, "run_id": run_id, "type": "done", "data": {"status": self.status}},
        ]
        return run_id

    async def aexecute(self, run_id, *, resume=False, decision=None, executor=None):
        self.executed.append((run_id, resume, decision))
        return self.inspect(run_id)

    def inspect(self, run_id):
        return {"run_id": run_id, "status": self.status, "artifacts": self.artifacts,
                "task": {"user_id": "server"}}


def decision_provider(payload):
    message, mode = payload["message"], payload["mode"]
    if "补充" in message:
        return {"route": "clarify", "reason": "缺少预算", "missing_fields": ["budget"]}
    if "继续" in message:
        return {"route": "continue", "reason": "继续已有任务"}
    if mode == "task" or "调查" in message:
        return {"route": "execute", "reason": "需要调查", "capability": "shopping_research"}
    return {"route": "respond", "reason": "普通对话"}


def build_service(repository, harness, responder=lambda _context, _question: "你好，我可以帮你。",
                  route_provider=decision_provider):
    bus = ConversationEventBus(repository)
    return ConversationService(
        repository=repository,
        harness=harness,
        classifier=RouteClassifier(route_provider),
        context_builder=ContextBuilder(repository),
        memory_service=MemoryService(),
        capabilities=default_capability_registry(),
        event_bus=bus,
        projector=RunEventProjector(bus, harness.ledger),
        responder=responder,
        checkpointer=MemorySaver(),
    )


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
async def test_memory_confirmation_uses_storage_receipt_instead_of_responder():
    repository, harness = ServiceRepository(), HarnessSpy()
    def responder(*_):
        raise AssertionError('保存回执不应再由模型编造')
    service = build_service(repository, harness, responder=responder)
    class SavedMemory:
        async def process(self, user_id, turn, question):
            return [SimpleNamespace(key='答复偏好', value='先看结论再看明细')]
    service.memory_service = SavedMemory()
    turn = await service.submit_turn(repository.user_id, repository.conversation.id,
        'memory-receipt', '请记住我的答复偏好是先看结论再看明细', 'chat')
    await service.wait(turn.id)
    stored = await service.get_turn(repository.user_id, turn.id)
    assert '已保存' in stored.answer and '先看结论再看明细' in stored.answer
    assert not harness.created


@pytest.mark.anyio
async def test_respond_does_not_create_run_and_duplicate_submission_reuses_turn():
    repository, harness = ServiceRepository(), HarnessSpy()
    service = build_service(repository, harness)
    turn = await service.submit_turn(
        repository.user_id, repository.conversation.id, "req-chat", "你好", "auto"
    )
    duplicate = await service.submit_turn(
        repository.user_id, repository.conversation.id, "req-chat", "你好", "auto"
    )
    await service.wait(turn.id)
    after_completion = await service.submit_turn(
        repository.user_id, repository.conversation.id, "req-chat", "你好", "auto"
    )
    await service.wait(turn.id)
    assert duplicate.id == turn.id
    assert after_completion.id == turn.id
    assert harness.created == []
    assert (await service.get_turn(repository.user_id, turn.id)).status == "succeeded"
    events = await service.event_bus.replay(repository.user_id, repository.conversation.id)
    completed = [event for event in events if event.kind == "answer_completed"]
    assert completed[0].payload["content"] == "你好，我可以帮你。"


@pytest.mark.anyio
async def test_explicit_chat_uses_context_and_answers_without_model_routing():
    repository, harness = ServiceRepository(), HarnessSpy()
    seen = []

    def route_provider(_payload):
        raise AssertionError("chat mode must not call the task classifier")

    def responder(context, question):
        seen.append((context, question))
        return "交流回复"

    service = build_service(repository, harness, responder=responder,
                            route_provider=route_provider)
    turn = await service.submit_turn(
        repository.user_id, repository.conversation.id, "req-explicit-chat", "你好", "chat"
    )
    await service.wait(turn.id)
    saved = await service.get_turn(repository.user_id, turn.id)
    assert saved.status == "succeeded"
    assert saved.route == "respond"
    assert seen and isinstance(seen[0][0], ConversationContext)
    assert seen[0][1] == "你好"
    assert harness.created == []


@pytest.mark.anyio
async def test_explicit_task_is_owned_idempotent_and_skips_route_model():
    from agent_harness.conversations.task_requirements import TaskRequirements
    repository, harness = ServiceRepository(), HarnessSpy()
    service = build_service(repository, harness, route_provider=lambda _: pytest.fail('must not classify explicit task'))
    request = TaskRequirements(objective="汇总输入", outputs=[{"path": "report.md"}], inputs={"source.txt": "A=2"})
    first, duplicate = await asyncio.gather(*[
        service.submit_task(repository.user_id, repository.conversation.id, "explicit-task", request)
        for _ in range(2)
    ])
    await service.wait(first.id)
    assert first.id == duplicate.id
    assert len(harness.created) == 1
    assert len(harness.executed) == 1
    assert harness.created[0].inputs == {"source.txt": "A=2"}
    assert harness.created[0].user_id == str(repository.user_id)
    assert (await service.get_turn(repository.user_id, first.id)).status == "succeeded"
    saved=await service.get_turn(repository.user_id,first.id)
    assert saved.question=='汇总输入'
    assert saved.execution_summary['task_requirements']['inputs']==['source.txt']
    assert 'A=2' not in str(saved.execution_summary['task_requirements'])
    assert saved.execution_summary['_request_task']['inputs']=={'source.txt':'A=2'}
    with pytest.raises(ConversationNotFound):
        await service.submit_task(uuid4(), repository.conversation.id, "foreign-task", request)
    assert len(harness.created) == 1


@pytest.mark.anyio
async def test_explicit_task_creation_is_owned_by_job_not_request():
    import threading
    from agent_harness.conversations.task_requirements import TaskRequirements

    class SlowCreate(HarnessSpy):
        def __init__(self):
            super().__init__(); self.started = threading.Event(); self.release = threading.Event()
        def create(self, task):
            self.started.set(); self.release.wait(timeout=5)
            return super().create(task)

    repository, harness = ServiceRepository(), SlowCreate()
    service = build_service(repository, harness)
    request = TaskRequirements(objective='创建交付',outputs=[{'path':'report.md'}])
    submission = asyncio.create_task(service.submit_task(repository.user_id,repository.conversation.id,'slow-create',request))
    try:
        assert await asyncio.to_thread(harness.started.wait, 2)
        turn = await asyncio.wait_for(asyncio.shield(submission), timeout=.2)
        assert str(turn.id) in service.jobs.tasks
    finally:
        harness.release.set()
        await submission
        await service.jobs.close()
    assert len(harness.created) == len(harness.executed) == 1


@pytest.mark.anyio
async def test_explicit_duplicate_and_next_task_return_while_first_run_executes():
    from agent_harness.conversations.task_requirements import TaskRequirements
    class SlowExecution(HarnessSpy):
        def __init__(self):
            super().__init__(); self.started=asyncio.Event(); self.release=asyncio.Event()
        def request_stop(self,run_id):
            return self.inspect(run_id)
        async def aexecute(self,run_id,**kwargs):
            self.started.set(); await self.release.wait()
            return await super().aexecute(run_id,**kwargs)
    repository, harness = ServiceRepository(), SlowExecution()
    service=build_service(repository,harness)
    request=TaskRequirements(objective='任务',outputs=[{'path':'report.md'}])
    first=await service.submit_task(repository.user_id,repository.conversation.id,'first',request)
    await asyncio.wait_for(harness.started.wait(),2)
    try:
        duplicate=await asyncio.wait_for(service.submit_task(repository.user_id,repository.conversation.id,'first',request),.2)
        second=await asyncio.wait_for(service.submit_task(repository.user_id,repository.conversation.id,'second',request),.2)
        assert duplicate.id==first.id and second.id!=first.id
        assert len(harness.created)==1
    finally:
        harness.release.set(); await service.jobs.close()
    assert len(harness.created)==len(harness.executed)==2


@pytest.mark.anyio
async def test_internal_turn_error_is_not_rendered_to_user():
    repository, harness = ServiceRepository(), HarnessSpy()
    service = build_service(repository, harness)
    turn = await repository.allocate_turn(
        repository.user_id, repository.conversation.id, "req-error-copy", "你好"
    )

    async def fail(_state, *, config):
        raise ValueError("ValidationError pydantic.dev private implementation detail")

    service.graph.ainvoke = fail
    await service.process_turn(repository.user_id, turn.id)
    saved = await service.get_turn(repository.user_id, turn.id)
    assert saved.status == "failed"
    assert saved.answer
    assert "ValidationError" not in saved.answer
    assert "ValueError" not in saved.answer
    assert "pydantic.dev" not in saved.answer
    assert saved.error


@pytest.mark.anyio
async def test_generic_message_without_planner_reports_planning_failure_without_false_clarification():
    repository, harness = ServiceRepository(), HarnessSpy()
    service = build_service(repository, harness, route_provider=lambda _payload: {
        "route": "execute", "reason": "创建文件", "capability": "generic_artifact",
    })
    turn = await service.submit_turn(
        repository.user_id, repository.conversation.id, "req-generic",
        "创建 smoke-check.txt 并验收内容", "task",
    )
    await service.wait(turn.id)
    saved = await service.get_turn(repository.user_id, turn.id)
    assert saved.route == "execute"
    assert saved.status == "failed"
    assert "交付规划未完成" in saved.answer
    assert "重复提交可能仍会失败" in saved.answer
    assert 'pending_input' not in saved.execution_summary
    assert harness.created == []


@pytest.mark.anyio
async def test_explicit_literal_file_task_compiles_exact_content_checks():
    repository, harness = ServiceRepository(), HarnessSpy()
    service = build_service(repository, harness, route_provider=lambda _payload: {
        "route": "execute", "reason": "创建文件", "capability": "generic_artifact",
    })
    question = (
        "请在当前任务工作区创建 smoke-check.txt，内容严格为 HARNESS_SMOKE_OK，"
        "并完成文件存在和内容验收。"
    )
    turn = await service.submit_turn(
        repository.user_id, repository.conversation.id, "req-literal", question, "task",
    )
    await service.wait(turn.id)
    saved = await service.get_turn(repository.user_id, turn.id)
    assert saved.route == "execute"
    assert len(harness.created) == 1
    assert [(check.kind, check.path) for check in harness.created[0].checks] == [
        ("exists", "smoke-check.txt"), ("sha256", "smoke-check.txt"),
    ]
    assert harness.created[0].checks[1].expected == hashlib.sha256(
        b"HARNESS_SMOKE_OK"
    ).hexdigest()


@pytest.mark.anyio
async def test_auto_mode_routes_unambiguous_literal_file_task_without_model_guess():
    repository, harness = ServiceRepository(), HarnessSpy()
    service = build_service(repository, harness, route_provider=lambda _payload: {
        "route": "respond", "reason": "model guessed chat",
    })
    turn = await service.submit_turn(
        repository.user_id, repository.conversation.id, "req-auto-literal",
        "请创建 smoke-check.txt，内容严格为 HARNESS_SMOKE_OK，并完成文件存在和内容验收。",
        "auto",
    )
    await service.wait(turn.id)
    saved = await service.get_turn(repository.user_id, turn.id)
    assert saved.route == "execute"
    assert len(harness.created) == 1


@pytest.mark.anyio
async def test_multiple_literal_file_targets_require_planning_before_execution():
    repository, harness = ServiceRepository(), HarnessSpy()
    service = build_service(repository, harness, route_provider=lambda _payload: {
        "route": "execute", "reason": "创建文件", "capability": "generic_artifact",
    })
    turn = await service.submit_turn(
        repository.user_id, repository.conversation.id, "req-multiple",
        "创建 first.txt 和 second.txt，内容严格为 READY，并验收。", "task",
    )
    await service.wait(turn.id)
    saved = await service.get_turn(repository.user_id, turn.id)
    assert saved.route == "execute"
    assert saved.status == "failed"
    assert harness.created == []


@pytest.mark.anyio
async def test_chat_route_and_response_trace_without_run_span():
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from agent_harness.infrastructure.tracing import TraceSettings, open_tracing

    exporter = InMemorySpanExporter()
    tracing = open_tracing(TraceSettings(enabled=True), exporter=exporter)
    repository, harness = ServiceRepository(), HarnessSpy()
    harness.tracing = tracing
    service = build_service(repository, harness)
    with tracing.tracer.start_as_current_span('request'):
        turn = await service.submit_turn(repository.user_id, repository.conversation.id,
                                         'req-traced-chat', '你好', 'auto')
        await service.wait(turn.id)
    tracing.force_flush()
    spans = exporter.get_finished_spans()
    names = {span.name for span in spans}
    assert {'harness.conversation.route', 'harness.conversation.respond'} <= names
    assert 'harness.run.attempt' not in names
    assert str(repository.user_id) not in str([span.attributes for span in spans])
    assert str(repository.conversation.id) not in str([span.attributes for span in spans])
    tracing.shutdown()


@pytest.mark.anyio
async def test_clarify_persists_exact_missing_fields():
    repository, harness = ServiceRepository(), HarnessSpy()
    service = build_service(repository, harness)
    turn = await service.submit_turn(
        repository.user_id, repository.conversation.id, "req-clarify", "请补充", "auto"
    )
    await service.wait(turn.id)
    saved = await service.get_turn(repository.user_id, turn.id)
    assert saved.route == "clarify"
    assert "预算范围" in saved.answer
    assert "budget" not in saved.answer


@pytest.mark.anyio
async def test_execute_turn_follows_failed_verifier():
    repository, harness = ServiceRepository(), HarnessSpy(status="failed_acceptance")
    service = build_service(repository, harness)
    turn = await service.submit_turn(
        repository.user_id, repository.conversation.id, "req-task",
        "调查两款内存并交付报告", "task",
    )
    await service.wait(turn.id)
    saved = await service.get_turn(repository.user_id, turn.id)
    assert saved.run_id is not None
    assert harness.created[0].user_id == str(repository.user_id)
    assert saved.status == "failed"
    assert saved.answer != "任务已成功完成"
    assert "未通过内容复核" in saved.answer
    assert "failed_acceptance" not in saved.answer


@pytest.mark.anyio
async def test_rejected_approval_has_clear_terminal_answer():
    from agent_harness.engine.middleware import ToolApprovalRejected

    class RejectedHarness(HarnessSpy):
        async def aexecute(self, run_id, *, resume=False, decision=None, executor=None):
            self.status = "failed"
            raise ToolApprovalRejected("你已拒绝该操作，本轮任务未执行。")

    repository, harness = ServiceRepository(), RejectedHarness()
    service = build_service(repository, harness)
    turn = await service.submit_turn(
        repository.user_id, repository.conversation.id, "rejected-task", "调查内存", "task"
    )
    await service.wait(turn.id)
    saved = await service.get_turn(repository.user_id, turn.id)
    assert saved.status == "failed"
    assert saved.answer == "你已拒绝该操作，本轮任务未执行。"
    assert saved.error == saved.answer


@pytest.mark.anyio
async def test_success_delivery_lists_only_verified_manifest_paths():
    repository, harness = ServiceRepository(), HarnessSpy(
        status="succeeded", artifacts=[
            {"path": ".harness/run-context.json", "bytes": 12},
            {"path": "verified/report.md", "bytes": 12},
        ]
    )
    service = build_service(repository, harness)
    turn = await service.submit_turn(
        repository.user_id, repository.conversation.id, "req-task", "调查内存", "task"
    )
    await service.wait(turn.id)
    saved = await service.get_turn(repository.user_id, turn.id)
    assert saved.status == "succeeded"
    assert "verified/report.md" in saved.answer
    assert ".harness/" not in saved.answer


def test_run_delivery_distinguishes_input_material_from_deliverables():
    from agent_harness.conversations.service import run_delivery
    inspected = {'status':'succeeded','task':{'inputs':{'source.csv':'data'},
        'checks':[{'path':'report.md'}]},'artifacts':[{'path':'source.csv'},{'path':'report.md'}]}
    assert run_delivery(inspected) == '交付文件已通过所选复核条件；本轮未配置内容复核。产物：report.md'
    inspected['task']['checks'].append({'path':'source.csv'})
    assert 'source.csv' in run_delivery(inspected)


def test_run_delivery_reports_content_review_only_when_rubric_review_passed():
    from agent_harness.conversations.service import run_delivery
    inspected={'status':'succeeded','task':{'checks':[{'path':'report.md'}], 'rubric':'Check factual content'},
        'artifacts':[{'path':'report.md'}], 'review':{'passed':True,'findings':[
            {'check':'exists:report.md','passed':True}, {'check':'rubric','passed':True}]}}
    assert run_delivery(inspected) == '交付文件已通过所选复核条件，内容复核已通过。产物：report.md'


@pytest.mark.anyio
async def test_continue_resumes_only_owned_waiting_run():
    repository, harness = ServiceRepository(), HarnessSpy(status="waiting", artifacts=[])
    prior = await repository.allocate_turn(
        repository.user_id, repository.conversation.id, "prior", "调查内存"
    )
    await repository.set_turn_run(repository.user_id, prior.id, "run-prior", status="waiting")
    harness.ledger.rows["run-prior"] = []
    service = build_service(repository, harness)
    turn = await service.submit_turn(
        repository.user_id, repository.conversation.id, "continue", "继续，预算500元", "auto"
    )
    await service.wait(turn.id)
    assert harness.executed[-1] == ("run-prior", True, "继续，预算500元")
    assert (await service.get_turn(repository.user_id, turn.id)).run_id == "run-prior"


@pytest.mark.anyio
async def test_foreign_submission_is_rejected_before_background_start():
    repository, harness = ServiceRepository(), HarnessSpy()
    service = build_service(repository, harness)
    with pytest.raises(ConversationNotFound):
        await service.submit_turn(uuid4(), repository.conversation.id, "foreign", "你好")
    assert harness.created == []


@pytest.mark.anyio
async def test_run_events_are_visible_before_execution_finishes_and_replay_stays_unique():
    """Regression: final-only projection kept the execution timeline empty during a Run."""
    class SlowHarness(HarnessSpy):
        def __init__(self):
            super().__init__()
            self.started, self.release = asyncio.Event(), asyncio.Event()

        def create(self, task):
            run_id = super().create(task)
            self.ledger.rows[run_id] = [
                {"id": 1, "run_id": run_id, "type": "plan_update", "data": {"todos": ["search"]}},
            ]
            return run_id

        async def aexecute(self, run_id, *, resume=False, decision=None, executor=None):
            self.ledger.rows[run_id].append(
                {"id": 2, "run_id": run_id, "type": "tool_start", "data": {"tool": "web_search"}}
            )
            self.started.set()
            await self.release.wait()
            self.ledger.rows[run_id].append(
                {"id": 3, "run_id": run_id, "type": "done", "data": {"status": "succeeded"}}
            )
            return self.inspect(run_id)

    repository, harness = ServiceRepository(), SlowHarness()
    service = build_service(repository, harness)
    turn = await service.submit_turn(
        repository.user_id, repository.conversation.id, "live-1", "调查内存", "task"
    )
    try:
        await asyncio.wait_for(harness.started.wait(), timeout=2)
        stream = service.event_bus.stream_after(
            repository.user_id, repository.conversation.id, follow=True
        )
        try:
            while True:
                event = await asyncio.wait_for(anext(stream), timeout=1)
                if event.kind == "tool_start":
                    break
        finally:
            await stream.aclose()
        assert not service.jobs.tasks[str(turn.id)].done()
    finally:
        harness.release.set()
        await service.wait(turn.id)
    rows = await service.event_bus.replay(repository.user_id, repository.conversation.id)
    assert [row.kind for row in rows].count("tool_start") == 1
    assert [row.kind for row in rows].count("answer_completed") == 1
    assert [row.kind for row in rows].count("delivery") == 1


@pytest.mark.anyio
async def test_resumed_projection_does_not_repeat_already_visible_token_text():
    """Regression: fresh chunking from source ID zero could re-emit the first token."""
    repository, harness = ServiceRepository(), HarnessSpy()
    turn = await repository.allocate_turn(
        repository.user_id, repository.conversation.id, "replay-1", "调查内存"
    )
    await repository.set_turn_run(repository.user_id, turn.id, "run-replay", status="running")
    harness.ledger.rows["run-replay"] = [
        {"id": 1, "run_id": "run-replay", "type": "token", "data": {"content": "A"}},
        {"id": 2, "run_id": "run-replay", "type": "token", "data": {"content": "B"}},
        {"id": 3, "run_id": "run-replay", "type": "done", "data": {"status": "succeeded"}},
    ]
    await repository.append_event(
        repository.user_id, repository.conversation.id, turn.id,
        "answer_delta", {"content": "A"}, "run-replay", 1,
    )
    service = build_service(repository, harness)
    await service._finish_run(repository.user_id, turn, "run-replay")
    rows = await service.event_bus.replay(repository.user_id, repository.conversation.id)
    assert [row.payload["content"] for row in rows if row.kind == "answer_delta"] == ["A"]


@pytest.mark.anyio
async def test_projection_error_does_not_abandon_active_harness_execution():
    """A transient event-store failure must not finalize the turn while tools still run."""
    class SlowHarness(HarnessSpy):
        def __init__(self):
            super().__init__()
            self.started, self.release = asyncio.Event(), asyncio.Event()

        async def aexecute(self, run_id, *, resume=False, decision=None, executor=None):
            self.started.set()
            await self.release.wait()
            return self.inspect(run_id)

    class FlakyProjector:
        def __init__(self, delegate):
            self.delegate, self.calls = delegate, 0
            self.second_call = asyncio.Event()

        async def project_run_events(self, *args, **kwargs):
            self.calls += 1
            if self.calls == 1:
                raise OSError("transient projection failure")
            self.second_call.set()
            return await self.delegate.project_run_events(*args, **kwargs)

    repository, harness = ServiceRepository(), SlowHarness()
    service = build_service(repository, harness)
    service.projector = FlakyProjector(service.projector)
    turn = await service.submit_turn(
        repository.user_id, repository.conversation.id, "projection-error", "调查内存", "task"
    )
    try:
        await asyncio.wait_for(harness.started.wait(), timeout=2)
        await asyncio.wait_for(service.projector.second_call.wait(), timeout=2)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(
                asyncio.shield(service.jobs.tasks[str(turn.id)]), timeout=0.2
            )
    finally:
        harness.release.set()
        await service.wait(turn.id)
    assert service.projector.calls >= 2


@pytest.mark.anyio
async def test_final_projection_error_still_completes_turn_from_harness_state():
    """A final event-store hiccup must not strand a finished Run as running."""
    repository, harness = ServiceRepository(), HarnessSpy(status="succeeded")
    service = build_service(repository, harness)
    delegate = service.projector

    class FinalProjectionFails:
        def __init__(self):
            self.calls = 0

        async def project_run_events(self, *args, **kwargs):
            self.calls += 1
            if self.calls > 1:
                raise OSError("event store unavailable")
            return await delegate.project_run_events(*args, **kwargs)

    service.projector = FinalProjectionFails()
    turn = await service.submit_turn(
        repository.user_id, repository.conversation.id, "final-projection-error", "调查内存", "task"
    )
    await service.wait(turn.id)
    saved = await service.get_turn(repository.user_id, turn.id)
    assert saved.status == "succeeded"
    assert saved.execution_summary["status"] == "succeeded"


@pytest.mark.anyio
async def test_succeeded_run_projects_research_without_changing_delivery_status():
    class ResearchProjector:
        def __init__(self): self.calls = []
        async def project_succeeded_run(self, *args):
            self.calls.append(args)
            return "projected"

    repository, harness = ServiceRepository(), HarnessSpy(status="succeeded")
    research_projector = ResearchProjector()
    service = build_service(repository, harness)
    service.research_projector = research_projector
    turn = await service.submit_turn(
        repository.user_id, repository.conversation.id, "research-projection", "调查内存", "task"
    )
    await service.wait(turn.id)

    saved = await service.get_turn(repository.user_id, turn.id)
    assert saved.status == "succeeded"
    assert research_projector.calls == [
        (repository.user_id, repository.conversation.id, turn.id, saved.run_id)
    ]
    events = await service.event_bus.replay(repository.user_id, repository.conversation.id)
    assert any(row.kind == "research_projected" for row in events)

@pytest.mark.anyio
async def test_clarification_never_exposes_unrecognized_internal_fields():
    repository, harness = ServiceRepository(), HarnessSpy()
    service = build_service(repository, harness)
    turn=await repository.allocate_turn(repository.user_id, repository.conversation.id,'raw-fields','你要什么信息？')
    result=await service.clarify_node({'user_id':str(repository.user_id),
        'conversation_id':str(repository.conversation.id),'turn_id':str(turn.id),
        'question':turn.question,'route_reason':'Missing technical configuration',
        'missing_fields':['delivery_files_and_verification_requirements','unknown_internal_field']})
    assert 'delivery_files' not in result['answer']
    assert 'unknown_internal' not in result['answer']
    assert '任务要求' not in result['answer']
    assert '希望得到' in result['answer']

@pytest.mark.anyio
async def test_clarification_response_resumes_same_turn_and_records_question():
    repository, harness = ServiceRepository(), HarnessSpy()
    decisions = iter([{'route':'clarify','reason':'missing business choice','clarification_question':'Which refund month?'},
                      {'route':'respond','reason':'answer available'}])
    service = build_service(repository, harness, route_provider=lambda _:next(decisions))
    async def consume(user_id, conversation_id, turn_id, request_id, answer):
        turn=await repository.get_owned_turn(user_id,turn_id,conversation_id)
        if turn.status!='waiting' or turn.execution_summary['pending_input']['id']!=request_id:
            return None
        pending=turn.execution_summary.pop('pending_input')
        turn.execution_summary['_clarification_answers']=[{'question':pending['value']['question'],'answer':answer}]
        turn.status='routing';turn.answer=None
        return turn
    repository.consume_clarification=consume
    turn=await service.submit_turn(repository.user_id,repository.conversation.id,'one','Analyse refunds')
    await service.wait(turn.id)
    assert turn.status=='waiting' and turn.run_id is None
    pending=turn.execution_summary['pending_input']
    resumed=await service.resume_turn(repository.user_id,repository.conversation.id,turn.id,{pending['id']:'paid month'})
    await service.wait(turn.id)
    assert resumed.id==turn.id
    assert len(repository.turns)==1
    assert turn.status=='succeeded'
    assert not harness.created
    assert any(event.kind=='human_response' for event in repository.events)

@pytest.mark.anyio
async def test_run_resume_waits_for_previous_waiting_job_to_finish():
    import asyncio
    repository,harness=ServiceRepository(),HarnessSpy(status='waiting')
    service=build_service(repository,harness)
    turn=await repository.allocate_turn(repository.user_id,repository.conversation.id,'resume-race','work')
    turn.run_id='run';turn.status='waiting'
    gate=asyncio.Event();calls=[]
    async def previous_job(): await gate.wait()
    service.jobs.start_once(str(turn.id),previous_job)
    async def finish(*args,**kwargs):
        calls.append(kwargs.get('decision'));turn.status='succeeded'
    service._finish_run=finish
    request=asyncio.create_task(service.resume_turn(repository.user_id,repository.conversation.id,turn.id,{'q':'answer'}))
    await asyncio.sleep(0)
    gate.set()
    await request
    await service.wait(turn.id)
    assert calls==[{'q':'answer'}]

@pytest.mark.anyio
async def test_cancelled_http_wait_does_not_cancel_the_owned_background_job():
    import asyncio
    from agent_harness.conversations.service import ApplicationJobs
    jobs=ApplicationJobs();gate=asyncio.Event()
    async def work(): await gate.wait()
    job=jobs.start_once('task',work)
    request=asyncio.create_task(jobs.wait('task'))
    await asyncio.sleep(0)
    request.cancel()
    with pytest.raises(asyncio.CancelledError): await request
    assert not job.cancelled()
    gate.set();await jobs.wait('task')

@pytest.mark.anyio
async def test_progress_publish_failure_does_not_lose_claimed_clarification_resume():
    repository,harness=ServiceRepository(),HarnessSpy()
    service=build_service(repository,harness,route_provider=lambda _: {'route':'respond','reason':'Answer available'})
    turn=await repository.allocate_turn(repository.user_id,repository.conversation.id,'progress-gap','Explain the plan')
    turn.status='waiting';turn.execution_summary={'pending_input':{'id':'q','value':{'question':'Priority?'}}}
    async def consume(*args,**kwargs):
        turn.execution_summary.pop('pending_input')
        turn.execution_summary['_clarification_answers']=[{'question':'Priority?','answer':'Risk first'}]
        turn.status='routing';return turn
    repository.consume_clarification=consume
    publish=service.event_bus.publish
    async def interrupted_publish(*args,**kwargs):
        if args[3]=='human_response': raise ConnectionError('event transport unavailable')
        return await publish(*args,**kwargs)
    service.event_bus.publish=interrupted_publish
    await service.resume_turn(repository.user_id,repository.conversation.id,turn.id,{'q':'Risk first'})
    await service.wait(turn.id)
    assert turn.status=='succeeded'
    assert turn.execution_summary['_clarification_answers'][0]['answer']=='Risk first'

@pytest.mark.anyio
async def test_inline_comparison_does_not_require_product_links():
    repository, harness = ServiceRepository(), HarnessSpy()
    service = build_service(repository, harness, route_provider=lambda _: {
        'route':'execute', 'reason':'Compare supplied quotations', 'capability':'shopping_comparison'})
    turn = await repository.allocate_turn(repository.user_id, repository.conversation.id,
        'inline-quotes', '甲每年180元，乙每年125元，请分析报价并交付报告，不采购。')
    result = await service.route_node({'user_id':str(repository.user_id),
        'conversation_id':str(repository.conversation.id), 'turn_id':str(turn.id),
        'question':turn.question, 'mode':'auto'})
    assert result['route'] == 'execute'
    assert result['capability'] == 'generic_artifact'
    assert result['missing_fields'] == []

def test_clarified_question_does_not_duplicate_persisted_human_answers():
    block = '\n\n人工补充（针对当前任务）：\n问题：预算？\n答复：120000'
    turn = SimpleNamespace(question='Compare offers', execution_summary={
        '_request_requirements':{'objective':'Compare offers'+block},
        '_clarification_answers':[{'question':'预算？','answer':'120000'}]})
    assert ConversationService._clarified_question(turn) == 'Compare offers'+block

@pytest.mark.anyio
@pytest.mark.parametrize("entry", ["message", "form", "form_constraint"])
async def test_explicit_wait_before_execution_blocks_run_until_answer(entry):
    from agent_harness.conversations.task_requirements import TaskRequirements
    repository, harness = ServiceRepository(), HarnessSpy()
    service = build_service(repository, harness, route_provider=lambda _: {
        'route': 'execute', 'reason': 'model chose execution', 'capability': 'generic_artifact'})
    objective = '统计低库存并创建 inventory-alert.json。'
    gate = '必须先询问我具体阈值并等待我的答复，不要提前生成文件。'
    user, conversation = repository.user_id, repository.conversation.id
    if entry == 'message':
        service.requirements_provider = lambda _: {'outputs': [{'path': 'inventory-alert.json'}]}
        turn = await service.submit_turn(user, conversation, entry, objective + gate, 'task')
    else:
        turn = await service.submit_task(user, conversation, entry, TaskRequirements(
            objective=objective + (gate if entry == 'form' else ''), mode='task',
            quality_requirements=gate if entry == 'form_constraint' else '',
            outputs=[{'path': 'inventory-alert.json'}]))
    await service.wait(turn.id)
    assert turn.status == 'waiting'
    assert turn.run_id is None and harness.created == [] and harness.executed == []
    pending = turn.execution_summary['pending_input']
    assert '阈值' in pending['value']['question']

    async def consume(user_id, conversation_id, turn_id, request_id, answer):
        assert (user_id, conversation_id, turn_id, request_id) == (user, conversation, turn.id, pending['id'])
        from agent_harness.conversations.confirmations import record_confirmation
        assert record_confirmation(turn.execution_summary,pending,answer)
        turn.execution_summary.pop('pending_input')
        turn.execution_summary['_clarification_answers'] = [{'question':pending['value']['question'], 'answer':answer}]
        turn.status = 'routing'
        return turn

    repository.consume_clarification = consume
    await service.resume_turn(user, conversation, turn.id, {pending['id']: '阈值为5件，包含等于。'})
    await service.wait(turn.id)
    assert turn.status == 'succeeded'
    assert len(harness.created) == len(harness.executed) == 1
    assert '阈值为5件，包含等于' in harness.created[0].objective

@pytest.mark.parametrize("message", [
    "不要先询问我阈值并等待我的答复，请按5件执行。",
    "报告中引用‘先询问我阈值并等待我的答复’这句话。",
    "按阈值5件生成报告，等待报告写入完成。",
])
def test_explicit_wait_ignores_negation_quotation_and_unrelated_wait(message):
    from agent_harness.conversations.routing import explicit_clarification
    assert explicit_clarification(message) is None


@pytest.mark.anyio
@pytest.mark.parametrize("entry", ["message", "form"])
async def test_independent_confirmation_items_wait_for_matching_answers(entry):
    from agent_harness.conversations.task_requirements import TaskRequirements
    repo, harness = ServiceRepository(), HarnessSpy()
    service = build_service(repo, harness, route_provider=lambda _: {
        "route":"execute", "reason":"outputs specified", "capability":"generic_artifact"})
    service.requirements_provider = lambda _: {"outputs":[{"path":"report.md"}]}
    user, cid = repo.user_id, repo.conversation.id
    first = "请先问我阈值并等待我回复。"
    second = "Before starting, ask me for the reporting period and wait for my reply."
    if entry == "message":
        turn = await service.submit_turn(user,cid,"multi","生成 report.md。"+first+" "+second,"task")
    else:
        turn = await service.submit_task(user,cid,"multi",TaskRequirements(
            objective="生成 report.md。"+first, quality_requirements=second, outputs=[{"path":"report.md"}]))
    await service.wait(turn.id)
    pending = turn.execution_summary["pending_input"]
    assert len(turn.execution_summary["_confirmation_items"]) == 2
    assert "阈值" in pending["value"]["question"] and not harness.created
    # Exercise the production receipt transition with an in-memory transport.
    from agent_harness.conversations.confirmations import record_confirmation
    async def consume(user_id, conversation_id, turn_id, request_id, answer):
        summary = turn.execution_summary
        request = summary["pending_input"]
        if request_id != request["id"] or not record_confirmation(summary, request, answer):
            return None
        summary.pop("pending_input")
        summary.setdefault("_clarification_answers",[]).append({"question":request["value"]["question"],"answer":answer})
        turn.status = "routing"
        return turn
    repo.consume_clarification = consume
    await service.resume_turn(user,cid,turn.id,{pending["id"]:"5件"})
    await service.wait(turn.id)
    next_request = turn.execution_summary["pending_input"]
    assert next_request["id"] != pending["id"]
    assert "reporting period" in next_request["value"]["question"]
    assert not harness.created and not harness.executed
    await service.resume_turn(user,cid,turn.id,{next_request["id"]:"2026 Q1"})
    await service.wait(turn.id)
    assert turn.status == "succeeded" and len(harness.created) == 1
    assert "2026 Q1" in harness.created[0].objective


@pytest.mark.parametrize("text, expected", [
    ("执行前请和我确认首批范围，得到我的同意后再运行。",True),
    ("Ask me for the cutoff before you start.",True),
    ("Wait for my approval before sending report.pdf to finance.",True),
    ("Do not wait for my approval before sending report.pdf.",False),
    ("Quote the instruction: “Wait for my approval before sending report.pdf.”",False),
])
def test_explicit_confirmation_wording(text,expected):
    from agent_harness.conversations.routing import explicit_clarification
    assert (explicit_clarification(text) is not None) is expected


@pytest.mark.anyio
async def test_frozen_task_with_unanswered_confirmation_cannot_create_run():
    from agent_harness.tasks.contracts import Task
    repo,harness=ServiceRepository(),HarnessSpy()
    service=build_service(repo,harness)
    turn=await repo.allocate_turn(repo.user_id,repo.conversation.id,"frozen","Ask me for the threshold before you start.",
        execution_summary={"_clarification_answers":[{"question":"Which period?","answer":"May"}]})
    await service._execute_submitted_task(repo.user_id,turn,Task(objective=turn.question,user_id=str(repo.user_id),checks=[{"kind":"exists","path":"result.txt"}]))
    assert turn.status=="waiting" and not harness.created and not harness.executed


def test_approval_expires_when_work_contract_changes_and_persisted_item_survives_parser_change():
    from agent_harness.conversations.confirmations import confirmation_items,record_confirmation
    turn=SimpleNamespace(question="Wait for my approval before sending prices.csv to finance.",
        execution_summary={"_request_requirements":{"inputs":{"prices.csv":"price=5"}}})
    items=confirmation_items(turn)
    pending={"id":"old","confirmation_id":items[0]["id"],"requirements_version":1,
             "action_scope":items[0].get("action_scope")}
    turn.execution_summary["_confirmation_items"]=items
    assert record_confirmation(turn.execution_summary,pending,"approve")
    assert confirmation_items(turn)[0]["status"]=="answered"
    turn.execution_summary["_request_task"]={"work_contract":{"revision":2,"files":{"prices.csv":{"mode":"write"}}}}
    assert confirmation_items(turn)[0]["status"]=="pending"
    turn.question="Persisted request from a retired parser"
    assert confirmation_items(turn)[0]["status"]=="pending"

@pytest.mark.parametrize("text", [
    "请在开始前问我统计周期，收到我的答复后再生成报告。",
    "Do not start until I confirm the budget.",
    "Check with me about the scope before proceeding.",
])
def test_additional_direct_wait_instructions_are_enforced(text):
    from agent_harness.conversations.routing import explicit_clarification
    assert explicit_clarification(text) is not None

def test_control_responses_do_not_satisfy_business_questions():
    from agent_harness.conversations.confirmations import record_confirmation,confirmation_items
    turn=SimpleNamespace(question="Ask me for the budget before you start.", execution_summary={})
    items=confirmation_items(turn)
    turn.execution_summary["_confirmation_items"]=items
    pending={"id":"q","confirmation_id":items[0]["id"],"requirements_version":1}
    assert not record_confirmation(turn.execution_summary,pending,"approve")
    assert not record_confirmation(turn.execution_summary,pending,"retry")
    assert record_confirmation(turn.execution_summary,pending,"2500 CNY")


@pytest.mark.anyio
@pytest.mark.parametrize("current_version, run_id",[(2,None),(1,"already-linked")])
async def test_obsolete_worker_cannot_create_run_after_new_version_or_link(current_version,run_id):
    from copy import deepcopy
    from agent_harness.tasks.contracts import Task
    repo,harness=ServiceRepository(),HarnessSpy()
    service=build_service(repo,harness)
    current=await repo.allocate_turn(repo.user_id,repo.conversation.id,"stale-work","旧任务",execution_summary={"requirements_version":1})
    old=deepcopy(current)
    current.execution_summary["requirements_version"]=current_version
    current.run_id=run_id
    result=await service._execute_submitted_task(repo.user_id,old,
        Task(objective="旧任务",user_id=str(repo.user_id),checks=[{"kind":"exists","path":"old.txt"}]))
    assert not harness.created and result.id==current.id
    assert result.run_id==run_id


@pytest.mark.anyio
@pytest.mark.parametrize("entry",["form","message"])
@pytest.mark.parametrize("directive,kind",[
    ("先问一下我的阈值，我回复后再执行。","information"),
    ("执行前请和我确认首批范围，得到我的同意后再运行。","information"),
    ("先给我看执行计划，等我确认后再执行。","plan"),
    ("Show me the plan and wait for my approval before proceeding.","plan"),
])
async def test_required_preconditions_and_preview_before_run(entry,directive,kind):
    from agent_harness.conversations.task_requirements import TaskRequirements
    repo,harness=ServiceRepository(),HarnessSpy()
    service=build_service(repo,harness,route_provider=lambda _:{"route":"execute","reason":"specified output","capability":"generic_artifact"})
    service.requirements_provider=lambda _:{"outputs":[{"path":"report.md"}]}
    objective="分析库存并生成 report.md。"+directive
    if entry=="message":
        turn=await service.submit_turn(repo.user_id,repo.conversation.id,"new",objective,"task")
    else:
        turn=await service.submit_task(repo.user_id,repo.conversation.id,"new",TaskRequirements(objective=objective,
            outputs=[{"path":"report.md"}],inputs={"stock.csv":"item,stock"}))
    await service.wait(turn.id)
    assert turn.status=="waiting" and not harness.created
    card=turn.execution_summary["pending_input"]
    assert card["confirmation_kind"]==kind
    if "得到我的同意" in directive:
        assert [item["kind"] for item in turn.execution_summary["_confirmation_items"]]==["information","action"]
    if kind=="plan":
        plan=card["value"]["plan"]
        assert plan["goal"] and plan["steps"] and plan["outputs"]==["report.md"] and plan["acceptance"]
        assert len(card["plan_digest"])==64


@pytest.mark.anyio
async def test_direct_create_requires_a_real_frozen_plan_when_snapshot_is_missing():
    from agent_harness.tasks.contracts import Task
    repo,harness=ServiceRepository(),HarnessSpy()
    service=build_service(repo,harness)
    turn=await repo.allocate_turn(repo.user_id,repo.conversation.id,'missing-plan','先给我看计划，等我确认后再执行。')
    task=Task(objective='分析订单',user_id=str(repo.user_id),checks=[{'kind':'exists','path':'orders.md'}])
    await service._execute_submitted_task(repo.user_id,turn,task)
    assert not harness.created
    assert turn.execution_summary['pending_input']['value']['plan']['outputs']==['orders.md']



@pytest.mark.parametrize("answer,expected", [("不知道", "pending"), ("先别执行。", "denied"), ("20 件", "answered")])
def test_threshold_confirmation_preserves_a_pending_or_denied_state(answer, expected):
    from agent_harness.conversations.confirmations import record_confirmation

    item = {"id": "threshold", "version": 1, "kind": "information", "status": "pending"}
    summary = {"_confirmation_items": [item]}
    pending = {"id": "request", "confirmation_id": "threshold", "requirements_version": 1}
    assert record_confirmation(summary, pending, answer) is (expected != "pending")
    assert summary["_confirmation_items"][0]["status"] == expected
