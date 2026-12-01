import json
import pytest


def test_revision_archive_receipt_checks_actual_files_not_only_history_metadata(tmp_path):
    import hashlib
    from agent_harness.infrastructure.storage import Ledger
    from agent_harness.validation.checks import review_operation_evidence
    ledger=Ledger(tmp_path/'runtime');rid='e'*32
    ledger.create(rid,{'user_id':'u','objective':'旧稿归档，最终版不变'}, {})
    workspace=Workspace(ledger.artifact_root(rid))
    path='prior-drafts/old/草稿.md';workspace.write(path,'旧稿')
    digest=hashlib.sha256('旧稿'.encode()).hexdigest()
    ledger.emit(rid,'revision_history',source_run_id='old',artifacts=[{'path':path,'sha256':digest,'bytes':6}])
    evidence=review_operation_evidence(ledger,rid,workspace)
    archive=next(item for item in evidence if item['type']=='revision_history')
    assert archive['artifacts'][0]['status']=='verified'
    workspace.write(path,'被修改')
    assert next(item for item in review_operation_evidence(ledger,rid,workspace) if item['type']=='revision_history')['artifacts'][0]['status']=='mismatch'
    workspace.path(path).unlink()
    assert next(item for item in review_operation_evidence(ledger,rid,workspace) if item['type']=='revision_history')['artifacts'][0]['status']=='missing'


def test_review_file_operations_include_actual_outcome_and_remaining_original(tmp_path):
    from agent_harness.infrastructure.storage import Ledger
    from agent_harness.validation.checks import review_operation_evidence
    ledger = Ledger(tmp_path / 'runtime')
    rid = 'f' * 32
    ledger.create(rid, {'user_id': 'u', 'objective': '归档草稿'}, {})
    workspace = Workspace(ledger.artifact_root(rid))
    workspace.write('draft.md', '草稿')
    ledger.emit(rid, 'tool_start', agent='coordinator', call_id='copy',
                tool='write_text', args={'path': 'archive/draft.md', 'content': 'private body'})
    ledger.emit(rid, 'tool_end', agent='coordinator', call_id='copy', tool='write_text', failed=False)
    ledger.emit(rid, 'tool_start', agent='coordinator', call_id='archive',
                tool='archive_file', args={'path': 'draft.md'})
    ledger.emit(rid, 'tool_end', agent='coordinator', call_id='archive', tool='archive_file', failed=True)
    evidence = review_operation_evidence(ledger, rid, workspace)
    assert [item['tool'] for item in evidence] == ['write_text', 'archive_file']
    assert evidence[1]['status'] == 'failed'
    assert evidence[1]['files']['draft.md'] == 'present'
    assert 'private body' not in str(evidence)

def test_review_receives_durable_answers_after_message_history_is_compacted(tmp_path):
    from agent_harness.infrastructure.storage import Ledger
    ledger=Ledger(tmp_path/'runtime');rid='b'*32
    task=Task(user_id='u',objective='Make an event plan',checks=[Check(kind='exists',path='report.md')],rubric='Check current confirmed requirements')
    ledger.create(rid,task.model_dump(mode='json'),{})
    ledger.record_human_response(rid,request_id='q',request_type='question',question='When?',decision='Morning only, finish after lunch')
    workspace=Workspace(ledger.artifact_root(rid));workspace.write('report.md','Morning plan')
    payloads=[]
    class Reviewer:
        def with_structured_output(self,*a,**kw):return self
        def invoke(self,prompt):
            payloads.append(json.loads(prompt.split('\n',1)[1]))
            return Review(passed=True,findings=[Finding(check='schedule',passed=True,evidence='Morning plan')])
    verify(task,workspace,SimpleNamespace(),lambda *a,**k:None,Reviewer(),[],ledger=ledger,run_id=rid)
    assert payloads[0]['human_inputs']==[{'question':'When?','answer':'Morning only, finish after lunch'}]

def test_review_evidence_reuses_unused_budget_to_avoid_truncating_small_deliveries():
    from agent_harness.validation.checks import review_inputs
    inputs={'plan.docx':'a'*788,'budget.xlsx':'b'*4314}
    result=review_inputs(inputs,7405)
    assert list(result)==list(inputs)
    assert all(not item['truncated'] for item in result.values())
    assert result['budget.xlsx']['content']==inputs['budget.xlsx']

def test_review_evidence_still_bounds_long_inputs_and_keeps_both_boundaries():
    from agent_harness.validation.checks import review_inputs
    result=review_inputs({'large':'A'*10000+'Z','small':'tiny'},100)
    assert not result['small']['truncated']
    assert result['large']['truncated']
    assert result['large']['content'].startswith('A') and result['large']['content'].endswith('Z')
    assert len(result['large']['content'])<150

@pytest.mark.parametrize('amount,passed',[(None,True),(0,False)])
def test_native_workbook_pending_unknown_amount_cannot_be_silently_zero(tmp_path,amount,passed):
    from agent_harness.artifacts.document_tools import write_spreadsheet
    w=Workspace(tmp_path)
    write_spreadsheet(w,'budget.xlsx',['项目','单价','数量','金额(元)','状态'],
        [['午餐',32,10,320,'quoted'],['打印',None,10,amount,'pending'],['可选道具',80,1,None,'idea']])
    task=Task(user_id='u',objective='整理费用',checks=[Check(kind='exists',path='budget.xlsx')],rubric='未知费用不得当成零')
    class Reviewer:
        def with_structured_output(self,*args,**kwargs):return self
        def invoke(self,prompt):return {'passed':True,'findings':[{'check':'费用','passed':True,'evidence':'32*10=320','feedback':''}]}
    result=verify(task,w,SimpleNamespace(),lambda *a,**k:None,Reviewer())
    arithmetic=next(f for f in result.findings if f.check=='table:arithmetic:budget.xlsx')
    assert arithmetic.passed is passed
    assert result.passed is passed

@pytest.mark.parametrize('feedback',['午餐费用计算正确：35 * 10 = 350元。',
    '350+200+150=700，与预算900相比剩余200元，算术无误。',
    '日期留空，符合草稿性质。'])
def test_failed_arithmetic_with_only_correct_feedback_repairs_review_not_artifact(feedback):
    from agent_harness.validation.checks import invoke_review
    calls=[]; events=[]
    class Reviewer:
        def with_structured_output(self,schema):return self
        def invoke(self,prompt):
            calls.append(prompt)
            return {'passed':len(calls)>1,'findings':[{'check':'午餐费用','passed':len(calls)>1,
                'evidence':'35 * 10 = 350元','feedback':feedback}]}
    result=invoke_review(Reviewer(),'Review\n'+json.dumps({'objective':'核对预算'}),lambda kind,**kw:events.append(kind))
    assert result.passed and len(calls)==2 and [event for event in events if event not in {'review_call_started','review_call_finished'}]==['review_retry']

