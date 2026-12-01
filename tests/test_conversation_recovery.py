"""Verify conservative startup reconciliation and retryable checkpoint deletion.

These focused tests replace databases and models but run the production coordinator.
They prove restart mirrors durable Run truth, never re-executes tools, marks orphaned
pre-Run turns explicitly failed, and records both checkpoint cleanup outcomes.
"""
from types import SimpleNamespace
from uuid import uuid4

import pytest
from langgraph.checkpoint.memory import MemorySaver

from agent_harness.conversations.service import ConversationService


class Repo:
    def __init__(self, turns=()):
        self.turns = list(turns)
        self.completed = []
        self.marked = []
        self.audit = []

    async def list_stale_turns(self): return [(t.user_id, t) for t in self.turns]
    async def list_research_projection_retries(self): return []
    async def complete_turn(self, user_id, turn_id, answer, **values):
        self.completed.append((turn_id, answer, values)); return SimpleNamespace(answer=answer, **values)
    async def pending_checkpoint_deletions(self): return [uuid4()]
    async def mark_checkpoint_deleted(self, conversation_id): self.marked.append(conversation_id)
    async def append_deletion_audit(self, conversation_id, kind, payload): self.audit.append((conversation_id, kind, payload))
    async def last_projected_run_event_id(self, user_id, conversation_id, run_id): return 0


class Harness:
    def __init__(self, runs): self.runs=runs; self.execute_calls=[]; self.ledger=SimpleNamespace(events=lambda *_: [])
    def inspect(self, run_id):
        if run_id not in self.runs: raise LookupError(run_id)
        return self.runs[run_id]
    def execute(self, *args, **kwargs): self.execute_calls.append((args, kwargs))


class Bus:
    def __init__(self): self.events=[]
    async def publish(self, *args): self.events.append(args)


class Projector:
    async def project_run_events(self, *args, after=0): return after


class Saver(MemorySaver):
    def __init__(self, fail=False):
        super().__init__(); self.fail=fail; self.deleted=[]
    async def adelete_thread(self, value):
        self.deleted.append(value)
        if self.fail: raise RuntimeError('secret connection detail')


def service(repo, harness, saver=None):
    return ConversationService(repository=repo, harness=harness,
        classifier=SimpleNamespace(), context_builder=SimpleNamespace(),
        memory_service=SimpleNamespace(), capabilities=SimpleNamespace(),
        event_bus=Bus(), projector=Projector(), responder=lambda *_: '',
        checkpointer=saver or MemorySaver())


@pytest.mark.anyio
async def test_startup_reconciles_terminal_run_without_reexecution():
    turn=SimpleNamespace(id=uuid4(), user_id=uuid4(), conversation_id=uuid4(), run_id='r1', status='running')
    repo=Repo([turn]); harness=Harness({'r1':{'status':'succeeded','artifacts':[{'path':'report.md'}]}})
    await service(repo,harness).reconcile_stale_turns()
    assert repo.completed[0][2]['status']=='succeeded'
    assert 'report.md' in repo.completed[0][1]
    assert harness.execute_calls==[]


@pytest.mark.anyio
async def test_waiting_turn_reconciles_rejection_without_internal_copy():
    turn = SimpleNamespace(id=uuid4(), user_id=uuid4(), conversation_id=uuid4(),
                           run_id='r1', status='waiting')
    repo = Repo([turn])
    harness = Harness({'r1': {'status': 'failed', 'artifacts': []}})
    harness.ledger.latest_event_of_kind = lambda *_: {'data': {'reason': 'approval_rejected'}}
    await service(repo, harness).reconcile_stale_turns()
    assert repo.completed[0][1] == '你已拒绝该操作，本轮任务未执行。'
    assert repo.completed[0][2]['status'] == 'failed'
    assert harness.execute_calls == []


@pytest.mark.anyio
async def test_still_waiting_turn_is_not_republished_at_every_restart():
    turn = SimpleNamespace(id=uuid4(), user_id=uuid4(), conversation_id=uuid4(),
                           run_id='r1', status='waiting')
    repo = Repo([turn])
    await service(repo, Harness({'r1': {'status': 'waiting', 'artifacts': []}})).reconcile_stale_turns()
    assert repo.completed == []


