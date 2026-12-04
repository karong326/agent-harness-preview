import json
import pytest


def test_editable_format_preference_does_not_cancel_final_file_preservation():
    from agent_harness.tasks.work_contract import explicit_preserve_all
    assert explicit_preserve_all('先别出PDF，保留能编辑的版本就好。旧草稿归档，最终版别动。')=='最终版别动'
    assert explicit_preserve_all('保留能编辑的版本，费用表修改预算，最终版别动。') is None


def test_archive_only_scope_protects_original_materials_but_keeps_old_outputs_archivable(tmp_path):
    from agent_harness.tasks.work_contract import install_file_policy
    area=Workspace(tmp_path/'workspace');area.write('资料.csv','原始数据');area.write('终稿.md','当前');area.write('prior-drafts/old/旧稿.md','旧稿');area.write('prior-drafts/版本索引.json','{}')
    contract={'revision':1,'request':'前面的旧稿归档，最终版别动。','files':{'终稿.md':{'mode':'preserve'}}}
    install_file_policy(area,contract,source_paths=['资料.csv'])
    with pytest.raises(PermissionError):area.assert_mutable('资料.csv')
    with pytest.raises(PermissionError):area.assert_mutable('终稿.md')
    with pytest.raises(PermissionError):area.assert_mutable('prior-drafts/版本索引.json')
    area.assert_mutable('prior-drafts/old/旧稿.md')


def test_preserving_existing_independent_output_does_not_request_new_creation():
    from agent_harness.tasks.work_contract import compile_model_contract,merge_contract
    old={'revision':1,'active':[],'files':{'客户说明.md':{'mode':'create','independent':True,'independent_quote':'单独客户说明'}}}
    request='旧稿归档，最终版别动。'
    delta={'requirements':[{'topic':'文件保留','quote':request}],
        'file_changes':[{'path':'客户说明.md','mode':'preserve','quote':request,'independent':True}]}
    compiled=compile_model_contract(delta,request,old,['客户说明.md'],{})
    assert not compiled['file_changes'][0]['independent']
    final=merge_contract(old,request,compiled,['客户说明.md'],source_inputs={})
    assert final['files']['客户说明.md']['mode']=='preserve'
    assert final['files']['客户说明.md']['independent'] is True
    assert final['files']['客户说明.md']['independent_quote']=='单独客户说明'


def test_independent_delivery_cannot_be_approved_using_another_file_as_evidence():
    from agent_harness.validation.grounded import bound_contract_review,contract_observations
    contract={'active':[],'invariants':[{'id':'only','kind':'correctness','quote':'单独生成通知','artifact_path':'通知.txt'}]}
    schema=bound_contract_review(contract)
    payload={'work_contract':contract,'artifact_content':{'安排.txt':{'content':'综合安排'},'通知.txt':{'content':'群通知'}}}
    result={'results':{'only':{'status':'satisfied','feedback':'独立文件已生成','evidence_refs':['A1L1'],'correction':''}}}
    with pytest.raises(ValueError):contract_observations(schema.model_validate(result),payload)
    result['results']['only']['evidence_refs']=['A2L1']
    assert contract_observations(schema.model_validate(result),payload)


@pytest.mark.parametrize('refs',[['A2L1-A2L2'],['A2L1, A2L2']])
def test_independent_file_check_accepts_the_same_valid_ranges_as_content_review(refs):
    from agent_harness.validation.grounded import bound_contract_review,contract_observations
    contract={'active':[],'invariants':[{'id':'only','kind':'correctness','quote':'单独生成通知','artifact_path':'通知.txt'}]}
    schema=bound_contract_review(contract)
    payload={'work_contract':contract,'artifact_content':{'安排.txt':{'content':'综合安排\n准备事项'},'通知.txt':{'content':'群通知\n日期待定'}}}
    result={'results':{'only':{'status':'satisfied','feedback':'独立文件已生成','evidence_refs':refs,'correction':''}}}
    assert contract_observations(schema.model_validate(result),payload).observations[0].evidence_refs==['A2L1','A2L2']
    result['results']['only']['evidence_refs']=['A1L1-A1L2']
    with pytest.raises(ValueError):contract_observations(schema.model_validate(result),payload)


def test_model_file_mode_is_compiled_from_existing_path_and_explicit_edit_intent():
    from agent_harness.tasks.work_contract import compile_model_contract
    request='费用表更新预算汇总'
    delta={'requirements':[{'topic':'汇总','quote':request}],
      'file_changes':[{'path':'费用.xlsx','mode':'create','quote':request,'independent':True}]}
    value=compile_model_contract(delta,request,{},['费用.xlsx'],{})
    assert value['file_changes'][0]['mode']=='modify'
    delta['requirements'][0]['quote']='另存一份新的费用表';delta['file_changes'][0]['quote']='另存一份新的费用表'
    with pytest.raises(ValueError):compile_model_contract(delta,'另存一份新的费用表',{},['费用.xlsx'],{})
from agent_harness.artifacts.workspace import Workspace


def test_revision_omission_cannot_delete_budget_requirement():
    from agent_harness.tasks.work_contract import merge_contract
    old=merge_contract({},'费用明细和预算汇总都要保留。',
        {'requirements':[{'topic':'预算汇总','quote':'预算汇总都要保留','replaces':[]}], 'file_changes':[]},[])
    revised=merge_contract(old,'通知单独给我。',
        {'requirements':[{'topic':'通知','quote':'通知单独给我','replaces':[]}], 'file_changes':[]},[])
    assert [x['quote'] for x in revised['active']]==['预算汇总都要保留','通知单独给我']


def test_complete_current_request_remains_mandatory_when_planner_omits_details():
    from agent_harness.tasks.work_contract import merge_contract
    request='最终10人，预算900元，两位不吃辣。日期空着，餐还没订。'
    result=merge_contract({},request,{'requirements':[
        {'topic':'日期','quote':'日期空着','replaces':[]}],'file_changes':[]},[])
    assert result['request_history'][0]['text']==request
    assert sum(x['id'].startswith('request-') for x in result['invariants'])==1
    assert all(x['id']!='invariant-current-request' for x in result['invariants'])
    later=merge_contract(result,'另存一份通知。',{'requirements':[
        {'topic':'通知','quote':'另存一份通知','replaces':[]}],'file_changes':[]},[])
    assert [x['text'] for x in later['request_history']]==[request,'另存一份通知。']
    assert later['request']=='另存一份通知。'


