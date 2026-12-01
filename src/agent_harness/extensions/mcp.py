"""连接可配置 MCP 服务并精确筛选授权工具。

runtime 在装配前 await load_mcp，失败最多三次指数退避；required 服务失败即终止。
返回工具对象和必须审批的名字供 agent middleware 使用；禁止子串权限匹配。
本模块只接受配置中的连接信息，不内置外部服务或业务地址。
"""
import asyncio
import os
import sys

from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_core.tools import StructuredTool

from agent_harness.tasks.contracts import Settings
from agent_harness.infrastructure.logger import setup_logger
from agent_harness.infrastructure.storage import redact

logger = setup_logger(__name__)


class MCPCompatibilityError(ValueError):
    pass


async def load_mcp(settings: Settings, emit, workspace=None):
    loaded, approvals = {}, set()
    for name, spec in settings.mcp.items():
        for attempt in range(3):
            try:
                connection=dict(spec.connection)
                if spec.workspace_env:
                    if workspace is None or connection.get('transport')!='stdio':
                        raise ValueError('工作区限定的MCP需要任务工作区及stdio传输')
                    connection['env']={**connection.get('env',{}),spec.workspace_env:str(workspace.root)}
                if connection.get('command')=='@harness-python':
                    connection['command']=sys.executable
                    connection['env']={**connection.get('env',{}),'PYTHONPATH':os.pathsep.join(sys.path)}
                client = MultiServerMCPClient({name: connection})
                tools = await client.get_tools()
                by_name = {t.name: t for t in tools}
                missing = set(spec.tools) - by_name.keys()
                if missing:
                    raise ValueError(f"MCP {name} 缺少精确匹配的工具名：{sorted(missing)}")
                from agent_harness.extensions.mcp_management import tool_manifest
                manifests=[tool_manifest(by_name[selected]) for selected in spec.tools]
                if workspace:
                    import json
                    catalog=f'.harness/mcp-catalog/{name}.json'
                    path=workspace.path(catalog)
                    if path.exists() and json.loads(path.read_text(encoding='utf-8'))!=manifests:
                        emit('mcp_schema_drift',server=name,detail='工具结构发生变化；当前任务未自动采用新的结构或权限。')
                        raise MCPCompatibilityError(f'MCP {name} 工具结构在冻结任务内发生变化')
                    workspace.write(catalog,json.dumps(manifests,sort_keys=True,ensure_ascii=False))
                for selected in spec.tools:
                    if selected in loaded:
                        raise ValueError(f"MCP工具名重复：{selected}")
                    raw = by_name[selected]
                    error_handler=raw.handle_tool_error
                    # 内层仅以参数字典调用，没有外层 call_id；若在内层吞掉 ToolException，
                    # 返回内容将丢失 status=error。让最外层工具保留同一个错误处理器与真实 call_id。
                    raw=raw.model_copy(update={'handle_tool_error':False})
                    # 当前 runtime 在专用同步工作线程执行图，MCP adapter 则是异步工具。
                    # 每次调用创建自己的事件循环，绝不向异步工具调用未实现的 invoke。
                    def invoke(_raw=raw, **kwargs):
                        return asyncio.run(_raw.ainvoke(kwargs))
                    loaded[selected] = StructuredTool.from_function(
                        func=invoke, name=raw.name, description=raw.description,
                        args_schema=raw.args_schema, handle_tool_error=error_handler)
                if spec.approval:
                    approvals.update(spec.tools)
                emit("mcp_ready", server=name, tools=spec.tools,manifest=manifests)
                logger.info("MCP 服务已就绪：server=%s，tools=%s", name, ",".join(spec.tools))
                break
            except MCPCompatibilityError:
                if spec.required:raise
                emit('mcp_unavailable',server=name,detail='可选工具服务发生结构变化，本次未加载；其他工作可继续。')
                break
            except ValueError:
                raise
            except Exception as error:
                emit("mcp_error", server=name, attempt=attempt + 1, error=str(error))
                logger.warning("MCP 连接失败：server=%s，attempt=%d，%s", name, attempt + 1, redact(str(error)))
                if attempt == 2:
                    if spec.required:
                        raise
                else:
                    await asyncio.sleep(2 ** attempt)
    return list(loaded.values()), approvals
