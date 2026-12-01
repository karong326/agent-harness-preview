"""Tracing is optional and never owns a Harness result."""

import pytest
from langchain_core.messages import AIMessage

from test_harness import ScriptModel, action, authenticated_app, settings, task


def test_trace_settings_are_disabled_by_default_and_validate_inputs(monkeypatch):
    from agent_harness.infrastructure.tracing import TraceSettings

    for name in ("HARNESS_OTEL_ENABLED", "HARNESS_OTEL_SAMPLE_RATIO",
                 "HARNESS_OTEL_EXPORTER_OTLP_ENDPOINT"):
        monkeypatch.delenv(name, raising=False)
    settings = TraceSettings.from_env()
    assert settings.enabled is False
    assert settings.service_name == "agent-harness"
    assert settings.endpoint == "http://127.0.0.1:4318/v1/traces"
    monkeypatch.setenv("HARNESS_OTEL_ENABLED", "true")
    monkeypatch.setenv("HARNESS_OTEL_SAMPLE_RATIO", "1.1")
    with pytest.raises(ValueError, match='采样'):
        TraceSettings.from_env()
    monkeypatch.setenv("HARNESS_OTEL_SAMPLE_RATIO", "0.5")
    monkeypatch.setenv("HARNESS_OTEL_EXPORTER_OTLP_ENDPOINT", "http://other.host/incorrect")
    with pytest.raises(ValueError, match="端点"):
        TraceSettings.from_env()


def test_enabled_tracing_exports_real_spans_and_disabled_is_noop():
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from agent_harness.infrastructure.tracing import TraceSettings, open_tracing

    exporter = InMemorySpanExporter()
    disabled = open_tracing(TraceSettings(enabled=False), exporter=exporter)
    with disabled.tracer.start_as_current_span("ignored"):
        pass
    disabled.force_flush()
    assert exporter.get_finished_spans() == ()

    enabled = open_tracing(TraceSettings(enabled=True), exporter=exporter)
    with enabled.tracer.start_as_current_span("harness.run.attempt") as span:
        span.set_attribute("harness.run_id", "run-1")
    assert enabled.force_flush()
    spans = exporter.get_finished_spans()
    assert len(spans) == 1
    assert spans[0].context.trace_id != 0
    assert spans[0].attributes["harness.run_id"] == "run-1"
    enabled.shutdown()


def test_run_attempt_has_real_status_and_safe_identity(tmp_path):
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from agent_harness.engine.runtime import Harness
    from agent_harness.infrastructure.tracing import TraceSettings, open_tracing

    exporter = InMemorySpanExporter()
    tracing = open_tracing(TraceSettings(enabled=True), exporter=exporter)
    model = ScriptModel(responses=[action("write_text", {"path": "result.txt", "content": "accepted"}, "one"),
                                   AIMessage(content="Done")])
    harness = Harness(settings(tmp_path), lambda: model, tracing=tracing)
    run_id = harness.create(task())
    assert harness.execute(run_id)["status"] == 'succeeded'
    tracing.force_flush()
    spans = [span for span in exporter.get_finished_spans() if span.name == "harness.run.attempt"]
    assert len(spans) == 1
    assert spans[0].attributes["harness.run_id"] == run_id
    assert spans[0].attributes["harness.attempt"] == 1
    assert spans[0].attributes["harness.status"] == 'succeeded'
    assert "accepted" not in str(spans[0].attributes)
    tracing.shutdown()


def test_async_executor_keeps_parent_trace(tmp_path):
    import asyncio
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from agent_harness.engine.runtime import Harness
    from agent_harness.infrastructure.tracing import TraceSettings, open_tracing

    exporter = InMemorySpanExporter()
    tracing = open_tracing(TraceSettings(enabled=True), exporter=exporter)
    model = ScriptModel(responses=[action("write_text", {"path": "result.txt", "content": "accepted"}, "one"),
                                   AIMessage(content="Done")])
    harness = Harness(settings(tmp_path), lambda: model, tracing=tracing)
    run_id = harness.create(task())
    with tracing.tracer.start_as_current_span("request"):
        assert asyncio.run(harness.aexecute(run_id))["status"] == 'succeeded'
    tracing.force_flush()
    spans = {span.name: span for span in exporter.get_finished_spans()}
    assert spans["harness.run.attempt"].parent.span_id == spans["request"].context.span_id
    tracing.shutdown()