def test_bound_failure_needs_a_concrete_defect_and_quoted_current_evidence():
    from agent_harness.validation.grounded import bound_contract_review,contract_observations,observed_review
    contract={'active':[{'id':'r','quote':'预算900元'}]}
    schema=bound_contract_review(contract)
    verdict={'status':'defect','evidence_refs':['A1L1'],
             'feedback':'严格来说符合要求，未发现明显问题。'}
    with pytest.raises(ValueError):schema.model_validate({'results':{'r':verdict}})
    verdict['defect']={'correction':'将预算更新为用户要求的900元'}
    result=schema.model_validate({'results':{'r':verdict}})
    payload={'objective':'预算900元','work_contract':contract,'artifact_content':{'report.md':{'content':'预算1200元'}}}
    converted=contract_observations(result,payload)
    assert converted.observations[0].feedback=='需要修正：将预算更新为用户要求的900元'
    assert '预算1200元' in observed_review(converted,payload).findings[0].evidence
    with pytest.raises(ValueError):
        observed_review(converted,{**payload,'artifact_content':{'report.md':{'content':''}}})
    with pytest.raises(ValueError):
        schema.model_validate({'results':{'r':{**verdict,'status':'satisfied'}}})


def test_changes_need_current_user_evidence_and_explicit_supersession():
    from agent_harness.tasks.work_contract import merge_contract
    old=merge_contract({},'预算1200元。',{'requirements':[{'topic':'预算','quote':'预算1200元','replaces':[]}], 'file_changes':[]},[])
    key=old['active'][0]['id']
    revised=merge_contract(old,'预算改为900元。',{'requirements':[{'topic':'预算','quote':'预算改为900元','replaces':[key]}], 'file_changes':[]},[])
    assert len(revised['active'])==1 and revised['superseded'][0]['id']==key
    with pytest.raises(ValueError,match='引文'):
        merge_contract(old,'只给通知。',{'requirements':[{'topic':'预算','quote':'预算改为900元','replaces':[key]}], 'file_changes':[]},[])


def test_existing_outputs_default_to_preserve_and_cannot_have_conflicting_scope():
    from agent_harness.tasks.work_contract import merge_contract
    result=merge_contract({},'只改费用。',{'requirements':[{'topic':'修改范围','quote':'只改费用','replaces':[]}],
        'file_changes':[{'path':'cost.xlsx','mode':'modify','quote':'只改费用'}]},['plan.docx','cost.xlsx'])
    assert result['files']['plan.docx']['mode']=='preserve'
    assert result['files']['cost.xlsx']['mode']=='modify'
    with pytest.raises(ValueError,match='重复'):
        merge_contract({},'保持方案不变。',{'requirements':[{'topic':'范围','quote':'保持方案不变','replaces':[]}], 'file_changes':[
            {'path':'plan.docx','mode':'modify','quote':'保持方案不变'},
            {'path':'plan.docx','mode':'preserve','quote':'保持方案不变'}]},['plan.docx'])


def test_new_notice_requirement_cannot_retire_unrelated_budget_requirement():
    from agent_harness.tasks.work_contract import merge_contract
    old=merge_contract({},'保留预算汇总。',{'requirements':[{'topic':'预算汇总','quote':'保留预算汇总','replaces':[]}], 'file_changes':[]},[])
    key=old['active'][0]['id']
    current=merge_contract(old,'另给一份通知。',{'requirements':[{'topic':'通知','quote':'另给一份通知','replaces':[key]}], 'file_changes':[]},[])
    assert [item['quote'] for item in current['active']]==['保留预算汇总','另给一份通知']
    assert current['superseded']==[]


def test_preserved_file_blocks_writes_in_fresh_workspace_and_detects_bypass(tmp_path):
    from agent_harness.tasks.work_contract import install_file_policy, preserved_findings
    area=Workspace(tmp_path/'workspace');area.write('plan.md','original')
    contract={'active':[],'files':{'plan.md':{'mode':'preserve'}}}
    install_file_policy(area,contract)
    with pytest.raises(PermissionError,match='保持不变'):
        Workspace(area.root).write('plan.md','unwanted rewrite')
    area.write('cost.csv','item,cost\nmeal,20\n')
    area.path('plan.md').write_text('bypass',encoding='utf-8')
    assert not preserved_findings(area)[0].passed
    install_file_policy(area,contract)  # recovery must not bless the changed bytes
    assert not preserved_findings(area)[0].passed


def test_review_must_cover_each_active_requirement_without_advice_only():
    from agent_harness.validation.grounded import ContentReview, observed_review
    payload={'objective':'需要预算汇总。','work_contract':{'active':[{'id':'req-budget','quote':'预算汇总'}]},
             'artifact_content':{'cost.md':{'content':'明细20元'}}}
    base={'check':'details','requirement_source':'user','requirement':'需要预算汇总。',
          'status':'satisfied','evidence_refs':['A1L1'],'feedback':'明细存在'}
    with pytest.raises(ValueError,match='覆盖'):
        observed_review(ContentReview.model_validate({'observations':[base]}),payload)
    with pytest.raises(ValueError):
        observed_review(ContentReview.model_validate({'observations':[{**base,'status':'advisory','requirement_ids':['req-budget']}]}),payload)
    result=observed_review(ContentReview.model_validate({'observations':[{**base,'status':'defect','requirement_ids':['req-budget'],'feedback':'缺少预算汇总'}]}),payload)
    assert not result.passed


def test_verifier_cannot_pass_a_changed_preserved_file(tmp_path):
    from agent_harness.tasks.work_contract import install_file_policy
    from agent_harness.validation.checks import verify
    from agent_harness.tasks.contracts import Task, Check
    from test_harness import settings
    area=Workspace(tmp_path/'workspace');area.write('plan.md','keep')
    install_file_policy(area,{'files':{'plan.md':{'mode':'preserve'}}})
    area.path('plan.md').write_text('unauthorized change',encoding='utf-8')
    result=verify(Task(user_id='u',objective='keep it',checks=[Check(kind='exists',path='plan.md')]),area,settings(tmp_path),lambda *a,**k:None)
    assert not result.passed
    assert any(not x.passed and '保持文件不变' in x.check for x in result.findings)


@pytest.mark.parametrize('tool,args',[
    ('edit_file',{'file_path':'/plan.md','old_string':'keep','new_string':'change'}),
    ('archive_file',{'path':'plan.md'}),('move_file',{'source':'plan.md','destination':'renamed.md'}),
    ('execute_command',{'name':'configured-profile'})])
def test_tool_boundary_rejects_protected_mutation_before_handler(tmp_path,tool,args):
    from types import SimpleNamespace
    from agent_harness.tasks.work_contract import install_file_policy
    from agent_harness.engine.runtime import Harness
    from agent_harness.engine.middleware import AuditMiddleware,Budget
    from test_harness import settings,task
    h=Harness(settings(tmp_path));rid=h.create(task());area=Workspace(h.ledger.artifact_root(rid));area.write('plan.md','keep')
    install_file_policy(area,{'files':{'plan.md':{'mode':'preserve'}}})
    audit=AuditMiddleware(h.ledger,rid,'coordinator',Budget(h.ledger,rid,20,20),[tool])
    result=audit._wrap_tool_call(SimpleNamespace(tool_call={'name':tool,'id':'blocked','args':args}),
        lambda _:pytest.fail('protected operation must not execute'))
    assert result.status=='error' and area.path('plan.md').read_text()=='keep'


