from uuid import uuid4
import pytest
from agent_harness.conversations.service import TurnNotFound
from agent_harness.conversations.task_requirements import TaskRequirements
from test_conversation_service import ServiceRepository, HarnessSpy, build_service

@pytest.mark.anyio
async def test_stop_during_route_never_starts_run_or_overwrites_cancelled():
    import asyncio
    repo,harness=ServiceRepository(),HarnessSpy()
    entered,release=asyncio.Event(),asyncio.Event()
    async def delayed_route(payload):
        entered.set()
        await release.wait()
        return {'route':'execute','reason':'ready','capability':'generic_artifact'}
    service=build_service(repo,harness,route_provider=delayed_route)
    turn=await service.submit_turn(repo.user_id,repo.conversation.id,'cancel-routing','create a report')
    await entered.wait()
    await service.stop_turn(repo.user_id,repo.conversation.id,turn.id)
    release.set()
    await service.wait(turn.id)
    assert turn.status=='cancelled'
    assert not harness.created

def test_declared_deliveries_exclude_intermediate_workspace_files():
    from agent_harness.conversations.service import delivered_artifacts
    value={'task':{'checks':[{'path':'report.md'}]},'artifacts':[{'path':'report.md'},{'path':'workspace/report.md'},{'path':'input.csv'}]}
    assert delivered_artifacts(value)==[{'path':'report.md'}]

@pytest.mark.anyio
async def test_late_chat_answer_cannot_replace_stop():
    import asyncio
    repo,harness=ServiceRepository(),HarnessSpy()
    entered,release=asyncio.Event(),asyncio.Event()
    async def responder(*args):
        entered.set();await release.wait();return 'late answer'
    service=build_service(repo,harness,responder=responder)
    turn=await service.submit_turn(repo.user_id,repo.conversation.id,'late-response','hello','chat')
    await entered.wait()
    await service.stop_turn(repo.user_id,repo.conversation.id,turn.id)
    release.set();await service.wait(turn.id)
    assert turn.status=='cancelled'
    assert 'late answer' not in turn.answer

@pytest.fixture
def anyio_backend(): return 'asyncio'

class StopHarness(HarnessSpy):
    def request_stop(self, run_id):
        self.status='cancelled'
        return self.inspect(run_id)

@pytest.mark.anyio
@pytest.mark.parametrize('entry', ['turn', 'task'])
async def test_plain_retry_after_execution_failure_keeps_original_task_and_inputs(entry):
    repo, harness = ServiceRepository(), HarnessSpy()
    service = build_service(repo, harness)
    old = await repo.allocate_turn(repo.user_id, repo.conversation.id, 'failed-run', 'Analyse orders',
        execution_summary={'_request_requirements': TaskRequirements(objective='Analyse orders', mode='task',
            inputs={'orders.csv': 'id,amount\n1,20'}, outputs=[{'path': 'report.md'}]).model_dump()})
    old.run_id = 'oldrun'; old.status = 'failed'
    new = await service.submit_turn(repo.user_id, repo.conversation.id, 'retry-run', '重试') if entry == 'turn' else await service.submit_task(repo.user_id, repo.conversation.id, 'retry-run', TaskRequirements(objective='重试', mode='task'))
    await service.wait(new.id)
    assert harness.created[0].inputs == {'orders.csv': 'id,amount\n1,20'}
    assert 'Analyse orders' in harness.created[0].objective
    assert new.execution_summary['task_of']['turn_id'] == str(old.id)
    assert new.question == '重试'

@pytest.mark.anyio
async def test_stop_is_owner_scoped_and_waiting_turn_finishes_cancelled():
    repo, harness=ServiceRepository(), StopHarness(status='waiting')
    service=build_service(repo,harness)
    turn=await repo.allocate_turn(repo.user_id,repo.conversation.id,'one','work')
    turn.run_id=harness.create(TaskRequirements(objective='x',outputs=[{'path':'result.txt'}]).compile(repo.user_id))
    turn.status='waiting'
    with pytest.raises(TurnNotFound):
        await service.stop_turn(uuid4(), repo.conversation.id, turn.id)
    await service.stop_turn(repo.user_id, repo.conversation.id, turn.id)
    await service.wait(turn.id)
    assert turn.status=='cancelled'
    assert '已停止' in turn.answer
    assert not harness.executed

