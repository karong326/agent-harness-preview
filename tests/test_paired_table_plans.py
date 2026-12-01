import pytest
from agent_harness.artifacts.workspace import Workspace
from agent_harness.artifacts.tabular import query_tables


def test_paired_billing_cost_handles_both_binding_and_nonbinding_minimums(tmp_path):
    from agent_harness.artifacts.table_plan import PairedTablePlan,compile_pair
    area=Workspace(tmp_path/'workspace')
    area.write('来源.csv','名称,数量,最低量,单价\n甲,24,30,140\n乙,24,20,175\n')
    plan=PairedTablePlan(artifact_path='成果.csv',table='t1',purpose='按需求与最低量核算',fields=[
      {'source':{'operation':'billed_cost','columns':['数量','最低量','单价']},'artifact':{'columns':['费用']}}])
    left,_=compile_pair(plan,{'t1':['名称','数量','最低量','单价']},{'result':['费用']})
    assert [row['c0'] for row in query_tables(area,{'t1':'来源.csv'},left)['rows']]==['4200','4200']


def test_one_mapping_list_generates_both_queries_without_column_count_drift(tmp_path):
    from agent_harness.artifacts.table_plan import PairedTablePlan, compile_pair
    area=Workspace(tmp_path/'workspace')
    area.write('来源.csv','项目,单价,数量\n甲,0.1,3\n乙,0,2\n')
    area.write('成果.csv','名称,金额\n甲,0.3\n乙,0\n')
    plan=PairedTablePlan(artifact_path='成果.csv',table='t1',purpose='核对逐项金额',fields=[
        {'source':{'columns':['项目']},'artifact':{'columns':['名称']}},
        {'source':{'operation':'product','columns':['单价','数量']},'artifact':{'columns':['金额']}}])
    left,right=compile_pair(plan,{'t1':['项目','单价','数量']},{'result':['名称','金额']})
    a=query_tables(area,{'t1':'来源.csv'},left);b=query_tables(area,{'result':'成果.csv'},right)
    assert a['columns']==b['columns']==['c0','c1']
    assert [list(x.values()) for x in a['rows']]==[list(x.values()) for x in b['rows']]


def test_old_specs_convert_only_when_all_fields_are_paired_without_truncation():
    from agent_harness.artifacts.table_plan import PairedTablePlan
    raw={'artifact_path':'成果.csv','purpose':'核对','source':{'table':'t1','fields':[{'columns':['a','b']}]},
         'artifact':{'table':'result','fields':[{'columns':['x']},{'columns':['y']}]}}
    converted=PairedTablePlan.model_validate(raw)
    assert len(converted.fields)==2
    raw['artifact']['fields'].pop()
    with pytest.raises(ValueError,match='字段'):
        PairedTablePlan.model_validate(raw)
    with pytest.raises(ValueError):
        PairedTablePlan(artifact_path='a.csv',table='t1',purpose='错误',fields=[
            {'source':{'columns':['a','b']},'artifact':{'columns':['x']}}])


def test_real_model_wire_uses_pairs_and_can_only_select_actual_headers():
    from agent_harness.validation.grounded import bound_contract_review
    schema=bound_contract_review({'active':[{'id':'C1','quote':'核对金额'}]},True,
        table_sources={'t1':'来源.csv'},artifact_paths=['成果.csv'],structured_tables=True,paired_tables=True,
        source_columns={'t1':['项目','价格']},artifact_columns={'成果.csv':['名称','金额']})
    raw={'results':{'C1':{'status':'satisfied','correction':'','evidence_refs':['A1L2'],'feedback':'已核对'}},
        'table_checks':[{'artifact_path':'成果.csv','table':'t1','purpose':'金额',
            'fields':[{'source':{'columns':['价格']},'artifact':{'columns':['金额']}}]}]}
    assert schema.model_validate(raw)
    raw['table_checks'][0]['fields'][0]['source']['columns']=['金额']
    with pytest.raises(ValueError):schema.model_validate(raw)


def test_duplicate_reference_metadata_cannot_invalidate_an_otherwise_complete_verdict():
    from agent_harness.validation.grounded import RequirementAssessment
    value={'status':'satisfied','feedback':'已逐项核对','correction':'',
           'evidence_refs':['A1L2'],'bedrock_refs':['A1L2']}
    assert RequirementAssessment.model_validate(value).evidence_refs==['A1L2']
    value['bedrock_refs']=['A2L3']
    with pytest.raises(ValueError):RequirementAssessment.model_validate(value)
    value.pop('evidence_refs')
    with pytest.raises(ValueError):RequirementAssessment.model_validate(value)
