"""평소 대비 회귀 판정 규칙 — ADR 0003의 "규칙을 고정하는 예"와 경계 조건.

이력은 오래된 것 → 최신 순이다.
"""

from collections.abc import Mapping, Sequence
from fractions import Fraction
from typing import Any

import pytest
from aim_api.services.regression_judgments import (
    CategoryJudgment,
    RegressionStatus,
    build_regression_breakdown,
    describe_judgment,
    format_tolerance,
    judge_categories,
    judge_category,
    read_regression_judgments,
    usual_spread,
)

REGRESSED = RegressionStatus.REGRESSED
WITHIN = RegressionStatus.WITHIN_USUAL_RANGE
IMPROVED = RegressionStatus.IMPROVED

PERFORMANCE_HISTORY = [93, 91, 95, 92, 96, 93, 94, 90, 93, 95]
AVAILABILITY_HISTORY = [100, 20, 100, 20, 100, 20, 100]


def judged(key: str, history: Sequence[int], current: int) -> CategoryJudgment:
    judgment = judge_category(key, history=history, current=current)
    assert judgment is not None
    return judgment


@pytest.mark.parametrize(
    ("key", "history", "current", "status", "baseline", "tolerance", "delta"),
    [
        ("accessibility", [100], 99, REGRESSED, 100, 0.0, -1),
        ("web_performance", [93], 88, WITHIN, 93, 5.0, -5),
        ("web_performance", [93], 87, REGRESSED, 93, 5.0, -6),
        ("functional_stability", [100, 0], 0, REGRESSED, 100, 30.0, -100),
        ("functional_stability", [100, 0, 0], 0, WITHIN, 0, 0.0, 0),
        ("web_performance", PERFORMANCE_HISTORY, 89, WITHIN, 93, 4.88, -4),
        ("web_performance", PERFORMANCE_HISTORY, 88, REGRESSED, 93, 4.88, -5),
        ("availability", AVAILABILITY_HISTORY, 75, WITHIN, 100, 30.0, -25),
        ("availability", AVAILABILITY_HISTORY, 60, REGRESSED, 100, 30.0, -40),
        ("accessibility", [90, 90, 90], 95, IMPROVED, 90, 0.0, 5),
    ],
)
def test_spec_examples(
    key: str,
    history: list[int],
    current: int,
    status: RegressionStatus,
    baseline: int,
    tolerance: float,
    delta: int,
) -> None:
    assert judge_category(key, history=history, current=current) == CategoryJudgment(
        key=key,
        status=status,
        current=current,
        baseline=baseline,
        delta=delta,
        tolerance=tolerance,
        history_count=len(history),
    )


def test_first_run_has_no_judgment() -> None:
    assert judge_category("accessibility", history=[], current=100) is None


def test_missing_current_score_is_not_judged() -> None:
    assert judge_category("accessibility", history=[100, 100], current=None) is None


def test_spread_matches_the_documented_values() -> None:
    assert usual_spread(PERFORMANCE_HISTORY) == Fraction(11, 9)
    assert usual_spread(AVAILABILITY_HISTORY) == Fraction(80, 3)
    assert usual_spread([100, 0]) == 50
    assert usual_spread([100]) == 0


@pytest.mark.parametrize(
    ("history_count", "outliers", "status"),
    [
        # 14개까지는 가장 큰 편차 1개만 버린다 — 튀는 값 둘 중 하나가 남아 허용폭이 생긴다.
        (14, 2, WITHIN),
        # 15개부터 2개를 버린다 — 튀는 값이 둘 다 빠져 허용폭 0.
        (15, 2, REGRESSED),
        # 25개까지는 2개만 버린다 — 튀는 값 셋 중 하나가 남는다.
        (25, 3, WITHIN),
        # 26개부터 3개를 버린다.
        (26, 3, REGRESSED),
    ],
)
def test_trimmed_count_boundaries(
    history_count: int,
    outliers: int,
    status: RegressionStatus,
) -> None:
    history = [50] * outliers + [90] * (history_count - outliers)

    assert judged("accessibility", history, 85).status == status


def test_performance_floor_applies_only_below_ten_runs_of_history() -> None:
    assert judged("web_performance", [93] * 9, 88).status == WITHIN
    assert judged("web_performance", [93] * 10, 88).status == REGRESSED


def test_other_categories_have_no_floor() -> None:
    assert judged("accessibility", [93] * 9, 92).status == REGRESSED


def test_spread_uses_only_the_latest_28() -> None:
    # 29번째보다 오래된 0점 일곱 개가 흔들림에 섞이면 허용폭이 30으로 부풀어 평소 범위가 된다.
    judgment = judged("accessibility", [0] * 7 + [90] * 28, 89)

    assert judgment.status == REGRESSED
    assert judgment.tolerance == 0.0
    assert judgment.history_count == 28


def test_baseline_uses_only_the_latest_7() -> None:
    # 최근 28회의 중앙값은 50이지만 평소 수준은 최근 7회(90)에서 잰다.
    judgment = judged("accessibility", [50] * 21 + [90] * 7, 60)

    assert judgment.baseline == 90
    assert judgment.status == REGRESSED


