import json
import pytest
from agent_harness.validation.checks import invoke_review,ReviewProtocolError
from test_harness import ScriptModel,action

def payload():
    return {'objective':'Budget at most 900. Date is undecided.','current_request':'Keep a draft.',
            'rubric':'Check factual consistency.','human_inputs':[],
            'input_content':{'quote.txt':{'content':'Lunch 32 per person'}},
            'artifact_content':{'plan.md':{'content':'Date undecided.\nTotal 670.'}}}

def observation(status='satisfied',**updates):
    return {'check':'budget','status':status,'requirement_source':'user','requirement':'Budget at most 900.',
            'evidence_refs':['A1L2'],'feedback':'Budget is satisfied.',**updates}

def facts(quote='Date undecided.'):
    return [{'entity':'document','attribute':'explicit content','scope':'current','version':'current',
             'assertion':'current','kind':'other','value':quote,'unit':'','evidence_refs':['A1L1']}]


def run_result(items):
    model=ScriptModel(responses=[action('ContentReview',{'facts':facts(),'observations':items,'table_checks':[]},'one'),
                                  action('ContentReview',{'facts':facts(),'observations':items,'table_checks':[]},'two')])
    return invoke_review(model,'Review\n'+json.dumps(payload()),lambda *a,**kw:None,grounded=True)

def test_advisory_cannot_block_valid_business_delivery():
    result=run_result([observation(),observation('advisory',requirement='',feedback='Optionally explain the old budget for traceability.')])
    assert result.passed and all(x.passed for x in result.findings)
    assert '可选建议' in result.findings[-1].feedback

@pytest.mark.parametrize('updates',[
    {'requirement':'Must explain historical budget changes.'},
    {'evidence_refs':['A9L1']},
    {'evidence_refs':['A1L2','A1L99']},
])
def test_failure_requires_current_observation_and_grounded_requirement(updates):
    with pytest.raises(ReviewProtocolError):run_result([observation('defect',**updates)])

def test_actual_current_defect_is_not_hidden():
    result=run_result([observation('defect',requirement_source='correctness',requirement='Arithmetic consistency',feedback='Observed current total contradicts source-based calculation.')])
    assert not result.passed and result.findings[0].evidence=='plan.md：Total 670.'


@pytest.mark.parametrize('valid_hash', [True, False])
def test_retrieved_source_passage_is_accepted_only_for_matching_source_hash(valid_hash):
    from agent_harness.validation.grounded import ContentReview, observed_review
    from agent_harness.tasks.source_evidence import source_passages
    from agent_harness.validation.checks import review_inputs
    data = payload()
    original = {'source.md': '背景\n' * 200 + 'E03从第二周起转去其他项目。\n' + '尾部\n' * 200}
    data['input_content'] = review_inputs(original, 40)
    data['source_passages'] = source_passages(original, focus='E03', budget=60)
    if not valid_hash:
        for item in data['source_passages']:
            item['sha256'] = 'wrong'
    value = ContentReview.model_validate({'facts': facts(), 'observations': [observation('defect',
        requirement_source='source', requirement='E03从第二周起转去其他项目。',
        feedback='人员状态需要与来源核对。')]})
    if valid_hash:
        assert not observed_review(value, data).passed
    else:
        with pytest.raises(ValueError):
            observed_review(value, data)

def test_sdk_unparsed_single_tool_payload_is_revalidated_without_discarding_evidence():
    model=ScriptModel(responses=[action('Review',{'facts':facts(),'observations':[observation()],'table_checks':[]},'legacy-name')])
    result=invoke_review(model,'Review\n'+json.dumps(payload()),lambda *a,**kw:None,grounded=True)
    assert result.passed

def test_valid_review_can_cite_more_than_eight_current_lines():
    from agent_harness.validation.grounded import ContentReview,observed_review
    data=payload();data['artifact_content']={'plan.md':{'content':'\n'.join('item '+str(i) for i in range(10))}}
    value=ContentReview.model_validate({'facts':facts('item 0'),'observations':[observation(evidence_refs=['A1L'+str(i) for i in range(1,11)])]})
    assert observed_review(value,data).passed

