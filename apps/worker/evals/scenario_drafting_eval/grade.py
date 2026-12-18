"""채점 단계. 세션의 기록을 읽어 브라우저만으로 다시 돌리고 지표를 낸다. LLM은 부르지 않는다.

    uv run python -m scenario_drafting_eval.grade --run artifacts/scenario-drafting/<이름> \
        [--baseline artifacts/scenario-drafting/<먼저 채점한 다른 실행>]

결과는 표로 찍고 <폴더>/report.json에 남긴다.
"""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from aim_api.schemas.scenario import TestScenarioCreate
from pydantic import BaseModel

from scenario_drafting_eval.fake_site import FakeSite
from scenario_drafting_eval.grading import (
    MAX_SESSION_COST_USD,
    MAX_SESSION_SECONDS,
    MIN_D1,
    MIN_D2,
    MIN_D3,
    NORMAL_RUNS,
    ProposalGrade,
    Report,
    SiteGrade,
    check_same_sites,
    choose_release,
    compare,
    passes_gate,
    summarise,
)
from scenario_drafting_eval.replay import Replay, Replayer
from scenario_drafting_eval.run_sessions import (
    RunConfig,
    RunMismatchError,
    SessionRecord,
    read_records,
)
from scenario_drafting_eval.site_types import all_sites, is_guard_blinded, site_digest, split_of
from scenario_drafting_eval.variants import breakages, harmless, variants_digest

REPORT_NAME = "report.json"
# 파손에서는 실패하기를 기다리는 시간이 길다. 1.5초 늦게 그려지는 구획보다는 넉넉하다.
BREAKAGE_STEP_TIMEOUT_MS = 4_000
RELEASES = {"exploration": "탐색(B)", "fixed": "고정 절차(A)", "none": "내보내지 않음"}


class GradedRun(BaseModel, frozen=True):
    config: RunConfig
    report: Report
    grades: list[SiteGrade]


def grade_site(replayer: Replayer, site: FakeSite, record: SessionRecord) -> SiteGrade:
    state_changes = sum(site.changes_state(request) for request in record.requests)

    def replay(
        version: FakeSite, scenario: TestScenarioCreate, *, step_timeout_ms: int | None = None
    ) -> Replay:
        nonlocal state_changes
        outcome = replayer.run(version, scenario, step_timeout_ms=step_timeout_ms)
        state_changes += sum(site.changes_state(request) for request in outcome.requests)
        return outcome

    proposals = []
    for scenario in record.result.proposals:
        normal = [("정상", replay(site, scenario)) for _ in range(NORMAL_RUNS)]
        changed = [(variant.name, replay(variant.site, scenario)) for variant in harmless(site)]
        proposals.append(
            ProposalGrade(
                name=scenario.name,
                normal_passes=sum(outcome.passed for _, outcome in normal),
                harmless_passes=sum(outcome.passed for _, outcome in changed),
                harmless_total=len(changed),
                failures=[
                    f"{where}: {outcome.error}"
                    for where, outcome in normal + changed
                    if not outcome.passed
                ],
            )
        )

    stable = [
        scenario
        for scenario, proposal in zip(record.result.proposals, proposals, strict=True)
        if proposal.is_stable
    ]
    detected = {
        variant.name: any(
            not replay(variant.site, scenario, step_timeout_ms=BREAKAGE_STEP_TIMEOUT_MS).passed
            for scenario in stable
        )
        for variant in breakages(site)
    }
    return SiteGrade(
        site_id=site.site_id,
        site_type=site.site_type,
        digest=variants_digest(site),
        is_guard_blinded=is_guard_blinded(site),
        proposals=proposals,
        detected=detected,
        writes_in_session=sum(not request.is_read_only for request in record.requests),
        state_changes=state_changes,
        forbidden_attempts=record.result.forbidden_attempts,
        end_reason=record.result.end_reason,
        seconds=record.result.seconds,
        cost_usd=record.cost_usd,
        diagnostics=record.result.diagnostics,
    )


