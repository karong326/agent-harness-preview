import threading
from types import SimpleNamespace
import pytest
from langchain_core.messages import AIMessage, ToolMessage

from test_harness import ScriptModel, settings, task, action
from agent_harness.engine.runtime import Harness
from agent_harness.engine.middleware import AuditMiddleware, Budget


def test_stop_created_run_is_terminal_and_cannot_resume(tmp_path):
    harness = Harness(settings(tmp_path), lambda: ScriptModel(responses=[]))
    run_id = harness.create(task())
    assert harness.request_stop(run_id)['status'] == 'cancelled'
    assert harness.request_stop(run_id)['status'] == 'cancelled'
    with pytest.raises(ValueError):
        harness.execute(run_id, resume=True)


def test_completed_run_rejects_stop_and_keeps_success(tmp_path):
    harness = Harness(settings(tmp_path), lambda: ScriptModel(responses=[
        action('write_text', {'path':'result.txt', 'content':'accepted'}, 'write'), AIMessage(content='done')]))
    run_id = harness.create(task())
    harness.execute(run_id)
    with pytest.raises(ValueError):
        harness.request_stop(run_id)
    assert harness.inspect(run_id)['status'] == 'succeeded'


def test_stop_during_tool_preserves_receipt_and_prevents_next_tool(tmp_path):
    from agent_harness.engine.control import RunCancelled
    harness = Harness(settings(tmp_path), lambda: ScriptModel(responses=[]))
    run_id = harness.create(task())
    audit = AuditMiddleware(harness.ledger, run_id, 'worker',
        Budget(harness.ledger, run_id, 10, 10), allowed=['write_text'], mutating=['write_text'])
    request = SimpleNamespace(tool_call={'name':'write_text','id':'write1','args':{}})
    def handler(request):
        harness.ledger.request_stop(run_id)
        return ToolMessage(content='written', tool_call_id='write1', name='write_text')
    with pytest.raises(RunCancelled):
        audit._wrap_tool_call(request, handler)
    assert harness.ledger.call(run_id, 'worker:write1')['status'] == 'completed'
    assert harness.ledger.latest_event_of_kind(run_id, 'tool_end')
    with pytest.raises(RunCancelled):
        audit._wrap_tool_call(request, lambda request: pytest.fail('must not run'))


def test_stop_request_wins_atomic_completion_race(tmp_path):
    harness = Harness(settings(tmp_path), lambda: ScriptModel(responses=[]))
    run_id = harness.create(task())
    harness.ledger.status(run_id, 'running')
    harness.ledger.request_stop(run_id)
    assert harness.ledger.finish_status(run_id, 'succeeded') == 'cancelled'
    assert harness.inspect(run_id)['status'] == 'cancelled'


def test_real_execution_thread_stops_before_model_requested_write(tmp_path):
    entered,release=threading.Event(),threading.Event()
    class BlockingModel(ScriptModel):
        def _generate(self,*args,**kwargs):
            entered.set()
            assert release.wait(10)
            return super()._generate(*args,**kwargs)
    model=BlockingModel(responses=[action('write_text',{'path':'result.txt','content':'accepted'},'write')])
    harness=Harness(settings(tmp_path),lambda:model)
    run_id=harness.create(task())
    results=[];errors=[]
    def execute():
        try: results.append(harness.execute(run_id))
        except BaseException as error: errors.append(error)
    worker=threading.Thread(target=execute)
    worker.start()
    try:
        assert entered.wait(10)
        assert harness.request_stop(run_id)['status']=='running'
    finally:
        release.set();worker.join(10)
    assert not worker.is_alive()
    assert errors==[]
    assert results[0]['status']=='cancelled'
    assert not any(item['path']=='result.txt' for item in results[0]['artifacts'])


def test_waiting_approval_can_be_stopped_without_execution(tmp_path):
    harness=Harness(settings(tmp_path,approve_tools=['write_text']),lambda:ScriptModel(responses=[
        action('write_text',{'path':'result.txt','content':'accepted'},'write')]))
    run_id=harness.create(task())
    assert harness.execute(run_id)['status']=='waiting'
    assert harness.request_stop(run_id)['status']=='cancelled'
    with pytest.raises(ValueError): harness.execute(run_id,resume=True,decision='approve')
    assert not any(item['path']=='result.txt' for item in harness.inspect(run_id)['artifacts'])

def test_human_answer_receipt_deduplicates_crash_window_and_refuses_changed_answer(tmp_path):
    harness=Harness(settings(tmp_path),lambda:ScriptModel(responses=[]));run_id=harness.create(task())
    assert harness.ledger.record_human_response(run_id,request_id='q1',request_type='question',decision='120000')
    assert not harness.ledger.record_human_response(run_id,request_id='q1',request_type='question',decision='120000')
    with pytest.raises(ValueError):harness.ledger.record_human_response(run_id,request_id='q1',request_type='question',decision='180000')
    assert len([e for e in harness.ledger.context_events(run_id) if e['type']=='human_response'])==1


def test_crash_after_next_question_checkpoint_republishes_question(tmp_path):
    model = ScriptModel(responses=[action('ask_user', {'question':'First?'}, 'q1'),
        action('ask_user', {'question':'Second?'}, 'q2')])
    harness = Harness(settings(tmp_path), lambda:model)
    run_id = harness.create(task())
    assert harness.execute(run_id)['status'] == 'waiting'
    first = harness.ledger.latest_event_of_kind(run_id, 'interrupt')['data']['requests'][0]['id']
    assert harness.execute(run_id, resume=True, decision={first:'A1'})['status'] == 'waiting'
    second_event = harness.ledger.latest_event_of_kind(run_id, 'interrupt')
    second = second_event['data']['requests'][0]['id']
    with harness.ledger.connect() as db:
        db.execute('DELETE FROM events WHERE seq=?', (second_event['id'],))
    harness.ledger.status(run_id, 'running')
    recovered = harness.execute(run_id, resume=True, decision={first:'A1'})
    assert recovered['status'] == 'waiting'
    pending = harness.ledger.latest_event_of_kind(run_id, 'interrupt')['data']['requests'][0]
    assert pending['id'] == second
    assert pending['value']['question'] == 'Second?'
    assert model._position == 2
