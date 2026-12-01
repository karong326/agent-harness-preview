"""Attested comparison report tests: comparison claims must come from EvidenceStore."""
from __future__ import annotations

import json

import pytest

from agent_harness.extensions.plugins import ToolContext
from agent_harness.research.comparison import ComparisonCandidate, ComparisonRequest
from agent_harness.research.comparison_report import ComparisonReportStore
from agent_harness.research.evidence import EvidenceStore
from agent_harness.engine.runtime import Harness
from agent_harness.artifacts.workspace import Workspace
from test_harness import settings, task


@pytest.fixture
def store(tmp_path):
    harness = Harness(settings(tmp_path))
    run_id = harness.create(task())
    context = ToolContext(Workspace(harness.ledger.artifact_root(run_id)), harness.ledger, run_id, "alice")
    return EvidenceStore(context)


def observed(store: EvidenceStore, *, title: str, spec: str, price: str, url: str) -> dict:
    return store.save({
        "url": url, "title": title, "status": "ok", "page_kind": "page",
        "text": f"{title} {spec}。单价 {price} 元。", "links": [],
    })


def candidate(source: dict, *, title: str, spec: str, price: str, **attributes: str) -> ComparisonCandidate:
    return ComparisonCandidate(title=title, attributes={
        "evidence_id": source["evidence_id"], "url": source["url"],
        "quote": f"{title} {spec}。单价 {price} 元。", "unit_price": price,
        "currency": "CNY", "specification": spec, **attributes,
    })


def request() -> ComparisonRequest:
    return ComparisonRequest(query="memory", quantity=2, required_attributes={"generation": "ddr5"})


def linked_store(tmp_path, urls: list[str]) -> EvidenceStore:
    harness = Harness(settings(tmp_path))
    linked_task = task().model_copy(update={"inputs": {"candidate-links.json": json.dumps({"urls": urls})}})
    run_id = harness.create(linked_task)
    context = ToolContext(Workspace(harness.ledger.artifact_root(run_id)), harness.ledger, run_id, "alice")
    return EvidenceStore(context)


def test_report_reuses_attested_evidence_and_keeps_excluded_visible(store):
    good = observed(store, title="Good <item>", spec="DDR5 32GB", price="699", url="https://example.com/good")
    bad = observed(store, title="Bad", spec="DDR4 32GB", price="499", url="https://example.com/bad")
    result = ComparisonReportStore(store.context).write(request(), [
        candidate(good, title="Good <item>", spec="DDR5 32GB", price="699", generation="DDR5"),
        candidate(bad, title="Bad", spec="DDR4 32GB", price="499", generation="DDR4"),
    ])
    document = json.loads(store.context.workspace.path("comparison-list.json").read_text(encoding="utf-8"))
    assert document["recommendation"]["title"] == "Good <item>"
    assert [row["status"] for row in document["candidates"]] == ["included", "excluded"]
    assert document["candidates"][1]["reasons"]
    assert result["artifacts"][0]["path"] == "comparison-list.json"
    page = store.context.workspace.path("comparison-report.html").read_text(encoding="utf-8")
    assert "&lt;item&gt;" in page
    assert '<item>' not in page
    assert 'href="https://example.com/good"' in page
    assert any(event["type"] == "artifact_attested" for event in store.context.ledger.events(store.context.run_id))


def test_report_rejects_unproven_quote_and_has_no_artifacts(store):
    source = observed(store, title="Good", spec="DDR5 32GB", price="699", url="https://example.com/good")
    with pytest.raises(ValueError, match='引用原文'):
        ComparisonReportStore(store.context).write(request(), [
            candidate(source, title="Good", spec="DDR5 32GB", price="699", generation="DDR5")
            .model_copy(update={"attributes": {
                **candidate(source, title="Good", spec="DDR5 32GB", price="699", generation="DDR5").attributes,
                "quote": "invented evidence text",
            }})
        ])
    assert not store.context.workspace.path("comparison-list.json").exists()


def test_all_ineligible_report_has_no_recommendation(store):
    source = observed(store, title="Old", spec="DDR4 32GB", price="499", url="https://example.com/old")
    ComparisonReportStore(store.context).write(request(), [
        candidate(source, title="Old", spec="DDR4 32GB", price="499", generation="DDR4"),
    ])
    document = json.loads(store.context.workspace.path("comparison-list.json").read_text(encoding="utf-8"))
    assert document["recommendation"] is None
    assert document["candidates"][0]["status"] == "excluded"


def test_report_rejects_evidence_outside_frozen_candidate_links(tmp_path):
    frozen_url = "https://example.com/frozen"
    store = linked_store(tmp_path, [frozen_url])
    observed(store, title="Frozen", spec="DDR5 32GB", price="699", url=frozen_url)
    outside = observed(store, title="Outside", spec="DDR5 32GB", price="599", url="https://example.com/outside")

    with pytest.raises(ValueError, match='冻结候选链接'):
        ComparisonReportStore(store.context).write(request(), [
            candidate(outside, title="Outside", spec="DDR5 32GB", price="599", generation="DDR5"),
        ])

    assert not store.context.workspace.path("comparison-list.json").exists()


def test_report_preserves_validated_price_text_without_rounding(store):
    source = observed(store, title="Precise", spec="DDR5 32GB", price="1.239", url="https://example.com/precise")

    ComparisonReportStore(store.context).write(request(), [
        candidate(source, title="Precise", spec="DDR5 32GB", price="1.239", generation="DDR5"),
    ])

    document = json.loads(store.context.workspace.path("comparison-list.json").read_text(encoding="utf-8"))
    assert document["candidates"][0]["unit_price"] == "1.239"
    assert "页面单价：1.239 CNY" in store.context.workspace.path("comparison-report.md").read_text(encoding="utf-8")
    assert "页面单价：1.239 CNY" in store.context.workspace.path("comparison-report.html").read_text(encoding="utf-8")