def test_correct_subcalculation_with_observed_failure_is_not_overridden():
    from agent_harness.validation.checks import invoke_review
    class Reviewer:
        def with_structured_output(self,schema):return self
        def invoke(self,prompt):
            return {'passed':False,'findings':[{'check':'预算','passed':False,'evidence':'350+200+150=700；总计800',
                'feedback':'午餐费用计算正确，但总计800元与明细700元不一致。'}]}
    assert not invoke_review(Reviewer(),'Review\n'+json.dumps({'objective':'核对预算'}),lambda *a,**k:None).passed


def test_contradictory_review_repairs_the_judgment_instead_of_replaying_artifacts():
    from agent_harness.validation.checks import invoke_review
    calls=[]
    class Reviewer:
        def with_structured_output(self,schema):return self
        def invoke(self,prompt):
            calls.append(prompt)
            return {'passed':len(calls)>1,'findings':[{'check':'金额','passed':len(calls)>1,'evidence':'350+200+150=700，余额200。','feedback':'通过'}]}
    result=invoke_review(Reviewer(),'Review\n'+json.dumps({'objective':'核对金额'}),lambda *a,**k:None)
    assert result.passed and len(calls)==2


def test_pdf_semantic_tag_absence_is_not_accepted_as_proof_of_missing_drawn_table(tmp_path):
    from agent_harness.artifacts.document_tools import write_document
    w=Workspace(tmp_path);write_document(w,'budget.pdf','# 预算\n| 项目 | 金额 |\n| --- | --- |\n| 午餐 | 350 |')
    calls=[]
    class Reviewer:
        def with_structured_output(self,schema):return self
        def invoke(self,prompt):
            calls.append(prompt)
            if len(calls)==1:
                return Review(passed=False,findings=[Finding(check='PDF排版',passed=False,evidence='无表格语义对象，纯文本',feedback='重做表格')])
            return Review(passed=True,findings=[Finding(check='实际内容',passed=True,evidence='午餐350；实际绘图线段存在，不能从纯文本预览否定网格。',feedback='')])
    result=verify(Task(user_id='u',objective='费用表',checks=[Check(kind='exists',path='budget.pdf')],rubric='核对费用和表格'),w,SimpleNamespace(),lambda *a,**k:None,Reviewer())
    assert result.passed and len(calls)==2

def test_empty_review_repairs_evaluation_without_replaying_work():
    from agent_harness.validation.checks import invoke_review
    calls=[]; events=[]
    class EmptyOnce:
        def with_structured_output(self,schema): return self
        def invoke(self,prompt):
            calls.append(prompt)
            if len(calls)==1:return None
            return {'passed':True,'findings':[{'check':'时间安排','passed':True,'evidence':'10+20+15=45','feedback':''}]}
    result=invoke_review(EmptyOnce(),'Review\n'+json.dumps({'objective':'核对会议议程'}),lambda kind,**data:events.append(kind))
    assert result.passed and len(calls)==2 and [event for event in events if event not in {'review_call_started','review_call_finished'}]==['review_retry']

def test_raw_json_review_is_validated_and_prose_is_not_accepted():
    import pytest
    from langchain_core.messages import AIMessage
    from agent_harness.validation.checks import invoke_review, ReviewProtocolError
    class RawReviewer:
        content='```json\n{"passed":false,"findings":[{"check":"price","passed":false,"evidence":"Unverified price","feedback":"Mark unknown"}]}\n```'
        def with_structured_output(self,schema):return self
        def invoke(self,prompt):return {'parsed':None,'raw':AIMessage(content=self.content),'parsing_error':None}
    reviewer=RawReviewer()
    result=invoke_review(reviewer,'Review\n'+json.dumps({'objective':'Check report'}),lambda *a,**k:None)
    assert not result.passed and result.findings[0].check=='price'
    reviewer.content='Everything is correct, passed.'
    with pytest.raises(ReviewProtocolError):
        invoke_review(reviewer,'Review\n'+json.dumps({'objective':'Check report'}),lambda *a,**k:None)
from types import SimpleNamespace
from agent_harness.tasks.contracts import Task, Check, Review, Finding
from agent_harness.validation.checks import verify
from agent_harness.artifacts.workspace import Workspace


def test_missing_csv_does_not_report_a_column_alignment_problem(tmp_path):
    workspace = Workspace(tmp_path)
    task = Task(user_id='u', objective='Generate table',
        checks=[Check(kind='exists',path='missing.csv')], rubric='Check table')
    result = verify(task, workspace, SimpleNamespace(), lambda *a,**k:None, None)
    assert not result.passed
    assert any('exists' in f.check and not f.passed for f in result.findings)
    assert not any(f.check.startswith('table:structure:') for f in result.findings)
from agent_harness.conversations.task_requirements import TaskRequirements

class Reviewer:
    def with_structured_output(self, schema): return self
    def invoke(self, prompt):
        self.payload=json.loads(prompt.split("\n",1)[1])
        assert 'feedback_language' in self.payload
        return Review(passed=False,findings=[Finding(check='amount',passed=False,evidence='source is 12, report is 120',feedback='Correct total')])

def test_business_review_reads_frozen_sources_and_rejects_incorrect_existing_report(tmp_path):
    workspace=Workspace(tmp_path); workspace.write('report.json','{"total":120}')
    task=Task(user_id='u',objective='Calculate total',checks=[Check(kind='exists',path='report.json')],
        inputs={'source.csv':'amount\n12\n'},rubric='Verify total against source')
    reviewer=Reviewer()
    result=verify(task,workspace,SimpleNamespace(),lambda *args,**kwargs:None,reviewer)
    assert not result.passed
    assert reviewer.payload['input_content']['source.csv']['content']=='amount\n12\n'
    assert reviewer.payload['input_content']['source.csv']['truncated'] is False
    assert result.findings[0].passed is True
    assert result.findings[-1].passed is False

def test_reviews_disclose_partial_source_coverage(tmp_path):
    workspace=Workspace(tmp_path);workspace.write('report.md','summary')
    task=Task(user_id='u',objective='Analyse',checks=[Check(kind='exists',path='report.md')],
        inputs={'large.csv':'HEAD'+('x'*100000)+'TAIL'},rubric='Check evidence')
    reviewer=Reviewer();verify(task,workspace,SimpleNamespace(),lambda *args,**kwargs:None,reviewer)
    source=reviewer.payload['input_content']['large.csv']
    assert source['truncated'] is True
    assert source['content'].startswith('HEAD') and source['content'].endswith('TAIL')
    assert source['characters']==100008