def test_fastapi_http_span_omits_query_and_uses_real_trace(tmp_path):
    from fastapi.testclient import TestClient
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from agent_harness.engine.runtime import Harness
    from agent_harness.infrastructure.tracing import TraceSettings, open_tracing

    exporter = InMemorySpanExporter()
    tracing = open_tracing(TraceSettings(enabled=True), exporter=exporter)
    app, _ = authenticated_app(Harness(settings(tmp_path)), tracing=tracing)
    with TestClient(app) as client:
        assert client.get('/health/live?secret=DO_NOT_EXPORT', headers={
            'Authorization': 'Bearer SECRET_TOKEN', 'User-Agent': 'SECRET_AGENT',
        }).status_code == 200
    tracing.force_flush()
    spans = exporter.get_finished_spans()
    assert any(span.kind.name == 'SERVER' for span in spans)
    assert 'DO_NOT_EXPORT' not in str([span.attributes for span in spans])
    assert 'SECRET_TOKEN' not in str([span.attributes for span in spans])
    assert 'SECRET_AGENT' not in str([span.attributes for span in spans])
    tracing.shutdown()


def test_api_background_run_stays_in_submission_trace(tmp_path):
    import time
    from fastapi.testclient import TestClient
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from agent_harness.engine.runtime import Harness
    from agent_harness.infrastructure.tracing import TraceSettings, open_tracing

    exporter = InMemorySpanExporter()
    tracing = open_tracing(TraceSettings(enabled=True), exporter=exporter)
    model = ScriptModel(responses=[action("write_text", {"path": "result.txt", "content": "accepted"}, "one"),
                                   AIMessage(content="Done")])
    harness = Harness(settings(tmp_path), lambda: model, tracing=tracing)
    app, headers = authenticated_app(harness, tracing=tracing)
    with TestClient(app) as client:
        created = client.post('/runs', headers=headers, json={
            'objective': 'Write accepted text',
            'checks': [{'kind': 'contains', 'path': 'result.txt', 'expected': 'accepted'}],
        })
        assert created.status_code == 201
        run_id = created.json()['run_id']
        started = client.post(f'/runs/{run_id}/execute', headers=headers)
        assert started.status_code == 202
        deadline = time.monotonic() + 10
        while harness.inspect(run_id)['status'] in {'created', 'running'} and time.monotonic() < deadline:
            time.sleep(.05)
        assert harness.inspect(run_id)['status'] == 'succeeded'
        while not any(span.name == 'harness.run.attempt' for span in exporter.get_finished_spans()) and time.monotonic() < deadline:
            time.sleep(.05)
    tracing.force_flush()
    spans = exporter.get_finished_spans()
    submitted = next(span for span in spans if span.attributes.get('http.route') == '/runs/{run_id}/execute'
                     and span.kind.name == 'SERVER')
    attempt = next(span for span in spans if span.name == 'harness.run.attempt')
    assert attempt.context.trace_id == submitted.context.trace_id
    assert attempt.parent.span_id == submitted.context.span_id
    tracing.shutdown()


def test_cli_run_creates_parent_span(tmp_path, monkeypatch):
    import json
    import sys
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from agent_harness import cli
    from agent_harness.engine.runtime import Harness
    from agent_harness.infrastructure.tracing import TraceSettings, open_tracing

    exporter = InMemorySpanExporter()
    tracing = open_tracing(TraceSettings(enabled=True), exporter=exporter)
    model = ScriptModel(responses=[action("write_text", {"path": "result.txt", "content": "accepted"}, "one"),
                                   AIMessage(content="Done")])
    configuration = settings(tmp_path)
    task_file = tmp_path / 'task.json'
    task_file.write_text(json.dumps(task().model_dump(mode='json', by_alias=True)), encoding='utf-8')
    monkeypatch.setattr(cli, 'load_settings', lambda _: configuration)
    monkeypatch.setattr(cli, 'Harness', lambda config, tracing=None: Harness(config, lambda: model, tracing=tracing))
    monkeypatch.setattr(cli, 'open_tracing', lambda _: tracing, raising=False)
    monkeypatch.setattr(sys, 'argv', ['harness', '--config', str(tmp_path / 'harness.yaml'), 'run', str(task_file)])
    cli.main()
    tracing.force_flush()
    spans = {span.name: span for span in exporter.get_finished_spans()}
    assert spans['harness.run.attempt'].parent.span_id == spans['harness.cli'].context.span_id
    tracing.shutdown()