def test_mcp_process_uses_same_frozen_guard(tmp_path,monkeypatch):
    from agent_harness.tasks.work_contract import install_file_policy
    from agent_harness.tooling.file_server import archive_file,move_file
    area=Workspace(tmp_path/'workspace');area.write('plan.md','keep')
    install_file_policy(area,{'files':{'plan.md':{'mode':'preserve'}}})
    monkeypatch.setenv('HARNESS_MCP_WORKSPACE',str(area.root))
    with pytest.raises(PermissionError):archive_file('plan.md')
    with pytest.raises(PermissionError):move_file('plan.md','renamed.md')


@pytest.mark.anyio
async def test_production_planner_compiles_scope_and_keeps_explicit_checks():
    from agent_harness.conversations.service import build_model_requirements_provider
    from agent_harness.tasks.work_contract import merge_contract
    class Model:
        def with_structured_output(self,*a,**k):return self
        async def ainvoke(self,messages):
            return {'parsed':{'outputs':[{'path':'cost.md','condition':'exists'}],
                'work_delta':{'requirements':[{'topic':'预算汇总','quote':'保留预算汇总','replaces':[]}],
                              'file_changes':[{'path':'cost.md','mode':'modify','quote':'保留预算汇总'}]}}}
    provider=build_model_requirements_provider(Model())
    context={'previous':{},'existing_paths':['cost.md'],'current_request':'保留预算汇总。'}
    plan=await provider({'requirements':{'objective':'保留预算汇总。',
        'outputs':[{'path':'cost.md','condition':'contains','expected':'预算汇总'}]},'contract_context':context})
    assert plan.outputs[0].condition=='contains' and plan.outputs[0].expected=='预算汇总'
    assert merge_contract({},context['current_request'],plan.work_delta,['cost.md'])['active']


@pytest.mark.anyio
async def test_service_freezes_and_inherits_requirements_across_partial_revision():
    from test_optional_task_intake import ServiceRepository,HarnessSpy,build_service
    from agent_harness.conversations.task_requirements import TaskRequirements
    repo,harness=ServiceRepository(),HarnessSpy();service=build_service(repo,harness)
    calls=[]
    def planner(payload):
        context=payload['contract_context'];calls.append(context)
        request=context['current_request']
        return {'outputs':[{'path':'report.md'}], 'work_delta':{
            'requirements':[{'topic':'本次要求','quote':request,'replaces':[]}],
            'file_changes':[{'path':'report.md','mode':'create' if len(calls)==1 else 'modify','quote':request}]}}
    planner.supports_work_contract=True
    service.requirements_provider=planner
    first=await service.submit_task(repo.user_id,repo.conversation.id,'contract-first',TaskRequirements(objective='需要费用明细和预算汇总。',mode='task'))
    await service.wait(first.id)
    revised=await service.revise_turn(repo.user_id,repo.conversation.id,first.id,'contract-second',TaskRequirements(objective='只调整通知称呼。',mode='task'))
    await service.wait(revised.id)
    assert len(calls)==2
    assert calls[1]['current_request']=='只调整通知称呼。'  # not the merged history
    contract=harness.created[-1].work_contract
    assert [x['quote'] for x in contract['active']]==['需要费用明细和预算汇总。','只调整通知称呼。']
    assert contract['files']['report.md']['mode']=='modify'


def test_run_api_accepts_empty_internal_field_but_rejects_client_contract():
    from agent_harness.app.runs import RunCreateBody
    from pydantic import ValidationError
    body={'objective':'test','checks':[{'kind':'exists','path':'report.md'}]}
    assert RunCreateBody.model_validate({**body,'work_contract':{}}).owned_task('u').work_contract=={}
    with pytest.raises(ValidationError):RunCreateBody.model_validate({**body,'work_contract':{'files':{}}})


def test_source_selection_binds_original_text_without_model_recopying_it():
    from agent_harness.tasks.work_contract import user_sources,bind_sources,merge_contract
    request='茶点每人20元，费用要有明细和预算汇总。'
    catalog=user_sources(request)
    key=next(k for k,v in catalog.items() if '预算汇总' in v)
    bound=bind_sources({'requirements':[{'topic':'费用内容','source_id':key,'replaces':[]}],
                        'file_changes':[{'path':'费用.csv','mode':'create','source_id':key}]},request)
    contract=merge_contract({},request,bound,[])
    assert contract['active'][0]['quote']==catalog[key]
    assert contract['files']['费用.csv']['quote']==catalog[key]
    with pytest.raises(ValueError,match='来源'):
        bind_sources({'requirements':[{'topic':'invalid','source_id':'U999'}]},request)


@pytest.mark.anyio
async def test_invalid_planning_is_not_reported_as_model_connection_failure():
    from test_optional_task_intake import ServiceRepository,HarnessSpy,build_service
    from agent_harness.conversations.task_requirements import TaskRequirements
    repo,harness=ServiceRepository(),HarnessSpy();service=build_service(repo,harness)
    def invalid(_):raise ValueError('requirement quote is not in the current user request')
    service.requirements_provider=invalid
    turn=await service.submit_task(repo.user_id,repo.conversation.id,'invalid-contract-copy',TaskRequirements(objective='整理费用',mode='task'))
    await service.wait(turn.id)
    assert turn.status=='failed' and not harness.created
    details=' '.join(str(e.payload) for e in repo.events if e.kind=='conversation_progress')
    assert '模型连接' not in details
    assert '内部一致性检查' in turn.answer
    assert '重复提交可能仍会失败' in turn.answer
    assert '稍后重试' not in turn.answer


def test_review_can_cover_related_requirements_together_without_schema_failure():
    from agent_harness.validation.grounded import ContentReview,observed_review
    data={'objective':'预算180元，茶点未订。','work_contract':{'active':[
        {'id':'budget','quote':'预算180元'},{'id':'state','quote':'茶点未订'}]},
        'artifact_content':{'report.md':{'content':'预算180元，茶点未订。'}}}
    review=ContentReview.model_validate({'observations':[{'check':'预算及状态','requirement_source':'user',
        'requirement':'预算180元，茶点未订。','requirement_ids':['budget','state'],'evidence_refs':['A1L1'],
        'feedback':'与用户要求一致','status':'satisfied','defect_type':'correctness'}]})
    assert observed_review(review,data).passed