def test_review_receives_computed_pricing_floor_instead_of_only_raw_clause(tmp_path):
    workspace=Workspace(tmp_path);workspace.write('报告.md','报价分析')
    task=Task(user_id='u',objective='比较报价',checks=[Check(kind='exists',path='报告.md')],
        inputs={'报价.csv':'quantity,unit_price,minimum_quantity\n80,125,120\n'},rubric='核对费用')
    reviewer=Reviewer();verify(task,workspace,SimpleNamespace(),lambda *a,**k:None,reviewer)
    assert reviewer.payload['pricing_floors']['rows'][0]['amount']=='15000'

def test_uploaded_business_task_compiles_semantic_review_in_addition_to_file_checks():
    task=TaskRequirements(objective='Analyse stocks',inputs={'stock.csv':'qty\n12'},
        outputs=[{'path':'report.md'}]).compile('u')
    assert task.rubric and '数字' in task.rubric

def test_review_transport_failure_waits_and_retries_review_without_reexecuting_tools(tmp_path):
    from agent_harness.engine.graph import build_graph
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.types import Command
    from langchain_core.messages import AIMessage
    workspace=Workspace(tmp_path)
    class Agent:
        calls=0
        def invoke(self,state):
            self.calls+=1;workspace.write('report.md','Actual report')
            return {'messages':[AIMessage(content='done')]}
    class FlakyReviewer:
        calls=0
        def with_structured_output(self,schema):return self
        def invoke(self,prompt):
            self.calls+=1
            if self.calls<=4:raise ConnectionError('provider disconnected')
            return Review(passed=True,findings=[Finding(check='business',passed=True,evidence='checked',feedback='')])
    task=Task(user_id='u',objective='Report',checks=[Check(kind='exists',path='report.md')],rubric='Check report')
    agent=Agent();reviewer=FlakyReviewer()
    graph=build_graph(agent,task,workspace,SimpleNamespace(max_revisions=2,review_failure_policy='ask'),lambda *args,**kwargs:None,MemorySaver(),reviewer)
    config={'configurable':{'thread_id':'review-retry'}}
    first=graph.invoke({'messages':[],'revision':0},config=config)
    assert first['__interrupt__'] and agent.calls==1
    request=first['__interrupt__'][0]
    second=graph.invoke(Command(resume={request.id:'继续'}),config=config)
    assert second['__interrupt__'] and agent.calls==1
    assert second['__interrupt__'][0].value['type']=='review_retry'
    assert '无需补充业务信息' in second['__interrupt__'][0].value['question']
    assert second['__interrupt__'][0].value['retry_count']==1
    result=graph.invoke(Command(resume={second['__interrupt__'][0].id:'继续'}),config=config)
    assert result['phase']=='succeeded'
    assert agent.calls==1 and reviewer.calls==5


def test_persistent_review_failure_is_bounded_and_checkpoint_can_reverify_without_execution(tmp_path):
    from agent_harness.engine.graph import build_graph
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.types import Command
    from langchain_core.messages import AIMessage
    workspace=Workspace(tmp_path)
    class Agent:
        calls=0
        def invoke(self,state):
            self.calls+=1;workspace.write('report.md','Actual report');return {'messages':[AIMessage(content='done')]}
    class ServiceReviewer:
        available=False
        def with_structured_output(self,schema):return self
        def invoke(self,prompt):
            if not self.available:raise ConnectionError('temporary outage')
            return Review(passed=True,findings=[Finding(check='content',passed=True,evidence='Actual report',feedback='')])
    agent=Agent();reviewer=ServiceReviewer();events=[]
    graph=build_graph(agent,Task(user_id='u',objective='Report',checks=[Check(kind='exists',path='report.md')],rubric='Check report'),workspace,
        SimpleNamespace(max_revisions=2,max_review_resumes=1,review_failure_policy='ask'),lambda kind,**data:events.append((kind,data)),MemorySaver(),reviewer)
    config={'configurable':{'thread_id':'bounded-review'}}
    first=graph.invoke({'messages':[]},config=config)
    last=graph.invoke(Command(resume={first['__interrupt__'][0].id:'继续'}),config=config)
    assert last['phase']=='failed' and agent.calls==1
    assert any(kind=='review_retry_exhausted' for kind,_ in events)
    reviewer.available=True
    graph.update_state(config,{'phase':'reviewing','review_resume_count':0},as_node='execute')
    assert graph.invoke(None,config=config)['phase']=='succeeded' and agent.calls==1


@pytest.mark.parametrize('review_passes',[True,False])
def test_runtime_reverification_reuses_same_run_and_never_rebuilds_execution_tools(tmp_path,monkeypatch,review_passes):
    from test_harness import ScriptModel,action,settings
    from langchain_core.messages import AIMessage
    from agent_harness.engine.runtime import Harness
    class Reviewer:
        available=False
        def with_structured_output(self,schema):return self
        def invoke(self,prompt):
            if not self.available:raise ConnectionError('outage')
            return Review(passed=review_passes,findings=[Finding(check='content',passed=review_passes,evidence='Actual report',feedback='' if review_passes else '缺少明确要求的结论')])
    reviewer=Reviewer();review_configs=[]
    def review_factory(config,**kwargs):
        review_configs.append(config);return reviewer
    monkeypatch.setattr('agent_harness.engine.runtime.create_model',review_factory)
    model=ScriptModel(responses=[action('write_todos',{'todos':[{'content':'编写并检查报告','status':'in_progress'}]},'plan'),
        action('write_text',{'path':'report.md','content':'Actual report'},'write'),AIMessage(content='Done')])
    config=settings(tmp_path).model_copy(update={'max_review_resumes':1})
    harness=Harness(config,lambda:model)
    run=harness.create(Task(user_id='u',objective='Report',checks=[Check(kind='exists',path='report.md')],rubric='Check content'))
    first=harness.execute(run)
    assert first['status']=='failed_acceptance' and first['review_retryable']
    assert review_configs[-1].timeout<=config.review_request_timeout and review_configs[-1].max_retries==0
    assert not any(e['type']=='interrupt' for e in harness.ledger.events(run))
    tool_calls=sum(e['type']=='tool_start' for e in harness.ledger.events(run))
    reviewer.available=True
    def forbidden(*args,**kwargs):raise AssertionError('review retry must not rebuild execution tools')
    monkeypatch.setattr('agent_harness.engine.runtime.build_tools',forbidden)
    result=harness.execute(run,resume=True,decision='reverify')
    assert result['status']==('succeeded' if review_passes else 'failed_acceptance') and result['run_id']==run
    assert sum(e['type']=='tool_start' for e in harness.ledger.events(run))==tool_calls