def test_resume_is_a_new_trace_for_the_same_business_run(tmp_path):
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from agent_harness.engine.runtime import Harness
    from agent_harness.infrastructure.tracing import TraceSettings, open_tracing

    exporter = InMemorySpanExporter()
    tracing = open_tracing(TraceSettings(enabled=True), exporter=exporter)
    model = ScriptModel(responses=[action("write_text", {"path": "result.txt", "content": "accepted"}, "one"),
                                   AIMessage(content="Done")])
    harness = Harness(settings(tmp_path, approve_tools=['write_text']), lambda: model, tracing=tracing)
    run_id = harness.create(task())
    assert harness.execute(run_id)['status'] == 'waiting'
    assert harness.execute(run_id, resume=True, decision='approve')['status'] == 'succeeded'
    tracing.force_flush()
    attempts = [span for span in exporter.get_finished_spans() if span.name == 'harness.run.attempt']
    assert [(span.attributes['harness.attempt'], span.attributes['harness.status']) for span in attempts] == [
        (1, 'waiting'), (2, 'succeeded'),
    ]
    assert attempts[0].context.trace_id != attempts[1].context.trace_id
    assert {span.attributes['harness.run_id'] for span in attempts} == {run_id}
    tracing.shutdown()


def test_agent_model_and_tool_spans_omit_arguments_and_response(tmp_path):
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from agent_harness.engine.runtime import Harness
    from agent_harness.infrastructure.tracing import TraceSettings, open_tracing

    exporter = InMemorySpanExporter()
    tracing = open_tracing(TraceSettings(enabled=True), exporter=exporter)
    model = ScriptModel(responses=[action("write_text", {
        "path": "result.txt", "content": "accepted SECRET_ARGUMENT",
    }, "one"), AIMessage(content="SECRET_RESPONSE")])
    harness = Harness(settings(tmp_path), lambda: model, tracing=tracing)
    run_id = harness.create(task())
    assert harness.execute(run_id)['status'] == 'succeeded'
    tracing.force_flush()
    spans = exporter.get_finished_spans()
    attempt = next(span for span in spans if span.name == 'harness.run.attempt')
    models = [span for span in spans if span.name == 'agent.model']
    tools = [span for span in spans if span.name == 'agent.tool']
    assert models and tools
    assert all(span.context.trace_id == attempt.context.trace_id for span in models + tools)
    assert tools[0].attributes['tool.name'] == 'write_text'
    assert tools[0].attributes['agent.name'] == 'coordinator'
    attributes = str([span.attributes for span in spans])
    assert 'SECRET_ARGUMENT' not in attributes
    assert 'SECRET_RESPONSE' not in attributes
    tracing.shutdown()


def test_graph_and_check_spans_follow_the_run_attempt(tmp_path):
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from agent_harness.engine.runtime import Harness
    from agent_harness.infrastructure.tracing import TraceSettings, open_tracing

    exporter = InMemorySpanExporter()
    tracing = open_tracing(TraceSettings(enabled=True), exporter=exporter)
    model = ScriptModel(responses=[action("write_text", {"path": "result.txt", "content": "accepted"}, "one"),
                                   AIMessage(content="Done")])
    harness = Harness(settings(tmp_path), lambda: model, tracing=tracing)
    run_id = harness.create(task())
    assert harness.execute(run_id)['status'] == 'succeeded'
    tracing.force_flush()
    spans = exporter.get_finished_spans()
    attempt = next(span for span in spans if span.name == 'harness.run.attempt')
    for name in ('harness.graph.execute', 'harness.graph.verify', 'harness.graph.deliver', 'harness.check'):
        matches = [span for span in spans if span.name == name]
        assert matches, name
        assert all(span.context.trace_id == attempt.context.trace_id for span in matches)
    check = next(span for span in spans if span.name == 'harness.check')
    assert check.attributes['check.kind'] == 'contains'
    assert check.attributes['check.passed'] is True
    assert 'result.txt' not in str(check.attributes)
    tracing.shutdown()


