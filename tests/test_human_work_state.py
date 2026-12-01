from types import SimpleNamespace
import pytest
from agent_harness.tasks.contracts import Task,Check
from agent_harness.infrastructure.storage import Ledger
from agent_harness.tasks.work_contract import merge_contract,install_file_policy
from agent_harness.artifacts.workspace import Workspace


def setup_run(tmp_path,kind='question'):
    inputs={'报价.csv':'项目,数量,单价\n午餐,8,35\n'}
    contract=merge_contract({},'先做安排',{'requirements':[{'topic':'安排','quote':'先做安排'}],
        'file_changes':[{'path':'安排.md','mode':'create','quote':'先做安排'}]},[],source_inputs=inputs)
    task=Task(user_id='owner',objective='做活动安排',inputs=inputs,checks=[Check(kind='exists',path='安排.md')],work_contract=contract)
    ledger=Ledger(tmp_path);rid='b'*32
    ledger.create(rid,task.model_dump(mode='json',by_alias=True),{})
    area=Workspace(ledger.artifact_root(rid));area.write('报价.csv',inputs['报价.csv'])
    ledger.status(rid,'waiting');ledger.emit(rid,'interrupt',requests=[{'id':'q','value':{'type':kind,'question':'确定多少人？'}}])
    return SimpleNamespace(ledger=ledger),rid,task,area


@pytest.mark.anyio
async def test_answer_updates_shared_state_once_and_refreshes_only_derived_view(tmp_path):
    from agent_harness.tasks.work_state import synchronize_human_state,active_task,refresh_source_views
    harness,rid,task,area=setup_run(tmp_path);calls=[]
    install_file_policy(area,task.work_contract)
    async def provider(payload):
        calls.append(payload)
        return {'outputs':[{'path':'安排.md'}],'work_delta':{
            'requirements':[{'topic':'人数','quote':'10人'}],
            'source_updates':[{'table':'报价.csv','column':'数量','where':{'项目':'午餐'},'value':'10','quote':'10人'}]}}
    provider.supports_source_updates=True
    for _ in range(2):await synchronize_human_state(harness,provider,'owner',rid,{'q':'10人'})
    updated=active_task(task,harness.ledger,rid)
    assert len(calls)==1 and len(updated.work_contract['source_updates'])==1
    assert updated.work_contract['files']==task.work_contract['files']
    refresh_source_views(updated,area)
    assert '午餐,10,35' in area.path('current-sources/报价.csv').read_text(encoding='utf-8')
    assert '午餐,8,35' in area.path('报价.csv').read_text(encoding='utf-8')
    assert harness.ledger.run(rid)['task']['work_contract']==task.work_contract
    with pytest.raises(PermissionError):area.write('current-sources/报价.csv','changed')
    area.write('安排.md','暂存成果')
    digest_before=area.describe(area.path('安排.md'))['sha256']
    harness.ledger.emit(rid,'interrupt',requests=[{'id':'q2','value':{'type':'question','question':'人数后来有变吗？'}}])
    async def revised(payload):
        result=await provider(payload)
        result['work_delta']['requirements'][0]['quote']='12人'
        result['work_delta']['source_updates'][0].update(value='12',quote='12人')
        return result
    revised.supports_source_updates=True
    await synchronize_human_state(harness,revised,'owner',rid,{'q2':'12人'})
    refresh_source_views(active_task(task,harness.ledger,rid),area)
    assert '午餐,12,35' in area.path('current-sources/报价.csv').read_text(encoding='utf-8')
    assert area.describe(area.path('安排.md'))['sha256']==digest_before
    with pytest.raises(PermissionError):area.write('current-sources/报价.csv','changed')
    twice=active_task(active_task(task,harness.ledger,rid),harness.ledger,rid)
    assert twice.work_contract['source_updates'][0]['value']=='12'
    from agent_harness.validation.checks import verify
    assert verify(twice,area,SimpleNamespace(),lambda *a,**k:None,ledger=harness.ledger,run_id=rid).passed


@pytest.mark.anyio
async def test_approval_does_not_trigger_fact_planning(tmp_path):
    from agent_harness.tasks.work_state import synchronize_human_state
    harness,rid,_,_=setup_run(tmp_path,'tool_approval')
    async def provider(payload):raise AssertionError('审批无需规划')
    provider.supports_source_updates=True
    await synchronize_human_state(harness,provider,'owner',rid,{'q':'approve'})
    assert harness.ledger.latest_event_of_kind(rid,'work_contract_updated') is None


@pytest.mark.anyio
async def test_failed_state_sync_retains_answer_without_resuming_stale_execution(tmp_path):
    from agent_harness.tasks.work_state import synchronize_human_state
    harness,rid,task,area=setup_run(tmp_path)
    async def provider(payload):raise ConnectionError('offline')
    provider.supports_source_updates=True
    with pytest.raises(ConnectionError):await synchronize_human_state(harness,provider,'owner',rid,{'q':'10人'})
    assert harness.ledger.latest_event_of_kind(rid,'human_response')['data']['decision']=='10人'
    assert harness.ledger.run(rid)['status']=='waiting'
    assert harness.ledger.latest_event_of_kind(rid,'work_contract_updated') is None
    assert not area.path('安排.md').exists()


@pytest.mark.anyio
async def test_human_sync_cannot_expand_output_scope_or_read_other_user(tmp_path):
    from agent_harness.tasks.work_state import synchronize_human_state
    harness,rid,_,_=setup_run(tmp_path)
    async def provider(payload):return {'outputs':[{'path':'安排.md'},{'path':'额外.md'}],
        'work_delta':{'requirements':[{'topic':'人数','quote':'10人'}]}}
    provider.supports_source_updates=True
    with pytest.raises(PermissionError):await synchronize_human_state(harness,provider,'other',rid,{'q':'10人'})
    with pytest.raises(ValueError,match='交付'):await synchronize_human_state(harness,provider,'owner',rid,{'q':'10人'})
    assert harness.ledger.latest_event_of_kind(rid,'work_contract_updated') is None
