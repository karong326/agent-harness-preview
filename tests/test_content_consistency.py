import pytest
from agent_harness.validation.consistency import consistency_findings,audit_consistency


def test_conflict_has_both_actual_claims_and_does_not_pass():
    documents={'plan.docx':'内部：设备尚未安装。通知：设备已经安装完毕。'}
    findings=consistency_findings({'comparisons':[{'topic':'设备状态','verdict':'conflict',
        'evidence':['D1S1','D1S2'],
        'explanation':'同一设备在内部安排与通知中状态相反。'}]},documents)
    assert not findings[0].passed and '设备尚未安装' in findings[0].evidence


@pytest.mark.parametrize('quote,path',[('设备已经安装完毕','missing.docx'),('虚构的新内容','plan.docx')])
def test_invalid_evidence_cannot_fail_or_pass_a_document(quote,path):
    with pytest.raises(ValueError,match='无效引用'):
        consistency_findings({'comparisons':[{'topic':'状态','verdict':'consistent','evidence':['INVALID'],
            'explanation':'通过'}]},{'plan.docx':'设备尚未安装'})


def test_all_current_deliverables_must_be_covered():
    with pytest.raises(ValueError,match='当前全部证据单元'):
        consistency_findings({'comparisons':[{'topic':'状态','verdict':'consistent','evidence':['D1S1'],
            'explanation':'一致'}]},{'a':'尚未安装','b':'未安装'})


def test_consistency_pass_does_not_reject_conditional_future_action():
    docs={'a':'尚未安装；安装后再通知。'}
    findings=consistency_findings({'comparisons':[{'topic':'状态与条件','verdict':'consistent',
        'evidence':['D1S1','D1S2'],
        'explanation':'当前未完成，后一句仅为未来条件。'}]},docs)
    assert findings[0].passed


def test_primary_pass_cannot_override_supported_consistency_failure(tmp_path):
    from types import SimpleNamespace
    from agent_harness.artifacts.workspace import Workspace
    from agent_harness.tasks.contracts import Task,Check
    from agent_harness.validation.checks import verify
    from agent_harness.validation.consistency import ConsistencyAudit
    w=Workspace(tmp_path);w.write('plan.md','内部：设备尚未安装。通知：设备已经安装完毕。')
    class Reviewer:
        def with_structured_output(self,schema,**kwargs):
            class Response:
                def invoke(self,prompt):
                    if getattr(schema,'__name__','')=='StatePairAudit':
                        return {'comparisons':[{'pair_id':1,'relation':'same_current_property','left_state':'pending',
                            'right_state':'completed','explanation':'当前设备状态相互矛盾。'}]}
                    return {'passed':True,'findings':[{'check':'安排内容','passed':True,'evidence':'设备状态已描述','feedback':''}]}
            return Response()
    result=verify(Task(user_id='u',objective='整理设备安排',checks=[Check(kind='exists',path='plan.md')],rubric='核对内容'),w,
        SimpleNamespace(content_consistency_review=True),lambda *a,**k:None,Reviewer())
    assert not result.passed
    assert '设备尚未安装' in result.findings[-1].evidence



def test_nested_json_array_is_decoded_without_relaxing_each_comparison():
    import json
    from agent_harness.validation.consistency import ConsistencyAudit
    item={'topic':'status','evidence':['D1S1'],'explanation':'Current pending state','verdict':'consistent'}
    assert len(ConsistencyAudit.model_validate({'comparisons':json.dumps([item])}).comparisons)==1
    with pytest.raises(ValueError):ConsistencyAudit.model_validate({'comparisons':json.dumps([{**item,'invented':True}])})


def test_pair_verdict_is_derived_from_states_and_actual_evidence():
    from agent_harness.validation.consistency import pair_findings
    units={'a':{'path':'a.md','text':'Not ready'},'b':{'path':'b.md','text':'Already prepared'}}
    item={'pair_id':1,'relation':'same_current_property','left_state':'pending','right_state':'completed','explanation':'Same event and item, opposite current states'}
    result=pair_findings({'comparisons':[item]},units,[('a','b')])
    assert not result[0].passed and 'Already prepared' in result[0].evidence
    for relation in ['different']:
        assert pair_findings({'comparisons':[{**item,'relation':relation}]},units,[('a','b')])[0].passed


def test_pair_coverage_cannot_be_invented_duplicated_or_omitted():
    from agent_harness.validation.consistency import pair_findings
    units={'a':{'path':'a','text':'First'},'b':{'path':'b','text':'Second'}}
    item={'pair_id':1,'relation':'different','left_state':'pending','right_state':'completed','explanation':'Different objects'}
    for items in [[],[item,item],[{**item,'pair_id':2}]]:
        with pytest.raises(ValueError):pair_findings({'comparisons':items},units,[('a','b')])


def test_candidate_generation_does_not_itself_claim_a_contradiction():
    from agent_harness.validation.consistency import state_pairs
    units={'a':{'text':'Handouts are not ready.'},'b':{'text':'Handouts are already prepared.'},
           'c':{'text':'Projector already installed.'}}
    assert state_pairs(units)==[('a','b')]



def test_unresolved_opposite_states_or_conflicting_feedback_cannot_pass():
    from agent_harness.validation.consistency import pair_findings
    units={'a':{'path':'a','text':'Not ready'},'b':{'path':'b','text':'Already prepared'}}
    item={'pair_id':1,'relation':'uncertain','left_state':'pending','right_state':'completed','explanation':'Cannot resolve relation'}
    with pytest.raises(ValueError):pair_findings({'comparisons':[item]},units,[('a','b')])
    item.update(relation='different',explanation='同一对象存在直接的状态冲突')
    with pytest.raises(ValueError):pair_findings({'comparisons':[item]},units,[('a','b')])
