"""ADR 0003의 보정 테스트 — 아무것도 배포하지 않은 넉 달의 실제 점수에 규칙을 재생한다.

수열은 2026-08-03 ~ 2026-12-03에 AIM 자신을 검사한 정기 검사 490회의 웹 성능 점수다
(검사가 만들어진 순서 그대로). 코드 변경이 한 줄도 없던 구간이라 여기서 나오는 "회귀"는
전부 거짓이다.

판정 규칙의 상수(배수 4, 절사 10%, 7회 중앙값, 바닥값 5, 상한 30)를 바꾸면 이 테스트가
그 대가를 숫자로 보여 준다. 횟수가 달라졌다면 테스트 숫자를 고치기 전에 그 변경이
ADR 0003의 목표(거짓 회귀는 드물게, 분명한 하락은 그 자리에서)를 여전히 지키는지 본다.

뒤쪽 테스트들은 ADR 0005(재측정으로 회귀 확정)의 보정이다. 의심된 측정을 최대 두 번 다시
쟀을 때 회귀로 확정될 확률을, 재측정 값이 같은 수열에서 독립으로 나온다고 보고 난수 없이
분수로 계산한다.
"""

from collections import Counter
from collections.abc import Sequence
from fractions import Fraction

from aim_api.services.regression_judgments import (
    RegressionStatus,
    RemeasureDecision,
    decide_remeasurement,
    judge_category,
)

# 490개를 한 줄에 하나씩 늘어놓지 않도록 포매터를 잠시 끈다.
# fmt: off
NO_DEPLOY_PERFORMANCE_SCORES: tuple[int, ...] = (
    92, 93, 92, 93, 93, 91, 92, 97, 93, 91, 92, 89, 94, 96, 92, 90, 90, 94, 93, 96, 94, 91, 94, 94,
    96, 92, 92, 90, 93, 93, 94, 95, 96, 97, 93, 93, 92, 93, 91, 95, 96, 94, 93, 93, 85, 95, 84, 93,
    84, 90, 90, 94, 95, 94, 95, 96, 88, 93, 97, 92, 94, 91, 92, 91, 85, 94, 96, 93, 94, 89, 90, 93,
    96, 92, 89, 94, 95, 96, 92, 91, 94, 95, 91, 92, 90, 94, 90, 91, 99, 93, 92, 94, 95, 91, 90, 92,
    91, 94, 95, 93, 94, 89, 92, 93, 93, 94, 89, 94, 91, 90, 93, 95, 90, 93, 94, 94, 96, 91, 92, 90,
    93, 93, 94, 92, 96, 90, 95, 90, 93, 86, 92, 94, 90, 94, 89, 95, 94, 95, 95, 91, 93, 94, 91, 94,
    93, 91, 88, 92, 93, 92, 93, 93, 92, 93, 89, 91, 95, 93, 94, 91, 92, 93, 93, 94, 95, 94, 95, 94,
    94, 94, 95, 94, 91, 94, 95, 92, 91, 89, 91, 94, 97, 94, 93, 95, 93, 93, 93, 94, 93, 91, 96, 93,
    90, 94, 88, 91, 88, 94, 90, 88, 94, 96, 96, 93, 93, 92, 92, 90, 94, 91, 92, 93, 90, 94, 94, 94,
    92, 90, 96, 93, 88, 89, 92, 89, 93, 94, 91, 92, 90, 94, 95, 91, 93, 93, 91, 93, 91, 94, 94, 97,
    96, 86, 91, 93, 90, 95, 91, 95, 89, 94, 98, 96, 94, 94, 93, 95, 94, 93, 94, 90, 94, 94, 94, 93,
    93, 94, 93, 94, 93, 93, 93, 94, 91, 96, 91, 93, 94, 93, 95, 95, 94, 96, 91, 92, 89, 92, 94, 94,
    95, 95, 94, 95, 91, 87, 91, 92, 96, 92, 88, 94, 93, 99, 94, 91, 94, 94, 95, 95, 94, 94, 91, 95,
    94, 95, 94, 93, 93, 92, 94, 96, 91, 95, 95, 94, 89, 96, 89, 97, 94, 94, 95, 93, 92, 91, 93, 89,
    95, 88, 94, 96, 95, 91, 89, 88, 88, 93, 93, 89, 93, 93, 95, 91, 94, 95, 94, 94, 90, 91, 82, 90,
    92, 93, 94, 94, 93, 91, 88, 91, 95, 88, 91, 96, 97, 89, 91, 94, 92, 89, 92, 93, 94, 95, 91, 94,
    91, 93, 91, 94, 94, 95, 91, 94, 95, 91, 96, 92, 85, 94, 94, 93, 94, 91, 92, 92, 93, 91, 89, 93,
    91, 87, 93, 91, 93, 93, 94, 96, 93, 89, 93, 94, 91, 93, 94, 93, 94, 93, 91, 94, 96, 97, 92, 94,
    93, 94, 90, 90, 96, 94, 92, 92, 94, 90, 94, 92, 89, 96, 91, 94, 91, 93, 93, 92, 89, 94, 93, 91,
    92, 94, 94, 93, 90, 87, 91, 93, 88, 96, 97, 93, 92, 91, 94, 90, 96, 93, 95, 96, 91, 93, 97, 89,
    93, 97, 91, 97, 94, 93, 93, 95, 93, 91,
)
# fmt: on

