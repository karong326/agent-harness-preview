"""协调持久化会话轮次、模型路由与 Harness 运行。

提交请求时先在 PostgreSQL 中幂等分配轮次，再启动应用持有的任务。每个会话的锁串行化图工作。类型化路由节点负责回复、询问缺失字段、编译并执行可验证能力，或继续当前用户等待中的运行。Harness 检查结果决定实际完成状态；所有可见进展先写入持久事件总线，再提供给客户端。"""
from __future__ import annotations

import asyncio
import contextvars
import hashlib
import inspect
import re
from datetime import UTC, datetime
from uuid import UUID, uuid4


from agent_harness.tasks.contracts import Check, Task

from agent_harness.conversations.capabilities import (
    GenericArtifactRequest,
    IncompleteCapabilityInput,
    ShoppingRequest,
)
from agent_harness.conversations.confirmations import ConfirmationError, check_submission, confirmation_items, next_confirmation
from agent_harness.conversations.contracts import ConversationContext, RouteDecision, RouteMode
from agent_harness.conversations.graph import build_conversation_graph
from agent_harness.conversations.task_requirements import PlannedOutputs, TaskRequirements
from agent_harness.infrastructure.logger import setup_logger
from agent_harness.engine.middleware import ToolApprovalRejected
from agent_harness.infrastructure.storage import redact

logger = setup_logger(__name__)





_LITERAL_FILE_TASK = re.compile(
    r"\s*(?:请)?(?:在当前任务工作区)?(?:创建|生成|新建)\s*"
    r"(?P<path>[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.txt)\s*[,，]\s*"
    r"内容严格[为是]\s*(?P<content>[A-Za-z0-9_-]{1,200})\s*[,，]\s*"
    r"(?:并)?(?:完成)?文件存在和内容验收[。.！!\s]*"
)

class ConversationNotFound(LookupError):
    pass


class TurnNotFound(LookupError):
    pass














from agent_harness.conversations.model_providers import build_model_route_provider, build_model_requirements_provider, build_model_responder
from agent_harness.conversations.revisions import (
    WITHDRAWAL_QUESTION, remaining_revision_contract, restrict_revision_plan,
    restored_outputs, retry_without_changes, revision_outputs, revision_withdrawals,
)
from agent_harness.conversations.delivery import accepted_artifacts, delivered_artifacts, run_delivery
from agent_harness.conversations.jobs import ApplicationJobs


