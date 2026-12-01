from uuid import uuid4
import pytest


@pytest.mark.anyio
async def test_backend_carries_frozen_outputs_without_making_model_repeat_them():
    from agent_harness.conversations.service import build_model_requirements_provider
    class Model:
        calls=0
        def with_structured_output(self,*a,**k):return self
        async def ainvoke(self,messages):
            self.calls+=1
            return {'parsed':{'outputs':[{'path':'通知.txt'}],'work_delta':{
              'requirements':[{'topic':'通知','source_id':'U1'}],
              'file_changes':[{'path':'通知.txt','mode':'create','source_id':'U1','independent':True}]}}}
    model=Model();frozen={'path':'旧稿.txt','condition':'exact','expected':'LOCKED'}
    plan=await build_model_requirements_provider(model)({'requirements':{'objective':'补一份通知','outputs':[frozen]},
        '_source_inputs':{},'contract_context':{'previous':{},'existing_paths':['旧稿.txt'],'current_request':'补一份通知'}})
    assert model.calls==1
    assert {o.path for o in plan.outputs}=={'通知.txt','旧稿.txt'}
    assert next(o for o in plan.outputs if o.path=='旧稿.txt').model_dump()==frozen
    assert not any(f.path=='旧稿.txt' and f.mode=='modify' for f in plan.work_delta.file_changes)


@pytest.mark.anyio
async def test_model_decides_write_or_preserve_while_backend_resolves_file_existence():
    from agent_harness.conversations.service import build_model_requirements_provider
    class Model:
        def with_structured_output(self,schema,**kwargs):
            assert schema['$defs']['FileChange']['properties']['mode']['enum']==['write','preserve']
            return self
        async def ainvoke(self,messages):
            return {'parsed':{'outputs':[{'path':'通知.txt'},{'path':'费用.xlsx'}],'work_delta':{
              'requirements':[{'topic':'通知','source_id':'U1'},{'topic':'费用','source_id':'U2'}],
              'file_changes':[{'path':'通知.txt','mode':'write','source_id':'U1'},
                              {'path':'费用.xlsx','mode':'write','source_id':'U2'}]}}}
    result=await build_model_requirements_provider(Model())({'requirements':{'objective':'补齐通知，更新费用'},'_source_inputs':{},
        'contract_context':{'previous':{'files':{'通知.txt':{'mode':'create'}}},'existing_paths':['费用.xlsx'],
                            'current_request':'补齐通知，更新费用'}})
    assert {c.path:c.mode for c in result.work_delta.file_changes}=={'通知.txt':'create','费用.xlsx':'modify'}


@pytest.mark.anyio
async def test_planner_can_repair_an_empty_initial_structured_result():
    from agent_harness.conversations.service import build_model_requirements_provider
    class Model:
        calls=0
        def with_structured_output(self,*args,**kwargs):return self
        async def ainvoke(self,messages):
            self.calls+=1
            return {'parsed':None} if self.calls==1 else {'parsed':{'outputs':[{'path':'计划.md'}]}}
    result=await build_model_requirements_provider(Model())({'requirements':{'objective':'给我一份计划'}})
    assert result.outputs[0].path=='计划.md'

@pytest.mark.anyio
async def test_model_only_names_outputs_and_backend_keeps_explicit_check_configuration():
    from agent_harness.conversations.service import build_model_requirements_provider
    class Model:
        def with_structured_output(self,schema,**kwargs):
            properties=schema['$defs']['OutputRequirement']['properties']
            assert set(properties)=={'path'}
            return self
        async def ainvoke(self,messages):return {'parsed':{'outputs':[{'path':'结果.json'}]}}
    plan=await build_model_requirements_provider(Model())({'requirements':{'outputs':[
        {'path':'结果.json','condition':'exact','expected':'{"a":1}'}]}})
    assert plan.outputs[0].condition=='exact' and plan.outputs[0].expected=='{"a":1}'


@pytest.mark.anyio
async def test_unproven_new_automatic_guard_does_not_become_a_false_business_requirement():
    from agent_harness.conversations.service import build_model_requirements_provider
    class Model:
        calls=0
        def with_structured_output(self,*args,**kwargs):return self
        async def ainvoke(self,messages):
            self.calls+=1
            return {'parsed':{'outputs':[{'path':'安排.md'}],'work_delta':{
              'requirements':[{'topic':'半天活动','source_id':'U1','replaces':[]}],
              'file_changes':[{'path':'安排.md','mode':'create','source_id':'U1'}],
              'constraints':[{'topic':'半天活动时长','operation':'lte','kind':'time','target':'安排.md::结束时间',
                'references':['安排.md::开始时间'],'source_id':'U1'}]}}}
    model=Model();plan=await build_model_requirements_provider(model)({'requirements':{'objective':'安排半天活动'},
       'contract_context':{'previous':{},'current_request':'安排半天活动','existing_paths':[]},'_source_inputs':{}})
    assert model.calls==1 and plan.work_delta.constraints==[]
    assert len(plan.work_delta.deferred_checks)==1
    from agent_harness.tasks.work_contract import merge_contract
    contract=merge_contract({},'安排半天活动',plan.work_delta,[],source_inputs={})
    assert not any(x['id'].startswith('deferred-') for x in contract['invariants'])
    assert contract['deferred_checks']==plan.work_delta.deferred_checks
    assert contract['active'][0]['quote']=='安排半天活动'

def test_binary_revision_snapshot_refreshes_inherited_text_but_preserves_user_replacement(tmp_path):
    from types import SimpleNamespace
    from agent_harness.artifacts.document_tools import write_document,read_document
    from agent_harness.artifacts.workspace import Workspace
    from agent_harness.conversations.service import ConversationService
    w=Workspace(tmp_path);write_document(w,'plan.docx','# 最新稿\n午餐32元，日期待定。')
    key='prior-output/plan.docx.txt'
    detail={'task':{'user_id':'owner','inputs':{key:'更早草稿'},'checks':[{'path':'plan.docx'}]},
            'artifacts':[{'path':'plan.docx'}]}
    service=SimpleNamespace(harness=SimpleNamespace(ledger=SimpleNamespace(artifact_root=lambda run:tmp_path),inspect=lambda run:detail))
    carry=ConversationService._carry_revision_artifacts
    source=SimpleNamespace(run_id='source')
    assert carry(service,'owner',source,{key:'更早草稿'})[key]==read_document(w,'plan.docx')['text']
    assert carry(service,'owner',source,{key:'用户明确替换'})[key]=='用户明确替换'