def test_contract_reviewer_uses_small_id_bound_protocol_without_recopying_requirements():
    from test_harness import ScriptModel,action
    from agent_harness.validation.checks import invoke_review
    payload={'objective':'预算180元。','work_contract':{'active':[{'id':'budget','topic':'预算','quote':'预算180元。'}]},
        'artifact_content':{'report.md':{'content':'预算180元。'}}}
    model=ScriptModel(responses=[action('ContractReview',{'results':{'C1':{
        'status':'satisfied','evidence_refs':['A1L1'],'feedback':'预算与要求一致','defect':None}}},'small-review')])
    result=invoke_review(model,'Review\n'+json.dumps(payload),lambda *a,**k:None,grounded=True)
    assert result.passed and result.findings[0].check=='预算'


@pytest.mark.parametrize('end,valid',[(3,True),(4,False)])
def test_review_range_expands_only_when_every_referenced_line_exists(end,valid):
    from agent_harness.validation.grounded import ContractContentReview,contract_observations,observed_review
    payload={'objective':'保留明细。','work_contract':{'active':[{'id':'r','topic':'明细','quote':'保留明细。'}]},
        'artifact_content':{'report.md':{'content':'第一行\n第二行\n第三行'}}}
    result=contract_observations(ContractContentReview.model_validate({'results':[{'requirement_id':'r',
        'status':'satisfied','evidence_refs':[f'A1L1-A1L{end}'],'feedback':'明细存在'}]}),payload)
    if valid:
        review=observed_review(result,payload)
        assert review.passed and '第三行' in review.findings[0].evidence
    else:
        with pytest.raises(ValueError):observed_review(result,payload)


def test_compact_review_projects_frozen_requirements_instead_of_empty_extraction():
    from agent_harness.validation.grounded import ContractContentReview,contract_observations,observed_review
    from agent_harness.validation.facts import requirement_version
    contract={'active':[{'id':'budget','topic':'预算','quote':'预算200元。'}],
              'superseded':[{'id':'old','topic':'预算','quote':'预算180元。'}]}
    payload={'objective':'预算200元。','work_contract':contract,
             'artifact_content':{'report.md':{'content':'预算200元。'}}}
    events=[]
    result=contract_observations(ContractContentReview.model_validate({'results':[
        {'requirement_id':'budget','status':'satisfied','evidence_refs':['A1L1'],'feedback':'一致'}]}),payload)
    assert observed_review(result,payload,lambda kind,**data:events.append((kind,data))).passed
    resolved=next(data for kind,data in events if kind=='requirements_resolved')
    assert resolved['active']==contract['active']
    assert resolved['superseded']==contract['superseded']
    assert requirement_version(payload)!=requirement_version({**payload,'work_contract':{}})


def test_contract_review_cannot_drop_an_observed_content_defect_outside_user_requirement_ids():
    from agent_harness.validation.grounded import ContractContentReview,contract_observations,observed_review
    payload={'objective':'整理费用','work_contract':{'active':[{'id':'budget','topic':'预算汇总','quote':'整理费用'}]},
        'artifact_content':{'plan.md':{'content':'报价计入估算小计590元\n未下单项目不计入上述小计'}}}
    response=ContractContentReview.model_validate({'results':[{'requirement_id':'budget','status':'satisfied',
        'evidence_refs':['A1L1'],'feedback':'已列小计'}],'issues':[
        {'check':'估算口径冲突','evidence_refs':['A1L1','A1L2'],'feedback':'报价已计入估算，却又称未下单项目不计入同一小计。'}]})
    review=observed_review(contract_observations(response,payload),payload)
    assert not review.passed
    assert any(not finding.passed and finding.check=='估算口径冲突' for finding in review.findings)


def test_native_workbook_review_does_not_offer_unsupported_csv_sql_protocol():
    from agent_harness.validation.checks import invoke_review
    from test_harness import ScriptModel
    schemas=[]
    class Reviewer(ScriptModel):
        def with_structured_output(self,schema,**kwargs):schemas.append(schema);return self
        def invoke(self,prompt):
            return schemas[-1].model_validate({'results':{'C1':{'status':'satisfied',
                'evidence_refs':['A1L1'],'feedback':'已包含预算汇总','defect':None}},'issues':[]})
    payload={'objective':'预算汇总','work_contract':{'active':[{'id':'r','quote':'预算汇总'}]},
        'input_content':{'source.xlsx.json':{'content':'native sheet cells'}},
        'artifact_content':{'output.xlsx':{'content':'预算汇总'}}}
    assert invoke_review(Reviewer(responses=[]),'Review\n'+json.dumps(payload),lambda *a,**k:None,grounded=True).passed
    assert 'table_checks' not in schemas[0].model_fields


def test_review_schema_binds_ids_and_exact_coverage_including_server_invariants():
    from agent_harness.validation.grounded import bound_contract_review
    from pydantic import ValidationError
    schema=bound_contract_review({'active':[{'id':'budget'}],'invariants':[{'id':'state'}]})
    valid={'status':'satisfied','evidence_refs':['A1L1'],'feedback':'依据一致','defect':None}
    assert len(schema.model_validate({'results':{'budget':valid,'state':valid}}).results.model_dump())==2
    with pytest.raises(ValidationError):schema.model_validate({'results':{'budget':valid}})
    with pytest.raises(ValidationError):schema.model_validate({'results':{'budget':valid,'unknown':valid}})


def test_review_fixed_slots_cannot_omit_invariants_or_invent_source_paths():
    from agent_harness.validation.grounded import bound_contract_review,contract_observations
    contract={'active':[{'id':'C1','quote':'核对费用'}],'invariants':[{'id':'C2','kind':'correctness','quote':'状态有依据'}]}
    schema=bound_contract_review(contract,True,table_sources={'t1':'input.csv'},artifact_paths=['output.csv'])
    item={'status':'satisfied','evidence_refs':['A1L1'],'feedback':'费用对应，未声称已支付','defect':None}
    check={'artifact_path':'output.csv','source_sql':'select amount from t1','artifact_sql':'select amount from result','purpose':'费用核对'}
    raw={'results':{'C1':item,'C2':item},'table_checks':[check]}
    parsed=schema.model_validate(raw)
    converted=contract_observations(parsed,{'work_contract':contract},table_sources={'t1':'input.csv'})
    assert len(converted.observations)==2
    assert converted.table_checks[0].sources=={'t1':'input.csv'}
    for broken in ({**raw,'results':{'C1':item}},
                   {**raw,'table_checks':[{**check,'artifact_path':'plan.md'}]},
                   {**raw,'table_checks':[{**check,'sources':{'x':'plan.md'}}]}):
        with pytest.raises(ValueError):schema.model_validate(broken)


