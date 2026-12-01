"""Package boundaries, stable entries, and historical configuration compatibility."""
from pathlib import Path
import importlib
import importlib.util
import asyncio


def test_source_root_contains_only_public_entry_files():
    import agent_harness
    root=Path(agent_harness.__file__).parent
    assert {p.name for p in root.glob("*.py")}=={"__init__.py","cli.py"}
    expected={"app","engine","tasks","artifacts","validation","tooling","extensions","infrastructure"}
    assert expected <= {p.name for p in root.iterdir() if p.is_dir()}


def test_legacy_paths_resolve_to_the_same_canonical_types():
    pairs={"agent_harness.runtime":"agent_harness.engine.runtime",
           "agent_harness.contracts":"agent_harness.tasks.contracts",
           "agent_harness.verification":"agent_harness.validation.checks",
           "agent_harness.tabular":"agent_harness.artifacts.tabular"}
    for old,new in pairs.items():
        assert importlib.import_module(old) is importlib.import_module(new)


def test_old_mcp_module_entry_still_executes_with_a_frozen_config(tmp_path):
    from agent_harness.contracts import MCPConfig
    from agent_harness.mcp import load_mcp
    from agent_harness.workspace import Workspace
    from test_harness import settings
    workspace=Workspace(tmp_path/"work")
    workspace.write("note.txt","legacy entry works")
    cfg=settings(tmp_path/"state",mcp={"old":MCPConfig(connection={
        "transport":"stdio","command":"@harness-python","args":["-m","agent_harness.file_mcp"]},
        workspace_env="HARNESS_MCP_WORKSPACE",tools=["file_details"],approval=False,mutating=False)})
    tools,_=asyncio.run(load_mcp(cfg,lambda *a,**k:None,workspace))
    assert "sha256" in str(tools[0].invoke({"path":"note.txt"}))


def test_built_assets_stay_at_the_package_resource_location():
    import agent_harness
    from agent_harness.web_assets import built_web_root,web_build_ready
    assert built_web_root()==Path(agent_harness.__file__).parent/"web"/"dist"
    assert web_build_ready()
