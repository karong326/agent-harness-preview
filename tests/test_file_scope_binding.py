import pytest
from agent_harness.tasks.work_contract import compile_model_contract,merge_contract

PATHS=['团队活动安排.docx','内部准备清单.docx','活动费用明细.xlsx']
REQUEST='费用表里把预算、合计和余额放一起'

def proposal():
    return {'requirements':[{'topic':'费用汇总','quote':REQUEST}],
      'file_changes':[{'path':p,'mode':'modify','quote':REQUEST} for p in PATHS]}

def test_fee_quote_does_not_authorize_rewriting_unrelated_documents():
    plan=compile_model_contract(proposal(),REQUEST,{},PATHS,{})
    contract=merge_contract({},REQUEST,plan,PATHS,source_inputs={})
    assert contract['files']['活动费用明细.xlsx']['mode']=='modify'
    assert contract['files']['团队活动安排.docx']['mode']=='preserve'
    assert contract['files']['内部准备清单.docx']['mode']=='preserve'
    assert plan['deferred_checks']

def test_uncompiled_call_cannot_bypass_quote_target_boundary():
    with pytest.raises(ValueError):merge_contract({},REQUEST,proposal(),PATHS,source_inputs={})

@pytest.mark.parametrize('user_text,path',[
    ('在团队活动安排.docx里更新费用表','团队活动安排.docx'),
    ('Update the budget in 活动费用明细.xlsx','活动费用明细.xlsx'),
    ('请把安排润色一下','团队活动安排.docx')])
def test_explicit_word_table_and_ordinary_edits_are_not_blanket_denied(user_text,path):
    raw={'requirements':[{'topic':'更新','quote':user_text}],
         'file_changes':[{'path':path,'mode':'modify','quote':user_text}]}
    result=merge_contract({},user_text,raw,PATHS,source_inputs={})
    assert result['files'][path]['mode']=='modify'


def test_long_filename_does_not_authorize_a_substring_filename():
    from agent_harness.tasks.file_scope import quote_file_targets
    assert quote_file_targets('Only edit old_budget.xlsx',['budget.xlsx','old_budget.xlsx'])=={'old_budget.xlsx'}
    assert quote_file_targets('edit budget.xlsx and old_budget.xlsx',['budget.xlsx','old_budget.xlsx'])=={'budget.xlsx','old_budget.xlsx'}


def test_reference_file_is_not_mistaken_for_the_edit_destination():
    from agent_harness.tasks.file_scope import quote_file_targets
    paths=['budget.xlsx','团队活动安排.docx']
    assert quote_file_targets('依据budget.xlsx更新团队活动安排文档中的费用表',paths)=={'团队活动安排.docx'}