def test_content_review_receives_extension_operation_receipts_without_credentials(tmp_path):
    from test_harness import settings
    from agent_harness.engine.runtime import Harness
    task=Task(user_id='u',objective='Save personal skill',checks=[Check(kind='exists',path='report.md')],rubric='核对技能启用')
    harness=Harness(settings(tmp_path));run=harness.create(task)
    workspace=Workspace(harness.ledger.artifact_root(run));workspace.write('report.md','已启用技能')
    harness.ledger.emit(run,'skill_management',action='activate',name='meeting-helper',version='a'*64,api_key='not-for-review')
    class Reviewer:
        def with_structured_output(self,schema):return self
        def invoke(self,prompt):
            payload=json.loads(prompt.split('\n',1)[1])
            assert payload['operation_evidence'][0]['name']=='meeting-helper'
            assert 'not-for-review' not in json.dumps(payload)
            return Review(passed=True,findings=[Finding(check='技能启用',passed=True,evidence='服务回执记录 meeting-helper activate',feedback='')])
    assert verify(task,workspace,SimpleNamespace(),lambda *a,**k:None,Reviewer(),ledger=harness.ledger,run_id=run).passed


def test_review_length_failure_is_retried_without_requesting_user_input(tmp_path):
    workspace=Workspace(tmp_path);workspace.write('report.md','total 12')
    class LongReviewer:
        calls=0
        def with_structured_output(self,schema): return self
        def invoke(self,prompt):
            self.calls+=1
            if self.calls==1: raise ValueError('Could not parse response content as the length limit was reached')
            return Review(passed=True,findings=[Finding(check='arithmetic',passed=True,evidence='12 matches source')])
    reviewer=LongReviewer();events=[]
    task=Task(user_id='u',objective='Calculate total',checks=[Check(kind='exists',path='report.md')],
        inputs={'source.csv':'amount\n12'},rubric='Check arithmetic')
    result=verify(task,workspace,SimpleNamespace(),lambda kind,**data:events.append((kind,data)),reviewer)
    assert result.passed and reviewer.calls==2
    assert any(kind=='review_retry' for kind,_ in events)


def test_numeric_csv_cannot_pass_with_only_judge_assertion(tmp_path):
    workspace=Workspace(tmp_path);workspace.write('costs.csv','vendor,total\nV06,109980\n')
    class OptimisticReviewer:
        def with_structured_output(self,schema):return self
        def invoke(self,prompt):
            return Review(passed=True,findings=[Finding(check='totals',passed=True,evidence='All totals are correct')])
    task=Task(user_id='u',objective='Calculate total',checks=[Check(kind='exists',path='costs.csv')],
        inputs={'source.csv':'vendor,amount\nV06,24320\nV06,12500\n'},rubric='Verify costs against source')
    result=verify(task,workspace,SimpleNamespace(),lambda *a,**k:None,OptimisticReviewer())
    assert not result.passed
    assert any('numeric' in f.check for f in result.findings)


def test_recompute_catches_500_difference_even_when_judge_says_pass(tmp_path):
    workspace=Workspace(tmp_path)
    workspace.write('costs.csv','vendor,total\nV06,109980\n')
    # A mutated runtime source must not replace the immutable uploaded evidence.
    workspace.write('source.csv','vendor,amount\nV06,109980\n')
    class RecomputingReviewer:
        def with_structured_output(self,schema):return self
        def invoke(self,prompt):
            return Review(passed=True,findings=[Finding(check='totals',passed=True,evidence='All correct')],table_checks=[{
                'sources':{'source':'source.csv'},
                'source_sql':'SELECT vendor, decimal_sum(amount) AS total FROM source GROUP BY vendor',
                'artifact_path':'costs.csv',
                'artifact_sql':'SELECT vendor, total FROM result',
                'purpose':'Reconcile all vendor totals from original fee lines'}])
    task=Task(user_id='u',objective='Calculate vendor costs',checks=[Check(kind='exists',path='costs.csv')],
        inputs={'source.csv':'vendor,amount\nV06,72660\nV06,24320\nV06,12500\n'},rubric='Check total')
    events=[]
    result=verify(task,workspace,SimpleNamespace(),lambda kind,**data:events.append((kind,data)),RecomputingReviewer())
    assert not result.passed
    assert any(f.check.startswith('numeric:1:') and not f.passed for f in result.findings)
    workspace.write('costs.csv','vendor,total\nV06,109480\n')
    corrected=verify(task,workspace,SimpleNamespace(),lambda *a,**k:None,RecomputingReviewer())
    assert corrected.passed


def test_constant_queries_cannot_fake_source_reconciliation(tmp_path):
    workspace=Workspace(tmp_path);workspace.write('costs.csv','total\n999\n')
    class ConstantReviewer:
        def with_structured_output(self,schema):return self
        def invoke(self,prompt):
            return Review(passed=True,findings=[Finding(check='total',passed=True,evidence='correct')],table_checks=[{
                'sources':{'source':'source.csv'},'source_sql':'SELECT 999 AS total',
                'artifact_path':'costs.csv','artifact_sql':'SELECT 999 AS total','purpose':'fake proof'}])
    task=Task(user_id='u',objective='Calculate',checks=[Check(kind='exists',path='costs.csv')],inputs={'source.csv':'amount\n12\n'},rubric='Check total')
    assert not verify(task,workspace,SimpleNamespace(),lambda *a,**k:None,ConstantReviewer()).passed


def test_missing_artifact_does_not_spend_model_review_call(tmp_path):
    class MustNotReview:
        def with_structured_output(self,schema):
            raise AssertionError('No content review until required artifacts exist')
    task=Task(user_id='u',objective='Write report',checks=[Check(kind='exists',path='missing.md')],rubric='Review contents')
    result=verify(task,Workspace(tmp_path),SimpleNamespace(),lambda *a,**k:None,MustNotReview())
    assert not result.passed
    assert all('reviewer error:' not in f.feedback for f in result.findings)


def test_large_and_formatted_source_derived_tables_still_require_reconciliation(tmp_path):
    workspace=Workspace(tmp_path)
    class OptimisticReviewer:
        def with_structured_output(self,schema):return self
        def invoke(self,prompt):return Review(passed=True,findings=[Finding(check='totals',passed=True,evidence='correct')])
    task=Task(user_id='u',objective='Calculate',checks=[Check(kind='exists',path='costs.csv')],inputs={'source.csv':'amount\n12\n'},rubric='Check total')
    for content in ['total\n"109,980"\n','total\n$109980\n','total\n1.0998e5\n','total,note\n999,'+' '*1000000+'\n']:
        workspace.write('costs.csv',content)
        assert not verify(task,workspace,SimpleNamespace(),lambda *a,**k:None,OptimisticReviewer()).passed


