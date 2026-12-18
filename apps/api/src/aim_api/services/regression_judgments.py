"""평소 대비 회귀 판정 — "직전보다 낮다"가 아니라 "평소를 벗어났다".

카테고리 점수의 최근 이력에서 평소 수준(최근 7회 중앙값)과 평소 흔들림(최근 28회가
실제로 흔들린 폭)을 구하고, 이번 점수가 그 폭을 벗어났는지 본다. 측정값은 스스로
흔들리므로, 직전 1회와의 차이만으로는 아무것도 바뀌지 않은 서비스에서도 회귀가 나온다.

판정은 점수를 계산할 때 한 번 하고 `score_breakdown["regression"]`에 저장한다.
회귀 안정성 점수는 그 계산 안에서 방금 내린 판정으로 매긴다. 그 뒤에 읽는 쪽은 저장된
판정만 읽는다 — AI 진단과 배포 요약은 `read_regression_judgments`로, 결과 화면은 웹의
`buildUsualRangeRow`로. 읽는 곳마다 다시 계산하면 서로 다른 답이 나온다.

웹 성능만은 한 번 튀는 낮은 측정이 있어, 첫 측정이 평소 범위 아래면 그 자리에서 최대
두 번 다시 재고 다시 재도 벗어날 때만 회귀로 본다. 점수·이력·하락폭은 언제나 첫 측정이다.
워커가 "더 잴지" 정할 때와 채점이 판정할 때 `decide_remeasurement` 하나를 같이 쓴다.

규칙과 상수의 근거: docs/decisions/0003-noise-aware-regression-judgment.md,
docs/decisions/0005-confirm-regression-by-remeasuring.md
"""

import math
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from fractions import Fraction
from typing import Any, Final
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import InstrumentedAttribute, Session

from aim_api.models.check_run import CheckRun, CheckRunStatus
from aim_api.models.scanner_result import LighthouseResult, ScoreResult

REGRESSION_RULE: Final = "usual-range-v1"

JUDGED_CATEGORY_KEYS: Final[tuple[str, ...]] = (
    "availability",
    "functional_stability",
    "web_performance",
    "accessibility",
    "seo_basic_quality",
)

# Lighthouse가 실패하면 이 카테고리들은 0점 처리된다 — 측정값이 아니라 측정 실패다.
LIGHTHOUSE_CATEGORY_KEYS: Final[frozenset[str]] = frozenset(
    {"web_performance", "accessibility", "seo_basic_quality"}
)

CATEGORY_LABELS_KO: Final[dict[str, str]] = {
    "availability": "가용성",
    "functional_stability": "기능 안정성",
    "web_performance": "웹 성능",
    "accessibility": "접근성",
    "seo_basic_quality": "SEO/기본 품질",
}

# 흔들림을 배우는 창. 약 일주일 치 정기 검사에 해당한다.
HISTORY_WINDOW: Final = 28
# 평소 수준을 재는 창. 하락이 4회 이어지면(7개 중 과반) 그것이 새 평소가 된다.
BASELINE_WINDOW: Final = 7
TOLERANCE_MULTIPLIER: Final = 4
# 이력이 아무리 시끄러워도 평소에서 이만큼 넘게 떨어지면 회귀로 본다.
TOLERANCE_CAP: Final = 30
# 성능 점수는 원래 몇 점씩 흔들린다. 이력이 적어 흔들림을 덜 배운 동안에는
# 허용폭이 이 밑으로 내려가지 않는다. 다른 카테고리는 결정론적이라 바닥값이 없다.
PERFORMANCE_TOLERANCE_FLOOR: Final = 5
PERFORMANCE_FLOOR_BELOW_HISTORY_COUNT: Final = 10

# 다시 재서 확인하는 카테고리. 나머지는 다시 재도 같은 값이 나온다.
REMEASURED_CATEGORY_KEY: Final = "web_performance"
MAX_REMEASUREMENTS: Final = 2
# 이력이 이보다 적으면 첫 측정과 재측정 두 번이 모두 벗어나야 회귀다. 흔들림을 덜 배운
# 동안에는 증거를 더 요구한다. 성능 허용폭의 바닥값이 꺼지는 경계와 같다.
ALL_MUST_EXCEED_BELOW_HISTORY_COUNT: Final = PERFORMANCE_FLOOR_BELOW_HISTORY_COUNT


class RegressionStatus(StrEnum):
    REGRESSED = "regressed"
    WITHIN_USUAL_RANGE = "within_usual_range"
    IMPROVED = "improved"


