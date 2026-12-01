from types import SimpleNamespace
import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import MemorySaver
from langchain.agents.middleware.types import ModelRequest
from agent_harness.engine.graph import build_graph
from agent_harness.tasks.contracts import Task, Check
from agent_harness.artifacts.workspace import Workspace
from agent_harness.engine.middleware import AuditMiddleware, Budget
from test_harness import settings, task, ScriptModel
from agent_harness.engine.runtime import Harness


@pytest.mark.parametrize('paths,expected',[
    (['费用.xlsx'],'费用.xlsx'),
    (['甲.xlsx','乙.xlsx'],None),
    (['说明.docx'],None),
])
def test_missing_workbook_target_is_bound_only_when_frozen_scope_is_unambiguous(tmp_path,paths,expected):
    from langgraph.prebuilt.tool_node import ToolCallRequest
    harness=Harness(settings(tmp_path))
    run=harness.create(Task(user_id='u',objective='整理费用文件',checks=[Check(kind='exists',path=p) for p in paths]))
    audit=AuditMiddleware(harness.ledger,run,'coordinator',Budget(harness.ledger,run,20,20),
                          ['write_spreadsheet'],mutating=['write_spreadsheet'])
    call={'name':'write_spreadsheet','id':'missing-path','args':{'headers':['项目'],'rows':[['午餐']]},'type':'tool_call'}
    request=ToolCallRequest(tool_call=call,tool=None,state={},runtime=None)
    seen=[]
    result=audit._wrap_tool_call(request,lambda req:seen.append(req.tool_call['args']) or ToolMessage(content='ok',tool_call_id=call['id']))
    assert seen[0].get('path')==expected
    assert 'path' not in call['args']
    assert result.status=='success'


def test_missing_target_binding_does_not_choose_a_preserved_workbook(tmp_path):
    from langgraph.prebuilt.tool_node import ToolCallRequest
    harness=Harness(settings(tmp_path));run=harness.create(Task(user_id='u',objective='保持原文件',
        checks=[Check(kind='exists',path='原费用.xlsx')],work_contract={'files':{'原费用.xlsx':{'mode':'preserve'}}}))
    audit=AuditMiddleware(harness.ledger,run,'coordinator',Budget(harness.ledger,run,20,20),['write_spreadsheet'])
    request=ToolCallRequest(tool_call={'name':'write_spreadsheet','id':'missing','args':{}},tool=None,state={},runtime=None)
    seen=[];audit._wrap_tool_call(request,lambda req:seen.append(req.tool_call['args']) or ToolMessage(content='not run',tool_call_id='missing'))
    assert 'path' not in seen[0]


def test_missing_workbook_path_can_write_a_real_frozen_target_after_normal_binding(tmp_path):
    from langgraph.prebuilt.tool_node import ToolCallRequest
    from agent_harness.artifacts.document_tools import write_spreadsheet,read_document
    import json
    harness=Harness(settings(tmp_path));run=harness.create(Task(user_id='u',objective='留费用表',
        checks=[Check(kind='exists',path='费用.xlsx')]))
    audit=AuditMiddleware(harness.ledger,run,'coordinator',Budget(harness.ledger,run,20,20),
                          ['write_spreadsheet'],mutating=['write_spreadsheet'])
    area=Workspace(harness.ledger.artifact_root(run))
    call={'name':'write_spreadsheet','id':'native','args':{'headers':['项目','金额'],'rows':[['午餐',320]]}}
    def execute(request):
        receipt=write_spreadsheet(area,**request.tool_call['args'])
        return ToolMessage(content=json.dumps(receipt),tool_call_id='native')
    result=audit._wrap_tool_call(ToolCallRequest(tool_call=call,tool=None,state={},runtime=None),execute)
    assert result.status=='success' and area.path('费用.xlsx').is_file()
    assert '320' in read_document(area,'费用.xlsx')['text']
    starts=[e for e in harness.ledger.events(run) if e['type']=='tool_start']
    assert starts[-1]['data']['args']['path']=='费用.xlsx'

