"""将已命名并通过验证的能力编译为具体、可验证的 Harness 任务。

路由模型只能选择注册名称。Python 代码负责请求结构、任务目标和验收检查；模型文本不能动态导入能力或削弱验证。提供的公开商品 URL 会验证并冻结到 candidate-links.json，便于调研工具和报告验证器追踪每个来源。浏览器购物模板由同一编译契约生成；通用工作只接受经过验证的 Check 对象。"""
from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from agent_harness.tasks.contracts import Check, Task
from agent_harness.research.browser import validate_url


class CapabilityError(ValueError):
    pass


class UnknownCapability(CapabilityError):
    pass


class DuplicateCapability(CapabilityError):
    pass


class IncompleteCapabilityInput(CapabilityError):
    pass


class StrictRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ShoppingRequest(StrictRequest):
    query: str = Field(min_length=2, max_length=500)
    quantity: int = Field(default=1, ge=1, le=10000)
    sources: list[str] = Field(default_factory=list, max_length=10)

    @field_validator("sources")
    @classmethod
    def public_sources(cls, urls: list[str]) -> list[str]:
        return list(dict.fromkeys(validate_url(url, resolve=False) for url in urls))


class GenericArtifactRequest(StrictRequest):
    objective: str = Field(min_length=1, max_length=20000)
    acceptance_checks: list[Check] = Field(default_factory=list, max_length=50)
    rubric: str = Field(default="", max_length=12000)
    inputs: dict[str, str] = Field(default_factory=dict)


PURCHASE_SCHEMA = {
    "type": "object",
    "required": ["status", "warning", "items"],
    "properties": {
        "status": {"const": "research_only"},
        "warning": {"type": "string", "minLength": 1},
        "items": {
            "type": "array", "minItems": 1, "maxItems": 20,
            "items": {
                "type": "object",
                "required": [
                    "title", "specification", "url", "evidence_id", "quote",
                    "unit_price", "quantity", "currency", "conditions", "unknowns",
                    "price_status", "observed_at", "estimated_total",
                ],
                "properties": {
                    "title": {"type": "string", "minLength": 1},
                    "url": {"type": "string", "pattern": "^https?://"},
                    "unit_price": {"type": ["string", "null"]},
                    "quantity": {"type": "integer", "minimum": 1},
                    "price_status": {"enum": ["page_displayed", "unverified"]},
                    "unknowns": {"type": "array", "minItems": 1},
                    "evidence_id": {"type": "string", "pattern": "^[0-9a-f]{32}$"},
                },
            },
        },
    },
}

COMPARISON_SCHEMA = {
    "type": "object", "required": ["status", "warning", "recommendation", "candidates"],
    "properties": {
        "status": {"const": "research_only"}, "warning": {"type": "string", "minLength": 1},
        "recommendation": {"type": ["object", "null"]},
        "candidates": {"type": "array", "minItems": 1, "maxItems": 10,
            "items": {"type": "object", "required": ["title", "status", "url", "evidence_id", "quote", "unit_price"],
                      "properties": {"status": {"enum": ["included", "excluded", "unverified"]},
                                     "url": {"type": "string", "pattern": "^https?://"},
                                     "evidence_id": {"type": "string", "pattern": "^[0-9a-f]{32}$"}}}},
    },
}


def shopping_checks() -> list[Check]:
    return [
        Check(kind="recorded_artifact", path="purchase-list.json"),
        Check(kind="json_schema", path="purchase-list.json", schema=PURCHASE_SCHEMA),
        Check(kind="contains", path="purchase-report.md", expected="不是结算承诺"),
        Check(kind="exists", path="purchase-report.html"),
    ]


def shopping_comparison_checks() -> list[Check]:
    return [
        Check(kind="recorded_artifact", path="comparison-list.json"),
        Check(kind="json_schema", path="comparison-list.json", schema=COMPARISON_SCHEMA),
        Check(kind="contains", path="comparison-report.md", expected="不是结算承诺"),
        Check(kind="exists", path="comparison-report.html"),
    ]


class Capability(Protocol):
    name: str

    def compile(self, request: BaseModel, user_id: UUID) -> Task: ...


