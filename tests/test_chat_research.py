from langchain_core.messages import AIMessage, AIMessageChunk, ToolMessage
from langchain_core.tools import tool
import pytest

from agent_harness.conversations.contracts import ConversationContext
from agent_harness.conversations.chat_research import build_research_responder


@pytest.mark.anyio
async def test_plain_reply_keeps_streaming_instead_of_waiting_for_whole_answer():
    class Model:
        def bind_tools(self, tools):
            return self
        async def astream(self, messages):
            yield AIMessageChunk(content='first ')
            yield AIMessageChunk(content='second')
    parts = [part async for part in build_research_responder(Model(), lambda: [])(
        ConversationContext(), 'hello')]
    assert parts == ['first ', 'second']


@pytest.mark.anyio
async def test_chat_executes_readonly_tool_and_publishes_actual_progress():
    @tool
    def web_open(url: str) -> dict:
        """Read a public page."""
        return {'url': url, 'title': 'Observed source', 'status': 'ok', 'text': 'Observed facts'}

    class Model:
        def bind_tools(self, tools):
            assert [item.name for item in tools] == ['web_open']
            return self

        async def ainvoke(self, messages):
            if isinstance(messages[-1], ToolMessage):
                assert 'Observed facts' in messages[-1].content
                return AIMessage(content='According to the source: Observed facts')
            return AIMessage(content='', tool_calls=[{
                'id': 'read-1', 'name': 'web_open', 'args': {'url': 'https://example.com/source'}}])

    respond = build_research_responder(Model(), lambda: [web_open])
    parts = [part async for part in respond(ConversationContext(), 'read the source')]
    progress = [part for part in parts if isinstance(part, dict)]
    assert [part['status'] for part in progress] == ['started', 'completed']
    assert progress[-1]['sources'][0]['title'] == 'Observed source'
    assert 'Observed facts' in ''.join(part for part in parts if isinstance(part, str))


@pytest.mark.anyio
async def test_chat_denies_unlisted_write_and_bounds_repeated_calls():
    class Model:
        def bind_tools(self, _tools):
            return self

        async def ainvoke(self, _messages):
            return AIMessage(content='', tool_calls=[{
                'id': 'write-1', 'name': 'write_text', 'args': {'path': 'x', 'content': 'bad'}}])

    respond = build_research_responder(Model(), lambda: [], max_calls=2)
    parts = [part async for part in respond(ConversationContext(), 'write')]
    assert len([part for part in parts if isinstance(part, dict) and part['status'] == 'failed']) == 2
    assert '查询次数上限' in parts[-1]


def test_factory_only_exposes_readonly_tools_and_isolates_evidence():
    from agent_harness.conversations.chat_research import create_chat_tools
    from types import SimpleNamespace
    tools = create_chat_tools(SimpleNamespace(search_providers=[]))
    assert {item.name for item in tools} == {'web_search', 'web_open', 'web_follow', 'web_evidence'}
    assert all(item.metadata.get('readonly') for item in tools)


def test_real_reader_can_use_chat_evidence_without_a_harness_run(monkeypatch):
    import httpx
    from types import SimpleNamespace
    from agent_harness.tasks.contracts import JinaConfig
    from agent_harness.conversations.chat_research import create_chat_tools
    client=httpx.Client
    body='Actual source facts. '*15
    transport=httpx.MockTransport(lambda request:httpx.Response(200,json={'code':200,'data':{'url':'https://example.com/','title':'Observed','content':body}}))
    monkeypatch.setenv('HARNESS_JINA_API_KEY','test-secret')
    monkeypatch.setattr('agent_harness.research.browser._resolve_hostname',lambda *args:(('1.1.1.1',),False))
    monkeypatch.setattr('agent_harness.research.jina.httpx.Client',lambda **kwargs:client(transport=transport,**kwargs))
    tools={x.name:x for x in create_chat_tools(SimpleNamespace(search_providers=[],jina=JinaConfig(enabled=True)))}
    result=tools['web_open'].invoke({'url':'https://example.com/'})
    assert result['status']=='ok' and result['text']==body
    assert tools['web_evidence'].invoke({'evidence_id':result['evidence_id']})['title']=='Observed'


def test_chat_reader_keeps_the_source_failure_budget_without_a_run(monkeypatch):
    from agent_harness.conversations.chat_research import ChatEvidence
    from agent_harness.research.browser import BrowserReader
    store=ChatEvidence()
    for _ in range(2):store.save({'url':'https://example.com/','status':'blocked','text':'','links':[]})
    monkeypatch.setattr('agent_harness.research.browser.subprocess.Popen',lambda *a,**k:pytest.fail('must not repeat blocked source'))
    result=BrowserReader(store).read('https://example.com/other')
    assert result['attempted'] is False and result['limit_reason']=='source_failures'


def test_evidence_is_isolated_and_source_urls_do_not_persist_credentials():
    from agent_harness.conversations.chat_research import ChatEvidence, public_source
    one, two = ChatEvidence(), ChatEvidence()
    record = one.save({'url': 'https://example.com/page?token=private', 'text': 'facts'})
    assert one.get(record['evidence_id'])['text'] == 'facts'
    with pytest.raises(ValueError):
        two.get(record['evidence_id'])
    assert public_source(record)[0]['url'] == 'https://example.com/page'
    assert public_source({'url': 'http://127.0.0.1/private'}) == []


@pytest.mark.anyio
async def test_blocked_and_busy_sources_are_not_reported_as_complete():
    @tool
    def web_open(url: str) -> dict:
        """Read public source."""
        return {'error': 'browser is busy; retry later'}
    class Model:
        def bind_tools(self, tools):
            return self
        async def ainvoke(self, messages):
            if isinstance(messages[-1], ToolMessage):
                return AIMessage(content='查询未完成')
            return AIMessage(content='', tool_calls=[{'id': '1', 'name': 'web_open',
                'args': {'url': 'https://example.com'}}])
    parts = [part async for part in build_research_responder(Model(), lambda: [web_open])(
        ConversationContext(), '查询')]
    assert parts[1]['status'] == 'failed'


@pytest.mark.anyio
async def test_all_failed_sources_do_not_publish_remembered_phone_or_hours():
    @tool
    def web_open(url:str)->dict:
        """Read a source."""
        return {'status':'blocked','url':url,'text':'','links':[]}
    class Model:
        def bind_tools(self,tools):return self
        async def ainvoke(self,messages):
            if isinstance(messages[-1],ToolMessage):return AIMessage(content='通常联系电话028-12345678，开放到17点。')
            return AIMessage(content='',tool_calls=[{'id':'1','name':'web_open','args':{'url':'https://example.com/'}}])
    parts=[x async for x in build_research_responder(Model(),lambda:[web_open])(ConversationContext(),'查开放时间和预约方式')]
    answer=''.join(x for x in parts if isinstance(x,str))
    assert '028-12345678' not in answer and '17点' not in answer
    assert '未读取到可核验' in answer