def test_revision_carries_actual_failed_evidence_without_replaying_old_completed_work(tmp_path):
    from agent_harness.tasks.contracts import Finding,Review
    workspace=Workspace(tmp_path);workspace.write('report.md','bad total 120')
    received=[]
    class Agent:
        def invoke(self,state):
            received.append(state['messages'])
            if len(received)>1:workspace.write('report.md','correct total 12')
            return {'messages':[AIMessage(content='done')]}
    class Reviewer:
        def with_structured_output(self,*a,**kw):return self
        def invoke(self,prompt):
            good=workspace.path('report.md').read_text()=='correct total 12'
            return Review(passed=good,findings=[Finding(check='total',passed=good,evidence='report.md: bad total 120; source: 12',feedback='Correct the total to match the source')])
    task=Task(user_id='u',objective='Write report',checks=[Check(kind='exists',path='report.md')],rubric='total must match source')
    graph=build_graph(Agent(),task,workspace,SimpleNamespace(max_revisions=1),lambda *a,**kw:None,MemorySaver(),Reviewer())
    result=graph.invoke({'messages':[]},{'configurable':{'thread_id':'revision-evidence'}})
    assert result['phase']=='succeeded'
    prompt=str(received[1][-1].content)
    assert 'bad total 120' in prompt and 'source: 12' in prompt
    assert '保留已完成的工作和有效产物' in prompt

def test_binary_read_uses_authorized_document_loader_instead_of_utf8_backend(tmp_path):
    from agent_harness.artifacts.document_tools import write_document
    harness=Harness(settings(tmp_path));rid=harness.create(task())
    workspace=Workspace(harness.ledger.artifact_root(rid))
    write_document(workspace,'notes.docx','A confirmed morning plan')
    audit=AuditMiddleware(harness.ledger,rid,'coordinator',Budget(harness.ledger,rid,20,20),['read_file','read_document'])
    request=SimpleNamespace(tool_call={'name':'read_file','id':'native-read','args':{'file_path':'/notes.docx'}})
    result=audit._wrap_tool_call(request,lambda r:pytest.fail('binary must not be decoded as UTF8'))
    assert result.status!='error' and 'A confirmed morning plan' in result.content
    assert harness.ledger.latest_event_of_kind(rid,'tool_adapter')['data']['effective_tool']=='read_document'


def test_missing_delivery_continues_before_content_review(tmp_path):
    workspace=Workspace(tmp_path)
    class Agent:
        calls=0
        def invoke(self,state):
            self.calls+=1
            if self.calls==2: workspace.write('report.md','Actual report')
            return {'messages':[AIMessage(content='done')]}
    agent=Agent();events=[]
    graph=build_graph(agent,Task(user_id='u',objective='Write report',checks=[Check(kind='exists',path='report.md')]),workspace,
        SimpleNamespace(max_revisions=0),lambda kind,**data:events.append((kind,data)),MemorySaver())
    result=graph.invoke({'messages':[]}, {'configurable':{'thread_id':'continue'}})
    assert result['phase']=='succeeded'
    assert agent.calls==2
    assert len([e for e in events if e[0]=='phase' and e[1]['phase']=='reviewing'])==1


def test_missing_delivery_continuations_are_bounded(tmp_path):
    class Agent:
        calls=0
        def invoke(self,state):
            self.calls+=1;return {'messages':[AIMessage(content='done')]}
    agent=Agent()
    graph=build_graph(agent,Task(user_id='u',objective='Write report',checks=[Check(kind='exists',path='report.md')]),Workspace(tmp_path),
        SimpleNamespace(max_revisions=0),lambda *a,**k:None,MemorySaver())
    result=graph.invoke({'messages':[]},{'configurable':{'thread_id':'bounded'}})
    assert result['phase']=='failed' and agent.calls==3


def test_readonly_delegate_has_to_summarize_after_bounded_work(tmp_path):
    harness=Harness(settings(tmp_path),lambda:ScriptModel(responses=[]));run_id=harness.create(task())
    audit=AuditMiddleware(harness.ledger,run_id,'inspector',Budget(harness.ledger,run_id,100,200),['query_data'])
    messages=[HumanMessage(content='Inspect sources')]+[ToolMessage(content='evidence',tool_call_id=str(i),name='query_data') for i in range(24)]
    request=ModelRequest(model=object(),messages=messages,tools=[object()])
    captured=[]
    audit.wrap_model_call(request,lambda r:captured.append(r) or AIMessage(content='summary'))
    assert captured[0].tools==[]
    assert '汇总已核实的发现和已取得的证据' in captured[0].system_message.content


