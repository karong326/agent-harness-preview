from types import SimpleNamespace
import pytest
from agent_harness.tasks.contracts import Task,Check
from agent_harness.artifacts.workspace import Workspace
from agent_harness.validation.checks import verify


@pytest.mark.parametrize('quote', ['二十万是两年的钱。', '2年预算20万元。', '预算人民币200,000元，分2年使用'])
def test_money_is_distinguished_from_period_and_headcount(tmp_path, quote):
    from agent_harness.tasks.bound_constraints import ValueLocation, located_values
    value = located_values(ValueLocation(scope='user',kind='number'),None,Workspace(tmp_path),quote,{})
    assert value == [200000]


@pytest.mark.parametrize('quote', ['预算20万元还是25万元未定', '20万人，2年', '80人，明年160人', '人数10，预算900元', '预算20万元和100美元'])
def test_ambiguous_money_and_non_money_counts_still_require_position(tmp_path, quote):
    from agent_harness.tasks.bound_constraints import ValueLocation, located_values
    with pytest.raises(ValueError):
        located_values(ValueLocation(scope='user',kind='number'),None,Workspace(tmp_path),quote,{})


def test_scalar_anchor_order_and_known_zero_are_preserved():
    from agent_harness.tasks.bound_constraints import ValueLocation,scalar
    location=ValueLocation(scope='user',kind='number')
    assert scalar('10人，预算900元',location)==10
    assert scalar('0元',location)==0
    assert scalar('20万',location)==200000
    assert scalar('RMB200',location)==200
    with pytest.raises(ValueError):scalar('USD100',ValueLocation(scope='user',kind='number',unit='元'))


def test_compact_chinese_budget_is_kept_as_a_program_check():
    from agent_harness.tasks.work_contract import compile_model_contract
    delta={'requirements':[{'topic':'两年预算','quote':'二十万是两年的钱。'}],
      'file_changes':[{'path':'采购比较.md','mode':'create','quote':'二十万是两年的钱。'}],
      'constraints':[{'topic':'两年预算上限','operation':'lte','kind':'number',
        'target':'采购比较.md::两年合计','references':['@user'],'quote':'二十万是两年的钱。'}]}
    result=compile_model_contract(delta,'二十万是两年的钱。',{},[],{})
    assert len(result['constraints'])==1 and not result.get('deferred_checks')


def test_scaled_budget_is_checked_against_actual_artifact(tmp_path):
    from agent_harness.tasks.bound_constraints import evaluate_constraints
    area=Workspace(tmp_path);area.write('安排.md','两年合计：250000元')
    task=task_with([{'topic':'两年预算','operation':'lte','quote':'二十万是两年的钱',
      'target':{'scope':'artifact','path':'安排.md','anchor':'两年合计','kind':'number'},
      'references':[{'scope':'user','kind':'number'}]}])
    assert not evaluate_constraints(task,area)[0].passed
    area.write('安排.md','两年合计：19万元')
    assert evaluate_constraints(task,area)[0].passed


def task_with(constraints,inputs=None):
    return Task(user_id='u',objective='按来源完成安排和汇总',checks=[Check(kind='exists',path='安排.md')],
        inputs=inputs or {},work_contract={'constraints':constraints})


