from agent_harness.tasks.contracts import Task,Check
from agent_harness.artifacts.workspace import Workspace
from agent_harness.validation.checks import direct_table_reconciliation


def fixture(tmp_path):
    source='item,price,quantity,unit,note\n午餐,32,10,人,原备注\n会议室,0,1,场,免费\n打印,,8,份,待定\n'
    task=Task(user_id='u',objective='更新费用',inputs={'原表.csv':source},checks=[Check(kind='exists',path='费用.csv')])
    return source,task,Workspace(tmp_path)


def test_backend_compares_frozen_numbers_units_zero_and_blank_without_model_query(tmp_path):
    source,task,area=fixture(tmp_path)
    area.write('费用.csv',source.replace('原备注','改写备注')+'合计金额,320,,元,不含打印\n')
    findings,covered=direct_table_reconciliation(task,area)
    assert covered=={'费用.csv'} and all(f.passed for f in findings)
    area.write('费用.csv',source.replace('午餐,32,10','午餐,32,8'))
    findings,covered=direct_table_reconciliation(task,area)
    assert not all(f.passed for f in findings) and not covered
    area.write('费用.csv',source.replace('打印,,8','打印,0,8'))
    assert not all(f.passed for f in direct_table_reconciliation(task,area)[0])


def test_no_ambiguous_source_or_new_business_rows_are_silently_ignored(tmp_path):
    source,task,area=fixture(tmp_path);area.write('费用.csv',source+'新增项目,900,1,项,\n')
    assert direct_table_reconciliation(task,area)==([],set())
    area.write('费用.csv',source)
    task=task.model_copy(update={'inputs':{**task.inputs,'另一个.csv':source}})
    assert direct_table_reconciliation(task,area)==([],set())
