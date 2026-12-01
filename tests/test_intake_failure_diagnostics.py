import json

import pytest

from agent_harness.conversations.task_requirements import TaskRequirements
from test_conversation_service import ServiceRepository, HarnessSpy, build_service


@pytest.mark.anyio
@pytest.mark.parametrize('status,category,phrase', [
    (403, 'model_access', '模型 API 认证或访问权限未通过'),
    (429, 'model_rate_limit', '模型 API 请求频率受限'),
])
async def test_route_failure_exposes_safe_actionable_model_diagnosis(status, category, phrase):
    class ProviderError(RuntimeError):
        status_code = status

    def classify(_):
        raise ProviderError('private-provider-response https://private.example secret-value')

    repo, harness = ServiceRepository(), HarnessSpy()
    service = build_service(repo, harness, route_provider=classify)
    turn = await service.submit_task(repo.user_id, repo.conversation.id, 'new',
                                    TaskRequirements(objective='看看库存该怎么补'))
    await service.wait(turn.id)
    assert turn.status == 'failed' and not harness.created
    assert phrase in turn.answer
    assert '管理员' in turn.answer
    errors = [e.payload for e in repo.events if e.kind == 'error']
    assert errors[-1]['category'] == category
    assert errors[-1]['http_status'] == status
    public = turn.answer + json.dumps(errors, ensure_ascii=False)
    assert 'secret-value' not in public and 'private.example' not in public