def test_missing_review_slots_are_repaired_without_overwriting_valid_results():
    from agent_harness.validation.grounded import bound_contract_review,prepare_review_repair,merge_review_repair
    schema=bound_contract_review({'active':[{'id':'C1'},{'id':'C2'}]})
    good={'status':'satisfied','evidence_refs':['A1L1'],'feedback':'实际文件一致','defect':None}
    repair,partial,missing=prepare_review_repair(schema,{'results':{'C1':good},'issues':[]})
    assert missing==['C2'] and list(repair.model_fields['results'].annotation.model_fields)==['C2']
    result=merge_review_repair(schema,partial,repair.model_validate({'results':{'C2':good}}))
    canonical={key:value for key,value in good.items() if key!='defect'}|{'correction':''}
    assert result.results.model_dump()=={'C1':canonical,'C2':canonical}
    with pytest.raises(ValueError):repair.model_validate({'results':{'C1':good,'C2':good}})
    assert prepare_review_repair(schema,{'results':{'UNKNOWN':good}}) is None


def test_model_review_retry_requests_only_the_missing_slot_and_keeps_original_evidence():
    from test_harness import ScriptModel,action
    from agent_harness.validation.checks import invoke_review
    good={'status':'satisfied','evidence_refs':['A1L1'],'feedback':'金额及状态与要求一致','defect':None}
    model=ScriptModel(responses=[action('ContractContentReview',{'results':{'C1':good}},'partial'),
        action('ContractContentReview',{'results':{'C2':good}},'repair')])
    payload={'objective':'预算180元，尚未预订。','work_contract':{'active':[
        {'id':'budget','quote':'预算180元'},{'id':'status','quote':'尚未预订'}]},
        'artifact_content':{'report.md':{'content':'预算180元，尚未预订。'}}}
    events=[]
    result=invoke_review(model,'Review\n'+json.dumps(payload),lambda kind,**data:events.append((kind,data)),grounded=True)
    assert result.passed and len(result.findings)==2
    assert next(data for kind,data in events if kind=='review_retry')['remaining_count']==1


@pytest.mark.parametrize('output_amount,expected',[(20,True),(21,False)])
def test_fixed_review_protocol_executes_server_bound_sql_against_real_files(tmp_path,output_amount,expected):
    from test_harness import ScriptModel
    from agent_harness.tasks.contracts import Task,Check
    from agent_harness.validation.checks import verify
    from types import SimpleNamespace
    schemas=[]
    class Reviewer(ScriptModel):
        def with_structured_output(self,schema,**kwargs):schemas.append(schema);return self
        def invoke(self,prompt):
            wire=json.loads(prompt.split('\n',1)[1])
            assert wire['table_sources']=={'t1':'source.csv'}
            assert wire['table_artifacts']==[]
            assert wire['program_reconciled_paths']==['output.csv']
            return schemas[-1].model_validate({'results':{'C1':{'status':'satisfied',
                'evidence_refs':['A1L2'],'feedback':'已保留费用明细','defect':None}},'issues':[]})
    area=Workspace(tmp_path);area.write('output.csv',f'name,amount\n午餐,{output_amount}\n')
    task=Task(user_id='u',objective='保留费用明细',inputs={'source.csv':'name,amount\n午餐,20\n'},
        checks=[Check(kind='exists',path='output.csv')],rubric='核对费用',
        work_contract={'active':[{'id':'r','quote':'保留费用明细'}]})
    result=verify(task,area,SimpleNamespace(),lambda *a,**k:None,Reviewer(responses=[]))
    assert result.passed is expected
    assert any(f.check.startswith('numeric:') and f.passed is expected for f in result.findings)
    assert not any(f.feedback.startswith('reviewer error:') for f in result.findings)


def test_review_sql_accepts_exact_frozen_filename_without_rewriting_query_or_expanding_scope(tmp_path):
    from agent_harness.artifacts.tabular import query_tables,InvalidTableQuery
    area=Workspace(tmp_path);area.write('费用.csv','项目,金额\n午餐,20\n')
    result=query_tables(area,{'t1':'费用.csv'},'SELECT "项目", "金额" FROM "费用.csv"',filename_aliases=True)
    assert result['row_count']==1 and result['read_tables']==['t1']
    with pytest.raises(InvalidTableQuery):
        query_tables(area,{'t1':'费用.csv'},'SELECT * FROM "未授权.csv"',filename_aliases=True)


def test_review_short_ids_are_exact_request_local_aliases_without_mutating_ledger():
    from agent_harness.validation.grounded import review_wire_contract,ContractContentReview,contract_observations
    original={'active':[{'id':'req-long-hash','topic':'预算','quote':'预算900'}],
              'invariants':[{'id':'invariant-factual-status','kind':'correctness','quote':'不得虚构已执行'}]}
    wire,aliases=review_wire_contract(original)
    assert [wire['active'][0]['id'],wire['invariants'][0]['id']]==['C1','C2']
    assert original['active'][0]['id']=='req-long-hash'
    result=ContractContentReview(results=[{'requirement_id':key,'status':'satisfied',
        'evidence_refs':['A1L1'],'feedback':'实际文件一致'} for key in ('C1','C2')])
    converted=contract_observations(result,{'work_contract':original},aliases)
    assert converted.observations[0].requirement_ids==['req-long-hash']
    with pytest.raises(ValueError):
        contract_observations(result,{'work_contract':original},{'C1':'req-long-hash'})


@pytest.mark.anyio
async def test_new_task_planning_uses_flat_requirement_fields_without_conditional_branch():
    from agent_harness.conversations.service import build_model_requirements_provider
    from jsonschema import Draft202012Validator
    schemas=[]
    class Model:
        def with_structured_output(self,schema,**kwargs):schemas.append(schema);return self
        async def ainvoke(self,messages):
            return {'parsed':{'outputs':[{'path':'活动安排.md'}],'work_delta':{
                'requirements':[{'topic':'活动安排','source_id':'U1'}],'file_changes':[]}}}
    await build_model_requirements_provider(Model())({'requirements':{'objective':'整理活动安排。'},
        'contract_context':{'current_request':'整理活动安排。','previous':{},'existing_paths':[]}})
    schema=schemas[0];entry=schema['$defs']['RequirementDelta']
    assert 'oneOf' not in entry
    assert set(entry['required'])=={'topic','source_id'}
    validator=Draft202012Validator({**entry,'$defs':schema['$defs']})
    assert validator.is_valid({'topic':'活动安排','source_id':'U1'})
    assert not validator.is_valid({'topic':'活动安排','source_id':'U1','replaces':['U1']})
    assert not validator.is_valid({'replaces':[]})
    assert not validator.is_valid({'topic':'活动安排','source_id':'unknown','replaces':[]})


