from uuid import uuid4
from agent_harness.infrastructure.storage import Ledger


def test_reply_state_uses_owned_frozen_sources_and_receipts_not_generated_narrative(tmp_path):
    from agent_harness.tasks.work_state import work_reply_state
    ledger=Ledger(tmp_path);rid='a'*32
    ledger.create(rid,{'user_id':'owner','objective':'规划','inputs':{
      'capacity.csv':'id,role\nE03,测试\n', 'prior-drafts/旧稿.md':'E03是数据，已离职'},
      'checks':[],'work_contract':{}},{})
    state=work_reply_state(ledger,rid,'owner')
    assert '测试' in str(state['sources']) and '已离职' not in str(state)
    assert work_reply_state(ledger,rid,'other') is None
    assert 'as_of_utc' in state


def test_work_reply_projection_removes_stale_task_answers_without_losing_user_questions():
    from agent_harness.tasks.work_state import reply_context
    from agent_harness.conversations.contracts import ConversationContext,DisplayTurn
    turn=DisplayTurn(id=uuid4(),turn_number=1,question='人员有变',answer='E03是数据，已离职',status='succeeded',run_id='a'*32)
    chat=turn.model_copy(update={'run_id':None,'answer':'旧状态解释仍说E03是数据'})
    context=ConversationContext(current_work=turn,recent_turns=[turn,chat],summary='旧助手断言',
        attachments={'prior-output/旧稿.md':'E03是数据，已离职'})
    result=reply_context(context,{'status':'succeeded','sources':{'capacity.csv':{'text':'E03,测试','truncated':False}}})
    assert result.current_work.answer is None and result.recent_turns[0].answer is None
    assert result.current_work.question=='人员有变' and result.summary==''
    assert result.work_state['sources']['capacity.csv']['text']=='E03,测试'
    assert result.recent_turns[1].answer is None
    assert result.attachments=={'capacity.csv':'E03,测试'}
    assert context.current_work.answer is not None


def test_reply_projection_keeps_new_uploads_and_explicit_same_path_replacements():
    from agent_harness.tasks.work_state import reply_context
    from agent_harness.conversations.contracts import ConversationContext
    context=ConversationContext(attachments={'old.csv':'人数8','new.csv':'新数据','prior-output/旧稿.md':'旧错话'})
    state={'source_paths':['old.csv'],'sources':{'old.csv':{'text':'人数10'}}}
    assert reply_context(context,state).attachments=={'old.csv':'人数10','new.csv':'新数据'}
    assert reply_context(context,state,supplied_paths=['old.csv']).attachments['old.csv']=='人数8'


def test_diagnostic_compatibility_does_not_erase_business_requirements_or_mutate_frozen_task():
    from agent_harness.tasks.work_state import current_contract
    task={'work_contract':{'invariants':[{'id':'request-1','quote':'预算900'},
        {'id':'deferred-2-1','quote':'自动检查诊断'}]}}
    result=current_contract(task)
    assert result['invariants']==[{'id':'request-1','quote':'预算900'}]
    assert len(task['work_contract']['invariants'])==2
    assert current_contract({'work_contract':{}})=={}
