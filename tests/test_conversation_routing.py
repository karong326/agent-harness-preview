"""Drive typed route guards and bounded conversation-context construction.

Model-like decisions are deliberately untrusted: tests require schema validation and
deterministic mode/capability/continuation guards. Context tests use an owner-filtered
repository seam and verify recent-turn, evidence, memory, and summary boundaries.
"""
from __future__ import annotations

import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from agent_harness.conversations.context import ConversationContextBuilder
from agent_harness.conversations.contracts import ActiveRun, RouteDecision
from agent_harness.conversations.routing import RouteClassifier


@pytest.mark.anyio
@pytest.mark.parametrize(('message','mode','expected'),[
    ('把之前的旧草稿归档一下，最终版别动。','auto','execute'),
    ('前面导出的旧草稿能归档一下吗？','auto','execute'),
    ('把之前的旧草稿归档一下。','chat','respond'),
    ('为什么要把旧草稿归档？','auto','respond'),
    ('先不要把旧草稿归档。','auto','respond'),
    ('解释一下旧草稿怎么归档。','auto','respond'),
    ('把旧草稿先不要归档。','auto','respond'),
    ('把旧草稿归档是什么意思？','auto','respond'),
])
async def test_explicit_existing_file_operation_is_not_only_a_chat_reply(message,mode,expected):
    from agent_harness.conversations.contracts import ConversationContext, DisplayTurn
    work=DisplayTurn(id=uuid4(),turn_number=1,question='生成活动安排',answer=None,status='succeeded',run_id='run')
    decision=await RouteClassifier(lambda _: {'route':'respond','reason':'交流'}).classify(
        message=message,mode=mode,context=ConversationContext(current_work=work),
        available_capabilities={'generic_artifact'},active_run=None)
    assert decision.route==expected
    if expected=='execute':assert decision.task_turn_id==str(work.id)
from agent_harness.conversations.service import build_model_route_provider


@pytest.mark.anyio
@pytest.mark.parametrize(('message','expected'),[
    ('帮我准备五人例会议程，先在这里给我看就行。','respond'),
    ('不用生成文件，直接回复我建议。','respond'),
    ('做一个Word文件，先在这里给我看就行。','execute'),
    ('先在这里给我看就行，再把草稿归档。','execute'),
])
async def test_explicit_chat_delivery_does_not_create_unsolicited_artifacts(message,expected):
    decision=await RouteClassifier(lambda _: {'route':'execute','reason':'准备内容','capability':'generic_artifact'}).classify(
        message=message,mode='auto',context=None,available_capabilities={'generic_artifact'},active_run=None)
    assert decision.route==expected


@pytest.mark.anyio
async def test_route_timeout_bounds_transport_retries_and_validation_repairs():
    import asyncio
    class Slow:
        def with_structured_output(self,*args,**kwargs): return self
        async def ainvoke(self,messages):
            await asyncio.sleep(10)
    with pytest.raises(TimeoutError):
        await build_model_route_provider(Slow(),timeout_seconds=0.01)({'message':'修改文档名称'})


def test_route_decision_has_only_four_routes():
    decision = RouteDecision.model_validate({
        "route": "execute", "reason": "需要网页调查",
        "capability": "shopping_research", "missing_fields": [],
    })
    assert decision.route == "execute"
    with pytest.raises(ValidationError):
        RouteDecision.model_validate({"route": "guess", "reason": "x"})


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("mode", "raw", "capabilities", "active", "expected"),
    [
        ("task", {"route": "respond", "reason": "聊聊"}, {"shopping"}, None, "clarify"),
        ("chat", {"route": "execute", "reason": "做事", "capability": "shopping"}, {"shopping"}, None, "respond"),
        ("auto", {"route": "execute", "reason": "能力缺失"}, {"shopping"}, None, "clarify"),
        ("auto", {"route": "execute", "reason": "做事", "capability": "unknown"}, {"shopping"}, None, "clarify"),
        ("auto", {"route": "continue", "reason": "继续"}, {"shopping"}, None, "clarify"),
        ("auto", {"route": "continue", "reason": "继续"}, {"shopping"},
         ActiveRun(turn_id=uuid4(), run_id="run-1", status="waiting"), "continue"),
    ],
)
async def test_classifier_enforces_deterministic_guards(mode, raw, capabilities, active, expected):
    classifier = RouteClassifier(lambda _payload: raw)
    decision = await classifier.classify(
        message="用户输入", mode=mode, context=None,
        available_capabilities=capabilities, active_run=active,
    )
    assert decision.route == expected


@pytest.mark.anyio
async def test_classifier_accepts_single_item_list_from_structured_model():
    classifier = RouteClassifier(lambda _payload: [{
        "route": "respond", "reason": "普通对话", "missing_fields": [],
    }])
    decision = await classifier.classify(
        message="你好", mode="auto", context=None,
        available_capabilities=set(), active_run=None,
    )
    assert decision.route == "respond"


