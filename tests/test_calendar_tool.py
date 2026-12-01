from datetime import date
import pytest
from agent_harness.tooling.builtin import build_tools
from agent_harness.artifacts.workspace import Workspace
from test_harness import settings

def test_calendar_computes_weekday_and_rejects_invalid_date(tmp_path):
    tools=build_tools(settings(tmp_path),Workspace(tmp_path),None,'u','r')
    tool=next(t for t in tools if t.name=='calendar_date')
    assert tool.invoke({'iso_date':'2026-10-17'})['weekday']=='星期六'
    assert tool.invoke({'iso_date':'2026-10-18'})['weekday']=='星期日'
    assert tool.metadata['readonly']
    with pytest.raises(ValueError):tool.invoke({'iso_date':'2026-02-30'})
