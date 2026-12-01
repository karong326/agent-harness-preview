import pytest
from agent_harness.validation.facts import requirement_sources,resolve_requirements,compare_facts

def fact(ref,state,**updates):
    return {'entity':'handouts','attribute':'preparation','scope':'this event','version':'current',
            'assertion':'current','kind':'state','value':state,'unit':'','evidence_refs':[ref],**updates}

def test_later_requirement_replaces_only_same_topic_and_retains_provenance():
    sources=requirement_sources({'objective':'Four people. Budget 160.','current_request':'Six people.',
        'human_inputs':[{'question':'Duration?','answer':'Thirty minutes.'}]})
    values=[{'topic':'headcount','source_ref':'R1','quote':'Four people.'},
            {'topic':'budget','source_ref':'R1','quote':'Budget 160.'},
            {'topic':'headcount','source_ref':'R2','quote':'Six people.'},
            {'topic':'duration','source_ref':'R3','quote':'Thirty minutes.'}]
    result=resolve_requirements(values,sources)
    assert {x['topic']:x['quote'] for x in result['active']}=={'headcount':'Six people.','budget':'Budget 160.','duration':'Thirty minutes.'}
    assert result['superseded'][0]['quote']=='Four people.'
    assert result['superseded'][0]['replaced_by']=='R2'

def test_invented_requirement_or_unknown_source_is_rejected():
    sources=requirement_sources({'objective':'Budget 160.'})
    with pytest.raises(ValueError):resolve_requirements([{'topic':'budget','source_ref':'R1','quote':'Budget 200.'}],sources)

def test_statement_order_within_original_objective_is_preserved():
    sources=requirement_sources({'objective':'Four people. Update: Six people.'})
    result=resolve_requirements([{'topic':'headcount','source_ref':'R1','quote':'Six people.'},
        {'topic':'headcount','source_ref':'R1','quote':'Four people.'}],sources)
    assert result['active'][0]['quote']=='Six people.'

def test_same_current_property_conflict_is_detected_even_if_model_passes():
    refs={'a':{'path':'plan.md','text':'Handouts are not ready.'},'b':{'path':'notice.md','text':'We have prepared handouts.'}}
    conflicts=compare_facts([fact('a','pending'),fact('b','completed')],refs)
    assert len(conflicts)==1 and not conflicts[0].passed
    assert 'plan.md' in conflicts[0].evidence and 'notice.md' in conflicts[0].evidence

@pytest.mark.parametrize('updates',[
    {'entity':'water cups'}, {'attribute':'availability'}, {'scope':'another event'},
    {'version':'previous'}, {'assertion':'proposal'}, {'value':'unknown'},
])
def test_different_objects_properties_versions_and_proposals_are_not_conflicts(updates):
    refs={'a':{'path':'plan.md','text':'Original'},'b':{'path':'notice.md','text':'Another'}}
    assert not compare_facts([fact('a','pending'),fact('b','completed',**updates)],refs)

def test_fact_cannot_reference_an_unread_document():
    with pytest.raises(ValueError):compare_facts([fact('unknown','completed')],{})
