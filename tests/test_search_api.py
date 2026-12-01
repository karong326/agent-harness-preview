import json
from types import SimpleNamespace
import httpx
from agent_harness.conversations.chat_research import ChatEvidence


def config():
    return SimpleNamespace(provider='tavily',enabled=True,api_key_env='HARNESS_TAVILY_API_KEY',max_results=5,max_searches=4)


def test_missing_search_key_never_sends_a_request(monkeypatch):
    from agent_harness.research.search_api import run_api_search
    monkeypatch.delenv('HARNESS_TAVILY_API_KEY',raising=False)
    monkeypatch.setattr(httpx,'Client',lambda **kw:(_ for _ in ()).throw(AssertionError('no request')))
    result=run_api_search(ChatEvidence(),config(),'成都博物馆')
    assert result['status']=='failed' and result['attempted'] is False


def test_api_leads_are_actual_filtered_results_and_key_is_never_recorded(monkeypatch):
    from agent_harness.research.search_api import run_api_search
    monkeypatch.setenv('HARNESS_TAVILY_API_KEY','synthetic-search-key')
    def handle(request):
        assert str(request.url)=='https://api.tavily.com/search'
        assert request.headers['Authorization']=='Bearer synthetic-search-key'
        payload=json.loads(request.content)
        assert payload['search_depth']=='basic' and payload['include_answer'] is False
        return httpx.Response(200,json={'results':[{'title':'Actual result','url':'https://example.com/guide','content':'Observed snippet'},
            {'title':'Private target','url':'http://127.0.0.1/private','content':'bad'}]})
    client=httpx.Client
    monkeypatch.setattr(httpx,'Client',lambda **kw:client(transport=httpx.MockTransport(handle),**kw))
    store=ChatEvidence();result=run_api_search(store,config(),'public query')
    assert result['page_kind']=='search' and result['status']=='ok'
    assert len(result['links'])==1 and result['links'][0]['url']=='https://example.com/guide'
    assert 'synthetic-search-key' not in json.dumps(result) and 'synthetic-search-key' not in json.dumps(store.records)


def test_api_query_budget_is_enforced_from_saved_observations(monkeypatch):
    from agent_harness.research.search_api import run_api_search
    monkeypatch.setenv('HARNESS_TAVILY_API_KEY','synthetic-search-key')
    store=ChatEvidence()
    for _ in range(4):store.save({'url':'https://api.tavily.com/search','status':'ok','text':'leads','links':[]})
    monkeypatch.setattr(httpx,'Client',lambda **kw:(_ for _ in ()).throw(AssertionError('budget must prevent request')))
    assert run_api_search(store,config(),'different query')['attempted'] is False