# 판정이 최근 28회 이력을 다 채운 뒤부터 센다.
WARM_UP_RUNS = 30


def is_regressed(history: Sequence[int], current: int) -> bool:
    judgment = judge_category("web_performance", history=history, current=current)
    return judgment is not None and judgment.status == RegressionStatus.REGRESSED


def count_detections(drop: int) -> tuple[int, int, int]:
    """어느 시점부터 점수가 `drop`만큼 낮아진 채로 이어질 때 몇 번이나 잡는지 센다.

    낮아진 값은 다음 회의 이력에 들어간다. 반환값은 (첫 회에 잡은 횟수,
    4회 안에 잡은 횟수, 시도 횟수)다.
    """
    caught_first = caught_within_four = trials = 0
    for start in range(WARM_UP_RUNS, len(NO_DEPLOY_PERFORMANCE_SCORES) - 8, 3):
        shifted = NO_DEPLOY_PERFORMANCE_SCORES[:start] + tuple(
            score - drop for score in NO_DEPLOY_PERFORMANCE_SCORES[start:]
        )
        flags = [is_regressed(shifted[:index], shifted[index]) for index in range(start, start + 4)]
        caught_first += flags[0]
        caught_within_four += any(flags)
        trials += 1

    return caught_first, caught_within_four, trials


def test_fixture_is_the_documented_series() -> None:
    assert len(NO_DEPLOY_PERFORMANCE_SCORES) == 490
    assert sum(NO_DEPLOY_PERFORMANCE_SCORES) == 45417
    assert NO_DEPLOY_PERFORMANCE_SCORES[:5] == (92, 93, 92, 93, 93)


def test_unchanged_service_rarely_looks_regressed() -> None:
    judged_runs = range(WARM_UP_RUNS, len(NO_DEPLOY_PERFORMANCE_SCORES))
    false_regressions = sum(
        is_regressed(NO_DEPLOY_PERFORMANCE_SCORES[:index], NO_DEPLOY_PERFORMANCE_SCORES[index])
        for index in judged_runs
    )

    assert len(judged_runs) == 460
    assert false_regressions / len(judged_runs) <= 0.06
    # ADR 0003의 규칙 그대로면 정확히 18회(3.9%)다.
    assert false_regressions == 18


def test_sustained_ten_point_drop_is_caught_on_its_first_run() -> None:
    caught_first, _, trials = count_detections(10)

    assert trials == 151
    assert caught_first / trials >= 0.85
    # ADR 0003의 규칙 그대로면 정확히 141회(93.4%)다.
    assert caught_first == 141


def test_sustained_seven_point_drop_is_caught_within_four_runs() -> None:
    _, caught_within_four, trials = count_detections(7)

    assert caught_within_four / trials >= 0.80
    # ADR 0003의 규칙 그대로면 정확히 134회(88.7%)다.
    assert caught_within_four == 134


def confirmation_probability(
    history: Sequence[int],
    first: int,
    population: Sequence[int],
) -> Fraction:
    """재측정 값이 `population`에서 독립으로 나올 때 이 측정이 회귀로 확정될 확률.

    재측정은 언제나 성공한다고 본다. 식을 따로 쓰지 않고 규칙 함수에 나올 수 있는 값을
    전부 넣어 본다 — 한 번 재고 정해지지 않으면 한 번 더 잰다.
    """

    def decide(*attempts: int) -> RemeasureDecision:
        return decide_remeasurement(history=history, first_score=first, attempts=attempts)

    if decide() == RemeasureDecision.NOT_SUSPECTED:
        return Fraction(0)

    counts = Counter(population)
    total = len(population)
    probability = Fraction(0)
    for first_again, first_count in counts.items():
        after_one = decide(first_again)
        if after_one == RemeasureDecision.CONFIRMED:
            probability += Fraction(first_count, total)
        elif after_one == RemeasureDecision.NEEDS_MORE:
            probability += sum(
                Fraction(first_count * second_count, total * total)
                for second_again, second_count in counts.items()
                if decide(first_again, second_again) == RemeasureDecision.CONFIRMED
            )

    return probability