@pytest.mark.anyio
async def test_planner_repairs_missing_explicit_native_format_before_freezing_checks():
    from agent_harness.conversations.service import build_model_requirements_provider
    calls=[]
    class Model:
        def with_structured_output(self,*args,**kwargs): return self
        async def ainvoke(self,messages):
            calls.append(list(messages))
            suffix='md' if len(calls)==1 else 'docx'
            return {'parsed':{'outputs':[{'path':f'内部安排.{suffix}'},{'path':'费用.xlsx'}]}}
    plan=await build_model_requirements_provider(Model())({'requirements':{'objective':'安排用Word；费用用Excel。'}})
    assert len(calls)==2
    assert '内部安排.md' in calls[1][-1].content
    assert [x.path for x in plan.outputs]==['内部安排.docx','费用.xlsx']

@pytest.mark.anyio
async def test_planner_does_not_infer_output_format_from_source_or_negated_request():
    from agent_harness.conversations.service import build_model_requirements_provider
    calls=[]
    class Model:
        def with_structured_output(self,*args,**kwargs): return self
        async def ainvoke(self,messages):
            calls.append(messages)
            return {'parsed':{'outputs':[{'path':'结论.md'}]}}
    await build_model_requirements_provider(Model())({'requirements':{'objective':'参考Word附件写结论，不要用Word，Markdown就好。'}})
    assert len(calls)==1

@pytest.mark.anyio
@pytest.mark.parametrize('objective',['按最新通知缩短会议','原来14:15\n15:00\n60分钟，现在缩短会议'])
async def test_automatic_plan_cannot_turn_source_text_into_stale_exact_requirements(objective):
    from agent_harness.conversations.service import build_model_requirements_provider
    class Model:
        def with_structured_output(self,*args,**kwargs): return self
        async def ainvoke(self,messages):
            return {'parsed':{'outputs':[{'path':'议程.md','condition':'contains','expected':'14:15\n15:00\n60分钟'}]}}
    plan=await build_model_requirements_provider(Model())({'requirements':{'objective':objective},
          'context':{'attachments':{'背景.md':'60分钟','通知.md':'45分钟'}}})
    assert plan.outputs[0].condition=='exists' and plan.outputs[0].expected==''

def test_revision_replans_new_output_but_preserves_ordinary_updates_and_inputs():
    from agent_harness.conversations.service import revision_outputs
    previous=[{'path':'report.md'}]
    assert revision_outputs(TaskRequirements(objective='文件名改成“周五复盘议程.md”'),previous,{})[0].path=='周五复盘议程.md'
    assert revision_outputs(TaskRequirements(objective='缩短到45分钟'),previous,{})==previous
    assert revision_outputs(TaskRequirements(objective='参考 notes.md 的补充',inputs={'notes.md':'update'}),previous,{})==previous


def test_revision_additional_pdf_is_included_in_acceptance_without_erasing_existing_outputs():
    from agent_harness.conversations.service import revision_outputs
    old=[{'path':'agenda.docx'},{'path':'cost.xlsx'}]
    outputs=revision_outputs(TaskRequirements(objective='另存一份PDF方便发给同事，原来的Word和Excel都保留'),old,{})
    assert [x.path if hasattr(x,'path') else x['path'] for x in outputs]==['agenda.docx','cost.xlsx','agenda.pdf']
    assert revision_outputs(TaskRequirements(objective='不要生成PDF，只改人数'),old,{})==old
    assert revision_outputs(TaskRequirements(objective='参考PDF资料调整预算'),old,{})==old


@pytest.mark.anyio
async def test_revision_new_filename_gets_new_checks_without_erasing_original_goal():
    repo,harness,calls=ServiceRepository(),HarnessSpy(),[]
    service=build_service(repo,harness)
    def planner(payload):
        calls.append(payload)
        return {'outputs':[{'path':'report.md' if len(calls)==1 else '周五复盘议程.md'}]}
    service.requirements_provider=planner
    turn=await service.submit_task(repo.user_id,repo.conversation.id,'original-name',TaskRequirements(objective='六人一小时复盘',mode='task'))
    await service.wait(turn.id)
    revised=await service.revise_turn(repo.user_id,repo.conversation.id,turn.id,'new-name',TaskRequirements(objective='文件名改成“周五复盘议程.md”',mode='task'))
    await service.wait(revised.id)
    assert len(calls)==1
    assert harness.created[-1].checks[0].path=='周五复盘议程.md'
    assert '六人一小时复盘' in harness.created[-1].objective


def test_revision_carries_only_owned_declared_artifacts_and_preserves_new_input(tmp_path):
    from types import SimpleNamespace
    from agent_harness.conversations.service import ConversationService
    (tmp_path/'report.md').write_text('latest',encoding='utf-8')
    (tmp_path/'draft.md').write_text('unlisted',encoding='utf-8')
    detail={'status':'succeeded','task':{'user_id':'alice','inputs':{'report.md':'old'},'checks':[{'path':'report.md'}]},
            'artifacts':[{'path':'report.md'},{'path':'draft.md'}]}
    harness=SimpleNamespace(ledger=SimpleNamespace(artifact_root=lambda run:tmp_path),inspect=lambda run:detail)
    service=SimpleNamespace(harness=harness)
    source=SimpleNamespace(run_id='prior')
    carry=ConversationService._carry_revision_artifacts
    assert carry(service,'alice',source,{'report.md':'old'})=={'report.md':'latest'}
    assert carry(service,'alice',source,{'report.md':'user replacement'})=={'report.md':'user replacement'}
    with pytest.raises(ValueError,match='无权'):
        carry(service,'other',source,{})