class ConversationService:
    def __init__(
        self,
        *,
        repository,
        harness,
        classifier,
        context_builder,
        memory_service,
        capabilities,
        event_bus,
        projector,
        responder,
        checkpointer,
        research_projector=None,
        requirements_provider=None,
        jobs: ApplicationJobs | None = None,
        capability_request_builder=None,
        executor=None,
        projection_poll_seconds: float = 0.2,
    ):
        self.requirements_provider = requirements_provider
        self.repository = repository
        self.harness = harness
        self.classifier = classifier
        self.context_builder = context_builder
        self.memory_service = memory_service
        self.capabilities = capabilities
        self.event_bus = event_bus
        self.projector = projector
        self.responder = responder
        self.jobs = jobs or ApplicationJobs()
        self.uses_default_request_builder = capability_request_builder is None
        self.capability_request_builder = capability_request_builder or self._default_request
        self.executor = executor
        self.projection_poll_seconds = projection_poll_seconds
        self.checkpointer = checkpointer
        self.research_projector = research_projector or self._default_research_projector()
        self._locks: dict[UUID, asyncio.Lock] = {}
        self._resume_locks: dict[UUID, asyncio.Lock] = {}
        self._revision_locks: dict[UUID, asyncio.Lock] = {}
        self._control_locks: dict[UUID, asyncio.Lock] = {}
        self._stopped_turns: set[UUID] = set()
        self.material_service = None
        self.graph = build_conversation_graph(self, checkpointer)

    def _default_research_projector(self):
        """仅在生产仓储边界构建数据库投影器。

单元级服务替身有意不提供 database；除非注入专用投影器，否则保留原有的仅事件行为。"""
        database = getattr(self.repository, "database", None)
        if database is None:
            return None
        from agent_harness.research.projector import ResearchProjector
        from agent_harness.research.repository import ResearchRepository
        return ResearchProjector(self.harness, ResearchRepository(database))

    async def reconcile_stale_turns(self) -> None:
        '重启后映射持久运行状态，避免重复执行副作用。'
        for user_id, turn in await self.repository.list_stale_turns():
            if not turn.run_id and (getattr(turn, 'execution_summary', None) or {}).get('pending_input'):
                summary = turn.execution_summary or {}
                pending = summary['pending_input']
                failed_planning = any(step.get('stage') == 'planning' and step.get('status') == 'failed'
                    for step in summary.get('progress', []))
                if failed_planning and pending.get('value', {}).get('question') == '你希望得到什么结果，或者解决哪个具体问题？':
                    answer = '此前交付规划失败被错误显示为补充询问。你的目标、资料和补充已保留，无需重复回答；请重试原任务。'
                    await self.repository.complete_turn(user_id, turn.id, answer, status='failed', execution_summary={'_planning_error':'legacy_planning_failure'})
                    await self.event_bus.publish(user_id, turn.conversation_id, turn.id, 'answer_completed', {'content':answer,'status':'failed'})
                continue
            if not turn.run_id and (getattr(turn, 'execution_summary', None) or {}).get('_intake_resume_pending'):
                # 仅重放已持久化且已接受的执行前输入。一旦关联运行，
                # 其检查点与账本继续作为工具的权威依据。
                self.jobs.start_once(str(turn.id),
                    lambda owner=user_id, saved=turn: self._continue_claimed_intake(owner, saved))
                continue
            if not turn.run_id and (getattr(turn, 'execution_summary', None) or {}).get('_request_requirements'):
                self.jobs.start_once(str(turn.id),
                    lambda owner=user_id, saved=turn: self._start_persisted_task(owner, saved))
                continue
            if not turn.run_id:
                answer = "服务重启前尚未创建可恢复的 Run；本轮已安全终止，请重新提交。"
                await self.repository.complete_turn(
                    user_id, turn.id, answer, status="failed",
                    error="interrupted_before_run_creation",
                )
                await self.event_bus.publish(
                    user_id, turn.conversation_id, turn.id, "error",
                    {"error_type": "interrupted_before_run_creation", "message": answer},
                )
                continue
            try:
                inspected = self.harness.inspect(turn.run_id)
            except (KeyError, LookupError, FileNotFoundError):
                answer = "关联 Run 不存在；本轮已安全终止，未自动重放任何工具。"
                await self.repository.complete_turn(
                    user_id, turn.id, answer, status="failed", error="linked_run_not_found"
                )
                await self.event_bus.publish(
                    user_id, turn.conversation_id, turn.id, "error",
                    {"error_type": "linked_run_not_found", "message": answer},
                )
                continue
            run_status = inspected.get("status")
            if (getattr(turn,'execution_summary',None) or {}).get('_superseded_by') and run_status in {'created','running','waiting'}:
                await asyncio.to_thread(self.harness.request_stop,turn.run_id)
                self.jobs.start_once(str(turn.id),lambda owner=user_id,saved=turn:
                    self._finish_run(owner,saved,saved.run_id,inspect_only=True))
                continue
            receipt = (getattr(turn, 'execution_summary', None) or {}).get('_run_resume')
            obsolete_receipt = False
            latest = getattr(self.harness.ledger, 'latest_event_of_kind', None)
            if receipt and run_status == 'waiting' and latest:
                pending = (latest(turn.run_id, 'interrupt') or {}).get('data', {}).get('requests', [])
                decision = receipt.get('decision')
                obsolete_receipt = isinstance(decision, dict) and not set(decision).issubset({i['id'] for i in pending})
                if obsolete_receipt:
                    receipt = None
            if run_status in {'created','running'} or (run_status == 'waiting' and receipt):
                self.jobs.start_once(str(turn.id),
                    lambda owner=user_id, saved=turn, received=receipt, saved_status=run_status: self._finish_run(
                        owner, saved, saved.run_id, resume=saved_status != 'created',
                        decision=(received or {}).get('decision')))
                continue
            if run_status not in {"succeeded", "failed", "failed_acceptance", "waiting", "cancelled"}:
                continue
            if run_status == "waiting" and turn.status == "waiting" and not obsolete_receipt:
                continue
            cursor = await self.repository.last_projected_run_event_id(
                user_id, turn.conversation_id, turn.run_id
            )
            await self.projector.project_run_events(
                user_id, turn.conversation_id, turn.id, turn.run_id, after=cursor
            )
            status = "succeeded" if run_status == "succeeded" else (
                "waiting" if run_status == "waiting" else 'cancelled' if run_status == 'cancelled' else "failed"
            )
            answer = run_delivery(inspected, rejected=self._run_rejected(turn.run_id))
            artifacts = accepted_artifacts(inspected) if status == 'succeeded' else delivered_artifacts(inspected)
            await self.repository.complete_turn(
                user_id, turn.id, answer, status=status,
                execution_summary={"run_id": turn.run_id, "status": run_status,
                                   "artifacts": artifacts},
            )
            await self.event_bus.publish(
                user_id, turn.conversation_id, turn.id, "delivery",
                {"content": answer, "run_id": turn.run_id, "status": run_status,
                 "artifacts": artifacts},
            )
            if status == "succeeded":
                await self._project_research(user_id, turn.conversation_id, turn.id, turn.run_id)

    async def cleanup_checkpoint(self, conversation_id: UUID) -> bool:
        '移除一个已标记删除的线程；失败时保留重试能力并安全脱敏。'
        try:
            await self.checkpointer.adelete_thread(str(conversation_id))
            await self.repository.mark_checkpoint_deleted(conversation_id)
            await self.repository.append_deletion_audit(
                conversation_id, "checkpoint_cleanup_succeeded", {"status": "succeeded"}
            )
            return True
        except Exception as exc:
            await self.repository.append_deletion_audit(
                conversation_id, "checkpoint_cleanup_failed",
                {"status": "failed", "error_type": type(exc).__name__},
            )
            return False

    def _run_rejected(self, run_id):
        latest = getattr(self.harness.ledger, "latest_event_of_kind", None)
        done = latest(run_id, "done") if latest else None
        return bool(done and done["data"].get("reason") == "approval_rejected")

    async def recover_on_startup(self) -> None:
        '重试清理、协调活跃工作，再修复遗漏的调研投影。'
        for conversation_id in await self.repository.pending_checkpoint_deletions():
            await self.cleanup_checkpoint(conversation_id)
        await self.reconcile_stale_turns()
        for user_id, turn in await self.repository.list_research_projection_retries():
            await self._project_research(user_id, turn.conversation_id, turn.id, turn.run_id)

    async def _active_work(self, user_id, conversation_id):
        turns = await self.repository.list_owned_turns(user_id, conversation_id)
        for turn in reversed(turns):
            if turn.status not in {'routing','queued','running'}: continue
            if turn.run_id or (turn.execution_summary or {}).get('revision_of') or ((turn.execution_summary or {}).get('_request_requirements',{}).get('mode') != 'chat' and (turn.execution_summary or {}).get('_request_requirements')):
                return turn
        return None

    async def _submit_review_control(self,user_id,conversation_id,client_request_id,requirements):
        """普通文本与按钮共用复核控制面，不把明确控制交给模型重规划。"""
        word=requirements.objective.strip().rstrip('。！!')
        explicit=word in {'继续复核','重试内容复核'}
        if (requirements.mode=='chat' or word not in {'继续复核','重试内容复核','继续','重试','再试一次','重新试试'}
            or requirements.inputs or requirements.material_ids or requirements.outputs or requirements.quality_requirements):return None
        active=await self._active_work(user_id,conversation_id)
        if active:return active  # 已在执行或复核，重复点击不排队再来一次。
        turns=await self.repository.list_owned_turns(user_id,conversation_id)
        work=[t for t in turns if t.run_id or (t.execution_summary or {}).get('_request_requirements')]
        if work:
            source=work[-1]
            root=lambda t:(t.execution_summary or {}).get('task_of',{}).get('turn_id') or str(t.id)
            family=root(source)
            review_source=None
            candidates=[source]
            # 仅兼容旧版本误开的、已取消的纯复核分支；不能越过
            # 真实的新业务修订，恢复较早口径的复核。
            if source.status=='cancelled' and getattr(source,'question','').strip().rstrip('。！!') in {'继续复核','重试内容复核'}:
                candidates=list(reversed(work))
            for candidate in candidates:
                if root(candidate)!=family:continue
                if candidate.run_id and self.harness.inspect(candidate.run_id).get('review_retryable'):
                    review_source=candidate;break
            if review_source:source=review_source
            elif not explicit:return None
            if source.run_id:
                return await self.revise_turn(user_id,conversation_id,source.id,client_request_id,
                    requirements.model_copy(update={'objective':'继续复核'}))
        if not explicit:return None
        turn=await self.repository.allocate_turn(user_id,conversation_id,client_request_id,requirements.objective)
        if turn is None:raise ConversationNotFound('会话不存在')
        if turn.status!='routing':return turn
        await self.repository.set_turn_route(user_id,turn.id,RouteDecision(route='respond',reason='当前没有可重试的内容复核'))
        answer='当前没有可继续复核的运行。尚未进入执行的任务需要先完成准备；已有任务和资料保留。'
        saved=await self.repository.complete_turn(user_id,turn.id,answer,status='succeeded')
        await self.event_bus.publish(user_id,conversation_id,turn.id,'answer_completed',{'content':answer,'status':'succeeded'})
        return saved

    async def submit_turn(
        self,
        user_id: UUID,
        conversation_id: UUID,
        client_request_id: str,
        question: str,
        mode: RouteMode = "auto",
    ):
        controlled=await self._submit_review_control(user_id,conversation_id,client_request_id,TaskRequirements(objective=question,mode=mode))
        if controlled is not None:return controlled
        active = await self._active_work(user_id, conversation_id) if mode != 'chat' else None
        if active:
            return await self.revise_turn(user_id, conversation_id, active.id, client_request_id,
                TaskRequirements(objective=question,mode='task'))
        if mode != 'chat' and retry_without_changes(question):
            previous = await self.repository.list_owned_turns(user_id, conversation_id)
            source = previous[-1] if previous else None
            if source and source.status == 'failed' and not source.run_id and not (source.execution_summary or {}).get('_request_requirements'):
                return await self.submit_task(user_id, conversation_id, client_request_id,
                    TaskRequirements(objective=source.question, mode=mode),
                    revision_of={'turn_id':str(source.id),'turn_number':source.turn_number}, display_question=question)
            if source and source.status == 'failed' and source.run_id and (source.execution_summary or {}).get('_request_requirements'):
                return await self.revise_turn(user_id, conversation_id, source.id, client_request_id,
                    TaskRequirements(objective=question, mode='task'))
            if source and source.status=='failed' and not source.run_id and (source.execution_summary or {}).get('_request_requirements'):
                return await self.submit_task(user_id,conversation_id,client_request_id,
                    TaskRequirements(objective=question,mode=mode))
        turn = await self.repository.allocate_turn(
            user_id, conversation_id, client_request_id, question
        )
        if turn is None:
            raise ConversationNotFound('会话不存在')
        if turn.status == "routing":
            self.jobs.start_once(
                str(turn.id), lambda: self.process_turn(user_id, turn.id, mode)
            )
        return turn

    async def get_turn(self, user_id: UUID, turn_id: UUID):
        turn = await self.repository.get_owned_turn(user_id, turn_id)
        if turn is None:
            raise TurnNotFound('轮次不存在')
        return turn

    async def submit_task(self, user_id, conversation_id, client_request_id,
                          requirements: TaskRequirements, *, revision_of=None, after_turn=None, display_question=None):
        '路由、规划或启动运行之前先持久化首次任务要求。'
        requirements = self._resolve_materials(user_id, requirements)
        planning_request=display_question or requirements.objective.strip()
        if revision_of is None:
            controlled=await self._submit_review_control(user_id,conversation_id,client_request_id,requirements)
            if controlled is not None:return controlled
        active = await self._active_work(user_id, conversation_id) if revision_of is None and requirements.mode!='chat' else None
        if active:
            return await self.revise_turn(user_id,conversation_id,active.id,client_request_id,requirements)
        # 创建运行前的重试没有需要重放的副作用。应恢复当前用户
        # 已冻结的任务要求，不能把“retry”视为空白新任务。
        if (revision_of is None and retry_without_changes(requirements.objective)
                and requirements.mode != 'chat' and not requirements.inputs
                and not requirements.outputs and not requirements.quality_requirements):
            prior = await self.repository.list_owned_turns(user_id, conversation_id)
            source = prior[-1] if prior else None
            raw_source = (source.execution_summary or {}).get('_request_requirements') if source else None
            if source and source.status == 'failed' and source.run_id and raw_source:
                return await self.revise_turn(user_id, conversation_id, source.id, client_request_id, requirements)
            if source and source.status == 'failed' and not source.run_id and not raw_source:
                return await self.submit_task(user_id, conversation_id, client_request_id,
                    TaskRequirements(objective=source.question, mode=requirements.mode),
                    revision_of={'turn_id':str(source.id),'turn_number':source.turn_number},
                    display_question=requirements.objective)
            if source and source.status == 'failed' and not source.run_id and raw_source:
                planning_request=(source.execution_summary or {}).get('_planning_request') or source.question
                display_question=display_question or requirements.objective
                requirements = TaskRequirements.model_validate({**raw_source,
                    "objective":self._clarified_question(source)})
                revision_of = {'turn_id':str(source.id),'turn_number':source.turn_number}
        raw = requirements.model_dump(mode='json', exclude={'client_request_id'})
        task_of = None
        inherited = {}
        if revision_of:
            source = await self.repository.get_owned_turn(user_id, UUID(revision_of['turn_id']), conversation_id)
            if source is None:
                raise TurnNotFound('修订来源不存在')
            if display_question and retry_without_changes(display_question):
                planning_request=(source.execution_summary or {}).get('_planning_request') or source.question
            task_of = (source.execution_summary or {}).get('task_of') or revision_of
            items = confirmation_items(source)
            if items:
                inherited = {'_confirmation_items':items, 'requirements_version':
                             (source.execution_summary or {}).get('requirements_version',1)+1}
        turn = await self.repository.allocate_turn(
            user_id, conversation_id, client_request_id, display_question or requirements.objective.strip(),
            execution_summary={**inherited, '_request_requirements': raw,
                               '_planning_request':planning_request,
                               '_supplied_input_paths':list(requirements.inputs),
                               'task_requirements': self._public_requirements(requirements),
                               **({'revision_of': revision_of, 'task_of':task_of} if revision_of else {})},
        )
        if turn is None:
            raise ConversationNotFound('会话不存在')
        if turn.status == 'routing' and not turn.run_id:
            self.jobs.start_once(str(turn.id), lambda: self._start_persisted_task(user_id, turn))
        return turn

    async def _start_persisted_task(self, user_id, turn):
        try:
            return await self._drain_revision_and_start(user_id, turn)
        except Exception as exc:
            return await self._failed_turn({'user_id':str(user_id),'conversation_id':str(turn.conversation_id),
                'turn_id':str(turn.id)}, exc)

    async def _drain_revision_and_start(self, user_id, turn):
        '本次更新持久化后，让上一修订在安全边界结束执行。'
        revision = (turn.execution_summary or {}).get('revision_of')
        if revision:
            revision_context = await self._work_contract_context(user_id, turn)
            if revision_context.get('withdrawal_question'):
                return await self._process_task_intake(user_id, turn)
            source = await self.repository.get_owned_turn(user_id, UUID(revision['turn_id']), turn.conversation_id)
            if source is None:
                await self.repository.complete_turn(user_id, turn.id, '原任务已不存在，补充未执行。', status='failed')
                return
            # 排队中的前序可能尚未关联运行，需要等待；
            # 已关联运行的活跃前序可以立即收到信号。
            if source.run_id and source.status in {'queued','running','waiting'}:
                try:
                    await self.stop_turn(user_id, turn.conversation_id, source.id)
                except ValueError:
                    if self.harness.inspect(source.run_id)['status'] not in {'succeeded','failed','failed_acceptance','cancelled'}:
                        raise
            await self.jobs.wait(str(source.id))
            source = await self.repository.get_owned_turn(user_id, source.id, turn.conversation_id)
            if source and source.run_id and source.status == 'waiting':
                await self.stop_turn(user_id, turn.conversation_id, source.id)
                await self.jobs.wait(str(source.id))
            if source and source.run_id:
                summary=turn.execution_summary or {}
                requirements=TaskRequirements.model_validate(summary['_request_requirements'])
                copied=self._carry_revision_artifacts(user_id,source,requirements.inputs,
                    exclude=revision_context.get('withdrawn_outputs', ()))
                if copied!=requirements.inputs:
                    requirements=TaskRequirements.model_validate({**requirements.model_dump(),'inputs':copied})
                    await self.repository.update_intake(user_id,turn.id,requirements.model_dump(mode='json'),self._public_requirements(requirements))
                    turn=await self.repository.get_owned_turn(user_id,turn.id,turn.conversation_id)
            state={'user_id':str(user_id),'conversation_id':str(turn.conversation_id),'turn_id':str(turn.id)}
            await self._progress(state,'control','completed','补充已进入原任务的重规划',
                '前序操作已收口；保留原目标、资料及已确认信息，按最新补充重新安排。')
        return await self._process_task_intake(user_id, turn)

    async def stop_turn(self, user_id, conversation_id, turn_id):
        async with self._control_locks.setdefault(turn_id, asyncio.Lock()):
            return await self._stop_turn_locked(user_id, conversation_id, turn_id)

    async def _stop_turn_locked(self, user_id, conversation_id, turn_id):
        turn = await self.repository.get_owned_turn(user_id, turn_id, conversation_id)
        if turn is None:
            raise TurnNotFound('任务不存在')
        if not turn.run_id:
            if turn.status not in {'routing', 'clarifying', 'running', 'queued', 'waiting', 'cancelled'}:
                raise TurnNotFound('任务已结束')
            answer='已停止本轮准备，不再启动后续执行。'
            await self.repository.complete_turn(user_id,turn.id,answer,status='cancelled')
            self._stopped_turns.add(turn.id)
            await self.event_bus.publish(user_id,conversation_id,turn.id,'answer_completed',{'content':answer,'status':'cancelled'})
            return {'turn_id':str(turn_id),'status':'cancelled','stop_requested':True}
        # 每次控制操作前先查询所属用户。不要取消执行器 future：
        # 取消异步等待方后，其同步工具仍可能继续运行。
        result = await asyncio.to_thread(self.harness.request_stop, turn.run_id)
        state = {'user_id':str(user_id),'conversation_id':str(conversation_id),'turn_id':str(turn_id)}
        await self._progress(state, 'control', 'completed', '已提交停止请求',
            '当前已开始的操作会先结束并记录结果；此后不再执行新的步骤。')
        if result['status'] == 'cancelled':
            self.jobs.start_once(str(turn.id), lambda: self._finish_run(
                user_id, turn, turn.run_id, inspect_only=True))
        return {'turn_id':str(turn_id), 'status':result['status'],
                'stop_requested':True}

    async def revise_turn(self, user_id, conversation_id, turn_id, client_request_id,
                          requirements, *, inherit_inputs=True):
        async with self._revision_locks.setdefault(conversation_id, asyncio.Lock()):
            from agent_harness.tasks.revision_lock import revision_guard
            directory=getattr(getattr(self.harness,'settings',None),'data_dir',None)
            async with revision_guard(directory,user_id,conversation_id):
                return await self._revise_turn_locked(user_id, conversation_id, turn_id,
                    client_request_id, requirements, inherit_inputs=inherit_inputs)

    async def _revise_turn_locked(self, user_id, conversation_id, turn_id, client_request_id,
                                  requirements, *, inherit_inputs=True):
        requirements = self._resolve_materials(user_id, requirements)
        source = await self.repository.get_owned_turn(user_id, turn_id, conversation_id)
        if source is None:
            raise TurnNotFound('任务不存在')
        review_control=requirements.objective.strip().rstrip('。！!')
        pure_control=(not requirements.inputs and not requirements.material_ids and not requirements.outputs and not requirements.quality_requirements)
        if source.run_id and pure_control and review_control in {'继续复核','重试内容复核'}:
            inspected=self.harness.inspect(source.run_id)
            if not inspected.get('review_retryable'):
                # 后台工作器完成后，过期浏览器仍可能提供重试。
                # 此时应协调同一轮次，绝不能继续进入重新规划。
                if inspected.get('status') in {'succeeded','failed','failed_acceptance','cancelled'}:
                    return await self._finish_run(user_id,source,source.run_id,inspect_only=True)
                return source
        if (source.run_id and review_control in {'重试','继续复核','重试内容复核'}
                and not requirements.inputs and not requirements.material_ids and not requirements.outputs and not requirements.quality_requirements
                and self.harness.inspect(source.run_id).get('review_retryable')):
            if source.status!='failed':return source
            await self.jobs.wait(str(source.id))
            source=await self.repository.get_owned_turn(user_id,source.id,conversation_id)
            if source is None:raise TurnNotFound('任务不存在')
            if source.status!='failed' or not self.harness.inspect(source.run_id).get('review_retryable'):return source
            record=getattr(self.harness.ledger,'record_human_response',None)
            if record and not record(source.run_id,request_id='reverify:'+str(client_request_id),request_type='review_retry',decision='retry'):
                return source
            await self.repository.set_turn_run(user_id,source.id,source.run_id,status='running')
            self.jobs.start_once(str(source.id),lambda:self._finish_run(user_id,source,source.run_id,resume=True,decision='reverify'))
            return await self.repository.get_owned_turn(user_id,source.id,conversation_id)
        root = (source.execution_summary or {}).get('task_of') or {'turn_id':str(source.id)}
        # 快速连续更新按链式关联到最新持久修订之后，
        # 避免从同一旧运行并发分支。
        for candidate in await self.repository.list_owned_turns(user_id, conversation_id):
            family = (candidate.execution_summary or {}).get('task_of') or {'turn_id':str(candidate.id)}
            if family['turn_id'] == root['turn_id'] and candidate.turn_number > source.turn_number:
                if candidate.client_request_id == client_request_id:
                    return candidate
                source = candidate
        if not source.run_id and not (source.execution_summary or {}).get('_request_requirements'):
            raise TurnNotFound('任务不存在')
        old = (source.execution_summary or {}).get('_request_requirements', {})
        display_question = requirements.objective
        inputs = {**(old.get('inputs', {}) if inherit_inputs else {}), **requirements.inputs}
        # 使用与新任务相同的路径和大小边界验证合并后的上传资料。
        requirements = TaskRequirements.model_validate({**requirements.model_dump(),
            'objective':self._revision_question(source) + '\n\n当前任务更新：' + requirements.objective,
            'inputs':inputs, 'material_ids':list(dict.fromkeys([*(old.get('material_ids',[]) if inherit_inputs else []), *map(str,requirements.material_ids)])), 'mode':'task', 'outputs':revision_outputs(requirements,old.get('outputs',[]),old.get('inputs',{})),
            'quality_requirements':requirements.quality_requirements or old.get('quality_requirements','')})
        revision = {'turn_id':str(source.id), 'turn_number':source.turn_number}
        turn = await self.submit_task(user_id, conversation_id, client_request_id,
            requirements, revision_of=revision, after_turn=source.id, display_question=display_question)
        return turn

    def _resolve_materials(self, user_id, requirements):
        if not requirements.material_ids:
            return requirements
        if self.material_service is None:
            raise ValueError('文档加载不可用')
        return self.material_service.resolve(user_id, requirements)

    def _carry_revision_artifacts(self,user_id,source,inputs,*,exclude=()):
        '前一轮执行结束后，对其声明的文本产物创建快照。'
        root_fn=getattr(self.harness.ledger,'artifact_root',None)
        if not root_fn:
            return inputs
        detail=self.harness.inspect(source.run_id)
        if str(detail['task']['user_id'])!=str(user_id):
            raise ValueError('原任务文件无权访问')
        from agent_harness.artifacts.workspace import Workspace
        area=Workspace(root_fn(source.run_id))
        copied=dict(inputs)
        old_inputs=detail['task'].get('inputs',{})
        for path in exclude:
            for key in (path, 'prior-output/'+path+'.txt'):
                if copied.get(key)==old_inputs.get(key):
                    copied.pop(key,None)
        from agent_harness.tooling.file_server import archived_paths, matches_archived_content
        for path in archived_paths(area):
            if (path in copied and (copied[path]==old_inputs.get(path)
                    or matches_archived_content(area,path,copied[path]))):
                copied.pop(path,None)
        for item in delivered_artifacts(detail):
            path=item['path']
            if path in exclude or (path in copied and copied[path]!=old_inputs.get(path)):
                continue
            file=area.path(path)
            if not file.is_file():
                continue
            if file.suffix.lower() in {'.docx','.xlsx','.pdf'}:
                from agent_harness.artifacts.document_tools import read_document
                key='prior-output/'+path+'.txt'
                # 根据直接前序刷新继承的服务器快照，
                # 避免将全部后续修订固定到第一版二进制草稿。
                # 用户明确提供的新替换内容仍具有最高优先级。
                if key not in copied or copied[key]==old_inputs.get(key):
                    copied[key]=read_document(area,path)['text']
                continue
            if file.suffix.lower() not in {'.md','.txt','.csv','.tsv','.json','.html'}:continue
            if file.stat().st_size>8_000_000:
                raise ValueError('原任务交付文件超过补充上下文限制，请拆分后添加')
            copied[path]=file.read_text(encoding='utf-8')
        return copied

    @staticmethod
    def _public_requirements(requirements):
        return {'objective': requirements.objective.strip(), 'mode': requirements.mode,
                'outputs': [item.model_dump() for item in requirements.outputs],
                'inputs': list(requirements.inputs),
                'quality_requirements': requirements.quality_requirements}

    @staticmethod
    def _attachment_context(inputs):
        # 应包含每个文件；业务说明和表头不能仅因较大的 CSV
        # 恰好先上传就消失。
        remaining, bounded = 16000, {}
        items = sorted(inputs.items(), key=lambda item: (not item[0].lower().endswith(('.md','.txt')), item[0]))
        for index, (path, content) in enumerate(items):
            allowance = min(8000, remaining // (len(items) - index))
            bounded[path] = content[:allowance]
            remaining -= len(bounded[path])
        for path, content in items:
            extra = min(remaining, 8000 - len(bounded[path]), len(content) - len(bounded[path]))
            if extra > 0:
                bounded[path] += content[len(bounded[path]):len(bounded[path])+extra]
                remaining -= extra
        return bounded

    @staticmethod
    def _with_user_memory(task, context):
        memories = [item.model_dump(mode='json') for item in context.memories[:50]]
        return task.model_copy(update={'user_memory': memories})

    async def _recheck_linked_material_clarification(self,user_id,turn,question,decision,context,mode,capabilities):
        """关联确认后补齐已有资料，再判一次缺口；不把已有资料直接当作授权。"""
        if decision.route!='clarify' or not decision.task_turn_id:return decision,context
        source=await self.repository.get_owned_turn(user_id,UUID(decision.task_turn_id),turn.conversation_id)
        if source is None or source.turn_number>=turn.turn_number:return decision,context
        original=(source.execution_summary or {}).get('_request_requirements') or {}
        inputs=original.get('inputs') or {}
        if not inputs or set(inputs)<=set(context.attachments):return decision,context
        expanded=context.model_copy(update={
            'attachments':self._attachment_context({**inputs,**context.attachments}),
            'task_requirements':context.task_requirements or (source.execution_summary or {}).get('task_requirements')})
        state={'user_id':str(user_id),'conversation_id':str(turn.conversation_id),'turn_id':str(turn.id)}
        await self._progress(state,'context_update','completed','已补齐原任务的资料上下文',
            f'使用原任务已提供的 {len(inputs)} 份资料判断是否仍需补充；较长资料仅提供有界片段，实际核算由执行工具读取完整文件。')
        revised=await self.classifier.classify(message=question,mode=mode,context=expanded,
            available_capabilities=capabilities,active_run=expanded.active_run)
        # 这一次只纠正同一关联中的缺口判断，不能借重判另换任务。
        if revised.task_turn_id not in {None,decision.task_turn_id}:return decision,expanded
        return revised.model_copy(update={'task_turn_id':decision.task_turn_id}),expanded

    async def _process_task_intake(self, user_id, turn):
        lock = self._locks.setdefault(turn.conversation_id, asyncio.Lock())
        async with lock:
            return await self._process_task_intake_locked(user_id, turn)

    async def _process_task_intake_locked(self, user_id, turn):
        try:
            return await self._process_task_intake_body(user_id, turn)
        except Exception as exc:
            state = {'user_id': str(user_id), 'conversation_id': str(turn.conversation_id),
                     'turn_id': str(turn.id), 'question': turn.question}
            return await self._failed_turn(state, exc)

    async def _process_task_intake_body(self, user_id, turn):
        if await self._intake_superseded(user_id,turn):
            return await self._cancel_superseded_intake(user_id,turn)
        requirements = TaskRequirements.model_validate(
            turn.execution_summary['_request_requirements'])
        objective = self._clarified_question(turn)
        requirements = requirements.model_copy(update={'objective': objective})
        state = {'user_id': str(user_id), 'conversation_id': str(turn.conversation_id),
                 'turn_id': str(turn.id), 'question': objective}
        revision_context = None
        if (turn.execution_summary or {}).get('revision_of'):
            revision_context = await self._work_contract_context(user_id, turn)
            if revision_context.get('withdrawal_question'):
                return await self.clarify_node({**state, 'clarification_question': revision_context['withdrawal_question']})
            withdrawn = revision_context.get('withdrawn_outputs', ())
            if withdrawn or revision_context.get('withdrawal_history'):
                outputs = [item for item in requirements.outputs if item.path not in withdrawn]
                requirements = requirements.model_copy(update={'outputs': outputs})
                await self.repository.update_intake(user_id, turn.id,
                    requirements.model_dump(mode='json'), self._public_requirements(requirements),
                    withdrawn_outputs=withdrawn)
        await self._progress(state, 'route', 'started', '整理当前请求',
                             '正在读取会话上下文并按所选模式处理。')
        context = await self.context_builder.build(user_id, turn.conversation_id, objective)
        context = context.model_copy(update={
            'task_requirements': self._public_requirements(requirements),
            'attachments': self._attachment_context(requirements.inputs)})
        await self._context_progress(state, context, requirements.inputs)
        confirmation = next_confirmation(turn)
        if requirements.mode == 'chat':
            decision = RouteDecision(route='respond', reason='用户选择交流模式')
        elif confirmation is not None:
            decision = RouteDecision(route='clarify', reason='用户要求执行前确认',
                                     clarification_question=confirmation['prompt'][:1000])
        elif any(item['kind']=='plan' and item['status']=='pending' for item in confirmation_items(turn)):
            decision = RouteDecision(route='execute',reason='先拟定待批准的任务计划',capability='generic_artifact')
        elif requirements.mode == 'task' or requirements.outputs:
            decision = RouteDecision(route='execute', reason='按任务目标执行', capability='generic_artifact')
            # 明确交付物用于选择执行，不用于创建新任务身份。
            # 存在先前工作时单独解析关联；下方所属用户及更早轮次检查
            # 仍决定哪些冻结任务要求可以合并。
            if (context.current_work and context.current_work.id != turn.id
                    and not (turn.execution_summary or {}).get('revision_of')):
                relation = await self.classifier.classify(message=objective, mode='auto',
                    context=context, available_capabilities={'generic_artifact'},
                    active_run=context.active_run)
                decision = decision.model_copy(update={'task_turn_id':relation.task_turn_id})
        else:
            decision = await self.classifier.classify(message=objective, mode='auto',
                context=context, available_capabilities={'generic_artifact'},
                active_run=context.active_run)
        decision,context=await self._recheck_linked_material_clarification(
            user_id,turn,objective,decision,context,requirements.mode,{'generic_artifact'})
        if await self._intake_superseded(user_id,turn):
            return await self._cancel_superseded_intake(user_id,turn)
        if decision.task_turn_id:
            source = await self.repository.get_owned_turn(user_id, UUID(decision.task_turn_id), turn.conversation_id)
            if (source and hasattr(self.repository,'latest_family_source')
                    and not re.search(r'第\s*\d+\s*轮|[0-9a-f]{8}-[0-9a-f-]{27}',objective,re.I)):
                latest=await self.repository.latest_family_source(user_id,turn.conversation_id,source,turn.turn_number)
                if latest:
                    source=latest
                    decision=decision.model_copy(update={'task_turn_id':str(source.id)})
            original = (source.execution_summary or {}).get('_request_requirements') if source else None
            if original and source.turn_number < turn.turn_number:
                previous = TaskRequirements.model_validate(original)
                requirements = TaskRequirements.model_validate({**requirements.model_dump(),
                    'objective': (self._revision_question(source) if source.run_id else self._clarified_question(source)) + '\n\n当前任务更新：' + objective,
                    'inputs': self._carry_revision_artifacts(user_id,source,{**previous.inputs, **requirements.inputs}) if source.run_id else {**previous.inputs, **requirements.inputs},
                    'material_ids': list(dict.fromkeys([*previous.material_ids, *requirements.material_ids])),
                    'outputs': revision_outputs(requirements,previous.outputs,previous.inputs),
                    'quality_requirements': '\n'.join(filter(None,[previous.quality_requirements, requirements.quality_requirements]))})
                objective = requirements.objective
                state['question'] = objective
                await self.repository.update_intake(user_id, turn.id,
                    requirements.model_dump(mode='json'), self._public_requirements(requirements))
                context = context.model_copy(update={'task_requirements':self._public_requirements(requirements),
                    'attachments':self._attachment_context(requirements.inputs)})
                await self._progress(state, 'context_update', 'completed', '已合并原任务资料与变更',
                    f'保留原任务目标，共 {len(requirements.inputs)} 份资料；同名文件使用本次更新，补充要求已合并。')
        routed_turn = await self.repository.set_turn_route(user_id, turn.id, decision,
            status='clarifying' if decision.route == 'clarify' else 'running')
        await self.event_bus.publish(user_id, turn.conversation_id, turn.id, 'route_decision', {
            'route': decision.route, 'reason': decision.reason,
            'task_of':(routed_turn.execution_summary or {}).get('task_of'),
            'capability': decision.capability, 'missing_fields': decision.missing_fields})
        await self._progress(state, 'route', 'completed', '已确定处理方式', {'execute':'根据当前目标开展工作。','respond':'根据当前问题进行交流。','clarify':'执行前需要确认一项关键要求。','continue':'继续处理当前未完成的任务。'}[decision.route])
        writes = await self.memory_service.process(user_id, turn, turn.question)
        state['memory_confirmation'] = self._memory_confirmation(writes)
        if decision.route in {'respond', 'clarify', 'continue'}:
            state.update(context=context.model_dump(mode='json'), route_reason=decision.reason,
                         missing_fields=decision.missing_fields, clarification_question=decision.clarification_question)
            if decision.route == 'respond':
                return await self.respond_node(state)
            if decision.route == 'clarify':
                return await self.clarify_node(state)
            return await self.continue_node(state)
        frozen = (turn.execution_summary or {}).get('_request_task')
        if frozen:
            task = Task.model_validate(frozen)
        else:
            contract_context=None
            contract_plan=None
            if getattr(self.requirements_provider,'supports_work_contract',False):
                contract_context=revision_context or await self._work_contract_context(user_id,turn)
            if not requirements.outputs or contract_context is not None:
                await self._progress(state, 'planning', 'started', '整理交付要求',
                                     '根据本轮目标与提供资料确定交付文件和复核条件。')
                try:
                    if self.requirements_provider is None:
                        raise ValueError('交付规划不可用')
                    proposal = self.requirements_provider({
                        'requirements': self._public_requirements(requirements),
                        'context': context.model_dump(mode='json'),
                        '_source_inputs':requirements.inputs,
                        **({'contract_context':contract_context} if contract_context is not None else {})})
                    if inspect.isawaitable(proposal):
                        proposal = await proposal
                    withdrawn = (revision_context or {}).get('withdrawn_outputs', ())
                    if withdrawn:
                        if hasattr(proposal, 'model_dump'):
                            proposal = proposal.model_dump()
                        proposal = restrict_revision_plan(proposal, withdrawn)
                    plan = PlannedOutputs.model_validate(proposal)
                    if withdrawn:
                        planned_paths = {item.path for item in plan.outputs}
                        retained = {item.path: item for item in requirements.outputs}
                        plan = plan.model_copy(update={'outputs': [
                            *(retained.get(item.path, item) for item in plan.outputs),
                            *(item for item in requirements.outputs if item.path not in planned_paths)]})
                    contract_plan=plan
                    requirements = TaskRequirements.model_validate({
                        **requirements.model_dump(), 'outputs': [item.model_dump() for item in plan.outputs]})
                    await self.repository.update_intake(user_id, turn.id,
                        requirements.model_dump(mode='json'), self._public_requirements(requirements))
                    await self._progress(state, 'planning', 'completed', '交付要求已整理',
                        '拟交付：' + '、'.join(item.path for item in requirements.outputs)
                        + '。执行后按对应文件条件复核，内容质量仍需审阅。')
                except Exception as exc:
                    if isinstance(exc,(ValueError,TypeError)):
                        message='交付规划未完成：服务生成的工作要求未通过内部一致性检查，本次尚未开始执行。'
                        action='你的目标、资料和补充已保留，无需修改业务说明。重复提交可能仍会失败，需要先检查规划或任务继承逻辑。'
                    else:
                        from agent_harness.validation.diagnostics import describe_failure
                        failure=describe_failure(exc)
                        message=failure['message'];action=failure['action']
                    await self._progress(state, 'planning', 'failed', '交付规划暂未完成',
                        message+' '+action)
                    logger.warning('任务交付规划失败：turn=%s error_type=%s reason=%s', turn.id, type(exc).__name__,redact(str(exc))[:1200])
                    answer = message+' '+action
                    await self.repository.complete_turn(user_id, turn.id, answer, status='failed', execution_summary={'_planning_error':type(exc).__name__})
                    await self._answer_event(state, 'answer_completed', {'content':answer,'status':'failed'})
                    return {'answer':answer,'status':'failed'}
            task = self._with_user_memory(requirements.compile(user_id), context).model_copy(update={
                'current_request':(turn.execution_summary or {}).get('_planning_request') or turn.question})
            if contract_context is not None:
                from agent_harness.tasks.work_contract import merge_contract
                if contract_plan.work_delta is None:raise ValueError('执行前缺少工作要求与修改范围')
                contract=merge_contract(contract_context['previous'],contract_context['current_request'],
                    contract_plan.work_delta,contract_context['existing_paths'],source_inputs=requirements.inputs,
                    request_date=contract_context.get('request_date'))
                # Include contract-derived checks before freezing the approvable task.
                task = Task.model_validate({**task.model_dump(mode='json', by_alias=True),
                                            'work_contract': contract})
            frozen = await self.repository.freeze_task(user_id, turn.id,
                task.model_dump(mode='json', by_alias=True), self._public_requirements(requirements))
            task = Task.model_validate(frozen)
        return await self._execute_submitted_task(user_id, turn, task)

    async def _revision_ancestors(self,user_id,turn):
        '遍历当前用户在运行创建前失败的任务前序，避免循环。'
        seen={str(turn.id)}
        current=turn
        for _ in range(100):
            summary=current.execution_summary or {}
            reference=summary.get('revision_of') or summary.get('artifact_source')
            if not reference:return
            key=str(reference['turn_id'])
            if key in seen:raise ValueError('修订历史存在循环')
            seen.add(key)
            source=await self.repository.get_owned_turn(user_id,UUID(key),turn.conversation_id)
            if source is None:raise TurnNotFound('修订来源不存在')
            if source.turn_number>=current.turn_number:raise ValueError('修订必须引用更早的轮次')
            yield source
            current=source
        raise ValueError('修订历史超过安全遍历上限')

    async def _nearest_revision_run(self,user_id,turn):
        async for source in ConversationService._revision_ancestors(self,user_id,turn):
            if source.run_id:return source
        return None

    async def _work_contract_context(self,user_id,turn):
        '只读取当前用户前一轮的冻结要求，不读取其答复。'
        current=await self.get_turn(user_id,turn.id)
        previous={};paths=[];declared=[];source=None;task={}
        prior_withdrawals = None
        async for candidate in self._revision_ancestors(user_id,current):
            source=candidate
            summary=candidate.execution_summary or {}
            if prior_withdrawals is None and '_withdrawn_outputs' in summary:
                prior_withdrawals = set(summary['_withdrawn_outputs'])
            if not declared:
                declared=[row['path'] for row in (summary.get('_request_requirements') or {}).get('outputs', [])]
            task=(source.execution_summary or {}).get('_request_task') or {}
            if task:
                if not declared:
                    declared=[row['path'] for row in task.get('checks',[]) if row.get('path')]
                previous=task.get('work_contract',{})
                if source.run_id:
                    ledger=getattr(self.harness,'ledger',None)
                    if hasattr(ledger,'run_for_user'):
                        owned=ledger.run_for_user(source.run_id,str(user_id))
                        if owned is None:raise TurnNotFound('修订来源不存在')
                        from agent_harness.tasks.work_state import current_contract
                        previous=current_contract(owned['task'],ledger,source.run_id)
                    # 声明的交付要求不代表文件已经生成。中途补充可能在
                    # 首次写文件前停止旧任务，只保留实际存在的已声明产物。
                    actual={item['path'] for item in delivered_artifacts(self.harness.inspect(source.run_id))}
                    paths=list(dict.fromkeys(x['path'] for x in task.get('checks',[])
                        if x.get('path') in actual))
                break
        if source and not previous:
            # 没有冻结前序时，迁移实际用户文本，绝不迁移其答复。
            quote=task.get('current_request') or task.get('objective') or self._clarified_question(source)
            previous={'revision':0,'active':[{'id':'req-legacy-'+str(source.id),
                'topic':'原任务要求（旧任务迁移）','quote':quote,'revision':0}], 'superseded':[]}
        request=(turn.execution_summary or {}).get('_planning_request') or turn.question
        answers=(turn.execution_summary or {}).get('_clarification_answers',[])
        known_outputs = [*declared, *sorted(prior_withdrawals or ())]
        withdrawn, question = revision_withdrawals(request, known_outputs, answers) if source else (set(), '')
        if prior_withdrawals:
            resumed_outputs = {row['path'] for row in ((turn.execution_summary or {}).get('_request_requirements') or {}).get('outputs', [])}
            restored = restored_outputs(request, prior_withdrawals) | resumed_outputs.intersection(prior_withdrawals)
            withdrawn |= prior_withdrawals - restored
        previous = remaining_revision_contract(previous, withdrawn, known_outputs)
        paths = [path for path in paths if path not in withdrawn]
        for answer in answers:
            request+='\n人工答复：'+answer['answer']
        # 使用已持久化的发言时间；桌面服务采用中国用户时区，不用执行时钟重新解释旧消息。
        from zoneinfo import ZoneInfo
        question_at=getattr(current,'question_at',None)
        request_date=question_at.astimezone(ZoneInfo('Asia/Shanghai')).date().isoformat() if question_at else None
        return {'previous':previous,'existing_paths':paths,'current_request':request,'request_date':request_date,
                'withdrawn_outputs':sorted(withdrawn),'withdrawal_question':question,
                'withdrawal_history':prior_withdrawals is not None}

    async def _intake_superseded(self, user_id, turn):
        current = await self.repository.get_owned_turn(user_id,turn.id,turn.conversation_id)
        return bool(current and (current.status == 'cancelled' or (current.execution_summary or {}).get('_superseded_by')))

    async def _cancel_superseded_intake(self,user_id,turn):
        current=await self.repository.get_owned_turn(user_id,turn.id,turn.conversation_id)
        answer=('已收到新的补充，原规划未执行；将按最新要求继续同一任务。'
                if (current.execution_summary or {}).get('_superseded_by') else '已停止本轮准备，不再启动后续执行。')
        await self.repository.complete_turn(user_id,turn.id,answer,status='cancelled')
        await self.event_bus.publish(user_id,turn.conversation_id,turn.id,'answer_completed',{'content':answer,'status':'cancelled'})
        return await self.get_turn(user_id,turn.id)

    async def _record_revision_references(self,user_id,turn,run_id):
        ledger=self.harness.ledger
        if not hasattr(ledger,'latest_event_of_kind') or ledger.latest_event_of_kind(run_id,'revision_references'):
            return
        turn=await self.get_turn(user_id,turn.id)
        if not getattr(ledger,'artifact_root',None):return
        source=await ConversationService._nearest_revision_run(self,user_id,turn)
        if not source or not source.run_id:return
        original=self.harness.inspect(source.run_id)['task']
        current=ledger.run(run_id)['task']
        if any(str(value['user_id'])!=str(user_id) for value in (original,current)):
            raise ValueError('原任务文件无权访问')
        from agent_harness.validation.checks import reference_input_paths
        from agent_harness.artifacts.workspace import Workspace
        previous=reference_input_paths(Task.model_validate(original),ledger,source.run_id)
        area=Workspace(ledger.artifact_root(source.run_id))
        references={}
        from agent_harness.artifacts.document_tools import read_document
        for key,value in current.get('inputs',{}).items():
            if not key.startswith('prior-output/') or not key.endswith('.txt'):continue
            path=key[len('prior-output/'):-4]
            if path not in {item.get('path') for item in original.get('checks',[])} or not area.path(path).is_file():continue
            if area.path(path).suffix.lower() not in {'.docx','.xlsx','.pdf'}:continue
            digest=hashlib.sha256(value.encode()).hexdigest()
            if hashlib.sha256(read_document(area,path)['text'].encode()).hexdigest()==digest:references[key]=digest
        for check in original.get('checks',[]):
            path=check.get('path')
            if not path or path not in current.get('inputs',{}):continue
            if path in original.get('inputs',{}) and path not in previous:continue
            file=area.path(path)
            if not file.is_file() or file.stat().st_size>8_000_000:continue
            digest=hashlib.sha256(current['inputs'][path].encode('utf-8')).hexdigest()
            if hashlib.sha256(file.read_bytes()).hexdigest()==digest:references[path]=digest
        ledger.emit(run_id,'revision_references',source_run_id=source.run_id,inputs=references)
        from agent_harness.artifacts.computed_tables import inherit_table_computations
        inherit_table_computations(ledger,source.run_id,run_id,user_id,references)

    async def _carry_revision_archive(self,user_id,turn,run_id):
        turn=await self.get_turn(user_id,turn.id)
        if not getattr(self.harness.ledger,'artifact_root',None):
            return
        source=await ConversationService._nearest_revision_run(self,user_id,turn)
        if not source or not source.run_id:
            return
        detail=self.harness.inspect(source.run_id)
        if str(detail['task']['user_id'])!=str(user_id):
            raise ValueError('原任务文件无权访问')
        from agent_harness.tooling.file_server import carry_archive,carry_revision_drafts
        from agent_harness.artifacts.workspace import Workspace
        await asyncio.to_thread(carry_archive,Workspace(self.harness.ledger.artifact_root(source.run_id)),
                                Workspace(self.harness.ledger.artifact_root(run_id)))
        if hasattr(self.harness.ledger,'run'):
            history=await asyncio.to_thread(carry_revision_drafts,
                Workspace(self.harness.ledger.artifact_root(source.run_id)),
                Workspace(self.harness.ledger.artifact_root(run_id)),source.run_id,
                [item['path'] for item in delivered_artifacts(detail)])
            self.harness.ledger.emit(run_id,'revision_history',**history)
            from agent_harness.artifacts.document_tools import carry_binary_artifacts
            expected=[item['path'] for item in self.harness.ledger.run(run_id)['task']['checks'] if item.get('path')]
            copied=await asyncio.to_thread(carry_binary_artifacts,Workspace(self.harness.ledger.artifact_root(source.run_id)),
                Workspace(self.harness.ledger.artifact_root(run_id)),expected)
            if copied:self.harness.ledger.emit(run_id,'revision_binary_artifacts',source_run_id=source.run_id,artifacts=copied)

    async def _await_required_confirmation(self, user_id, turn, task):
        # A routed decision, planned task or restored frozen task can be stale.
        # Always use the latest owned turn before either Run creation path.
        current = await self.get_turn(user_id, turn.id)
        planned_version = (turn.execution_summary or {}).get('requirements_version', 1)
        current_version = (current.execution_summary or {}).get('requirements_version', 1)
        if current.run_id or current_version != planned_version:
            return current
        summary = current.execution_summary or {}
        if any(item['kind']=='plan' for item in confirmation_items(current)):
            snapshot=task.model_dump(mode='json',by_alias=True)
            frozen=summary.get('_request_task')
            if frozen is None:
                await self.repository.freeze_task(user_id,turn.id,snapshot,summary.get('task_requirements') or {})
                current=await self.get_turn(user_id,turn.id)
                frozen=(current.execution_summary or {}).get('_request_task')
            if frozen != snapshot:
                raise ValueError('当前编译任务与审批计划不同，请根据最新要求重新规划。')
        item = next_confirmation(current)
        if item is None:
            return None
        await self.clarify_node({'user_id':str(user_id), 'turn_id':str(turn.id),
            'conversation_id':str(turn.conversation_id), 'clarification_question':item['question']})
        return await self.get_turn(user_id,turn.id)

    async def _execute_submitted_task(self, user_id, turn, task):
        '创建与执行由应用负责，不依赖 HTTP 协程。'
        if await self._intake_superseded(user_id,turn):
            return await self._cancel_superseded_intake(user_id,turn)
        try:
            async with self._control_locks.setdefault(turn.id, asyncio.Lock()):
                if await self._intake_superseded(user_id,turn):
                    return await self._cancel_superseded_intake(user_id,turn)
                waiting = await self._await_required_confirmation(user_id,turn,task)
                if waiting is not None:
                    return waiting
                await self.repository.set_turn_route(user_id, turn.id, RouteDecision(
                    route='execute', reason='按你确认的任务要求执行', capability='generic_artifact'
                ), status='queued')
                run_id = await asyncio.to_thread(self.harness.create, task)
                await self._carry_revision_archive(user_id,turn,run_id)
                await self.repository.set_turn_run(user_id, turn.id, run_id, status='queued')
        except Exception as exc:
            answer = '任务未能启动，请检查资料和交付要求后重新提交。'
            await self.repository.complete_turn(user_id, turn.id, answer,
                status='failed', error=redact(str(exc)))
            await self.event_bus.publish(user_id, turn.conversation_id, turn.id, 'error',
                {'message': answer, 'error_type': type(exc).__name__})
            return await self.get_turn(user_id, turn.id)
        if await self._intake_superseded(user_id,turn):
            await asyncio.to_thread(self.harness.request_stop,run_id)
            return await self._finish_run(user_id,turn,run_id,inspect_only=True)
        return await self._finish_run(user_id, turn, run_id)

    async def wait(self, turn_id: UUID) -> None:
        await self.jobs.wait(str(turn_id))

    async def process_turn(self, user_id: UUID, turn_id: UUID, mode: RouteMode = "auto"):
        turn = await self.get_turn(user_id, turn_id)
        lock = self._locks.setdefault(turn.conversation_id, asyncio.Lock())
        async with lock:
            state = {
                "user_id": str(user_id), "conversation_id": str(turn.conversation_id),
                "turn_id": str(turn.id), "mode": mode, "question": self._clarified_question(turn),
            }
            config = {"configurable": {
                "thread_id": str(turn.conversation_id), "checkpoint_ns": "conversation"
            }}
            try:
                return await self.graph.ainvoke(state, config=config)
            except Exception as exc:
                return await self._failed_turn(state, exc)
            finally:
                self._stopped_turns.discard(turn_id)

    async def _failed_turn(self, state, exc):
        turn=await self.get_turn(UUID(state['user_id']),UUID(state['turn_id']))
        if await self._intake_superseded(UUID(state['user_id']),turn):
            return await self._cancel_superseded_intake(UUID(state['user_id']),turn)
        from agent_harness.validation.diagnostics import describe_failure
        failure = describe_failure(exc)
        message = failure['message'] + ' ' + failure['action']
        logger.exception('会话处理失败：turn=%s error_type=%s', state['turn_id'], type(exc).__name__)
        user_id, turn_id = UUID(state['user_id']), UUID(state['turn_id'])
        await self.repository.complete_turn(user_id, turn_id, message,
                                            status='failed', error=message)
        await self._answer_event(state, 'error',
                                 {**failure, 'message': message})
        return {**state, 'answer': message, 'status': 'failed'}

    async def resume_turn(
        self, user_id: UUID, conversation_id: UUID, turn_id: UUID, decision, *, requirements=None
    ):
        if requirements is not None:
            requirements = self._resolve_materials(user_id, requirements)
        turn = await self.repository.get_owned_turn(user_id, turn_id, conversation_id)
        if turn is not None:
            check_submission(turn,decision)
        if turn is not None and not turn.run_id and turn.status == 'waiting':
            pending = (turn.execution_summary or {}).get('pending_input')
            answer = decision.get(pending['id']) if pending and isinstance(decision, dict) else None
            if not isinstance(answer, str) or not answer.strip() or len(answer) > 20000:
                raise TurnNotFound('未找到待答问题或有效答复')
            await self.jobs.wait(str(turn.id))
            kwargs = {'requirements':requirements} if requirements is not None else {}
            claimed = await self.repository.consume_clarification(
                user_id, conversation_id, turn_id, pending['id'], answer, **kwargs)
            if claimed is None:
                if pending.get('confirmation_id'):
                    latest = await self.repository.get_owned_turn(user_id,turn_id,conversation_id)
                    if latest is not None:
                        check_submission(latest,decision)
                    raise ConfirmationError('confirmation_stale','待确认事项已更新。')
                raise TurnNotFound('待答问题已处理')
            if claimed.status=='cancelled' and (claimed.execution_summary or {}).get('confirmation_denial'):
                await self.event_bus.publish(user_id,conversation_id,turn_id,'answer_completed',
                    {'content':claimed.answer,'status':'cancelled'})
                return claimed
            async def notify_resumption():
                await self.event_bus.publish(user_id, conversation_id, turn_id, 'human_response',
                    {'request_id': pending['id'], 'request_type':('action_confirmation' if pending.get('confirmation_kind') in {'action','plan'} else 'question'), 'question': pending['value']['question'], 'decision': answer})
                await self.event_bus.publish(user_id, conversation_id, turn_id, 'clarification_resumed', {})
                await self._progress({'user_id':str(user_id),'conversation_id':str(conversation_id),'turn_id':str(turn_id)},
                    'human_input', 'completed', '已收到人工补充', '确认问题：' + pending['value']['question'] + '\n你的补充：' + answer)
                if requirements is not None:
                    await self._progress({'user_id':str(user_id),'conversation_id':str(conversation_id),'turn_id':str(turn_id)},
                        'requirements', 'completed', '补充要求已应用',
                        '保留原目标并更新资料与交付约束。新增或更新资料：' +
                        ('、'.join(requirements.inputs) or '无') + '。继续处理同一任务。')
            async def continue_intake():
                # 状态认领已持久化。通知发生临时故障时，
                # 不能阻止调度实际继续任务。
                try:
                    await notify_resumption()
                except Exception as exc:
                    logger.warning('恢复通知失败：turn=%s error_type=%s', turn_id, type(exc).__name__)
                return await self._continue_claimed_intake(user_id, claimed)
            self.jobs.start_once(str(turn.id), continue_intake)
            return claimed
        if requirements is not None:
            raise ValueError('变更已冻结的运行需要明确发起修订')
        if turn is None or not turn.run_id or turn.status != "waiting":
            raise TurnNotFound('未找到等待中的轮次')
        # 上一任务释放槽位前就可能发布等待状态。
        # 不能让 start_once 静默丢弃新提交的决策。
        await self.jobs.wait(str(turn.id))
        async with self._resume_locks.setdefault(turn.id, asyncio.Lock()):
            current = self.jobs.tasks.get(str(turn.id))
            if current is not None and not current.done():
                raise TurnNotFound('恢复操作正在进行')
            turn = await self.repository.get_owned_turn(user_id, turn_id, conversation_id)
            if turn is None or turn.status != 'waiting' or not turn.run_id:
                raise TurnNotFound('等待中的轮次已处理')
            latest = getattr(self.harness.ledger, 'latest_event_of_kind', None)
            if latest:
                pending = (latest(turn.run_id, 'interrupt') or {}).get('data', {}).get('requests', [])
                choices = decision if isinstance(decision, dict) else {pending[0]['id']:decision} if len(pending)==1 else {}
                if not choices or not set(choices).issubset({item['id'] for item in pending}):
                    raise ValueError('答复不属于当前等待问题')
                for item in pending:
                    if item['id'] not in choices: continue
                    choice = choices[item['id']]
                    kind = item.get('value',{}).get('type','question')
                    allowed = {'approve','reject'} if kind.endswith('approval') else {'retry','skip'} if kind=='uncertain_execution' else {'retry','stop'} if kind=='review_retry' else None
                    if (allowed is not None and choice not in allowed) or not isinstance(choice,str) or not choice.strip() or len(choice)>20000:
                        raise ValueError('人工答复格式不正确')
                decision = choices
            if hasattr(self.repository, 'claim_run_resume'):
                turn = await self.repository.claim_run_resume(user_id, conversation_id, turn.id, decision)
            else:  # 注入的单元仓储保留已有契约。
                turn = await self.repository.set_turn_run(user_id, turn.id, turn.run_id, status='queued')
            if turn is None:
                raise TurnNotFound('等待中的轮次已不可用')
            self.jobs.start_once(str(turn.id),
                lambda: self._finish_run(user_id, turn, turn.run_id, resume=True, decision=decision))
            return turn

    async def _continue_claimed_intake(self, user_id, turn):
        '使用持久化的答复和要求，重启后亦然。'
        summary = turn.execution_summary or {}
        if summary.get('_request_requirements'):
            answers = summary.get('_clarification_answers', [])
            if summary.get('revision_of') and answers and answers[-1]['question'].startswith(WITHDRAWAL_QUESTION):
                return await self._drain_revision_and_start(user_id, turn)
            return await self._process_task_intake(user_id, turn)
        return await self.process_turn(user_id, turn.id)

    async def route_node(self, state):
        user_id, turn_id = UUID(state["user_id"]), UUID(state["turn_id"])
        conversation_id = UUID(state["conversation_id"])
        turn = await self.get_turn(user_id, turn_id)
        await self._progress(state, 'route', 'started', '整理当前请求',
                             '正在读取会话上下文并按所选模式处理。')
        context = await self.context_builder.build(
            user_id, conversation_id, state["question"]
        )
        await self._context_progress(state, context)
        confirmation = next_confirmation(turn)
        if state["mode"] == "chat":
            decision = RouteDecision(route="respond", reason="用户选择交流模式")
        elif confirmation is not None:
            decision = RouteDecision(route='clarify', reason='用户要求执行前确认',
                                     clarification_question=confirmation['prompt'][:1000])
        elif any(item['kind']=='plan' and item['status']=='pending' for item in confirmation_items(turn)):
            decision = RouteDecision(route='execute',reason='先拟定待批准的任务计划',capability='generic_artifact')
        elif self._literal_file_request(state["question"]):
            decision = RouteDecision(
                route="execute", reason="文件名和精确内容已明确",
                capability="generic_artifact",
            )
        else:
            decision = await self.classifier.classify(
                message=state["question"], mode=state["mode"], context=context,
                available_capabilities=self.capabilities.names, active_run=context.active_run,
            )
        decision,context=await self._recheck_linked_material_clarification(
            user_id,turn,state['question'],decision,context,state['mode'],self.capabilities.names)
        if (decision.route == "execute" and self.uses_default_request_builder
                and (decision.capability != "generic_artifact" or self._literal_file_request(state["question"]))):
            try:
                request = self._default_request(decision.capability, state["question"])
                self.capabilities.get(decision.capability).compile(request, user_id)
            except IncompleteCapabilityInput:
                if (decision.capability == "shopping_comparison"
                        and "generic_artifact" in self.capabilities.names):
                    # 专用比较需要 URL。内联引用和上传的业务数据
                    # 属于通用分析，其执行者可以询问真正缺失的信息。
                    # 缺失信息应在实际需要时由执行者请求。
                    decision = decision.model_copy(update={
                        "capability": "generic_artifact",
                        "reason": "使用通用任务分析处理当前比较要求",
                    })
                else:
                    missing = (
                        "delivery_files_and_verification_requirements"
                        if decision.capability == "generic_artifact" else "候选商品链接"
                    )
                    decision = RouteDecision(
                        route="clarify", reason="执行任务需要补充结构化输入",
                        missing_fields=[missing],
                    )
        if await self._intake_superseded(user_id,turn):
            result=await self._cancel_superseded_intake(user_id,turn)
            return {'route':'respond','answer':result.answer,'status':'cancelled'}
        status = "clarifying" if decision.route == "clarify" else "running"
        routed_turn = await self.repository.set_turn_route(user_id, turn_id, decision, status=status)
        writes = await self.memory_service.process(user_id, turn, state["question"])
        await self.event_bus.publish(
            user_id, conversation_id, turn_id, "route_decision",
            {
                "route": decision.route, "reason": decision.reason,
                "task_of":(routed_turn.execution_summary or {}).get("task_of"),
                "capability": decision.capability,
                "missing_fields": decision.missing_fields,
            },
        )
        await self._progress(state, 'route', 'completed', '已确定处理方式', {'execute':'根据当前目标开展工作。','respond':'根据当前问题进行交流。','clarify':'执行前需要确认一项关键要求。','continue':'继续处理当前未完成的任务。'}[decision.route])
        return {
            "route": decision.route, "route_reason": decision.reason,
            "capability": decision.capability,
            "missing_fields": decision.missing_fields,
            "clarification_question": decision.clarification_question,
            "task_turn_id": decision.task_turn_id,
            "context": context.model_dump(mode="json"),
            "memory_confirmation": self._memory_confirmation(writes),
        }

    @staticmethod
    def _memory_confirmation(writes):
        return ('已保存到你的偏好与长期记忆：' + '；'.join(item.value for item in writes)
                + '。可在“偏好与长期记忆”中修改或删除。') if writes else ''

    async def respond_node(self, state):
        turn=await self.get_turn(UUID(state['user_id']),UUID(state['turn_id']))
        if await self._intake_superseded(UUID(state['user_id']),turn):
            result=await self._cancel_superseded_intake(UUID(state['user_id']),turn)
            return {'answer':result.answer,'status':'cancelled'}
        if state.get('memory_confirmation'):
            answer = state['memory_confirmation']
            await self._answer_event(state, 'answer_delta', {'content': answer})
            await self._progress(state, 'memory', 'completed', '偏好记忆已保存',
                                 '仓储写入成功；保存确认来自实际回执。')
            await self._complete(state, answer, 'succeeded')
            return {'answer': answer, 'status': 'succeeded'}
        context = ConversationContext.model_validate(state["context"])
        if context.current_work and context.current_work.run_id and hasattr(self.harness.ledger,'run_for_user'):
            from agent_harness.tasks.work_state import work_reply_state,reply_context
            work=work_reply_state(self.harness.ledger,context.current_work.run_id,state['user_id'])
            if work is not None:context=reply_context(context,work,supplied_paths=(turn.execution_summary or {}).get('_supplied_input_paths',[]))
        await self._progress(state, 'respond', 'started', '正在生成回复',
                             '根据当前问题和参考资料生成回复；需要时查询公开来源，并记录实际结果。')
        research_count = 0
        result = self.responder(context, state["question"])
        if inspect.isawaitable(result):
            result = await result
        turn=await self.get_turn(UUID(state['user_id']),UUID(state['turn_id']))
        if await self._intake_superseded(UUID(state['user_id']),turn):
            stopped=await self._cancel_superseded_intake(UUID(state['user_id']),turn)
            return {'answer':stopped.answer,'status':'cancelled'}
        if hasattr(result, "__aiter__"):
            parts = []
            async for chunk in result:
                if UUID(state['turn_id']) in self._stopped_turns:
                    turn=await self.get_turn(UUID(state['user_id']),UUID(state['turn_id']))
                    stopped=await self._cancel_superseded_intake(UUID(state['user_id']),turn)
                    return {'answer':stopped.answer,'status':'cancelled'}
                if isinstance(chunk, dict) and chunk.get('stage') == 'research':
                    if chunk.get('status') == 'started':
                        research_count += 1
                    await self._progress(state, chunk['stage'], chunk['status'],
                        chunk['title'], chunk['detail'], operation_id=chunk.get('operation_id'),
                        sources=chunk.get('sources', []))
                    continue
                text = str(chunk)
                parts.append(text)
                await self._answer_event(state, "answer_delta", {"content": text})
            answer = "".join(parts)
        else:
            answer = str(result)
            await self._answer_event(state, "answer_delta", {"content": answer})
        await self._progress(state, 'respond', 'completed', '回复已生成',
                             (f'本轮交流回复已生成；发起 {research_count} 次只读查询，'
                              '来源是否可用请查看对应查询结果。未执行文件交付或验收。'
                              if research_count else '本轮交流回复已生成；未调用工具或浏览器查询。'))
        await self._complete(state, answer, "succeeded")
        return {"answer": answer, "status": "succeeded"}

    async def clarify_node(self, state):
        turn=await self.get_turn(UUID(state['user_id']),UUID(state['turn_id']))
        if await self._intake_superseded(UUID(state['user_id']),turn):
            result=await self._cancel_superseded_intake(UUID(state['user_id']),turn)
            return {'answer':result.answer,'status':'cancelled'}
        await self._progress(state, 'clarify', 'started', '整理待补充要求',
                             '当前信息不足以确定执行要求，正在列出需要补充的内容。')
        fields = state.get("missing_fields") or []
        questions = {
            'budget':'你的预算范围大约是多少？',
            'delivery_files_and_verification_requirements':'你希望得到什么结果，例如分析报告、汇总表或整理后的明细？可以直接描述用途，不必指定文件名或填写复核配置。',
            'capability':'你希望我具体完成哪项工作，最终结果用于什么场景？',
            'active_run':'当前没有正在执行的任务。你想重新处理前面哪项工作？',
            '候选商品链接':'你已有候选商品，还是希望我先查找合适的选项？',
            '交付文件或具体任务目标':'你希望得到什么结果，或者解决哪个具体问题？',
        }
        confirmation = next_confirmation(turn)
        question = confirmation['question'] if confirmation else state.get('clarification_question','').strip()
        # 技术标识符留在内部，绝不拼接任意模型键。
        if confirmation or question and not re.search(r'\b[a-zA-Z]+(?:_[a-zA-Z]+)+\b',question):
            answer=question
        else:
            items=list(dict.fromkeys(questions[field] for field in fields if field in questions))
            answer='\n\n'.join(items) if items else '为了继续处理，请说明你希望得到的具体结果，以及目前还没有确定的关键条件。'
        await self._answer_event(state, "answer_delta", {"content": answer})
        await self._progress(state, 'clarify', 'completed', '已列出待补充要求',
                             '请根据回复补充信息；本阶段未调用执行工具或浏览器查询。')
        items = confirmation_items(turn)
        pending = {'id': str(uuid4()), 'value': {'type': 'question', 'question': answer}}
        summary = {'pending_input':pending}
        if confirmation:
            pending['confirmation_id'] = confirmation['id']
            pending['requirements_version'] = confirmation['version']
            pending['confirmation_kind'] = confirmation['kind']
            if confirmation.get('action_scope'):
                pending['action_scope'] = confirmation['action_scope']
            if confirmation.get('plan_digest'):
                pending['plan_digest'] = confirmation['plan_digest']
                pending['value']['plan'] = confirmation['plan']
            summary['_confirmation_items'] = items
        await self.repository.complete_turn(UUID(state['user_id']), UUID(state['turn_id']),
            answer, status='waiting', execution_summary=summary)
        await self._answer_event(state, 'clarification_waiting', {'content': answer, 'pending_input': pending})
        return {'answer': answer, 'status': 'waiting'}

    def _run_human_inputs(self, run_id):
        return [{'question':str(event['data'].get('question', '')),
                 'answer':str(event['data'].get('decision', ''))}
                for event in (self.harness.ledger.context_events(run_id) if hasattr(self.harness.ledger,'context_events') else self.harness.ledger.events(run_id))
                if event['type'] == 'human_response'
                and event['data'].get('request_type') == 'question']

    def _revision_question(self, turn):
        objective = self._clarified_question(turn)
        # 即使最新交付投影尚未写入，也应读取账本。
        # 审批或恢复选择属于控制决策，不是业务事实。
        answers = self._run_human_inputs(turn.run_id) if turn.run_id else []
        receipt = (turn.execution_summary or {}).get('_run_resume', {}).get('decision')
        latest = getattr(self.harness.ledger, 'latest_event_of_kind', None)
        if turn.run_id and isinstance(receipt, dict) and latest:
            pending = (latest(turn.run_id, 'interrupt') or {}).get('data', {}).get('requests', [])
            for item in pending:
                value = item.get('value', {})
                if value.get('type') == 'question' and item['id'] in receipt:
                    answer = {'question':str(value.get('question','')), 'answer':str(receipt[item['id']])}
                    if answer not in answers:
                        answers.append(answer)
        return objective + ''.join(
            '\n\n人工补充（执行期间）：\n问题：' + item['question'] + '\n答复：' + item['answer']
            for item in answers)

    @staticmethod
    def _clarified_question(turn):
        answers = (turn.execution_summary or {}).get('_clarification_answers', [])
        objective = ((turn.execution_summary or {}).get('_request_requirements') or {}).get('objective') or turn.question
        for item in answers:
            block = ('\n\n人工补充（针对当前任务）：\n问题：' + item['question']
                     + '\n答复：' + item['answer'])
            if block not in objective:
                objective += block
        return objective

    async def execute_node(self, state):
        user_id = UUID(state["user_id"])
        current=await self.get_turn(user_id,UUID(state['turn_id']))
        if await self._intake_superseded(user_id,current):
            result=await self._cancel_superseded_intake(user_id,current)
            return {'answer':result.answer,'status':'cancelled'}
        if (state["capability"] == "generic_artifact" and self.uses_default_request_builder
                and not self._literal_file_request(state["question"])):
            turn = await self.get_turn(user_id, UUID(state["turn_id"]))
            requirements = TaskRequirements(objective=state["question"], mode='task')
            source_id = state.get('task_turn_id') or (turn.execution_summary or {}).get('task_of', {}).get('turn_id')
            if source_id:
                source = await self.repository.get_owned_turn(user_id, UUID(source_id), turn.conversation_id)
                if source and source.turn_number < turn.turn_number:
                    root = (source.execution_summary or {}).get('task_of') or {'turn_id':str(source.id)}
                    # 根轮次可能早于冻结任务要求；应继承最近的当前用户修订，
                    # 包括其中已确认的人工答复。
                    family = [item for item in await self.repository.list_owned_turns(user_id, turn.conversation_id)
                        if item.turn_number < turn.turn_number and
                        ((item.execution_summary or {}).get('task_of') or {'turn_id':str(item.id)})['turn_id'] == root['turn_id']]
                    source = max((item for item in family if (item.execution_summary or {}).get('_request_requirements')),
                        key=lambda item:item.turn_number, default=source)
                    old = (source.execution_summary or {}).get('_request_requirements', {})
                    requirements = TaskRequirements.model_validate({**old, 'mode':'task',
                        'inputs':self._carry_revision_artifacts(user_id,source,old.get('inputs',{})) if source.run_id else old.get('inputs',{}),
                        'objective':self._revision_question(source) + ''.join(
                            '\n\n后续人工补充：\n问题：' + answer['question'] + '\n答复：' + answer['answer']
                            for item in sorted(family,key=lambda item:item.turn_number) if item.turn_number > source.turn_number
                            for answer in (item.execution_summary or {}).get('_clarification_answers', []))
                            + '\n\n当前任务更新：' + state['question']})
                    # 启动运行前先持久化关联，确保重新加载后进展
                    # 仍属于同一工作。
                    await self.repository.set_turn_route(user_id, turn.id, RouteDecision(
                        route='execute', reason=state['route_reason'], capability='generic_artifact',
                        task_turn_id=str(source.id)), status='running')
            await self.repository.update_intake(user_id, turn.id,
                requirements.model_dump(mode='json'), self._public_requirements(requirements))
            turn = await self.get_turn(user_id, turn.id)
            # process_turn 已持有会话锁。在此处调用包装器
            # 会导致图的执行分支死锁。
            await self._process_task_intake_body(user_id, turn)
            result = await self.get_turn(user_id, turn.id)
            return {'run_id':result.run_id, 'answer':result.answer, 'status':result.status}
        capability = self.capabilities.get(state["capability"])
        request = self.capability_request_builder(state["capability"], state["question"])
        task = capability.compile(request, user_id)
        context = ConversationContext.model_validate(state['context'])
        task = self._with_user_memory(task, context)
        turn = await self.get_turn(user_id, UUID(state["turn_id"]))
        async with self._control_locks.setdefault(turn.id, asyncio.Lock()):
            if await self._intake_superseded(user_id,turn):
                result=await self._cancel_superseded_intake(user_id,turn)
                return {'answer':result.answer,'status':'cancelled'}
            waiting = await self._await_required_confirmation(user_id,turn,task)
            if waiting is not None:
                return {'status':waiting.status,'answer':waiting.answer}
            run_id = self.harness.create(task)
            await self.repository.set_turn_run(user_id, turn.id, run_id, status="queued")
        result = await self._finish_run(user_id, turn, run_id)
        return {"run_id": run_id, "answer": result.answer, "status": result.status}

    async def continue_node(self, state):
        user_id = UUID(state["user_id"])
        turn = await self.get_turn(user_id, UUID(state["turn_id"]))
        active = ConversationContext.model_validate(state["context"]).active_run
        if active is None:
            raise TurnNotFound('未找到活跃运行')
        await self.repository.set_turn_run(user_id, turn.id, active.run_id, status="running")
        result = await self._finish_run(
            user_id, turn, active.run_id, resume=True, decision=state["question"]
        )
        return {"run_id": active.run_id, "answer": result.answer, "status": result.status}

    async def finalize_node(self, state):
        return {"status": state.get("status", "failed")}

    def _default_request(self, capability: str, question: str):
        if capability in {"shopping_research", "shopping_comparison"}:
            quantity_match = re.search(r"(?<!\d)(\d{1,5})\s*(?:件|个|条|台|款)", question)
            quantity = int(quantity_match.group(1)) if quantity_match else 1
            link_pattern = r"https?://[^\s<>\"'，。；！？）】》]+"
            links = [url.rstrip(".,;!?)]}，。；！？）】》") for url in re.findall(
                link_pattern, question
            )]
            query = re.sub(link_pattern, "[候选链接]", question)
            return ShoppingRequest(query=query, quantity=quantity, sources=links)
        if capability == "generic_artifact":
            request = self._literal_file_request(question)
            if request is not None:
                return request
            raise IncompleteCapabilityInput('必须提供 acceptance_checks')
        raise IncompleteCapabilityInput('能力输入不完整')

    @staticmethod
    def _literal_file_request(question: str) -> GenericArtifactRequest | None:
        '仅编译含义明确的单文件原文任务，不使用模型猜测的检查条件。'
        match = _LITERAL_FILE_TASK.fullmatch(question)
        if match is None:
            return None
        path, content = match.group("path", "content")
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
        return GenericArtifactRequest(
            objective=f"{question}\n将 {path} 写成 UTF-8 字节 {content}，不要添加换行或其他内容。",
            acceptance_checks=[
                Check(kind="exists", path=path),
                Check(kind="sha256", path=path, expected=digest),
            ],
        )

    async def _finish_run(self, user_id, turn, run_id, *, resume=False, decision=None, inspect_only=False):
        if not inspect_only:
            await self._record_revision_references(user_id,turn,run_id)
        await self.repository.set_turn_run(user_id, turn.id, run_id, status="running")
        execution_error = None
        cursor = await self.repository.last_projected_run_event_id(
            user_id, turn.conversation_id, run_id
        )

        async def execute():
            if inspect_only:
                return self.harness.inspect(run_id)
            if resume and decision is not None:
                from agent_harness.tasks.work_state import synchronize_human_state
                await synchronize_human_state(self.harness,self.requirements_provider,user_id,run_id,decision)
            if hasattr(self.harness, "aexecute"):
                return await self.harness.aexecute(
                    run_id, resume=resume, decision=decision, executor=self.executor
                )
            loop = asyncio.get_running_loop()
            context = contextvars.copy_context()
            return await loop.run_in_executor(
                self.executor,
                lambda: context.run(
                    self.harness.execute, run_id, resume=resume, decision=decision
                ),
            )

        execution = asyncio.create_task(execute())
        while not execution.done():
            try:
                cursor = await self.projector.project_run_events(
                    user_id, turn.conversation_id, turn.id, run_id, after=cursor
                )
            except Exception as exc:
                logger.warning(
                    "会话事件投影将重试：run=%s，error_type=%s",
                    run_id, type(exc).__name__,
                )
            try:
                await asyncio.wait_for(
                    asyncio.shield(execution), timeout=self.projection_poll_seconds
                )
            except TimeoutError:
                pass
            except Exception:
                # 下方处理已完成执行，确保轮次仍能获得
                # 终态和交付事件。
                pass
        approval_rejected = False
        try:
            await execution
        except Exception as exc:
            from agent_harness.validation.diagnostics import describe_failure
            failure=describe_failure(exc)
            approval_rejected = isinstance(exc, ToolApprovalRejected)
            execution_error=redact(str(exc)) if approval_rejected else failure['message']+' '+failure['action']
        # 最终事件重放尽力执行。数据库或事件存储临时故障，
        # 不能导致 Harness 已停止后，持久化轮次仍永远停留在
        # running 状态。
        try:
            await self.projector.project_run_events(
                user_id, turn.conversation_id, turn.id, run_id, after=cursor
            )
        except Exception as exc:
            logger.warning(
                "会话最终事件投影失败，仍按 Harness 状态收口：run=%s，error_type=%s",
                run_id, type(exc).__name__,
            )
        try:
            inspected = self.harness.inspect(run_id)
        except Exception as exc:
            execution_error = execution_error or redact(str(exc))
            inspected = {"run_id": run_id, "status": "failed", "artifacts": []}
        run_status = inspected["status"]
        status = {
            "succeeded": "succeeded", "waiting": "waiting",
            "failed": "failed", "failed_acceptance": "failed",
            'cancelled': 'cancelled',
        }.get(run_status, "failed")
        answer = run_delivery(inspected, rejected=approval_rejected or
                              self._run_rejected(run_id))
        artifacts = accepted_artifacts(inspected) if status == 'succeeded' else delivered_artifacts(inspected)
        try:
            human_answers = self._run_human_inputs(run_id)
        except Exception as exc:
            human_answers = (turn.execution_summary or {}).get('_human_inputs', [])
            logger.warning('人工输入投影不可用：run=%s error_type=%s', run_id, type(exc).__name__)
        saved = await self.repository.complete_turn(
            user_id,
            turn.id,
            answer,
            status=status,
            execution_summary={
                "run_id": run_id, "status": run_status,
                "artifacts": artifacts,
                "error": execution_error, "_human_inputs": human_answers,
                "review_retryable":inspected.get('review_retryable',False),
            },
            error=execution_error,
        )
        await self.event_bus.publish(
            user_id, turn.conversation_id, turn.id, "delivery",
            {"content": answer, "run_id": run_id, "status": run_status,
             "turn_status":status,"review_retryable":inspected.get('review_retryable',False),
             "artifacts": artifacts},
        )
        if status == "succeeded":
            await self._project_research(user_id, turn.conversation_id, turn.id, run_id)
        return saved

    async def _project_research(self, user_id, conversation_id, turn_id, run_id) -> None:
        '记录可重试的投影结果，不改变已验证的运行事实。'
        if self.research_projector is None:
            return
        try:
            result = await self.research_projector.project_succeeded_run(
                user_id, conversation_id, turn_id, run_id
            )
        except Exception as exc:
            logger.warning(
                "研究结果投影失败，可在启动恢复时重试：run=%s，error_type=%s",
                run_id, type(exc).__name__,
            )
            await self.event_bus.publish(
                user_id, conversation_id, turn_id, "research_projection_failed",
                {"error_type": type(exc).__name__},
            )
            return
        await self.event_bus.publish(
            user_id, conversation_id, turn_id, "research_projected",
            {"result": result},
        )

    async def _answer_event(self, state, kind, payload):
        await self.event_bus.publish(
            UUID(state["user_id"]), UUID(state["conversation_id"]),
            UUID(state["turn_id"]), kind, payload,
        )

    async def _progress(self, state, stage, status, title, detail, **metadata):
        payload = {'stage': stage, 'status': status, 'title': title, 'detail': detail,
                   'at': datetime.now(UTC).isoformat(), **metadata}
        user_id, turn_id = UUID(state['user_id']), UUID(state['turn_id'])
        await self.repository.append_turn_progress(user_id, turn_id, payload)
        await self._answer_event(state, 'conversation_progress', payload)

    async def _context_progress(self, state, context, full_inputs=None):
        inputs = full_inputs or context.attachments
        truncated = [path for path, content in inputs.items()
                     if len(context.attachments.get(path, '')) < len(content)]
        detail = (f'已提供 {len(context.recent_turns)} 轮近期交流、'
                  f'{len(context.memories)} 条偏好记忆和 {len(context.attachments)} 份参考资料作为回复上下文。')
        if truncated:
            detail += '较长资料仅提供有限文本片段。'
        await self._progress(state, 'context', 'completed', '参考上下文已准备', detail,
            input_files=list(inputs), truncated_files=truncated,
            memory_count=len(context.memories), recent_turn_count=len(context.recent_turns))

    async def _complete(self, state, answer: str, status: str):
        turn=await self.get_turn(UUID(state['user_id']),UUID(state['turn_id']))
        if await self._intake_superseded(UUID(state['user_id']),turn):
            await self._cancel_superseded_intake(UUID(state['user_id']),turn)
            return
        await self.repository.complete_turn(
            UUID(state["user_id"]), UUID(state["turn_id"]), answer, status=status
        )
        await self._answer_event(state, "answer_completed", {"status": status, "content": answer})
