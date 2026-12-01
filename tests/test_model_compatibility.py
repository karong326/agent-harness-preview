import json

import httpx
from pydantic import BaseModel

from agent_harness.tasks.contracts import ModelConfig
from agent_harness.engine.models import create_model, structured_model


class Probe(BaseModel):
    ok: bool


def test_task_executor_requests_streaming_transport(monkeypatch):
    from types import SimpleNamespace
    import pytest
    from agent_harness.engine.agent import build_agent
    selected=[]
    def factory(config,*,streaming):
        selected.append(streaming)
        raise RuntimeError('factory captured')
    monkeypatch.setattr('agent_harness.engine.agent.create_model',factory)
    with pytest.raises(RuntimeError,match='factory captured'):
        build_agent(SimpleNamespace(model=object()),None,None,'run',[],set(),None)
    assert selected==[True]


def test_streamed_tool_arguments_are_assembled_before_return(monkeypatch):
    monkeypatch.setenv('HARNESS_API_KEY','test-key')
    requests=[]
    def respond(request):
        requests.append(json.loads(request.content))
        deltas=[{'role':'assistant','tool_calls':[{'index':0,'id':'call-test','type':'function','function':{'name':'write_text','arguments':'{"path":"'}}]},
            {'tool_calls':[{'index':0,'function':{'arguments':'计划.md","content":"完成"}'}}]}]
        chunks=[{'id':'probe','object':'chat.completion.chunk','model':'probe','choices':[{'index':0,'delta':d,'finish_reason':None}]} for d in deltas]
        chunks.append({'id':'probe','object':'chat.completion.chunk','model':'probe','choices':[{'index':0,'delta':{},'finish_reason':'tool_calls'}]})
        return httpx.Response(200,headers={'content-type':'text/event-stream'},content=(''.join('data: '+json.dumps(c)+'\n\n' for c in chunks)+'data: [DONE]\n\n').encode())
    model=create_model(ModelConfig(model='probe',base_url='http://localhost/v1'),streaming=True)
    client=httpx.Client(transport=httpx.MockTransport(respond))
    model.root_client=__import__('openai').OpenAI(api_key='test-key',base_url='http://localhost/v1',http_client=client)
    model.client=model.root_client.chat.completions
    result=model.invoke('写入文件')
    assert requests[0]['stream'] is True
    assert result.tool_calls[0]['args']=={'path':'计划.md','content':'完成'}


def test_intake_settings_are_low_variance_without_mutating_execution_settings():
    from agent_harness.engine.models import intake_model_config
    config=ModelConfig(model='qwen3.7-flash',base_url='http://localhost/v1',temperature=.7,
        extra_body={'enable_thinking':True,'other_option':'keep'})
    selected=intake_model_config(config)
    assert selected.temperature==0 and selected.extra_body=={'enable_thinking':False,'other_option':'keep'}
    assert config.temperature==.7 and config.extra_body['enable_thinking'] is True
    generic=intake_model_config(config.model_copy(update={'extra_body':{}}))
    assert generic.extra_body=={}  # 不向其他提供方盲加参数。


def test_configured_json_schema_avoids_forced_tool_choice(monkeypatch):
    monkeypatch.setenv("HARNESS_API_KEY", "test-key")
    requests = []
    def respond(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={"id": "probe", "model": "probe",
            "object": "chat.completion", "choices": [{"index": 0,
            "message": {"role": "assistant", "content": '{"ok":true}'},
            "finish_reason": "stop"}]})
    config = ModelConfig(model="probe", base_url="http://localhost/v1",
        structured_output_method="json_schema", extra_body={"enable_thinking": True})
    model = create_model(config, streaming=False)
    model.http_client = httpx.Client(transport=httpx.MockTransport(respond))
    model.root_client = __import__("openai").OpenAI(api_key="test-key",
        base_url=config.base_url, http_client=model.http_client)
    model.client = model.root_client.chat.completions
    result = structured_model(model, Probe, method="function_calling").invoke("Return JSON ok true")
    assert result.ok is True
    assert requests[0]["response_format"]["type"] == "json_schema"
    assert "tool_choice" not in requests[0]
    assert requests[0]["enable_thinking"] is True


def test_default_preserves_callers_structured_method():
    class Fake:
        def with_structured_output(self, schema, **kwargs):
            return kwargs
    assert structured_model(Fake(), Probe, method="function_calling", include_raw=True) == {
        "method": "function_calling", "include_raw": True}


def test_json_mode_includes_schema_and_uses_json_response_without_tools(monkeypatch):
    monkeypatch.setenv('HARNESS_API_KEY','test-key')
    requests=[]
    def respond(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200,json={'id':'probe','model':'probe','object':'chat.completion',
            'choices':[{'index':0,'message':{'role':'assistant','content':'{"ok":true}'},'finish_reason':'stop'}]})
    config=ModelConfig(model='probe',base_url='http://localhost/v1',structured_output_method='json_mode')
    model=create_model(config,streaming=False)
    client=httpx.Client(transport=httpx.MockTransport(respond))
    model.root_client=__import__('openai').OpenAI(api_key='test-key',base_url=config.base_url,http_client=client)
    model.client=model.root_client.chat.completions
    assert structured_model(model,Probe).invoke('判断是否可用').ok
    request=requests[0]
    assert request['response_format']=={'type':'json_object'}
    assert 'tool_choice' not in request
    assert '"required": ["ok"]' in request['messages'][0]['content']