import pytest

from agent_harness.conversations.contracts import ConversationContext, MemoryView
from agent_harness.conversations.task_requirements import TaskRequirements
from test_conversation_service import ServiceRepository, HarnessSpy, build_service


@pytest.fixture
def anyio_backend():
    return 'asyncio'


def test_optional_requirements_validate_but_cannot_compile_empty_checks():
    request = TaskRequirements(objective='Write a comparison', mode='task')
    assert request.outputs == []
    with pytest.raises(ValueError):
        request.compile(uuid4())


def test_public_run_creation_cannot_inject_user_memories():
    from agent_harness.app.runs import RunCreateBody
    body = {'objective': 'Create result', 'checks': [{'kind': 'exists', 'path': 'result.txt'}]}
    assert RunCreateBody(**body, user_memory=[]).owned_task('owner').user_memory == []
    with pytest.raises(ValueError):
        RunCreateBody(**body, user_memory=[{'value': 'invented profile'}])


@pytest.mark.anyio
async def test_chat_overrides_outputs_and_attachments_and_keeps_context():
    repo, harness, seen = ServiceRepository(), HarnessSpy(), []
    service = build_service(repo, harness, responder=lambda context, question: seen.append(context) or 'answer')
    request = TaskRequirements(objective='Discuss this', mode='chat',
        outputs=[{'path': 'report.md'}], inputs={'note.txt': 'source details'})
    turn = await service.submit_task(repo.user_id, repo.conversation.id, 'chat-details', request)
    await service.wait(turn.id)
    assert harness.created == []
    assert harness.executed == []
    assert seen[0].task_requirements['outputs'][0]['path'] == 'report.md'
    assert seen[0].attachments == {'note.txt': 'source details'}
    assert '_request_task' not in seen[0].model_dump()


@pytest.mark.anyio
async def test_task_plans_optional_outputs_and_freezes_first_inputs_with_memory():
    repo, harness, seen = ServiceRepository(), HarnessSpy(), []
    service = build_service(repo, harness)
    async def planner(payload):
        seen.append(payload)
        return {'outputs': [{'path': 'comparison.md', 'condition': 'contains', 'expected': 'Evidence'}]}
    service.requirements_provider = planner
    async def context(*args):
        return ConversationContext(memories=[MemoryView(key='language', category='preference',
            value='Use Chinese', source_turn_id=uuid4(), version=1)])
    service.context_builder.build = context
    request = TaskRequirements(objective='Write a comparison', mode='task', inputs={'source.txt': 'first'})
    turn = await service.submit_task(repo.user_id, repo.conversation.id, 'planned', request)
    duplicate = await service.submit_task(repo.user_id, repo.conversation.id, 'planned',
        TaskRequirements(objective='changed', mode='chat', inputs={'source.txt': 'second'}))
    await service.wait(turn.id)
    assert duplicate.id == turn.id
    assert len(harness.created) == 1
    task = harness.created[0]
    assert task.inputs == {'source.txt': 'first'}
    assert task.checks[0].path == 'comparison.md'
    assert task.checks[0].expected == 'Evidence'
    assert task.user_memory[0]['value'] == 'Use Chinese'
    assert seen[0]['requirements']['objective'] == 'Write a comparison'
    assert turn.execution_summary['_request_task']['inputs'] == {'source.txt': 'first'}


@pytest.mark.anyio
async def test_planner_failure_reports_failure_without_creating_empty_run():
    repo, harness = ServiceRepository(), HarnessSpy()
    service = build_service(repo, harness)
    turn = await service.submit_task(repo.user_id, repo.conversation.id, 'no-planner',
        TaskRequirements(objective='Write report', mode='task'))
    await service.wait(turn.id)
    assert harness.created == []
    assert turn.status == 'failed'
    assert 'pending_input' not in turn.execution_summary


@pytest.mark.anyio
async def test_auto_without_outputs_can_answer_with_attachment_context():
    repo, harness, seen = ServiceRepository(), HarnessSpy(), []
    service = build_service(repo, harness, responder=lambda context, question: seen.append(context) or 'hello')
    turn = await service.submit_task(repo.user_id, repo.conversation.id, 'auto-chat',
        TaskRequirements(objective='hello', inputs={'context.txt': 'attached'}))
    await service.wait(turn.id)
    assert harness.created == []
    assert seen[0].attachments['context.txt'] == 'attached'


@pytest.mark.anyio
@pytest.mark.parametrize('proposal', [
    {'outputs': []}, {'outputs': [{'path': '../escape.md'}]},
    {'outputs': [{'path': 'report.md', 'condition': 'command', 'expected': 'danger'}]},
    {'outputs': [{'path': 'A.md'}, {'path': 'a.md'}]},
])
async def test_invalid_model_plan_cannot_weaken_checks_or_escape_workspace(proposal):
    repo, harness = ServiceRepository(), HarnessSpy()
    service = build_service(repo, harness)
    service.requirements_provider = lambda payload: proposal
    turn = await service.submit_task(repo.user_id, repo.conversation.id, 'invalid-plan',
        TaskRequirements(objective='Prepare useful analysis', mode='task'))
    await service.wait(turn.id)
    assert not harness.created
    assert turn.status == 'failed'


@pytest.mark.anyio
async def test_explicit_outputs_skip_planner_and_attachments_are_bounded_in_chat():
    repo, harness = ServiceRepository(), HarnessSpy()
    service = build_service(repo, harness)
    def unexpected(payload):
        raise AssertionError('explicit acceptance must not be replanned')
    service.requirements_provider = unexpected
    turn = await service.submit_task(repo.user_id, repo.conversation.id, 'explicit-checks',
        TaskRequirements(objective='Create file', mode='task',
            outputs=[{'path': 'result.txt', 'condition': 'exact', 'expected': 'done'}]))
    await service.wait(turn.id)
    assert harness.created[0].checks[0].kind == 'sha256'
    bounded = service._attachment_context({'one.txt': 'x'*9000, 'two.txt': 'y'*9000, 'three.txt': 'z'})
    assert sum(len(value) for value in bounded.values()) <= 16000
    assert bounded['three.txt'] == 'z'


