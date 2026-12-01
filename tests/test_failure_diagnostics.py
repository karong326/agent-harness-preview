import httpx
import pytest
from openai import APIConnectionError, BadRequestError

from agent_harness.validation.diagnostics import describe_failure


def test_output_length_exhaustion_is_not_network_quota_or_unknown_failure():
    from agent_harness.validation.diagnostics import ModelOutputLimitError
    result=describe_failure(ModelOutputLimitError('private payload'))
    assert result['category']=='model_output_limit'
    assert result['retryable'] is False
    assert 'private' not in str(result)
    assert '局部' in result['action']


def test_connection_chain_reports_direction_without_secrets():
    cause = httpx.ConnectError('private-proxy-address and API-key')
    error = APIConnectionError(request=httpx.Request('POST', 'https://provider.invalid'))
    error.__cause__ = cause
    result = describe_failure(error)
    assert result['category'] == 'model_connection'
    assert result['cause_types'] == ['APIConnectionError', 'ConnectError']
    assert '模型 API 连接失败' in result['message']
    assert 'private-proxy' not in str(result) and 'API-key' not in str(result)
    assert '网络' in result['action']


def test_context_limit_is_not_misdiagnosed_as_network():
    request = httpx.Request('POST', 'https://provider.invalid')
    error = BadRequestError('maximum context length exceeded', response=httpx.Response(400, request=request),
                            body={'error': {'code': 'context_length_exceeded'}})
    result = describe_failure(error)
    assert result['category'] == 'context_limit'
    assert '上下文' in result['message']
    assert result['retryable'] is False


def test_read_timeout_and_unknown_error_have_distinct_actions():
    timeout = describe_failure(httpx.ReadTimeout('secret'))
    unknown = describe_failure(ValueError('private detail'))
    assert timeout['category'] == 'model_timeout'
    assert unknown['category'] == 'service_error'
    assert 'private detail' not in str(unknown)


def test_review_failure_distinguishes_invalid_response_from_transport_without_raw_detail():
    from agent_harness.validation.diagnostics import describe_review_failure
    from agent_harness.validation.checks import ReviewProtocolError
    invalid=describe_review_failure(ReviewProtocolError('PRIVATE_REPORT'))
    timeout=describe_review_failure(httpx.ReadTimeout('PRIVATE_KEY'))
    assert invalid['category']=='review_protocol'
    assert '格式或证据' in invalid['message']
    assert timeout['category']=='model_timeout'
    assert 'PRIVATE' not in str([invalid,timeout])


def test_review_outage_records_sanitized_direction_in_result_and_public_answer(tmp_path):
    from types import SimpleNamespace
    from agent_harness.tasks.contracts import Task,Check
    from agent_harness.artifacts.workspace import Workspace
    from agent_harness.validation.checks import verify
    from agent_harness.conversations.service import run_delivery
    import json
    class BrokenReviewer:
        def with_structured_output(self,*a,**k):return self
        def invoke(self,*a,**k):raise httpx.ReadTimeout('PRIVATE_KEY')
    area=Workspace(tmp_path);area.write('report.md','实际报告')
    events=[]
    result=verify(Task(user_id='u',objective='整理报告',checks=[Check(kind='exists',path='report.md')],rubric='检查内容'),
        area,SimpleNamespace(),lambda kind,**data:events.append((kind,data)),BrokenReviewer())
    finding=next(x for x in result.findings if x.check=='rubric')
    assert json.loads(finding.evidence)['category']=='model_timeout'
    assert 'PRIVATE' not in str(result.model_dump())
    assert any(kind=='review_error' for kind,data in events)
    answer=run_delivery({'status':'failed_acceptance','review_retryable':True,'review':result.model_dump()})
    assert '模型 API 响应超时' in answer
    assert '不会重新执行' in answer


def test_model_error_callback_records_stage_size_and_cause():
    from agent_harness.engine.runtime import TokenEvents
    from langchain_core.messages import HumanMessage
    from unittest.mock import Mock
    events=[]
    cb=TokenEvents(lambda kind, **data: events.append((kind,data)),Mock())
    cb.on_chat_model_start({},[[HumanMessage(content='PRIVATE_BODY')]],run_id='call',metadata={'lc_source':'summarization'})
    cb.on_llm_error(httpx.ConnectError('PRIVATE_KEY'),run_id='call')
    start=events[0][1];failure=events[-1][1]
    assert start['stage']=='summarization' and start['message_chars']>=12
    assert failure['stage']=='summarization' and failure['elapsed_seconds']>=0
    assert 'PRIVATE' not in str(events)


def test_model_factory_obeys_explicit_network_path():
    from agent_harness.engine.models import create_model
    from agent_harness.tasks.contracts import ModelConfig
    from unittest.mock import patch
    import os
    config=ModelConfig(model='test',base_url='https://provider.invalid',trust_env=False)
    with patch.dict(os.environ,{'HARNESS_API_KEY':'test-key'}):
        model=create_model(config,streaming=False)
    assert model.http_client.trust_env is False
    assert model.http_async_client.trust_env is False
    assert model.request_timeout.connect==10
    model.http_client.close()


@pytest.mark.parametrize('kind',['model','tool'])
def test_execution_budget_exhaustion_reports_limit_not_service_outage(tmp_path,kind):
    from agent_harness.engine.middleware import Budget
    from agent_harness.engine.runtime import Harness
    from test_harness import settings,task
    harness=Harness(settings(tmp_path));run_id=harness.create(task())
    budget=Budget(harness.ledger,run_id,1,1)
    budget.take(kind)
    with pytest.raises(RuntimeError) as caught:budget.take(kind)
    diagnosis=describe_failure(caught.value)
    assert diagnosis['category']=='execution_budget'
    assert diagnosis['retryable'] is False
    assert '预算' in diagnosis['message'] and '新任务' in diagnosis['action']
