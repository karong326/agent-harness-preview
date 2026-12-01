"""配置驱动的搜索线索注册表。

这是采购链路的发现层：用户链接和配置化搜索页被统一成可审查的 ``SearchLead``，
并保留来源和失败回执。这里不读取网页、不抽取价格，也绝不把搜索页当成商品证据；
后续必须用 ``web_open`` 观察详情页，再交给证据和比较层验证。
"""
from __future__ import annotations

from typing import Literal, Protocol
from urllib.parse import quote_plus

from pydantic import BaseModel, ConfigDict, Field

from agent_harness.tasks.contracts import SearchProviderConfig
from agent_harness.research.browser import validate_url


class _SearchModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SearchRequest(_SearchModel):
    query: str = Field(min_length=1, max_length=300)
    user_links: list[str] = Field(default_factory=list, max_length=10)


class SearchLead(_SearchModel):
    url: str = Field(min_length=1, max_length=4000)
    kind: Literal["product", "search"]
    providers: list[str] = Field(min_length=1, max_length=30)
    official: bool = False


class SearchProvider(Protocol):
    name: str
    priority: int

    def supports(self, request: SearchRequest) -> bool: ...

    def search(self, request: SearchRequest) -> list[SearchLead]: ...


class TemplateSearchProvider:
    """将一个已经校验过的模板安全地实例化为搜索页面线索。"""

    def __init__(self, config: SearchProviderConfig):
        self.config = config
        self.name = config.name
        self.priority = config.priority

    def supports(self, request: SearchRequest) -> bool:
        return self.config.enabled and bool(request.query.strip())

    def search(self, request: SearchRequest) -> list[SearchLead]:
        url = self.config.url_template.replace("{query}", quote_plus(request.query.strip()))
        return [SearchLead(url=validate_url(url, resolve=False), kind="search", providers=[self.name])]


class SearchProviderRegistry:
    """按显式优先级运行 Provider；单个失败不阻止其它来源。"""

    def __init__(self, providers: list[SearchProvider]):
        names = [provider.name for provider in providers]
        if len(names) != len(set(names)):
            raise ValueError("搜索服务名称必须唯一")
        self.providers = sorted(providers, key=lambda provider: (getattr(provider, "priority", 0), provider.name))

    def search(self, request: SearchRequest) -> tuple[list[SearchLead], list[dict[str, str]]]:
        request = SearchRequest.model_validate(request)
        merged: dict[str, SearchLead] = {}
        for raw_url in request.user_links:
            url = validate_url(raw_url, resolve=False)
            merged[url] = SearchLead(url=url, kind="product", providers=["user_link"])

        attempts: list[dict[str, str]] = []
        for provider in self.providers:
            if not provider.supports(request):
                continue
            try:
                leads = provider.search(request)
            except Exception as exc:
                attempts.append({"provider": provider.name, "status": "failed", "detail": type(exc).__name__})
                continue
            attempts.append({"provider": provider.name, "status": "ok", "detail": ""})
            for lead in leads:
                checked = SearchLead.model_validate(lead)
                existing = merged.get(checked.url)
                if existing is None:
                    merged[checked.url] = checked
                else:
                    existing.providers = list(dict.fromkeys([*existing.providers, *checked.providers]))
                    existing.official = existing.official or checked.official
        return list(merged.values()), attempts