class ConfirmationOutcome(StrEnum):
    """의심된 판정을 재측정으로 확인한 결과."""

    CONFIRMED = "confirmed"
    NOT_CONFIRMED = "not_confirmed"
    # 다시 재지 못했거나 잰 값이 모자라 정하지 못했다 — 첫 측정의 판정(회귀)을 그대로 둔다.
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class RegressionConfirmation:
    outcome: ConfirmationOutcome
    # 성공한 재측정의 점수, 잰 순서.
    remeasured: tuple[int, ...]


class RemeasureDecision(StrEnum):
    NOT_SUSPECTED = "not_suspected"
    CONFIRMED = "confirmed"
    NOT_CONFIRMED = "not_confirmed"
    NEEDS_MORE = "needs_more"


@dataclass(frozen=True)
class CategoryJudgment:
    key: str
    status: RegressionStatus
    current: int
    baseline: int
    # current - baseline. 회귀면 음수다.
    delta: int
    # 소수 둘째 자리에서 버림한 허용폭.
    tolerance: float
    history_count: int
    # 첫 측정이 의심돼 재측정으로 확인한 결과. 의심되지 않은 판정에는 없다.
    # 이 값이 있어도 current·delta는 첫 측정이다.
    confirmation: RegressionConfirmation | None = None

    @property
    def drop(self) -> int:
        return self.baseline - self.current


def usual_level(history: Sequence[int]) -> int:
    """평소 수준 — 최근 7회의 중앙값.

    짝수 개면 가운데 두 값 중 높은 쪽을 쓴다. 이력이 [100, 0]일 때 평소를 0으로 보면
    고장 직후의 재검사가 "평소 범위"가 된다.
    """
    return statistics.median_high(history[-BASELINE_WINDOW:])


def trimmed_deviation_count(history_count: int) -> int:
    """흔들림을 잴 때 버리는 가장 큰 편차의 개수 — 이력의 약 10%, 최소 1개."""
    if history_count <= 14:
        return 1
    if history_count <= 25:
        return 2
    return 3


def usual_spread(history: Sequence[int]) -> Fraction:
    """평소 흔들림 — 최근 28회가 중앙값에서 떨어진 거리의 절사 평균.

    가장 큰 편차 약 10%를 버려, 가끔 섞이는 튀는 값 하나가 허용폭을 부풀리지 않게 한다.
    버리고 남는 값이 없으면 가장 작은 거리 하나만 쓴다(이력이 1개면 0).
    """
    window = history[-HISTORY_WINDOW:]
    center = Fraction(statistics.median(window))
    deviations = sorted(abs(value - center) for value in window)
    kept = deviations[: max(1, len(deviations) - trimmed_deviation_count(len(deviations)))]
    return sum(kept, Fraction(0)) / len(kept)


def tolerance_for(category_key: str, history: Sequence[int]) -> Fraction:
    """허용폭 — 평소 수준에서 이만큼까지 벗어나는 것은 평소 흔들림으로 본다."""
    has_short_history = len(history) < PERFORMANCE_FLOOR_BELOW_HISTORY_COUNT
    floor = (
        PERFORMANCE_TOLERANCE_FLOOR
        if category_key == "web_performance" and has_short_history
        else 0
    )
    learned = TOLERANCE_MULTIPLIER * usual_spread(history)
    return min(Fraction(TOLERANCE_CAP), max(learned, Fraction(floor)))


def judge_category(
    category_key: str,
    *,
    history: Sequence[int],
    current: int | None,
) -> CategoryJudgment | None:
    """한 카테고리를 판정한다. 이력이 없거나 이번 점수가 없으면 판정하지 않는다.

    `history`는 오래된 것 → 최신 순의 유효한 점수다.
    """
    if current is None or not history:
        return None

    baseline = usual_level(history)
    tolerance = tolerance_for(category_key, history)
    delta = current - baseline
    if -delta > tolerance:
        status = RegressionStatus.REGRESSED
    elif delta > tolerance:
        status = RegressionStatus.IMPROVED
    else:
        status = RegressionStatus.WITHIN_USUAL_RANGE

    return CategoryJudgment(
        key=category_key,
        status=status,
        current=current,
        baseline=baseline,
        delta=delta,
        tolerance=math.floor(tolerance * 100) / 100,
        history_count=min(len(history), HISTORY_WINDOW),
    )