@pytest.mark.anyio
async def test_flat_planner_limits_replacement_ids_and_backend_binds_their_topics():
    from agent_harness.conversations.service import build_model_requirements_provider
    from jsonschema import Draft202012Validator
    schemas=[]
    class Model:
        def with_structured_output(self,schema,**kwargs):schemas.append(schema);return self
        async def ainvoke(self,messages):
            return {'parsed':{'outputs':[{'path':'报告.md'}],'work_delta':{
                'requirements':[{'topic':'人数','source_id':'U1','replaces':[]}],'file_changes':[]}}}
    await build_model_requirements_provider(Model())({'requirements':{'objective':'人数改为10人。'},
        'contract_context':{'current_request':'人数改为10人。','previous':{'active':[
            {'id':'format','topic':'交付Word安排','quote':'用Word'}]},'existing_paths':[]}})
    schema=schemas[0];entry=schema['$defs']['RequirementDelta']
    assert 'oneOf' not in entry
    validator=Draft202012Validator({**entry,'$defs':schema['$defs']})
    assert validator.is_valid({'topic':'人数','source_id':'U1','replaces':[]})
    assert not validator.is_valid({'topic':'人数','source_id':'U1','replaces':['U1']})
    assert validator.is_valid({'topic':'交付Word安排','source_id':'U1','replaces':['format']})
    from agent_harness.tasks.work_contract import merge_contract
    merged=merge_contract({'active':[{'id':'format','topic':'交付Word安排','quote':'用Word'}]},
        '人数改为10人。',{'requirements':[{'topic':'人数','quote':'人数改为10人。','replaces':['format']}]},[])
    assert merged['active'][0]['quote']=='用Word'
    assert merged['active'][1]['quote']=='人数改为10人。'
    assert not merged['superseded']


def test_restored_intake_can_bind_owned_source_id_only_when_exact_quote_is_current():
    from agent_harness.tasks.work_contract import user_sources,bind_sources
    previous={'active':[{'id':'old','quote':'保留预算汇总。人数改为10人。'}]}
    request='保留预算汇总。人数改为10人。'
    proposal={'requirements':[{'topic':'恢复工作','source_id':'old','replaces':[]}]}
    assert user_sources(request,previous)['old']==request
    assert bind_sources(proposal,request,previous)['requirements'][0]['quote']==request
    with pytest.raises(ValueError,match='来源'):bind_sources(proposal,'人数改为12人。',previous)


@pytest.mark.anyio
async def test_running_revision_only_preserves_materialized_artifacts_not_declared_outputs():
    from test_optional_task_intake import ServiceRepository,HarnessSpy,build_service
    repo,harness=ServiceRepository(),HarnessSpy();service=build_service(repo,harness)
    contract={'revision':1,'active':[{'id':'goal','topic':'计划','quote':'整理四周计划'}]}
    source=await repo.allocate_turn(repo.user_id,repo.conversation.id,'source','整理四周计划',
        execution_summary={'_request_task':{'work_contract':contract,'checks':[
            {'path':'尚未生成.md'},{'path':'已有草稿.md'}]}})
    source.run_id='run-1';source.status='cancelled'
    harness.artifacts=[{'path':'已有草稿.md','bytes':20},{'path':'输入资料.csv','bytes':100}]
    turn=await repo.allocate_turn(repo.user_id,repo.conversation.id,'revision','补充演示要求',
        execution_summary={'revision_of':{'turn_id':str(source.id)}})
    context=await service._work_contract_context(repo.user_id,turn)
    assert context['existing_paths']==['已有草稿.md']
    assert context['previous']==contract
    harness.artifacts=[]
    assert (await service._work_contract_context(repo.user_id,turn))['existing_paths']==[]


@pytest.mark.anyio
async def test_retry_through_failed_intake_keeps_last_frozen_contract_and_existing_files():
    from test_optional_task_intake import ServiceRepository,HarnessSpy,build_service
    from agent_harness.conversations.task_requirements import TaskRequirements
    repo,harness=ServiceRepository(),HarnessSpy();service=build_service(repo,harness)
    contexts=[]
    def planner(payload):
        context=payload['contract_context'];contexts.append(context)
        return {'outputs':[{'path':'report.md'}],'work_delta':{
            'requirements':[{'topic':'当前请求','quote':context['current_request'],'replaces':[]}],
            'file_changes':[{'path':'report.md','mode':'create' if len(contexts)==1 else 'modify',
                'quote':context['current_request']}]}}
    planner.supports_work_contract=True;service.requirements_provider=planner
    first=await service.submit_task(repo.user_id,repo.conversation.id,'root-contract',
        TaskRequirements(objective='保留预算汇总。',mode='task'))
    await service.wait(first.id)
    root_contract=harness.created[0].work_contract
    failed=await repo.allocate_turn(repo.user_id,repo.conversation.id,'failed-update','改为10人。',execution_summary={
        'revision_of':{'turn_id':str(first.id),'turn_number':first.turn_number},
        '_request_requirements':TaskRequirements(objective='改为10人。',mode='task',outputs=[{'path':'report.md'}]).model_dump()})
    failed.status='failed'
    retry=await service.submit_task(repo.user_id,repo.conversation.id,'retry-failed-update',TaskRequirements(objective='重试',mode='task'))
    await service.wait(retry.id)
    assert len(harness.created)==2
    assert contexts[-1]['previous']['active']==root_contract['active']
    assert contexts[-1]['existing_paths']==['report.md']


@pytest.mark.anyio
async def test_revision_ancestry_rejects_cycle_and_missing_owned_source():
    from test_optional_task_intake import ServiceRepository,HarnessSpy,build_service
    from agent_harness.conversations.service import TurnNotFound
    from uuid import uuid4
    repo=ServiceRepository();service=build_service(repo,HarnessSpy())
    turn=await repo.allocate_turn(repo.user_id,repo.conversation.id,'cyclic','test')
    turn.execution_summary={'revision_of':{'turn_id':str(turn.id)}}
    with pytest.raises(ValueError,match='循环'):
        await service._nearest_revision_run(repo.user_id,turn)
    turn.execution_summary={'revision_of':{'turn_id':str(uuid4())}}
    with pytest.raises(TurnNotFound):await service._nearest_revision_run(repo.user_id,turn)


@pytest.mark.anyio
async def test_retry_before_task_freeze_retains_original_user_obligation():
    from test_optional_task_intake import ServiceRepository,HarnessSpy,build_service
    from agent_harness.conversations.task_requirements import TaskRequirements
    repo,harness=ServiceRepository(),HarnessSpy();service=build_service(repo,harness)
    original='给六个人安排复盘，费用要有预算汇总，不要实际预订。'
    old=await repo.allocate_turn(repo.user_id,repo.conversation.id,'failed-before-freeze',original)
    old.status='failed'
    old.answer='模型曾经建议删掉预算汇总'  # must never become an authoritative requirement
    contexts=[]
    def planner(payload):
        context=payload['contract_context'];contexts.append(context)
        return {'outputs':[{'path':'report.md'}],'work_delta':{'requirements':[
            {'topic':'本次请求','quote':context['current_request'],'replaces':[]}],'file_changes':[]}}
    planner.supports_work_contract=True
    service.requirements_provider=planner
    turn=await service.submit_task(repo.user_id,repo.conversation.id,'retry-before-freeze',TaskRequirements(objective='重试',mode='task'))
    await service.wait(turn.id)
    contract=harness.created[-1].work_contract
    assert original in [entry['quote'] for entry in contract['active']]
    assert old.answer not in str(contract)

