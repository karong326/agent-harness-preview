"""按账号对MCP工具选择进行版本管理；连接权限保持由部署配置决定。"""
import asyncio
import hashlib
import json
import re
from pathlib import Path
from filelock import FileLock
from agent_harness.artifacts.workspace import Workspace


def tool_manifest(tool):
    schema=tool.args_schema
    if hasattr(schema,'model_json_schema'):schema=schema.model_json_schema()
    data={'name':tool.name,'description':tool.description,'schema':schema or {}}
    return {'name':tool.name,'sha256':hashlib.sha256(json.dumps(data,sort_keys=True,default=str).encode()).hexdigest()}


class MCPPreferences:
    def __init__(self,data_dir,user_id):
        identity=hashlib.sha256(str(user_id).encode()).hexdigest()
        self.store=Workspace(Path(data_dir)/'user-mcp'/identity)
        self.lock=FileLock(str(self.store.root/'.config.lock'),timeout=15)
    def _current(self):
        path=self.store.path('current.json')
        return json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    def apply(self,configured):
        result=dict(configured)
        with self.lock:current=self._current()
        for name,tools in current.items():
            if name not in configured or not set(tools).issubset(configured[name].tools):raise ValueError('MCP偏好超出部署配置的权限')
            if tools:result[name]=configured[name].model_copy(update={'tools':tools})
            else:result.pop(name,None)
        return result
    def set_tools(self,configured,server,tools):
        if server not in configured or len(tools)!=len(set(tools)) or not set(tools).issubset(configured[server].tools):
            raise ValueError('MCP选择只能减少或恢复部署中已配置的工具')
        with self.lock:
            current=self._current()
            previous=json.dumps(current,sort_keys=True,ensure_ascii=False)
            self.store.write('versions/'+hashlib.sha256(previous.encode()).hexdigest()+'.json',previous)
            current[server]=tools
            data=json.dumps(current,sort_keys=True,ensure_ascii=False);version=hashlib.sha256(data.encode()).hexdigest()
            self.store.write(f'versions/{version}.json',data);self.store.write('current.json',data)
        return {'server':server,'tools':tools,'version':version,'effective':'仅对后续任务生效'}
    def rollback(self,version,configured=None):
        if not re.fullmatch(r'[0-9a-f]{64}',version):raise ValueError('MCP版本无效')
        with self.lock:
            data=self.store.path(f'versions/{version}.json').read_bytes()
            if hashlib.sha256(data).hexdigest()!=version:raise ValueError('MCP版本内容发生变化')
            restored=json.loads(data)
            if configured is not None and any(name not in configured or not set(tools).issubset(configured[name].tools) for name,tools in restored.items()):
                raise ValueError('归档的MCP选择超出当前部署权限')
            self.store.write_bytes('current.json',data)
        return {'version':version,'restored':True,'effective':'仅对后续任务生效'}
    def versions(self):
        with self.lock:
            return [{'version':path.stem,'tools':json.loads(path.read_text(encoding='utf-8'))} for path in sorted(self.store.root.glob('versions/*.json'))]


def mcp_management_tools(settings,workspace,ledger,user_id,run_id):
    from langchain_core.tools import tool
    configured=settings.mcp
    # 可选工具的最大范围由可信基础配置定义，而非任务中收窄后的快照。
    source=ledger.run(run_id)['config'].get('mcp_authority')
    if source:
        from agent_harness.tasks.contracts import MCPConfig
        configured={name:MCPConfig.model_validate(value) for name,value in source.items()}
    preferences=MCPPreferences(settings.data_dir,user_id)
    @tool
    def mcp_status()->dict:
        """查看本任务的MCP工具权限及账号后续任务配置；不暴露凭据或连接命令。"""
        return {'current_run':{name:{'tools':spec.tools,'approval':spec.approval,'mutating':spec.mutating,'required':spec.required} for name,spec in settings.mcp.items()},
                'future_tools':{name:spec.tools for name,spec in preferences.apply(configured).items()}}
    @tool
    def refresh_mcp()->dict:
        """重新连接并检查已配置的MCP服务，继续执行精确工具白名单和结构快照限制；不安装程序，不扩大权限。"""
        from agent_harness.extensions.mcp import load_mcp
        tools,_=asyncio.run(load_mcp(settings,lambda kind,**data:ledger.emit(run_id,kind,**data),workspace))
        return {'tools':[tool_manifest(item) for item in tools],'scope':'仅限已配置服务；不增加权限'}
    @tool
    def set_mcp_tools(server:str,tools:list[str])->dict:
        """为本账号后续任务选择或停用已配置的MCP工具；需要审批，不得修改传输方式、凭据或审批要求。"""
        result=preferences.set_tools(configured,server,tools);ledger.emit(run_id,'mcp_management',action='configure',**result);return result
    @tool
    def rollback_mcp_config(version:str)->dict:
        """恢复本账号以前的MCP工具选择；需要审批，当前任务的工具快照保持不变。"""
        result=preferences.rollback(version,configured);ledger.emit(run_id,'mcp_management',action='rollback',**result);return result
    @tool
    def mcp_config_versions()->list[dict]:
        """列出本账号已保存的MCP工具选择及最初默认选择，供显式回滚。"""
        return preferences.versions()
    mcp_status.metadata={'readonly':True};refresh_mcp.metadata={'readonly':True}
    set_mcp_tools.metadata={'mutating':True};rollback_mcp_config.metadata={'mutating':True}
    mcp_config_versions.metadata={'readonly':True}
    return [mcp_status,refresh_mcp,set_mcp_tools,rollback_mcp_config,mcp_config_versions]