@pytest.mark.anyio
async def test_startup_marks_turn_interrupted_before_run_creation():
    turn=SimpleNamespace(id=uuid4(), user_id=uuid4(), conversation_id=uuid4(), run_id=None, status='routing')
    repo=Repo([turn]); await service(repo,Harness({})).reconcile_stale_turns()
    assert repo.completed[0][2]['error']=='interrupted_before_run_creation'


@pytest.mark.anyio
async def test_checkpoint_cleanup_is_audited_and_failure_remains_retryable():
    repo=Repo(); ok=Saver(); coordinator=service(repo,Harness({}),ok)
    conversation_id=uuid4(); assert await coordinator.cleanup_checkpoint(conversation_id)
    assert repo.marked==[conversation_id]
    assert repo.audit[-1][1]=='checkpoint_cleanup_succeeded'
    failed_repo=Repo(); assert not await service(failed_repo,Harness({}),Saver(True)).cleanup_checkpoint(conversation_id)
    assert failed_repo.marked==[]
    assert failed_repo.audit[-1][1]=='checkpoint_cleanup_failed'
    assert 'secret connection detail' not in str(failed_repo.audit[-1])


@pytest.mark.anyio
async def test_recovery_projects_newly_succeeded_run_and_redacts_projection_failure():
    class ResearchProjector:
        async def project_succeeded_run(self, *args):
            raise ValueError("Bearer secret-value-must-not-be-visible")

    turn = SimpleNamespace(id=uuid4(), user_id=uuid4(), conversation_id=uuid4(), run_id='r1', status='running')
    repo = Repo([turn]); bus = Bus()
    coordinator = ConversationService(
        repository=repo, harness=Harness({'r1': {'status': 'succeeded', 'artifacts': []}}),
        classifier=SimpleNamespace(), context_builder=SimpleNamespace(), memory_service=SimpleNamespace(),
        capabilities=SimpleNamespace(), event_bus=bus, projector=Projector(), responder=lambda *_: '',
        checkpointer=MemorySaver(), research_projector=ResearchProjector(),
    )
    await coordinator.reconcile_stale_turns()

    assert repo.completed[0][2]['status'] == 'succeeded'
    failed = [event for event in bus.events if event[3] == 'research_projection_failed']
    assert failed and failed[0][4] == {'error_type': 'ValueError'}


@pytest.mark.anyio
async def test_startup_retries_failed_projection_without_changing_succeeded_turn():
    class FlakyResearchProjector:
        def __init__(self): self.calls = 0
        async def project_succeeded_run(self, *_args):
            self.calls += 1
            if self.calls == 1: raise OSError("temporary database failure")
            return "projected"

    turn = SimpleNamespace(id=uuid4(), user_id=uuid4(), conversation_id=uuid4(), run_id='r2', status='succeeded')
    repo = Repo([])
    async def retries(): return [(turn.user_id, turn)]
    repo.list_research_projection_retries = retries
    bus, projection = Bus(), FlakyResearchProjector()
    coordinator = ConversationService(
        repository=repo, harness=Harness({'r2': {'status': 'succeeded', 'artifacts': []}}),
        classifier=SimpleNamespace(), context_builder=SimpleNamespace(), memory_service=SimpleNamespace(),
        capabilities=SimpleNamespace(), event_bus=bus, projector=Projector(), responder=lambda *_: '',
        checkpointer=MemorySaver(), research_projector=projection,
    )
    await coordinator._project_research(turn.user_id, turn.conversation_id, turn.id, turn.run_id)
    await coordinator.recover_on_startup()

    assert projection.calls == 2
    assert repo.completed == []
    assert [event[3] for event in bus.events].count('research_projection_failed') == 1
    assert [event[3] for event in bus.events].count('research_projected') == 1

@pytest.mark.anyio
async def test_startup_keeps_durable_pre_execution_question_waiting():
    turn=SimpleNamespace(id=uuid4(),user_id=uuid4(),conversation_id=uuid4(),run_id=None,status='waiting',execution_summary={'pending_input':{'id':'q'}})
    repo=Repo([turn])
    await service(repo,Harness({})).reconcile_stale_turns()
    assert turn.status=='waiting'

