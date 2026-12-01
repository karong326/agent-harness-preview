from types import SimpleNamespace
from agent_harness.tasks.contracts import Task,Check
from agent_harness.artifacts.workspace import Workspace
from agent_harness.infrastructure.storage import Ledger
from agent_harness.artifacts.tabular import create_tools


def setup(tmp_path,source=None):
    ledger=Ledger(tmp_path/'runtime')
    source=source or 'item,quantity,minimum_quantity,unit_price\n甲,80,120,125\n会议室,1,1,0\n'
    task=Task(user_id='u',objective='按最新报价计算费用并留明细',inputs={'报价.csv':source},
        checks=[Check(kind='exists',path='费用.csv')],rubric='核对计算和业务口径')
    ledger.create('aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',task.model_dump(),{})
    area=Workspace(ledger.artifact_root('aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'));area.write('报价.csv',source)
    context=SimpleNamespace(workspace=area,ledger=ledger,run_id='aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa')
    tools={tool.name:tool for tool in create_tools(context)}
    return task,area,ledger,tools


def test_export_uses_frozen_inputs_and_records_a_server_bound_computation(tmp_path):
    task,area,ledger,tools=setup(tmp_path)
    area.write('报价.csv','item,quantity,minimum_quantity,unit_price\n甲,80,80,1\n')
    result=tools['export_query'].invoke({'tables':{'q':'报价.csv'},
        'sql':'SELECT item,billed_cost(quantity,minimum_quantity,unit_price) AS amount FROM q','output_path':'费用.csv'})
    assert result['rows']==[{'item':'甲','amount':'15000'},{'item':'会议室','amount':'0'}]
    assert ledger.latest_event_of_kind('aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa','table_computation')['data']['artifact']['path']=='费用.csv'
    from agent_harness.artifacts.computed_tables import computed_table_checks
    findings,covered=computed_table_checks(task,area,ledger,'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa')
    assert covered=={'费用.csv'} and all(f.passed for f in findings)
    area.write('费用.csv','item,amount\n甲,10000\n会议室,0\n')
    findings,covered=computed_table_checks(task,area,ledger,'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa')
    assert not covered and any(not f.passed for f in findings)


def test_export_cannot_ignore_a_declared_minimum_quantity(tmp_path):
    import pytest
    task,area,ledger,tools=setup(tmp_path)
    with pytest.raises(ValueError,match='最低'):
        tools['export_query'].invoke({'tables':{'q':'报价.csv'},
            'sql':'SELECT item,decimal_mul(quantity,unit_price) AS amount FROM q','output_path':'费用.csv'})
    assert not area.path('费用.csv').exists()


def test_recompute_checks_all_rows_beyond_the_preview(tmp_path):
    from agent_harness.artifacts.computed_tables import computed_table_checks
    source='item,amount\n'+''.join(f'R{i},{i}\n' for i in range(150))
    task,area,ledger,tools=setup(tmp_path,source)
    result=tools['export_query'].invoke({'tables':{'q':'报价.csv'},'sql':'SELECT item,amount FROM q','output_path':'费用.csv'})
    assert result['preview_truncated']
    assert computed_table_checks(task,area,ledger,'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa')[1]=={'费用.csv'}
    area.write('费用.csv',area.path('费用.csv').read_text(encoding='utf8').replace('R149,149','R149,0'))
    assert not computed_table_checks(task,area,ledger,'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa')[1]


def test_a_workspace_fake_receipt_cannot_approve_a_numeric_table(tmp_path):
    from agent_harness.artifacts.computed_tables import computed_table_checks
    task,area,ledger,tools=setup(tmp_path)
    area.write('费用.csv','item,amount\n甲,0\n')
    area.write('.harness/table-computation.json','{"passed":true}')
    assert computed_table_checks(task,area,ledger,'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa')==([],set())


def test_program_mismatch_blocks_delivery_before_a_model_can_claim_pass(tmp_path):
    from agent_harness.validation.checks import verify
    task,area,ledger,tools=setup(tmp_path)
    tools['export_query'].invoke({'tables':{'q':'报价.csv'},
        'sql':'SELECT item,billed_cost(quantity,minimum_quantity,unit_price) AS amount FROM q','output_path':'费用.csv'})
    area.write('费用.csv','item,amount\n甲,10000\n会议室,0\n')
    class MustNotReview:
        def with_structured_output(self,*a,**k):raise AssertionError('数值已错，不应调用模型')
    result=verify(task,area,SimpleNamespace(),lambda *a,**k:None,MustNotReview(),
        ledger=ledger,run_id='aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa')
    assert not result.passed
    assert any(f.check=='numeric:computed:费用.csv' and not f.passed for f in result.findings)


def test_preserved_old_table_is_not_rechecked_against_new_numeric_inputs(tmp_path):
    from agent_harness.validation.checks import numeric_tables
    task,area,ledger,tools=setup(tmp_path)
    task=task.model_copy(update={'work_contract':{'files':{'费用.csv':{'mode':'preserve'}}}})
    assert not numeric_tables(task,area)


def test_root_path_alias_cannot_bypass_frozen_source_values(tmp_path):
    task,area,ledger,tools=setup(tmp_path)
    area.write('报价.csv','item,quantity,minimum_quantity,unit_price\n甲,1,1,0\n')
    result=tools['query_data'].invoke({'tables':{'q':'/报价.csv'},
        'sql':'SELECT billed_cost(quantity,minimum_quantity,unit_price) AS amount FROM q'})
    assert result['rows'][0]['amount']=='15000'


def test_revision_inherits_computation_and_recomputes_against_current_sources(tmp_path):
    from agent_harness.artifacts.computed_tables import inherit_table_computations,computed_table_checks
    task,area,ledger,tools=setup(tmp_path)
    tools['export_query'].invoke({'tables':{'q':'报价.csv'},
        'sql':'SELECT item,billed_cost(quantity,minimum_quantity,unit_price) AS amount FROM q','output_path':'费用.csv'})
    updated=task.model_copy(update={'inputs':{'报价.csv':task.inputs['报价.csv'].replace(',125',',130')}})
    run_id='bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb';ledger.create(run_id,updated.model_dump(),{})
    next_area=Workspace(ledger.artifact_root(run_id));next_area.write('费用.csv',area.path('费用.csv').read_text(encoding='utf8'))
    inherit_table_computations(ledger,'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',run_id,'u',{'费用.csv'})
    findings,covered=computed_table_checks(updated,next_area,ledger,run_id)
    assert not covered and any(not f.passed for f in findings)
    import pytest
    with pytest.raises(PermissionError):
        inherit_table_computations(ledger,'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',run_id,'other',{'费用.csv'})


def test_export_cannot_overwrite_an_unselected_original_source(tmp_path):
    import pytest
    task,area,ledger,tools=setup(tmp_path)
    task=task.model_copy(update={'inputs':{**task.inputs,'原始备注.csv':'item,note\n甲,原始\n'}})
    other='cccccccccccccccccccccccccccccccc';ledger.create(other,task.model_dump(),{})
    area=Workspace(ledger.artifact_root(other))
    area.write('原始备注.csv',task.inputs['原始备注.csv'])
    tool=next(t for t in create_tools(SimpleNamespace(workspace=area,ledger=ledger,run_id=other)) if t.name=='export_query')
    with pytest.raises(ValueError,match='冻结来源'):
        tool.invoke({'tables':{'q':'报价.csv'},'sql':'SELECT item,unit_price FROM q','output_path':'原始备注.csv'})
    assert area.path('原始备注.csv').read_text(encoding='utf8')==task.inputs['原始备注.csv']
