import hashlib
import json

import pytest
from langchain_core.messages import AIMessage

from agent_harness.tooling import file_server as file_mcp
from agent_harness.tasks.contracts import Check, MCPConfig, Task
from agent_harness.engine.runtime import Harness
from agent_harness.artifacts.workspace import Workspace
from test_harness import ScriptModel, action, settings


def configured(tmp_path):
    return settings(tmp_path, mcp={'files': MCPConfig(
        connection={'transport': 'stdio', 'command': '@harness-python',
                    'args': ['-m', 'agent_harness.tooling.file_server']},
        workspace_env='HARNESS_MCP_WORKSPACE', tools=['archive_files'], approval=True)})


def test_one_approval_archives_exact_batch_and_survives_restart(tmp_path):
    cfg = configured(tmp_path)
    model = ScriptModel(responses=[
        action('archive_files', {'paths': ['旧稿甲.md', '旧稿乙.md']}, 'batch'),
        AIMessage(content='已归档，最终版保持不变。')])
    h = Harness(cfg, lambda: model)
    rid = h.create(Task(user_id='alice', objective='把这两份旧稿归档，最终版别动。', checks=[Check(kind="exists",path="最终版.md")]))
    area = Workspace(h.ledger.artifact_root(rid))
    for name, content in [('旧稿甲.md', '甲'), ('旧稿乙.md', '乙'), ('最终版.md', '保留')]:
        area.write(name, content)
    assert h.execute(rid)['status'] == 'waiting'
    interrupt = h.ledger.latest_event_of_kind(rid, 'interrupt')['data']['requests'][0]['value']
    assert interrupt['args']['paths'] == ['旧稿甲.md', '旧稿乙.md']
    assert len(interrupt['approval_preview']['items']) == 2
    assert all(p in str(interrupt['approval_preview']) for p in ['旧稿甲.md', '旧稿乙.md'])
    assert area.path('旧稿甲.md').exists() and area.path('旧稿乙.md').exists()
    h = Harness(cfg, lambda: model)
    assert h.execute(rid, resume=True, decision='approve')['status'] == 'succeeded'
    assert area.path('最终版.md').read_text(encoding='utf-8') == '保留'
    assert not area.path('旧稿甲.md').exists() and not area.path('旧稿乙.md').exists()
    result = h.ledger.call(rid, 'coordinator:batch')
    assert result['status'] == 'completed'
    assert len(list(area.path('.harness/trash').glob('*.json'))) == 2
    from agent_harness.validation.checks import review_operation_evidence
    evidence=review_operation_evidence(h.ledger,rid,area)[-1]
    assert evidence['arguments']['paths']==['旧稿甲.md','旧稿乙.md']
    assert evidence['files']=={'旧稿甲.md':'absent','旧稿乙.md':'absent'}
    assert len([e for e in h.ledger.events(rid) if e['type'] == 'interrupt']) == 1


@pytest.mark.parametrize('paths', [[], ['a.md', '/a.md'], ['a.md', '../outside.md'],
                                  ['a.md', '不存在.md'], ['a.md'] * 21])
def test_invalid_batch_never_partially_archives(tmp_path, monkeypatch, paths):
    monkeypatch.setenv('HARNESS_MCP_WORKSPACE', str(tmp_path))
    (tmp_path / 'a.md').write_text('keep', encoding='utf-8')
    with pytest.raises((ValueError, PermissionError)):
        file_mcp.archive_files(paths)
    assert (tmp_path / 'a.md').read_text(encoding='utf-8') == 'keep'


def test_batch_preserved_file_blocks_whole_batch(tmp_path, monkeypatch):
    tmp_path=tmp_path/'workspace'
    tmp_path.mkdir()
    monkeypatch.setenv('HARNESS_MCP_WORKSPACE', str(tmp_path))
    (tmp_path / 'a.md').write_text('draft', encoding='utf-8')
    (tmp_path / 'final.md').write_text('final', encoding='utf-8')
    from agent_harness.artifacts.workspace import Workspace
    from agent_harness.tasks.work_contract import policy_path
    policy = policy_path(Workspace(tmp_path))
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text(json.dumps({'preserved': {'final.md': hashlib.sha256(b'final').hexdigest()}}), encoding='utf-8')
    with pytest.raises(PermissionError):
        file_mcp.archive_files(['a.md', 'final.md'])
    assert (tmp_path / 'a.md').exists() and (tmp_path / 'final.md').exists()


