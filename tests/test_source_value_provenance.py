import pytest
from agent_harness.tasks.work_contract import merge_contract
from agent_harness.tasks.effective_sources import effective_inputs

INPUTS={'费用.csv':'item,unit_price,unit,quantity\n午餐,35,人,10\n',
        '新报价.txt':'2026年10月9日：本次午餐32元/人。茶歇20元/人。10人报价320元。'}


def proposal(value='32',reference='新报价.txt::本次午餐'):
    return {'requirements':[{'topic':'新价','quote':'按新报价更新'}],
      'source_updates':[{'table':'费用.csv','column':'unit_price','where':{'item':'午餐'},
        'value':value,'value_source':reference,'quote':'按新报价更新'}]}


def test_authority_comes_from_user_and_number_from_frozen_document():
    c=merge_contract({},'按新报价更新',proposal(),[],source_inputs=INPUTS)
    assert '午餐,32,人,10' in effective_inputs(INPUTS,c)['费用.csv']
    assert c['source_updates'][0]['value_source_sha256']
    assert '午餐,35,人,10' in INPUTS['费用.csv']


def test_exact_source_phrase_may_include_the_value_without_reading_the_next_item():
    c=merge_contract({},'按新报价更新',proposal(reference='新报价.txt::本次午餐32元/人'),[],source_inputs=INPUTS)
    assert '午餐,32,人,10' in effective_inputs(INPUTS,c)['费用.csv']


def test_backend_binds_unique_real_evidence_when_model_omits_the_reference():
    c=merge_contract({},'按新报价更新',proposal(reference=''),[],source_inputs=INPUTS)
    assert c['source_updates'][0]['value_source']=='新报价.txt::午餐'
    assert c['source_updates'][0]['value_source_sha256']
    with pytest.raises(ValueError):merge_contract({},'按新报价更新',proposal(reference=''),[],
        source_inputs={**INPUTS,'另一份.txt':INPUTS['新报价.txt']})
    with pytest.raises(ValueError):merge_contract({},'按新报价更新',proposal('37',reference=''),[],source_inputs=INPUTS)


def test_inexact_locator_can_be_rebound_only_inside_the_same_real_document():
    c=merge_contract({},'按新报价更新',proposal(reference='新报价.txt::午餐单价'),[],source_inputs=INPUTS)
    assert c['source_updates'][0]['value_source']=='新报价.txt::午餐'


def test_repeating_an_unchanged_fact_does_not_rebind_it_to_unrelated_new_words():
    first=merge_contract({},'按新报价更新',proposal(),[],source_inputs=INPUTS)
    repeat=proposal(reference='');repeat['requirements']=[{'topic':'汇总','quote':'补上汇总'}]
    repeat['source_updates'][0]['quote']='补上汇总'
    second=merge_contract(first,'补上汇总',repeat,[],source_inputs=INPUTS)
    assert second['source_updates']==first['source_updates']
    repeat['source_updates'][0]['value']='33'
    with pytest.raises(ValueError):merge_contract(first,'补上汇总',repeat,[],source_inputs=INPUTS)


@pytest.mark.parametrize('value,reference',[('37','新报价.txt::本次午餐'),('32','缺失.txt::午餐'),('32','prior-output/报价.txt::午餐')])
def test_missing_or_fabricated_value_evidence_is_rejected(value,reference):
    with pytest.raises(ValueError):merge_contract({},'按新报价更新',proposal(value,reference),[],source_inputs=INPUTS)


def test_changed_evidence_cannot_be_reused_but_explicit_new_binding_can_replace_it():
    first=merge_contract({},'按新报价更新',proposal(),[],source_inputs=INPUTS)
    changed={**INPUTS,'新报价.txt':INPUTS['新报价.txt'].replace('午餐32','午餐37')}
    with pytest.raises(ValueError):effective_inputs(changed,first)
    second=merge_contract(first,'按新报价更新',proposal('37'),[],source_inputs=changed)
    assert '午餐,37,人,10' in effective_inputs(changed,second)['费用.csv']


def test_csv_reference_uses_real_record_and_column_with_matching_entity():
    inputs={**INPUTS,'新价.csv':'item,unit_price\n午餐,32\n茶歇,20\n'}
    value=proposal(reference='新价.csv::R1.unit_price')
    c=merge_contract({},'按新报价更新',value,[],source_inputs=inputs)
    assert '午餐,32,人,10' in effective_inputs(inputs,c)['费用.csv']
    with pytest.raises(ValueError):merge_contract({},'按新报价更新',proposal('20','新价.csv::R2.unit_price'),[],source_inputs=inputs)


def test_generated_draft_and_negative_instruction_cannot_authorize_a_source_change():
    with pytest.raises(ValueError):merge_contract({'files':{'新报价.txt':{'mode':'create'}}},'按新报价更新',proposal(),[],source_inputs=INPUTS)
    p=proposal();p['requirements'][0]['quote']='不要按新报价更新';p['source_updates'][0]['quote']='不要按新报价更新'
    with pytest.raises(ValueError):merge_contract({},'不要按新报价更新',p,[],source_inputs=INPUTS)


def test_generated_table_cannot_be_promoted_to_original_source():
    with pytest.raises(ValueError):merge_contract({},'按新报价更新',proposal(),['费用.csv'],source_inputs=INPUTS)