class ShoppingResearchCapability:
    name = "shopping_research"

    def compile(self, request: ShoppingRequest, user_id: UUID) -> Task:
        if not isinstance(request, ShoppingRequest):
            request = ShoppingRequest.model_validate(request)
        first_step = (
            "先读取 candidate-links.json，对其中每个 URL 逐页调用 web_open；保存成功和受阻证据。"
            "搜索不是这些链接的替代。"
            if request.sources else "先使用完整规格搜索公开来源，"
        )
        objective = (
            f"调查并核验“{request.query}”，数量 {request.quantity}。{first_step}"
            "阅读实际商品详情并追踪最终商家链接；搜索结果只作线索，必须核对规格、页面价格、"
            "优惠条件和采集时间。遇到空白、登录或验证页不得绕过，可请求用户提供可访问资料。"
            "使用证据工具保存原文，以 write_purchase_report 生成 purchase-list.json、"
            "purchase-report.md 和可点击的 purchase-report.html。不能证实的实付价、库存、"
            "运费和批量条件必须标为待确认，不得猜测；无法获得有效候选时如实报告阻碍。"
        )
        inputs = {"candidate-links.json": json.dumps({"urls": request.sources}, ensure_ascii=False)} if request.sources else {}
        return Task(user_id=str(user_id), objective=objective, checks=shopping_checks(), inputs=inputs)


class ShoppingComparisonCapability:
    name = "shopping_comparison"

    def compile(self, request: ShoppingRequest, user_id: UUID) -> Task:
        if not isinstance(request, ShoppingRequest):
            request = ShoppingRequest.model_validate(request)
        if not request.sources:
            raise IncompleteCapabilityInput('比较任务需要冻结候选来源')
        inputs = {"candidate-links.json": json.dumps({"urls": request.sources}, ensure_ascii=False)}
        objective = (
            f"比较已提供的 {len(request.sources)} 个候选链接：{request.query}。先逐页 web_open 并保存详情页证据；"
            "把可证实的属性、原文、页面价格和证据 ID 传入 write_comparison_report。"
            "硬约束不匹配项必须保留为 excluded；缺失属性为 unverified；不能把搜索线索当作商品事实。"
            "生成 comparison-list.json、comparison-report.md 和 comparison-report.html；页面显示价不是结算承诺。"
        )
        return Task(user_id=str(user_id), objective=objective, checks=shopping_comparison_checks(), inputs=inputs)


class GenericArtifactCapability:
    name = "generic_artifact"

    def compile(self, request: GenericArtifactRequest, user_id: UUID) -> Task:
        if not isinstance(request, GenericArtifactRequest):
            request = GenericArtifactRequest.model_validate(request)
        if not request.acceptance_checks:
            raise IncompleteCapabilityInput('必须提供 acceptance_checks')
        return Task(
            user_id=str(user_id), objective=request.objective,
            checks=request.acceptance_checks, rubric=request.rubric, inputs=request.inputs,
        )


class CapabilityRegistry:
    def __init__(self, capabilities: Iterable[Capability]):
        self._items = {}
        for item in capabilities:
            if item.name in self._items:
                raise DuplicateCapability(item.name)
            self._items[item.name] = item

    @property
    def names(self) -> frozenset[str]:
        return frozenset(self._items)

    def get(self, name: str) -> Capability:
        try:
            return self._items[name]
        except KeyError as exc:
            raise UnknownCapability(name) from exc


def default_capability_registry() -> CapabilityRegistry:
    return CapabilityRegistry([ShoppingResearchCapability(), ShoppingComparisonCapability(), GenericArtifactCapability()])


def shopping_ui_template() -> dict[str, object]:
    '根据生产检查条件生成公开的高级编辑器模板。'
    task = ShoppingResearchCapability().compile(
        ShoppingRequest(query="DDR5 单条32GB 台式机内存", quantity=1), UUID(int=0)
    )
    return {
        "objective": task.objective,
        "inputs": task.inputs,
        "checks": [
            check.model_dump(mode="json", by_alias=True, exclude_defaults=True)
            for check in task.checks
        ],
        "rubric": task.rubric,
    }