def test_constant_projection_with_from_is_not_arithmetic_proof(tmp_path):
    workspace=Workspace(tmp_path);workspace.write('costs.csv','total\n999\n')
    class ConstantReviewer:
        def with_structured_output(self,schema):return self
        def invoke(self,prompt):
            return Review(passed=True,findings=[Finding(check='total',passed=True,evidence='correct')],table_checks=[{
                'sources':{'source':'source.csv'},'source_sql':'SELECT 999 AS total FROM source LIMIT 1',
                'artifact_path':'costs.csv','artifact_sql':'SELECT 999 AS total FROM result LIMIT 1','purpose':'fake proof'}])
    task=Task(user_id='u',objective='Calculate',checks=[Check(kind='exists',path='costs.csv')],inputs={'source.csv':'amount\n12\n'},rubric='Check total')
    assert not verify(task,workspace,SimpleNamespace(),lambda *a,**k:None,ConstantReviewer()).passed


def test_reconciliation_checks_cancellation_before_reading_artifact(tmp_path):
    import pytest
    from agent_harness.validation.checks import reconcile_tables
    task=Task(user_id='u',objective='Count rows',checks=[Check(kind='exists',path='costs.csv')],inputs={'source.csv':'amount\n12\n'})
    workspace=Workspace(tmp_path);workspace.write('costs.csv','total\n1\n')
    response=Review(passed=True,findings=[],table_checks=[{'sources':{'source':'source.csv'},'source_sql':'SELECT COUNT(*) AS total FROM source',
        'artifact_path':'costs.csv','artifact_sql':'SELECT total FROM result','purpose':'Count original rows'}])
    calls=[]
    def cancelled():
        calls.append(1)
        if len(calls)==2:raise RuntimeError('stop requested')
    with pytest.raises(RuntimeError,match='stop requested'):
        reconcile_tables(task,workspace,response,{'costs.csv'},check_cancel=cancelled)
    assert len(calls)==2


def test_malformed_csv_is_rejected_before_model_review(tmp_path):
    workspace=Workspace(tmp_path);workspace.write('costs.csv','vendor,total\nV06,,109480\n')
    class ShouldNotRun:
        def with_structured_output(self,schema): raise AssertionError('structural failure must precede model review')
    task=Task(user_id='u',objective='Calculate',checks=[Check(kind='exists',path='costs.csv')],inputs={'source.csv':'amount\n109480\n'},rubric='Check costs')
    result=verify(task,workspace,SimpleNamespace(),lambda *a,**k:None,ShouldNotRun())
    assert not result.passed
    assert any(f.check=='table:structure:costs.csv' and not f.passed for f in result.findings)


def test_invalid_reviewer_sql_is_repaired_without_modifying_artifacts(tmp_path):
    workspace=Workspace(tmp_path);workspace.write('costs.csv','total\n12\n')
    class QueryReviewer:
        calls=0
        def with_structured_output(self,schema):return self
        def invoke(self,prompt):
            self.calls+=1
            if self.calls==2: assert 'no such column' in prompt and '复核模型' in prompt
            return Review(passed=True,findings=[Finding(check='business',passed=True,evidence='12 from source')],table_checks=[{
                'sources':{'source':'source.csv'},'source_sql':'SELECT decimal_sum('+('v.amount' if self.calls==1 else 'amount')+') AS total FROM source',
                'artifact_path':'costs.csv','artifact_sql':'SELECT total FROM result','purpose':'Recompute source total'}])
    reviewer=QueryReviewer()
    task=Task(user_id='u',objective='Calculate',checks=[Check(kind='exists',path='costs.csv')],inputs={'source.csv':'amount\n12\n'},rubric='Check costs')
    result=verify(task,workspace,SimpleNamespace(),lambda *a,**k:None,reviewer)
    assert result.passed and reviewer.calls==2
    assert workspace.path('costs.csv').read_text(encoding='utf-8')=='total\n12\n'


def test_existence_only_review_must_not_claim_content_pass(tmp_path):
    workspace=Workspace(tmp_path);workspace.write('report.md','unchecked report')
    class ExistenceReviewer:
        calls=0
        def with_structured_output(self,schema):return self
        def invoke(self,prompt):
            self.calls+=1
            return Review(passed=True,findings=[Finding(check='1:exists:report.md',passed=True,evidence='File exists')])
    reviewer=ExistenceReviewer()
    task=Task(user_id='u',objective='Analyse',checks=[Check(kind='exists',path='report.md')],rubric='Check substantive conclusions')
    result=verify(task,workspace,SimpleNamespace(),lambda *a,**k:None,reviewer)
    assert not result.passed and reviewer.calls==2
    assert result.findings[-1].feedback.startswith('reviewer error:')


def test_renamed_existence_check_cannot_bypass_content_review(tmp_path):
    workspace=Workspace(tmp_path);workspace.write('report.md','unchecked report')
    class RenamedReviewer:
        def with_structured_output(self,schema):return self
        def invoke(self,prompt):return Review(passed=True,findings=[Finding(check='file_exists',passed=True,evidence='report.md exists')])
    task=Task(user_id='u',objective='Analyse',checks=[Check(kind='exists',path='report.md')],rubric='Check substantive conclusions')
    assert not verify(task,workspace,SimpleNamespace(),lambda *a,**k:None,RenamedReviewer()).passed


def test_valid_query_on_invalid_artifact_data_is_business_failure_not_reviewer_error(tmp_path):
    workspace=Workspace(tmp_path);workspace.write('costs.csv','total\noops\n')
    class DataReviewer:
        calls=0
        def with_structured_output(self,schema):return self
        def invoke(self,prompt):
            self.calls+=1
            return Review(passed=False,findings=[Finding(check='business',passed=False,evidence='Output total is invalid text',feedback='Correct the output total')],table_checks=[{
              'sources':{'source':'source.csv'},'source_sql':'SELECT decimal_sum(amount) AS total FROM source',
              'artifact_path':'costs.csv','artifact_sql':'SELECT decimal_sum(total) AS total FROM result','purpose':'Check totals'}])
    reviewer=DataReviewer()
    task=Task(user_id='u',objective='Calculate',checks=[Check(kind='exists',path='costs.csv')],inputs={'source.csv':'amount\n12\n'},rubric='Check costs')
    result=verify(task,workspace,SimpleNamespace(),lambda *a,**k:None,reviewer)
    assert not result.passed and reviewer.calls==1
    assert not result.findings[-1].feedback.startswith('reviewer error:')


