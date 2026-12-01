"""编译带持久检查点的类型化会话路由工作流。

图保持精简：分类一次，进入 respond、clarify、execute 或 continue 中的一个分支，然后完成。业务效果由注入的协调器方法处理，LangGraph 在会话线程 ID 下记录节点与状态进展。Harness 运行仍使用独立的运行 ID 图和验证循环。"""
from __future__ import annotations

from typing import Literal, TypedDict

from langgraph.graph import END, START, StateGraph
from opentelemetry.trace.status import Status, StatusCode

from agent_harness.infrastructure.tracing import TraceHandle


class ConversationState(TypedDict, total=False):
    user_id: str
    conversation_id: str
    turn_id: str
    mode: Literal["auto", "chat", "task"]
    question: str
    route: Literal["respond", "clarify", "execute", "continue"]
    route_reason: str
    capability: str | None
    missing_fields: list[str]
    clarification_question: str
    task_turn_id: str | None
    context: dict
    memory_confirmation: str
    run_id: str | None
    answer: str
    status: str


def build_conversation_graph(coordinator, checkpointer):
    '绑定协调器节点并编译带检查点的条件图。'
    graph = StateGraph(ConversationState)
    tracing = getattr(coordinator.harness, 'tracing', None) or TraceHandle()

    def traced(name, node):
        async def invoke(state):
            with tracing.tracer.start_as_current_span(
                f'harness.conversation.{name}',
                record_exception=False, set_status_on_exception=False,
            ) as span:
                try:
                    result = await node(state)
                    if result.get('status'):
                        span.set_attribute('harness.status', result['status'])
                    return result
                except Exception as error:
                    span.set_attribute('error.type', type(error).__name__)
                    span.set_status(Status(StatusCode.ERROR))
                    raise
        return invoke

    for name in ('route', 'respond', 'clarify', 'execute', 'continue', 'finalize'):
        graph.add_node(name, traced(name, getattr(coordinator, f'{name}_node')))
    graph.add_edge(START, "route")
    graph.add_conditional_edges(
        "route", lambda state: state["route"],
        {name: name for name in ("respond", "clarify", "execute", "continue")},
    )
    for name in ("respond", "clarify", "execute", "continue"):
        graph.add_edge(name, "finalize")
    graph.add_edge("finalize", END)
    return graph.compile(checkpointer=checkpointer)