def test_same_business_topic_in_a_new_file_does_not_replace_or_block_old_file_checks():
    from agent_harness.tasks.work_contract import merge_contract,compile_model_contract
    old={'topic':'人数','operation':'eq','target':{'scope':'artifact','path':'旧稿.md','anchor':'人数','kind':'number'},
         'references':[{'scope':'user','kind':'number'}],'quote':'人数10人'}
    p={'requirements':[{'topic':'人数','quote':'人数10人'}],
       'file_changes':[{'path':'旧稿.md','mode':'create','quote':'人数10人'}],'constraints':[old]}
    first=merge_contract({},'人数10人',p,[],source_inputs={})
    delta={'requirements':[{'topic':'新文档','quote':'人数10人，另存Word'}],
       'file_changes':[{'path':'新稿.docx','mode':'create','quote':'人数10人，另存Word'}],
       'constraints':[{**old,'target':{**old['target'],'path':'新稿.docx'},'quote':'人数10人，另存Word'}]}
    both=merge_contract(first,'人数10人，另存Word',delta,['旧稿.md'],source_inputs={})
    assert {c['target']['path'] for c in both['constraints']}=={'旧稿.md','新稿.docx'}
    delta['constraints']=[{'topic':'人数','operation':'eq','kind':'number','target':'新稿.docx::attendees',
        'references':['@user'],'quote':'人数10人，另存Word'}]
    compiled=compile_model_contract(delta,'人数10人，另存Word',first,['旧稿.md'],{})
    assert compiled['constraints']==[] and compiled['deferred_checks']
    delta['constraints']=[{'topic':'人数','operation':'eq','kind':'number','target':'旧稿.md::人数',
        'references':['@user'],'quote':'另存Word'}]
    kept=compile_model_contract(delta,'人数10人，另存Word',first,['旧稿.md'],{})
    retained=merge_contract(first,'人数10人，另存Word',kept,['旧稿.md'],source_inputs={})
    assert retained['constraints']==first['constraints']


def test_arrival_bound_rejects_early_start_without_a_model_judge(tmp_path):
    area=Workspace(tmp_path/'workspace');area.write('安排.md','09:30–10:15 讲师分享')
    task=task_with([{'topic':'分享不能早于到场','operation':'gte',
        'target':{'scope':'artifact','path':'安排.md','anchor':'讲师分享','kind':'time','after_anchor':False},
        'references':[{'scope':'source','path':'讨论.md','anchor':'讲师','kind':'time'}],
        'quote':'按资料安排'}],{'讨论.md':'讲师10点才能到。'})
    result=verify(task,area,SimpleNamespace(),lambda *a,**k:None)
    assert not result.passed
    area.write('安排.md','10:00–10:45 讲师分享')
    assert verify(task,area,SimpleNamespace(),lambda *a,**k:None).passed


def test_cost_workbook_budget_cap_also_requires_visible_budget_and_balance(tmp_path):
    from agent_harness.tasks.work_contract import merge_contract
    from agent_harness.tasks.bound_constraints import evaluate_constraints
    from openpyxl import Workbook
    delta={'requirements':[{'topic':'预算','quote':'预算900元'}],
      'file_changes':[{'path':'费用.xlsx','mode':'create','quote':'预算900元','independent':True}],
      'constraints':[{'topic':'预算上限','operation':'lte','target':{'scope':'artifact','path':'费用.xlsx','anchor':'合计','kind':'number'},
        'references':[{'scope':'user','kind':'number'}],'quote':'预算900元'}]}
    c=merge_contract({},'预算900元',delta,[],source_inputs={})
    assert c['files']['费用.xlsx']['independent'] is True
    area=Workspace(tmp_path);book=Workbook();sheet=book.active;sheet.append(['合计',670]);book.save(area.path('费用.xlsx'))
    task=task_with(c['constraints']);findings=evaluate_constraints(task,area)
    assert any(not f.passed for f in findings)
    sheet.append(['预算',900]);sheet.append(['余额','=B2-B1']);book.save(area.path('费用.xlsx'))
    assert all(f.passed for f in evaluate_constraints(task,area))
    sheet['B3']=229;book.save(area.path('费用.xlsx'));book.close()
    assert any(not f.passed for f in evaluate_constraints(task,area))


def test_native_workbook_summary_is_checked_from_actual_cells(tmp_path):
    from openpyxl import Workbook
    area=Workspace(tmp_path/'workspace');area.write('安排.md','安排')
    book=Workbook();sheet=book.active;sheet.title='费用'
    for row in [('预算',900),('餐费',320),('茶歇',200),('交通',150),('合计','=SUM(B2:B4)'),('余额','=B1-B5')]:sheet.append(row)
    book.save(area.path('费用.xlsx'));book.close()
    ref=lambda cell:{'scope':'artifact','path':'费用.xlsx','sheet':'费用','cell':cell,'kind':'number','unit':'元'}
    constraints=[{'topic':'预算','operation':'eq','target':ref('B1'),
      'references':[{'scope':'user','anchor':'预算','kind':'number','unit':'元'}],'quote':'预算900元'},
      {'topic':'合计','operation':'sum','target':ref('B5'),'references':[ref('B2:B4')],'quote':'保留汇总'},
      {'topic':'余额','operation':'subtract','target':ref('B6'),'references':[ref('B1'),ref('B5')],'quote':'保留余额'}]
    task=task_with(constraints)
    assert verify(task,area,SimpleNamespace(),lambda *a,**k:None).passed
    from openpyxl import load_workbook
    book=load_workbook(area.path('费用.xlsx'));book['费用']['B6']=None;book.save(area.path('费用.xlsx'));book.close()
    assert not verify(task,area,SimpleNamespace(),lambda *a,**k:None).passed