def decide_remeasurement(
    *,
    history: Sequence[int],
    first_score: int | None,
    attempts: Sequence[int | None],
) -> RemeasureDecision:
    """의심된 웹 성능 판정을 지금까지의 재측정으로 정할 수 있는지 본다.

    `attempts`는 재측정 시도를 잰 순서대로 적은 것이다(성공이면 점수, 실패면 None).
    앞의 두 번만 세고, 실패한 시도는 어느 쪽으로도 세지 않는다. 재측정 값은 첫 측정과
    같은 평소 수준·허용폭으로 본다 — 평소보다 높게 나온 값도 평소 범위다.
    """
    if first_score is None or not history:
        return RemeasureDecision.NOT_SUSPECTED

    baseline = usual_level(history)
    tolerance = tolerance_for(REMEASURED_CATEGORY_KEY, history)
    if baseline - first_score <= tolerance:
        return RemeasureDecision.NOT_SUSPECTED

    # 이력이 충분하면 재측정이 한 번만 또 벗어나도 확정이고 두 번 다 평소 범위여야 취소다
    # (세 번 중 두 번). 이력이 짧으면 두 번 다 벗어나야 확정이고 한 번만 평소 범위여도
    # 취소다(세 번 모두).
    has_short_history = len(history) < ALL_MUST_EXCEED_BELOW_HISTORY_COUNT
    confirm_after, cancel_after = (2, 1) if has_short_history else (1, 2)
    exceeded = within = 0
    for score in attempts[:MAX_REMEASUREMENTS]:
        if score is None:
            continue
        if baseline - score > tolerance:
            exceeded += 1
        else:
            within += 1

        if exceeded == confirm_after:
            return RemeasureDecision.CONFIRMED
        if within == cancel_after:
            return RemeasureDecision.NOT_CONFIRMED

    return RemeasureDecision.NEEDS_MORE


def needs_remeasurement(
    *,
    history: Sequence[int],
    first_score: int | None,
    attempts: Sequence[int | None],
) -> bool:
    """한 번 더 재야 하는가 — 의심이고, 아직 정하지 못했고, 시도가 남았을 때다."""
    return (
        len(attempts) < MAX_REMEASUREMENTS
        and decide_remeasurement(history=history, first_score=first_score, attempts=attempts)
        == RemeasureDecision.NEEDS_MORE
    )


def confirm_by_remeasuring(
    judgment: CategoryJudgment,
    *,
    history: Sequence[int],
    attempts: Sequence[int | None],
) -> CategoryJudgment:
    """웹 성능 판정이 의심(회귀)이면 재측정으로 확정하거나 취소한다.

    점수와 하락폭은 첫 측정 그대로 두고 판정과 확인 결과만 바꾼다. 확정과 확인 못 함은
    회귀, 취소는 평소 범위다.
    """
    counted = attempts[:MAX_REMEASUREMENTS]
    decision = decide_remeasurement(
        history=history,
        first_score=judgment.current,
        attempts=counted,
    )
    if decision == RemeasureDecision.NOT_SUSPECTED:
        return judgment

    remeasured = tuple(score for score in counted if score is not None)
    if decision == RemeasureDecision.NOT_CONFIRMED:
        return replace(
            judgment,
            status=RegressionStatus.WITHIN_USUAL_RANGE,
            confirmation=RegressionConfirmation(ConfirmationOutcome.NOT_CONFIRMED, remeasured),
        )

    outcome = (
        ConfirmationOutcome.CONFIRMED
        if decision == RemeasureDecision.CONFIRMED
        else ConfirmationOutcome.UNAVAILABLE
    )
    return replace(judgment, confirmation=RegressionConfirmation(outcome, remeasured))


def judge_categories(
    *,
    current_scores: Mapping[str, int | None],
    history_by_category: Mapping[str, Sequence[int]],
    performance_remeasurements: Sequence[int | None] | None = None,
) -> list[CategoryJudgment]:
    """판정할 수 있는 카테고리만 정해진 순서로 판정한다.

    `performance_remeasurements`는 웹 성능을 다시 잰 시도들이다(성공이면 점수, 실패면 None).
    없으면 다시 재지 않은 것으로 본다. 웹 성능의 첫 측정이 의심이면 이 값으로 확정하거나
    취소한다.
    """
    judgments: list[CategoryJudgment] = []
    for key in JUDGED_CATEGORY_KEYS:
        history = history_by_category.get(key, ())
        judgment = judge_category(key, history=history, current=current_scores.get(key))
        if judgment is None:
            continue
        if key == REMEASURED_CATEGORY_KEY:
            judgment = confirm_by_remeasuring(
                judgment,
                history=history,
                attempts=performance_remeasurements or (),
            )
        judgments.append(judgment)

    return judgments


