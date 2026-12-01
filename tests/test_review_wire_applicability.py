import pytest
from jsonschema import Draft202012Validator
from agent_harness.validation.grounded import bound_contract_review


def schema_and_value():
    schema=bound_contract_review({'active':[{'id':'u','quote':'比较费用'}],
      'invariants':[{'id':'i','kind':'correctness','quote':'核对来源'}]})
    value={'results':{
      'u':{'status':'satisfied','evidence_refs':['A1L1'],'feedback':'已核对','correction':''},
      'i':{'status':'satisfied','evidence_refs':[],'feedback':'已核对','correction':''}}}
    return schema,value


def test_wire_schema_rejects_empty_refs_for_applicable_invariant_as_runtime_does():
    schema,value=schema_and_value()
    assert list(Draft202012Validator(schema.model_json_schema()).iter_errors(value))
    with pytest.raises(ValueError):schema.model_validate(value)


def test_wire_and_runtime_both_allow_explicit_inapplicability_only_for_invariant():
    schema,value=schema_and_value();value['results']['i']['status']='not_applicable'
    assert not list(Draft202012Validator(schema.model_json_schema()).iter_errors(value))
    assert schema.model_validate(value)
    value['results']['u']=dict(value['results']['i'])
    assert list(Draft202012Validator(schema.model_json_schema()).iter_errors(value))