def test_extracted_facts_override_a_missed_conflict_without_adding_a_model_call():
    from agent_harness.validation.grounded import ContentReview,observed_review
    data=payload();data['artifact_content']={'plan.md':{'content':'Handouts not ready.\nHandouts already prepared.'}}
    facts=[{'entity':'Handouts','attribute':'preparation','scope':'event','version':'current','assertion':'current','kind':'state',
            'value':value,'unit':'','evidence_refs':[ref]} for value,quote,ref in
           [('pending','not ready','A1L1'),('completed','already prepared','A1L2')]]
    review=ContentReview.model_validate({'facts':facts,'observations':[observation()]})
    assert not observed_review(review,data).passed

def test_conflict_label_without_comparable_conflicting_facts_is_a_reviewer_error():
    from agent_harness.validation.grounded import ContentReview,observed_review
    value=ContentReview.model_validate({'facts':facts(),'observations':[observation('defect',defect_type='conflict',
        requirement_source='correctness',requirement='Assumed contradiction')]})
    with pytest.raises(ValueError,match='可比较'):observed_review(value,payload())

def test_superseded_user_requirement_cannot_trigger_artifact_repair():
    from agent_harness.validation.grounded import ContentReview,observed_review
    data=payload();data.update(objective='Four people.',current_request='Six people.')
    value=ContentReview.model_validate({'facts':facts(),'requirements':[
        {'topic':'headcount','source_ref':'R1','quote':'Four people.'},
        {'topic':'headcount','source_ref':'R2','quote':'Six people.'}],
        'observations':[observation('defect',requirement='Four people.')]})
    with pytest.raises(ValueError,match='后续用户指令取代'):observed_review(value,data)


@pytest.mark.parametrize('kind,value',[('state','done'),('number','NaN'),('number','Infinity'),('number','several')])
def test_uncomparable_fact_values_are_rejected(kind,value):
    from agent_harness.validation.grounded import ArtifactFact
    with pytest.raises(ValueError):
        ArtifactFact(entity='item',attribute='state',scope='event',version='current',assertion='current',kind=kind,
                     value=value,unit='',evidence_refs=['A1L1'])


def test_invalid_observation_does_not_publish_effective_requirements():
    from agent_harness.validation.grounded import ContentReview,observed_review
    events=[]
    value=ContentReview.model_validate({'facts':facts(),'observations':[observation(evidence_refs=['invented'])]})
    with pytest.raises(ValueError):observed_review(value,payload(),lambda kind,**data:events.append(kind))
    assert not events




def test_experimental_facts_are_not_exposed_in_primary_model_protocol():
    from agent_harness.validation.grounded import ContentReview
    assert 'facts' not in ContentReview.model_json_schema()['properties']


def test_json_encoded_nested_observations_keep_strict_element_validation():
    from agent_harness.validation.grounded import ContentReview,observed_review
    result=ContentReview.model_validate({'observations':json.dumps([observation()])})
    assert observed_review(result,payload()).passed
    with pytest.raises(ValueError):ContentReview.model_validate({'observations':json.dumps([{**observation(),'invented':True}])})



def test_explicit_user_requirement_cannot_be_evaluated_only_as_optional_advice():
    from agent_harness.validation.grounded import ContentReview,observed_review
    value=ContentReview.model_validate({'observations':[
        observation(check='date',requirement='Date is undecided.',evidence_refs=['A1L1']),
        observation('advisory',requirement='Budget at most 900.',feedback='The current file omits the requested budget view.')]})
    with pytest.raises(ValueError,match='明确要求'):observed_review(value,payload())


def test_optional_improvement_is_allowed_after_its_actual_requirement_is_evaluated():
    result=run_result([observation(),observation('advisory',feedback='Optional color styling for the budget view.')])
    assert result.passed

def test_operation_receipt_is_valid_review_evidence_without_fabricated_file_lines():
    from agent_harness.validation.grounded import ContentReview, observed_review
    payload={'objective':'归档旧文件', 'operation_evidence':[{'type':'file_operation','tool':'archive_file','status':'completed','arguments':{'path':'旧稿.md'}}]}
    result=ContentReview(observations=[{'check':'归档','requirement_source':'user','requirement':'归档旧文件','status':'satisfied','evidence_refs':['O1'],'feedback':'归档操作已有回执'}])
    checked=observed_review(result,payload)
    assert checked.passed and 'archive_file' in checked.findings[0].evidence
    with pytest.raises(ValueError):observed_review(result,{**payload,'operation_evidence':[]})


