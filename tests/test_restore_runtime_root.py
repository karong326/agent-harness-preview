"""Restored checkpoint execution must stay in the current runtime root."""
import shutil
from langchain_core.messages import AIMessage
from agent_harness.engine.runtime import Harness
from test_harness import settings,task,ScriptModel,action

def test_pending_run_restored_at_new_root_never_recreates_old_root(tmp_path):
    source=tmp_path/'source';restored=tmp_path/'restored'
    cfg=settings(source,approve_tools=['write_text'])
    first=Harness(cfg,lambda:ScriptModel(responses=[action('write_text',{'path':'result.txt','content':'accepted'},'w1')]))
    run_id=first.create(task());assert first.execute(run_id)['status']=='waiting'
    shutil.copytree(source,restored)
    unavailable=tmp_path/'source-archived';assert source.resolve().parent==tmp_path.resolve()
    source.rename(unavailable)
    second=Harness(cfg.model_copy(update={'data_dir':str(restored)}),lambda:ScriptModel(responses=[AIMessage(content='done')]))
    result=second.execute(run_id,resume=True,decision='approve')
    assert result['status']=='succeeded'
    assert (second.ledger.artifact_root(run_id)/'result.txt').read_text()=='accepted'
    assert not source.exists()


def test_restored_execution_uses_its_copied_frozen_skill_snapshot(tmp_path,monkeypatch):
    from pathlib import Path
    from agent_harness.engine import runtime
    library=tmp_path/'library';skill=library/'restore-skill';skill.mkdir(parents=True)
    (skill/'SKILL.md').write_text('---\nname: restore-skill\ndescription: Restore snapshot test\n---\nUse the frozen snapshot only.\n')
    source=tmp_path/'source';restored=tmp_path/'restored'
    cfg=settings(source,approve_tools=['write_text']).model_copy(update={'skills_dir':str(library)})
    first=Harness(cfg,lambda:ScriptModel(responses=[action('write_text',{'path':'result.txt','content':'accepted'},'w1')]))
    run_id=first.create(task());assert first.execute(run_id)['status']=='waiting'
    shutil.copytree(source,restored);source.rename(tmp_path/'source-archived')
    actual=runtime.build_agent;captured=[]
    def spy(cfg,*args,**kwargs):
        captured.append(Path(cfg.skills_dir));return actual(cfg,*args,**kwargs)
    monkeypatch.setattr(runtime,'build_agent',spy)
    second=Harness(cfg.model_copy(update={'data_dir':str(restored)}),lambda:ScriptModel(responses=[AIMessage(content='done')]))
    assert second.execute(run_id,resume=True,decision='approve')['status']=='succeeded'
    assert captured[-1]==restored/'runs'/run_id/'skills'
    assert 'frozen snapshot' in (captured[-1]/'restore-skill/SKILL.md').read_text()

def test_stop_request_obeys_restored_executor_lock(tmp_path):
    from filelock import FileLock
    source=tmp_path/'source';restored=tmp_path/'restored'
    cfg=settings(source);first=Harness(cfg);run_id=first.create(task())
    shutil.copytree(source,restored)
    second=Harness(cfg.model_copy(update={'data_dir':str(restored)}))
    second.ledger.status(run_id,'running')
    with FileLock(str(restored/f'{run_id}.lock')):
        assert second.request_stop(run_id)['status']=='running'
        assert not second.ledger.latest_event_of_kind(run_id,'done')
    assert second.request_stop(run_id)['status']=='cancelled'
