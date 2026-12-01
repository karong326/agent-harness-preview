"""测试本地测试台的公开入口、资源边界与任务恢复接口。

使用真实 FastAPI、账本及图，只替换远程模型；确保页面不是静态演示。
前端 SSE 分片、去重与回答拼接由 frontend/test 测试。
"""
import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

from agent_harness.engine.runtime import Harness
from test_harness import ScriptModel, action, authenticated_app, settings, task


def test_web_package_contract_expects_a_built_vue_entry():
    from agent_harness.app.assets import built_web_root

    assert (built_web_root() / "index.html").is_file()


def test_vue_page_asset_and_api_error_boundaries(tmp_path):
    app, headers = authenticated_app(Harness(settings(tmp_path)))
    with TestClient(app) as client:
        page = client.get('/chat')
        assert page.status_code == 200
        assert page.headers['content-type'].startswith('text/html')
        assert '/assets/' in page.text
        assert client.get('/assets/missing.js').status_code == 404
        for path in ('/api/missing', '/runs/missing'):
            result = client.get(path, headers=headers)
            assert result.status_code == 404
            assert 'text/html' not in result.headers['content-type']


def test_readiness_follows_lifespan_and_frontend_build(tmp_path):
    app, _ = authenticated_app(Harness(settings(tmp_path)))
    with TestClient(app) as client:
        assert client.get('/health/live').status_code == 200
        ready = client.get('/health/ready')
        assert ready.status_code == 200
        assert ready.json()['status'] == 'ready'


def test_missing_frontend_build_stays_not_ready(tmp_path, monkeypatch):
    monkeypatch.setattr('agent_harness.app.api.built_web_root', lambda: tmp_path / 'missing')
    app, _ = authenticated_app(Harness(settings(tmp_path)))
    with TestClient(app) as client:
        assert client.get('/chat').status_code == 503
        assert client.get('/health/ready').status_code == 503


def test_built_asset_has_correct_mime_and_traversal_is_blocked(tmp_path):
    from agent_harness.app.assets import built_web_root
    app, _ = authenticated_app(Harness(settings(tmp_path)))
    with TestClient(app) as client:
        assets = built_web_root() / 'assets'
        for file in assets.iterdir():
            response = client.get(f'/assets/{file.name}')
            assert response.status_code == 200
            if file.suffix == '.js':
                assert 'javascript' in response.headers['content-type']
            if file.suffix == '.css':
                assert 'text/css' in response.headers['content-type']
        assert client.get('/assets/..%2F.env').status_code == 404


def test_root_uses_one_vue_app_and_task_template_has_a_stable_path(tmp_path):
    from agent_harness.app.runs import RunCreateBody
    app, _ = authenticated_app(Harness(settings(tmp_path)))
    with TestClient(app) as client:
        html = client.get('/').text
        assert '/assets/' in html
        assert '/ui/app.js' not in html
        assert html.count('type="module"') == 1
        assert client.get('/ui/app.js').status_code == 404
        assert client.get('/templates/missing.json').status_code == 404
        response = client.get('/templates/shopping-task.json')
        assert response.status_code == 200
        template = RunCreateBody.model_validate(response.json())
        assert template.inputs == {}


def test_shopping_template_is_a_valid_task_not_fake_product_data(tmp_path):
    from agent_harness.app.runs import RunCreateBody
    app, _ = authenticated_app(Harness(settings(tmp_path)))
    with TestClient(app) as client:
        response = client.get('/templates/shopping-task.json')
        assert response.status_code == 200
        template = RunCreateBody.model_validate(response.json())
        assert "user_id" not in response.json()
        assert template.inputs == {}
        assert {c.path for c in template.checks} == {'purchase-list.json','purchase-report.md','purchase-report.html'}


@pytest.mark.parametrize('answer', ['预算500元', 'reject'])
def test_ui_can_replay_question_resume_and_download_artifact(tmp_path, answer):
    model = ScriptModel(responses=[
        action("ask_user", {"question": "请确认预算"}, "ask-1"),
        action("write_text", {"path": "result.txt", "content": "accepted"}, "write-1"),
        AIMessage(content="已交付"),
    ])
    harness = Harness(settings(tmp_path), lambda: model)
    app, headers = authenticated_app(harness)
    with TestClient(app) as client:
        payload = task().model_dump(mode="json", by_alias=True)
        payload.pop("user_id")
        run_id = client.post("/runs", json=payload, headers=headers).json()["run_id"]
        assert harness.execute(run_id)["status"] == "waiting"
        events = harness.ledger.events(run_id)
        question = next(e for e in events if e["type"] == "interrupt")
        request_id = question["data"]["requests"][0]["id"]
        assert "请确认预算" in client.get(f"/runs/{run_id}/events", headers=headers).text
        response = client.post(f"/runs/{run_id}/resume", json={"decision": {request_id: answer}}, headers=headers)
        assert response.status_code == 202
        import time
        for _ in range(150):
            if client.get(f"/runs/{run_id}", headers=headers).json()["status"] == "succeeded":
                break
            time.sleep(0.1)
        assert client.get(f"/runs/{run_id}", headers=headers).json()["status"] == "succeeded"
        assert client.get(f"/runs/{run_id}/artifacts/result.txt", headers=headers).text == "accepted"
        replay = client.get(f"/runs/{run_id}/events?after={question['id']}", headers=headers).text
        assert "event: done" in replay
        assert "event: interrupt" not in replay