@pytest.mark.anyio
async def test_route_provider_recovers_one_object_wrapped_in_model_array():
    class Structured:
        async def ainvoke(self, _messages):
            raw = SimpleNamespace(content=json.dumps([{
                "route": "respond", "reason": "继续普通对话", "missing_fields": [],
            }]), tool_calls=[])
            return {"raw": raw, "parsed": None,
                    "parsing_error": ValueError("expected object")}

    class Model:
        def with_structured_output(self, schema, *, include_raw):
            assert schema['properties']['route'] == RouteDecision.model_json_schema()['properties']['route']
            assert include_raw is True
            return Structured()

    decision = await build_model_route_provider(Model())({"message": "继续"})
    assert decision.route == "respond"


@pytest.mark.anyio
async def test_route_provider_bounds_verbose_model_reason():
    class Structured:
        async def ainvoke(self, _messages):
            raw = SimpleNamespace(content=json.dumps({
                "route": "respond", "reason": "x" * 500,
            }), tool_calls=[])
            return {"raw": raw, "parsed": None,
                    "parsing_error": ValueError("reason too long")}

    class Model:
        def with_structured_output(self, _schema, *, include_raw):
            assert include_raw is True
            return Structured()

    decision = await build_model_route_provider(Model())({"message": "继续"})
    assert decision.route == "respond"
    assert len(decision.reason) == 300


@pytest.mark.anyio
async def test_route_provider_validates_parsed_mapping_before_returning():
    class Structured:
        async def ainvoke(self, _messages):
            return {"raw": None, "parsed": {
                "route": "respond", "reason": "x" * 500,
            }, "parsing_error": None}

    class Model:
        def with_structured_output(self, _schema, *, include_raw):
            return Structured()

    decision = await build_model_route_provider(Model())({"message": "继续"})
    assert isinstance(decision, RouteDecision)
    assert len(decision.reason) == 300


class ContextRepository:
    def __init__(self):
        self.alice = uuid4()
        self.bob = uuid4()
        self.conversation_id = uuid4()
        self.summary_updates = []
        self.conversation = SimpleNamespace(
            id=self.conversation_id, user_id=self.alice, summary="已有摘要",
            summary_through_turn=0,
        )
        self.turns = [
            SimpleNamespace(
                id=uuid4(), turn_number=index, question=f"alice question {index}",
                answer=f"alice answer {index}", status="succeeded", run_id=None,
                evidence_snapshot=[{"id": f"e-{index}", "content": f"evidence {index}"}],
            )
            for index in range(1, 11)
        ]

    async def get_owned_conversation(self, user_id, conversation_id):
        if user_id == self.alice and conversation_id == self.conversation_id:
            return self.conversation
        return None

    async def recent_completed_turns(self, user_id, conversation_id, *, limit):
        if user_id != self.alice:
            return [SimpleNamespace(question="bob secret", answer="bob secret")]
        return self.turns[-limit:]

    async def latest_active_run(self, user_id, conversation_id):
        return None

    async def active_memories(self, user_id):
        if user_id != self.alice:
            return [SimpleNamespace(key="secret", category="private", value="bob secret",
                                    source_turn_id=uuid4(), version=1)]
        return [SimpleNamespace(key="budget", category="preference", value="5000",
                                source_turn_id=self.turns[0].id, version=1)]

    async def unsummarized_completed_turns(self, user_id, conversation_id, *, limit):
        return self.turns[:limit]

    async def append_summary(self, user_id, conversation_id, *, expected_through,
                             through_turn, addition, max_chars):
        self.summary_updates.append((expected_through, through_turn, addition, max_chars))
        self.conversation.summary = f"已有摘要\n{addition}"[-max_chars:]
        self.conversation.summary_through_turn = through_turn
        return True


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
async def test_context_and_summary_keep_public_requirements_without_private_inputs():
    repo=ContextRepository()
    requirements={'outputs':[{'path':'out.txt','condition':'exact','expected':'保留确认词'}], 'inputs':['input.csv'],'quality_requirements':'注明边界'}
    for turn in repo.turns:
        turn.execution_summary={'task_requirements':requirements,'_request_task':{'inputs':{'input.csv':'PRIVATE_BODY'}}}
    context=await ConversationContextBuilder(repo).build(repo.alice,repo.conversation_id,'要求是什么')
    assert context.recent_turns[-1].task_requirements==requirements
    assert '保留确认词' in context.summary
    assert 'PRIVATE_BODY' not in context.model_dump_json()


@pytest.mark.anyio
async def test_context_contains_only_owned_bounded_and_selected_material():
    repo = ContextRepository()
    builder = ConversationContextBuilder(repo, summarizer=lambda turns: "新摘要")
    context = await builder.build(
        repo.alice, repo.conversation_id, "继续", selected_evidence_ids={"e-10"}
    )
    serialized = context.model_dump_json()
    assert len(context.recent_turns) == 8
    assert "bob secret" not in serialized
    assert "evidence 10" in serialized
    assert "evidence 9" not in serialized
    assert context.memories[0].key == "budget"


