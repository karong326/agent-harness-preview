"""Agent 调用边界：预算、工具权限、审批、失败反馈与日志。

agent 为主/子 Agent 各建实例，共享当前 run 的账本；before/after_model 输出公开
决策、工具选择与 usage。wrap_tool_call 在真实执行前检查精确权限和人工决策。
写工具回执已完成则复用；崩溃留下的 processing 写入暂停核对，避免悄悄重放。
日志不索取模型内部思维，记录的是实际可观察的行为、状态与公开解释。
"""
from __future__ import annotations

import json
import hashlib
import threading
import time
from datetime import datetime, timezone

from opentelemetry import trace
from opentelemetry.trace.status import Status, StatusCode

from langchain.agents.middleware import AgentMiddleware, AgentState
from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage
from langgraph.types import interrupt
from langgraph.errors import GraphBubbleUp

from agent_harness.tasks.approvals import approval_preview
from agent_harness.infrastructure.storage import Ledger
from agent_harness.tasks.context_snapshot import build_run_context_snapshot, render_run_context
from agent_harness.engine.control import check_stop
from agent_harness.tasks.workflow_policy import request_fingerprint, stagnant_requests, valid_plan, run_events


_CONTEXT_MARKER = "CANONICAL_RUN_CONTEXT"


class ToolApprovalRejected(Exception):
    '人工拒绝了某项操作；当前运行必须停止。'


def _replace_canonical_block(system_message, rendered_context: str) -> SystemMessage:
    '返回系统消息，其中仅包含一个当前权威上下文块。'
    if system_message is None:
        return SystemMessage(content=rendered_context)
    content = system_message.content
    if not isinstance(content, str):
        content = str(content)
    retained = []
    inside_context = False
    for line in content.splitlines():
        if line.strip() == _CONTEXT_MARKER:
            inside_context = not inside_context
            continue
        if not inside_context:
            retained.append(line)
    base = "\n".join(retained).rstrip()
    merged = f"{base}\n\n{rendered_context}" if base else rendered_context
    return system_message.model_copy(update={"content": merged})


class HarnessContextMiddleware(AgentMiddleware):
    '向协调执行者的每次模型请求注入账本中的权威状态。'

    def __init__(self, ledger, run_id, workspace):
        self.ledger = ledger
        self.run_id = run_id
        self.workspace = workspace

    def wrap_model_call(self, request, handler):
        snapshot = build_run_context_snapshot(self.ledger, self.run_id, self.workspace)
        system_message = _replace_canonical_block(
            request.system_message,
            render_run_context(snapshot) + '\n当前 UTC 时间：' + datetime.now(timezone.utc).isoformat()
            + '\ncurrent_request 表示现在需要完成的操作。objective 保留历史及约束；不要重复已完成的工作，也不要忽略当前请求的操作。若 current_request 为空，则使用 objective。'
            + '\n未指定年份的未来日期使用当前年份；来源发布日期仍须核实。',
        )
        return handler(request.override(system_message=system_message))


class BudgetExceededError(RuntimeError):
    """Persistent logical call limit reached; retry cannot reset the budget."""


class Budget:
    def __init__(self, ledger: Ledger, run_id, model_limit, tool_limit):
        self.lock = threading.Lock()
        # 直接 count，重启不能重置预算。
        with ledger.connect() as db:
            rows = db.execute("SELECT kind,COUNT(*) n FROM events WHERE run_id=? GROUP BY kind", (run_id,))
            counts = {r["kind"]: r["n"] for r in rows}
        self.models = counts.get("model_start", 0)
        self.tools = counts.get("tool_start", 0)
        self.model_limit, self.tool_limit = model_limit, tool_limit

    def take(self, kind):
        with self.lock:
            attr, limit = ("models", self.model_limit) if kind == "model" else ("tools", self.tool_limit)
            if getattr(self, attr) >= limit:
                raise BudgetExceededError(f"{kind} 调用预算已耗尽（{limit}）")
            setattr(self, attr, getattr(self, attr) + 1)


