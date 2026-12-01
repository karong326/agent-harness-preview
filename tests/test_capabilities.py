"""Verify deterministic capability lookup and compilation into Harness Tasks.

Capabilities accept validated business-neutral request DTOs and emit concrete Task
checks owned by the authenticated UUID. Unknown names, duplicate registrations, and
generic work without acceptance criteria fail before any model or tool executes.
"""
from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import pytest

from agent_harness.conversations.capabilities import (
    CapabilityRegistry,
    DuplicateCapability,
    GenericArtifactRequest,
    IncompleteCapabilityInput,
    ShoppingRequest,
    UnknownCapability,
    default_capability_registry,
    shopping_ui_template,
)
from agent_harness.tasks.contracts import Check
from agent_harness.conversations.service import ConversationService


@pytest.fixture
def registry():
    return default_capability_registry()


def test_shopping_compiler_creates_real_checks(registry):
    user_id = uuid4()
    task = registry.get("shopping_research").compile(
        ShoppingRequest(query="DDR5 32GB 台式机内存", quantity=2), user_id
    )
    assert task.user_id == str(user_id)
    assert {check.kind for check in task.checks} >= {"json_schema", "recorded_artifact"}
    assert {check.path for check in task.checks} == {
        "purchase-list.json", "purchase-report.md", "purchase-report.html",
    }
    assert "DDR5 32GB 台式机内存" in task.objective
    assert "2" in task.objective


def test_link_first_shopping_request_freezes_sources_into_task(registry):
    """Provided candidate URLs become auditable inputs rather than a search hint."""
    url = "https://www.smzdm.com/p/181952989/"
    request = ConversationService._default_request(
        None, "shopping_research", "请比较 2 条 DDR5 内存：https://www.smzdm.com/p/181952989/，以及 " + url,
    )
    task = registry.get("shopping_research").compile(request, uuid4())
    assert request.quantity == 2
    assert request.sources == [url]
    assert json.loads(task.inputs["candidate-links.json"]) == {"urls": [url]}
    assert "candidate-links.json" in task.objective
    assert "逐页" in task.objective


def test_link_first_rejects_private_and_too_many_sources():
    with pytest.raises(ValueError):
        ShoppingRequest(query="测试", sources=["http://127.0.0.1/private"])
    with pytest.raises(ValueError):
        ShoppingRequest(query="测试", sources=[f"https://example.com/{i}" for i in range(11)])


def test_link_first_long_tracking_urls_do_not_exhaust_the_query_limit(registry):
    url = 'https://example.com/product?ref=' + 'a' * 450
    request = ConversationService._default_request(None, 'shopping_research', f'调查这个内存：{url}')
    task = registry.get('shopping_research').compile(request, uuid4())
    assert json.loads(task.inputs['candidate-links.json']) == {'urls':[url]}
    assert url not in task.objective


def test_generic_artifact_without_checks_requires_clarification(registry):
    with pytest.raises(IncompleteCapabilityInput, match="acceptance_checks"):
        registry.get("generic_artifact").compile(
            GenericArtifactRequest(objective="write a report", acceptance_checks=[]),
            uuid4(),
        )


def test_generic_artifact_preserves_validated_checks_and_server_owner(registry):
    user_id = uuid4()
    check = Check(kind="contains", path="report.md", expected="结论")
    task = registry.get("generic_artifact").compile(
        GenericArtifactRequest(
            objective="write a report", acceptance_checks=[check],
            rubric="Only observed facts", inputs={"notes.txt": "evidence/notes.txt"},
        ),
        user_id,
    )
    assert task.user_id == str(user_id)
    assert task.checks == [check]
    assert task.inputs == {"notes.txt": "evidence/notes.txt"}


def test_registry_rejects_unknown_and_duplicate_names(registry):
    with pytest.raises(UnknownCapability, match="missing"):
        registry.get("missing")
    shopping = registry.get("shopping_research")
    with pytest.raises(DuplicateCapability, match="shopping_research"):
        CapabilityRegistry([shopping, shopping])


def test_static_shopping_template_matches_python_contract():
    path = Path(__file__).resolve().parents[1] / "src" / "agent_harness" / "web" / "shopping-task.json"
    assert json.loads(path.read_text(encoding="utf-8")) == shopping_ui_template()


def test_comparison_capability_freezes_links_and_requires_attested_report(registry):
    task = registry.get("shopping_comparison").compile(
        ShoppingRequest(query="DDR5 32GB", sources=["https://example.com/product"]), uuid4()
    )
    assert json.loads(task.inputs["candidate-links.json"]) == {"urls": ["https://example.com/product"]}
    assert {check.path for check in task.checks} == {
        "comparison-list.json", "comparison-report.md", "comparison-report.html",
    }
    assert {check.kind for check in task.checks} >= {"recorded_artifact", "json_schema", "contains", "exists"}


def test_conversation_request_builder_supports_comparison_links(registry):
    request = ConversationService._default_request(
        None, "shopping_comparison", "比较这两个链接：https://example.com/a https://example.com/b"
    )
    task = registry.get("shopping_comparison").compile(request, uuid4())

    assert json.loads(task.inputs["candidate-links.json"]) == {
        "urls": ["https://example.com/a", "https://example.com/b"]
    }
