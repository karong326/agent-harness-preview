"""构建有界、按所属用户过滤的模型上下文，并推进滚动摘要。

构建器仅向仓储请求已认证会话、有效用户记忆、一个活跃运行以及最多八个展示轮次。除非明确选择稳定 ID，否则不包含证据载荷。每批完整的未摘要轮次都会生成摘要，再在仓储中原子更新摘要文本与游标，最后返回上下文快照。"""
from __future__ import annotations

import inspect
import json
from collections.abc import Callable, Collection, Sequence

from agent_harness.conversations.contracts import (
    ActiveRun,
    ConversationContext,
    DisplayTurn,
    MemoryView,
)


def human_inputs(turn) -> list[dict]:
    '提供给模型的有限视图；完整原始答复仍被持久保存。'
    summary = getattr(turn, 'execution_summary', None) or {}
    answers = [*summary.get('_clarification_answers', []), *summary.get('_human_inputs', [])]
    return [{'question':str(item.get('question', ''))[:500],
             'answer':str(item.get('answer', ''))[:500],
             'truncated':len(str(item.get('question', ''))) > 500 or len(str(item.get('answer', ''))) > 500}
            for item in answers[-20:] if isinstance(item, dict)]


def _default_summary(turns: Sequence[object]) -> str:
    lines = []
    for turn in turns:
        requirements=(getattr(turn,'execution_summary',None) or {}).get('task_requirements')
        constraints='\n任务要求：'+json.dumps(requirements,ensure_ascii=False) if requirements else ''
        supplied = json.dumps(human_inputs(turn), ensure_ascii=False)
        lines.append(f"用户：{turn.question}{constraints}\n人工补充：{supplied}\n助手：{turn.answer or ''}")
    return "\n".join(lines)[:3000]


class ConversationContextBuilder:
    def __init__(
        self,
        repository,
        *,
        summarizer: Callable[[Sequence[object]], object] | None = None,
        recent_limit: int = 8,
        summary_batch: int = 8,
        summary_max_chars: int = 6000,
    ):
        self.repository = repository
        self.summarizer = summarizer or _default_summary
        self.recent_limit = min(max(recent_limit, 1), 8)
        self.summary_batch = max(summary_batch, 1)
        self.summary_max_chars = max(summary_max_chars, 500)

    async def build(
        self,
        user_id,
        conversation_id,
        message: str,
        *,
        selected_evidence_ids: Collection[str] = (),
    ) -> ConversationContext:
        del message  # 当前消息文本会单独传给分类器或模型。
        conversation = await self.repository.get_owned_conversation(user_id, conversation_id)
        if conversation is None:
            raise KeyError('会话不存在')
        candidates = await self.repository.unsummarized_completed_turns(
            user_id, conversation_id, limit=self.summary_batch
        )
        if len(candidates) == self.summary_batch:
            addition = self.summarizer(candidates)
            if inspect.isawaitable(addition):
                addition = await addition
            addition = str(addition).strip()
            if addition:
                await self.repository.append_summary(
                    user_id,
                    conversation_id,
                    expected_through=conversation.summary_through_turn,
                    through_turn=candidates[-1].turn_number,
                    addition=addition,
                    max_chars=self.summary_max_chars,
                )
                conversation = await self.repository.get_owned_conversation(
                    user_id, conversation_id
                )
                if conversation is None:
                    raise KeyError('会话不存在')
        selected = set(selected_evidence_ids)
        turns = await self.repository.recent_completed_turns(
            user_id, conversation_id, limit=self.recent_limit
        )
        display_turns = []
        for turn in turns:
            evidence = [
                item
                for item in (turn.evidence_snapshot or [])
                if isinstance(item, dict) and str(item.get("id", "")) in selected
            ]
            display_turns.append(
                DisplayTurn(
                    id=turn.id,
                    turn_number=turn.turn_number,
                    question=turn.question,
                    answer=turn.answer,
                    status=turn.status,
                    run_id=turn.run_id,
                    evidence=evidence,
                    human_inputs=human_inputs(turn),
                    task_requirements=(getattr(turn,'execution_summary',None) or {}).get('task_requirements'),
                )
            )
        memories = [
            MemoryView(
                key=item.key,
                category=item.category,
                value=item.value,
                source_turn_id=item.source_turn_id,
                version=item.version,
            )
            for item in await self.repository.active_memories(user_id)
        ]
        active = await self.repository.latest_active_run(user_id, conversation_id)
        active_run = None if active is None else ActiveRun(
            turn_id=active.id, run_id=active.run_id, status=active.status
        )
        current_work = None
        if hasattr(self.repository,'latest_work_turn'):
            work = await self.repository.latest_work_turn(user_id, conversation_id)
            if work and (work.execution_summary or {}).get('task_requirements'):
                current_work = DisplayTurn(id=work.id,turn_number=work.turn_number,
                    question=work.question,answer=work.answer,status=work.status,run_id=work.run_id,
                    task_requirements=work.execution_summary['task_requirements'],human_inputs=human_inputs(work))
        return ConversationContext(
            current_work=current_work,
            summary=conversation.summary or "",
            recent_turns=display_turns,
            memories=memories,
            active_run=active_run,
        )
