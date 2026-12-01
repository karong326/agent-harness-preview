import pytest
from agent_harness.validation.grounded import bound_contract_review,contract_observations,observed_review


def fixture():
    contract={'active':[{'id':'u1','topic':'比较费用','quote':'比较费用'}],
      'invariants':[{'id':'i1','kind':'correctness','topic':'日期依据','quote':'日期需要真实依据'}]}
    schema=bound_contract_review(contract)
    raw={'results':{
      'u1':{'status':'satisfied','evidence_refs':['A1L1'],'feedback':'已比较费用','correction':''},
      'i1':{'status':'not_applicable','evidence_refs':[],'feedback':'仅比较许可费用，未陈述具体日期或时刻','correction':''}}}
    payload={'objective':'比较费用','work_contract':contract,'artifact_content':{'比较.md':'三家费用比较，均未采购。'}}
    return schema,raw,payload


def test_inapplicable_correctness_check_is_explicit_and_does_not_invent_references():
    schema,raw,payload=fixture()
    result=observed_review(contract_observations(schema.model_validate(raw),payload),payload)
    assert result.passed
    assert result.findings[-1].evidence==''
    assert '不适用' in result.findings[-1].feedback


def test_user_obligation_cannot_be_discarded_as_inapplicable():
    schema,raw,_=fixture()
    raw['results']['u1']={'status':'not_applicable','evidence_refs':[],'feedback':'不检查费用','correction':''}
    with pytest.raises(ValueError):schema.model_validate(raw)


@pytest.mark.parametrize('text', ['资料截至2026年10月','活动在下周四','开始时间10:30','评审日期2026-10-25'])
def test_actual_date_statement_cannot_be_waived_by_an_inapplicable_verdict(text):
    schema,raw,payload=fixture()
    payload['work_contract']['invariants'][0]['id']='invariant-date-provenance'
    payload['artifact_content']['比较.md']+='\n'+text
    raw['results']['invariant-date-provenance']=raw['results'].pop('i1')
    response=bound_contract_review(payload['work_contract']).model_validate(raw)
    with pytest.raises(ValueError,match='日期|时刻'):contract_observations(response,payload)


@pytest.mark.parametrize('status', ['satisfied','defect'])
def test_applicable_correctness_results_still_require_actual_evidence(status):
    schema,raw,_=fixture()
    raw['results']['i1'].update(status=status,correction='修正日期' if status=='defect' else '')
    with pytest.raises(ValueError):schema.model_validate(raw)


def test_semantically_invalid_slot_is_not_frozen_during_partial_repair():
    from agent_harness.validation.grounded import prepare_review_repair,validate_contract_slot
    schema,raw,payload=fixture()
    payload['work_contract']['invariants'][0]['id']='invariant-date-provenance'
    raw['results']['invariant-date-provenance']=raw['results'].pop('i1')
    payload['artifact_content']['比较.md']+='\n资料截至2026年10月'
    schema=bound_contract_review(payload['work_contract'])
    pending,partial,missing=prepare_review_repair(schema,raw,
      validate_slot=lambda key,value:validate_contract_slot(key,value,payload))
    assert missing==['invariant-date-provenance']
    assert list(partial['results'])==['u1']