def test_judge_categories_keeps_fixed_order_and_omits_unjudged() -> None:
    judgments = judge_categories(
        current_scores={
            "seo_basic_quality": 90,
            "availability": 100,
            "functional_stability": None,
            "web_performance": 93,
            "accessibility": 95,
        },
        history_by_category={
            "seo_basic_quality": [90],
            "accessibility": [95],
            "functional_stability": [100],
            "availability": [100],
            # web_performance는 이력이 없다.
        },
    )

    assert [judgment.key for judgment in judgments] == [
        "availability",
        "accessibility",
        "seo_basic_quality",
    ]


SPEC_JUDGMENTS = [
    CategoryJudgment(
        key="web_performance",
        status=REGRESSED,
        current=84,
        baseline=93,
        delta=-9,
        tolerance=6.0,
        history_count=28,
    ),
    CategoryJudgment(
        key="accessibility",
        status=WITHIN,
        current=100,
        baseline=100,
        delta=0,
        tolerance=0.0,
        history_count=28,
    ),
]

SPEC_REGRESSION_BLOCK: dict[str, Any] = {
    "rule": "usual-range-v1",
    "categories": [
        {
            "key": "web_performance",
            "status": "regressed",
            "current": 84,
            "baseline": 93,
            "delta": -9,
            "tolerance": 6.0,
            "history_count": 28,
        },
        {
            "key": "accessibility",
            "status": "within_usual_range",
            "current": 100,
            "baseline": 100,
            "delta": 0,
            "tolerance": 0.0,
            "history_count": 28,
        },
    ],
}


def test_breakdown_block_matches_the_documented_shape() -> None:
    assert build_regression_breakdown(SPEC_JUDGMENTS) == SPEC_REGRESSION_BLOCK


def test_stored_judgments_are_read_back() -> None:
    breakdown = {"version": 2, "regression": SPEC_REGRESSION_BLOCK}

    assert read_regression_judgments(breakdown) == SPEC_JUDGMENTS


def test_stored_judgment_with_no_judged_category_reads_as_empty() -> None:
    breakdown = {"version": 2, "regression": {"rule": "usual-range-v1", "categories": []}}

    assert read_regression_judgments(breakdown) == []


def valid_entry(**overrides: Any) -> dict[str, Any]:
    entry = dict(SPEC_REGRESSION_BLOCK["categories"][0])
    entry.update(overrides)
    return entry


def without_field(field: str) -> dict[str, Any]:
    entry = valid_entry()
    del entry[field]
    return entry


@pytest.mark.parametrize(
    "score_breakdown",
    [
        None,
        {},
        # 새 규칙 이전(breakdown 버전 1)의 검사에는 판정이 없다.
        {"version": 1, "categories": []},
        {"regression": None},
        {"regression": "usual-range-v1"},
        {"regression": {"rule": "some-future-rule", "categories": []}},
        {"regression": {"rule": "usual-range-v1"}},
        {"regression": {"rule": "usual-range-v1", "categories": "none"}},
        {"regression": {"rule": "usual-range-v1", "categories": ["web_performance"]}},
        {"regression": {"rule": "usual-range-v1", "categories": [without_field("baseline")]}},
        {"regression": {"rule": "usual-range-v1", "categories": [without_field("tolerance")]}},
        {"regression": {"rule": "usual-range-v1", "categories": [valid_entry(status="exploded")]}},
        {"regression": {"rule": "usual-range-v1", "categories": [valid_entry(current="84")]}},
        {"regression": {"rule": "usual-range-v1", "categories": [valid_entry(tolerance=None)]}},
    ],
)
def test_unreadable_judgment_is_treated_as_no_judgment(
    score_breakdown: Mapping[str, Any] | None,
) -> None:
    assert read_regression_judgments(score_breakdown) is None


@pytest.mark.parametrize(
    ("tolerance", "text"),
    [
        (0.0, "0"),
        (5.0, "5"),
        (6.0, "6"),
        (30.0, "30"),
        (5.6, "5.6"),
        (12.3, "12.3"),
        # 반올림하면 "하락 5, 허용 ±5"처럼 판정과 모순돼 보인다 — 버림한다.
        (4.88, "4.8"),
        (4.99, "4.9"),
    ],
)
def test_tolerance_is_displayed_without_rounding_up(tolerance: float, text: str) -> None:
    assert format_tolerance(tolerance) == text


def test_displayed_tolerance_stays_below_a_flagged_drop() -> None:
    judgment = judged("web_performance", PERFORMANCE_HISTORY, 88)

    assert judgment.drop == 5
    assert format_tolerance(judgment.tolerance) == "4.8"


def test_regression_is_described_against_the_usual_level() -> None:
    assert describe_judgment(SPEC_JUDGMENTS[0]) == (
        "웹 성능 점수가 평소 수준(93점)보다 9점 낮습니다 — 평소 흔들림(±6점) 밖입니다."
    )


def test_improvement_is_described_against_the_usual_level() -> None:
    assert describe_judgment(judged("accessibility", [90, 90, 90], 95)) == (
        "접근성 점수가 평소 수준(90점)보다 5점 높습니다 — 평소 흔들림(±0점) 밖입니다."
    )


def test_value_within_the_usual_range_is_described_as_such() -> None:
    assert describe_judgment(SPEC_JUDGMENTS[1]) == (
        "접근성 점수가 평소 수준(100점)의 평소 흔들림(±0점) 안에 있습니다."
    )
