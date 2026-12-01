"""基于已观察属性的通用、多商品确定性比较。

本模块是 Stage 3 的规则层：上游证据工具负责确认候选页面、原文与报价；本模块
只接收这些已提取的属性，依据用户硬约束产生 ``included``、``excluded`` 或
``unverified`` 决定。它不调用模型、网页、数据库或报告工具，也不包含任何品类、
品牌、商家同义词规则。

流程为：Pydantic 契约仅以 ``strip() + casefold()`` 规范化属性键和值；逐项比较
required_attributes；冲突生成排除理由、缺失生成待核实理由；然后以状态、偏好命中
数和输入顺序给出稳定排序。后续 ``comparison_report.py`` 会使用本模块的决定渲染
报告，但不能改变这里的状态。
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _normalize_text(value: str) -> str:
    """进行契约允许的唯一文本归一化；不推断任何领域同义词。"""
    return value.strip().casefold()


def _normalize_attributes(value: object) -> dict[str, str]:
    """规范化属性映射并拒绝归一化后含义不明确的重复键。"""
    if not isinstance(value, Mapping):
        raise ValueError("属性必须是字符串映射")

    normalized: dict[str, str] = {}
    for raw_key, raw_value in value.items():
        if not isinstance(raw_key, str) or not isinstance(raw_value, str):
            raise ValueError("属性名称和值必须是字符串")
        key = _normalize_text(raw_key)
        item = _normalize_text(raw_value)
        if not key or not item:
            raise ValueError("属性名称和值不能为空")
        if key in normalized and normalized[key] != item:
            raise ValueError(f"规范化后的属性值冲突：{key!r}")
        normalized[key] = item
    return normalized


def _validate_preserved_attributes(value: object) -> dict[str, str]:
    """校验候选属性，但保留证据的原始键和值以供后续取证使用。"""
    if not isinstance(value, Mapping):
        raise ValueError("属性必须是字符串映射")

    # 比较时仍须拒绝归一化后彼此冲突的键；但不能把 URL、原文或价格
    # 等证据字段改写成 casefold 后的版本。
    _normalize_attributes(value)
    return dict(value)


class _ComparisonModel(BaseModel):
    """禁止未知字段，避免模型解释或非契约内容变成比较事实。"""

    model_config = ConfigDict(extra="forbid")


class ComparisonCandidate(_ComparisonModel):
    """一个已由上游证据层提取属性的候选商品。"""

    title: str = Field(min_length=1, max_length=300)
    attributes: dict[str, str] = Field(default_factory=dict, max_length=100)

    @field_validator("attributes", mode="before")
    @classmethod
    def validate_attributes(cls, value: object) -> dict[str, str]:
        return _validate_preserved_attributes(value)


class ComparisonRequest(_ComparisonModel):
    """用户给出的查询、数量和通用硬约束／偏好。"""

    query: str = Field(min_length=1, max_length=1000)
    quantity: int = Field(ge=1, le=100_000, strict=True)
    required_attributes: dict[str, str] = Field(default_factory=dict, max_length=100)
    preferred_attributes: dict[str, str] = Field(default_factory=dict, max_length=100)

    @field_validator("required_attributes", "preferred_attributes", mode="before")
    @classmethod
    def normalize_attribute_requirements(cls, value: object) -> dict[str, str]:
        return _normalize_attributes(value)


class ComparisonDecision(_ComparisonModel):
    """候选的可审查状态、机器生成原因与已命中偏好。"""

    candidate: ComparisonCandidate
    status: Literal["included", "excluded", "unverified"]
    reasons: list[str] = Field(default_factory=list)
    matched_preferences: list[str] = Field(default_factory=list)


_STATUS_ORDER = {"included": 0, "unverified": 1, "excluded": 2}


def _compare_one(request: ComparisonRequest, candidate: ComparisonCandidate) -> ComparisonDecision:
    """基于精确的已观察属性生成一项不可由模型改写的决定。"""
    reasons: list[str] = []
    has_conflict = False
    has_missing = False
    observed_attributes = _normalize_attributes(candidate.attributes)

    for key, expected in sorted(request.required_attributes.items()):
        observed = observed_attributes.get(key)
        if observed is None:
            has_missing = True
            reasons.append(f"必需属性 {key!r} 缺失；要求值为 {expected!r}")
        elif observed != expected:
            has_conflict = True
            reasons.append(
                f"必需属性 {key!r} expected {expected!r}，实际观察值为 {observed!r}"
            )

    status: Literal["included", "excluded", "unverified"]
    if has_conflict:
        status = "excluded"
    elif has_missing:
        status = "unverified"
    else:
        status = "included"

    matched_preferences = [
        key
        for key, expected in sorted(request.preferred_attributes.items())
        if observed_attributes.get(key) == expected
    ]
    return ComparisonDecision(
        candidate=candidate,
        status=status,
        reasons=reasons,
        matched_preferences=matched_preferences,
    )


def _decision_sort_key(decision: ComparisonDecision) -> tuple[int, int]:
    """较好的确定性决定在前；Python 的稳定排序负责保留相同项输入顺序。"""
    return (_STATUS_ORDER[decision.status], -len(decision.matched_preferences))


def compare_candidates(
    request: ComparisonRequest,
    candidates: list[ComparisonCandidate],
) -> list[ComparisonDecision]:
    """比较 1–10 个候选，并返回稳定、可解释的决定列表。"""
    if not 1 <= len(candidates) <= 10:
        raise ValueError("provide 1–10 candidates")
    decisions = [_compare_one(request, candidate) for candidate in candidates]
    return sorted(decisions, key=_decision_sort_key)
