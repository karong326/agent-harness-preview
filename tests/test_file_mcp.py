import asyncio
import hashlib

import pytest

from agent_harness.tooling import file_server as file_mcp
from agent_harness.tasks.contracts import MCPConfig
from agent_harness.extensions.mcp import load_mcp
from agent_harness.artifacts.workspace import Workspace
from test_harness import settings

def test_read_only_mcp_does_not_interrupt_on_legacy_uncertain_write_receipt(tmp_path):
    from test_harness import ScriptModel,action,task
    from agent_harness.engine.runtime import Harness
    from langchain_core.messages import AIMessage
    cfg=settings(tmp_path,mcp={'read':MCPConfig(connection={'transport':'stdio','command':'@harness-python',
                 'args':['-m','agent_harness.tooling.file_server']},workspace_env='HARNESS_MCP_WORKSPACE',
                 tools=['file_details'],approval=False,mutating=False)})
    model=ScriptModel(responses=[action('write_todos',{'todos':[{'content':'核对资料并生成结果文件','status':'in_progress'}]},'plan'),
         action('file_details',{'path':'source.txt'},'read'),
         action('write_text',{'path':'result.txt','content':'accepted'},'write'),AIMessage(content='Done')])
    h=Harness(cfg,lambda:model)
    run_id=h.create(task().model_copy(update={'inputs':{'source.txt':'facts'}}))
    h.ledger.receipt(run_id,'coordinator:read','processing')
    assert h.execute(run_id)['status']=='succeeded'
    assert h.ledger.call(run_id,'coordinator:read')['status']=='processing'


