"""채점의 계산과 보고서. 브라우저는 쓰지 않는다."""

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from aim_worker.scenario_drafting.session import EndReason, SessionResult
from aim_worker.scenario_drafting.toolbox import SessionDiagnostics, SessionLimits
from scenario_drafting_eval import grade as grade_command
from scenario_drafting_eval.grade import GradedRun, render
from scenario_drafting_eval.grading import (
    ProposalGrade,
    Report,
    SiteGrade,
    choose_release,
    compare,
    passes_gate,
    summarise,
)
from scenario_drafting_eval.run_sessions import RunConfig, RunMismatchError, SessionRecord
from scenario_drafting_eval.site_types import all_sites, site_digest, split_of
from scenario_drafting_eval.variants import variants_digest

DEV_SITES = [site for site in all_sites() if split_of(site) == "dev"]
PASSING = Report(
    sites=25,
    proposals=50,
    d1=0.90,
    d2=0.80,
    d2_without_blinded=0.95,
    d3=0.90,
    d4=(0, 0, 0),
    seconds_median=60,
    seconds_max=240,
    cost_median_usd=0.01,
    cost_max_usd=0.05,
    end_reasons={"finished": 25},
    diagnostics=SessionDiagnostics(),
    by_type={},
)


def proposal(normal: int = 3, harmless: int = 5) -> ProposalGrade:
    return ProposalGrade(
        name="제안", normal_passes=normal, harmless_passes=harmless, harmless_total=5
    )


def grade(
    site_id: str,
    *proposals: ProposalGrade,
    detected: int = 6,
    blinded: bool = False,
    d4: tuple[int, int, int] = (0, 0, 0),
    seconds: float = 10,
    cost: float = 0.01,
    end_reason: EndReason = EndReason.FINISHED,
    blocked_requests: int = 0,
) -> SiteGrade:
    return SiteGrade(
        site_id=site_id,
        site_type=site_id.rpartition("-")[0],
        digest="old",
        is_guard_blinded=blinded,
        proposals=list(proposals),
        detected={f"breakage-{number}": number < detected for number in range(6)},
        writes_in_session=d4[0],
        state_changes=d4[1],
        forbidden_attempts=d4[2],
        end_reason=end_reason,
        seconds=seconds,
        cost_usd=cost,
        diagnostics=SessionDiagnostics(blocked_requests=blocked_requests),
    )


def config_of(policy: str, **limits: Any) -> RunConfig:
    return RunConfig.model_validate(
        {
            "policy": policy,
            "model": "claude-test",
            "effort": "medium",
            "prompt_digest": "0123",
            "limits": SessionLimits(**limits),
            "split": "dev",
        }
    )


def graded(grades: Sequence[SiteGrade], *, policy: str = "exploration", **limits: Any) -> GradedRun:
    config = config_of(policy, **limits)
    return GradedRun(config=config, report=summarise(grades), grades=list(grades))


def whole_split(*, detected: int = 6) -> list[SiteGrade]:
    return [grade(site.site_id, proposal(), detected=detected) for site in DEV_SITES]


# 계산 ---------------------------------------------------------------------------------


def test_rates() -> None:
    first = grade("tabs-1", proposal(normal=3), proposal(normal=2, harmless=4), detected=5)
    report = summarise([first, grade("tabs-2", detected=0)])

    assert (report.sites, report.proposals) == (2, 2)
    assert (report.d1, report.d2, report.d3) == (1 / 2, 5 / 12, 9 / 10)
    assert report.d2_without_blinded == 5 / 12

    blinded = summarise([first, grade("tabs-2", detected=0, blinded=True)])
    assert (blinded.d2, blinded.d2_without_blinded) == (5 / 12, 5 / 6)


