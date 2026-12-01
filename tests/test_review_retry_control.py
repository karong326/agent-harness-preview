from types import SimpleNamespace
from uuid import uuid4
import pytest
from agent_harness.conversations.service import ConversationService
from agent_harness.conversations.task_requirements import TaskRequirements


@pytest.mark.anyio
@pytest.mark.parametrize('entry',['submit_task','submit_turn'])
@pytest.mark.parametrize('word',['继续复核','继续','重试'])
async def test_plain_review_control_uses_same_run_without_model_route_or_task_allocation(entry,word):
    root=uuid4();source=SimpleNamespace(id=root,run_id='same-run',status='failed',execution_summary={})
    stopped=SimpleNamespace(id=uuid4(),run_id='cancelled-run',status='cancelled',question='继续复核',execution_summary={'task_of':{'turn_id':str(root)}})
    class Repository:
        async def list_owned_turns(self,*args):return [source,stopped]
        async def allocate_turn(self,*args,**kwargs):raise AssertionError('复核控制不能新建执行任务')
    service=object.__new__(ConversationService)
    service.repository=Repository();calls=[]
    service.harness=SimpleNamespace(inspect=lambda run:{'review_retryable':run=='same-run'})
    service._resolve_materials=lambda _,r:r
    async def active(*args):return None
    async def revise(*args,**kwargs):calls.append(args);return source
    service._active_work=active;service.revise_turn=revise
    if entry=='submit_task':result=await service.submit_task('u','c','id',TaskRequirements(objective=word))
    else:result=await service.submit_turn('u','c','id',word)
    assert result is source and len(calls)==1 and calls[0][2]==root


@pytest.mark.anyio
async def test_explicit_review_cannot_skip_a_newer_business_revision_for_an_old_failed_run():
    root=uuid4();old=SimpleNamespace(id=root,run_id='old',status='failed',execution_summary={})
    current=SimpleNamespace(id=uuid4(),run_id='new',status='cancelled',question='预算改成800',execution_summary={'task_of':{'turn_id':str(root)}})
    class Repository:
        async def list_owned_turns(self,*args):return [old,current]
    service=object.__new__(ConversationService);service.repository=Repository();calls=[]
    service.harness=SimpleNamespace(inspect=lambda run:{'review_retryable':run=='old'})
    async def active(*args):return None
    async def revise(*args,**kwargs):calls.append(args[2]);return current
    service._active_work=active;service.revise_turn=revise
    result=await service._submit_review_control('u','c','id',TaskRequirements(objective='继续复核'))
    assert result is current and calls==[current.id]


@pytest.mark.anyio
async def test_repeated_review_button_does_not_queue_another_attempt_behind_running_review():
    source=SimpleNamespace(id=uuid4(),run_id='same-run',status='failed')
    scheduled=[]
    class Repository:
        async def get_owned_turn(self,*args):return source
        async def set_turn_run(self,*args,**kwargs):source.status=kwargs['status']
    class Jobs:
        tasks={}
        async def wait(self,*args):pass
        def start_once(self,identity,job):scheduled.append(job)
    service=SimpleNamespace(repository=Repository(),jobs=Jobs(),harness=SimpleNamespace(inspect=lambda run:{'review_retryable':True},ledger=SimpleNamespace()),
        _resolve_materials=lambda owner,requirements:requirements,_finish_run=lambda *args,**kwargs:None)
    req=TaskRequirements(objective='重试内容复核',mode='task')
    first=await ConversationService._revise_turn_locked(service,'owner','conversation',source.id,uuid4(),req)
    second=await ConversationService._revise_turn_locked(service,'owner','conversation',source.id,uuid4(),req)
    assert first.id==second.id==source.id and len(scheduled)==1



@pytest.mark.anyio
@pytest.mark.parametrize('backend_status',['succeeded','failed_acceptance','cancelled'])
async def test_stale_review_button_reconciles_same_turn_and_never_replans(backend_status):
    source=SimpleNamespace(id=uuid4(),run_id='same-run',status='failed')
    projections=[]
    class Repository:
        async def get_owned_turn(self,*args):return source
    async def finish(*args,**kwargs):
        assert kwargs=={'inspect_only':True}
        projections.append(args);return source
    service=SimpleNamespace(repository=Repository(),
        harness=SimpleNamespace(inspect=lambda run:{'review_retryable':False,'status':backend_status}),
        _resolve_materials=lambda owner,requirements:requirements,_finish_run=finish)
    result=await ConversationService._revise_turn_locked(service,'owner','conversation',source.id,uuid4(),
        TaskRequirements(objective='重试内容复核',mode='task'))
    assert result is source and len(projections)==1
