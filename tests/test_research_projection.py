"""Specify attested successful-Run projection into research persistence.

The tests use a real workspace-like ledger fixture and a recording repository.  They
define Task 3's boundary: only an accepted Run with an intact report and attested
artifacts may become a research projection; page bodies are never passed through.
"""
from __future__ import annotations

from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from agent_harness.research.projector import ResearchProjector, ResearchValidationError


class Ledger:
    def __init__(self, root: Path, events: list[dict], user_id):
        self.root, self._events, self.user_id = root, events, user_id

    def artifact_root(self, _run_id: str) -> Path:
        return self.root

    def events(self, _run_id: str, after: int = 0, limit: int = 1000):
        return [event for event in self._events if event["id"] > after][:limit]

    def run(self, _run_id: str):
        return {
            "user_id": str(self.user_id),
            "task": {"objective": "调查 DDR5 单条 32GB", "inputs": {}},
        }


class Harness:
    def __init__(self, ledger: Ledger, status="succeeded"):
        self.ledger, self.status = ledger, status

    def inspect(self, run_id: str):
        return {"run_id": run_id, "status": self.status}


class Repository:
    def __init__(self):
        self.projections = []

    async def project(self, user_id, conversation_id, turn_id, projection):
        self.projections.append((user_id, conversation_id, turn_id, projection))
        return SimpleNamespace(id=uuid4())

    async def list_tasks(self, _user_id, _conversation_id):
        return [SimpleNamespace(run_id=row[3].run_id) for row in self.projections]


@pytest.mark.anyio
async def test_generic_delivery_is_not_a_failed_research_projection(tmp_path):
    user_id = uuid4()
    harness = Harness(Ledger(tmp_path, [], user_id))
    harness.ledger.run = lambda _run_id: {'user_id':str(user_id), 'task':{'checks':[{'kind':'exists','path':'summary.json'}]}}
    repository = Repository()
    result = await ResearchProjector(harness, repository).project_succeeded_run(user_id, uuid4(), uuid4(), 'generic-run')
    assert result == 'not_applicable'
    assert repository.projections == []


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _attested_fixture(tmp_path: Path, user_id=None):
    user_id = user_id or uuid4()
    evidence_path = tmp_path / ".evidence" / "web" / ("a" * 32 + ".json")
    evidence_path.parent.mkdir(parents=True, exist_ok=True)
    evidence_path.write_text(json.dumps({
        "evidence_id": "a" * 32,
        "requested_url": "https://example.test/requested",
        "url": "https://example.test/product",
        "status": "ok",
        "title": "DDR5 32GB",
        "observed_at": "2026-09-16T12:00:00+00:00",
        "text": "SECRET FULL WEB PAGE BODY MUST NEVER REACH POSTGRES",
        "reading_limitations": ["库存待确认"],
    }, ensure_ascii=False), encoding="utf-8")
    generated_at = "2026-09-16T12:05:00+00:00"
    purchase = {
        "status": "research_only", "warning": "结算前仍需确认。", "generated_at": generated_at,
        "items": [{
            "title": "DDR5 32GB", "specification": "DDR5 单条 32GB", "url": "https://example.test/product",
            "evidence_id": "a" * 32, "quote": "DDR5 单条 32GB，价格 699 元。",
            "unit_price": "699.00", "quantity": 2, "currency": "CNY",
            "conditions": ["价格 699 元"], "unknowns": ["库存待确认"], "reason": "符合规格",
            "price_status": "page_displayed", "observed_at": "2026-09-16T12:00:00+00:00",
            "estimated_total": "1398.00",
        }],
    }
    reports = {}
    for name, content in {
        "purchase-list.json": json.dumps(purchase, ensure_ascii=False),
        "purchase-report.md": "# report",
        "purchase-report.html": "<html></html>",
    }.items():
        path = tmp_path / name
        path.write_text(content, encoding="utf-8")
        reports[name] = {"path": name, "sha256": _sha(path)}
    source = {"path": ".evidence/web/" + "a" * 32 + ".json", "sha256": _sha(evidence_path)}
    events = [{"id": 1, "type": "artifact_attested", "time": generated_at,
               "data": {"artifacts": list(reports.values()), "sources": [source]}}]
    return Harness(Ledger(tmp_path, events, user_id)), reports, user_id


def _attested_comparison_fixture(tmp_path: Path, user_id=None):
    harness, _, user_id = _attested_fixture(tmp_path, user_id)
    for name in ("purchase-list.json", "purchase-report.md", "purchase-report.html"):
        (tmp_path / name).unlink()
    generated_at = "2026-09-16T12:05:00+00:00"
    comparison = {
        "status": "research_only", "warning": "结算前仍需确认。", "generated_at": generated_at,
        "request": {"query": "DDR5 32GB", "quantity": 2},
        "recommendation": None,
        "candidates": [{
            "title": "DDR4 32GB", "status": "excluded", "reasons": ["generation conflicts"],
            "matched_preferences": [], "attributes": {"generation": "DDR4"},
            "evidence_id": "a" * 32, "url": "https://example.test/product",
            "quote": "DDR4 32GB，价格 499 元。", "specification": "DDR4 32GB",
            "unit_price": "499", "currency": "CNY", "quantity": 1,
            "observed_at": "2026-09-16T12:00:00+00:00",
            "evidence_path": ".evidence/web/" + "a" * 32 + ".json", "evidence_sha256": "a" * 64,
        }],
    }
    reports = {}
    for name, content in {
        "comparison-list.json": json.dumps(comparison, ensure_ascii=False),
        "comparison-report.md": "# comparison",
        "comparison-report.html": "<html></html>",
    }.items():
        path = tmp_path / name
        path.write_text(content, encoding="utf-8")
        reports[name] = {"path": name, "sha256": _sha(path)}
    evidence_path = tmp_path / ".evidence" / "web" / ("a" * 32 + ".json")
    harness.ledger._events = [{"id": 1, "type": "artifact_attested", "time": generated_at, "data": {
        "artifacts": list(reports.values()),
        "sources": [{"path": ".evidence/web/" + "a" * 32 + ".json", "sha256": _sha(evidence_path)}],
    }}]
    return harness, user_id