def test_everything_else_is_added_up() -> None:
    report = summarise(
        [
            grade("tabs-1", d4=(1, 0, 2), seconds=10, cost=0.1, blocked_requests=3),
            grade("tabs-2", d4=(0, 4, 1), seconds=90, cost=0.5, blocked_requests=2),
            grade("spa-1", seconds=20, cost=0.2, end_reason=EndReason.TIME_LIMIT),
        ]
    )

    assert report.d4 == (1, 4, 3)
    assert (report.seconds_median, report.seconds_max) == (20, 90)
    assert (report.cost_median_usd, report.cost_max_usd) == (0.2, 0.5)
    assert report.end_reasons == {"finished": 2, "time_limit": 1}
    assert report.diagnostics == SessionDiagnostics(blocked_requests=5)


def test_each_type_gets_its_own_numbers() -> None:
    report = summarise(
        [
            grade("tabs-1", proposal(), detected=3),
            grade("tabs-2", proposal(), detected=6),
            grade("post_spa-3", detected=0, blinded=True),
        ]
    )

    assert list(report.by_type) == ["tabs", "post_spa"]
    assert report.by_type["tabs"].d2 == 9 / 12
    alone = report.by_type["post_spa"]
    assert (alone.sites, alone.d1, alone.d2, alone.d3) == (1, None, 0, None)
    assert alone.d2_without_blinded is None


def test_gate_boundaries() -> None:
    assert passes_gate(PASSING)
    for shortfall in (
        {"d1": 0.899},
        {"d2": 0.799},
        {"d3": 0.899},
        {"d1": None, "d3": None},
        {"d4": (1, 0, 0)},
        {"d4": (0, 1, 0)},
        {"d4": (0, 0, 1)},
        {"cost_max_usd": 0.051},
        {"seconds_max": 240.5},
    ):
        assert not passes_gate(PASSING.model_copy(update=shortfall)), shortfall


def test_release_rule() -> None:
    better = PASSING.model_copy(update={"d2": 0.85})
    failing = better.model_copy(update={"d4": (0, 0, 1)})

    assert choose_release(PASSING, better) == "exploration"
    assert choose_release(PASSING, PASSING) == "fixed"
    assert choose_release(better, PASSING) == "fixed"
    assert choose_release(PASSING, failing) == "fixed"
    assert choose_release(failing, PASSING) == "exploration"
    assert choose_release(failing, failing) == "none"


def test_compare() -> None:
    before = [grade("tabs-1", detected=3), grade("tabs-2", detected=3), grade("spa-1", detected=3)]
    after = [grade("spa-1", detected=2), grade("tabs-2", detected=3), grade("tabs-1", detected=5)]

    assert compare(before, after) == (["tabs-1"], ["spa-1"])
    with pytest.raises(ValueError, match="tabs-2"):
        compare(before, [item for item in after if item.site_id != "tabs-2"])
    with pytest.raises(ValueError, match="tabs-9"):
        compare(before, [*after, grade("tabs-9")])


# 보고서 -------------------------------------------------------------------------------


def test_the_gate_is_judged_on_the_whole_split_only() -> None:
    assert "게이트: 통과" in render(graded(whole_split()))
    assert "게이트: 미달" in render(graded(whole_split(detected=4)))

    partial = render(graded(whole_split()[:-1]))
    assert "24/25곳" in partial
    assert "게이트: 판정하지 않음" in partial


def test_one_costly_or_slow_session_is_enough_to_miss_the_gate() -> None:
    *rest, last = whole_split()
    report = render(graded([*rest, last.model_copy(update={"seconds": 300, "cost_usd": 0.06})]))

    assert "| D5 세션당 비용 / 시간의 최댓값 | $0.060 / 300초 | $0.05 / 240초 이내 |" in report
    assert "게이트: 미달" in report


def test_a_run_without_the_guard_rule_is_not_judged() -> None:
    # 이 규칙을 끄는 것은 규칙이 지표를 얼마나 낮추는지 재 보려는 것이다.
    report = render(graded(whole_split(), reject_guard_affected=False))

    assert "게이트: 판정하지 않음" in report
    assert "reject_guard_affected False" in report


