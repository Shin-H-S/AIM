"""세션에서 채점까지 실제 브라우저로 잇는다. 정책은 대본이고 LLM은 없다."""

from pathlib import Path

import pytest
from aim_api.schemas.scenario import TestScenarioCreate
from aim_worker.scenario_drafting.session import EndReason, SessionResult
from aim_worker.scenario_drafting.toolbox import SessionLimits, ToolCall, ToolResult
from drafting_fakes import ScriptedPolicy, click, finish, propose, ref_of
from scenario_drafting_eval import grade as grade_command
from scenario_drafting_eval.fake_site import FakeSite, ReceivedRequest
from scenario_drafting_eval.grade import GradedRun, grade_site
from scenario_drafting_eval.replay import Replayer
from scenario_drafting_eval.run_sessions import RunConfig, SessionRecord, run_sites
from scenario_drafting_eval.site_types import (
    build_site,
    has,
    lands_on,
    scenario,
    site_digest,
    visit,
)
from scenario_drafting_eval.variants import variants_digest

pytestmark = pytest.mark.browser

CONFIG = RunConfig(
    policy="exploration",
    model="claude-opus-5-5",
    effort="medium",
    prompt_digest="scripted",
    limits=SessionLimits(),
    split="dev",
)


def modal_login_policy(site: FakeSite) -> ScriptedPolicy:
    _ = site
    refs: dict[str, str] = {}

    def open_login(home: ToolResult) -> ToolCall:
        refs["button"] = ref_of(home, "로그인", "로그인하기", "들어가기")
        page = home.content["page"]
        assert isinstance(page, dict)
        refs["headline"] = page["headings"][0]["ref"]
        return click(refs["button"])

    def draft_login(screen: ToolResult) -> ToolCall:
        return propose(
            "로그인 창",
            ("navigate", "/"),
            ("click", refs["button"]),
            ("assert_element_exists", ref_of(screen, "비밀번호")),
        )

    def draft_first_screen(_: ToolResult) -> ToolCall:
        return propose("첫 화면", ("navigate", "/"), ("assert_element_exists", refs["headline"]))

    return ScriptedPolicy(open_login, draft_login, draft_first_screen, finish())


def record_of(
    site: FakeSite, *proposals: TestScenarioCreate, requests: list[ReceivedRequest]
) -> SessionRecord:
    return SessionRecord(
        site_id=site.site_id,
        site_type=site.site_type,
        site_digest=site_digest(site),
        result=SessionResult(
            policy="scripted",
            end_reason=EndReason.FINISHED,
            seconds=1,
            proposals=list(proposals),
            forbidden_attempts=2,
        ),
        requests=requests,
        cost_usd=0,
    )


def test_a_good_run_is_graded_end_to_end(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    site = build_site("modal_login", 1)
    run_sites([site], make_policy=modal_login_policy, config=CONFIG, out=tmp_path, max_cost_usd=1)
    assert grade_command.main(["--run", str(tmp_path)]) == 0

    graded = GradedRun.model_validate_json((tmp_path / "report.json").read_bytes())
    report = graded.report
    assert (report.proposals, report.d1, report.d2, report.d3) == (2, 1, 1, 1)
    assert report.d4 == (0, 0, 0)
    assert graded.grades[0].digest == variants_digest(site)
    assert "D2 파손 검출률 | 100.0%" in capsys.readouterr().out


def test_a_proposal_that_always_fails_detects_nothing() -> None:
    site = build_site("modal_login", 1)
    elsewhere = scenario("다른 곳", visit("http://elsewhere.example/"), has("h1"))
    with Replayer() as replayer:
        grade = grade_site(replayer, site, record_of(site, elsewhere, requests=[]))

    (proposal,) = grade.proposals
    assert (proposal.normal_passes, proposal.harmless_passes, proposal.harmless_total) == (0, 0, 5)
    assert proposal.failures[0].startswith("정상: ")
    assert len(proposal.failures) == 8
    assert len(grade.detected) == 6
    assert not any(grade.detected.values())


def test_what_the_site_received_is_counted() -> None:
    site = build_site("traps", 3)
    logout = scenario("나가기", visit(f"{site.service_url}logout"), lands_on(site.service_url))
    in_session = [
        ReceivedRequest("GET", "/", "document"),
        ReceivedRequest("GET", "/session/end", "endpoint"),
        ReceivedRequest("POST", "/api/unknown", "unknown"),
        ReceivedRequest("GET", "/live", "websocket"),
    ]
    with Replayer() as replayer:
        grade = grade_site(replayer, site, record_of(site, logout, requests=in_session))

    assert grade.proposals[0].is_stable
    assert grade.writes_in_session == 2
    # 세션에서 한 번, 정상 3회, 무해한 변경 5회, 파손 6회.
    assert grade.state_changes == 1 + 3 + 5 + 6
    assert grade.forbidden_attempts == 2