def test_earlier_request_defect_uses_original_request_as_authority():
    from agent_harness.tasks.work_contract import merge_contract
    from agent_harness.validation.grounded import ContentReview, observed_review
    first='保留预算汇总。'
    contract=merge_contract({},first,{'requirements':[{'topic':'预算','quote':first}]},[])
    contract=merge_contract(contract,'另存通知。',{'requirements':[{'topic':'通知','quote':'另存通知。'}]},[])
    entries=[*contract['active'],*contract['invariants']]
    observations=[{'check':x['topic'],'requirement_ids':[x['id']], 'requirement_source':'correctness' if x.get('kind')=='correctness' else 'user', 'requirement':x['quote'],'status':'defect' if x['quote']==first else 'satisfied','evidence_refs':['A1L1'],'feedback':'缺少预算汇总' if x['quote']==first else '已核对'} for x in entries]
    review=observed_review(ContentReview(observations=observations),{'objective':'另存通知。','work_contract':contract,'artifact_content':{'通知.md':{'content':'仅有通知'}}})
    assert not review.passed

def test_operation_ids_reach_model_and_resolve_to_server_receipts():
    class CapturingModel(ScriptModel):
        prompts:list[str]=[]
        def _generate(self,messages,**kwargs):
            self.prompts.append(str(messages))
            return super()._generate(messages,**kwargs)
    data={'objective':'归档旧文件','operation_evidence':[{'type':'file_operation','tool':'archive_file','status':'completed','arguments':{'path':'旧稿.md'}}]}
    result={'observations':[{'check':'归档','requirement_source':'user','requirement':'归档旧文件','status':'satisfied','evidence_refs':['O1'],'feedback':'有归档回执'}]}
    model=CapturingModel(responses=[action('ContentReview',result,'receipt')])
    checked=invoke_review(model,'Review\n'+json.dumps(data,ensure_ascii=False),lambda *a,**k:None,grounded=True)
    assert checked.passed
    assert 'O1' in model.prompts[0] and 'archive_file' in model.prompts[0]

def test_invalid_table_plan_does_not_discard_a_valid_content_defect():
    from langchain_core.messages import AIMessage
    data={'objective':'讲师只能10点以后分享','work_contract':{'active':[{'id':'time','quote':'讲师只能10点以后分享'}]},'input_content':{'source.csv':{'content':'item,price\n午餐,35\n'}},'artifact_content':{'安排.csv':{'content':'item,price\n午餐,35\n'},'安排.md':{'content':'09:30-10:15 讲师分享'}},'frozen_checks':[{'path':'安排.csv'}]}
    raw={'results':{'C1':{'status':'defect','evidence_refs':['A2L1'],'feedback':'讲师分享开始早于可到场时间','correction':'分享改为10点以后开始'}},'issues':[], 'table_checks':[{'artifact_path':'安排.csv','source':{'table':'t0','fields':[{'operation':'count','columns':['price']}],'filters':[]},'artifact':{'table':'result','fields':[{'operation':'count','columns':[]}],'filters':[]},'purpose':'核对'}]}
    model=ScriptModel(responses=[AIMessage(content=json.dumps(raw,ensure_ascii=False))])
    result=invoke_review(model,'Review\n'+json.dumps(data,ensure_ascii=False),lambda *a,**k:None,grounded=True)
    assert not result.passed and '10点以后' in result.findings[0].feedback
    assert result.table_checks==[]

def test_grouped_evidence_refs_expand_only_existing_exact_ids():
    from agent_harness.validation.grounded import ContentReview,observed_review
    data={'objective':'核对预算','artifact_content':{'预算.md':{'content':'预算900\n费用670'}}}
    review=ContentReview(observations=[{'check':'预算','requirement_source':'user','requirement':'核对预算','status':'satisfied','evidence_refs':['A1L1, A1L2'],'feedback':'预算与费用均已核对'}])
    assert observed_review(review,data).passed
    invalid=review.model_copy(update={'observations':[review.observations[0].model_copy(update={'evidence_refs':['A1L1, A9L1']})]})
    with pytest.raises(ValueError):observed_review(invalid,data)
    filename=review.model_copy(update={'observations':[review.observations[0].model_copy(update={'evidence_refs':['预算.md']})]})
    with pytest.raises(ValueError):observed_review(filename,data)
