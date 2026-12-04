"""ADR 0003의 보정 테스트 — 아무것도 배포하지 않은 넉 달의 실제 점수에 규칙을 재생한다.

수열은 2026-08-03 ~ 2026-12-03에 AIM 자신을 검사한 정기 검사 490회의 웹 성능 점수다
(검사가 만들어진 순서 그대로). 코드 변경이 한 줄도 없던 구간이라 여기서 나오는 "회귀"는
전부 거짓이다.

판정 규칙의 상수(배수 4, 절사 10%, 7회 중앙값, 바닥값 5, 상한 30)를 바꾸면 이 테스트가
그 대가를 숫자로 보여 준다. 횟수가 달라졌다면 테스트 숫자를 고치기 전에 그 변경이
ADR 0003의 목표(거짓 회귀는 드물게, 분명한 하락은 그 자리에서)를 여전히 지키는지 본다.
"""

from collections.abc import Sequence

from aim_api.services.regression_judgments import RegressionStatus, judge_category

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
