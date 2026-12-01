"""通用产品证据比较的确定性规则测试。"""
from __future__ import annotations

import pytest

from agent_harness.research.comparison import (
    ComparisonCandidate,
    ComparisonRequest,
    compare_candidates,
)


def candidate(title: str, **attributes: str) -> ComparisonCandidate:
    """构造最小候选；属性只代表已观察到的证据字段。"""
    return ComparisonCandidate(title=title, attributes=attributes)


def request(
    required: dict[str, str] | None = None,
    preferred: dict[str, str] | None = None,
) -> ComparisonRequest:
    return ComparisonRequest(
        query="generic product",
        quantity=1,
        required_attributes=required or {},
        preferred_attributes=preferred or {},
    )


def test_exact_normalized_required_attributes_are_included() -> None:
    decisions = compare_candidates(
        request({" Memory ": " 32GB ", "TYPE": "DDR5"}),
        [candidate("matching", memory="32gb", type="ddr5")],
    )

    assert decisions[0].status == "included"
    assert decisions[0].reasons == []


def test_comparison_preserves_case_sensitive_candidate_evidence() -> None:
    source_url = "https://Example.com/Products/GLM-4.6V-Flash?Ref=SKU-42"

    decisions = compare_candidates(
        request({"type": "ddr5"}),
        [candidate("matching", type="DDR5", url=source_url)],
    )

    assert decisions[0].status == "included"
    assert decisions[0].candidate.attributes["url"] == source_url


def test_missing_required_attribute_is_unverified_with_observed_fact_reason() -> None:
    decisions = compare_candidates(
        request({"capacity": "32gb", "type": "ddr5"}),
        [candidate("incomplete", capacity="32gb")],
    )

    assert decisions[0].status == "unverified"
    assert decisions[0].reasons == ["必需属性 'type' 缺失；要求值为 'ddr5'"]


def test_conflicting_required_attribute_is_excluded_with_expected_and_observed_values() -> None:
    decisions = compare_candidates(
        request({"capacity": "32gb"}),
        [candidate("wrong", capacity="16GB")],
    )

    assert decisions[0].status == "excluded"
    assert decisions[0].reasons == [
        "必需属性 'capacity' expected '32gb'，实际观察值为 '16gb'"
    ]


def test_preferred_attribute_matches_sort_included_candidates_before_other_included_candidates() -> None:
    decisions = compare_candidates(
        request({"type": "ddr5"}, {"speed": "6400", "color": "black"}),
        [
            candidate("one-preference", type="ddr5", speed="6400", color="white"),
            candidate("two-preferences", type="ddr5", speed="6400", color="black"),
        ],
    )

    assert [decision.candidate.title for decision in decisions] == [
        "two-preferences",
        "one-preference",
    ]
    assert decisions[0].matched_preferences == ["color", "speed"]


def test_stable_ties_preserve_input_order_and_statuses_rank_before_preferences() -> None:
    decisions = compare_candidates(
        request({"type": "ddr5"}, {"speed": "6400"}),
        [
            candidate("first-included", type="ddr5", speed="6400"),
            candidate("second-included", type="ddr5", speed="6400"),
            candidate("unverified", speed="6400"),
            candidate("excluded", type="ddr4", speed="6400"),
        ],
    )

    assert [decision.candidate.title for decision in decisions] == [
        "first-included",
        "second-included",
        "unverified",
        "excluded",
    ]


def test_all_ineligible_candidates_remain_visible_without_an_included_decision() -> None:
    decisions = compare_candidates(
        request({"type": "ddr5"}),
        [candidate("unknown"), candidate("wrong", type="ddr4")],
    )

    assert [decision.status for decision in decisions] == ["unverified", "excluded"]
    assert not [decision for decision in decisions if decision.status == "included"]


@pytest.mark.parametrize("candidates", [[], [candidate(str(index)) for index in range(11)]])
def test_compare_candidates_requires_between_one_and_ten_candidates(
    candidates: list[ComparisonCandidate],
) -> None:
    with pytest.raises(ValueError, match="1–10"):
        compare_candidates(request(), candidates)
