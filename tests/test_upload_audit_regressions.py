"""Regressions found by exercising the company-review delivery."""
from public_eval_fixtures import fixture_dataset
from contextlib import contextmanager
from types import SimpleNamespace
import logging
import pytest
from agent_harness.evals.contracts import EvalCase
from agent_harness.evals.scorers import score_trial
from test_eval_contracts import case
from test_eval_scorers import event, snapshot


@pytest.mark.parametrize("usage", [
    {"token_usage": {"total_tokens": 18}},
    {"usage_metadata": {"input_tokens": 11, "output_tokens": 7}},
    {"total_tokens": 18},
])
def test_standard_provider_usage_is_counted(usage):
    result=score_trial(EvalCase.model_validate(case()),snapshot(events=[
        event(1,"model_start",model_call="a"),
        event(2,"model_usage",model_call="a",usage=usage)]))
    assert result.efficiency["tokens"]==18


def test_partial_usage_is_not_presented_as_complete_tokens():
    result=score_trial(EvalCase.model_validate(case()),snapshot(events=[
        event(1,"model_start",model_call="a"),event(2,"model_usage",model_call="a",usage={"total_tokens":18}),
        event(3,"model_start",model_call="b"),event(4,"model_usage",model_call="b",usage=None)]))
    assert result.efficiency["tokens"] is None
    assert result.efficiency["token_observed_total"]==18


def test_initial_write_cannot_be_hidden_by_a_later_repair_write():
    definition=case(expected={"required_tools":["read_text","write_text"],
                              "required_order":[["read_text","write_text"]]})
    result=score_trial(EvalCase.model_validate(definition),snapshot(events=[
        event(1,"tool_start",call_id="a",tool="write_text"),
        event(2,"tool_start",call_id="b",tool="read_text"),
        event(3,"tool_start",call_id="c",tool="write_text")]))
    assert result.metrics["trajectory_rule_pass_rate"].value==0


def test_sync_postgres_checkpoint_normalizes_sqlalchemy_url(monkeypatch):
    from agent_harness.engine.runtime import Harness
    from langgraph.checkpoint.postgres import PostgresSaver
    seen=[]
    @contextmanager
    def opened(dsn):
        seen.append(dsn)
        yield SimpleNamespace(setup=lambda:None)
    monkeypatch.setattr(PostgresSaver,"from_conn_string",opened)
    monkeypatch.setenv("HARNESS_AUDIT_TEST_DSN","postgresql+asyncpg://audit:synthetic@localhost/test")
    with Harness.__new__(Harness).saver(SimpleNamespace(checkpoint="postgres",postgres_dsn_env="HARNESS_AUDIT_TEST_DSN")):
        pass
    assert seen==["postgresql://audit:synthetic@localhost/test"]


@pytest.mark.parametrize("problem",["same_codes","short_jwt"])
def test_unsafe_service_credentials_are_rejected(tmp_path,monkeypatch,problem):
    from agent_harness.infrastructure.config import ServiceSettings
    values={"HARNESS_POSTGRES_DSN":"postgresql+asyncpg://localhost/audit",
            "HARNESS_DATABASE_NAME":"audit","HARNESS_REDIS_URL":"redis://localhost/0",
            "HARNESS_JWT_SECRET":"s"*48,"HARNESS_ACCESS_LOGIN_ENABLED":"true",
            "HARNESS_ACCESS_CODE":"normal-fixture-code","HARNESS_ADMIN_ACCESS_CODE":"admin-fixture-code",
            "HARNESS_EMAIL_LOGIN_ENABLED":"false"}
    values["HARNESS_ADMIN_ACCESS_CODE" if problem=="same_codes" else "HARNESS_JWT_SECRET"] = (
        values["HARNESS_ACCESS_CODE"] if problem=="same_codes" else "x")
    for name,value in values.items():monkeypatch.setenv(name,value)
    with pytest.raises(ValueError):ServiceSettings.from_env(tmp_path/"absent.env")


def test_project_exception_logs_redact_configured_secrets(monkeypatch,capsys):
    from agent_harness.infrastructure.logger import setup_logger
    key="synthetic-private-audit-key-123456789"
    monkeypatch.setenv("HARNESS_API_KEY",key)
    logger=setup_logger("audit-secret-logging")
    try:
        try:raise RuntimeError("request failed with "+key)
        except RuntimeError:logger.exception("model failed")
        output=capsys.readouterr().err
        assert key not in output
        assert "RuntimeError" in output and "[REDACTED]" in output
    finally:
        for handler in logger.handlers[:]:logger.removeHandler(handler);handler.close()


@pytest.mark.parametrize("case_id",["read-before-write","inspect-files","input-grounding"])
def test_input_fixture_follows_current_required_planning_guard(case_id,tmp_path):
    from pathlib import Path
    from agent_harness.evals.contracts import load_dataset
    from agent_harness.evals.fixtures import fixture_model
    from agent_harness.engine.runtime import Harness
    from test_harness import settings
    definition=next(c for c in load_dataset(fixture_dataset(tmp_path / 'all.jsonl')).cases if c.case_id==case_id)
    h=Harness(settings(tmp_path),lambda:fixture_model(definition))
    rid=h.create(definition.task)
    assert h.execute(rid)["status"]==definition.expected.expected_status
    calls=[e["data"]["tool"] for e in h.ledger.events(rid) if e["type"]=="tool_start"]
    assert calls[0]=="write_todos"
