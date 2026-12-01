"""验证模型辅助的任务受理路由，并执行确定性安全约束。

RouteClassifier 接收注入的决策提供方，以 RouteDecision 验证输出，再应用代码层面的模式、能力与继续执行规则。模型可以建议路由，但不能绕过规则或虚构能力；会话服务随后持久化受限的决策字段。"""
from __future__ import annotations

import inspect
import re
from collections.abc import Callable, Collection

from agent_harness.conversations.contracts import (
    ActiveRun,
    ConversationContext,
    RouteDecision,
    RouteMode,
)


def explicit_clarification(message: str) -> RouteDecision | None:
    """Honor a direct request to ask the user and wait before execution."""
    ask = re.search(
        r'(?:^|[\n。！？；，;,!?])\s*'
        r'(?:必须先|务必先|请先|先)(?:向我(?:询问|确认)|询问我|问我|跟我确认)'
        r'(?P<subject>[^。！？；;，,\n]{0,60}?)(?=并(?:且)?(?:请)?等|[。！？；;，,\n]|$)',
        message,
    )
    if ask is None:
        return None
    wait = re.search(r'等待(?:我的|我)(?:答复|回答|回复|确认)|等(?:到)?我(?:答复|回答|回复|确认)',
                     message[ask.end():])
    if wait is None:
        return None
    subject = ask.group('subject').strip()
    question = f'执行前，请确认{subject}。' if subject else '执行前，请补充你希望先确认的关键条件。'
    return RouteDecision(route='clarify', reason='用户明确要求先询问并等待答复',
                         clarification_question=question)


class RouteClassifier:
    def __init__(self, decision_provider: Callable[[dict[str, object]], object]):
        self.decision_provider = decision_provider

    async def classify(
        self,
        *,
        message: str,
        mode: RouteMode,
        context: ConversationContext | None,
        available_capabilities: Collection[str],
        active_run: ActiveRun | None,
    ) -> RouteDecision:
        payload = {
            "message": message,
            "mode": mode,
            "context": context.model_dump(mode="json") if context else None,
            "available_capabilities": sorted(available_capabilities),
            "active_run": active_run.model_dump(mode="json") if active_run else None,
        }
        raw = self.decision_provider(payload)
        if inspect.isawaitable(raw):
            raw = await raw
        if isinstance(raw, (list, tuple)) and len(raw) == 1:
            raw = raw[0]
        decision = raw if isinstance(raw, RouteDecision) else RouteDecision.model_validate(raw)
        anchors = list(context.recent_turns) if context else []
        if context and context.current_work:
            anchors.append(context.current_work)
        eligible = {str(turn.id) for turn in anchors if turn.run_id or turn.task_requirements}
        if decision.task_turn_id and (decision.route not in {'respond','clarify','execute'} or decision.task_turn_id not in eligible):
            decision = decision.model_copy(update={'task_turn_id':None})
        explicit_reference = re.search(r'(?:关于|针对)(?:这|那)(?:项|个|次)|刚才(?:这项|的任务|的工作)',message)
        if (not decision.task_turn_id and decision.route in {'respond','clarify'}
                and explicit_reference and context and context.current_work):
            decision = decision.model_copy(update={'task_turn_id':str(context.current_work.id)})
        # 对已有工作的明确文件操作不能只生成一段“已经处理”的聊天。
        # 仅识别直接请求，解释、否定及引用不提升为执行；文件范围和审批仍在执行层检查。
        file_operation = any(re.fullmatch(
            r'(?:请|帮我|麻烦)?\s*(?:把[^。！？!?；;]{0,60}(?:文件|草稿|旧稿|文档)[^。！？!?；;]{0,30}'
            r'|(?:前面|之前)(?:导出|生成)?的[^。！？!?；;]{0,30}(?:文件|草稿|旧稿|文档)(?:能|可以)?)'
            r'(?:归档|移动|重命名)[^。！？!?；;]{0,40}', clause.strip())
            for clause in re.split(r'[。！？!?；;，,]', message)
            if not re.search(r'不要|别|不能|不许|为什么|怎么|如何|什么意思|是否已经|有没有',clause))
        if (mode != 'chat' and decision.route == 'respond' and file_operation
                and context and context.current_work and 'generic_artifact' in available_capabilities):
            decision = decision.model_copy(update={'route':'execute','capability':'generic_artifact',
                'task_turn_id':str(context.current_work.id),'reason':'按请求处理已有任务文件，完成状态以实际操作回执为准'})
        chat_delivery=re.search(r'在这里.{0,8}(?:看|回复).{0,4}就行|直接回复|不用生成文件',message)
        positive_request=re.sub(r'(?:不用|不要|别)(?:再)?(?:生成|创建|导出|保存)文件','',message)
        file_request=re.search(r'归档|移动|重命名|(?:生成|创建|做|导出|保存|写入|修改).{0,20}(?:Word|Excel|PDF|文件|文档|\.md|\.xlsx)',positive_request,re.I)
        if mode=='auto' and decision.route=='execute' and chat_delivery and not file_request:
            decision=decision.model_copy(update={'route':'respond','capability':None,
                'reason':'用户明确要求直接在会话中展示内容，未要求文件或工作区操作'})
        if mode == "chat" and decision.route in {"execute", "continue"}:
            return RouteDecision(route="respond", reason="聊天模式禁止启动或继续执行任务")
        if mode == "task" and decision.route == "respond":
            return RouteDecision(
                route="clarify", reason="任务模式需要可执行能力或补充信息",
                missing_fields=["capability"],
            )
        if decision.route == "execute" and decision.capability not in available_capabilities:
            return RouteDecision(
                route="clarify", reason="请求的执行能力不可用",
                missing_fields=["capability"],
            )
        nonterminal = {"created", "queued", "running", "waiting"}
        if decision.route == "continue" and (
            active_run is None or active_run.status not in nonterminal
        ):
            return RouteDecision(
                route="clarify", reason="当前会话没有可继续的未完成任务",
                missing_fields=["active_run"],
            )
        return decision