def read_remeasured_scores(stored: object) -> list[int | None]:
    """저장된 재측정 목록(`lighthouse_results.performance_remeasurements`)을 시도별 점수로 읽는다.

    실패한 재측정과 점수로 읽을 수 없는 항목은 None이다 — 시도로는 세고 증거로는 세지 않는다.
    """
    if not isinstance(stored, list):
        return []

    return [
        stored_score(entry.get("performance_score")) if isinstance(entry, Mapping) else None
        for entry in stored
    ]


# 이력에 넣는 "비교 가능한 검사"의 상태. 직전 비교
# (run_comparisons.get_previous_comparable_check_run)와 같은 정의다.
COMPARABLE_CHECK_RUN_STATUSES: Final[tuple[str, ...]] = (
    CheckRunStatus.COMPLETED.value,
    CheckRunStatus.FAILED.value,
    CheckRunStatus.CANCELLED.value,
)

CATEGORY_SCORE_COLUMNS: Final[dict[str, InstrumentedAttribute[int | None]]] = {
    "availability": ScoreResult.availability_score,
    "functional_stability": ScoreResult.functional_stability_score,
    "web_performance": ScoreResult.web_performance_score,
    "accessibility": ScoreResult.accessibility_score,
    "seo_basic_quality": ScoreResult.seo_basic_quality_score,
}


def load_category_history(
    session: Session,
    *,
    project_id: UUID,
    check_run_id: UUID,
) -> dict[str, list[int]]:
    """이 검사보다 먼저 만들어진 검사에서 카테고리별 유효한 점수 최신 28개를 읽는다.

    유효하지 않은 값(점수가 없는 검사, Lighthouse 실패로 0점 처리된 값)은 건너뛰고
    더 과거로 거슬러 올라가 28개를 채운다. 검사 28건을 먼저 고른 뒤 그 안에서 빼는 것이
    아니다 — 그래야 긴 장애 뒤의 첫 복구 검사가 장애 전의 평소 수준과 비교된다.
    결과는 오래된 것 → 최신 순이다.
    """
    history: dict[str, list[int]] = {key: [] for key in JUDGED_CATEGORY_KEYS}
    current_check_run = session.get(CheckRun, check_run_id)
    if current_check_run is None:
        return history

    for key in JUDGED_CATEGORY_KEYS:
        score_column = CATEGORY_SCORE_COLUMNS[key]
        statement = (
            select(score_column)
            .select_from(CheckRun)
            .join(ScoreResult, ScoreResult.check_run_id == CheckRun.id)
            .where(
                CheckRun.project_id == project_id,
                CheckRun.id != check_run_id,
                CheckRun.status.in_(COMPARABLE_CHECK_RUN_STATUSES),
                CheckRun.created_at < current_check_run.created_at,
                score_column.is_not(None),
            )
        )
        if key in LIGHTHOUSE_CATEGORY_KEYS:
            statement = statement.outerjoin(
                LighthouseResult,
                LighthouseResult.check_run_id == CheckRun.id,
            ).where(LighthouseResult.is_successful.is_not(False))

        newest_first = session.scalars(
            statement.order_by(CheckRun.created_at.desc(), CheckRun.id.desc()).limit(HISTORY_WINDOW)
        )
        history[key] = [score for score in newest_first if score is not None][::-1]

    return history


def build_regression_breakdown(judgments: Sequence[CategoryJudgment]) -> dict[str, Any]:
    """`score_breakdown["regression"]`에 저장하는 형태."""
    return {
        "rule": REGRESSION_RULE,
        "categories": [build_judgment_entry(judgment) for judgment in judgments],
    }


def build_judgment_entry(judgment: CategoryJudgment) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "key": judgment.key,
        "status": judgment.status.value,
        "current": judgment.current,
        "baseline": judgment.baseline,
        "delta": judgment.delta,
        "tolerance": judgment.tolerance,
        "history_count": judgment.history_count,
    }
    if judgment.confirmation is not None:
        entry["confirmation"] = {
            "outcome": judgment.confirmation.outcome.value,
            "remeasured": list(judgment.confirmation.remeasured),
        }

    return entry


