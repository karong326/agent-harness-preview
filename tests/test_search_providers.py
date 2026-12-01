"""配置化搜索线索注册表测试；线索不是商品事实。"""
from __future__ import annotations

import pytest

from agent_harness.tasks.contracts import SearchProviderConfig
from agent_harness.tasks.contracts import ModelConfig, Settings
from agent_harness.extensions.plugins import ToolContext
from agent_harness.research import create_tools
from agent_harness.research.search import SearchProviderRegistry, SearchRequest, TemplateSearchProvider
from agent_harness.engine.runtime import Harness
from agent_harness.artifacts.workspace import Workspace
from test_harness import task


def provider(name: str, template: str, *, enabled: bool = True, priority: int = 100):
    return SearchProviderConfig(name=name, url_template=template, enabled=enabled, priority=priority)


def test_registry_orders_enabled_providers_and_encodes_query():
    registry = SearchProviderRegistry([
        TemplateSearchProvider(provider("later", "https://later.example/search?q={query}", priority=20)),
        TemplateSearchProvider(provider("first", "https://first.example/find/{query}", priority=10)),
        TemplateSearchProvider(provider("off", "https://off.example/?q={query}", enabled=False, priority=1)),
    ])

    leads, attempts = registry.search(SearchRequest(query="DDR5 32GB & test"))

    assert [lead.providers for lead in leads] == [["first"], ["later"]]
    assert leads[0].url == "https://first.example/find/DDR5+32GB+%26+test"
    assert [attempt["status"] for attempt in attempts] == ["ok", "ok"]


def test_registry_isolates_provider_failure_and_deduplicates_urls_with_provenance():
    class BrokenProvider:
        name = "broken"

        def supports(self, request): return True

        def search(self, request): raise RuntimeError("blocked")

    registry = SearchProviderRegistry([
        BrokenProvider(),
        TemplateSearchProvider(provider("one", "https://same.example/?q={query}", priority=1)),
        TemplateSearchProvider(provider("two", "https://same.example/?q={query}", priority=2)),
    ])

    leads, attempts = registry.search(SearchRequest(query="memory"))

    assert len(leads) == 1
    assert leads[0].providers == ["one", "two"]
    assert attempts[0] == {"provider": "broken", "status": "failed", "detail": "RuntimeError"}


def test_user_links_are_first_and_keep_product_kind():
    registry = SearchProviderRegistry([
        TemplateSearchProvider(provider("web", "https://search.example/?q={query}")),
    ])

    leads, _ = registry.search(SearchRequest(query="memory", user_links=["https://shop.example/product"]))

    assert [(lead.kind, lead.providers) for lead in leads] == [("product", ["user_link"]), ("search", ["web"])]


@pytest.mark.parametrize("template", [
    "http://example.com/?q={query}",
    "https://example.com/?q={query}&x={query}",
    "https://example.com/?q=static",
    "https://localhost/?q={query}",
])
def test_provider_configuration_rejects_unsafe_or_ambiguous_templates(template):
    with pytest.raises(ValueError):
        SearchProviderConfig(name="bad", url_template=template)


@pytest.mark.parametrize("domain", ["https://brand.example", "brand.example/path", "localhost"])
def test_provider_configuration_requires_hostname_only_official_domains(domain):
    with pytest.raises(ValueError):
        SearchProviderConfig(name="bad", url_template="https://search.example/?q={query}", official_domains=[domain])


def test_search_tool_returns_configured_leads_without_treating_them_as_evidence(tmp_path):
    config = Settings(
        data_dir=str(tmp_path), skills_dir=str(tmp_path / "skills"), console_events=False,
        model=ModelConfig(model="test", base_url="http://localhost/v1"),
        search_providers=[provider("configured", "https://search.example/?q={query}")],
    )
    harness = Harness(config)
    run_id = harness.create(task())
    context = ToolContext(Workspace(harness.ledger.artifact_root(run_id)), harness.ledger, run_id, "alice", config)
    tool = next(item for item in create_tools(context) if item.name == "search_products")

    result = tool.invoke({"query": "DDR5 32GB", "user_links": ["https://shop.example/item"]})

    assert [lead["kind"] for lead in result["leads"]] == ["product", "search"]
    assert result["leads"][0]["url"] == "https://shop.example/item"
    assert "web_open" in result["notice"]
    assert harness.ledger.events(run_id)[-1]["type"] == "search_discovery"