def test_reviewer_wrong_format_query_repairs_review_not_artifact(tmp_path):
    workspace=Workspace(tmp_path);workspace.write('report.md','Meeting lasts 45 minutes')
    class Reviewer:
        calls=0
        def with_structured_output(self,schema): return self
        def invoke(self,prompt):
            self.calls+=1
            if self.calls==1:
                return Review(passed=True,findings=[Finding(check='duration',passed=True,evidence='45 minutes')],table_checks=[{
                    'sources':{'bad alias':'source.md'},'source_sql':'SELECT 45',
                    'artifact_path':'report.md','artifact_sql':'SELECT 45','purpose':'duration'}])
            return Review(passed=True,findings=[Finding(check='duration',passed=True,evidence='45 minutes matches source')])
    reviewer=Reviewer();events=[]
    task=Task(user_id='u',objective='Make a meeting agenda',checks=[Check(kind='exists',path='report.md')],inputs={'source.md':'45 minutes'},rubric='Check duration')
    result=verify(task,workspace,SimpleNamespace(),lambda kind,**data:events.append(kind),reviewer)
    assert result.passed and reviewer.calls==2 and events.count('review_retry')==1
    assert workspace.path('report.md').read_text()=='Meeting lasts 45 minutes'


def test_langchain_connection_error_retries_review_without_business_replay():
    from agent_harness.validation.checks import invoke_review
    class OpenAIConnectionError(Exception): pass
    class Reviewer:
        calls=0
        def with_structured_output(self,schema): return self
        def invoke(self,prompt):
            self.calls+=1
            if self.calls==1: raise OpenAIConnectionError('Connection error.')
            return Review(passed=True,findings=[Finding(check='duration',passed=True,evidence='45 minutes')])
    reviewer=Reviewer();events=[]
    assert invoke_review(reviewer,'Review\n'+json.dumps({'objective':'Check duration'}),lambda kind,**data:events.append(kind)).passed
    assert reviewer.calls==2 and [event for event in events if event not in {'review_call_started','review_call_finished'}]==['review_retry']


def test_wrapped_provider_timeout_gets_the_same_bounded_review_retry():
    from agent_harness.validation.checks import invoke_review
    class OpenAITimeoutError(Exception):pass
    class Reviewer:
        calls=0
        def with_structured_output(self,schema):return self
        def invoke(self,prompt):
            self.calls+=1
            if self.calls==1:raise OpenAITimeoutError('timed out')
            return Review(passed=True,findings=[Finding(check='内容',passed=True,evidence='实际文件')])
    reviewer=Reviewer();events=[]
    assert invoke_review(reviewer,'Review\n'+json.dumps({'objective':'内容检查'}),lambda kind,**data:events.append(kind)).passed
    assert reviewer.calls==2 and events.count('review_retry')==1


def test_web_review_sources_are_hash_checked_and_bounded(tmp_path):
    import hashlib
    from agent_harness.validation.checks import review_web_sources
    ws=Workspace(tmp_path)
    raw=json.dumps({'url':'https://example.com/guide','status':'ok','text':'observed fact '*1000,'observed_at':'2026-10-13'})
    ws.write('.evidence/web/source.json',raw)
    event={'type':'web_evidence','data':{'path':'.evidence/web/source.json','sha256':hashlib.sha256(raw.encode()).hexdigest(),'url':'https://example.com/guide'}}
    class Ledger:
        def events(self,run_id):return [event]
    sources=review_web_sources(Ledger(),'run',ws,1000)
    assert sources[0]['status']=='ok'
    assert sources[0]['excerpt']['truncated']
    assert sources[0]['url']=='https://example.com/guide'
    ws.write('.evidence/web/source.json','{}')
    sources=review_web_sources(Ledger(),'run',ws,1000)
    assert sources[0]['status']=='unavailable'
    assert 'excerpt' not in sources[0]


def test_failed_web_source_omits_body_and_large_metadata_respects_budget(tmp_path):
    import hashlib
    from agent_harness.validation.checks import review_web_sources
    ws=Workspace(tmp_path)
    raw=json.dumps({'url':'https://example.com','status':'blocked','text':'untrusted price 123','title':'x'*100000})
    ws.write('.evidence/web/blocked.json',raw)
    class Ledger:
        def events(self,run_id):
            return [{'type':'web_evidence','data':{'path':'.evidence/web/blocked.json','sha256':hashlib.sha256(raw.encode()).hexdigest(),'url':'https://example.com'}}]*16
    sources=review_web_sources(Ledger(),'run',ws,2000)
    assert sources and all('excerpt' not in s for s in sources)
    assert len(json.dumps(sources,ensure_ascii=False))<=2000


def test_review_does_not_receive_superseded_executor_narrative(tmp_path):
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
    ws=Workspace(tmp_path);ws.write('report.md','票价未核实')
    task=Task(user_id='u',objective='核实行程',checks=[Check(kind='exists',path='report.md')],rubric='核对实际内容')
    reviewer=Reviewer()
    verify(task,ws,SimpleNamespace(),lambda *a,**k:None,reviewer,messages=[
        AIMessage(content='旧稿票价50元'),HumanMessage(content='不要写未核实票价'),
        HumanMessage(content='old rejection about price',name='harness_review_feedback'),
        HumanMessage(content='Acceptance failed. Correct the actual artifacts and update the plan:\nold price'),
        ToolMessage(content='不要实际下单',name='ask_user',tool_call_id='answer'),
        ToolMessage(content='旧稿票价50元',name='read_file',tool_call_id='old')])
    assert reviewer.payload['transcript']==['不要写未核实票价','不要实际下单']
    assert reviewer.payload['artifact_content']['report.md']['content']=='票价未核实'


def test_revision_draft_provenance_requires_matching_frozen_hash():
    import hashlib
    from agent_harness.validation.checks import reference_input_paths, numeric_tables
    task=Task(user_id="owner",objective="修改预算",inputs={"draft.csv":"item,amount\nA,4", "source.csv":"item,amount\nA,8"},checks=[Check(kind="exists",path="result.csv")])
    class Ledger:
        def latest_event_of_kind(self,run_id,kind):
            return {"data":{"inputs":{"draft.csv":hashlib.sha256(task.inputs["draft.csv"].encode()).hexdigest(),"source.csv":"wrong"}}}
    assert reference_input_paths(task,Ledger(),"run")=={"draft.csv"}
    assert reference_input_paths(task)==set()
    business=task.model_copy(update={"inputs":{"source.csv":task.inputs["source.csv"]}})
    assert numeric_tables(business,None)=={"result.csv"}
    assert numeric_tables(task.model_copy(update={"inputs":{}}),None)==set()