def expected_confirmed_detections(drop: int) -> tuple[Fraction, Fraction, int]:
    """`count_detections`와 같은 시나리오에서, 재측정까지 거쳐 회귀로 확정되는 기대 횟수.

    하락 뒤의 재측정 값은 수열 전체를 `drop`만큼 낮춘 것에서 나온다고 본다. 반환값은
    (첫 회에 확정되는 기대 횟수, 4회 안에 한 번이라도 확정되는 기대 횟수, 시도 횟수)다.
    """
    lowered_population = tuple(score - drop for score in NO_DEPLOY_PERFORMANCE_SCORES)
    confirmed_first = confirmed_within_four = Fraction(0)
    trials = 0
    for start in range(WARM_UP_RUNS, len(NO_DEPLOY_PERFORMANCE_SCORES) - 8, 3):
        shifted = NO_DEPLOY_PERFORMANCE_SCORES[:start] + tuple(
            score - drop for score in NO_DEPLOY_PERFORMANCE_SCORES[start:]
        )
        missed_every_run = Fraction(1)
        for index in range(start, start + 4):
            confirmed = confirmation_probability(
                shifted[:index],
                shifted[index],
                lowered_population,
            )
            if index == start:
                confirmed_first += confirmed
            missed_every_run *= 1 - confirmed
        confirmed_within_four += 1 - missed_every_run
        trials += 1

    return confirmed_first, confirmed_within_four, trials


def stretched_scores(scale: float) -> tuple[int, ...]:
    """픽스처를 중앙값 93에서 `scale`배로 늘인 수열 — 흔들림이 더 큰 사이트를 흉내 낸다."""
    return tuple(
        max(0, min(100, round(93 + scale * (score - 93)))) for score in NO_DEPLOY_PERFORMANCE_SCORES
    )


def expected_false_regressions_in_first_runs(series: Sequence[int]) -> tuple[Fraction, int]:
    """새 프로젝트의 2~10번째 검사에서 회귀로 확정되는 기대 횟수와 판정 횟수.

    수열을 7칸씩 옮겨 가며 10개짜리 창으로 끊고, 창 안의 앞선 값만 이력으로 삼는다.
    """
    expected = Fraction(0)
    judged = 0
    for start in range(0, len(series) - 29, 7):
        window = series[start : start + 10]
        for position in range(1, len(window)):
            expected += confirmation_probability(window[:position], window[position], series)
            judged += 1

    return expected, judged


def test_remeasuring_rarely_confirms_a_regression_on_an_unchanged_service() -> None:
    judged_runs = range(WARM_UP_RUNS, len(NO_DEPLOY_PERFORMANCE_SCORES))
    expected_false_regressions = sum(
        confirmation_probability(
            NO_DEPLOY_PERFORMANCE_SCORES[:index],
            NO_DEPLOY_PERFORMANCE_SCORES[index],
            NO_DEPLOY_PERFORMANCE_SCORES,
        )
        for index in judged_runs
    )

    assert expected_false_regressions / len(judged_runs) <= Fraction(1, 100)
    # ADR 0005의 규칙 그대로면 의심 18회 가운데 2.92회(0.63%)가 회귀로 남는다.
    assert expected_false_regressions == Fraction(350223, 120050)


def test_sustained_ten_point_drop_is_still_caught_on_its_first_run() -> None:
    confirmed_first, _, trials = expected_confirmed_detections(10)

    assert trials == 151
    assert confirmed_first / trials >= Fraction(90, 100)
    # ADR 0005의 규칙 그대로면 140.51회(93.05%)다. 재측정 전에는 141회였다.
    assert round(float(confirmed_first), 2) == 140.51


def test_sustained_seven_point_drop_is_still_caught_within_four_runs() -> None:
    _, confirmed_within_four, trials = expected_confirmed_detections(7)

    assert confirmed_within_four / trials >= Fraction(78, 100)
    # ADR 0005의 규칙 그대로면 121.85회(80.69%)다. 재측정 전에는 134회였다.
    assert round(float(confirmed_within_four), 2) == 121.85


def test_new_project_on_a_noisy_site_rarely_sees_a_false_regression() -> None:
    # 성능 표준편차 5.8(시끄러움)과 13.2(매우 시끄러움)에 해당하는 수열.
    noisy, noisy_judged = expected_false_regressions_in_first_runs(stretched_scores(2.5))
    very_noisy, very_noisy_judged = expected_false_regressions_in_first_runs(stretched_scores(6.5))

    assert noisy_judged == very_noisy_judged == 594
    assert noisy / noisy_judged <= Fraction(3, 100)
    assert very_noisy / very_noisy_judged <= Fraction(6, 100)
    # ADR 0005의 규칙 그대로면 8.33회(1.40%), 22.46회(3.78%)다.
    assert round(float(noisy), 2) == 8.33
    assert round(float(very_noisy), 2) == 22.46