def read_regression_judgments(
    score_breakdown: Mapping[str, Any] | None,
) -> list[CategoryJudgment] | None:
    """저장된 breakdown에서 판정을 꺼낸다.

    판정이 없는 검사(이 규칙 이전에 채점된 검사 등)와 읽을 수 없는 판정은 `None`이다.
    판정은 했지만 판정한 카테고리가 없으면(프로젝트의 첫 검사) 빈 목록이다.
    """
    if not isinstance(score_breakdown, Mapping):
        return None

    regression = score_breakdown.get("regression")
    if not isinstance(regression, Mapping) or regression.get("rule") != REGRESSION_RULE:
        return None

    entries = regression.get("categories")
    if not isinstance(entries, list):
        return None

    judgments: list[CategoryJudgment] = []
    for entry in entries:
        judgment = parse_stored_judgment(entry)
        if judgment is None:
            return None
        judgments.append(judgment)

    return judgments


def parse_stored_judgment(entry: object) -> CategoryJudgment | None:
    if not isinstance(entry, Mapping):
        return None

    key = entry.get("key")
    status = entry.get("status")
    current = stored_int(entry.get("current"))
    baseline = stored_int(entry.get("baseline"))
    delta = stored_int(entry.get("delta"))
    history_count = stored_int(entry.get("history_count"))
    tolerance = entry.get("tolerance")
    if (
        not isinstance(key, str)
        or not isinstance(status, str)
        or status not in RegressionStatus
        or current is None
        or baseline is None
        or delta is None
        or history_count is None
        or isinstance(tolerance, bool)
        or not isinstance(tolerance, int | float)
    ):
        return None

    judged_status = RegressionStatus(status)
    return CategoryJudgment(
        key=key,
        status=judged_status,
        current=current,
        baseline=baseline,
        delta=delta,
        tolerance=float(tolerance),
        history_count=history_count,
        confirmation=parse_stored_confirmation(entry.get("confirmation"), status=judged_status),
    )


def parse_stored_confirmation(
    value: object,
    *,
    status: RegressionStatus,
) -> RegressionConfirmation | None:
    """저장된 재측정 확인 결과를 읽는다.

    읽을 수 없거나 판정과 어긋나면 없는 것으로 본다 — 판정은 이 필드 없이도 읽힌다.
    """
    if not isinstance(value, Mapping):
        return None

    outcome = value.get("outcome")
    stored_scores = value.get("remeasured")
    if (
        not isinstance(outcome, str)
        or outcome not in ConfirmationOutcome
        or not isinstance(stored_scores, list)
        or len(stored_scores) > MAX_REMEASUREMENTS
    ):
        return None

    remeasured: list[int] = []
    for stored in stored_scores:
        score = stored_score(stored)
        if score is None:
            return None
        remeasured.append(score)

    confirmed_outcome = ConfirmationOutcome(outcome)
    # 확정도 취소도 다시 잰 값이 있어야 나온다. 값이 없어도 되는 것은 "확인 못 함"뿐이다.
    if confirmed_outcome != ConfirmationOutcome.UNAVAILABLE and not remeasured:
        return None

    expected_status = (
        RegressionStatus.WITHIN_USUAL_RANGE
        if confirmed_outcome == ConfirmationOutcome.NOT_CONFIRMED
        else RegressionStatus.REGRESSED
    )
    if status != expected_status:
        return None

    return RegressionConfirmation(confirmed_outcome, tuple(remeasured))


def stored_int(value: object) -> int | None:
    """JSON에서 읽은 값이 정수일 때만 돌려준다(bool은 정수로 치지 않는다)."""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def stored_score(value: object) -> int | None:
    """JSON에서 읽은 값이 0~100의 정수 점수일 때만 돌려준다."""
    score = stored_int(value)
    return score if score is not None and 0 <= score <= 100 else None


def format_tolerance(tolerance: float) -> str:
    """허용폭을 소수 첫째 자리까지 버림해 보여 준다.

    하락폭은 정수라 버림한 값과 비교해도 판정이 뒤집히지 않는다. 반올림하면
    "5점 하락, 허용 ±5점"처럼 판정과 모순돼 보이는 경우가 생긴다.
    """
    tenths = round(tolerance * 100) // 10
    whole, fraction = divmod(tenths, 10)
    return str(whole) if fraction == 0 else f"{whole}.{fraction}"


