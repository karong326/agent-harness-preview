import pytest
from agent_harness.conversations.contracts import ConversationContext,DisplayTurn
from agent_harness.conversations.task_requirements import TaskRequirements
from test_conversation_service import ServiceRepository,HarnessSpy,build_service


@pytest.mark.anyio
async def test_linked_missing_material_question_is_rechecked_after_owned_materials_are_available():
    repo,harness=ServiceRepository(),HarnessSpy();seen=[]
    original=TaskRequirements(objective='分析库存并给补货方案',inputs={
        '库存.csv':'material_id,reserved\nM1,10\n','口径.md':'预留是已分配给确定订单的库存'},outputs=[{'path':'方案.md'}])
    source=await repo.allocate_turn(repo.user_id,repo.conversation.id,'root','分析库存',execution_summary={
      '_request_requirements':original.model_dump(mode='json'),'task_requirements':{'inputs':list(original.inputs)}})
    source.status='failed'
    def classify(payload):
        seen.append(payload)
        supplied=payload['context']['attachments']
        return {'route':'execute' if supplied else 'clarify','reason':'检查已有资料',
          'capability':'generic_artifact','task_turn_id':str(source.id),
          'missing_fields':[] if supplied else ['库存数据'],'clarification_question':'' if supplied else '请提供库存数据'}
    service=build_service(repo,harness,route_provider=classify)
    async def context(*_):
        return ConversationContext(current_work=DisplayTurn(id=source.id,turn_number=source.turn_number,
          question=source.question,answer=None,status=source.status,task_requirements={'inputs':list(original.inputs)}))
    service.context_builder.build=context
    turn=await service.submit_task(repo.user_id,repo.conversation.id,'update',TaskRequirements(objective='预留已包括前两周确定需求'))
    await service.wait(turn.id)
    assert len(seen)==2
    assert set(seen[1]['context']['attachments'])==set(original.inputs)
    assert len(harness.created)==1
    assert harness.created[0].inputs==original.inputs
    assert turn.status!='waiting'


@pytest.mark.anyio
async def test_genuine_clarification_without_linked_materials_does_not_loop():
    repo,harness=ServiceRepository(),HarnessSpy();seen=[]
    def classify(payload):
        seen.append(payload)
        return {'route':'clarify','reason':'缺少必要授权','missing_fields':['是否发送'],'clarification_question':'是否发送？'}
    service=build_service(repo,harness,route_provider=classify)
    turn=await service.submit_task(repo.user_id,repo.conversation.id,'new',TaskRequirements(objective='把说明发出去'))
    await service.wait(turn.id)
    assert turn.status=='waiting' and len(seen)==1
    assert not harness.created
