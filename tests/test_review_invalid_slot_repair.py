from agent_harness.validation.grounded import bound_contract_review,prepare_review_repair,merge_review_repair


def test_invalid_assessment_is_reasked_without_losing_valid_business_defect():
    schema=bound_contract_review({'active':[{'id':'C1'},{'id':'C2'}]})
    defect={'status':'defect','evidence_refs':['A1L2'],'feedback':'24人却仅计20人','correction':'按实际需求与最低量取大值'}
    invalid={'status':'satisfied','evidence_refs':[],'feedback':'未涉及具体日期','correction':''}
    repaired=prepare_review_repair(schema,{'results':{'C1':defect,'C2':invalid}})
    assert repaired is not None
    pending,partial,missing=repaired
    assert missing==['C2'] and partial['results']['C1']==defect
    good={**invalid,'evidence_refs':['A1L1']}
    result=merge_review_repair(schema,partial,pending.model_validate({'results':{'C2':good}}))
    assert result.results.C1.status=='defect'


def test_no_results_or_unrelated_extra_fields_are_not_silently_accepted():
    schema=bound_contract_review({'active':[{'id':'C1'}]})
    assert prepare_review_repair(schema,{'results':{},'unexpected':True}) is None