def test_changed_file_after_preview_stops_whole_batch(tmp_path):
    cfg = configured(tmp_path)
    model = ScriptModel(responses=[action('archive_files', {'paths': ['a.md', 'b.md']}, 'batch'),
                                   AIMessage(content='文件已变化，未归档。')])
    h = Harness(cfg, lambda: model)
    rid = h.create(Task(user_id='alice', objective='归档两份旧稿。', checks=[Check(kind="exists",path="a.md")]))
    area = Workspace(h.ledger.artifact_root(rid))
    area.write('a.md', 'a'); area.write('b.md', 'b')
    assert h.execute(rid)['status'] == 'waiting'
    area.write('b.md', 'changed')
    assert h.execute(rid, resume=True, decision='approve')['status'] == 'succeeded'
    assert area.path('a.md').exists() and area.path('b.md').read_text(encoding='utf-8') == 'changed'
    assert h.ledger.call(rid, 'coordinator:batch') is None
    assert any(e['type'] == 'tool_denied' and e['data'].get('reason') == 'archive_batch_changed'
               for e in h.ledger.events(rid))


def test_interrupted_batch_reports_recoveries_without_running_remaining_files(tmp_path,monkeypatch):
    monkeypatch.setenv('HARNESS_MCP_WORKSPACE',str(tmp_path))
    for name in ['a.md','b.md','c.md']:(tmp_path/name).write_text(name,encoding='utf-8')
    original=file_mcp.move_exclusive
    def fail_second(source,target):
        if source.name=='b.md':raise OSError('simulated disk failure')
        original(source,target)
    monkeypatch.setattr(file_mcp,'move_exclusive',fail_second)
    with pytest.raises(ValueError,match='批量归档中断') as caught:
        file_mcp.archive_files(['a.md','b.md','c.md'])
    payload=json.loads(str(caught.value).split('：',1)[1])
    assert payload['remaining']==['b.md','c.md']
    assert [item['path'] for item in payload['archived']]==['a.md']
    assert (tmp_path/'b.md').exists() and (tmp_path/'c.md').exists()
    receipt=payload['archived'][0]
    file_mcp.restore_file(receipt['recovery_id'],'restored.md')
    assert (tmp_path/'restored.md').read_text(encoding='utf-8')=='a.md'


@pytest.mark.parametrize('replay',[False,True])
def test_batch_consent_is_not_a_global_permission_and_completed_calls_are_not_replayed(tmp_path,replay):
    cfg=configured(tmp_path)
    second=['a.md','b.md'] if replay else ['c.md','d.md']
    model=ScriptModel(responses=[action('archive_files',{'paths':['a.md','b.md']},'batch'),
        action('archive_files',{'paths':second},'batch' if replay else 'other-batch'),AIMessage(content='完成')])
    h=Harness(cfg,lambda:model)
    rid=h.create(Task(user_id='alice',objective='归档指定旧稿，最终版保留。',checks=[Check(kind='exists',path='final.md')]))
    area=Workspace(h.ledger.artifact_root(rid))
    for name in ['a.md','b.md','c.md','d.md','final.md']:area.write(name,name)
    assert h.execute(rid)['status']=='waiting'
    result=h.execute(rid,resume=True,decision='approve')
    if replay:
        assert result['status']=='succeeded'
        assert area.path('c.md').exists() and area.path('d.md').exists()
        assert len(list(area.path('.harness/trash').glob('*.json')))==2
        assert h.ledger.latest_event_of_kind(rid,'tool_replayed') is not None
    else:
        assert result['status']=='waiting'
        assert area.path('c.md').exists() and area.path('d.md').exists()
        assert h.execute(rid,resume=True,decision='reject')['status']=='failed'
        assert area.path('c.md').exists() and area.path('d.md').exists()
    assert area.path('final.md').exists()