@pytest.mark.anyio
async def test_chat_progress_is_truthful_timestamped_and_persisted_for_reload():
    repo, harness = ServiceRepository(), HarnessSpy()
    service = build_service(repo, harness)
    turn = await service.submit_task(repo.user_id, repo.conversation.id, 'visible-chat',
        TaskRequirements(objective='Discuss the source', mode='chat',
                         inputs={'source.txt': 'x'*9000}))
    await service.wait(turn.id)
    events = [item.payload for item in repo.events if item.kind == 'conversation_progress']
    assert [(item['stage'], item['status']) for item in events] == [
        ('route', 'started'), ('context', 'completed'), ('route', 'completed'),
        ('respond', 'started'), ('respond', 'completed')]
    assert all(item['at'] and item['title'] for item in events)
    context = events[1]
    assert context['input_files'] == ['source.txt']
    assert context['truncated_files'] == ['source.txt']
    assert context['memory_count'] == 0
    assert '未调用工具' in events[-1]['detail']
    assert 'x'*100 not in str(events)
    assert turn.execution_summary['progress'] == events
    assert not harness.created


@pytest.mark.anyio
async def test_chat_research_progress_is_persisted_without_becoming_answer_text_or_run():
    repo, harness = ServiceRepository(), HarnessSpy()
    service = build_service(repo, harness)
    async def responder(context, question):
        yield {'stage': 'research', 'status': 'started', 'title': '查询公开资料',
               'detail': '查询相关信息', 'operation_id': 'query1', 'sources': []}
        yield {'stage': 'research', 'status': 'completed', 'title': '资料查询完成',
               'detail': '已读取实际来源', 'operation_id': 'query1',
               'sources': [{'url': 'https://example.com', 'title': 'Source'}]}
        yield '根据实际来源回答'
    service.responder = responder
    turn = await service.submit_task(repo.user_id, repo.conversation.id, 'research-chat',
        TaskRequirements(objective='查询资料', mode='chat'))
    await service.wait(turn.id)
    assert turn.answer == '根据实际来源回答'
    assert not harness.created
    events = [item.payload for item in repo.events if item.kind == 'conversation_progress']
    assert events[-2]['sources'][0]['title'] == 'Source'
    assert '1 次只读查询' in events[-1]['detail']
    assert turn.execution_summary['progress'] == events


@pytest.mark.anyio
async def test_attached_chat_stream_failure_is_failed_without_deliverable_clarification():
    repo, harness = ServiceRepository(), HarnessSpy()
    async def broken_response(context, question):
        yield 'partial reply'
        raise RuntimeError('response unavailable')
    service = build_service(repo, harness, responder=broken_response)
    turn = await service.submit_task(repo.user_id, repo.conversation.id, 'broken-chat',
        TaskRequirements(objective='Discuss this', mode='chat', inputs={'source.txt': 'context'}))
    await service.wait(turn.id)
    assert turn.status == 'failed'
    assert turn.route == 'respond'
    assert '交付' not in turn.answer
    assert turn.error
    assert any(event.kind == 'error' for event in repo.events)
    assert not any(event.kind == 'conversation_progress' and event.payload['stage'] == 'clarify'
                   for event in repo.events)
    assert not harness.created


@pytest.mark.anyio
async def test_attached_continuation_failure_preserves_failed_route():
    repo, harness = ServiceRepository(), HarnessSpy()
    active = await repo.allocate_turn(repo.user_id, repo.conversation.id, 'waiting', 'old task')
    active.run_id, active.status = 'existing-run', 'waiting'
    service = build_service(repo, harness)
    async def broken_continue(state):
        raise RuntimeError('continuation unavailable')
    service.continue_node = broken_continue
    turn = await service.submit_task(repo.user_id, repo.conversation.id, 'broken-continue',
        TaskRequirements(objective='继续', inputs={'source.txt': 'context'}))
    await service.wait(turn.id)
    assert turn.status == 'failed'
    assert turn.route == 'continue'
    assert '交付' not in turn.answer
    assert any(event.kind == 'error' for event in repo.events)


@pytest.mark.anyio
@pytest.mark.parametrize('capability', ['shopping_research', 'shopping_comparison'])
async def test_optional_generic_intake_cannot_bypass_domain_capability_compilation(capability):
    repo, harness, seen = ServiceRepository(), HarnessSpy(), []
    def domain_route(payload):
        seen.append(payload)
        return {'route': 'execute', 'reason': 'domain work', 'capability': capability}
    service = build_service(repo, harness, route_provider=domain_route)
    service.requirements_provider = lambda payload: {'outputs': [{'path': 'report.md'}]}
    turn = await service.submit_task(repo.user_id, repo.conversation.id, 'domain',
        TaskRequirements(objective='Investigate products', inputs={'source.txt': 'context'}))
    await service.wait(turn.id)
    assert seen[0]['available_capabilities'] == ['generic_artifact']
    assert not harness.created
    assert turn.route == 'clarify'
    assert turn.capability is None
    assert 'capability' not in turn.answer
    assert '具体完成' in turn.answer

@pytest.mark.anyio
async def test_retry_before_execution_preserves_original_goal_and_attachment():
    repo,harness=ServiceRepository(),HarnessSpy()
    service=build_service(repo,harness)
    old=await repo.allocate_turn(repo.user_id,repo.conversation.id,'old-failed','分析订单',
        execution_summary={'_request_requirements':TaskRequirements(objective='分析订单',mode='task',
            inputs={'orders.csv':'id,amount\n1,20'},outputs=[{'path':'report.md'}]).model_dump()})
    old.status='failed'
    new=await service.submit_task(repo.user_id,repo.conversation.id,'retry',TaskRequirements(objective='重试'))
    await service.wait(new.id)
    assert harness.created[0].inputs=={'orders.csv':'id,amount\n1,20'}
    assert '分析订单' in harness.created[0].objective
    assert new.execution_summary['revision_of']['turn_id']==str(old.id)

