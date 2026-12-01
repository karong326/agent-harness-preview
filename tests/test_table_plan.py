import pytest
from agent_harness.artifacts.table_plan import TablePlan, compile_plan
from agent_harness.artifacts.tabular import query_tables
from agent_harness.artifacts.workspace import Workspace


def test_model_wire_can_only_choose_real_source_and_output_headers():
    from agent_harness.validation.grounded import bound_contract_review
    schema=bound_contract_review({'active':[{'id':'C1','quote':'核对费用'}]},True,
        table_sources={'t1':'原表.csv'},artifact_paths=['费用.csv'],structured_tables=True,
        source_columns={'t1':['item','unit_price','quantity']},artifact_columns={'费用.csv':['item','amount']})
    payload={'results':{'C1':{'evidence_refs':['A1L2'],'feedback':'已核对','status':'satisfied','correction':''}},
      'table_checks':[{'artifact_path':'费用.csv','purpose':'费用','source':{'table':'t1','fields':[{'columns':['unit_price']}]},
        'artifact':{'table':'result','fields':[{'columns':['amount']}],'filters':[{'column':'item','value':'合计金额'}]}}]}
    assert schema.model_validate(payload)
    payload['table_checks'][0]['artifact']['fields'][0]['columns']=['合计金额']
    with pytest.raises(ValueError):schema.model_validate(payload)
    payload['table_checks'][0]['artifact']['fields'][0]['columns']=['amount']
    payload['table_checks'][0]['source']['fields'][0]['columns']=['amount']
    with pytest.raises(ValueError):schema.model_validate(payload)


def test_plan_quotes_punctuation_and_preserves_zero_and_blank(tmp_path):
    w=Workspace(tmp_path);w.write('cost.csv','项目,金额(元)\n会议室,0\n打印,\n')
    plan=TablePlan(table='result',fields=[{'columns':['项目']},{'columns':['金额(元)']}])
    result=query_tables(w,{'result':'cost.csv'},compile_plan(plan,{'result'}))
    assert result['rows']==[{'c0':'会议室','c1':'0'},{'c0':'打印','c1':''}]


def test_plan_computes_exact_total_and_filters_unknown(tmp_path):
    w=Workspace(tmp_path);w.write('cost.csv','price,qty,status\n0.1,3,yes\n,2,yes\n9,2,no\n')
    plan=TablePlan(table='t1',fields=[{'operation':'sum_product','columns':['price','qty']}],filters=[{'column':'status','value':'yes'},{'column':'price','operator':'nonblank'}])
    result=query_tables(w,{'t1':'cost.csv'},compile_plan(plan,{'t1'}))
    assert result['rows']==[{'c0':'0.3'}]


def test_plan_rejects_unbound_tables_and_sql_fields():
    with pytest.raises(ValueError):compile_plan(TablePlan(table='outside',fields=[{'columns':['x']}]),{'result'})
    with pytest.raises(ValueError):TablePlan(table='result',fields=[{'columns':['x']}],sql='DELETE FROM result')
    with pytest.raises(ValueError):TablePlan(table='result',fields=[{'operation':'product','columns':['x']}])


def test_filter_values_are_literals(tmp_path):
    w=Workspace(tmp_path);w.write('cost.csv','name\nnormal\n')
    plan=TablePlan(table='result',fields=[{'columns':['name']}],filters=[{'column':'name','value':"x' OR 1=1 --"}])
    assert query_tables(w,{'result':'cost.csv'},compile_plan(plan,{'result'}))['rows']==[]

def test_compiler_rejects_unknown_columns_instead_of_sqlite_string_fallback():
    with pytest.raises(ValueError):
        compile_plan(TablePlan(table='result',fields=[{'columns':['typo']}]),{'result'}, {'result':['amount']})


def test_bound_review_uses_specs_and_compiles_real_quoted_fields(tmp_path):
    from agent_harness.validation.grounded import bound_contract_review,contract_observations
    from agent_harness.tasks.contracts import Task,Check,Review
    from agent_harness.validation.checks import reconcile_tables
    contract={'active':[{'id':'C1','quote':'保留费用明细'}],'invariants':[]}
    schema=bound_contract_review(contract,True,table_sources={'t1':'in.csv'},artifact_paths=['out.csv'],structured_tables=True)
    assert 'source_sql' not in str(schema.model_json_schema())
    result=schema.model_validate({'results':{'C1':{'evidence_refs':['A1L2'],'feedback':'已核对','status':'satisfied','defect':None}},'issues':[],
        'table_checks':[{'artifact_path':'out.csv','purpose':'逐行金额','source':{'table':'t1','fields':[{'columns':['费用(元)']}]},'artifact':{'table':'result','fields':[{'columns':['金额(元)']}]}}]})
    payload={'work_contract':contract,'input_content':{'in.csv':{'content':'费用(元)\n0\n12\n'}},'artifact_content':{'out.csv':{'content':'金额(元)\n0\n12\n'}}}
    observations=contract_observations(result,payload,table_sources={'t1':'in.csv'})
    w=Workspace(tmp_path);w.write('out.csv','金额(元)\n0\n12\n')
    task=Task(user_id='u',objective='费用',inputs={'in.csv':'费用(元)\n0\n12\n'},checks=[Check(kind='exists',path='out.csv')])
    review=Review(passed=True,findings=[],table_checks=observations.table_checks)
    assert all(f.passed for f in reconcile_tables(task,w,review,{'out.csv'}))
    w.write('out.csv','金额(元)\n0\n13\n')
    assert not all(f.passed for f in reconcile_tables(task,w,review,{'out.csv'}))


def test_value_projection_accepts_natural_multiple_column_selection(tmp_path):
    w=Workspace(tmp_path);w.write('x.csv','a,b,c\n1,2,3\n')
    plan=TablePlan(table='result',fields=[{'columns':['a','b','c']}])
    assert query_tables(w,{'result':'x.csv'},compile_plan(plan,{'result'}))['rows']==[{'c0':'1','c1':'2','c2':'3'}]


def test_product_preserves_unknown_rows_without_treating_them_as_zero(tmp_path):
    w=Workspace(tmp_path);w.write('x.csv','price,qty\n0,2\n,3\n0.1,3\n')
    plan=TablePlan(table='result',fields=[{'operation':'product','columns':['price','qty']}])
    rows=query_tables(w,{'result':'x.csv'},compile_plan(plan,{'result'}))['rows']
    assert rows==[{'c0':'0'},{'c0':''},{'c0':'0.3'}]