class AuditState(AgentState, total=False):
    delegate_tool_calls: int


class AuditMiddleware(AgentMiddleware):
    state_schema = AuditState
    def __init__(self, ledger, run_id, agent_name, budget, allowed, approvals=(), mutating=(), *, tracer=None,
                 tool_kinds=None, read_tool_limit=24, require_plan=False, delegate_names=None):
        self.ledger, self.run_id, self.agent_name = ledger, run_id, agent_name
        self.budget = budget
        self.allowed, self.approvals, self.mutating = set(allowed), set(approvals), set(mutating)
        self.failures = {}
        self.tracer = tracer or trace.NoOpTracerProvider().get_tracer("agent_harness")
        self.tool_kinds = tool_kinds or {}
        self.read_tool_limit = read_tool_limit
        self.require_plan = require_plan
        self.delegate_names = delegate_names

    def is_readonly_delegate(self):
        return (self.agent_name != 'coordinator'
            and not self.allowed.intersection(self.mutating)
            and not self.allowed.intersection({'ask_user','execute_command','task'}))

    def wrap_model_call(self, request, handler):
        with self.tracer.start_as_current_span(
            "agent.model", attributes={"agent.name": self.agent_name},
            record_exception=False, set_status_on_exception=False,
        ) as span:
            try:
                def tool_name(spec):
                    return (spec.get('name') or (spec.get('function') or {}).get('name')) if isinstance(spec,dict) else getattr(spec,'name',None)
                authorized=[spec for spec in request.tools if tool_name(spec) in self.allowed]
                system=request.system_message or SystemMessage(content='')
                request=request.override(tools=authorized,system_message=system.model_copy(update={
                    'content':str(system.content)+'\n本次请求附带的工具构成完整且权威的操作集合。框架或技能指令提及其他工具，并不代表它们可用。创建或整体替换文本文件使用 write_text；少量文字修改使用 replace_text 精确替换唯一原文，避免重写整份长报告；输出原生文档使用 write_document 或 write_spreadsheet，但仅可使用本次附带的工具。绝不能调用不可用的 write_file/edit_file。缺少别名不代表缺少能力：请使用已附带且获授权的等效工具。'}))
                if self.agent_name=='coordinator' and self.require_plan:
                    plan,execution_id=self._current_plan()
                    if not valid_plan(plan,execution_id):
                        planner=[spec for spec in authorized if tool_name(spec)=='write_todos']
                        if not planner:raise ValueError('必需的计划工具不可用')
                        system=request.system_message or SystemMessage(content='')
                        model_settings=dict(request.model_settings or {})
                        extra=getattr(request.model,'extra_body',None) or {}
                        if 'enable_thinking' in extra:
                            model_settings['extra_body']={**extra,**model_settings.get('extra_body',{}),'enable_thinking':False}
                        request=request.override(tools=planner,tool_choice={'type':'function','function':{'name':'write_todos'}},model_settings=model_settings,
                            system_message=system.model_copy(update={'content':str(system.content)+'\n现在使用 write_todos 发布简短的当前工作计划。根据冻结任务写出用户能核对的目标、步骤、预期产物和验收方式。这一步仅作准备；不要执行工作或询问常规配置问题。发布计划后，所有已授权工具均可使用。在用户要求的依赖节点安排必要的人工决策。'}))
                # 否则协调执行者可能反复查询或委派同类只读调查，
                # 耗尽整次运行的预算。
                # 保留不同读取工具的可用性，但同一工具反复使用后
                # 要求给出简明证据摘要。修改类和审批类工具
                # 绝不会被此防护隐藏。
                repeated = self._stagnant_reads()
                if repeated:
                    system = request.system_message or SystemMessage(content='')
                    request = request.override(system_message=system.model_copy(update={
                        'content': str(system.content) + '\n相同请求反复返回未变化的证据，已达到次数上限。请汇总已核实的证据和剩余不确定性。仍可执行确有必要的不同查询；不要重复未变化的请求，也不要再次委派该请求。'}))
                # 只读受委派执行者应向协调执行者返回证据，避免
                # 用越来越零碎的查询耗尽整次运行的预算。
                if self.is_readonly_delegate():
                    messages = request.messages
                    last_user = max((i for i, message in enumerate(messages)
                                     if isinstance(message, HumanMessage)), default=-1)
                    retained = sum(isinstance(message, ToolMessage) for message in messages[last_user + 1:])
                    reads = max(retained,(request.state or {}).get('delegate_tool_calls',0))
                    if reads >= self.read_tool_limit:
                        system = request.system_message or SystemMessage(content='')
                        request = request.override(tools=[], system_message=system.model_copy(update={
                            'content': str(system.content) + '\n已达到只读调查次数上限。请汇总已核实的发现和已取得的证据，说明剩余不确定性，并返回协调执行者。不要声称尚未执行的检查已通过。'}))
                        self.emit('delegate_summary_required', reads=reads)
                return handler(request)
            except GraphBubbleUp:
                raise
            except Exception as error:
                span.set_attribute("error.type", type(error).__name__)
                span.set_status(Status(StatusCode.ERROR))
                raise

    def emit(self, kind, **data):
        return self.ledger.emit(self.run_id, kind, agent=self.agent_name, **data)

    def before_model(self, state, runtime):
        check_stop(self.ledger, self.run_id)
        self.emit("agent_model_request", messages=len(state["messages"]), todos=state.get("todos", []))

    def after_model(self, state, runtime):
        message = state["messages"][-1]
        self.emit("model_end", content=message.content,
                  tool_calls=getattr(message, "tool_calls", []),
                  usage=getattr(message, "usage_metadata", None), todos=state.get("todos", []))
        if ((getattr(message, 'response_metadata', None) or {}).get('finish_reason') == 'length'
                and not getattr(message, 'tool_calls', [])):
            from agent_harness.validation.diagnostics import ModelOutputLimitError
            raise ModelOutputLimitError('模型单次输出被截断，未生成完整操作')
        return {'delegate_tool_calls': state.get('delegate_tool_calls',0) + len(getattr(message,'tool_calls',[]))}

    def wrap_tool_call(self, request, handler):
        call = request.tool_call
        name = call["name"]
        with self.tracer.start_as_current_span(
            "agent.tool", attributes={"agent.name": self.agent_name,
                                      "tool.name": name, "tool.call_id": call["id"],
                                      "tool.kind": self.tool_kinds.get(name, "builtin")},
            record_exception=False, set_status_on_exception=False,
        ) as span:
            try:
                result = self._wrap_tool_call(request, handler)
                outcome = "denied" if name not in self.allowed else (
                    "error" if isinstance(result, ToolMessage) and result.status == "error" else "completed"
                )
                span.set_attribute("harness.tool_outcome", outcome)
                return result
            except GraphBubbleUp:
                span.set_attribute("harness.tool_outcome", "waiting")
                raise
            except Exception as error:
                span.set_attribute("error.type", type(error).__name__)
                span.set_status(Status(StatusCode.ERROR))
                raise

    def _stagnant_reads(self):
        return {key:name for key,name in stagnant_requests(run_events(self.ledger,self.run_id),agent=self.agent_name,file_threshold=2).items()
                if name not in self.mutating and name not in self.approvals
                and name not in {'ask_user','write_todos','compact_conversation','publish_work','publish_result'}}

    def _current_plan(self):
        executions=[e for e in self.ledger.context_events(self.run_id) if e['type']=='phase' and e['data'].get('phase')=='executing']
        revision=executions[-1]['data'].get('revision',0) if executions else 0
        execution_id=min((e['id'] for e in executions if e['data'].get('revision',0)==revision),default=0)
        return self.ledger.latest_event_of_kind(self.run_id,'plan_update'),execution_id

    def _wrap_tool_call(self, request, handler):
        check_stop(self.ledger, self.run_id)
        call = request.tool_call
        name, call_id = call["name"], call["id"]
        key = self.agent_name + ":" + call_id
        plan,execution_id=self._current_plan()
        if name=='task' and self.delegate_names is not None and call['args'].get('subagent_type') not in self.delegate_names:
            self.emit('tool_denied',tool=name,reason='undeclared_delegate')
            return ToolMessage(content='只能委派给当前配置中已授权的专项执行者，不能使用隐式通用执行者。',tool_call_id=call_id,name=name,status='error')
        skill_path=str(call['args'].get('file_path') or call['args'].get('path') or '').replace('\\','/')
        context_read=name in {'list_skills','skill_versions','mcp_status','mcp_config_versions'} or (name=='read_file' and skill_path.lstrip('/').startswith('skills/') and '..' not in skill_path.split('/'))
        if (self.agent_name == 'coordinator' and self.require_plan and not context_read and name not in {'write_todos','ask_user','compact_conversation'}
                and not valid_plan(plan,execution_id)):
            self.emit('plan_required', attempted_tool=name)
            return ToolMessage(content='这是多步骤工作。请先发布简明、面向用户的工作计划，再开始查询或修改；发布计划后继续当前任务，不要向用户追问。',
                               tool_call_id=call_id, name=name, status='error')
        if request_fingerprint(name,call['args']) in self._stagnant_reads():
            self.emit('repeated_read_limit',tool=name,call_id=call_id)
            return ToolMessage(content='相同请求已多次返回相同证据。本次未重复执行；请汇总已有结果，改用确有必要的不同查询，或说明尚未解决的限制。',tool_call_id=call_id,name=name,status='error')
        if name not in self.allowed:
            self.emit("tool_denied", call_id=call_id, tool=name)
            return ToolMessage(content=f"工具 {name} 未获授权供此执行者使用。",
                               tool_call_id=call_id, name=name, status="error")
        if name=='write_spreadsheet' and 'path' not in call['args']:
            # 仅绑定无歧义的已冻结交付物，绝不根据模型文字
            # 推断文件名。下方权限与文件保留检查
            # 仍须针对实际生效的参数执行。
            task=self.ledger.run(self.run_id)['task']
            scope=(task.get('work_contract') or {}).get('files',{})
            targets={check['path'] for check in task.get('checks',[])
                     if isinstance(check.get('path'),str) and check['path'].lower().endswith('.xlsx')
                     and (not scope or scope.get(check['path'],{}).get('mode') in {'create','modify'})}
            if len(targets)==1:
                path=next(iter(targets))
                call={**call,'args':{**call['args'],'path':path}}
                request=request.override(tool_call=call)
                self.emit('tool_argument_bound',call_id=call_id,tool=name,path=path,
                          reason='unique_frozen_workbook_target')
        # 深度执行者的文件系统工具可能绕过 Workspace.write_bytes。
        # 调用其后端及发起审批前，须执行相同的已冻结范围约束。
        if name in {'write_file','replace_text','edit_file','delete_file','write_text','write_document','write_spreadsheet',
                    'move_file','archive_file','archive_files','restore_file','execute_command','execute'}:
            from agent_harness.artifacts.workspace import Workspace
            from agent_harness.tasks.work_contract import policy_path
            area=Workspace(self.ledger.artifact_root(self.run_id))
            try:
                for field in ('path','file_path','source','destination'):
                    if isinstance(call['args'].get(field),str):area.assert_mutable(call['args'][field])
                policy=policy_path(area)
                if name in {'execute_command','execute'} and policy.exists() and json.loads(policy.read_text(encoding='utf-8')).get('preserved'):
                    raise PermissionError('本轮存在须保持不变的文件，通用命令不能保证修改范围，请使用受控文件工具。')
            except PermissionError as error:
                self.emit('tool_denied',call_id=call_id,tool=name,reason='artifact_preservation')
                return ToolMessage(content=str(error),tool_call_id=call_id,name=name,status='error')
        batch_manifest=None
        if name=='archive_files':
            from agent_harness.tooling.file_server import archive_manifest
            from agent_harness.artifacts.workspace import Workspace
            frozen=self.ledger.latest_event_of_kind(self.run_id,'archive_batch_frozen',call_key=key)
            previous=self.ledger.call(self.run_id,key)
            if previous and previous['status']=='completed':
                self.emit('tool_replayed',call_id=call_id,tool=name)
                return ToolMessage.model_validate(json.loads(previous['result']))
            try:
                batch_manifest=(frozen['data']['files'] if previous and frozen else
                    archive_manifest(Workspace(self.ledger.artifact_root(self.run_id)),call['args'].get('paths')))
                if frozen and frozen['data']['files']!=batch_manifest:
                    raise ValueError('审批展示后文件内容或目标发生变化')
            except (OSError,ValueError,PermissionError) as error:
                self.emit('tool_denied',call_id=call_id,tool=name,
                          reason='archive_batch_changed' if frozen else 'invalid_archive_batch')
                return ToolMessage(content='本批归档未执行：'+str(error)+'。请核对当前文件后重新列明本批目标。',
                                   tool_call_id=call_id,name=name,status='error')
            if not frozen:
                self.emit('archive_batch_frozen',call_id=call_id,call_key=key,files=batch_manifest)
        if self.is_readonly_delegate():
            state = getattr(request,'state',None) or {}
            pending = next((getattr(message,'tool_calls',[]) for message in reversed(state.get('messages',[]))
                            if getattr(message,'tool_calls',None)),[])
            ordinal = next((index+1 for index,item in enumerate(pending) if item['id']==call_id),None)
            if ordinal is not None and state.get('delegate_tool_calls',0)-len(pending)+ordinal > self.read_tool_limit:
                self.emit('delegate_summary_required',reads=state.get('delegate_tool_calls',0))
                return ToolMessage(content='已用尽只读调查额度。请向协调执行者返回已核实的发现，并明确说明剩余缺口；不要重复查询。',
                    tool_call_id=call_id,name=name,status='error')
        if name in self.approvals:
            preview_args=dict(call['args'])
            if batch_manifest is not None:
                preview_args['manifest']=batch_manifest
            if name=='activate_skill':
                from pathlib import Path
                import re
                candidate=preview_args.get('candidate_id','')
                if isinstance(candidate,str) and re.fullmatch(r'[0-9a-f]{64}',candidate):
                    root=Path(self.ledger.artifact_root(self.run_id))/'.harness'/'skill-candidates'/candidate
                    files=list(root.glob('*/SKILL.md'))
                    if len(files)==1:
                        from agent_harness.extensions.skills import inspect_skill
                        info=inspect_skill(files[0].parent)
                        preview_args.update(skill_name=info['name'],description=info['description'])
                        source=files[0].parent/'SOURCE.json'
                        if source.exists():
                            data=json.loads(source.read_text(encoding='utf-8'));preview_args['source']=str(data.get('repository',''))+' @ '+str(data.get('revision',''))[:12]
            decision = interrupt({"type": "tool_approval", "agent": self.agent_name,
                                  "tool": name, "args": call["args"], "call_id": call_id,
                                  "approval_preview": approval_preview(name, preview_args)})
            if decision != "approve":
                self.emit("tool_rejected", call_id=call_id, tool=name)
                raise ToolApprovalRejected("你已拒绝该操作，本轮任务未执行。")
        check_stop(self.ledger, self.run_id)
        if name in self.mutating:
            receipt = self.ledger.call(self.run_id, key)
            if receipt and receipt["status"] == "completed":
                self.emit("tool_replayed", call_id=call_id, tool=name)
                return ToolMessage.model_validate(json.loads(receipt["result"]))
            if receipt:
                decision = interrupt({"type": "uncertain_execution", "tool": name,
                                      "call_id": call_id,
                                      "message": "请检查工作区或外部状态；使用 'retry' 恢复以授权重复执行，或使用 'skip' 跳过。"})
                if decision != "retry":
                    return ToolMessage(content='已跳过结果不确定的上次执行；继续前请检查证据。',
                                       tool_call_id=call_id, name=name, status="error")
        if batch_manifest is not None:
            try:
                if archive_manifest(Workspace(self.ledger.artifact_root(self.run_id)),call['args'].get('paths'))!=batch_manifest:
                    raise ValueError('文件内容或目标已变化')
            except (OSError,ValueError,PermissionError) as error:
                self.emit('tool_denied',call_id=call_id,tool=name,reason='archive_batch_changed')
                return ToolMessage(content='未继续本批归档：'+str(error)+'。请先核对已有归档记录，再仅对未处理文件重新提交批次。',
                                   tool_call_id=call_id,name=name,status='error')
        signature = name + hashlib.sha256(json.dumps(call["args"], sort_keys=True).encode()).hexdigest()
        if self.failures.get(signature, 0) >= 3:
            self.emit("tool_circuit_open", call_id=call_id, tool=name)
            return ToolMessage(content='工具连续失败三次，已触发熔断；请选择其他方法。',
                               tool_call_id=call_id, name=name, status="error")
        self.budget.take("tool")
        from agent_harness.tasks.public_work import current_steps
        self.emit("tool_start", call_id=call_id, tool=name, args=call["args"],steps=current_steps(self.ledger,self.run_id))
        if name in self.mutating:
            self.ledger.receipt(self.run_id, key, "processing")
        started = time.monotonic()
        try:
            path=str(call['args'].get('file_path',''))
            if (name=='read_file' and 'read_document' in self.allowed
                    and not path.lstrip('/').startswith('skills/')
                    and path.lower().endswith(('.docx','.xlsx','.pdf'))):
                from agent_harness.artifacts.workspace import Workspace
                from agent_harness.artifacts.document_tools import read_document
                loaded=read_document(Workspace(self.ledger.artifact_root(self.run_id)),path.lstrip('/'))
                lines=loaded['text'].splitlines()
                offset=max(0,int(call['args'].get('offset',0)))
                limit=max(1,min(2000,int(call['args'].get('limit',2000))))
                loaded['text']='\n'.join(lines[offset:offset+limit])[:24000]
                loaded['truncated']=offset>0 or offset+limit<len(lines) or len(loaded['text'])<len('\n'.join(lines[offset:offset+limit]))
                self.emit('tool_adapter',tool=name,effective_tool='read_document',path=path)
                result=ToolMessage(content=json.dumps(loaded,ensure_ascii=False),tool_call_id=call_id,name=name)
            else:
                result = handler(request)
        except GraphBubbleUp:
            # interrupt 属于图控制流（也继承 Exception），必须原样交回 checkpointer。
            raise
        except Exception as error:
            result = ToolMessage(content=f"{type(error).__name__}: {error}",
                                 tool_call_id=call_id, name=name, status="error")
        if isinstance(result, ToolMessage) and isinstance(result.content, str):
            try:
                data = json.loads(result.content)
                if isinstance(data, dict) and (data.get("error") or data.get("exit_code", 0) != 0):
                    result = result.model_copy(update={"status": "error"})
            except (ValueError, TypeError):
                pass
        update = getattr(result, "update", None)
        if name == "write_todos" and isinstance(update, dict):
            self.emit("plan_update", todos=update.get("todos", []))
        failed = isinstance(result, ToolMessage) and result.status == "error"
        self.failures[signature] = self.failures.get(signature, 0) + 1 if failed else 0
        if name in self.mutating and isinstance(result, ToolMessage):
            self.ledger.receipt(self.run_id, key, "completed", result.model_dump(mode="json"))
        self.emit("tool_end", call_id=call_id, tool=name, failed=failed,
                  mutating=name in self.mutating,
                  seconds=round(time.monotonic() - started, 3),
                  result=result.model_dump(mode="json") if isinstance(result, ToolMessage) else str(result))
        check_stop(self.ledger, self.run_id)
        return result
