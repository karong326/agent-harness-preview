"""对会话业务表提供事务化、按所属用户隔离的操作。

认证与 API 层向涉及所属用户的方法传入已验证的用户 UUID；查询通过会话所属用户关联，并统一隐藏软删除记录。分配轮次时锁定会话，运行事件投影保持幂等，写入记忆时先锁定用户再创建版本。任务一的 Database 负责会话连接，models 负责元数据，后续服务协调流式传输与检查点。"""
from __future__ import annotations

from uuid import UUID

from sqlalchemy import UniqueConstraint, delete, exists, func, inspect, or_, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from agent_harness.conversations.contracts import JsonObject, TurnStatus
from agent_harness.conversations.models import (
    Base,
    ChatTurn,
    Conversation,
    ConversationEvent,
    User,
    UserMemory,
    utc_now,
)
from agent_harness.infrastructure.database import Database
from agent_harness.research import models as research_models
from agent_harness.infrastructure.storage import redact

# 导入调研模型会将其表注册到共享业务元数据。
_ = research_models


async def initialize_conversation_schema(
    database: Database, *, require_dedicated: bool = False, upgrade_research: bool = False,
    upgrade_account_memory: bool = False
) -> None:
    """初始化专用空数据库，或验证已有兼容结构。

启动时绝不能静默向无关数据库添加 Harness 表，也不能接管不完整的旧结构。已有结构变更必须明确迁移。仅显式 upgrade_research 路径可以向已验证完整的旧会话结构添加五张调研表；启动检查始终严格。"""
    expected = set(Base.metadata.tables)
    research_tables = {"research_tasks", "product_candidates", "evidence_sources",
                       "price_observations", "purchase_reports"}
    checkpoint_columns = {
        "checkpoints": {"thread_id", "checkpoint_ns", "checkpoint_id", "checkpoint", "metadata"},
        "checkpoint_blobs": {"thread_id", "checkpoint_ns", "channel", "version", "blob"},
        "checkpoint_writes": {"thread_id", "checkpoint_ns", "checkpoint_id", "task_id", "idx", "blob"},
        "checkpoint_migrations": {"v"},
    }
    checkpoint_tables = set(checkpoint_columns)
    checkpoint_primary_keys = {
        "checkpoints": {"thread_id", "checkpoint_ns", "checkpoint_id"},
        "checkpoint_blobs": {"thread_id", "checkpoint_ns", "channel", "version"},
        "checkpoint_writes": {"thread_id", "checkpoint_ns", "checkpoint_id", "task_id", "idx"},
        "checkpoint_migrations": {"v"},
    }

    def verify_existing(connection) -> None:
        inspector = inspect(connection)
        if require_dedicated:
            if inspector.get_view_names():
                raise ValueError('会话服务需要专用数据库')
            for schema in inspector.get_schema_names():
                if schema == inspector.default_schema_name or schema in {"information_schema", "temp"}:
                    continue
                if schema.startswith("pg_"):
                    continue
                if inspector.get_table_names(schema=schema) or inspector.get_view_names(schema=schema):
                    raise ValueError('会话服务需要专用数据库')
        existing = set(inspector.get_table_names())
        if existing - expected - checkpoint_tables:
            raise ValueError('会话服务需要专用数据库')
        business = existing & expected
        if existing and not business:
            raise ValueError('结构不兼容：存在检查点表但缺少会话表')
        found_checkpoints = existing & checkpoint_tables
        if found_checkpoints and found_checkpoints != checkpoint_tables:
            raise ValueError('结构不兼容：检查点表不完整')
        for table_name in found_checkpoints:
            columns = {item["name"] for item in inspector.get_columns(table_name)}
            if checkpoint_columns[table_name] - columns:
                raise ValueError(f"结构不兼容：检查点字段不同，表为 {table_name}")
            actual_pk = set(inspector.get_pk_constraint(table_name).get("constrained_columns") or [])
            if actual_pk != checkpoint_primary_keys[table_name]:
                raise ValueError(f"结构不兼容：检查点主键不同，表为 {table_name}")
        if business and business != expected:
            if not (upgrade_research and business == expected - research_tables):
                raise ValueError('结构不兼容：缺少会话表；对于完整旧会话结构，请使用 migrate-research')
        for table_name in business:
            model_table = Base.metadata.tables[table_name]
            actual_columns = {item["name"]: item for item in inspector.get_columns(table_name)}
            required_columns = set(model_table.columns.keys())
            if required_columns - actual_columns.keys():
                raise ValueError(f"结构不兼容：表缺少字段：{table_name}")
            if table_name == "user_memories" and not actual_columns["source_turn_id"]["nullable"]:
                if not upgrade_account_memory and not upgrade_research:
                    raise ValueError('结构不兼容：请使用 migrate-account-memory 启用手动记忆')
                if upgrade_account_memory and connection.dialect.name != "postgresql":
                    raise ValueError('migrate-account-memory 需要 PostgreSQL')
            for name, model_column in model_table.columns.items():
                expected_type = model_column.type.compile(dialect=connection.dialect)
                actual_type = actual_columns[name]["type"].compile(dialect=connection.dialect)
                if expected_type.upper() != actual_type.upper():
                    raise ValueError(f"结构不兼容：字段类型不同：{table_name}.{name}")
            actual_pk = set(inspector.get_pk_constraint(table_name).get("constrained_columns") or [])
            expected_pk = {column.name for column in model_table.primary_key.columns}
            if actual_pk != expected_pk:
                raise ValueError(f"结构不兼容：主键不同，表为 {table_name}")
            actual_fk = {
                (tuple(item["constrained_columns"]), item["referred_table"], tuple(item["referred_columns"]))
                for item in inspector.get_foreign_keys(table_name)
            }
            expected_fk = {
                ((column.name,), key.column.table.name, (key.column.name,))
                for column in model_table.columns for key in column.foreign_keys
            }
            if not expected_fk.issubset(actual_fk):
                raise ValueError(f"结构不兼容：外键不同，表为 {table_name}")
            actual_unique = {
                frozenset(item["column_names"])
                for item in inspector.get_unique_constraints(table_name)
            }
            expected_unique = {
                frozenset(constraint.columns.keys())
                for constraint in model_table.constraints
                if isinstance(constraint, UniqueConstraint)
            }
            if not expected_unique.issubset(actual_unique):
                raise ValueError(f"结构不兼容：唯一约束不同，表为 {table_name}")

    async with database.engine.begin() as connection:
        await connection.run_sync(verify_existing)
        if upgrade_account_memory:
            if connection.dialect.name != "postgresql":
                raise ValueError('migrate-account-memory 需要 PostgreSQL')
            # 此前已验证所有现有表及所属用户约束。
            existing = await connection.run_sync(lambda c: inspect(c).get_table_names())
            if "user_memories" not in existing:
                raise ValueError('migrate-account-memory 需要已有兼容结构')
            await connection.execute(text("ALTER TABLE user_memories ALTER COLUMN source_turn_id DROP NOT NULL"))
        await connection.run_sync(Base.metadata.create_all)