@pytest.mark.anyio
async def test_revision_keeps_first_new_requirements_and_only_original_inputs():
    repo,harness=ServiceRepository(),HarnessSpy()
    service=build_service(repo,harness)
    old=await repo.allocate_turn(repo.user_id,repo.conversation.id,'old','old goal',
        execution_summary={'_request_requirements': {'inputs':{'source.txt':'original'}}})
    old.run_id='oldrun';old.status='succeeded'
    new=await service.revise_turn(repo.user_id,repo.conversation.id,old.id,'new',
        TaskRequirements(objective='new goal',mode='task',outputs=[{'path':'result.txt','condition':'exact','expected':'new'}]))
    await service.wait(new.id)
    again=await service.revise_turn(repo.user_id,repo.conversation.id,old.id,'new',
        TaskRequirements(objective='changed retry',mode='task',outputs=[{'path':'wrong.txt'}]))
    assert again.id==new.id
    assert harness.created[0].inputs=={'source.txt':'original'}
    assert 'new goal' in harness.created[0].objective
    assert len(harness.created)==1
    assert new.execution_summary['revision_of']['turn_id']==str(old.id)
    assert new.execution_summary['task_of']['turn_id']==str(old.id)
    assert 'old goal' in harness.created[0].objective
    assert new.question=='new goal'

@pytest.mark.anyio
async def test_invalid_merged_revision_does_not_stop_active_original():
    repo,harness=ServiceRepository(),StopHarness(status='waiting')
    service=build_service(repo,harness)
    old=await repo.allocate_turn(repo.user_id,repo.conversation.id,'old','old goal',
        execution_summary={'_request_requirements': {'inputs':{'../bad.txt':'original'}}})
    old.run_id='oldrun';old.status='waiting'
    with pytest.raises(ValueError):
        await service.revise_turn(repo.user_id,repo.conversation.id,old.id,'new',
            TaskRequirements(objective='new goal',mode='task',outputs=[{'path':'result.txt'}]))
    assert harness.status=='waiting'
    assert old.status=='waiting'
    assert not harness.created

@pytest.mark.anyio
async def test_revision_inherits_actual_run_human_answers_but_not_approvals():
    repo, harness = ServiceRepository(), HarnessSpy()
    coordinator = build_service(repo, harness)
    old = await repo.allocate_turn(repo.user_id, repo.conversation.id, 'old-human', 'Analyse stock')
    old.run_id = 'oldrun'; old.status = 'succeeded'
    harness.ledger.rows['oldrun'] = [
        {'id':1,'type':'human_response','data':{'request_type':'question','question':'Budget?', 'decision':'120000'}},
        {'id':2,'type':'human_response','data':{'request_type':'tool_approval','decision':'approve'}},
    ]
    revised = await coordinator.revise_turn(repo.user_id, repo.conversation.id, old.id, 'rev-human',
        TaskRequirements(objective='Add 20% scenario', mode='task', outputs=[{'path':'report.md'}]))
    await coordinator.wait(revised.id)
    assert 'Budget?' in harness.created[0].objective
    assert '120000' in harness.created[0].objective
    assert 'approve' not in harness.created[0].objective

@pytest.mark.anyio
async def test_running_update_is_persisted_before_original_is_stopped():
    repo=ServiceRepository()
    class OrderedHarness(StopHarness):
        def request_stop(self,run_id):
            assert (repo.conversation.id,'saved-update') in repo.requests
            return super().request_stop(run_id)
    harness=OrderedHarness(status='waiting');coordinator=build_service(repo,harness)
    old=await repo.allocate_turn(repo.user_id,repo.conversation.id,'old','Original work',
        execution_summary={'_request_requirements':{'inputs':{'source.txt':'original'}}})
    old.run_id='oldrun';old.status='waiting'
    updated=await coordinator.revise_turn(repo.user_id,repo.conversation.id,old.id,'saved-update',
        TaskRequirements(objective='Budget reduced',mode='task',outputs=[{'path':'report.md'}]))
    await coordinator.wait(updated.id)
    assert old.status=='cancelled'
    assert updated.execution_summary['task_of']['turn_id']==str(old.id)

