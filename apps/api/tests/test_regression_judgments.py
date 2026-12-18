"""평소 대비 회귀 판정 규칙 — ADR 0003의 "규칙을 고정하는 예"와 경계 조건.

이력은 오래된 것 → 최신 순이다.
"""

from collections.abc import Mapping, Sequence
from fractions import Fraction
from typing import Any

import pytest
from aim_api.services.regression_judgments import (
    CategoryJudgment,
    ConfirmationOutcome,
    RegressionConfirmation,
    RegressionStatus,
    RemeasureDecision,
    build_regression_breakdown,
    decide_remeasurement,
    describe_judgment,
    format_tolerance,
    judge_categories,
    judge_category,
    needs_remeasurement,
    read_regression_judgments,
    read_remeasured_scores,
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


# --- 재측정으로 회귀 확정 (ADR 0005) -------------------------------------------------
#
# 웹 성능의 첫 측정이 평소 범위 아래면(의심) 최대 두 번 다시 재고, 다시 재도 벗어날 때만
# 회귀다. 아래 `attempts`는 재측정 시도를 잰 순서대로 적은 것이고 None은 실패한 재측정이다.

NEW_PROJECT_HISTORY = [93]
NINE_RUN_HISTORY = PERFORMANCE_HISTORY[:9]


def confirmed(*remeasured: int) -> RegressionConfirmation:
    return RegressionConfirmation(ConfirmationOutcome.CONFIRMED, remeasured)


def cancelled(*remeasured: int) -> RegressionConfirmation:
    return RegressionConfirmation(ConfirmationOutcome.NOT_CONFIRMED, remeasured)


def unavailable(*remeasured: int) -> RegressionConfirmation:
    return RegressionConfirmation(ConfirmationOutcome.UNAVAILABLE, remeasured)


def judged_performance(
    history: Sequence[int],
    first: int,
    attempts: Sequence[int | None],
) -> CategoryJudgment:
    judgments = judge_categories(
        current_scores={"web_performance": first},
        history_by_category={"web_performance": history},
        performance_remeasurements=attempts,
    )
    assert len(judgments) == 1
    return judgments[0]


@pytest.mark.parametrize(
    ("history", "first", "attempts", "status", "confirmation"),
    [
        (PERFORMANCE_HISTORY, 89, [], WITHIN, None),
        (PERFORMANCE_HISTORY, 87, [86], REGRESSED, confirmed(86)),
        (PERFORMANCE_HISTORY, 87, [92, 88], REGRESSED, confirmed(92, 88)),
        (PERFORMANCE_HISTORY, 87, [92, 89], WITHIN, cancelled(92, 89)),
        # 평소보다 높게 나온 재측정도 평소 범위로 센다.
        (PERFORMANCE_HISTORY, 87, [99, 92], WITHIN, cancelled(99, 92)),
        (PERFORMANCE_HISTORY, 87, [92, None], REGRESSED, unavailable(92)),
        # 시간이 모자라 한 번도 다시 재지 못했다.
        (PERFORMANCE_HISTORY, 87, [], REGRESSED, unavailable()),
        (NEW_PROJECT_HISTORY, 87, [90], WITHIN, cancelled(90)),
        (NEW_PROJECT_HISTORY, 87, [86, 91], WITHIN, cancelled(86, 91)),
        (NEW_PROJECT_HISTORY, 87, [86, 85], REGRESSED, confirmed(86, 85)),
        (NEW_PROJECT_HISTORY, 87, [86, None], REGRESSED, unavailable(86)),
        # 이력 9개까지는 "세 번 모두" 벗어나야 회귀다.
        (NINE_RUN_HISTORY, 87, [86, 91], WITHIN, cancelled(86, 91)),
    ],
)
def test_remeasurement_spec_examples(
    history: list[int],
    first: int,
    attempts: list[int | None],
    status: RegressionStatus,
    confirmation: RegressionConfirmation | None,
) -> None:
    judgment = judged_performance(history, first, attempts)

    assert judgment.status == status
    assert judgment.confirmation == confirmation
    # 점수와 하락폭은 언제나 첫 측정 기준이다.
    assert judgment.current == first
    assert judgment.baseline == 93
    assert judgment.delta == first - 93


@pytest.mark.parametrize(
    ("history", "first", "attempts", "decision"),
    [
        (PERFORMANCE_HISTORY, 89, [], RemeasureDecision.NOT_SUSPECTED),
        (PERFORMANCE_HISTORY, 87, [], RemeasureDecision.NEEDS_MORE),
        (PERFORMANCE_HISTORY, 87, [86], RemeasureDecision.CONFIRMED),
        (PERFORMANCE_HISTORY, 87, [92], RemeasureDecision.NEEDS_MORE),
        (PERFORMANCE_HISTORY, 87, [92, 89], RemeasureDecision.NOT_CONFIRMED),
        (PERFORMANCE_HISTORY, 87, [92, 88], RemeasureDecision.CONFIRMED),
        (NEW_PROJECT_HISTORY, 87, [90], RemeasureDecision.NOT_CONFIRMED),
        (NEW_PROJECT_HISTORY, 87, [86], RemeasureDecision.NEEDS_MORE),
        (NEW_PROJECT_HISTORY, 87, [86, 85], RemeasureDecision.CONFIRMED),
        (NEW_PROJECT_HISTORY, 87, [86, 91], RemeasureDecision.NOT_CONFIRMED),
        # 이력이 없거나(첫 검사) 첫 측정에 점수가 없으면 의심할 것이 없다.
        ([], 87, [], RemeasureDecision.NOT_SUSPECTED),
        (PERFORMANCE_HISTORY, None, [], RemeasureDecision.NOT_SUSPECTED),
        # 평소보다 높게 나온 첫 측정은 다시 재지 않는다.
        (PERFORMANCE_HISTORY, 99, [], RemeasureDecision.NOT_SUSPECTED),
        # 실패한 시도도 두 번에 든다 — 세 번째 시도는 성공했어도 세지 않는다.
        (PERFORMANCE_HISTORY, 87, [92, None, 86], RemeasureDecision.NEEDS_MORE),
        (NEW_PROJECT_HISTORY, 87, [None, 86, 85], RemeasureDecision.NEEDS_MORE),
    ],
)
def test_remeasurement_decision(
    history: list[int],
    first: int | None,
    attempts: list[int | None],
    decision: RemeasureDecision,
) -> None:
    assert decide_remeasurement(history=history, first_score=first, attempts=attempts) == decision


def test_the_same_remeasurements_decide_differently_at_the_ten_run_boundary() -> None:
    assert len(NINE_RUN_HISTORY) == 9
    assert len(PERFORMANCE_HISTORY) == 10

    # 9개: 또 벗어난 재측정 하나로는 정하지 못한다. 10개: 그 하나로 확정이다.
    assert (
        decide_remeasurement(history=NINE_RUN_HISTORY, first_score=87, attempts=[86])
        == RemeasureDecision.NEEDS_MORE
    )
    assert (
        decide_remeasurement(history=PERFORMANCE_HISTORY, first_score=87, attempts=[86])
        == RemeasureDecision.CONFIRMED
    )
    # 9개: 평소 범위 재측정 하나로 취소다. 10개: 하나로는 정하지 못한다.
    assert (
        decide_remeasurement(history=NINE_RUN_HISTORY, first_score=87, attempts=[92])
        == RemeasureDecision.NOT_CONFIRMED
    )
    assert (
        decide_remeasurement(history=PERFORMANCE_HISTORY, first_score=87, attempts=[92])
        == RemeasureDecision.NEEDS_MORE
    )


@pytest.mark.parametrize(
    ("history", "attempts", "status", "confirmation"),
    [
        # 실패한 재측정은 시도 횟수에는 세지만 어느 쪽으로도 세지 않는다.
        (PERFORMANCE_HISTORY, [None, 92], REGRESSED, unavailable(92)),
        (PERFORMANCE_HISTORY, [None, 86], REGRESSED, confirmed(86)),
        (PERFORMANCE_HISTORY, [None, None], REGRESSED, unavailable()),
        (NEW_PROJECT_HISTORY, [None, 90], WITHIN, cancelled(90)),
        (NEW_PROJECT_HISTORY, [None, 86], REGRESSED, unavailable(86)),
        # 두 번을 넘는 시도는 세지 않는다.
        (PERFORMANCE_HISTORY, [92, None, 86], REGRESSED, unavailable(92)),
        (NEW_PROJECT_HISTORY, [86, None, 90], REGRESSED, unavailable(86)),
    ],
)
def test_failed_remeasurements_count_as_attempts_but_not_as_evidence(
    history: list[int],
    attempts: list[int | None],
    status: RegressionStatus,
    confirmation: RegressionConfirmation,
) -> None:
    judgment = judged_performance(history, 87, attempts)

    assert judgment.status == status
    assert judgment.confirmation == confirmation


def test_a_remeasurement_exactly_at_the_tolerance_is_within_the_usual_range() -> None:
    # 허용폭 5(바닥값): 평소 93에서 5점 낮은 88은 평소 범위다.
    assert judged_performance(NEW_PROJECT_HISTORY, 87, [88]).status == WITHIN
    # 허용폭 4.88: 같은 88이 벗어난 값이다.
    assert judged_performance(PERFORMANCE_HISTORY, 87, [88]).confirmation == (confirmed(88))


@pytest.mark.parametrize(
    ("history", "first", "attempts", "expected"),
    [
        (PERFORMANCE_HISTORY, 89, [], False),
        (PERFORMANCE_HISTORY, 87, [], True),
        # 이력 10개 이상: 또 벗어나면 그 자리에서 확정 — 한 번만 더 잰다.
        (PERFORMANCE_HISTORY, 87, [86], False),
        (PERFORMANCE_HISTORY, 87, [92], True),
        (PERFORMANCE_HISTORY, 87, [92, 89], False),
        # 이력 10개 미만: 평소 범위면 그 자리에서 취소 — 한 번만 더 잰다.
        (NEW_PROJECT_HISTORY, 87, [90], False),
        (NEW_PROJECT_HISTORY, 87, [86], True),
        (NEW_PROJECT_HISTORY, 87, [86, 85], False),
        # 실패한 재측정도 시도로 센다 — 두 번을 넘겨 재지 않는다.
        (PERFORMANCE_HISTORY, 87, [None], True),
        (PERFORMANCE_HISTORY, 87, [None, None], False),
        (PERFORMANCE_HISTORY, 87, [92, None], False),
        ([], 87, [], False),
        (PERFORMANCE_HISTORY, None, [], False),
    ],
)
def test_another_remeasurement_is_needed_only_while_undecided(
    history: list[int],
    first: int | None,
    attempts: list[int | None],
    expected: bool,
) -> None:
    assert needs_remeasurement(history=history, first_score=first, attempts=attempts) is expected


def test_judging_again_with_a_different_history_uses_the_new_usual_range() -> None:
    # 워커가 볼 때는 이력이 1개라 재측정 한 번(90점)으로 취소했다.
    assert judged_performance(NEW_PROJECT_HISTORY, 87, [90]).status == WITHIN

    # 다시 채점할 때 이력이 10개가 됐다면 평소 범위 한 번으로는 모자라다 — 확인 못 함.
    judgment = judged_performance(PERFORMANCE_HISTORY, 87, [90])
    assert judgment.status == REGRESSED
    assert judgment.confirmation == unavailable(90)

    # 다시 채점할 때 첫 측정이 의심이 아니게 됐으면 재측정 값은 쓰지 않는다.
    lower_history = [88, 87, 88, 86, 88, 87, 88, 87, 88, 87]
    judgment = judged_performance(lower_history, 87, [70, 70])
    assert judgment.status == WITHIN
    assert judgment.confirmation is None


def test_only_web_performance_is_confirmed_by_remeasuring() -> None:
    judgments = judge_categories(
        current_scores={"accessibility": 80, "web_performance": 99},
        history_by_category={"accessibility": [100], "web_performance": PERFORMANCE_HISTORY},
        performance_remeasurements=[92, 89],
    )

    by_key = {judgment.key: judgment for judgment in judgments}
    assert by_key["accessibility"].status == REGRESSED
    assert by_key["accessibility"].confirmation is None
    # 개선으로 판정된 웹 성능은 다시 확인하지 않는다.
    assert by_key["web_performance"].status == IMPROVED
    assert by_key["web_performance"].confirmation is None


def test_suspected_performance_without_remeasurements_stays_regressed() -> None:
    judgments = judge_categories(
        current_scores={"web_performance": 87},
        history_by_category={"web_performance": PERFORMANCE_HISTORY},
    )

    assert judgments[0].status == REGRESSED
    assert judgments[0].confirmation == unavailable()


@pytest.mark.parametrize(
    ("stored", "attempts"),
    [
        (None, []),
        ([], []),
        ([{"performance_score": 92}, {"performance_score": 89}], [92, 89]),
        # 실패한 재측정은 점수가 없다.
        ([{"performance_score": None, "failure_reason": "Lighthouse scan timed out."}], [None]),
        ([{"performance_score": 92}, {"failure_reason": "Lighthouse CLI failed."}], [92, None]),
        # 점수로 읽을 수 없는 값은 실패한 재측정으로 센다.
        ([{"performance_score": "92"}, {"performance_score": True}], [None, None]),
        ([{"performance_score": 101}, {"performance_score": -1}], [None, None]),
        ([{"performance_score": 92.5}, "92"], [None, None]),
        ("92, 89", []),
        ({"performance_score": 92}, []),
    ],
)
def test_stored_remeasurements_are_read_as_attempts(
    stored: object,
    attempts: list[int | None],
) -> None:
    assert read_remeasured_scores(stored) == attempts


CANCELLED_JUDGMENT = CategoryJudgment(
    key="web_performance",
    status=WITHIN,
    current=87,
    baseline=93,
    delta=-6,
    tolerance=4.88,
    history_count=10,
    confirmation=cancelled(92, 89),
)

CANCELLED_ENTRY: dict[str, Any] = {
    "key": "web_performance",
    "status": "within_usual_range",
    "current": 87,
    "baseline": 93,
    "delta": -6,
    "tolerance": 4.88,
    "history_count": 10,
    "confirmation": {"outcome": "not_confirmed", "remeasured": [92, 89]},
}


def test_confirmation_is_stored_only_on_the_suspected_category() -> None:
    block = build_regression_breakdown([CANCELLED_JUDGMENT, SPEC_JUDGMENTS[1]])

    assert block["categories"][0] == CANCELLED_ENTRY
    assert "confirmation" not in block["categories"][1]


def test_stored_confirmation_is_read_back() -> None:
    judgments = [
        CANCELLED_JUDGMENT,
        judged_performance(PERFORMANCE_HISTORY, 87, [86]),
        judged_performance(PERFORMANCE_HISTORY, 87, []),
    ]
    for judgment in judgments:
        breakdown = {"version": 2, "regression": build_regression_breakdown([judgment])}

        assert read_regression_judgments(breakdown) == [judgment]


@pytest.mark.parametrize(
    "confirmation",
    [
        None,
        "not_confirmed",
        ["not_confirmed", 92, 89],
        {"remeasured": [92, 89]},
        {"outcome": "not_confirmed"},
        {"outcome": "maybe", "remeasured": [92, 89]},
        {"outcome": "not_confirmed", "remeasured": "92, 89"},
        {"outcome": "not_confirmed", "remeasured": [92.5]},
        {"outcome": "not_confirmed", "remeasured": ["92"]},
        {"outcome": "not_confirmed", "remeasured": [True]},
        {"outcome": "not_confirmed", "remeasured": [101]},
        {"outcome": "not_confirmed", "remeasured": [-1]},
        # 재측정은 두 번까지다.
        {"outcome": "not_confirmed", "remeasured": [92, 89, 90]},
        # 다시 잰 값이 없으면 의심을 취소할 수 없다.
        {"outcome": "not_confirmed", "remeasured": []},
        # 판정(평소 범위)과 어긋나는 확인 결과.
        {"outcome": "confirmed", "remeasured": [86]},
        {"outcome": "unavailable", "remeasured": []},
    ],
)
def test_unreadable_confirmation_is_dropped_but_the_judgment_is_still_read(
    confirmation: object,
) -> None:
    entry = dict(CANCELLED_ENTRY, confirmation=confirmation)
    breakdown = {"regression": {"rule": "usual-range-v1", "categories": [entry]}}

    judgments = read_regression_judgments(breakdown)

    assert judgments is not None
    assert judgments[0].status == WITHIN
    assert judgments[0].confirmation is None


def test_a_cancelled_confirmation_on_a_regressed_judgment_is_dropped() -> None:
    entry = dict(CANCELLED_ENTRY, status="regressed")
    breakdown = {"regression": {"rule": "usual-range-v1", "categories": [entry]}}

    judgments = read_regression_judgments(breakdown)

    assert judgments is not None
    assert judgments[0].status == REGRESSED
    assert judgments[0].confirmation is None


def test_a_regression_confirmed_without_a_remeasured_value_is_read_as_unconfirmed() -> None:
    entry = dict(
        CANCELLED_ENTRY,
        status="regressed",
        confirmation={"outcome": "confirmed", "remeasured": []},
    )
    breakdown = {"regression": {"rule": "usual-range-v1", "categories": [entry]}}

    judgments = read_regression_judgments(breakdown)

    # 규칙은 다시 잰 값 없이 확정하지 않는다 — 읽을 수 없는 확인 결과로 보고 판정만 읽는다.
    assert judgments is not None
    assert judgments[0].status == REGRESSED
    assert judgments[0].confirmation is None


REGRESSED_SENTENCE = "웹 성능 점수가 평소 수준(93점)보다 6점 낮습니다 — 평소 흔들림"
CANCELLED_SENTENCE = "웹 성능의 첫 측정(87점)은 평소 수준(93점)보다 6점 낮았지만, 바로 다시 잰"
SHORT_HISTORY_NOTE = " 검사 이력이 10회가 되기 전에는 세 번 모두 벗어나야 회귀로 봅니다."


@pytest.mark.parametrize(
    ("history", "attempts", "sentence"),
    [
        (
            PERFORMANCE_HISTORY,
            [92, 89],
            f"{CANCELLED_SENTENCE} 두 번(92점, 89점)이 모두 평소 흔들림(±4.8점) 안이라 "
            "회귀로 보지 않습니다.",
        ),
        (
            NEW_PROJECT_HISTORY,
            [86, 91],
            f"{CANCELLED_SENTENCE} 두 번(86점, 91점) 중 91점이 평소 흔들림(±5점) 안이라 "
            f"회귀로 보지 않습니다.{SHORT_HISTORY_NOTE}",
        ),
        (
            NEW_PROJECT_HISTORY,
            [90],
            f"{CANCELLED_SENTENCE} 값(90점)이 평소 흔들림(±5점) 안이라 "
            f"회귀로 보지 않습니다.{SHORT_HISTORY_NOTE}",
        ),
        (
            PERFORMANCE_HISTORY,
            [86],
            f"{REGRESSED_SENTENCE}(±4.8점) 밖이고, 바로 다시 잰 값(86점)도 밖이었습니다.",
        ),
        (
            PERFORMANCE_HISTORY,
            [92, 88],
            f"{REGRESSED_SENTENCE}(±4.8점) 밖이고, 바로 다시 잰 두 번(92점, 88점) 중 "
            "88점도 밖이었습니다.",
        ),
        (
            NEW_PROJECT_HISTORY,
            [86, 85],
            f"{REGRESSED_SENTENCE}(±5점) 밖이고, 바로 다시 잰 두 번(86점, 85점)도 모두 "
            "밖이었습니다.",
        ),
        (
            PERFORMANCE_HISTORY,
            [],
            f"{REGRESSED_SENTENCE}(±4.8점) 밖입니다. 다시 재서 확인하지는 못했습니다.",
        ),
        (
            PERFORMANCE_HISTORY,
            [92, None],
            f"{REGRESSED_SENTENCE}(±4.8점) 밖입니다. 바로 다시 잰 값(92점)은 평소 범위 "
            "안이었지만, 한 번 더 재지 못해 확인하지 못했습니다.",
        ),
        (
            NEW_PROJECT_HISTORY,
            [86, None],
            f"{REGRESSED_SENTENCE}(±5점) 밖입니다. 바로 다시 잰 값(86점)도 밖이었지만, "
            "한 번 더 재지 못해 확인하지 못했습니다.",
        ),
    ],
)
def test_the_sentence_says_what_each_remeasurement_showed(
    history: list[int],
    attempts: list[int | None],
    sentence: str,
) -> None:
    assert describe_judgment(judged_performance(history, 87, attempts)) == sentence