def test_price_arithmetic_catches_half_unit_even_when_model_would_pass(tmp_path):
    from agent_harness.validation.checks import verify_price_arithmetic
    workspace=Workspace(tmp_path)
    workspace.write('prices.csv','物品,数量,计价单位,预估单价(元),小计(元)\n鸡腿肉,半只,只,25,25\n土豆,2,个,4,8\n合计,---,--,33,33\n')
    result=verify_price_arithmetic('prices.csv',workspace)
    assert not result.passed
    assert json.loads(result.evidence)['errors'][0]['expected']=='12.5'
    workspace.write('prices.csv','物品,数量,计价单位,预估单价(元),小计(元)\n鸡腿肉,0.5,只,25,12.5\n土豆,2,个,4,8\n')
    assert verify_price_arithmetic('prices.csv',workspace).passed

def test_price_arithmetic_checks_category_and_grand_totals(tmp_path):
    from agent_harness.validation.checks import verify_price_arithmetic
    workspace=Workspace(tmp_path)
    workspace.write('prices.csv','类别,物品,数量,计价单位,单价(元),小计(元)\n食材,土豆,2,个,4,8\n食材,鸡腿肉,0.5,只,25,12.5\n食材小计,,,,,21\n饮料,饮料,4,瓶,3,12\n饮料小计,,,,,12\n合计,,,,,33\n')
    result=verify_price_arithmetic('prices.csv',workspace)
    assert not result.passed
    errors=json.loads(result.evidence)['errors']
    assert any(error['kind']=='category_subtotal' and error['expected']=='20.5' for error in errors)
    assert any(error['kind']=='grand_total' and error['expected']=='32.5' for error in errors)
    workspace.write('prices.csv','类别,物品,数量,计价单位,单价(元),小计(元)\n食材,土豆,2,个,4,8\n食材,鸡腿肉,0.5,只,25,12.5\n食材小计,,,,,20.5\n饮料,饮料,4,瓶,3,12\n饮料小计,,,,,12\n合计,,,,,32.5\n')
    assert verify_price_arithmetic('prices.csv',workspace).passed
def test_unknown_quote_stays_unknown_and_known_amounts_still_checked(tmp_path):
    from agent_harness.artifacts.workspace import Workspace
    from agent_harness.validation.checks import verify_price_arithmetic
    import json
    workspace=Workspace(tmp_path)
    workspace.write('budget.csv','项目,单价,数量,金额(元),状态\n午餐,32,10,320,quoted\n印刷,,10,,pending\n')
    result=verify_price_arithmetic('budget.csv',workspace)
    assert result.passed
    assert json.loads(result.evidence)['unknown_rows']==[3]
    workspace.write('budget.csv','项目,单价,数量,金额(元),状态\n午餐,32,10,310,quoted\n印刷,,10,,pending\n')
    assert not verify_price_arithmetic('budget.csv',workspace).passed


@pytest.mark.parametrize('status',['建议（未决定）','可选(未采用)','未决定'])
def test_optional_status_with_display_annotation_does_not_force_a_fabricated_amount(tmp_path,status):
    from agent_harness.validation.checks import verify_price_arithmetic
    workspace=Workspace(tmp_path)
    workspace.write('budget.csv',f'项目,单价,数量,金额(元),状态\n餐饮,32,10,320,quoted\n备选物资,80,1,,{status}\n')
    result=verify_price_arithmetic('budget.csv',workspace)
    assert result.passed and json.loads(result.evidence)['unknown_rows']==[3]
    # Decoration is not permission to ignore an incorrect numeric subtotal.
    workspace.write('budget.csv',f'项目,单价,数量,金额(元),状态\n备选物资,80,1,1,{status}\n')
    assert not verify_price_arithmetic('budget.csv',workspace).passed
    workspace.write('budget.csv','项目,单价,数量,金额(元),状态\n印刷,,10,0,pending\n')
    assert not verify_price_arithmetic('budget.csv',workspace).passed


def test_business_defect_survives_invalid_sql_without_wasting_retry(tmp_path):
    workspace=Workspace(tmp_path)
    workspace.write('costs.csv','item,price\nroom,\n')
    class Reviewer:
        calls=0
        def with_structured_output(self,schema):return self
        def invoke(self,prompt):
            self.calls+=1
            return Review(passed=False,findings=[Finding(check='零值保留',passed=False,
                evidence='room 单价为空；来源为0',feedback='保留会议室的已知零值')],table_checks=[{
                'sources':{'source':'source.csv'},'source_sql':'SELECT price FROM result',
                'artifact_path':'costs.csv','artifact_sql':'SELECT price FROM result','purpose':'核对单价'}])
    reviewer=Reviewer()
    task=Task(user_id='u',objective='整理费用',checks=[Check(kind='exists',path='costs.csv')],
        inputs={'source.csv':'item,price\nroom,0\n'},rubric='核对内容')
    result=verify(task,workspace,SimpleNamespace(),lambda *a,**k:None,reviewer)
    assert not result.passed
    assert reviewer.calls==1
    assert any('保留会议室的已知零值' in f.feedback for f in result.findings)
    assert all('reviewer error:' not in f.feedback for f in result.findings)


def test_execution_and_reviewer_share_frozen_value_evidence(tmp_path):
    from agent_harness.tasks.source_evidence import source_evidence
    from agent_harness.tasks.context_snapshot import build_run_context_snapshot
    from agent_harness.infrastructure.storage import Ledger
    task=Task(user_id='u',objective='整理费用',inputs={'fees.csv':'项目,单价\n会议室,0\n打印,\n'},
        checks=[Check(kind='exists',path='report.md')],rubric='核查来源')
    ledger=Ledger(tmp_path/'runtime');rid='c'*32
    ledger.create(rid,task.model_dump(mode='json'),{})
    workspace=Workspace(ledger.artifact_root(rid));workspace.write('report.md','会议室免费；打印待报价。')
    captured=[]
    class Reviewer:
        def with_structured_output(self,schema):return self
        def invoke(self,prompt):
            captured.append(json.loads(prompt.split('\n',1)[1]))
            return Review(passed=True,findings=[Finding(check='来源状态',passed=True,evidence='会议室免费；打印待报价')])
    execution=build_run_context_snapshot(ledger,rid,workspace)
    result=verify(task,workspace,SimpleNamespace(),lambda *a,**k:None,Reviewer(),ledger=ledger,run_id=rid)
    assert result.passed
    assert execution['source_value_states']==captured[0]['source_value_states']==source_evidence(task.inputs)