def test_missing_and_ambiguous_anchors_are_not_passed(tmp_path):
    area=Workspace(tmp_path/'workspace');area.write('安排.md','预算900元\n预算1000元')
    constraint={'topic':'预算唯一','operation':'present','target':{'scope':'artifact','path':'安排.md','anchor':'预算'},'quote':'预算'}
    assert not verify(task_with([constraint]),area,SimpleNamespace(),lambda *a,**k:None).passed


@pytest.mark.parametrize('formula',['=B1','=SUM(B1:B2)','=1/0','=HYPERLINK("https://example.com","x")'])
def test_unproven_or_cyclic_formulas_do_not_pass(tmp_path,formula):
    from openpyxl import Workbook
    from agent_harness.tasks.bound_constraints import evaluate_constraints
    area=Workspace(tmp_path/'workspace');book=Workbook();book.active['B1']=formula
    book.save(area.path('费用.xlsx'));book.close()
    constraint={'topic':'预算','operation':'present','target':{'scope':'artifact','path':'费用.xlsx','cell':'B1','kind':'number'}}
    assert not evaluate_constraints(task_with([constraint]),area)[0].passed


def test_explicit_zero_is_valid_but_missing_label_neighbor_fails(tmp_path):
    from openpyxl import Workbook,load_workbook
    from agent_harness.tasks.bound_constraints import evaluate_constraints
    area=Workspace(tmp_path/'workspace');book=Workbook();book.active.append(['场地费',0])
    book.save(area.path('费用.xlsx'));book.close()
    constraint={'topic':'场地费','operation':'eq','target':{'scope':'artifact','path':'费用.xlsx','anchor':'场地费','kind':'number'},
        'references':[{'scope':'user','anchor':'费用','kind':'number'}],'quote':'费用0元'}
    task=task_with([constraint]);assert evaluate_constraints(task,area)[0].passed
    book=load_workbook(area.path('费用.xlsx'));book.active['B1']=None;book.save(area.path('费用.xlsx'));book.close()
    assert not evaluate_constraints(task,area)[0].passed


def test_different_units_are_rejected_and_preserved_versions_are_not_rebased(tmp_path):
    from agent_harness.tasks.bound_constraints import BoundConstraint,evaluate_constraints
    with pytest.raises(ValueError,match='单位'):
        BoundConstraint.model_validate({'topic':'费用','operation':'eq',
          'target':{'scope':'artifact','path':'费用.xlsx','anchor':'费用','unit':'元'},
          'references':[{'scope':'user','unit':'美元'}]})
    area=Workspace(tmp_path/'workspace');area.write('安排.md','人数8')
    task=task_with([{'topic':'旧稿人数','operation':'eq','target':{'scope':'artifact','path':'安排.md','anchor':'人数','kind':'number'},
        'references':[{'scope':'user','anchor':'人数','kind':'number'}],'quote':'人数10'}])
    assert not evaluate_constraints(task,area)[0].passed
    task.work_contract['files']={'安排.md':{'mode':'preserve'}}
    assert evaluate_constraints(task,area)==[]


def test_failed_program_constraint_stops_model_review_instead_of_being_overridden(tmp_path):
    class Reviewer:
        def with_structured_output(self,*args,**kwargs):raise AssertionError('程序失败无需调用复核模型')
    area=Workspace(tmp_path/'workspace');area.write('安排.md','人数8')
    task=task_with([{'topic':'人数','operation':'eq','target':{'scope':'artifact','path':'安排.md','anchor':'人数','kind':'number'},
       'references':[{'scope':'user','anchor':'人数','kind':'number'}],'quote':'人数10'}])
    task.rubric='内容需正确'
    assert not verify(task,area,SimpleNamespace(),lambda *a,**k:None,Reviewer()).passed