def test_file_operations_and_boundaries(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_MCP_WORKSPACE', str(tmp_path))
    (tmp_path / 'notes.md').write_text('成都行程', encoding='utf-8')
    assert file_mcp.file_details('notes.md')['sha256'] == hashlib.sha256('成都行程'.encode()).hexdigest()
    assert file_mcp.find_in_files('成都')['matches'][0]['path'] == 'notes.md'
    file_mcp.move_file('notes.md', 'trip.md')
    receipt = file_mcp.archive_file('trip.md')
    assert not (tmp_path / 'trip.md').exists()
    assert not file_mcp.find_in_files('成都')['matches']
    file_mcp.restore_file(receipt['recovery_id'], 'restored.md')
    assert (tmp_path / 'restored.md').read_text(encoding='utf-8') == '成都行程'
    with pytest.raises(ValueError):
        file_mcp.file_details('../outside.txt')
    with pytest.raises(ValueError):
        file_mcp.file_details('.')
    with pytest.raises(ValueError):
        file_mcp.move_file('restored.md', '.harness/private.md')
    (tmp_path / 'existing.md').write_text('keep')
    with pytest.raises(ValueError):
        file_mcp.move_file('restored.md', 'existing.md')
    assert (tmp_path / 'existing.md').read_text() == 'keep'


def test_real_mcp_protocol_workspace_binding_and_permissions(tmp_path):
    root = tmp_path / 'task'; root.mkdir()
    (root / 'notes.txt').write_text('task-local-content')
    connection = {'transport': 'stdio', 'command': '@harness-python',
                  'args': ['-m', 'agent_harness.tooling.file_server']}
    cfg = settings(tmp_path, mcp={
        'read': MCPConfig(connection=connection, workspace_env='HARNESS_MCP_WORKSPACE',
                          tools=['file_details', 'find_in_files'], approval=False, mutating=False),
        'change': MCPConfig(connection=connection, workspace_env='HARNESS_MCP_WORKSPACE',
                            tools=['move_file', 'archive_file', 'restore_file'], approval=True)})
    loaded, approvals = asyncio.run(load_mcp(cfg, lambda *a, **k: None, Workspace(root)))
    assert approvals == {'move_file', 'archive_file', 'restore_file'}
    assert not cfg.mcp['read'].mutating and cfg.mcp['change'].mutating
    tools = {t.name: t for t in loaded}
    assert hashlib.sha256(b'task-local-content').hexdigest() in str(tools['file_details'].invoke({'path': 'notes.txt'}))
    assert 'task-local-content' in str(tools['find_in_files'].invoke({'query': 'task-local'}))
    tools['move_file'].invoke({'source': 'notes.txt', 'destination': 'renamed.txt'})
    assert (root / 'renamed.txt').exists()
    assert 'env' not in cfg.mcp['read'].connection
    other = tmp_path / 'other'; other.mkdir()
    other_tools, _ = asyncio.run(load_mcp(cfg, lambda *a, **k: None, Workspace(other)))
    search = next(t for t in other_tools if t.name == 'find_in_files')
    assert 'task-local-content' not in str(search.invoke({'query': 'task-local'}))
    with pytest.raises(ValueError, match='工作区'):
        asyncio.run(load_mcp(cfg, lambda *a, **k: None))


def test_large_file_management_and_bounded_search(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_MCP_WORKSPACE', str(tmp_path))
    content=b'x'*2_000_001
    (tmp_path/'large.txt').write_bytes(content)
    assert file_mcp.file_details('large.txt')['sha256']==hashlib.sha256(content).hexdigest()
    assert file_mcp.find_in_files('x')=={'matches':[], 'truncated':True}
    file_mcp.move_file('large.txt','renamed.txt')
    receipt=file_mcp.archive_file('renamed.txt')
    file_mcp.restore_file(receipt['recovery_id'],'restored.txt')
    assert (tmp_path/'restored.txt').read_bytes()==content
    (tmp_path/'matches.md').write_text('\n'.join(['成都']*100),encoding='utf-8')
    found=file_mcp.find_in_files('成都')
    assert len(found['matches'])==50 and found['truncated']


def test_archive_survives_revision_without_recreating_old_input(tmp_path,monkeypatch):
    first=tmp_path/'first';second=tmp_path/'second'
    first.mkdir();second.mkdir()
    monkeypatch.setenv('HARNESS_MCP_WORKSPACE',str(first))
    (first/'notes.txt').write_text('latest archived content',encoding='utf-8')
    receipt=file_mcp.archive_file('notes.txt')
    file_mcp.carry_archive(Workspace(first),Workspace(second))
    assert not (second/'notes.txt').exists()
    monkeypatch.setenv('HARNESS_MCP_WORKSPACE',str(second))
    file_mcp.restore_file(receipt['recovery_id'],'restored.txt')
    assert (second/'restored.txt').read_text(encoding='utf-8')=='latest archived content'
    assert file_mcp.archived_paths(Workspace(second))==[]

def test_revision_drafts_keep_readable_bytes_across_rounds(tmp_path):
    source=Workspace(tmp_path/'first');source.write('安排.md','旧版')
    second=Workspace(tmp_path/'second')
    records=file_mcp.carry_revision_drafts(source,second,'a'*32,['安排.md'])
    old='prior-drafts/'+('a'*32)+'/安排.md'
    assert second.path(old).read_text(encoding='utf-8')=='旧版'
    assert records['artifacts'][0]['sha256']==source.describe(source.path('安排.md'))['sha256']
    second.write('安排.md','新版')
    third=Workspace(tmp_path/'third')
    file_mcp.carry_revision_drafts(second,third,'b'*32,['安排.md'])
    assert third.path(old).read_text(encoding='utf-8')=='旧版'
    assert third.path('prior-drafts/'+('b'*32)+'/安排.md').read_text(encoding='utf-8')=='新版'
    assert source.path('安排.md').read_text(encoding='utf-8')=='旧版'


def test_revision_drafts_never_overwrite_a_colliding_history_file(tmp_path):
    source=Workspace(tmp_path/'source');source.write('安排.md','原稿')
    target=Workspace(tmp_path/'target')
    file_mcp.carry_revision_drafts(source,target,'c'*32,['安排.md'])
    target.write('prior-drafts/'+('c'*32)+'/安排.md','冲突内容')
    with pytest.raises(ValueError,match='历史副本'):
        file_mcp.carry_revision_drafts(source,target,'c'*32,['安排.md'])
    assert source.path('安排.md').read_text(encoding='utf-8')=='原稿'