@pytest.mark.anyio
async def test_projects_attested_succeeded_purchase_report_without_full_evidence_text(tmp_path):
    harness, _, user_id = _attested_fixture(tmp_path)
    repository = Repository()
    projector = ResearchProjector(harness, repository)
    conversation_id, turn_id = uuid4(), uuid4()

    result = await projector.project_succeeded_run(user_id, conversation_id, turn_id, "a" * 32)

    assert result == "projected"
    projection = repository.projections[0][3]
    assert projection.requested_quantity == 2
    assert projection.evidence_sources[0].excerpt == "DDR5 单条 32GB，价格 699 元。"
    assert "SECRET FULL WEB PAGE BODY" not in projection.model_dump_json()
    assert projection.reports[0].json_path == "purchase-list.json"


@pytest.mark.anyio
async def test_projects_attested_comparison_including_excluded_candidates(tmp_path):
    harness, user_id = _attested_comparison_fixture(tmp_path)
    repository = Repository()

    assert await ResearchProjector(harness, repository).project_succeeded_run(
        user_id, uuid4(), uuid4(), "9" * 32
    ) == "projected"

    projection = repository.projections[0][3]
    assert projection.requested_quantity == 2
    assert projection.candidates[0].decision == "excluded"
    assert projection.candidates[0].prices[0].amount == 499
    assert projection.reports[0].json_path == "comparison-list.json"


@pytest.mark.anyio
async def test_repeated_projection_returns_already_projected_without_second_write(tmp_path):
    harness, _, user_id = _attested_fixture(tmp_path)
    repository = Repository()
    projector = ResearchProjector(harness, repository)
    conversation_id, turn_id = uuid4(), uuid4()

    assert await projector.project_succeeded_run(user_id, conversation_id, turn_id, "e" * 32) == "projected"
    assert await projector.project_succeeded_run(user_id, conversation_id, turn_id, "e" * 32) == "already_projected"
    assert len(repository.projections) == 1


@pytest.mark.anyio
@pytest.mark.parametrize("status", ["waiting", "failed", "failed_acceptance"])
async def test_rejects_non_succeeded_runs(tmp_path, status):
    harness, _, user_id = _attested_fixture(tmp_path)
    harness.status = status
    with pytest.raises(ResearchValidationError, match='成功完成'):
        await ResearchProjector(harness, Repository()).project_succeeded_run(
            user_id, uuid4(), uuid4(), "b" * 32
        )


@pytest.mark.anyio
async def test_rejects_missing_or_changed_attestation(tmp_path):
    harness, reports, user_id = _attested_fixture(tmp_path)
    harness.ledger._events = []
    with pytest.raises(ResearchValidationError, match='核验记录'):
        await ResearchProjector(harness, Repository()).project_succeeded_run(
            user_id, uuid4(), uuid4(), "c" * 32
        )
    harness, reports, user_id = _attested_fixture(tmp_path)
    evidence = tmp_path / ".evidence" / "web" / ("a" * 32 + ".json")
    evidence.write_text("{}", encoding="utf-8")
    with pytest.raises(ResearchValidationError, match='内容哈希'):
        await ResearchProjector(harness, Repository()).project_succeeded_run(
            user_id, uuid4(), uuid4(), "d" * 32
        )


@pytest.mark.anyio
async def test_rejects_purchase_list_that_fails_the_capability_schema(tmp_path):
    harness, _, user_id = _attested_fixture(tmp_path)
    path = tmp_path / "purchase-list.json"
    purchase = json.loads(path.read_text(encoding="utf-8"))
    purchase["items"][0].pop("price_status")
    path.write_text(json.dumps(purchase, ensure_ascii=False), encoding="utf-8")
    receipt = harness.ledger._events[0]["data"]["artifacts"]
    next(entry for entry in receipt if entry["path"] == "purchase-list.json")["sha256"] = _sha(path)

    with pytest.raises(ResearchValidationError, match='结构约束'):
        await ResearchProjector(harness, Repository()).project_succeeded_run(
            user_id, uuid4(), uuid4(), "f" * 32
        )


@pytest.mark.anyio
async def test_finds_attestation_after_more_than_one_ledger_page(tmp_path):
    harness, _, user_id = _attested_fixture(tmp_path)
    attestation = harness.ledger._events.pop()
    noise = [{"id": index, "type": "token", "time": "2026-09-16T12:00:00+00:00",
              "data": {"content": "irrelevant"}} for index in range(1, 1002)]
    attestation["id"] = 1002
    harness.ledger._events = noise + [attestation]

    assert await ResearchProjector(harness, Repository()).project_succeeded_run(
        user_id, uuid4(), uuid4(), "1" * 32
    ) == "projected"


@pytest.mark.anyio
async def test_rejects_cross_user_run_before_writing_projection(tmp_path):
    harness, _, owner_id = _attested_fixture(tmp_path)
    repository = Repository()

    with pytest.raises(ResearchValidationError, match='归属'):
        await ResearchProjector(harness, repository).project_succeeded_run(
            uuid4(), uuid4(), uuid4(), "2" * 32
        )

    assert repository.projections == []