def test_short_user_source_can_bind_one_unambiguous_value_without_inventing_a_layout(tmp_path):
    from agent_harness.tasks.bound_constraints import located_values,ValueLocation
    loc=ValueLocation(scope='user',kind='number')
    assert located_values(loc,None,None,'预算900元',{})==[900]
    with pytest.raises(ValueError,match='不唯一'):located_values(loc,None,None,'人数10，预算900',{})


def test_compact_wire_is_compiled_to_trusted_roles_and_safe_positions():
    from agent_harness.tasks.bound_constraints import expand_compact_constraints,BoundConstraint
    proposal={'constraints':[{'topic':'到场','operation':'gte','kind':'time',
        'target':'安排.docx::讲师分享','references':['讨论.md::讲师只能'],'source_id':'U1'},
        {'topic':'合计','operation':'sum','kind':'number','target':'费用.xlsx::合计',
         'references':['费用.xlsx::B2:B4'],'source_id':'U1'}]}
    expanded=expand_compact_constraints(proposal,{'讨论.md':'讲师只能10点到'})
    rules=[BoundConstraint.model_validate(x) for x in expanded['constraints']]
    assert rules[0].target.scope=='artifact' and rules[0].target.after_anchor is False
    assert rules[0].references[0].scope=='source'
    assert rules[1].target.anchor=='合计' and rules[1].references[0].cell=='B2:B4'
    assert proposal['constraints'][0]['kind']=='time'


def test_time_bounds_cannot_use_generated_values_as_original_business_evidence():
    from agent_harness.tasks.bound_constraints import BoundConstraint
    with pytest.raises(ValueError,match='原始'):
        BoundConstraint.model_validate({'topic':'活动时长','operation':'lte','target':{
            'scope':'artifact','path':'安排.md','anchor':'结束时间','kind':'time'},
            'references':[{'scope':'artifact','path':'安排.md','anchor':'开始时间','kind':'time'}]})


def test_native_and_scientific_numbers_keep_their_magnitude():
    from decimal import Decimal
    from agent_harness.tasks.bound_constraints import scalar,ValueLocation
    loc=ValueLocation(scope='user',kind='number')
    assert scalar(Decimal('1E+20'),loc)==Decimal('1E+20')
    assert scalar('预算1e+3元',loc)==1000


@pytest.mark.parametrize('path,previous',[('prior-output/旧安排.docx.txt',{}),
    ('旧安排.md',{'files':{'旧安排.md':{'mode':'create'}}})])
def test_old_generated_draft_cannot_become_a_frozen_business_time_source(path,previous):
    from agent_harness.tasks.work_contract import compile_model_contract
    delta={'requirements':[{'topic':'安排','quote':'更新安排'}],
        'file_changes':[{'path':'新安排.md','mode':'create','quote':'更新安排'}],
        'constraints':[{'topic':'讲师到场','operation':'gte','kind':'time','target':'新安排.md::讲师分享',
            'references':[path+'::讲师到场'],'quote':'更新安排'}]}
    result=compile_model_contract(delta,'更新安排',previous,list(previous.get('files',{})),{path:'讲师到场09:30'})
    assert not result['constraints'] and len(result['deferred_checks'])==1


def test_chinese_document_is_not_forced_to_expose_an_invented_english_field():
    from agent_harness.tasks.work_contract import compile_model_contract
    delta={'requirements':[{'topic':'人数','quote':'人数确认10人'}],
        'file_changes':[{'path':'安排.md','mode':'create','quote':'人数确认10人'}],
        'constraints':[{'topic':'人数','operation':'eq','kind':'number','target':'安排.md::attendees',
            'references':['@user'],'quote':'人数确认10人'}]}
    value=compile_model_contract(delta,'人数确认10人',{},[],{})
    assert value['constraints']==[] and '用户语言' in value['deferred_checks'][0]