def test_each_original_user_request_has_independent_review_slot():
    from agent_harness.tasks.work_contract import merge_contract
    from agent_harness.validation.grounded import review_wire_contract, bound_contract_review
    first='支援人员还没有确定，别按已经到位排期。'
    old=merge_contract({},first,{'requirements':[{'topic':'支援人员','quote':first}]},[])
    new='旧草稿归档，最终版先别动。'
    current=merge_contract(old,new,{'requirements':[{'topic':'支援人员','quote':'最终版先别动','replaces':[old['active'][0]['id']]}]},[])
    slots=[x for x in current['invariants'] if x['id'].startswith('request-')]
    assert [x['quote'] for x in slots]==[first,new]
    wire,aliases=review_wire_contract(current)
    schema=bound_contract_review(wire)
    request_aliases=[key for key,value in aliases.items() if value.startswith('request-')]
    values={key:{'status':'satisfied','evidence_refs':['A1L1'],'feedback':'已核对','correction':''} for key in aliases}
    del values[request_aliases[-1]]
    with pytest.raises(ValueError):schema.model_validate({'results':values})


def test_repeated_control_retry_does_not_duplicate_original_request_slots():
    from agent_harness.tasks.work_contract import merge_contract
    text='预算900元。'
    delta={'requirements':[{'topic':'预算','quote':text}]}
    first=merge_contract({},text,delta,[])
    later=merge_contract(first,text,delta,[])
    assert len([x for x in later['invariants'] if x['id'].startswith('request-')])==1

def test_explicit_preserve_final_files_overrides_archive_clause_used_as_edit_authority(tmp_path,monkeypatch):
    from agent_harness.tasks.work_contract import merge_contract
    request='旧草稿归档一下。最终版先别动，也别发客户。'
    result=merge_contract({},request,{'requirements':[{'topic':'归档','quote':'旧草稿归档一下'}],
        'file_changes':[{'path':'客户说明.md','mode':'modify','quote':'旧草稿归档一下'},
                        {'path':'内部清单.md','mode':'modify','quote':'旧草稿归档一下'}]},['客户说明.md','内部清单.md'])
    assert all(x['mode']=='preserve' for x in result['files'].values())
    assert all(x['quote']=='最终版先别动' for x in result['files'].values())
    from agent_harness.tasks.work_contract import install_file_policy
    from agent_harness.tooling.file_server import archive_file
    area=Workspace(tmp_path/'workspace')
    for path in result['files']:area.write(path,'original')
    install_file_policy(area,result)
    monkeypatch.setenv('HARNESS_MCP_WORKSPACE',str(area.root))
    with pytest.raises(PermissionError):Workspace(area.root).write('客户说明.md','changed')
    with pytest.raises(PermissionError):archive_file('内部清单.md')
    assert area.path('内部清单.md').read_text(encoding='utf-8')=='original'



def test_preserve_final_files_does_not_block_new_artifact_or_guess_ambiguous_exceptions():
    from agent_harness.tasks.work_contract import merge_contract
    request='最终版先别动，另存一份通知。'
    result=merge_contract({},request,{'requirements':[{'topic':'通知','quote':'另存一份通知'}],
        'file_changes':[{'path':'通知.md','mode':'create','quote':'另存一份通知'}]},['方案.md'])
    assert result['files']['方案.md']['mode']=='preserve'
    assert result['files']['通知.md']['mode']=='create'
    request='最终版先别动，但费用.csv修改预算。'
    result=merge_contract({},request,{'requirements':[{'topic':'费用','quote':'费用.csv修改预算'}],
        'file_changes':[{'path':'费用.csv','mode':'modify','quote':'费用.csv修改预算'}]},['方案.md','费用.csv'])
    assert result['files']['方案.md']['mode']=='preserve'
    assert result['files']['费用.csv']['mode']=='modify'

def test_archive_only_preservation_keeps_prior_content_requirement_identity_and_source():
    from agent_harness.tasks.work_contract import merge_contract
    old=merge_contract({},'客户版不能有个人工时。',{'requirements':[
        {'topic':'客户隐私','quote':'客户版不能有个人工时'}]},[])
    identity=old['active'][0]['id']
    request='前面旧稿归档。最终版先别动。'
    new=merge_contract(old,request,{'requirements':[
        {'topic':'客户隐私','quote':'前面旧稿归档','replaces':[identity]},
        {'topic':'客户隐私','quote':'前面旧稿归档','replaces':[]},
        {'topic':'旧稿归档','quote':'前面旧稿归档'}]},[])
    privacy=[item for item in new['active'] if item['topic']=='客户隐私']
    assert privacy==old['active']
    assert new['superseded']==[]
    assert any(item['topic']=='旧稿归档' for item in new['active'])
    assert new['request_history'][-1]['text']==request