@pytest.mark.anyio
async def test_connection_failure_is_not_a_question_about_existing_goal():
    repo,harness=ServiceRepository(),HarnessSpy()
    service=build_service(repo,harness)
    async def fail(_):
        raise ConnectionError('upstream unavailable')
    service.requirements_provider=fail
    turn=await service.submit_task(repo.user_id,repo.conversation.id,'connection-error',TaskRequirements(objective='Analyse stock and provide a replenishment plan',mode='task'))
    await service.wait(turn.id)
    assert turn.status=='failed'
    assert 'pending_input' not in turn.execution_summary
    assert '希望得到' not in turn.answer
    assert not harness.created


def test_attachment_context_represents_every_file_and_prioritizes_business_notes():
    from agent_harness.conversations.service import ConversationService
    inputs={f'data-{i}.csv':'x'*9000 for i in range(8)}
    inputs['rules.md']='Specific unit conversion and reservation rules'
    bounded=ConversationService._attachment_context(inputs)
    assert set(bounded)==set(inputs)
    assert bounded['rules.md']==inputs['rules.md']
    assert sum(map(len,bounded.values()))<=16000

@pytest.mark.anyio
async def test_followup_inherits_original_files_and_latest_constraints():
    from agent_harness.conversations.contracts import DisplayTurn
    repo,harness=ServiceRepository(),HarnessSpy()
    service=build_service(repo,harness)
    source=await repo.allocate_turn(repo.user_id,repo.conversation.id,'source','Analyse stock',execution_summary={
        '_request_requirements':TaskRequirements(objective='Analyse stock',inputs={'stock.csv':'original','rules.md':'units'},outputs=[{'path':'plan.md'}]).model_dump(mode='json'),
        'task_requirements':{'inputs':['stock.csv','rules.md']}})
    source.status='succeeded';source.route='respond'
    service.classifier.decision_provider=lambda _: {'route':'execute','reason':'revise budget','capability':'generic_artifact','task_turn_id':str(source.id)}
    async def context(*_):
        return ConversationContext(current_work=DisplayTurn(id=source.id,turn_number=source.turn_number,question=source.question,answer=None,status=source.status,task_requirements={'inputs':['stock.csv','rules.md']}))
    service.context_builder.build=context
    async def update_intake(user_id,turn_id,raw,public):
        turn=await repo.get_owned_turn(user_id,turn_id)
        turn.execution_summary.update(_request_requirements=raw,task_requirements=public)
    repo.update_intake=update_intake
    turn=await service.submit_task(repo.user_id,repo.conversation.id,'change',TaskRequirements(objective='Budget now 120000; supplier delayed',inputs={'change.md':'new budget'}))
    await service.wait(turn.id)
    assert harness.created[0].inputs=={'stock.csv':'original','rules.md':'units','change.md':'new budget'}
    assert 'Analyse stock' in harness.created[0].objective
    assert 'Budget now 120000' in harness.created[0].objective
    assert set(turn.execution_summary['_request_requirements']['inputs'])=={'stock.csv','rules.md','change.md'}

@pytest.mark.anyio
async def test_deliverable_provider_uses_function_calls_and_local_validation():
    from agent_harness.conversations.service import build_model_requirements_provider
    class Model:
        def with_structured_output(self,schema,**kwargs):
            assert isinstance(schema,dict)
            assert kwargs=={'method':'function_calling','include_raw':True}
            return self
        async def ainvoke(self,messages):
            return {'parsed':{'outputs':[{'path':'stock-analysis.md','condition':'exists'}]}}
    plan=await build_model_requirements_provider(Model())({'requirements':{'objective':'Review stock'}})
    assert plan.outputs[0].path=='stock-analysis.md'

@pytest.mark.anyio
@pytest.mark.parametrize("as_tool", [True, False])
async def test_deliverable_provider_validates_compatible_raw_response(as_tool):
    import json
    from types import SimpleNamespace
    from agent_harness.conversations.service import build_model_requirements_provider
    data={'outputs':[{'path':'analysis.md','condition':'exists'}]}
    class Model:
        def with_structured_output(self,*args,**kwargs): return self
        async def ainvoke(self,messages):
            return {'parsed':None,'raw':SimpleNamespace(
                tool_calls=[{'name':'PlannedOutputs','args':data}] if as_tool else [],
                content='' if as_tool else json.dumps(data))}
    result=await build_model_requirements_provider(Model())({})
    assert result.outputs[0].path=='analysis.md'

@pytest.mark.anyio
async def test_deliverable_provider_rejects_unsafe_raw_paths():
    from types import SimpleNamespace
    from pydantic import ValidationError
    from agent_harness.conversations.service import build_model_requirements_provider
    class Model:
        def with_structured_output(self,*args,**kwargs): return self
        async def ainvoke(self,messages):
            return {'parsed':None,'raw':SimpleNamespace(tool_calls=[],content='{"outputs":[{"path":"../outside.txt"}]}')}
    with pytest.raises(ValidationError):
        await build_model_requirements_provider(Model())({})

@pytest.mark.anyio
async def test_deliverable_planning_uses_requirements_and_file_structure_not_old_answers():
    import json
    from agent_harness.conversations.service import build_model_requirements_provider
    class Model:
        def with_structured_output(self,*args,**kwargs): return self
        async def ainvoke(self,messages):
            payload=json.loads(messages[1].content)
            assert payload['requirements']['quality_requirements']=='No real orders'
            assert payload['input_structure']['stock.csv']=='id,quantity'
            assert payload['input_structure']['rules.md']=='Budget reduced to 120000'
            assert 'OLD_UNVERIFIED_ANALYSIS' not in messages[1].content
            assert 'SENSITIVE_ROW' not in messages[1].content
            return {'parsed':{'outputs':[{'path':'analysis.md','condition':'exists'}]}}
    await build_model_requirements_provider(Model())({
        'requirements':{'objective':'Review inventory','quality_requirements':'No real orders','inputs':['stock.csv','rules.md']},
        'context':{'recent_turns':[{'answer':'OLD_UNVERIFIED_ANALYSIS'}],
                   'attachments':{'stock.csv':'id,quantity\nSENSITIVE_ROW,10','rules.md':'Budget reduced to 120000'}}})

