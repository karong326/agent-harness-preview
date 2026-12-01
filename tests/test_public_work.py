"""Public narration is explicit, source-linked, persisted, and never success authority."""
import pytest
from langchain_core.messages import AIMessage
from agent_harness.engine.runtime import Harness
from agent_harness.tooling.builtin import build_tools
from agent_harness.artifacts.workspace import Workspace
from agent_harness.conversations.service import run_delivery
from test_harness import settings, task, action, ScriptModel


def test_report_after_a_long_execution_is_not_lost_to_event_page_limit(tmp_path):
    harness=Harness(settings(tmp_path))
    run=harness.create(task())
    with harness.ledger.connect() as db:
        db.executemany("INSERT INTO events(run_id,kind,payload,created) VALUES(?,?,?,?)",
                       [(run,'token','{"content":"private"}','2026-10-09')]*1100)
    harness.ledger.emit(run,'phase',phase='executing')
    harness.ledger.emit(run,'public_report',summary='最新结果',limitations=[])
    harness.ledger.status(run,'succeeded')
    assert harness.inspect(run)['public_report']['summary']=='最新结果'
    harness.ledger.emit(run,'phase',phase='executing')
    assert harness.inspect(run)['public_report'] is None


def test_public_report_is_explicit_and_survives_reopen(tmp_path):
    model=ScriptModel(responses=[
        action('write_text',{'path':'result.txt','content':'accepted'},'write'),
        action('publish_result',{'summary':'已写入约定内容。','limitations':['仅核对指定内容。']},'report'),
        AIMessage(content='PRIVATE_INTERNAL_FINAL'),
    ])
    harness=Harness(settings(tmp_path),lambda:model)
    run=harness.create(task())
    result=harness.execute(run)
    assert result['public_report']['summary']=='已写入约定内容。'
    assert '仅核对指定内容' in run_delivery(result)
    assert 'PRIVATE_INTERNAL_FINAL' not in run_delivery(result)
    assert Harness(settings(tmp_path)).inspect(run)['public_report']==result['public_report']


def test_failed_revision_cannot_deliver_a_previous_report(tmp_path):
    model=ScriptModel(responses=[
        action('publish_result',{'summary':'旧结论','limitations':[]},'old'), AIMessage(content='done'),
        action('write_text',{'path':'result.txt','content':'accepted'},'fix'), AIMessage(content='private'),
    ])
    harness=Harness(settings(tmp_path,max_revisions=1),lambda:model)
    run=harness.create(task())
    result=harness.execute(run)
    assert result['status']=='succeeded'
    assert result['public_report']['source']=='artifact_readback'
    assert 'accepted' in result['public_report']['summary']
    assert 'private' not in result['public_report']['summary']
    assert '旧结论' not in run_delivery(result)


def test_public_step_requires_a_real_plan_and_existing_evidence(tmp_path):
    harness=Harness(settings(tmp_path))
    run=harness.create(task())
    workspace=Workspace(harness.ledger.artifact_root(run))
    tools={t.name:t for t in build_tools(settings(tmp_path),workspace,harness.ledger,'alice',run)}
    with pytest.raises(ValueError,match='计划'):
        tools['publish_work'].invoke({'step':1,'summary':'发现两条记录','artifacts':[]})
    plan=harness.ledger.emit(run,'plan_update',todos=[{'content':'核对资料','status':'in_progress'}])
    with pytest.raises(ValueError):
        tools['publish_work'].invoke({'step':2,'summary':'错误关联','artifacts':[]})
    with pytest.raises(ValueError):
        tools['publish_work'].invoke({'step':1,'summary':'不存在的交付','artifacts':['missing.txt']})
    workspace.write('result.txt','accepted')
    workspace.write('.harness/internal.json','private')
    for path in ['.harness\\internal.json','/.harness/internal.json','.HARNESS/internal.json']:
        with pytest.raises(ValueError):
            tools['publish_work'].invoke({'step':1,'summary':'内部路径不属于证据','artifacts':[path]})
    tools['publish_work'].invoke({'step':1,'summary':'核对了约定内容','artifacts':['result.txt']})
    event=harness.ledger.latest_event_of_kind(run,'work_update')['data']
    assert event['step']['title']=='核对资料'
    assert event['step']['plan_event_id']==plan['id']
    assert event['artifacts']==['result.txt']
    assert harness.inspect(run)['status']=='created'
