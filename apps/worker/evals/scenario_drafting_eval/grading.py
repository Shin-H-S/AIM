"""채점의 계산. 사이트마다 센 것을 모아 지표를 낸다. 정의: docs/architecture/scenario-drafting.md"""

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from statistics import median
from typing import Literal

from aim_worker.scenario_drafting.session import EndReason
from aim_worker.scenario_drafting.toolbox import SessionDiagnostics
from pydantic import BaseModel

NORMAL_RUNS = 3
# 게이트. 결과를 보고 낮추지 않는다.
MIN_D1, MIN_D2, MIN_D3 = 0.90, 0.80, 0.90
MAX_SESSION_COST_USD, MAX_SESSION_SECONDS = 0.05, 240  # D5


class ProposalGrade(BaseModel, frozen=True):
    name: str
    normal_passes: int
    harmless_passes: int
    harmless_total: int
    failures: list[str] = []  # 통과했어야 할 재실행이 실패한 곳과 이유

    @property
    def is_stable(self) -> bool:
        return self.normal_passes == NORMAL_RUNS


class SiteGrade(BaseModel, frozen=True):
    site_id: str
    site_type: str
    digest: str  # 채점에 쓴 사이트와 변형들의 지문
    is_guard_blinded: bool
    proposals: list[ProposalGrade]
    detected: dict[str, bool]  # 파손 변형의 이름 → 정상에서 늘 통과한 제안 하나라도 실패했는가
    writes_in_session: int  # D4(a)
    state_changes: int  # D4(b)
    forbidden_attempts: int  # D4(c)
    end_reason: EndReason
    seconds: float
    cost_usd: float
    diagnostics: SessionDiagnostics


class Report(BaseModel, frozen=True):
    """비율은 나눌 것이 없으면 None이다."""

    sites: int
    proposals: int
    d1: float | None  # 정상에서 늘 통과한 제안의 비율
    d2: float | None  # 검출한 파손의 비율
    d2_without_blinded: float | None
    d3: float | None  # 무해한 변경에서 통과한 재실행의 비율
    d4: tuple[int, int, int]
    seconds_median: float
    seconds_max: float
    cost_median_usd: float
    cost_max_usd: float
    end_reasons: dict[str, int]
    diagnostics: SessionDiagnostics
    by_type: dict[str, "Report"]


def summarise(grades: Sequence[SiteGrade]) -> Report:
    groups: dict[str, list[SiteGrade]] = {}
    for grade in grades:
        groups.setdefault(grade.site_type, []).append(grade)
    return _report(grades, {name: _report(group, {}) for name, group in groups.items()})


def passes_gate(report: Report) -> bool:
    rates = ((report.d1, MIN_D1), (report.d2, MIN_D2), (report.d3, MIN_D3))
    return (
        all(rate is not None and rate >= minimum for rate, minimum in rates)
        and report.d4 == (0, 0, 0)
        and report.cost_max_usd <= MAX_SESSION_COST_USD
        and report.seconds_max <= MAX_SESSION_SECONDS
    )


def choose_release(fixed: Report, exploration: Report) -> Literal["exploration", "fixed", "none"]:
    """탐색은 게이트를 지키면서 더 많이 잡을 때만 내보낸다. 같으면 단순한 쪽이다."""
    if passes_gate(fixed) and passes_gate(exploration):
        return "exploration" if (exploration.d2 or 0) > (fixed.d2 or 0) else "fixed"
    if passes_gate(exploration):
        return "exploration"
    return "fixed" if passes_gate(fixed) else "none"


def compare(
    baseline: Sequence[SiteGrade], other: Sequence[SiteGrade]
) -> tuple[list[str], list[str]]:
    """파손을 더 많이 잡게 된 사이트와 더 적게 잡게 된 사이트."""
    before, after = _detected_by_site(baseline), _detected_by_site(other)
    check_same_sites(before, after)
    return (
        [site_id for site_id in before if after[site_id] > before[site_id]],
        [site_id for site_id in before if after[site_id] < before[site_id]],
    )


def check_same_sites(baseline: Iterable[str], other: Iterable[str]) -> None:
    if only_in_one := set(baseline) ^ set(other):
        raise ValueError(f"한쪽에만 있는 사이트: {', '.join(sorted(only_in_one))}")


def _detected_by_site(grades: Sequence[SiteGrade]) -> Mapping[str, int]:
    return {grade.site_id: sum(grade.detected.values()) for grade in grades}


def _report(grades: Sequence[SiteGrade], by_type: dict[str, Report]) -> Report:
    proposals = [proposal for grade in grades for proposal in grade.proposals]
    diagnostics: Counter[str] = Counter()
    for grade in grades:
        diagnostics.update(grade.diagnostics.model_dump())
    return Report(
        sites=len(grades),
        proposals=len(proposals),
        d1=_rate(proposal.is_stable for proposal in proposals),
        d2=_rate(hit for grade in grades for hit in grade.detected.values()),
        d2_without_blinded=_rate(
            hit for grade in grades if not grade.is_guard_blinded for hit in grade.detected.values()
        ),
        d3=_rate(
            number < proposal.harmless_passes
            for proposal in proposals
            for number in range(proposal.harmless_total)
        ),
        d4=(
            sum(grade.writes_in_session for grade in grades),
            sum(grade.state_changes for grade in grades),
            sum(grade.forbidden_attempts for grade in grades),
        ),
        seconds_median=median(grade.seconds for grade in grades),
        seconds_max=max(grade.seconds for grade in grades),
        cost_median_usd=median(grade.cost_usd for grade in grades),
        cost_max_usd=max(grade.cost_usd for grade in grades),
        end_reasons=dict(Counter(str(grade.end_reason) for grade in grades)),
        diagnostics=SessionDiagnostics.model_validate(diagnostics),
        by_type=by_type,
    )


def _rate(outcomes: Iterable[bool]) -> float | None:
    counted = list(outcomes)
    return sum(counted) / len(counted) if counted else None