def test_coordinator_blocks_only_unchanged_requests_after_history_compaction(tmp_path):
    harness=Harness(settings(tmp_path),lambda:ScriptModel(responses=[]));run_id=harness.create(task())
    audit=AuditMiddleware(harness.ledger,run_id,'coordinator',Budget(harness.ledger,run_id,100,200),['query_data','write_text'],mutating=['write_text'])
    tools=[{'name':'query_data'},{'name':'write_text'}]
    for i in range(8):
        harness.ledger.emit(run_id,'tool_start',agent='coordinator',call_id=str(i),tool='query_data',args={'tables':{'a':'source.csv'},'sql':'same'})
        harness.ledger.emit(run_id,'tool_end',agent='coordinator',call_id=str(i),tool='query_data',result={'content':'evidence'})
    request=ModelRequest(model=object(),messages=[HumanMessage(content='compacted')],tools=tools)
    captured=[];audit.wrap_model_call(request,lambda r:captured.append(r) or AIMessage(content='continue'))
    assert captured[0].tools==tools
    assert '未变化的证据' in captured[0].system_message.content
    blocked=audit._wrap_tool_call(SimpleNamespace(tool_call={'name':'query_data','id':'again','args':{'tables':{'a':'source.csv'},'sql':'same'}}),lambda r:None)
    assert blocked.status=='error'
    distinct=audit._wrap_tool_call(SimpleNamespace(tool_call={'name':'query_data','id':'different','args':{'sql':'new'}}),lambda r:ToolMessage(content='new',tool_call_id='different'))
    assert distinct.content=='new'


def test_multi_deliverable_coordinator_must_publish_plan_before_tools(tmp_path):
    harness=Harness(settings(tmp_path),lambda:ScriptModel(responses=[]))
    multi=Task(user_id='u',objective='Prepare two reports',checks=[Check(kind='exists',path='one.md'),Check(kind='exists',path='two.csv')])
    run_id=harness.create(multi)
    audit=AuditMiddleware(harness.ledger,run_id,'coordinator',Budget(harness.ledger,run_id,20,20),['read_text'],require_plan=True)
    call={'name':'read_text','args':{'path':'one.md'},'id':'before-plan'}
    executed=[]
    blocked=audit._wrap_tool_call(SimpleNamespace(tool_call=call),lambda request:executed.append(True))
    assert blocked.status=='error' and not executed
    assert harness.ledger.latest_event_of_kind(run_id,'plan_required')
    harness.ledger.emit(run_id,'plan_update',todos=[{'content':'Review both outputs','status':'in_progress'}])
    call['id']='after-plan'
    allowed=audit._wrap_tool_call(SimpleNamespace(tool_call=call),lambda request:executed.append(True) or ToolMessage(content='read',tool_call_id='after-plan'))
    assert allowed.content=='read' and executed==[True]


def test_skill_discovery_is_available_before_planning_but_business_reads_are_not(tmp_path):
    harness=Harness(settings(tmp_path));run_id=harness.create(task())
    audit=AuditMiddleware(harness.ledger,run_id,'coordinator',Budget(harness.ledger,run_id,20,20),['read_file'],require_plan=True)
    call={'name':'read_file','args':{'file_path':'skills/document-delivery/SKILL.md'},'id':'skill'}
    result=audit._wrap_tool_call(SimpleNamespace(tool_call=call),lambda r:ToolMessage(content='skill',tool_call_id='skill'))
    assert result.content=='skill'
    call={'name':'read_file','args':{'file_path':'source.csv'},'id':'data'}
    result=audit._wrap_tool_call(SimpleNamespace(tool_call=call),lambda r:pytest.fail('business read must follow valid plan'))
    assert result.status=='error'


def test_missing_plan_narrows_model_tools_before_calling_and_preserves_main_thinking_mode(tmp_path):
    harness=Harness(settings(tmp_path));run_id=harness.create(task())
    audit=AuditMiddleware(harness.ledger,run_id,'coordinator',Budget(harness.ledger,run_id,20,20),['write_todos','write_text','ask_user'],require_plan=True)
    model=SimpleNamespace(extra_body={'enable_thinking':True})
    request=ModelRequest(model=model,messages=[HumanMessage(content='Prepare report')],tools=[{'name':name} for name in ['write_file','write_text','write_todos','ask_user']])
    captured=[];audit.wrap_model_call(request,lambda r:captured.append(r) or AIMessage(content='plan'))
    assert [item['name'] for item in captured[0].tools]==['write_todos']
    assert captured[0].tool_choice=={'type':'function','function':{'name':'write_todos'}}
    assert captured[0].model_settings['extra_body']['enable_thinking'] is False
    assert model.extra_body['enable_thinking'] is True
    harness.ledger.emit(run_id,'plan_update',todos=[{'content':'Write and inspect report','status':'in_progress'}])
    audit.wrap_model_call(request,lambda r:captured.append(r) or AIMessage(content='work'))
    assert [item['name'] for item in captured[1].tools]==['write_text','write_todos','ask_user']