def test_parse_error_feedback_does_not_echo_model_prose():
    from agent_harness.validation.checks import review_parse_error
    from agent_harness.validation.grounded import RequirementAssessment
    from pydantic import ValidationError
    try:
        RequirementAssessment.model_validate({'evidence_refs':['A1L1'],'feedback':'PRIVATE_PROSE'*100,'status':'satisfied','defect':None})
    except ValidationError as error:
        message=review_parse_error(error)
        assert 'feedback' in message and 'string_too_long' in message
        assert 'PRIVATE_PROSE' not in message
    else:raise AssertionError('Expected bounded feedback validation')


def test_reconciliation_artifact_alias_is_output_only_and_still_checks_values(tmp_path):
    from agent_harness.validation.checks import reconcile_tables
    task=Task(user_id='u',objective='费用',checks=[Check(kind='exists',path='costs.csv')],inputs={'source.csv':'amount\n0\n12\n'})
    workspace=Workspace(tmp_path);workspace.write('costs.csv','amount\n0\n12\n')
    response=Review(passed=True,findings=[],table_checks=[{'sources':{'source':'source.csv'},'source_sql':'SELECT amount FROM source',
        'artifact_path':'costs.csv','artifact_sql':'SELECT amount FROM artifact','purpose':'逐行金额'}])
    assert all(f.passed for f in reconcile_tables(task,workspace,response,{'costs.csv'}))
    workspace.write('costs.csv','amount\n0\n13\n')
    assert not all(f.passed for f in reconcile_tables(task,workspace,response,{'costs.csv'}))
    response.table_checks[0].source_sql='SELECT amount FROM artifact'
    findings=reconcile_tables(task,workspace,response,{'costs.csv'})
    assert any('no such table' in f.feedback for f in findings)


def test_reconciliation_translated_headers_compare_values_and_reject_shape_mismatch(tmp_path):
    from agent_harness.validation.checks import reconcile_tables
    task=Task(user_id='u',objective='费用',checks=[Check(kind='exists',path='costs.csv')],inputs={'source.csv':'amount\n12\n'})
    workspace=Workspace(tmp_path);workspace.write('costs.csv','金额\n12\n')
    response=Review(passed=True,findings=[],table_checks=[{'sources':{'source':'source.csv'},'source_sql':'SELECT amount FROM source',
        'artifact_path':'costs.csv','artifact_sql':'SELECT 金额 FROM result','purpose':'金额对账'}])
    findings=reconcile_tables(task,workspace,response,{'costs.csv'})
    assert all(f.passed for f in findings)
    response.table_checks[0].artifact_sql='SELECT 金额, 金额 AS extra FROM result'
    findings=reconcile_tables(task,workspace,response,{'costs.csv'})
    assert findings[0].feedback.startswith('Invalid reconciliation query:')
    response.table_checks[0].artifact_sql='SELECT 金额 AS amount FROM result'
    assert all(f.passed for f in reconcile_tables(task,workspace,response,{'costs.csv'}))


def test_source_unit_gap_detects_only_unambiguous_preserved_rows():
    from agent_harness.tasks.source_evidence import missing_source_units
    sources={'source.csv':'item,unit,price\n打印,份,\n房间,场,0\n'}
    output='项目,单位,金额\n打印,,\n房间,场,0\n'
    assert missing_source_units(sources,output,'out.csv')[0]['expected_unit']=='份'
    assert not missing_source_units(sources,output.replace('打印,,','打印,份,'),'out.csv')
    assert not missing_source_units({'a.csv':sources['source.csv'],'b.csv':'item,unit\n打印,批\n'},output,'out.csv')
    assert not missing_source_units(sources,'项目,金额\n打印,1\n','out.csv')


def test_verify_blocks_missing_known_unit_before_model_review(tmp_path):
    workspace=Workspace(tmp_path);workspace.write('costs.csv','项目,单位,金额\n打印,,\n')
    task=Task(user_id='u',objective='费用明细',checks=[Check(kind='exists',path='costs.csv')],inputs={'source.csv':'item,unit,price\n打印,份,\n'},rubric='按来源保留单位')
    class UnusedReviewer:
        def with_structured_output(self,*args,**kwargs):raise AssertionError('不应消耗模型复核')
    review=verify(task,workspace,SimpleNamespace(),lambda *args,**kwargs:None,UnusedReviewer())
    assert not review.passed
    assert any(f.check=='table:source_units:costs.csv' and '份' in f.feedback for f in review.findings)


def test_review_retry_does_not_assume_tool_calling_transport():
    from agent_harness.validation.checks import invoke_review,ReviewProtocolError
    prompts=[]
    class Reviewer:
        def with_structured_output(self,schema):return self
        def invoke(self,prompt):
            prompts.append(prompt)
            if len(prompts)==1:raise ReviewProtocolError('模拟协议错误')
            return Review(passed=True,findings=[Finding(check='内容',passed=True,evidence='实际内容已核对',feedback='')])
    result=invoke_review(Reviewer(),'Review\n'+json.dumps({'objective':'检查内容'}),lambda *a,**k:None)
    assert result.passed
    assert '结构化输出工具' not in prompts[1]
    assert '响应模式' in prompts[1]
    assert '列名应加引号' not in prompts[1]
    assert '由程序处理引用与转义' in prompts[1]


def test_text_only_query_difference_is_protocol_not_numeric_repair(tmp_path):
    from agent_harness.validation.checks import reconcile_tables
    task=Task(user_id='u',objective='费用',checks=[Check(kind='exists',path='cost.csv')],inputs={'in.csv':'item,price,status\nx,12,quoted\n'})
    w=Workspace(tmp_path);w.write('cost.csv','item,price,status\nx,12,已报价\n')
    response=Review(passed=True,findings=[],table_checks=[{'sources':{'t1':'in.csv'},'source_sql':'SELECT item,price,status FROM t1','artifact_sql':'SELECT item,price,status FROM result','artifact_path':'cost.csv','purpose':'金额'}])
    findings=reconcile_tables(task,w,response,{'cost.csv'})
    assert findings[0].feedback.startswith('Invalid reconciliation query:')
    w.write('cost.csv','item,price,status\nx,13,已报价\n')
    assert not reconcile_tables(task,w,response,{'cost.csv'})[0].feedback.startswith('Invalid reconciliation query:')


def test_table_plan_retry_includes_actual_validation_rule():
    from agent_harness.artifacts.table_plan import TablePlan
    from agent_harness.validation.checks import review_parse_error
    from pydantic import ValidationError
    try:
        TablePlan.model_validate({'table':'t0','fields':[{'operation':'value','columns':['item']},{'operation':'sum','columns':['price']}]})
    except ValidationError as error:
        assert '不能将逐行投影与整表聚合混用' in review_parse_error(error)
    else:raise AssertionError('expected mixed aggregation rejection')
