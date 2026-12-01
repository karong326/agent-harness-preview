from types import SimpleNamespace
import pytest
from agent_harness.extensions.mcp_management import MCPPreferences,tool_manifest
from agent_harness.tasks.contracts import MCPConfig


def test_mcp_preferences_are_versioned_and_cannot_expand_authority(tmp_path):
    configured={'files':MCPConfig(connection={'transport':'stdio','command':'known'},tools=['read','move'])}
    prefs=MCPPreferences(tmp_path,'user')
    v1=prefs.set_tools(configured,'files',['read'])
    assert prefs.apply(configured)['files'].tools==['read']
    assert prefs.apply(configured)['files'].approval is True
    v2=prefs.set_tools(configured,'files',['read','move'])
    prefs.rollback(v1['version'])
    assert prefs.apply(configured)['files'].tools==['read']
    with pytest.raises(ValueError):prefs.set_tools(configured,'files',['execute_unapproved'])
    assert MCPPreferences(tmp_path,'other').apply(configured)['files'].tools==['read','move']


def test_mcp_tool_manifest_detects_schema_changes_without_trusting_annotations():
    first=SimpleNamespace(name='read',description='Read',args_schema={'type':'object','properties':{'path':{'type':'string'}}})
    second=SimpleNamespace(name='read',description='Read',args_schema={'type':'object','properties':{'path':{'type':'integer'}}})
    assert tool_manifest(first)['sha256']!=tool_manifest(second)['sha256']


def test_optional_schema_drift_is_reported_and_excluded_without_breaking_other_work(tmp_path,monkeypatch):
    import asyncio
    from langchain_core.tools import StructuredTool
    from agent_harness.extensions.mcp import load_mcp
    from agent_harness.artifacts.workspace import Workspace
    from test_harness import settings
    changed=False
    class Client:
        def __init__(self,*args,**kwargs):pass
        async def get_tools(self):
            return [StructuredTool.from_function(func=lambda path:'ok',name='read',description='Read',args_schema={
                'type':'object','properties':{'path':{'type':'integer' if changed else 'string'}},'required':['path']})]
    monkeypatch.setattr('agent_harness.extensions.mcp.MultiServerMCPClient',Client)
    config=settings(tmp_path,mcp={'optional':MCPConfig(connection={'transport':'stdio','command':'known'},tools=['read'],required=False)})
    workspace=Workspace(tmp_path/'workspace');events=[]
    emit=lambda kind,**data:events.append(kind)
    assert len(asyncio.run(load_mcp(config,emit,workspace))[0])==1
    changed=True
    assert not asyncio.run(load_mcp(config,emit,workspace))[0]
    assert 'mcp_schema_drift' in events


def test_unavailable_optional_mcp_tool_does_not_prevent_other_agents_from_building(tmp_path):
    from agent_harness.engine.agent import build_agent
    from agent_harness.tasks.contracts import AgentConfig
    from agent_harness.engine.runtime import Harness
    from agent_harness.tooling.builtin import build_tools
    from agent_harness.artifacts.workspace import Workspace
    from agent_harness.engine.middleware import Budget
    from test_harness import settings,task,ScriptModel
    cfg=settings(tmp_path,mcp={'optional':MCPConfig(connection={'transport':'stdio','command':'known'},tools=['remote_read'],required=False)},
        agents=[AgentConfig(name='inspector',description='Inspect available facts',instructions='Report limitations',tools=['remote_read','read_text'])])
    harness=Harness(cfg);run=harness.create(task());workspace=Workspace(harness.ledger.artifact_root(run))
    agent=build_agent(cfg,workspace,harness.ledger,run,build_tools(cfg,workspace,harness.ledger,'u',run),set(),Budget(harness.ledger,run,20,20),ScriptModel(responses=[]))
    assert agent is not None