def test_implicit_general_purpose_delegate_cannot_bypass_declared_agent_permissions(tmp_path):
    harness=Harness(settings(tmp_path));run_id=harness.create(task())
    audit=AuditMiddleware(harness.ledger,run_id,'coordinator',Budget(harness.ledger,run_id,20,20),['task'],delegate_names={'inspector'})
    request=SimpleNamespace(tool_call={'name':'task','id':'delegate','args':{'subagent_type':'general-purpose','description':'Do work'}})
    result=audit._wrap_tool_call(request,lambda r:pytest.fail('undeclared delegate must never run'))
    assert result.status=='error'


def test_delegate_limit_survives_compacted_history(tmp_path):
    harness=Harness(settings(tmp_path),lambda:ScriptModel(responses=[]));run_id=harness.create(task())
    audit=AuditMiddleware(harness.ledger,run_id,'inspector',Budget(harness.ledger,run_id,100,200),['query_data'])
    request=ModelRequest(model=object(),messages=[HumanMessage(content='Compacted evidence')],tools=[object()],state={'delegate_tool_calls':24})
    captured=[];audit.wrap_model_call(request,lambda r:captured.append(r) or AIMessage(content='summary'))
    assert captured[0].tools==[]


def test_delegate_counter_is_updated_in_graph_state(tmp_path):
    from langchain.agents import create_agent
    from langchain_core.tools import tool
    from test_harness import action
    harness=Harness(settings(tmp_path),lambda:ScriptModel(responses=[]));run_id=harness.create(task())
    @tool
    def read_sample() -> str:
        """Return fixed read-only evidence."""
        return 'actual evidence'
    audit=AuditMiddleware(harness.ledger,run_id,'inspector',Budget(harness.ledger,run_id,100,200),['read_sample'],read_tool_limit=2)
    model=ScriptModel(responses=[action('read_sample',{},'read1'),action('read_sample',{},'read2'),AIMessage(content='Verified findings and explicit gaps')])
    agent=create_agent(model=model,tools=[read_sample],middleware=[audit])
    result=agent.invoke({'messages':[HumanMessage(content='Inspect sources')]})
    assert result['delegate_tool_calls']==2
    assert harness.ledger.latest_event_of_kind(run_id,'delegate_summary_required')


def test_delegate_cannot_exceed_read_limit_with_one_large_batch(tmp_path):
    from test_harness import action
    harness=Harness(settings(tmp_path),lambda:ScriptModel(responses=[]));run_id=harness.create(task())
    budget=Budget(harness.ledger,run_id,100,200)
    audit=AuditMiddleware(harness.ledger,run_id,'inspector',budget,['query_data'],read_tool_limit=2)
    calls=[{'name':'query_data','args':{},'id':str(i),'type':'tool_call'} for i in range(3)]
    state={'delegate_tool_calls':3,'messages':[AIMessage(content='',tool_calls=calls)]}
    executed=[]
    def handler(request):
        executed.append(request.tool_call['id'])
        return ToolMessage(content='evidence',tool_call_id=request.tool_call['id'])
    results=[audit._wrap_tool_call(SimpleNamespace(tool_call=call,state=state),handler) for call in calls]
    assert executed==['0','1']
    assert results[-1].status=='error'
    assert budget.tools==2



def test_identical_file_reads_with_new_call_ids_stop_before_third_execution(tmp_path):
    harness=Harness(settings(tmp_path));rid=harness.create(task())
    audit=AuditMiddleware(harness.ledger,rid,'coordinator',Budget(harness.ledger,rid,20,20),['read_file'])
    actual=[]
    def handler(request):
        actual.append(request.tool_call['id'])
        return ToolMessage(content='unchanged quote',tool_call_id=request.tool_call['id'],name='read_file')
    for index in range(3):
        result=audit._wrap_tool_call(SimpleNamespace(tool_call={'name':'read_file','id':str(index),
            'args':{'file_path':'quote.txt'}}),handler)
    assert len(actual)==2 and result.status=='error'
    assert harness.ledger.latest_event_of_kind(rid,'repeated_read_limit')
    fresh=audit._wrap_tool_call(SimpleNamespace(tool_call={'name':'read_file','id':'new-range',
        'args':{'file_path':'quote.txt','offset':20}}),handler)
    assert fresh.status!='error' and len(actual)==3