@pytest.mark.anyio
async def test_restart_continues_persisted_human_answer_before_run_creation():
    turn = SimpleNamespace(id=uuid4(), user_id=uuid4(), conversation_id=uuid4(),
        run_id=None, status='routing', execution_summary={
            '_intake_resume_pending': True,
            '_request_requirements': {'objective':'Original goal'},
            '_clarification_answers':[{'question':'Budget?', 'answer':'120000'}]})
    repo = Repo([turn]); coordinator = service(repo, Harness({}))
    continued = []
    async def intake(user_id, saved):
        continued.append((user_id, saved.execution_summary['_clarification_answers']))
    coordinator._process_task_intake = intake
    await coordinator.reconcile_stale_turns()
    await coordinator.jobs.wait(str(turn.id))
    assert continued == [(turn.user_id, [{'question':'Budget?', 'answer':'120000'}])]
    assert repo.completed == []

@pytest.mark.anyio
async def test_reconciliation_does_not_schedule_live_human_continuation_twice():
    import asyncio
    turn = SimpleNamespace(id=uuid4(), user_id=uuid4(), conversation_id=uuid4(),
        run_id=None, status='running', execution_summary={'_intake_resume_pending': True})
    coordinator = service(Repo([turn]), Harness({}))
    gate = asyncio.Event(); calls = []
    async def process(user_id, turn_id):
        calls.append(turn_id); await gate.wait()
    coordinator.process_turn = process
    await coordinator.reconcile_stale_turns()
    await asyncio.sleep(0)
    await coordinator.reconcile_stale_turns()
    gate.set(); await coordinator.jobs.wait(str(turn.id))
    assert calls == [turn.id]

@pytest.mark.anyio
async def test_restart_resumes_durable_run_answer_instead_of_leaving_queued_forever():
    turn=SimpleNamespace(id=uuid4(),user_id=uuid4(),conversation_id=uuid4(),run_id='r1',
        status='queued',execution_summary={'_run_resume':{'decision':{'q':'120000'}}})
    coordinator=service(Repo([turn]),Harness({'r1':{'status':'waiting','artifacts':[]}}))
    continued=[]
    async def finish(owner,saved,run_id,**kwargs): continued.append(kwargs)
    coordinator._finish_run=finish
    await coordinator.reconcile_stale_turns()
    await coordinator.jobs.wait(str(turn.id))
    assert continued==[{'resume':True,'decision':{'q':'120000'}}]

@pytest.mark.anyio
async def test_restart_resumes_running_checkpoint_without_reinjecting_a_new_answer():
    turn=SimpleNamespace(id=uuid4(),user_id=uuid4(),conversation_id=uuid4(),run_id='r1',
        status='running',execution_summary={})
    coordinator=service(Repo([turn]),Harness({'r1':{'status':'running','artifacts':[]}}))
    continued=[]
    async def finish(owner,saved,run_id,**kwargs): continued.append(kwargs)
    coordinator._finish_run=finish
    await coordinator.reconcile_stale_turns()
    await coordinator.jobs.wait(str(turn.id))
    assert continued==[{'resume':True,'decision':None}]

@pytest.mark.anyio
async def test_restart_requeues_durable_revision_before_run_creation():
    turn=SimpleNamespace(id=uuid4(),user_id=uuid4(),conversation_id=uuid4(),run_id=None,
        status='routing',execution_summary={'_request_requirements':{'objective':'Budget changed'},
        'revision_of':{'turn_id':str(uuid4())}})
    coordinator=service(Repo([turn]),Harness({})); continued=[]
    async def start(owner,saved): continued.append(saved.id)
    coordinator._start_persisted_task=start
    await coordinator.reconcile_stale_turns()
    await coordinator.jobs.wait(str(turn.id))
    assert continued==[turn.id]

@pytest.mark.anyio
async def test_superseding_update_wins_before_replaying_saved_approval_on_restart():
    turn=SimpleNamespace(id=uuid4(),user_id=uuid4(),conversation_id=uuid4(),run_id='r1',
        status='queued',execution_summary={'_superseded_by':str(uuid4()),'_run_resume':{'decision':{'q':'approve'}}})
    harness=Harness({'r1':{'status':'waiting','artifacts':[]}});stopped=[]
    def stop(run_id):stopped.append(run_id);harness.runs[run_id]['status']='cancelled'
    harness.request_stop=stop
    coordinator=service(Repo([turn]),harness);continued=[]
    async def finish(owner,saved,run_id,**kwargs):continued.append(kwargs)
    coordinator._finish_run=finish
    await coordinator.reconcile_stale_turns();await coordinator.jobs.wait(str(turn.id))
    assert stopped==['r1'] and continued==[{'inspect_only':True}]
    assert harness.execute_calls==[]