def test_automatic_plan_accepts_supported_binary_deliverables_and_rejects_mismatched_json_checks():
    from pydantic import ValidationError
    from agent_harness.conversations.task_requirements import PlannedOutputs
    for suffix in ('xlsx','docx','pdf'):
        assert PlannedOutputs.model_validate({'outputs':[{'path':'plan.'+suffix,'condition':'exists'}]}).outputs[0].path.endswith(suffix)
    for output in [{'path':'plan.exe','condition':'exists'},
                   {'path':'report.md','condition':'valid_json'}]:
        with pytest.raises(ValidationError):
            PlannedOutputs.model_validate({'outputs':[output]})

@pytest.mark.anyio
async def test_invalid_plan_is_repaired_once_with_validation_feedback():
    from agent_harness.conversations.service import build_model_requirements_provider
    class Model:
        calls=0
        def with_structured_output(self,*args,**kwargs): return self
        async def ainvoke(self,messages):
            self.calls+=1
            if self.calls==1:
                return {'parsed':{'outputs':[{'path':'plan.xlsx','condition':'valid_json'}]}}
            assert '无效' in messages[-1].content
            return {'parsed':{'outputs':[{'path':'plan.csv','condition':'exists'}]}}
    model=Model()
    result=await build_model_requirements_provider(model)({})
    assert model.calls==2
    assert result.outputs[0].path=='plan.csv'

@pytest.mark.anyio
async def test_plan_repair_is_bounded_and_does_not_repeat_transport_errors():
    from pydantic import ValidationError
    from agent_harness.conversations.service import build_model_requirements_provider
    class Model:
        calls=0
        transport=False
        def with_structured_output(self,*args,**kwargs): return self
        async def ainvoke(self,messages):
            self.calls+=1
            if self.transport: raise ConnectionError('unavailable')
            return {'parsed':{'outputs':[{'path':'../outside.md'}]}}
    model=Model()
    with pytest.raises(ValidationError):
        await build_model_requirements_provider(model)({})
    assert model.calls==2
    model.calls=0; model.transport=True
    with pytest.raises(ConnectionError):
        await build_model_requirements_provider(model)({})
    assert model.calls==1

@pytest.mark.anyio
async def test_planning_deadline_covers_output_repair_too():
    import asyncio
    from agent_harness.conversations.service import build_model_requirements_provider
    class Model:
        calls=0
        def with_structured_output(self,*args,**kwargs): return self
        async def ainvoke(self,messages):
            self.calls+=1
            if self.calls > 1:
                await asyncio.sleep(1)
            return {'parsed':{'outputs':[{'path':'../outside.md'}]}}
    model=Model()
    with pytest.raises(TimeoutError):
        await build_model_requirements_provider(model,timeout_seconds=.2)({})
    assert model.calls==2

@pytest.mark.anyio
@pytest.mark.parametrize('retry_text',['重试','重试刚才的更新，资料和要求沿用。'])
async def test_plain_text_retry_in_task_mode_inherits_failed_original_requirements(retry_text):
    repo,harness=ServiceRepository(),HarnessSpy();service=build_service(repo,harness)
    old=await repo.allocate_turn(repo.user_id,repo.conversation.id,'failed-plain','Analyse',
        execution_summary={'_request_requirements':TaskRequirements(objective='Analyse',mode='task',
            inputs={'orders.csv':'id,amount\n1,20'},outputs=[{'path':'report.md'}]).model_dump()})
    old.status='failed'
    new=await service.submit_turn(repo.user_id,repo.conversation.id,'retry-plain',retry_text,'task')
    await service.wait(new.id)
    assert harness.created[0].inputs=={'orders.csv':'id,amount\n1,20'}
    assert 'Analyse' in harness.created[0].objective
    assert new.question==retry_text
    assert new.execution_summary['_planning_request']==old.question
    assert harness.created[0].current_request==old.question

@pytest.mark.anyio
async def test_retry_failed_initial_route_restores_original_message():
    repo,harness=ServiceRepository(),HarnessSpy();service=build_service(repo,harness,
        route_provider=lambda payload:{'route':'execute','reason':'Analyse orders','capability':'generic_artifact'})
    old=await repo.allocate_turn(repo.user_id,repo.conversation.id,'failed-route','Analyse the supplied orders')
    old.status='failed'
    service.requirements_provider=lambda payload:{'outputs':[{'path':'report.md'}]}
    new=await service.submit_turn(repo.user_id,repo.conversation.id,'retry-route','重试')
    await service.wait(new.id)
    assert harness.created[0].objective.startswith('Analyse the supplied orders')
    assert new.execution_summary['task_of']['turn_id']==str(old.id)


@pytest.mark.parametrize('text',['重试，预算改成800','重试刚才的更新，通知另存一个文件','资料沿用','不要重试'])
def test_retry_control_does_not_swallow_new_business_requirements(text):
    from agent_harness.conversations.service import retry_without_changes
    assert not retry_without_changes(text)


@pytest.mark.anyio
async def test_plain_generic_task_plans_outputs_instead_of_requesting_internal_checks():
    repo, harness = ServiceRepository(), HarnessSpy()
    service = build_service(repo, harness, route_provider=lambda payload: {
        'route':'execute', 'reason':'Prepare business analysis', 'capability':'generic_artifact'})
    service.requirements_provider = lambda payload: {'outputs':[{'path':'report.md'}]}
    turn = await service.submit_turn(repo.user_id, repo.conversation.id, 'plain-analysis', 'Analyse these orders for my manager')
    await service.wait(turn.id)
    assert turn.status == 'succeeded'
    assert len(harness.created) == 1
    assert harness.created[0].checks[0].path == 'report.md'
    assert 'pending_input' not in turn.execution_summary