def test_otlp_http_export_reaches_local_receiver_and_disconnect_does_not_change_run(tmp_path):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
    from agent_harness.engine.runtime import Harness
    from agent_harness.infrastructure.tracing import TraceSettings, open_tracing

    received = []

    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers['Content-Length']))
            received.append((self.path, ExportTraceServiceRequest.FromString(body)))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Receiver)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    endpoint = f'http://127.0.0.1:{server.server_port}/v1/traces'
    tracing = open_tracing(TraceSettings(enabled=True, endpoint=endpoint, exporter_timeout=.2))
    model = ScriptModel(responses=[action('write_text', {'path': 'result.txt', 'content': 'accepted'}, 'one'),
                                   AIMessage(content='Done')])
    harness = Harness(settings(tmp_path / 'connected'), lambda: model, tracing=tracing)
    run_id = harness.create(task())
    assert harness.execute(run_id)['status'] == 'succeeded'
    assert tracing.force_flush()
    assert received and all(path == '/v1/traces' for path, _ in received)
    spans = [span for _, request in received for resource in request.resource_spans
             for scope in resource.scope_spans for span in scope.spans]
    assert {'harness.run.attempt', 'agent.model', 'agent.tool', 'harness.check'} <= {
        span.name for span in spans
    }
    assert any(span.name == 'harness.run.attempt' and any(
        attr.key == 'harness.run_id' and attr.value.string_value == run_id for attr in span.attributes
    ) for span in spans)
    tracing.shutdown()
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)

    disconnected = open_tracing(TraceSettings(enabled=True, endpoint=endpoint, exporter_timeout=.2))
    other_model = ScriptModel(responses=[action('write_text', {'path': 'result.txt', 'content': 'accepted'}, 'one'),
                                         AIMessage(content='Done')])
    other = Harness(settings(tmp_path / 'disconnected'), lambda: other_model, tracing=disconnected)
    other_run_id = other.create(task())
    assert other.execute(other_run_id)['status'] == 'succeeded'
    assert other.inspect(other_run_id)['status'] == 'succeeded'
    disconnected.force_flush()
    disconnected.shutdown()


def test_zero_sampling_exports_no_spans():
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from agent_harness.infrastructure.tracing import TraceSettings, open_tracing

    exporter = InMemorySpanExporter()
    tracing = open_tracing(TraceSettings(enabled=True, sample_ratio=0), exporter=exporter)
    with tracing.tracer.start_as_current_span('never-exported'):
        pass
    assert tracing.force_flush()
    assert exporter.get_finished_spans() == ()
    tracing.shutdown()


def test_failing_model_secret_is_not_recorded_in_span_events(tmp_path):
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from agent_harness.engine.runtime import Harness
    from agent_harness.infrastructure.tracing import TraceSettings, open_tracing

    class SecretFailure(ScriptModel):
        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            raise RuntimeError('SECRET_MODEL_RESPONSE')

    exporter = InMemorySpanExporter()
    tracing = open_tracing(TraceSettings(enabled=True), exporter=exporter)
    harness = Harness(settings(tmp_path), lambda: SecretFailure(responses=[]), tracing=tracing)
    run_id = harness.create(task())
    with pytest.raises(RuntimeError):
        harness.execute(run_id)
    tracing.force_flush()
    spans = exporter.get_finished_spans()
    assert spans
    assert 'SECRET_MODEL_RESPONSE' not in str([(span.attributes, span.events) for span in spans])
    tracing.shutdown()