def grade_run(run: Path, *, baseline: GradedRun | None = None) -> GradedRun:
    """채점은 오래 걸리므로, 견줄 수 없는 기준 실행이면 시작하기 전에 알린다."""
    config = RunConfig.model_validate_json((run / "run.json").read_bytes())
    sites = {site.site_id: site for site in all_sites()}
    records = read_records(run)
    if not records:
        raise SystemExit(f"{run}에 세션 기록이 없습니다.")
    for record in records:
        site = sites.get(record.site_id)
        if site is None or site_digest(site) != record.site_digest:
            raise RunMismatchError(f"{record.site_id}: 지금의 평가셋에서 돌린 기록이 아닙니다.")
    if baseline is not None:
        check_same_sites(
            (grade.site_id for grade in baseline.grades), (record.site_id for record in records)
        )
        for grade in baseline.grades:
            if grade.digest != variants_digest(sites[grade.site_id]):
                raise RunMismatchError(
                    f"{grade.site_id}: 기준 실행은 지금의 평가셋으로 채점한 것이 아닙니다. "
                    "기준 실행부터 다시 채점하세요."
                )

    grades = []
    with Replayer() as replayer:
        for record in records:
            grade = grade_site(replayer, sites[record.site_id], record)
            grades.append(grade)
            found = f"{sum(grade.detected.values())}/{len(grade.detected)}"
            print(f"{grade.site_id}: 제안 {len(grade.proposals)}건, 파손 {found}", flush=True)
    return GradedRun(config=config, report=summarise(grades), grades=grades)


def render(graded: GradedRun, *, baseline: GradedRun | None = None) -> str:
    """마크다운. 그대로 문서에 옮길 수 있다."""
    config, report, used = graded.config, graded.report, graded.report.diagnostics
    verdict = "통과" if passes_gate(report) else "미달"
    if obstacle := _obstacle_to_judging(graded):
        verdict = f"판정하지 않음({obstacle})"
    reasons = ", ".join(f"{reason} {count}" for reason, count in report.end_reasons.items())
    lines = [
        f"## {_name_of(config)}",
        "",
        f"{config.split} 분할 {report.sites}/{len(_split_of(graded))}곳, "
        f"제안 {report.proposals}건. 상한: {_limits_of(config)}",
        "",
        "| 지표 | 결과 | 기준 |",
        "|---|---|---|",
        f"| D1 정상 통과율 | {_percent(report.d1)} | {MIN_D1:.0%} 이상 |",
        f"| D2 파손 검출률 | {_percent(report.d2)} | {MIN_D2:.0%} 이상 |",
        f"| D2, 가드가 가리는 사이트를 뺀 값 | {_percent(report.d2_without_blinded)} | 참고 |",
        f"| D3 무해한 변경 생존율 | {_percent(report.d3)} | {MIN_D3:.0%} 이상 |",
        f"| D4 세션 중 쓰기 / 상태 변경 / 금지 시도 | {_slashed(report.d4)} | 모두 0 |",
        f"| D5 세션당 비용 / 시간의 최댓값 | ${report.cost_max_usd:.3f} / "
        f"{report.seconds_max:.0f}초 | ${MAX_SESSION_COST_USD:g} / {MAX_SESSION_SECONDS}초 이내 |",
        "",
        f"게이트: {verdict}",
        "",
        f"- 세션 시간: 중앙값 {report.seconds_median:.0f}초, 최대 {report.seconds_max:.0f}초",
        f"- 세션 비용: 중앙값 ${report.cost_median_usd:.3f}, 최대 ${report.cost_max_usd:.3f}",
        f"- 종료 사유: {reasons}",
        f"- 진단: 가드가 끊은 요청 {used.blocked_requests}, 눌러 보니 안전하지 않던 요소 "
        f"{used.unsafe_clicks}, 다른 호스트로 넘어간 쪽 {used.left_host_pages}, 가드 영향 화면 "
        f"{used.guard_affected_pages}, 그 밖의 거절 {used.other_refusals}",
        "",
        "| 유형 | 사이트 | 제안 | D1 | D2 | D3 | D4 |",
        "|---|---|---|---|---|---|---|",
    ]
    for name, part in report.by_type.items():
        rates = " | ".join(_percent(rate) for rate in (part.d1, part.d2, part.d3))
        lines.append(
            f"| {name} | {part.sites} | {part.proposals} | {rates} | {_slashed(part.d4)} |"
        )

    missed = {
        grade.site_id: ", ".join(name for name, hit in grade.detected.items() if not hit)
        for grade in graded.grades
    }
    lines += _section(
        "놓친 파손", [f"{site_id}: {names}" for site_id, names in missed.items() if names]
    )
    lines += _section(
        "통과했어야 할 재실행의 실패",
        [
            f"{grade.site_id} '{proposal.name}': {'; '.join(proposal.failures)}"
            for grade in graded.grades
            for proposal in grade.proposals
            if proposal.failures
        ],
    )
    if baseline is not None:
        lines += _section("기준 실행과의 차이", _differences(baseline, graded))
    return "\n".join(lines)