@pytest.mark.anyio
async def test_plain_generic_update_keeps_latest_family_goal_files_and_human_answers():
    repo, harness = ServiceRepository(), HarnessSpy()
    root = await repo.allocate_turn(repo.user_id, repo.conversation.id, 'root', 'Analyse orders')
    root.status = 'succeeded'
    latest = await repo.allocate_turn(repo.user_id, repo.conversation.id, 'latest', 'Separate currencies', execution_summary={
        'task_of':{'turn_id':str(root.id)},
        '_request_requirements':TaskRequirements(objective='Analyse orders; separate currencies', inputs={'orders.csv':'id,amount\n1,20'}, outputs=[{'path':'report.md'}]).model_dump(),
        '_clarification_answers':[{'question':'Duplicates?', 'answer':'Keep O102 once; exclude O106'}]})
    latest.status='succeeded'; latest.run_id='oldrun'
    explanation = await repo.allocate_turn(repo.user_id, repo.conversation.id, 'explanation', 'Explain margin',
        execution_summary={'task_of':{'turn_id':str(root.id)}})
    explanation.status='succeeded'

    service = build_service(repo, harness, route_provider=lambda payload: {
        'route':'execute', 'reason':'Update cost', 'capability':'generic_artifact', 'task_turn_id':str(root.id)})
    from agent_harness.conversations.contracts import DisplayTurn
    async def context(*args):
        return ConversationContext(current_work=DisplayTurn(id=root.id, turn_number=root.turn_number,
            question=root.question, answer=None, status='succeeded', task_requirements={'objective':'Analyse orders'}))
    service.context_builder.build = context
    carried=[]
    def carry(user_id, source, inputs):
        carried.append(source.id)
        return {**inputs,'report.md':'Previous report draft'}
    service._carry_revision_artifacts=carry
    turn = await service.submit_turn(repo.user_id, repo.conversation.id, 'cost-update', 'B cost is 100 now')
    await service.wait(turn.id)
    assert turn.status == 'succeeded'
    task = harness.created[0]
    assert task.inputs == {'orders.csv':'id,amount\n1,20','report.md':'Previous report draft'}
    assert carried and carried[0]==latest.id
    assert all(text in task.objective for text in ['Analyse orders','separate currencies','exclude O106','B cost is 100'])
    assert turn.execution_summary['task_of']['turn_id'] == str(root.id)

@pytest.mark.anyio
async def test_revision_inherits_automatically_planned_outputs_without_replanning():
    repo, harness, calls = ServiceRepository(), HarnessSpy(), []
    service = build_service(repo, harness)
    def planner(payload):
        calls.append(payload)
        return {'outputs':[{'path':'report.md','condition':'exists','expected':''}]}
    service.requirements_provider = planner
    turn = await service.submit_task(repo.user_id, repo.conversation.id, 'plan-original',
        TaskRequirements(objective='Compare quotations', mode='task'))
    await service.wait(turn.id)
    revised = await service.revise_turn(repo.user_id, repo.conversation.id, turn.id,
        'plan-revision', TaskRequirements(objective='Add budget headroom', mode='task'))
    await service.wait(revised.id)
    assert len(calls) == 1
    assert revised.execution_summary['_request_requirements']['outputs'][0]['path'] == 'report.md'


def test_revision_new_reference_does_not_discard_explicit_checks():
    from agent_harness.conversations.service import revision_outputs
    previous=[{'path':'report.md','condition':'contains','expected':'confirmed'},
              {'path':'data.json','condition':'valid_json'}]
    assert revision_outputs(TaskRequirements(objective='Also add appendix.md'),previous,{})==previous
    renamed=revision_outputs(TaskRequirements(objective='文件名改成“new.md”'),previous[:1],{})
    assert renamed[0].condition=='contains' and renamed[0].expected=='confirmed'


