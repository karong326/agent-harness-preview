"""加载用户显式配置的本地工具工厂。

runtime 将 ToolContext 传入 module:function，工厂返回标准 BaseTool 列表；随后
由统一权限、审批、日志与预算管理。扩展不需要改 agent/graph。配置文件属于
可信代码配置面；任务文本及上传文件不能决定导入哪个模块。
"""
from dataclasses import dataclass
from importlib import import_module

from langchain_core.tools import BaseTool

from agent_harness.tasks.contracts import Settings
from agent_harness.infrastructure.storage import Ledger
from agent_harness.artifacts.workspace import Workspace


@dataclass(frozen=True)
class ToolContext:
    workspace: Workspace
    ledger: Ledger
    run_id: str
    user_id: str
    settings: Settings | None = None


def load_plugins(settings: Settings, context: ToolContext) -> list[BaseTool]:
    result = []
    for location in settings.tool_factories:
        module, sep, name = location.partition(":")
        if not sep or not module or not name:
            raise ValueError("工具工厂必须使用module:function格式")
        tools = getattr(import_module(module), name)(context)
        if not isinstance(tools, list) or not all(isinstance(t, BaseTool) for t in tools):
            raise TypeError("工具工厂必须返回list[BaseTool]")
        result.extend(tools)
    return result