def describe_judgment(judgment: CategoryJudgment) -> str:
    """판정 하나를 사람이 읽는 문장으로 쓴다.

    재측정으로 확인한 판정이면 재측정 값을 전부 적고, 어느 값이 평소 범위 안이었고
    밖이었는지 말한다.
    """
    label = CATEGORY_LABELS_KO.get(judgment.key, judgment.key)
    tolerance = format_tolerance(judgment.tolerance)
    confirmation = judgment.confirmation
    if judgment.status == RegressionStatus.WITHIN_USUAL_RANGE:
        if confirmation is not None:
            return describe_cancelled_suspicion(
                judgment,
                confirmation.remeasured,
                label=label,
                tolerance=tolerance,
            )
        return (
            f"{label} 점수가 평소 수준({judgment.baseline}점)의 "
            f"평소 흔들림(±{tolerance}점) 안에 있습니다."
        )

    direction = "낮습니다" if judgment.status == RegressionStatus.REGRESSED else "높습니다"
    outside_usual_range = (
        f"{label} 점수가 평소 수준({judgment.baseline}점)보다 {abs(judgment.delta)}점 "
        f"{direction} — 평소 흔들림(±{tolerance}점) 밖"
    )
    if confirmation is None or judgment.status != RegressionStatus.REGRESSED:
        return f"{outside_usual_range}입니다."

    remeasured = confirmation.remeasured
    still_outside = [score for score in remeasured if is_below_usual_range(judgment, score)]
    if confirmation.outcome == ConfirmationOutcome.CONFIRMED:
        if len(still_outside) < len(remeasured):
            also_outside = f"{describe_remeasured(remeasured)} 중 {list_scores(still_outside)}도"
        elif len(remeasured) == 1:
            also_outside = f"{describe_remeasured(remeasured)}도"
        else:
            also_outside = f"{describe_remeasured(remeasured)}도 모두"
        return f"{outside_usual_range}이고, 바로 다시 잰 {also_outside} 밖이었습니다."

    if not remeasured:
        return f"{outside_usual_range}입니다. 다시 재서 확인하지는 못했습니다."

    seen = (
        f"{describe_remeasured(remeasured)}도 밖이었지만"
        if len(still_outside) == len(remeasured)
        else f"{describe_remeasured(remeasured)}은 평소 범위 안이었지만"
    )
    return (
        f"{outside_usual_range}입니다. 바로 다시 잰 {seen}, 한 번 더 재지 못해 확인하지 못했습니다."
    )


def describe_cancelled_suspicion(
    judgment: CategoryJudgment,
    remeasured: Sequence[int],
    *,
    label: str,
    tolerance: str,
) -> str:
    """첫 측정은 벗어났지만 재측정으로 회귀가 아니라고 본 판정의 문장."""
    within = [score for score in remeasured if not is_below_usual_range(judgment, score)]
    if len(within) < len(remeasured):
        back_in_range = f"{describe_remeasured(remeasured)} 중 {list_scores(within)}이"
    elif len(remeasured) == 1:
        back_in_range = f"{describe_remeasured(remeasured)}이"
    else:
        back_in_range = f"{describe_remeasured(remeasured)}이 모두"

    sentence = (
        f"{label}의 첫 측정({judgment.current}점)은 평소 수준({judgment.baseline}점)보다 "
        f"{judgment.drop}점 낮았지만, 바로 다시 잰 {back_in_range} "
        f"평소 흔들림(±{tolerance}점) 안이라 회귀로 보지 않습니다."
    )
    if judgment.history_count < ALL_MUST_EXCEED_BELOW_HISTORY_COUNT:
        sentence += (
            f" 검사 이력이 {ALL_MUST_EXCEED_BELOW_HISTORY_COUNT}회가 되기 전에는 "
            "세 번 모두 벗어나야 회귀로 봅니다."
        )

    return sentence


def is_below_usual_range(judgment: CategoryJudgment, score: int) -> bool:
    """재측정 값이 이 판정의 평소 범위 아래인가.

    점수가 정수라 저장하려고 버림한 허용폭으로 봐도 정확한 허용폭으로 본 것과 같다.
    """
    return judgment.baseline - score > judgment.tolerance


def list_scores(scores: Sequence[int]) -> str:
    return ", ".join(f"{score}점" for score in scores)


def describe_remeasured(scores: Sequence[int]) -> str:
    """재측정 값을 "값(86점)" 또는 "두 번(92점, 88점)"으로 쓴다."""
    return f"값({list_scores(scores)})" if len(scores) == 1 else f"두 번({list_scores(scores)})"