@pytest.mark.anyio
async def test_rapid_updates_chain_after_latest_saved_revision_and_keep_both_changes():
    repo,harness=ServiceRepository(),HarnessSpy();coordinator=build_service(repo,harness)
    old=await repo.allocate_turn(repo.user_id,repo.conversation.id,'old','Original work',
        execution_summary={'_request_requirements':{'inputs':{'source.txt':'original'}}})
    old.run_id='oldrun';old.status='succeeded'
    # Simulate queued work not yet scheduled: durable records are sufficient to
    # order the second update, without relying on the process-local job map.
    coordinator.jobs.start_once=lambda *args:None
    first=await coordinator.revise_turn(repo.user_id,repo.conversation.id,old.id,'first',
        TaskRequirements(objective='Budget 120000',mode='task',outputs=[{'path':'report.md'}]))
    second=await coordinator.revise_turn(repo.user_id,repo.conversation.id,old.id,'second',
        TaskRequirements(objective='S03 delayed',mode='task'))
    assert second.execution_summary['revision_of']['turn_id']==str(first.id)
    assert second.execution_summary['task_of']['turn_id']==str(old.id)
    raw=second.execution_summary['_request_requirements']
    assert 'Budget 120000' in raw['objective'] and 'S03 delayed' in raw['objective']
    assert raw['inputs']=={'source.txt':'original'}
    assert raw['outputs'][0]['path']=='report.md'

@pytest.mark.anyio
async def test_superseded_planning_cannot_start_any_tools():
    from agent_harness.tasks.contracts import Task,Check
    repo,harness=ServiceRepository(),HarnessSpy();coordinator=build_service(repo,harness)
    old=await repo.allocate_turn(repo.user_id,repo.conversation.id,'preempt','Original',execution_summary={'_superseded_by':str(uuid4())})
    result=await coordinator._execute_submitted_task(repo.user_id,old,Task(user_id=str(repo.user_id),objective='Original',checks=[Check(kind='exists',path='report.md')]))
    assert result.status=='cancelled'
    assert not harness.created and not harness.executed


def test_revision_preserves_accepted_answer_before_worker_consumes_receipt():
    from types import SimpleNamespace
    repo, harness = ServiceRepository(), HarnessSpy()
    service = build_service(repo, harness)
    harness.ledger.latest_event_of_kind = lambda *args: {'data':{'requests':[
        {'id':'q1','value':{'type':'question','question':'Budget?'}},
        {'id':'a1','value':{'type':'tool_approval','question':'Write?'}}]}}
    turn = SimpleNamespace(run_id='oldrun',question='Analyse inventory',execution_summary={
        '_run_resume':{'decision':{'q1':'120000','a1':'approve'}}})
    objective = service._revision_question(turn)
    assert 'Budget?' in objective and '120000' in objective
    assert 'approve' not in objective
    harness.ledger.rows['oldrun'] = [{'id':1,'type':'human_response','data':{
        'request_type':'question','question':'Budget?','decision':'120000'}}]
    assert service._revision_question(turn).count('120000') == 1


@pytest.mark.anyio
@pytest.mark.parametrize("related", [True,False])
async def test_explicit_outputs_preserve_model_selected_prior_task_context(related):
    from agent_harness.conversations.contracts import ConversationContext,DisplayTurn
    repo,harness=ServiceRepository(),HarnessSpy()
    old=await repo.allocate_turn(repo.user_id,repo.conversation.id,'old-context','Original procurement',execution_summary={
      '_request_requirements':TaskRequirements(objective='Original procurement; no purchasing',inputs={'quotes.csv':'amount\n12\n'},outputs=[{'path':'old.md'}]).model_dump()})
    old.status='failed'
    def relation(payload):
        assert payload['mode']=='auto'
        return {'route':'execute','reason':'Retry original task','capability':'generic_artifact','task_turn_id':str(old.id) if related else None}
    service=build_service(repo,harness,route_provider=relation)
    class Context:
        async def build(self,*args):return ConversationContext(current_work=DisplayTurn(id=old.id,turn_number=old.turn_number,question=old.question,answer=None,status='failed',task_requirements={'inputs':['quotes.csv']}))
    service.context_builder=Context()
    new=await service.submit_task(repo.user_id,repo.conversation.id,'explicit-update',TaskRequirements(objective='Retry with revised output',outputs=[{'path':'new.md'}],mode='task'))
    await service.wait(new.id)
    assert harness.created[0].inputs==({'quotes.csv':'amount\n12\n'} if related else {})
    assert ('Original procurement; no purchasing' in harness.created[0].objective) is related
    assert harness.created[0].checks[0].path=='new.md'
    if related:
        assert new.execution_summary['task_of']['turn_id']==str(old.id)
    else:
        assert not new.execution_summary.get('task_of')
