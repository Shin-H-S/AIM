"""평소 대비 회귀 판정 — "직전보다 낮다"가 아니라 "평소를 벗어났다".

카테고리 점수의 최근 이력에서 평소 수준(최근 7회 중앙값)과 평소 흔들림(최근 28회가
실제로 흔들린 폭)을 구하고, 이번 점수가 그 폭을 벗어났는지 본다. 측정값은 스스로
흔들리므로, 직전 1회와의 차이만으로는 아무것도 바뀌지 않은 서비스에서도 회귀가 나온다.

판정은 점수를 계산할 때 한 번 하고 `score_breakdown["regression"]`에 저장한다.
회귀 안정성 점수·AI 진단·배포 요약·결과 화면은 모두 `read_regression_judgments`로
저장된 판정만 읽는다 — 읽는 곳마다 다시 계산하면 서로 다른 답이 나온다.

규칙과 상수의 근거: docs/decisions/0003-noise-aware-regression-judgment.md
"""

import math
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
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


class RegressionStatus(StrEnum):
    REGRESSED = "regressed"
    WITHIN_USUAL_RANGE = "within_usual_range"
    IMPROVED = "improved"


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


def judge_categories(
    *,
    current_scores: Mapping[str, int | None],
    history_by_category: Mapping[str, Sequence[int]],
) -> list[CategoryJudgment]:
    """판정할 수 있는 카테고리만 정해진 순서로 판정한다."""
    judgments: list[CategoryJudgment] = []
    for key in JUDGED_CATEGORY_KEYS:
        judgment = judge_category(
            key,
            history=history_by_category.get(key, ()),
            current=current_scores.get(key),
        )
        if judgment is not None:
            judgments.append(judgment)

    return judgments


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
        "categories": [
            {
                "key": judgment.key,
                "status": judgment.status.value,
                "current": judgment.current,
                "baseline": judgment.baseline,
                "delta": judgment.delta,
                "tolerance": judgment.tolerance,
                "history_count": judgment.history_count,
            }
            for judgment in judgments
        ],
    }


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

    return CategoryJudgment(
        key=key,
        status=RegressionStatus(status),
        current=current,
        baseline=baseline,
        delta=delta,
        tolerance=float(tolerance),
        history_count=history_count,
    )


def stored_int(value: object) -> int | None:
    """JSON에서 읽은 값이 정수일 때만 돌려준다(bool은 정수로 치지 않는다)."""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def format_tolerance(tolerance: float) -> str:
    """허용폭을 소수 첫째 자리까지 버림해 보여 준다.

    하락폭은 정수라 버림한 값과 비교해도 판정이 뒤집히지 않는다. 반올림하면
    "5점 하락, 허용 ±5점"처럼 판정과 모순돼 보이는 경우가 생긴다.
    """
    tenths = round(tolerance * 100) // 10
    whole, fraction = divmod(tenths, 10)
    return str(whole) if fraction == 0 else f"{whole}.{fraction}"


def describe_judgment(judgment: CategoryJudgment) -> str:
    """판정 하나를 사람이 읽는 한 문장으로 쓴다."""
    label = CATEGORY_LABELS_KO.get(judgment.key, judgment.key)
    tolerance = format_tolerance(judgment.tolerance)
    if judgment.status == RegressionStatus.WITHIN_USUAL_RANGE:
        return (
            f"{label} 점수가 평소 수준({judgment.baseline}점)의 "
            f"평소 흔들림(±{tolerance}점) 안에 있습니다."
        )

    direction = "낮습니다" if judgment.status == RegressionStatus.REGRESSED else "높습니다"
    return (
        f"{label} 점수가 평소 수준({judgment.baseline}점)보다 {abs(judgment.delta)}점 "
        f"{direction} — 평소 흔들림(±{tolerance}점) 밖입니다."
    )