def test_revision_does_not_resurrect_archived_input(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from agent_harness.conversations.service import ConversationService
    from agent_harness.tooling import file_server as file_mcp
    monkeypatch.setenv('HARNESS_MCP_WORKSPACE',str(tmp_path))
    (tmp_path/'notes.txt').write_text('archived newer content',encoding='utf-8')
    file_mcp.archive_file('notes.txt')
    detail={'task':{'user_id':'alice','inputs':{'notes.txt':'original'},'checks':[]},'artifacts':[]}
    service=SimpleNamespace(harness=SimpleNamespace(inspect=lambda run:detail,
        ledger=SimpleNamespace(artifact_root=lambda run:tmp_path)))
    source=SimpleNamespace(run_id='old')
    carry=ConversationService._carry_revision_artifacts
    assert carry(service,'alice',source,{'notes.txt':'original'})=={}
    assert carry(service,'alice',source,{'notes.txt':'new user upload'})=={'notes.txt':'new user upload'}
    detail['task']['inputs']={}
    assert carry(service,'alice',source,{'notes.txt':'archived newer content'})=={}


@pytest.mark.anyio
async def test_archive_transfer_uses_latest_source_not_task_root(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from agent_harness.conversations.service import ConversationService
    from agent_harness.tooling import file_server as file_mcp
    a=tmp_path/'A';b=tmp_path/'B';c=tmp_path/'C'
    for root in (a,b,c): root.mkdir()
    monkeypatch.setenv('HARNESS_MCP_WORKSPACE',str(b))
    (b/'notes.txt').write_text('latest',encoding='utf-8')
    receipt=file_mcp.archive_file('notes.txt')
    root_id,source_id,turn_id,conversation_id=uuid4(),uuid4(),uuid4(),uuid4()
    turn=SimpleNamespace(id=turn_id,turn_number=3,conversation_id=conversation_id,execution_summary={
        'task_of':{'turn_id':str(root_id)},'artifact_source':{'turn_id':str(source_id)}})
    async def get_turn(user,id): return turn
    async def get_owned(user,id,conversation):
        assert id==source_id and conversation==conversation_id
        return SimpleNamespace(id=source_id,turn_number=2,run_id='B',execution_summary={})
    service=SimpleNamespace(get_turn=get_turn,repository=SimpleNamespace(get_owned_turn=get_owned),
        harness=SimpleNamespace(ledger=SimpleNamespace(artifact_root=lambda run:{'A':a,'B':b,'C':c}[run]),
                                inspect=lambda run:{'task':{'user_id':'alice'}}))
    await ConversationService._carry_revision_archive(service,'alice',turn,'C')
    monkeypatch.setenv('HARNESS_MCP_WORKSPACE',str(c))
    file_mcp.restore_file(receipt['recovery_id'],'restored.txt')
    assert (c/'restored.txt').read_text(encoding='utf-8')=='latest'


@pytest.mark.anyio
async def test_implicit_followup_uses_latest_family_requirements():
    repo,harness=ServiceRepository(),HarnessSpy()
    original=await repo.allocate_turn(repo.user_id,repo.conversation.id,'old','Original task',execution_summary={
        '_request_requirements':TaskRequirements(objective='Original task',inputs={'notes.txt':'old'},outputs=[{'path':'old.md'}]).model_dump(mode='json')})
    original.status='succeeded'
    latest=await repo.allocate_turn(repo.user_id,repo.conversation.id,'latest','Latest revision',execution_summary={
        '_request_requirements':TaskRequirements(objective='Latest revision',inputs={'notes.txt':'latest'},outputs=[{'path':'latest.md'}]).model_dump(mode='json')})
    latest.status='failed'
    async def latest_source(user,conversation,source,before):
        assert source.id==original.id and before>latest.turn_number
        return latest
    repo.latest_family_source=latest_source
    service=build_service(repo,harness,route_provider=lambda _: {'route':'execute','reason':'retry','capability':'generic_artifact','task_turn_id':str(original.id)})
    from agent_harness.conversations.contracts import DisplayTurn
    async def context(*args):
        return ConversationContext(current_work=DisplayTurn(id=original.id,turn_number=original.turn_number,question=original.question,answer=None,status='succeeded',task_requirements={'inputs':['notes.txt']}))
    service.context_builder.build=context
    turn=await service.submit_task(repo.user_id,repo.conversation.id,'retry-latest',TaskRequirements(objective='Retry the agenda'))
    await service.wait(turn.id)
    assert harness.created[-1].inputs['notes.txt']=='latest'
    assert harness.created[-1].checks[0].path=='latest.md'
    assert harness.created[-1].current_request=='Retry the agenda'
def test_revision_native_formats_replace_only_unambiguous_auto_outputs():
    from agent_harness.conversations.service import revision_outputs
    from agent_harness.conversations.task_requirements import TaskRequirements, OutputRequirement
    old=[OutputRequirement(path='plan.md',condition='exists'),OutputRequirement(path='costs.csv',condition='auto')]
    new=revision_outputs(TaskRequirements(objective='费用表用Excel，安排用Word，旧版留一下'),old,{})
    assert [x.path for x in new]==['plan.docx','costs.xlsx']
    assert revision_outputs(TaskRequirements(objective='附件是Excel和Word，预算改到900'),old,{})==old
    assert revision_outputs(TaskRequirements(objective='不要改成Excel，只调整金额'),old,{})==old

def test_revision_can_replace_native_formats_with_simpler_formats_and_keep_strict_checks():
    from agent_harness.conversations.service import revision_outputs
    from agent_harness.conversations.task_requirements import TaskRequirements,OutputRequirement
    old=[OutputRequirement(path='plan.docx'),OutputRequirement(path='costs.xlsx')]
    changed=revision_outputs(TaskRequirements(objective='安排改成Markdown，费用表改成CSV，不用原来的格式了'),old,{})
    assert [x.path for x in changed]==['plan.md','costs.csv']
    strict=[OutputRequirement(path='fixed.docx',condition='exact',expected='fixed')]
    assert revision_outputs(TaskRequirements(objective='改成Markdown'),strict,{})==strict
    assert revision_outputs(TaskRequirements(objective='参考Markdown资料，不要改成CSV'),old,{})==old
    changed=revision_outputs(TaskRequirements(objective='不用Word了，改用Markdown；费用改成CSV'),old,{})
    assert [x.path for x in changed]==['plan.md','costs.csv']



def test_revision_adds_explicitly_named_companion_without_losing_existing_checks():
    from agent_harness.conversations.service import revision_outputs
    previous=[{'path':'安排.docx','condition':'exists'},{'path':'费用.xlsx','condition':'exact','expected':'keep-check'}]
    outputs=revision_outputs(TaskRequirements(objective='通知再单独给我一份，叫团队活动通知.docx，原来的安排和费用也保留。'),previous,{})
    assert [x.path for x in outputs]==['安排.docx','费用.xlsx','团队活动通知.docx']
    assert outputs[1].condition=='exact' and outputs[1].expected=='keep-check'


def test_reference_and_negated_filename_do_not_create_companion_requirement():
    from agent_harness.conversations.service import revision_outputs
    previous=[{'path':'安排.docx','condition':'exists'}]
    for text in ['输入有一份叫说明.docx的文件，参考它调整安排。','不要单独生成叫说明.docx的文件。','输入资料单独上传了一份，叫说明.docx，参考它调整安排。']:
        assert revision_outputs(TaskRequirements(objective=text),previous,{})==previous



def test_named_companion_cannot_expand_outside_workspace_or_duplicate_existing_output():
    from agent_harness.conversations.service import revision_outputs
    previous=[{'path':'安排.docx','condition':'exists'}]
    with pytest.raises(ValueError):
        revision_outputs(TaskRequirements(objective='通知单独给我一份，叫../../outside.docx'),previous,{})
    outputs=revision_outputs(TaskRequirements(objective='单独给我一份，叫安排.docx'),previous,{})
    assert len(outputs)==1