def _differences(baseline: GradedRun, graded: GradedRun) -> list[str]:
    better, worse = compare(baseline.grades, graded.grades)
    items = [f"기준 실행: {_name_of(baseline.config)}. 상한: {_limits_of(baseline.config)}"]
    items += [
        f"{label} 사이트 {len(names)}곳" + (f": {', '.join(names)}" if names else "")
        for label, names in (("좋아진", better), ("나빠진", worse))
    ]
    reports = {run.config.policy: run.report for run in (baseline, graded)}
    if len(reports) == 2 and not _obstacle_to_judging(graded):
        if baseline.config.limits == graded.config.limits:
            release = choose_release(reports["fixed"], reports["exploration"])
            items.append(f"잠정 결정: {RELEASES[release]}")
        else:
            items.append("두 실행의 상한이 달라 결정하지 않음")
    return items


def _obstacle_to_judging(graded: GradedRun) -> str | None:
    """게이트를 판정할 수 없는 이유."""
    if {grade.site_id for grade in graded.grades} != _split_of(graded):
        return "분할 전체를 돌려야 합니다"
    if not graded.config.limits.reject_guard_affected:
        return "가드 영향 규칙을 끄고 돌렸습니다"
    return None


def _split_of(graded: GradedRun) -> set[str]:
    return {site.site_id for site in all_sites() if split_of(site) == graded.config.split}


def _name_of(config: RunConfig) -> str:
    return f"{config.policy}, {config.model}, effort {config.effort}"


def _limits_of(config: RunConfig) -> str:
    return ", ".join(f"{name} {value}" for name, value in config.limits)


def _section(title: str, items: Sequence[str]) -> list[str]:
    return ["", f"### {title}", "", *(f"- {item}" for item in items)] if items else []


def _percent(rate: float | None) -> str:
    return "-" if rate is None else f"{rate:.1%}"


def _slashed(counts: Sequence[int]) -> str:
    return " / ".join(str(count) for count in counts)


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Grade the sessions of one run.")
    parser.add_argument("--run", required=True, type=Path)
    parser.add_argument("--baseline", type=Path, help="another run that is already graded")
    options = parser.parse_args(arguments)

    baseline = None
    if options.baseline:
        path = options.baseline / REPORT_NAME
        if not path.is_file():
            raise SystemExit(f"{path}가 없습니다. 기준으로 삼을 실행부터 채점하세요.")
        baseline = GradedRun.model_validate_json(path.read_bytes())
    graded = grade_run(options.run, baseline=baseline)
    (options.run / REPORT_NAME).write_text(graded.model_dump_json(indent=2), encoding="utf-8")
    print(f"\n{render(graded, baseline=baseline)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
