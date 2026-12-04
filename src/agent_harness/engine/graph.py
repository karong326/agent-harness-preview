"""真实的执行、验收、回修、交付状态图。

runtime 构建本图并传入官方 checkpointer；execute 嵌套调用 DeepAgents 执行器，
verify 运行确定性验证，失败时由 revise 将具体 Finding 作为下一轮输入。
仅 deliver 可以产生 succeeded；重试预算耗尽是 failed，不以模型结束发言代替成功。
图节点状态、消息和回修次数由 LangGraph 保存，可在重启后继续。
"""
from typing import Annotated
import json

from langchain_core.messages import AnyMessage, HumanMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.errors import GraphBubbleUp
from langgraph.types import interrupt
from opentelemetry import trace
from opentelemetry.trace.status import Status, StatusCode
from typing_extensions import TypedDict

from agent_harness.validation.checks import verify
from agent_harness.engine.control import check_stop
from agent_harness.delivery.integrity import output_snapshot, integrity_finding


class RunState(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]
    phase: str
    revision: int
    review: dict
    verified_artifacts: dict
    artifacts: list[dict]
    todos: list[dict]
    completion_attempts: int
    review_resume_count: int
    review_service_exhausted: bool


def build_graph(agent, task, workspace, settings, emit, saver, reviewer=None, *, ledger=None, run_id=None, tracer=None):
    tracer = tracer or trace.NoOpTracerProvider().get_tracer("agent_harness")
    def execute(state: RunState):
        emit("phase", phase="executing", revision=state.get("revision", 0))
        result = agent.invoke({"messages": state["messages"], "todos": state.get("todos", [])})
        missing = []
        for check in task.checks:
            if check.path:
                try:
                    if not workspace.path(check.path).is_file():
                        missing.append(check.path)
                except ValueError:
                    pass  # 无效路径由验证器报告；绝不放宽检查。
        attempts = state.get("completion_attempts", 0)
        if missing and attempts < getattr(settings,'max_completion_attempts',2):
            emit('execution_incomplete', missing=sorted(set(missing)), attempt=attempts + 1)
            return {"messages": [*result["messages"], HumanMessage(content=(
                '执行结束时仍有必需交付物尚未创建。请利用已取得的证据继续当前任务；不要重新开始调查，也不要就常规选择询问用户。请创建并检查以下缺失文件：' + ', '.join(sorted(set(missing)))))],
                "phase": "executing", "completion_attempts": attempts + 1,
                "todos": result.get("todos", [])}
        return {"messages": result["messages"], "phase": "reviewing", "todos": result.get("todos", [])}

    def inspect(state: RunState):
        emit("phase", phase="reviewing", revision=state.get("revision", 0))
        before = output_snapshot(task, workspace)
        result = verify(task, workspace, settings, emit, reviewer, state["messages"],
                        ledger=ledger, run_id=run_id, tracer=tracer)
        after = output_snapshot(task, workspace)
        if result.passed and before != after:
            result = result.model_copy(update={"passed": False,
                "findings": [*result.findings, integrity_finding(before, after)]})
        emit("review_result", **result.model_dump())
        return {"review": result.model_dump(), "phase": "reviewing",
                "verified_artifacts": after if result.passed else {}}

    def route(state: RunState):
        if state["review"]["passed"]:
            return "deliver"
        if any(f['check']=='rubric' and f['feedback'].startswith('reviewer error:') for f in state['review']['findings']):
            return 'review_wait'
        # 仅复核运行按设计不包含执行器或执行工具。
        # 确认存在内容问题时，必须携反馈停止，绝不修复文件。
        if agent is None:
            return 'fail'
        return "revise" if state.get("revision", 0) < settings.max_revisions else "fail"

    def review_wait(state: RunState):
        count=state.get('review_resume_count',0)
        if getattr(settings,'review_failure_policy','defer')=='defer':
            emit('review_unavailable',detail='自动重试后仍未取得有效复核结果；已有文件和任务已保留，稍后可仅重试复核，无需补充业务信息。')
            return {'phase':'failed','review_service_exhausted':True}
        if count>=getattr(settings,'max_review_resumes',2):
            emit('review_retry_exhausted',attempts=count,detail='复核服务持续无法完成检查；已有文件和检查点保留，稍后可仅重试内容复核。')
            return {'phase':'failed','review_service_exhausted':True}
        message='内容复核服务未能完成检查。已有文件已保留，任务尚未验收通过；无需补充业务信息。'
        decision = interrupt({'type':'review_retry','question':message,'retry_count':count})
        if str(decision).strip().lower() in {'停止','取消','stop','cancel'}:
            return {'phase':'failed'}
        if str(decision).strip().lower() not in {'retry','继续','继续复核'}:
            raise ValueError('重试复核须使用 retry 或 stop')
        emit('review_resume',attempt=count+1,detail='已收到你的答复，继续复核现有文件；不重复执行任务。')
        return {'phase':'reviewing','review_resume_count':count+1}

    def revise(state: RunState):
        from agent_harness.tasks.context_snapshot import repair_items
        revision = state.get("revision", 0) + 1
        feedback = '验收未通过。请修正实际产物并更新计划：\n'
        feedback += ('\n仅修复当前未通过的检查。保留已完成的工作和有效产物。检查受影响的当前文件一次，落实具体修正，再检查修改后的结果。不要重新开展来源调查、重写整个计划，或通过重复读取未变化的内容制造进展。用户最新的明确修改和已确认答复优先于历史草稿。若复核反馈与用户实际指令冲突，请说明相关证据，不要虚构新要求。\n当前未通过的观察项：\n'+json.dumps(repair_items(state['review']),ensure_ascii=False))
        emit("phase", phase="revising", revision=revision, feedback=feedback)
        return {"messages": [HumanMessage(content=feedback, name='harness_review_feedback')], "revision": revision, "phase": "revising"}

    def deliver(state: RunState):
        expected = state.get("verified_artifacts")
        actual = output_snapshot(task, workspace)
        if expected is None or expected != actual:
            finding = integrity_finding(expected or {}, actual)
            review = {**state["review"], "passed": False,
                      "findings": [*state["review"].get("findings", []), finding.model_dump()]}
            emit("review_result", **review)
            emit("phase", phase="failed", reason=finding.feedback)
            return {"phase": "failed", "review": review, "artifacts": workspace.manifest()}
        artifacts = workspace.manifest()
        emit("phase", phase="succeeded", artifacts=artifacts,
             verified_artifacts=[item for item in expected.values() if item is not None])
        return {"phase": "succeeded", "artifacts": artifacts}

    def fail(state: RunState):
        reason=('内容复核不可用；文件已保留' if state.get('review_service_exhausted') else
                '验收未通过；仅复核运行已保留文件' if agent is None else
                '验收未通过；已达到修订次数上限')
        emit("phase", phase="failed", reason=reason)
        return {"phase": "failed", "artifacts": workspace.manifest()}

    def observed(name, node):
        def wrapped(state):
            with tracer.start_as_current_span(
                f"harness.graph.{name}", record_exception=False,
                set_status_on_exception=False,
            ) as span:
                try:
                    check_stop(ledger, run_id)
                    result = node(state)
                    check_stop(ledger, run_id)
                    if isinstance(result, dict) and isinstance(result.get("phase"), str):
                        span.set_attribute("harness.phase", result["phase"])
                    return result
                except GraphBubbleUp:
                    raise
                except Exception as error:
                    span.set_attribute("error.type", type(error).__name__)
                    span.set_status(Status(StatusCode.ERROR))
                    raise
        return wrapped

    graph = StateGraph(RunState)
    for name, node in [("execute", execute), ("verify", inspect), ("revise", revise), ("review_wait",review_wait), ("deliver", deliver), ("fail", fail)]:
        graph.add_node(name, observed(name, node))
    graph.add_edge(START, "execute")
    graph.add_conditional_edges("execute", lambda state: "execute" if state['phase']=='executing' else "verify", ["execute", "verify"])
    graph.add_conditional_edges("verify", route, ["deliver", "revise", "fail", "review_wait"])
    graph.add_conditional_edges("review_wait",lambda state:"fail" if state.get("phase")=="failed" else "verify",["fail","verify"])
    graph.add_edge("revise", "execute")
    graph.add_edge("deliver", END)
    graph.add_edge("fail", END)
    return graph.compile(checkpointer=saver)