@pytest.mark.anyio
async def test_summary_advances_exactly_one_eight_turn_batch():
    repo = ContextRepository()
    seen = []

    def summarize(turns):
        seen.extend(turn.turn_number for turn in turns)
        return "前八轮摘要"

    builder = ConversationContextBuilder(repo, summarizer=summarize, summary_batch=8)
    context = await builder.build(repo.alice, repo.conversation_id, "继续")
    assert seen == list(range(1, 9))
    assert repo.summary_updates == [(0, 8, "前八轮摘要", 6000)]
    assert "前八轮摘要" in context.summary


@pytest.mark.anyio
async def test_context_rejects_foreign_or_missing_conversation():
    repo = ContextRepository()
    builder = ConversationContextBuilder(repo)
    with pytest.raises(KeyError, match="会话不存在"):
        await builder.build(repo.bob, repo.conversation_id, "继续")

@pytest.mark.anyio
async def test_classifier_drops_unowned_or_execution_task_link():
    classifier=RouteClassifier(lambda _: {'route':'clarify','reason':'需要确认',
        'task_turn_id':str(uuid4()),'clarification_question':'你希望比较哪两个月？'})
    decision=await classifier.classify(message='比较一下',mode='auto',context=None,
        available_capabilities={'generic_artifact'},active_run=None)
    assert decision.task_turn_id is None
    assert decision.clarification_question=='你希望比较哪两个月？'

@pytest.mark.anyio
async def test_model_context_keeps_human_answers_for_recent_work_and_summary():
    repo = ContextRepository()
    for turn in repo.turns:
        turn.execution_summary={'_clarification_answers':[{'question':'Accounting month?', 'answer':'Payment month'}],
            '_human_inputs':[{'question':'Budget?', 'answer':'120000'}]}
    context = await ConversationContextBuilder(repo).build(repo.alice,repo.conversation_id,'Continue')
    assert context.recent_turns[-1].human_inputs[-1]['answer'] == '120000'
    assert 'Payment month' in context.summary
    assert '120000' in context.summary

@pytest.mark.anyio
async def test_model_route_schema_restricts_actual_capabilities_and_requires_question():
    schemas=[]
    class Model:
        def with_structured_output(self,schema,**kwargs):
            schemas.append(schema);return self
        async def ainvoke(self,messages):
            return {'parsed':{'route':'execute','reason':'Analyse orders','capability':'generic_artifact'}}
    provider=build_model_route_provider(Model())
    await provider({'message':'Analyse','available_capabilities':['generic_artifact']})
    await provider({'message':'Research','available_capabilities':['shopping_research']})
    assert schemas[0]['properties']['capability']['enum']==[None,'generic_artifact']
    assert schemas[1]['properties']['capability']['enum']==[None,'shopping_research']
    assert 'clarification_question' in schemas[0]['required']


@pytest.mark.anyio
async def test_route_provider_repairs_plain_answer_once_without_guessing_route():
    class Structured:
        calls = 0
        async def ainvoke(self, messages):
            self.calls += 1
            if self.calls == 1:
                return {'parsed':None,'raw':SimpleNamespace(content='项目代号是蓝杉。',tool_calls=[]),'parsing_error':ValueError('missing tool')}
            assert '只返回一个符合所给路由结构的函数调用' in messages[-1].content
            return {'parsed':{'route':'respond','reason':'交流'},'raw':None,'parsing_error':None}
    class Model:
        structured = Structured()
        def with_structured_output(self, schema, **kwargs):return self.structured
    model=Model(); decision=await build_model_route_provider(model)({'message':'项目代号是什么'})
    assert decision.route == 'respond'
    assert model.structured.calls == 2


@pytest.mark.anyio
async def test_route_provider_prefers_tool_arguments_over_assistant_prose():
    class Structured:
        async def ainvoke(self, messages):
            return {'parsed':None,'raw':SimpleNamespace(content='我将进行交流。',tool_calls=[{'args':{'route':'respond','reason':'交流'}}]),'parsing_error':ValueError('parser')}
    class Model:
        def with_structured_output(self, schema, **kwargs):return Structured()
    assert (await build_model_route_provider(Model())({'message':'你好'})).route == 'respond'

def test_first_contract_compiles_cited_requirement_without_replacement_target():
    from agent_harness.tasks.work_contract import compile_model_contract, merge_contract
    request = 'Create report.json.\nConfirmed threshold is five.'
    proposal = {'requirements': [{'topic': 'threshold', 'source_id': 'U2', 'replaces': ['U2']}]}
    compiled = compile_model_contract(proposal, request, {}, [], {})
    merged = merge_contract({}, request, compiled, [], source_inputs={})
    assert merged['active'][0]['quote'] == 'Confirmed threshold is five.'
    assert merged['superseded'] == []
