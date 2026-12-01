import json
import pytest
from agent_harness.validation.grounded import bound_contract_review, contract_observations


def test_review_slots_use_flat_correction_and_keep_old_payload_readable():
    schema=bound_contract_review({'active':[{'id':'C1','quote':'预算900元'}]})
    wire=schema.model_json_schema()
    entry=wire['$defs']['RequirementAssessment']
    assert set(entry['properties'])=={'status','evidence_refs','feedback','correction'}
    assert entry['properties']['correction']['type']=='string'
    assert 'correction' in entry['required']
    base={'status':'defect','evidence_refs':['A1L1'],'feedback':'预算未更新'}
    modern=schema.model_validate({'results':{'C1':{**base,'correction':'改成900元'}}})
    old=schema.model_validate({'results':{'C1':{**base,'defect':{'correction':'改成900元'}}}})
    assert modern.model_dump()==old.model_dump()
    assert 'defect' not in modern.results.model_dump()['C1']
    observed=contract_observations(modern,{'work_contract':{'active':[{'id':'C1','quote':'预算900元'}]}})
    assert observed.observations[0].feedback=='需要修正：改成900元'


@pytest.mark.parametrize('value',[
    {'status':'defect','correction':''},
    {'status':'defect','correction':'  '},
    {'status':'satisfied','correction':'改预算'},
    {'status':'defect','correction':'改预算','defect':{'correction':'改人数'}},
    {'status':'satisfied','defect':{'correction':'','extra':'ignored?'}},
])
def test_flat_review_still_rejects_conflicting_or_empty_defects(value):
    schema=bound_contract_review({'active':[{'id':'C1'}]})
    with pytest.raises(ValueError):
        schema.model_validate({'results':{'C1':{'evidence_refs':['A1L1'],'feedback':'核对结果',**value}}})


def test_bound_review_input_provides_current_requirements_once_and_keeps_history():
    from agent_harness.validation.checks import invoke_review
    from test_harness import ScriptModel
    schemas=[];prompts=[]
    class Reviewer(ScriptModel):
        def with_structured_output(self,schema,**kwargs):schemas.append(schema);return self
        def invoke(self,prompt):
            prompts.append(prompt)
            return schemas[-1].model_validate({'results':{'C1':{
                'status':'satisfied','evidence_refs':['A1L1'],'feedback':'预算符合要求','correction':''}}})
    contract={'revision':2,'active':[{'id':'budget','quote':'预算900元'}],
              'invariants':[],'request_history':[{'revision':1,'text':'预算1200元'},
                                               {'revision':2,'text':'预算改为900元'}]}
    payload={'objective':'预算改为900元','work_contract':contract,
             'artifact_content':{'报告.md':{'content':'预算900元'}}}
    assert invoke_review(Reviewer(responses=[]),'Review\n'+json.dumps(payload),lambda *a,**k:None,grounded=True).passed
    wire=json.loads(prompts[0].partition('\n')[2])
    assert wire['review_requirements']==[{'id':'C1','quote':'预算900元'}]
    assert 'active' not in wire['work_contract'] and 'invariants' not in wire['work_contract']
    assert 'requirement_sources' not in wire
    assert wire['work_contract']['request_history']==contract['request_history']
    assert contract['active'][0]['id']=='budget'
