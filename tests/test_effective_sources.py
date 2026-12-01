import pytest
from agent_harness.tasks.work_contract import merge_contract

SOURCE={'报价.csv':'项目,数量,单价\n午餐,8,35\n茶歇,1,200\n'}

def delta(value='10'):
    return {'requirements':[{'topic':'人数','quote':f'人数改成{value}人'}],
      'source_updates':[{'table':'报价.csv','column':'数量','where':{'项目':'午餐'},
                         'value':value,'quote':f'人数改成{value}人'}]}

def test_latest_source_view_changes_quantity_without_rewriting_original_or_prices():
    from agent_harness.tasks.effective_sources import effective_inputs
    c=merge_contract({},'人数改成10人',delta(),[],source_inputs=SOURCE)
    result=effective_inputs(SOURCE,c)
    assert '午餐,10,35' in result['报价.csv'] and '茶歇,1,200' in result['报价.csv']
    assert '午餐,8,35' in SOURCE['报价.csv']
    c2=merge_contract(c,'人数改成12人',delta('12'),[],source_inputs=SOURCE)
    assert '午餐,12,35' in effective_inputs(SOURCE,c2)['报价.csv']
    assert len(c2['source_updates'])==1 and len(c2['superseded_source_updates'])==1

@pytest.mark.parametrize('field,value',[('quote','人数改成999人'),('column','不存在'),
    ('where',{'项目':'不存在'}),('value','999'),('table','输出.csv'),('where',{})])
def test_invalid_bindings_are_rejected_before_execution(field,value):
    d=delta();d['source_updates'][0][field]=value
    with pytest.raises(ValueError):merge_contract({},'人数改成10人',d,[],source_inputs=SOURCE)

def test_changed_source_baseline_cannot_silently_reuse_old_override():
    from agent_harness.tasks.effective_sources import effective_inputs
    c=merge_contract({},'人数改成10人',delta(),[],source_inputs=SOURCE)
    with pytest.raises(ValueError):effective_inputs({'报价.csv':SOURCE['报价.csv'].replace('午餐,8,','午餐,9,')},c)


def test_equivalent_row_selectors_update_one_fact_instead_of_creating_conflicting_overrides():
    from agent_harness.tasks.effective_sources import effective_inputs
    first=merge_contract({},'人数改成10人',delta(),[],source_inputs=SOURCE)
    second=delta('12');second['source_updates'][0]['where']['单价']='35'
    current=merge_contract(first,'人数改成12人',second,[],source_inputs=SOURCE)
    assert len(current['source_updates'])==1
    assert '午餐,12,35' in effective_inputs(SOURCE,current)['报价.csv']


def test_multiple_changes_resolve_against_frozen_row_before_applying_any_value():
    from agent_harness.tasks.effective_sources import effective_inputs
    request='人数改成10人，单价改成40'
    values=delta()['source_updates']
    values[0]['where']['数量']='8'
    values.append({'table':'报价.csv','column':'单价','where':{'项目':'午餐','数量':'8'},'value':'40','quote':'单价改成40'})
    c=merge_contract({},request,{'requirements':[{'topic':'更新','quote':'人数改成10人'}],
        'source_updates':values},[],source_inputs=SOURCE)
    assert '午餐,10,40' in effective_inputs(SOURCE,c)['报价.csv']


def test_execution_gets_a_separate_current_view_and_protects_it(tmp_path):
    from agent_harness.engine.runtime import Harness
    from agent_harness.tasks.contracts import Task,Check
    from agent_harness.artifacts.workspace import Workspace
    from agent_harness.tasks.work_contract import install_file_policy
    from test_harness import settings
    c=merge_contract({},'人数改成10人',delta(),[],source_inputs=SOURCE)
    h=Harness(settings(tmp_path));rid=h.create(Task(user_id='u',objective='按当前人数工作',
        inputs=SOURCE,checks=[Check(kind='exists',path='结果.csv')],work_contract=c))
    area=Workspace(h.ledger.artifact_root(rid))
    assert '午餐,8,35' in area.path('报价.csv').read_text(encoding='utf-8')
    assert '午餐,10,35' in area.path('current-sources/报价.csv').read_text(encoding='utf-8')
    install_file_policy(area,c)
    with pytest.raises(PermissionError):area.write('current-sources/报价.csv','changed')
    assert h.ledger.run(rid)['task']['inputs']==SOURCE


def test_numeric_review_compares_latest_quantity_and_unchanged_price_without_model_reselection(tmp_path):
    from types import SimpleNamespace
    from agent_harness.tasks.contracts import Task,Check
    from agent_harness.artifacts.workspace import Workspace
    from agent_harness.validation.checks import verify
    from test_harness import ScriptModel
    schemas=[];prompts=[]
    class Reviewer(ScriptModel):
        def with_structured_output(self,schema,**kwargs):schemas.append(schema);return self
        def invoke(self,prompt):
            prompts.append(prompt)
            # 同构明细由程序直接对账，内容模型不再编排重复查询。
            assert 'table_checks' not in schemas[-1].model_fields
            return schemas[-1].model_validate({'results':{'C1':{'status':'satisfied',
                'evidence_refs':['A1L2'],'feedback':'数量和单价均与当前生效来源一致','correction':''}}})
    inputs={'input.csv':'item,price,quantity\n午餐,35,8\n'}
    contract=merge_contract({},'数量改为10',{'requirements':[{'topic':'数量','quote':'数量改为10'}],
        'source_updates':[{'table':'input.csv','column':'quantity','where':{'item':'午餐'},'value':'10','quote':'数量改为10'}]},[],source_inputs=inputs)
    area=Workspace(tmp_path/'workspace');area.write('output.csv','item,price,quantity\n午餐,35,10\n')
    task=Task(user_id='u',objective='数量改为10，单价保持',checks=[Check(kind='exists',path='output.csv')],
        inputs=inputs,rubric='核对当前人数与单价',work_contract={'revision':2,
            'active':[{'id':'qty','quote':'数量改为10'}],'source_updates':contract['source_updates']})
    result=verify(task,area,SimpleNamespace(),lambda *a,**k:None,Reviewer(responses=[]))
    assert result.passed
    assert len(prompts)==1
    assert any(f.check.startswith('numeric:') and f.passed for f in result.findings)
    assert task.inputs==inputs