class ConversationRepository:
    '为同一应用的会话数据协调短事务。'

    def __init__(self, database: Database):
        self.database = database

    async def get_user(self, user_id):
        async with self.database.session() as session:
            return await session.get(User, user_id)

    async def list_access_users(self, offset=0, limit=50):
        async with self.database.session() as session:
            where = User.auth_type.in_(("access_token", "access_token_disabled"))
            total = await session.scalar(select(func.count()).select_from(User).where(where))
            count = select(func.count()).select_from(Conversation).where(
                Conversation.user_id == User.id, Conversation.deleted_at.is_(None)).correlate(User).scalar_subquery()
            rows = (await session.execute(select(User, count).where(where).order_by(
                User.created_at.desc(), User.id).offset(offset).limit(limit))).all()
            return {"items": [{"id": str(user.id), "email": user.email,
                "created_at": user.created_at, "last_login_at": user.last_login_at,
                "enabled": user.auth_type == "access_token", "conversation_count": amount}
                for user, amount in rows], "total": total, "offset": offset, "limit": limit}

    async def set_access_user_enabled(self, user_id, enabled):
        async with self.database.sessions.begin() as session:
            user = await session.scalar(select(User).where(User.id == user_id).with_for_update())
            if user is None or user.auth_type not in {"access_token", "access_token_disabled"}:
                return False
            user.auth_type = "access_token" if enabled else "access_token_disabled"
            return True

    async def access_user_inventory(self, user_id):
        async with self.database.session() as session:
            conversations = list(await session.scalars(select(Conversation.id).where(Conversation.user_id == user_id)))
            turns = list(await session.scalars(select(ChatTurn).where(ChatTurn.conversation_id.in_(conversations))))
            return conversations, turns

    async def delete_access_user_data(self, user_id):
        """最后一个事务删除业务记录；外部清理失败时身份仍保留为禁用。"""
        async with self.database.sessions.begin() as session:
            user = await session.scalar(select(User).where(User.id == user_id).with_for_update())
            if user is None or user.auth_type != "access_token_disabled":
                raise ValueError("只能删除已禁用的访问码用户")
            conversations = select(Conversation.id).where(Conversation.user_id == user_id)
            research = select(research_models.ResearchTask.id).where(research_models.ResearchTask.user_id == user_id)
            candidates = select(research_models.ProductCandidate.id).where(research_models.ProductCandidate.research_task_id.in_(research))
            await session.execute(delete(research_models.PriceObservation).where(research_models.PriceObservation.product_candidate_id.in_(candidates)))
            for model in (research_models.ProductCandidate, research_models.PurchaseReport, research_models.EvidenceSource):
                await session.execute(delete(model).where(model.research_task_id.in_(research)))
            await session.execute(delete(research_models.ResearchTask).where(research_models.ResearchTask.user_id == user_id))
            await session.execute(delete(UserMemory).where(UserMemory.user_id == user_id))
            await session.execute(delete(ConversationEvent).where(ConversationEvent.conversation_id.in_(conversations)))
            await session.execute(delete(ChatTurn).where(ChatTurn.conversation_id.in_(conversations)))
            await session.execute(delete(Conversation).where(Conversation.user_id == user_id))
            await session.execute(delete(User).where(User.id == user_id))

    async def get_or_create_email_user(self, email: str) -> User:
        '返回规范化邮箱身份并刷新其登录时间。'
        normalized = email.strip().lower()
        now = utc_now()
        statement = (
            pg_insert(User)
            .values(
                email=normalized,
                auth_type="email",
                created_at=now,
                last_login_at=now,
            )
            .on_conflict_do_update(
                index_elements=[User.email], set_={"last_login_at": now}
            )
            .returning(User)
        )
        async with self.database.sessions.begin() as session:
            return (await session.scalars(statement)).one()

    async def get_or_create_access_user(self, visitor_key_hash: str) -> User:
        '根据已单向散列的访客键返回访问身份。'
        now = utc_now()
        statement = (
            pg_insert(User)
            .values(
                email=f"access-{visitor_key_hash[:24]}@local",
                auth_type="access_token",
                visitor_key_hash=visitor_key_hash,
                created_at=now,
                last_login_at=now,
            )
            .on_conflict_do_update(
                index_elements=[User.visitor_key_hash], set_={"last_login_at": now}
            )
            .returning(User)
        )
        async with self.database.sessions.begin() as session:
            return (await session.scalars(statement)).one()

    async def create_conversation(
        self, user_id: UUID, *, title: str = "新会话"
    ) -> Conversation:
        '为可信已认证用户身份创建会话。'
        async with self.database.sessions.begin() as session:
            user = await session.scalar(select(User).where(User.id == user_id).with_for_update())
            if user is None or user.auth_type not in {"access_token", "email"}:
                raise ValueError("账号已禁用或不存在")
            conversation = Conversation(user_id=user_id, title=title)
            session.add(conversation)
            await session.flush()
            return conversation

    async def list_owned_conversations(self, user_id: UUID) -> list[Conversation]:
        '仅列出用户拥有的有效会话，最新记录在前。'
        async with self.database.session() as session:
            rows = await session.scalars(
                select(Conversation)
                .where(
                    Conversation.user_id == user_id,
                    Conversation.deleted_at.is_(None),
                )
                .order_by(Conversation.updated_at.desc(), Conversation.created_at.desc())
            )
            return list(rows)

    async def get_owned_conversation(
        self, user_id: UUID, conversation_id: UUID
    ) -> Conversation | None:
        '仅当所属用户匹配时返回有效会话。'
        async with self.database.session() as session:
            return await session.scalar(
                select(Conversation).where(
                    Conversation.id == conversation_id,
                    Conversation.user_id == user_id,
                    Conversation.deleted_at.is_(None),
                )
            )

    async def snapshot(
        self, user_id: UUID, conversation_id: UUID
    ) -> tuple[Conversation, list[ChatTurn], int] | None:
        '从一个 PostgreSQL 快照读取当前用户的会话、轮次与重放游标。'
        async with self.database.sessions() as session:
            await session.connection(execution_options={
                "isolation_level": "REPEATABLE READ", "postgresql_readonly": True,
            })
            conversation = await session.scalar(
                select(Conversation).where(
                    Conversation.id == conversation_id,
                    Conversation.user_id == user_id,
                    Conversation.deleted_at.is_(None),
                )
            )
            if conversation is None:
                return None
            turns = list(await session.scalars(
                select(ChatTurn)
                .where(ChatTurn.conversation_id == conversation_id)
                .order_by(ChatTurn.turn_number.asc())
            ))
            cursor = await session.scalar(
                select(func.coalesce(func.max(ConversationEvent.seq), 0)).where(
                    ConversationEvent.conversation_id == conversation_id
                )
            )
            unfinished = {turn.id: turn for turn in turns if turn.answer is None}
            if unfinished:
                deltas = await session.scalars(
                    select(ConversationEvent)
                    .where(
                        ConversationEvent.conversation_id == conversation_id,
                        ConversationEvent.turn_id.in_(unfinished),
                        ConversationEvent.kind == "answer_delta",
                        ConversationEvent.seq <= cursor,
                    )
                    .order_by(ConversationEvent.seq.asc())
                )
                for delta in deltas:
                    content = delta.payload.get("content")
                    if isinstance(content, str):
                        turn = unfinished[delta.turn_id]
                        turn.answer = (turn.answer or "") + content
            turn_index = {turn.id: turn for turn in turns}
            for turn in turns:
                turn.human_responses = []
            responses = await session.scalars(select(ConversationEvent).where(
                ConversationEvent.conversation_id == conversation_id,
                ConversationEvent.kind == 'human_response', ConversationEvent.seq <= cursor,
            ).order_by(ConversationEvent.seq.asc()).execution_options(autoflush=False))
            for response in responses:
                if response.turn_id in turn_index:
                    turn_index[response.turn_id].human_responses.append({'id':response.seq, **response.payload})
            return conversation, turns, int(cursor or 0)

    async def allocate_turn(
        self,
        user_id: UUID,
        conversation_id: UUID,
        client_request_id: str,
        question: str,
        *, execution_summary: JsonObject | None = None,
    ) -> ChatTurn | None:
        '在会话锁保护下按顺序分配一个轮次，或返回其重试结果。'
        async with self.database.sessions.begin() as session:
            user = await session.scalar(select(User).where(User.id == user_id).with_for_update())
            if user is None or user.auth_type not in {"access_token", "email"}:
                return None
            existing = await session.scalar(
                select(ChatTurn)
                .join(Conversation)
                .where(
                    Conversation.user_id == user_id,
                    ChatTurn.conversation_id == conversation_id,
                    ChatTurn.client_request_id == client_request_id,
                    Conversation.deleted_at.is_(None),
                )
            )
            if existing is not None:
                return existing
            conversation = await session.scalar(
                select(Conversation)
                .where(
                    Conversation.id == conversation_id,
                    Conversation.user_id == user_id,
                    Conversation.deleted_at.is_(None),
                )
                .with_for_update()
            )
            if conversation is None:
                return None
            existing = await session.scalar(
                select(ChatTurn).where(
                    ChatTurn.conversation_id == conversation_id,
                    ChatTurn.client_request_id == client_request_id,
                )
            )
            if existing is not None:
                return existing
            now = utc_now()
            turn = ChatTurn(
                conversation_id=conversation.id,
                turn_number=conversation.next_turn_number,
                client_request_id=client_request_id,
                question=question,
                execution_summary=execution_summary,
                status="routing",
                question_at=now,
                updated_at=now,
            )
            conversation.next_turn_number += 1
            if turn.turn_number == 1 and conversation.title == "新会话":
                conversation.title = question.strip()[:50]
            conversation.updated_at = now
            session.add(turn)
            await session.flush()
            revision = (execution_summary or {}).get('revision_of')
            if revision:
                source = await session.scalar(select(ChatTurn).where(
                    ChatTurn.id==UUID(revision['turn_id']),ChatTurn.conversation_id==conversation_id,
                    ChatTurn.turn_number<turn.turn_number).with_for_update())
                if source and source.status in {'routing','queued','running','waiting'}:
                    source.execution_summary = {**(source.execution_summary or {}), '_superseded_by':str(turn.id)}
            return turn

    async def complete_turn(
        self,
        user_id: UUID,
        turn_id: UUID,
        answer: str,
        *,
        status: TurnStatus = "succeeded",
        evidence_snapshot: list[JsonObject] | None = None,
        execution_summary: JsonObject | None = None,
        error: str | None = None,
    ) -> ChatTurn | None:
        '完成当前用户的活跃轮次，并更新会话活动时间。'
        async with self.database.sessions.begin() as session:
            turn = await session.scalar(
                select(ChatTurn)
                .join(Conversation)
                .where(
                    ChatTurn.id == turn_id,
                    Conversation.user_id == user_id,
                    Conversation.deleted_at.is_(None),
                )
                .with_for_update()
            )
            if turn is None:
                return None
            if turn.status == 'cancelled' and status != 'cancelled':
                return turn
            now = utc_now()
            turn.answer = answer
            turn.answer_at = now
            turn.updated_at = now
            turn.status = status
            turn.evidence_snapshot = evidence_snapshot
            requirements={key:value for key,value in (turn.execution_summary or {}).items()
                          if key in {'task_requirements','_request_task','_request_requirements','_planning_request','_supplied_input_paths','_withdrawn_outputs','progress','revision_of','task_of','_clarification_answers','_confirmation_items','_confirmation_receipts','confirmation_denial','requirements_version','_human_inputs','artifact_source'}}
            turn.execution_summary = {**requirements,**(execution_summary or {})} if requirements else execution_summary
            turn.error = error
            conversation = await session.get(Conversation, turn.conversation_id)
            if conversation is not None:
                conversation.updated_at = now
            return turn

    async def update_intake(self, user_id, turn_id, raw, public, *, withdrawn_outputs=None):
        async with self.database.sessions.begin() as session:
            turn = await session.scalar(select(ChatTurn).join(Conversation).where(
                ChatTurn.id == turn_id, Conversation.user_id == user_id,
                Conversation.deleted_at.is_(None)).with_for_update())
            if turn is None or turn.run_id:
                raise ValueError('创建运行后不能更改任务受理要求')
            turn.execution_summary = {**(turn.execution_summary or {}),
                '_request_requirements':raw, 'task_requirements':public,
                **({'_withdrawn_outputs':withdrawn_outputs} if withdrawn_outputs is not None else {})}

    async def consume_clarification(self, user_id, conversation_id, turn_id, request_id, answer, *, requirements=None):
        '原子认领当前用户的待答问题；过期或重复答复不能重新启动工作。'
        async with self.database.sessions.begin() as session:
            turn = await session.scalar(select(ChatTurn).join(Conversation).where(
                ChatTurn.id == turn_id, ChatTurn.conversation_id == conversation_id,
                Conversation.user_id == user_id, Conversation.deleted_at.is_(None)
            ).with_for_update())
            if turn is None or turn.status != 'waiting' or turn.run_id or (turn.execution_summary or {}).get('_superseded_by'):
                return None
            summary = dict(turn.execution_summary or {})
            pending = summary.get('pending_input')
            if not pending or pending['id'] != request_id:
                return None
            from agent_harness.conversations.confirmations import confirmation_items, record_confirmation
            if pending.get('confirmation_id'):
                stored = next((x for x in summary.get('_confirmation_items',[]) if x['id']==pending['confirmation_id']),None)
                if stored is None or any(stored.get(k)!=pending.get(k) for k in ('action_scope','plan_digest')):
                    return None
                summary['_confirmation_items'] = confirmation_items(turn,summary)
            if not record_confirmation(summary, pending, answer):
                return None
            if pending.get('confirmation_id'):
                item=next(x for x in summary['_confirmation_items'] if x['id']==pending['confirmation_id'])
                receipt={'confirmation_id':item['id'],'kind':item['kind'],'version':item['version'],'status':item['status']}
                summary['_confirmation_receipts']={**summary.get('_confirmation_receipts',{}),request_id:receipt}
                if item['status']=='denied':
                    summary.pop('pending_input')
                    summary.pop('_intake_resume_pending',None)
                    summary['confirmation_denial']={'confirmation_id':item['id'],'requirements_version':item['version'],
                        'question':pending['value']['question'],'answer':answer}
                    turn.execution_summary=summary
                    turn.status='cancelled'
                    turn.answer='已记录你的拒绝，本轮已停止。你的答复：'+answer
                    turn.answer_at=turn.updated_at=utc_now()
                    return turn
            if not summary.get('_request_requirements') and summary.get('task_of'):
                root_id = UUID(summary['task_of']['turn_id'])
                candidates = (await session.scalars(select(ChatTurn).join(Conversation).where(
                    ChatTurn.conversation_id==conversation_id,
                    or_(ChatTurn.id==root_id, ChatTurn.execution_summary['task_of']['turn_id'].as_string()==str(root_id)),
                    ChatTurn.turn_number<turn.turn_number, Conversation.user_id==user_id,
                    Conversation.deleted_at.is_(None)).order_by(ChatTurn.turn_number.desc()))).all()
                source = next((candidate for candidate in candidates
                    if (candidate.id == root_id or
                        (candidate.execution_summary or {}).get('task_of', {}).get('turn_id') == str(root_id))
                    and (candidate.execution_summary or {}).get('_request_requirements')), None)
                raw = (source.execution_summary or {}).get('_request_requirements') if source else None
                if raw:
                    summary['_request_requirements'] = dict(raw)
                    objective = raw.get('objective') or source.question
                    previous_answers = (source.execution_summary or {}).get('_clarification_answers', [])
                    objective += ''.join('\n人工确认：'+item['question']+'\n答复：'+item['answer'] for item in previous_answers)
                    if turn.question.strip().rstrip('。！!') not in {'重试','再试一次','重新试试'}:
                        objective += '\n当前补充：'+turn.question
                    summary['_request_requirements']['objective']=objective
                    summary['task_requirements']={**summary['_request_requirements'], 'inputs':list(raw.get('inputs',{}))}
            if requirements is not None:
                from agent_harness.conversations.task_requirements import TaskRequirements
                original = TaskRequirements.model_validate(summary.get('_request_requirements') or
                    {'objective':turn.question})
                merged = TaskRequirements.model_validate({**original.model_dump(),
                    'inputs':{**original.inputs, **requirements.inputs},
                    'material_ids':list(dict.fromkeys([*map(str,original.material_ids),*map(str,requirements.material_ids)])),
                    'outputs':[item.model_dump() for item in (requirements.outputs or original.outputs)],
                    'quality_requirements':requirements.quality_requirements or original.quality_requirements})
                summary['_request_requirements'] = merged.model_dump(mode='json')
                summary['task_requirements'] = {**merged.model_dump(mode='json'), 'inputs':list(merged.inputs)}
                if merged != original:
                    summary['requirements_version'] = summary.get('requirements_version',1) + 1
                    summary.pop('_request_task',None)
            summary.pop('pending_input')
            # 持久回执可在当前用户的继续任务启动前发生崩溃时保留。
            # complete_turn 会在下次等待或终态结果中有意移除该回执。
            summary['_intake_resume_pending'] = True
            action_receipt = any(item['id']==pending.get('confirmation_id') and item['kind'] in {'action','plan'}
                                 for item in summary.get('_confirmation_items', []))
            if not action_receipt:
                summary['_clarification_answers'] = [*summary.get('_clarification_answers', []),
                    {'question': pending['value']['question'], 'answer': answer}]
            if summary.get('_confirmation_items'):
                summary['_confirmation_items'] = confirmation_items(turn,summary)
            turn.execution_summary = summary
            turn.status = 'routing'
            turn.answer = None
            turn.answer_at = None
            turn.updated_at = utc_now()
            return turn

    async def claim_run_resume(self, user_id, conversation_id, turn_id, decision):
        '在同一所属用户记录事务中持久化已接受决策与状态。'
        async with self.database.sessions.begin() as session:
            turn = await session.scalar(select(ChatTurn).join(Conversation).where(
                ChatTurn.id == turn_id, ChatTurn.conversation_id == conversation_id,
                Conversation.user_id == user_id, Conversation.deleted_at.is_(None)
            ).with_for_update())
            if turn is None or turn.status != 'waiting' or not turn.run_id or (turn.execution_summary or {}).get('_superseded_by'):
                return None
            turn.execution_summary = {**(turn.execution_summary or {}), '_run_resume':{'decision':decision}}
            turn.status = 'queued'
            turn.updated_at = utc_now()
            return turn

    async def append_turn_progress(self, user_id: UUID, turn_id: UUID, payload: JsonObject) -> None:
        '在当前用户轮次上持久化有限公开活动，供刷新与重放。'
        # The progress write owns only a turn's non-key fields. Event writers
        # hold the parent conversation lock while inserting a turn reference.
        async with self.database.sessions.begin() as session:
            turn = await session.scalar(select(ChatTurn).join(Conversation).where(
                ChatTurn.id == turn_id, Conversation.user_id == user_id,
                Conversation.deleted_at.is_(None)).with_for_update(of=ChatTurn, key_share=True))
            if turn is None:
                return
            summary = dict(turn.execution_summary or {})
            summary['progress'] = [*(summary.get('progress') or []), payload][-60:]
            turn.execution_summary = summary

    async def freeze_task(self, user_id: UUID, turn_id: UUID, task_snapshot: JsonObject,
                          public_requirements: JsonObject) -> JsonObject | None:
        '在执行前持有当前用户轮次锁，冻结首次编译任务。'
        async with self.database.sessions.begin() as session:
            turn = await session.scalar(select(ChatTurn).join(Conversation).where(
                ChatTurn.id == turn_id, Conversation.user_id == user_id,
                Conversation.deleted_at.is_(None)).with_for_update())
            if turn is None:
                return None
            summary = dict(turn.execution_summary or {})
            if isinstance(summary.get('_request_task'), dict):
                return summary['_request_task']
            summary['_request_task'] = task_snapshot
            summary['task_requirements'] = public_requirements
            turn.execution_summary = summary
            turn.updated_at = utc_now()
            return task_snapshot

    async def set_turn_run(
        self,
        user_id: UUID,
        turn_id: UUID,
        run_id: str,
        *,
        status: TurnStatus = "queued",
    ) -> ChatTurn | None:
        '仅将运行链接到已认证用户的有效轮次。'
        async with self.database.sessions.begin() as session:
            turn = await session.scalar(
                select(ChatTurn)
                .join(Conversation)
                .where(
                    ChatTurn.id == turn_id,
                    Conversation.user_id == user_id,
                    Conversation.deleted_at.is_(None),
                )
                .with_for_update()
            )
            if turn is None:
                return None
            turn.run_id = run_id
            turn.status = status
            turn.updated_at = utc_now()
            return turn

    async def get_owned_turn(
        self, user_id: UUID, turn_id: UUID, conversation_id: UUID | None = None
    ) -> ChatTurn | None:
        '仅通过当前用户的有效会话返回轮次。'
        conditions = [
            ChatTurn.id == turn_id,
            Conversation.user_id == user_id,
            Conversation.deleted_at.is_(None),
        ]
        if conversation_id is not None:
            conditions.append(ChatTurn.conversation_id == conversation_id)
        async with self.database.session() as session:
            return await session.scalar(
                select(ChatTurn).join(Conversation).where(*conditions)
            )

    async def list_owned_turns(
        self, user_id: UUID, conversation_id: UUID
    ) -> list[ChatTurn]:
        '为有效所属用户按时间顺序列出全部持久化轮次。'
        async with self.database.session() as session:
            rows = await session.scalars(
                select(ChatTurn)
                .join(Conversation)
                .where(
                    ChatTurn.conversation_id == conversation_id,
                    Conversation.user_id == user_id,
                    Conversation.deleted_at.is_(None),
                )
                .order_by(ChatTurn.turn_number.asc())
            )
            return list(rows)

    async def set_turn_route(
        self,
        user_id: UUID,
        turn_id: UUID,
        decision,
        *,
        status: TurnStatus = "running",
    ) -> ChatTurn | None:
        '仅在当前用户的活跃轮次中持久化有限类型化路由字段。'
        async with self.database.sessions.begin() as session:
            turn = await session.scalar(
                select(ChatTurn)
                .join(Conversation)
                .where(
                    ChatTurn.id == turn_id,
                    Conversation.user_id == user_id,
                    Conversation.deleted_at.is_(None),
                )
                .with_for_update()
            )
            if turn is None:
                return None
            if turn.status == 'cancelled':
                return turn
            if decision.task_turn_id:
                source = await session.scalar(select(ChatTurn).where(
                    ChatTurn.id == UUID(decision.task_turn_id),
                    ChatTurn.conversation_id == turn.conversation_id,
                    ChatTurn.turn_number < turn.turn_number))
                if source is not None:
                    parent = (source.execution_summary or {}).get('task_of') or {
                        'turn_id':str(source.id),'turn_number':source.turn_number}
                    turn.execution_summary = {**(turn.execution_summary or {}),'task_of':parent,
                        'artifact_source':{'turn_id':str(source.id),'turn_number':source.turn_number}}
            turn.route = decision.route
            turn.route_reason = decision.reason
            turn.capability = decision.capability
            turn.status = status
            turn.updated_at = utc_now()
            return turn

    async def soft_delete(self, user_id: UUID, conversation_id: UUID) -> bool:
        '隐藏当前用户会话，同时保留持久审计记录。'
        async with self.database.sessions.begin() as session:
            conversation = await session.scalar(
                select(Conversation)
                .where(
                    Conversation.id == conversation_id,
                    Conversation.user_id == user_id,
                    Conversation.deleted_at.is_(None),
                )
                .with_for_update()
            )
            if conversation is None:
                return False
            now = utc_now()
            conversation.deleted_at = now
            conversation.updated_at = now
            conversation.status = "deleted"
            return True

    async def list_stale_turns(self) -> list[tuple[UUID, ChatTurn]]:
        '返回尚未终结的活跃轮次，供启动时保守协调。'
        async with self.database.session() as session:
            rows = await session.execute(
                select(Conversation.user_id, ChatTurn)
                .join(ChatTurn, ChatTurn.conversation_id == Conversation.id)
                .where(
                    Conversation.deleted_at.is_(None),
                    ChatTurn.status.in_(("routing", "queued", "running", "waiting")),
                )
                .order_by(ChatTurn.conversation_id.asc(), ChatTurn.turn_number.asc())
            )
            return [(user_id, turn) for user_id, turn in rows.all()]

    async def list_research_projection_retries(self) -> list[tuple[UUID, ChatTurn]]:
        """查找尚无持久成功调研投影的有效成功运行。

投影状态由对应轮次已经拥有的仅追加会话事件表示。这样无需第二张生命周期表，同时支持成功后数据库故障恢复重试。"""
        projected = exists(
            select(ConversationEvent.seq).where(
                ConversationEvent.turn_id == ChatTurn.id,
                ConversationEvent.kind == "research_projected",
            )
        )
        async with self.database.session() as session:
            rows = await session.execute(
                select(Conversation.user_id, ChatTurn)
                .join(ChatTurn, ChatTurn.conversation_id == Conversation.id)
                .where(
                    Conversation.deleted_at.is_(None),
                    ChatTurn.status == "succeeded",
                    ChatTurn.run_id.is_not(None),
                    ~projected,
                )
                .order_by(ChatTurn.updated_at.asc(), ChatTurn.id.asc())
            )
            return [(user_id, turn) for user_id, turn in rows.all()]

    async def pending_checkpoint_deletions(self) -> list[UUID]:
        '列出外部 LangGraph 状态仍待清理的删除标记。'
        async with self.database.session() as session:
            rows = await session.scalars(
                select(Conversation.id).where(
                    Conversation.deleted_at.is_not(None),
                    Conversation.checkpoint_deleted_at.is_(None),
                )
            )
            return list(rows)

    async def mark_checkpoint_deleted(self, conversation_id: UUID) -> None:
        '记录外部检查点成功移除结果，不删除审计数据。'
        async with self.database.sessions.begin() as session:
            conversation = await session.get(Conversation, conversation_id, with_for_update=True)
            if conversation is not None:
                conversation.checkpoint_deleted_at = utc_now()

    async def append_deletion_audit(
        self, conversation_id: UUID, kind: str, payload: JsonObject
    ) -> ConversationEvent | None:
        '向已删除会话的最后一个轮次追加内部清理事件。'
        async with self.database.sessions.begin() as session:
            turn_id = await session.scalar(
                select(ChatTurn.id)
                .where(ChatTurn.conversation_id == conversation_id)
                .order_by(ChatTurn.turn_number.desc()).limit(1)
            )
            if turn_id is None:
                return None
            event = ConversationEvent(
                conversation_id=conversation_id, turn_id=turn_id,
                kind=kind, payload=redact(payload),
            )
            session.add(event)
            await session.flush()
            return event

    async def append_event(
        self,
        user_id: UUID,
        conversation_id: UUID,
        turn_id: UUID,
        kind: str,
        payload: JsonObject,
        run_id: str | None = None,
        run_event_id: int | None = None,
    ) -> ConversationEvent | None:
        '追加当前用户活跃会话的事件，并对投影去重。'
        if (run_id is None) != (run_event_id is None):
            raise ValueError('run_id 和 run_event_id 必须同时提供')
        redacted_payload = redact(payload)
        async with self.database.sessions.begin() as session:
            owned_conversation = await session.scalar(
                select(Conversation.id)
                .where(
                    Conversation.id == conversation_id,
                    Conversation.user_id == user_id,
                    Conversation.deleted_at.is_(None),
                )
                .with_for_update()
            )
            if owned_conversation is None:
                return None
            valid_turn = await session.scalar(
                select(ChatTurn.id)
                .join(Conversation)
                .where(
                    ChatTurn.id == turn_id,
                    ChatTurn.conversation_id == conversation_id,
                    Conversation.user_id == user_id,
                    Conversation.deleted_at.is_(None),
                )
            )
            if valid_turn is None:
                return None
            if run_id is not None:
                statement = (
                    pg_insert(ConversationEvent)
                    .values(
                        conversation_id=conversation_id,
                        turn_id=turn_id,
                        kind=kind,
                        payload=redacted_payload,
                        run_id=run_id,
                        run_event_id=run_event_id,
                    )
                    .on_conflict_do_nothing(
                        index_elements=[
                            ConversationEvent.run_id,
                            ConversationEvent.run_event_id,
                        ]
                    )
                    .returning(ConversationEvent)
                )
                inserted = (await session.scalars(statement)).one_or_none()
                if inserted is not None:
                    return inserted
                return await session.scalar(
                    select(ConversationEvent)
                    .join(Conversation)
                    .where(
                        ConversationEvent.conversation_id == conversation_id,
                        ConversationEvent.turn_id == turn_id,
                        ConversationEvent.run_id == run_id,
                        ConversationEvent.run_event_id == run_event_id,
                        Conversation.user_id == user_id,
                        Conversation.deleted_at.is_(None),
                    )
                )
            event = ConversationEvent(
                conversation_id=conversation_id,
                turn_id=turn_id,
                kind=kind,
                payload=redacted_payload,
                run_id=run_id,
                run_event_id=run_event_id,
            )
            session.add(event)
            await session.flush()
            return event

    async def events_after(
        self, user_id: UUID, conversation_id: UUID, *, after: int = 0
    ) -> list[ConversationEvent]:
        '从不包含当前游标的位置开始重放当前用户的有效会话事件。'
        async with self.database.session() as session:
            rows = await session.scalars(
                select(ConversationEvent)
                .join(Conversation)
                .where(
                    ConversationEvent.conversation_id == conversation_id,
                    ConversationEvent.seq > after,
                    Conversation.user_id == user_id,
                    Conversation.deleted_at.is_(None),
                )
                .order_by(ConversationEvent.seq.asc())
            )
            return list(rows)

    async def last_projected_run_event_id(
        self, user_id: UUID, conversation_id: UUID, run_id: str
    ) -> int:
        '从最后提交的来源事件之后恢复当前用户的运行投影。'
        async with self.database.session() as session:
            latest = await session.scalar(
                select(func.max(ConversationEvent.run_event_id))
                .join(Conversation)
                .where(
                    ConversationEvent.conversation_id == conversation_id,
                    ConversationEvent.run_id == run_id,
                    Conversation.user_id == user_id,
                    Conversation.deleted_at.is_(None),
                )
            )
            return int(latest or 0)

    async def save_memory(
        self,
        user_id: UUID,
        key: str,
        category: str,
        value: str,
        source_turn_id: UUID,
    ) -> UserMemory | None:
        '仅当来源轮次属于同一用户时创建记忆版本。'
        async with self.database.sessions.begin() as session:
            user = await session.scalar(
                select(User).where(User.id == user_id).with_for_update()
            )
            if user is None:
                return None
            source = await session.scalar(
                select(ChatTurn.id)
                .join(Conversation)
                .where(
                    ChatTurn.id == source_turn_id,
                    Conversation.user_id == user_id,
                    Conversation.deleted_at.is_(None),
                )
            )
            if source is None:
                return None
            previous = list(
                await session.scalars(
                    select(UserMemory)
                    .where(UserMemory.user_id == user_id, UserMemory.key == key)
                    .order_by(UserMemory.version.desc())
                )
            )
            # 账户管理记录只能通过显式账户 API 写入。
            if key.startswith("manual:") or (previous and previous[0].source_turn_id is None):
                return None
            now = utc_now()
            for memory in previous:
                if memory.status == "active":
                    memory.status = "inactive"
                    memory.updated_at = now
            memory = UserMemory(
                user_id=user_id,
                key=key,
                category=category,
                value=value,
                source_turn_id=source_turn_id,
                status="active",
                version=(previous[0].version + 1) if previous else 1,
                created_at=now,
                updated_at=now,
            )
            session.add(memory)
            await session.flush()
            return memory

    async def list_account_memories(self, user_id: UUID) -> list[UserMemory]:
        '仅返回最新版本，并保留停用项供账户编辑。'
        async with self.database.session() as session:
            latest = select(UserMemory.key, func.max(UserMemory.version).label("version")).where(
                UserMemory.user_id == user_id
            ).group_by(UserMemory.key).subquery()
            rows = await session.scalars(select(UserMemory).join(latest,
                (UserMemory.key == latest.c.key) & (UserMemory.version == latest.c.version)
            ).where(UserMemory.user_id == user_id, UserMemory.status != "deleted")
                .order_by(UserMemory.category, UserMemory.key))
            return list(rows)

    async def create_account_memory(self, user_id: UUID, key: str, category: str,
                                    value: str, *, status: str = "active") -> UserMemory | None:
        '在与来源写入相同的用户锁下创建手动记忆。'
        key = "manual:" + key.strip()
        if not key[7:] or len(key) > 120 or category not in {"preference", "long_term"} or status not in {"active", "inactive"} or not value.strip() or len(value) > 4000:
            raise ValueError('账户记忆无效')
        async with self.database.sessions.begin() as session:
            if await session.scalar(select(User).where(User.id == user_id).with_for_update()) is None:
                return None
            previous = await session.scalar(select(UserMemory).where(
                UserMemory.user_id == user_id, UserMemory.key == key
            ).order_by(UserMemory.version.desc()).limit(1))
            if previous is not None and previous.status != "deleted":
                raise ValueError('记忆已存在')
            memory = UserMemory(user_id=user_id, key=key, category=category,
                value=value.strip(), source_turn_id=None, status=status,
                version=previous.version + 1 if previous else 1)
            session.add(memory)
            await session.flush()
            return memory

    async def update_account_memory(self, user_id: UUID, memory_id: UUID,
                                    expected_version: int, *, value: str | None = None,
                                    category: str | None = None, status: str | None = None) -> UserMemory | None:
        '原子追加手动版本，拒绝过期编辑，并隐藏其他所属用户的记录。'
        if category is not None and category not in {"preference", "long_term"}:
            raise ValueError('账户记忆无效')
        if status is not None and status not in {"active", "inactive", "deleted"}:
            raise ValueError('账户记忆无效')
        if value is not None and (not value.strip() or len(value) > 4000):
            raise ValueError('账户记忆无效')
        async with self.database.sessions.begin() as session:
            if await session.scalar(select(User).where(User.id == user_id).with_for_update()) is None:
                return None
            original = await session.scalar(select(UserMemory).where(
                UserMemory.id == memory_id, UserMemory.user_id == user_id))
            if original is None:
                return None
            latest = await session.scalar(select(UserMemory).where(
                UserMemory.user_id == user_id, UserMemory.key == original.key
            ).order_by(UserMemory.version.desc()).limit(1))
            if latest.id != memory_id or latest.version != expected_version:
                raise ValueError('记忆版本冲突；请重新加载后再保存')
            if latest.status == "deleted":
                return None
            next_status = status or latest.status
            latest.status = "inactive"
            memory = UserMemory(user_id=user_id, key=latest.key,
                category=category or latest.category, value=value.strip() if value is not None else latest.value,
                source_turn_id=None, status=next_status, version=latest.version + 1,
                created_at=latest.created_at, updated_at=utc_now())
            session.add(memory)
            await session.flush()
            return memory

    async def active_memories(self, user_id: UUID) -> list[UserMemory]:
        '仅以确定性顺序列出用户的有效记忆版本。'
        async with self.database.session() as session:
            rows = await session.scalars(
                select(UserMemory)
                .where(UserMemory.user_id == user_id, UserMemory.status == "active")
                .order_by(UserMemory.category.asc(), UserMemory.key.asc())
            )
            return list(rows)

    async def latest_family_source(self,user_id,conversation_id,source,before_turn):
        root=(source.execution_summary or {}).get('task_of',{}).get('turn_id',str(source.id))
        async with self.database.sessions() as session:
            return await session.scalar(select(ChatTurn).join(Conversation).where(
                ChatTurn.conversation_id==conversation_id,Conversation.user_id==user_id,
                Conversation.deleted_at.is_(None),ChatTurn.turn_number<before_turn,
                # 规划失败也已保存新的用户要求，不能退回旧运行而丢失这条更新。
                or_(ChatTurn.run_id.is_not(None),
                    ChatTurn.execution_summary['_request_requirements'].as_string().is_not(None)),
                or_(ChatTurn.id==UUID(root),ChatTurn.execution_summary['task_of']['turn_id'].as_string()==root)
            ).order_by(ChatTurn.turn_number.desc()).limit(1))

    async def latest_work_turn(self, user_id: UUID, conversation_id: UUID):
        '将当前工作锚点保留在有限近期会话窗口之外。'
        async with self.database.session() as session:
            return await session.scalar(select(ChatTurn).join(Conversation).where(
                ChatTurn.conversation_id == conversation_id, Conversation.user_id == user_id,
                Conversation.deleted_at.is_(None),
                ChatTurn.execution_summary['task_requirements'].is_not(None),
                ChatTurn.route.is_distinct_from('respond'),
                or_(ChatTurn.route == 'execute', ChatTurn.status.in_(['failed','waiting','succeeded'])),
            ).order_by(ChatTurn.turn_number.desc()).limit(1))

    async def recent_completed_turns(
        self, user_id: UUID, conversation_id: UUID, *, limit: int = 8
    ) -> list[ChatTurn]:
        '按时间顺序返回当前用户已终结且已答复轮次的展示窗口。'
        async with self.database.session() as session:
            rows = list(
                await session.scalars(
                    select(ChatTurn)
                    .join(Conversation)
                    .where(
                        ChatTurn.conversation_id == conversation_id,
                        Conversation.user_id == user_id,
                        Conversation.deleted_at.is_(None),
                        ChatTurn.status.in_(("succeeded", "failed")),
                        ChatTurn.answer.is_not(None),
                    )
                    .order_by(ChatTurn.turn_number.desc())
                    .limit(min(max(limit, 1), 8))
                )
            )
            rows.reverse()
            return rows

    async def unsummarized_completed_turns(
        self, user_id: UUID, conversation_id: UUID, *, limit: int = 8
    ) -> list[ChatTurn]:
        '从持久摘要游标之后读取当前用户下一批已完成轮次。'
        async with self.database.session() as session:
            conversation = await session.scalar(
                select(Conversation).where(
                    Conversation.id == conversation_id,
                    Conversation.user_id == user_id,
                    Conversation.deleted_at.is_(None),
                )
            )
            if conversation is None:
                return []
            rows = await session.scalars(
                select(ChatTurn)
                .where(
                    ChatTurn.conversation_id == conversation_id,
                    ChatTurn.turn_number > conversation.summary_through_turn,
                    ChatTurn.status.in_(("succeeded", "failed")),
                    ChatTurn.answer.is_not(None),
                )
                .order_by(ChatTurn.turn_number.asc())
                .limit(max(limit, 1))
            )
            return list(rows)

    async def append_summary(
        self,
        user_id: UUID,
        conversation_id: UUID,
        *,
        expected_through: int,
        through_turn: int,
        addition: str,
        max_chars: int = 6000,
    ) -> bool:
        '原子追加有限摘要文本，并推进其乐观并发游标。'
        async with self.database.sessions.begin() as session:
            conversation = await session.scalar(
                select(Conversation)
                .where(
                    Conversation.id == conversation_id,
                    Conversation.user_id == user_id,
                    Conversation.deleted_at.is_(None),
                )
                .with_for_update()
            )
            if conversation is None or conversation.summary_through_turn != expected_through:
                return False
            combined = "\n".join(
                part for part in (conversation.summary or "", addition.strip()) if part
            )
            conversation.summary = combined[-max(max_chars, 500):]
            conversation.summary_through_turn = through_turn
            conversation.updated_at = utc_now()
            return True

    async def latest_active_run(
        self, user_id: UUID, conversation_id: UUID
    ) -> ChatTurn | None:
        '返回当前用户与一个未终结运行关联的最新轮次。'
        async with self.database.session() as session:
            return await session.scalar(
                select(ChatTurn)
                .join(Conversation)
                .where(
                    ChatTurn.conversation_id == conversation_id,
                    Conversation.user_id == user_id,
                    Conversation.deleted_at.is_(None),
                    ChatTurn.run_id.is_not(None),
                    ChatTurn.status.in_(("queued", "running", "waiting")),
                )
                .order_by(ChatTurn.turn_number.desc())
                .limit(1)
            )