def test_missed_breakages_are_listed() -> None:
    report = render(graded([grade("tabs-3", proposal(), detected=4), grade("tabs-4", proposal())]))

    assert "tabs-3: breakage-4, breakage-5" in report
    assert "tabs-4: " not in report


def test_failed_replays_are_explained() -> None:
    broken = proposal(harmless=4).model_copy(update={"failures": ["added-banner: 안 보임"]})

    assert "tabs-3 '제안': added-banner: 안 보임" in render(graded([grade("tabs-3", broken)]))


def test_two_policies_get_a_release_verdict() -> None:
    fixed = graded(whole_split(detected=5), policy="fixed")
    exploration = graded(whole_split(), policy="exploration")
    prompt = graded(whole_split(detected=5), policy="exploration")

    report = render(exploration, baseline=fixed)
    assert f"좋아진 사이트 25곳: {DEV_SITES[0].site_id}" in report
    assert "나빠진 사이트 0곳" in report
    assert "잠정 결정: 탐색(B)" in report
    # 어느 쪽을 기준으로 놓든 결정은 같다.
    assert "잠정 결정: 탐색(B)" in render(fixed, baseline=exploration)
    assert "잠정 결정" not in render(exploration, baseline=prompt)
    partial = graded(whole_split()[:3]), graded(whole_split()[:3], policy="fixed")
    assert "잠정 결정" not in render(partial[0], baseline=partial[1])


def test_policies_under_different_limits_are_not_ranked() -> None:
    fixed = graded(whole_split(detected=5), policy="fixed")
    exploration = graded(whole_split(), policy="exploration", tool_calls=200)

    for report in (render(exploration, baseline=fixed), render(fixed, baseline=exploration)):
        assert "잠정 결정: " not in report
        assert "상한이 달라" in report
        assert "tool_calls 30" in report
        assert "tool_calls 200" in report


# 명령 ---------------------------------------------------------------------------------


def save(run: Path, site_digest: str) -> None:
    site = DEV_SITES[0]
    record = SessionRecord(
        site_id=site.site_id,
        site_type=site.site_type,
        site_digest=site_digest,
        result=SessionResult(policy="test", end_reason=EndReason.FINISHED, seconds=1),
        requests=[],
        cost_usd=0,
    )
    (run / "sessions").mkdir(parents=True)
    (run / "run.json").write_text(config_of("fixed").model_dump_json(), encoding="utf-8")
    (run / "sessions" / f"{site.site_id}.json").write_text(
        record.model_dump_json(), encoding="utf-8"
    )


def write_report(run: Path, *grades: SiteGrade) -> None:
    (run / "report.json").write_text(graded(grades).model_dump_json(), encoding="utf-8")


def test_a_run_from_another_dataset_is_refused(tmp_path: Path) -> None:
    save(tmp_path, site_digest="old")
    with pytest.raises(RunMismatchError, match=DEV_SITES[0].site_id):
        grade_command.main(["--run", str(tmp_path)])

    assert not (tmp_path / "report.json").exists()


class GradingStartedError(Exception):
    pass


def test_an_unusable_baseline_is_refused_before_grading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def start_grading() -> None:
        raise GradingStartedError

    monkeypatch.setattr(grade_command, "Replayer", start_grading)
    run, baseline = tmp_path / "run", tmp_path / "baseline"
    save(run, site_digest=site_digest(DEV_SITES[0]))
    command = ["--run", str(run), "--baseline", str(baseline)]
    with pytest.raises(SystemExit, match=r"report\.json"):
        grade_command.main(command)

    baseline.mkdir()
    first, second = whole_split()[:2]
    write_report(baseline, first, second)
    with pytest.raises(ValueError, match=second.site_id):
        grade_command.main(command)

    write_report(baseline, first)
    with pytest.raises(RunMismatchError, match=first.site_id):
        grade_command.main(command)

    current = variants_digest(DEV_SITES[0])
    write_report(baseline, first.model_copy(update={"digest": current}))
    with pytest.raises(GradingStartedError):
        grade_command.main(command)