@pytest.mark.anyio
@pytest.mark.parametrize("old_exists", [False, True])
async def test_withdrawn_revision_output_cannot_return_through_planner_or_contract(old_exists, tmp_path):
    from test_conversation_service import ServiceRepository, HarnessSpy, build_service
    from agent_harness.artifacts.workspace import Workspace
    from agent_harness.conversations.task_requirements import TaskRequirements
    from agent_harness.tasks.work_contract import install_file_policy, preserved_findings

    repo, harness = ServiceRepository(), HarnessSpy()
    user, cid = repo.user_id, repo.conversation.id
    workspace = Workspace(tmp_path / "prior" / "workspace")
    workspace.write("附表.md", "保留")
    if old_exists:
        workspace.write("原排期.md", "历史草稿")
    first = "交付原排期.md。另交付附表.md。"
    change = "取消上一轮的原排期.md交付要求，本次交付修订计划.md。"
    old_outputs = [{"path": "原排期.md"}, {"path": "附表.md", "condition": "exact", "expected": "保留"}]
    source = await repo.allocate_turn(user, cid, "old", first, execution_summary={
        "_request_requirements": TaskRequirements(objective=first, outputs=old_outputs).model_dump(mode="json"),
        "_request_task": {"checks": [{"path": row["path"]} for row in old_outputs],
            "work_contract": {"revision": 1, "active": [
                {"id": "old", "topic": "原排期", "quote": "交付原排期.md。"},
                {"id": "keep", "topic": "附表", "quote": "另交付附表.md。"},
                {"id": "cross-check", "topic": "口径核对", "quote": "参考原排期.md并核对全部业务日期。"},
            ], "files": {"原排期.md": {"mode": "create"}, "附表.md": {"mode": "create"}}}},
    })
    source.run_id, source.status = "history", "succeeded"
    prior = harness.inspect
    harness.inspect = lambda run_id: (
        {"run_id": run_id, "status": "succeeded", "artifacts": workspace.manifest(),
         "task": {"user_id": str(user), "checks": [{"path": row["path"]} for row in old_outputs]}}
        if run_id == source.run_id else prior(run_id))
    service = build_service(repo, harness)
    plans = []

    def planner(payload):
        plans.append(payload)
        return {"outputs": [{"path": "原排期.md"}, {"path": "修订计划.md"}], "work_delta": {
            "requirements": [{"topic": "修订计划", "quote": change}],
            "file_changes": [{"path": "原排期.md", "mode": "preserve", "quote": change},
                             {"path": "修订计划.md", "mode": "create", "quote": change}],
        }}

    planner.supports_work_contract = True
    service.requirements_provider = planner
    turn = await service.revise_turn(user, cid, source.id, "revision", TaskRequirements(objective=change, mode="task"))
    await service.wait(turn.id)
    task, = harness.created
    assert "原排期.md" not in {row["path"] for row in plans[0]["requirements"]["outputs"]}
    assert {row.path for row in task.checks} == {"修订计划.md", "附表.md"}
    assert any(row.path == "附表.md" and row.kind == "sha256" for row in task.checks)
    assert "原排期.md" not in task.work_contract["files"]
    assert {row["id"] for row in task.work_contract["active"]}.isdisjoint({"old"})
    assert {row["id"] for row in task.work_contract["active"]}.issuperset({"keep", "cross-check"})
    final_area = Workspace(tmp_path / "current" / "workspace")
    final_area.write("附表.md", "保留")
    install_file_policy(final_area, task.work_contract)
    final_area.path("附表.md").write_text("被替换", encoding="utf-8")
    assert not preserved_findings(final_area)[0].passed
    assert workspace.path("原排期.md").is_file() == old_exists


@pytest.mark.anyio
async def test_ambiguous_withdrawal_stays_pending_before_run():
    from test_conversation_service import ServiceRepository, HarnessSpy, build_service
    from agent_harness.conversations.task_requirements import TaskRequirements
    repo, harness = ServiceRepository(), HarnessSpy()
    run = build_service(repo, harness)
    user, cid = repo.user_id, repo.conversation.id
    first = TaskRequirements(objective="交付两份文档", outputs=[{"path": "a.md"}, {"path": "b.md"}])
    old = await repo.allocate_turn(user, cid, "old", first.objective,
        execution_summary={"_request_requirements": first.model_dump(mode="json")})
    old.status = "failed"
    new = await run.revise_turn(user, cid, old.id, "new", TaskRequirements(objective="取消旧稿交付。", mode="task"))
    await run.wait(new.id)
    live = await run.get_turn(user, new.id)
    assert live.status == "waiting" and not harness.created
    assert "a.md" in live.answer and "b.md" in live.answer


def test_explicit_preserve_missing_file_fails_closed(tmp_path):
    from agent_harness.artifacts.workspace import Workspace
    from agent_harness.tasks.work_contract import install_file_policy
    with pytest.raises(ValueError, match="要求保留的交付物缺失"):
        install_file_policy(Workspace(tmp_path / "workspace"), {"files": {"保留稿.md": {"mode": "preserve"}}})


@pytest.mark.parametrize("first_kind", ["missing", "metadata_ref", "bad_repair", "real_defect"])
def test_financial_review_repairs_only_invalid_slots(first_kind):
    import json
    from agent_harness.validation.checks import ReviewProtocolError, invoke_review
    from test_harness import ScriptModel, action

    def item(ref="A1L2", *, defect=False):
        return {"status": "defect" if defect else "satisfied",
                "evidence_refs": [ref],
                "feedback": "已核对汇总行",
                "correction": "按原退款记录修正金额" if defect else ""}

    initial = {"C1": item(defect=first_kind=="real_defect"), "C3": item()}
    if first_kind != "missing":
        initial["C2"] = item("source_tables")
    repair = {"C2": item("source_value_states" if first_kind=="bad_repair" else "A1L3")}
    calls, schemas = [], []

    class Reviewer(ScriptModel):
        def with_structured_output(self, schema, **kwargs):
            schemas.append(schema)
            return self

        def invoke(self, prompt, **kwargs):
            calls.append(prompt)
            args = {"results": initial if len(calls)==1 else repair}
            raw = action("ContractContentReview", args, f"review-{len(calls)}")
            try:
                parsed, error = schemas[-1].model_validate(args), None
            except ValueError as failure:
                parsed, error = None, failure
            return {"raw": raw, "parsed": parsed, "parsing_error": error}

    model = Reviewer(responses=[])
    payload = {
        "objective": "核对退款金额、笔数及入账范围",
        "work_contract": {"active": [
            {"id": "amount", "quote": "核对退款金额"},
            {"id": "count", "quote": "核对退款笔数"},
            {"id": "scope", "quote": "核对入账范围"},
        ]},
        "artifact_content": {"refund-check.xlsx": {"content": "月份 笔数 金额\n03 4 24.00\n04 3 12.00"}},
        "source_tables": [{"path": "refund_events.csv", "complete": True}],
        "source_value_states": {"refund_events.csv": {"status": "available"}},
    }
    events = []
    run = lambda: invoke_review(model, "Review\n"+json.dumps(payload),
        lambda kind, **data: events.append((kind, data)), grounded=True)
    if first_kind=="bad_repair":
        with pytest.raises(ReviewProtocolError, match="source_value_states"):
            run()
    else:
        review = run()
        assert review.passed == (first_kind != "real_defect")
        if first_kind=="real_defect":
            assert any(not f.passed and "修正金额" in f.feedback for f in review.findings)
    assert len(calls) == 2
    assert list(schemas[-1].model_fields["results"].annotation.model_fields) == ["C2"]
    header, wire = calls[-1].split("\n", 1)
    repaired = json.loads(wire)
    assert [entry["id"] for entry in repaired["review_requirements"]] == ["C2"]
    assert set(repaired["review_repair"]) == {"C2"}
    assert "A1L3" in repaired["artifact_content"]["refund-check.xlsx"]["content"]
    assert "A1L3" in repaired["review_reference_examples"]["C2"]["artifact_line_examples"]
    assert "C2" in header
    assert "source_tables" in repaired["review_repair"]["C2"] or first_kind=="missing"
    assert next(data for kind,data in events if kind=="review_retry")["remaining_count"]==1
