from types import SimpleNamespace
import pytest
from agent_harness.engine.agent import build_agent
from agent_harness.engine.middleware import HarnessContextMiddleware,AuditMiddleware
from agent_harness.infrastructure.storage import Ledger
from agent_harness.artifacts.workspace import Workspace
from test_harness import settings,ScriptModel


def assembled(tmp_path,monkeypatch,paths,*,contract=True):
    rid='a'*32;ledger=Ledger(tmp_path/'runtime')
    task={'user_id':'u','objective':'整理方案','checks':[{'kind':'exists','path':p} for p in paths]}
    if contract:task['work_contract']={'files':{p:{'mode':'create'} for p in paths}}
    ledger.create(rid,task,{})
    names=['read_text','write_text','write_document','write_spreadsheet','query_data','export_query']
    tools=[SimpleNamespace(name=n,metadata={}) for n in names];calls={}
    monkeypatch.setattr('agent_harness.engine.agent.create_agent',lambda **kw:calls.update(child=kw) or object())
    monkeypatch.setattr('agent_harness.engine.agent.create_deep_agent',lambda **kw:calls.update(parent=kw) or object())
    configuration=settings(tmp_path,agents=[{'name':'worker','description':'处理部分工作','instructions':'完成被委派的部分','tools':names}])
    build_agent(configuration,Workspace(ledger.artifact_root(rid)),ledger,rid,tools,[],SimpleNamespace(),ScriptModel(responses=[]))
    return calls


def test_worker_receives_same_authoritative_contract_middleware_as_parent(tmp_path,monkeypatch):
    calls=assembled(tmp_path,monkeypatch,['报告.md','明细.csv'])
    assert any(isinstance(m,HarnessContextMiddleware) for m in calls['child']['middleware'])
    assert 'work_contract.constraints' in calls['child']['system_prompt']


@pytest.mark.parametrize('paths,expected',[
    (['报告.md','明细.csv'],set()),
    (['报告.docx'],{'write_document'}),
    (['报告.md','明细.xlsx'],{'write_spreadsheet'}),
    (['报告.pdf','明细.xlsx'],{'write_document','write_spreadsheet'}),
])
def test_native_writers_match_frozen_outputs_in_parent_and_worker(tmp_path,monkeypatch,paths,expected):
    calls=assembled(tmp_path,monkeypatch,paths)
    for role in ('parent','child'):
        names={t.name for t in calls[role]['tools']}
        assert names&{'write_document','write_spreadsheet'}==expected
        assert {'write_text','query_data','export_query'}<=names
        audit=next(m for m in calls[role]['middleware'] if isinstance(m,AuditMiddleware))
        assert audit.allowed&{'write_document','write_spreadsheet'}==expected


def test_uncontracted_legacy_task_retains_its_existing_writer_capabilities(tmp_path,monkeypatch):
    calls=assembled(tmp_path,monkeypatch,['报告.md'],contract=False)
    assert {'write_document','write_spreadsheet'}<={t.name for t in calls['parent']['tools']}


def test_preserved_native_file_does_not_enable_rewriting_it_or_expand_readonly_tools():
    from agent_harness.engine.agent import delivery_tool_names
    task={'work_contract':{'files':{'旧稿.docx':{'mode':'preserve'},'明细.csv':{'mode':'create'}}}}
    assert delivery_tool_names(task,{'read_text','write_document','write_spreadsheet','write_text'})=={'read_text','write_text'}
    assert delivery_tool_names(task,{'read_text','query_data'})=={'read_text','query_data'}
