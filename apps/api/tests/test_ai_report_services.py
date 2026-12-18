from datetime import UTC, datetime
from typing import Any, Literal, cast
from uuid import uuid4

import pytest
from aim_api.models.ai_report import AIReport
from aim_api.models.check_run import CheckRun, CheckRunStatus
from aim_api.models.project import Project
from aim_api.models.scanner_result import RunComparison, ScoreResult
from aim_api.models.scenario import ConsoleError, ScenarioRun, ScenarioRunStatus, TestScenario
from aim_api.models.user import User
from aim_api.schemas.ai_diagnosis import (
    AIDiagnosisDeploymentRisk,
    AIDiagnosisReport,
    AIDiagnosisReportIssue,
    AIDiagnosisReportScore,
    AIDiagnosisSeverity,
    AIDiagnosisStatementType,
)
from aim_api.services import ai_report_narratives, ai_reports
from sqlalchemy import select
from sqlalchemy.orm import Session

ReportGrade = Literal["A", "B", "C", "D", "F"]


@pytest.fixture(autouse=True)
def deterministic_narratives(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        ai_report_narratives,
        "build_anthropic_narrative_generator",
        lambda settings=None: None,
    )


def create_project_and_check_run(session: Session) -> tuple[Project, CheckRun]:
    user = User(email=f"{uuid4()}@example.com", password_hash="hashed-password")
    session.add(user)
    session.flush()
    project = Project(
        owner_id=user.id,
        name="AIM Website",
        service_url="https://example.com",
        verified_at=datetime.now(UTC),
        environment="production",
        response_time_threshold_ms=1_000,
        quality_score_threshold=80,
    )
    session.add(project)
    session.flush()
    check_run = CheckRun(
        project_id=project.id,
        requested_by_id=user.id,
        status=CheckRunStatus.COMPLETED.value,
        trigger_source="manual",
        started_at=datetime.now(UTC),
        finished_at=datetime.now(UTC),
    )
    session.add(check_run)
    session.commit()
    session.refresh(project)
    session.refresh(check_run)
    return project, check_run


def report_payload(
    *,
    project: Project,
    check_run: CheckRun,
    generated_at: datetime,
    deployment_risk: AIDiagnosisDeploymentRisk = AIDiagnosisDeploymentRisk.RISK,
    grade: ReportGrade = "D",
    overall_score: int = 55,
) -> AIDiagnosisReport:
    top_issues: list[AIDiagnosisReportIssue] = []
    if deployment_risk != AIDiagnosisDeploymentRisk.STABLE:
        top_issues = [
            AIDiagnosisReportIssue(
                id="deployment-risk-score-result",
                priority=1,
                title="Deployment risk from deterministic score",
                statement_type=AIDiagnosisStatementType.CONFIRMED_OBSERVATION,
                severity=AIDiagnosisSeverity.RISK
                if deployment_risk == AIDiagnosisDeploymentRisk.RISK
                else AIDiagnosisSeverity.WARNING,
                category="deployment_risk",
                summary="Deterministic scoring marked this run as risky.",
                evidence_ids=["score-result"],
                expected_user_impact="The deployment may be risky.",
                recommended_next_action="Review the deterministic gate reason first.",
            )
        ]

    return AIDiagnosisReport(
        project_id=project.id,
        check_run_id=check_run.id,
        generated_at=generated_at,
        summary=f"This run is marked as {deployment_risk.value}.",
        score=AIDiagnosisReportScore(
            overall_score=overall_score,
            grade=grade,
            deployment_risk=deployment_risk,
            gate_reason="Critical scenario run failed."
            if deployment_risk == AIDiagnosisDeploymentRisk.RISK
            else None,
            evidence_ids=["score-result"],
        ),
        top_issues=top_issues,
    )


def record_score_result(
    session: Session,
    *,
    check_run: CheckRun,
    deployment_risk: str = "RISK",
    grade: str = "D",
    overall_score: int = 55,
    score_breakdown: dict[str, Any] | None = None,
) -> ScoreResult:
    score_result = ScoreResult(
        check_run_id=check_run.id,
        availability_score=100,
        functional_stability_score=0,
        web_performance_score=80,
        accessibility_score=90,
        seo_basic_quality_score=90,
        regression_stability_score=None,
        overall_score=overall_score,
        evaluated_weight=90,
        grade=grade,
        deployment_risk=deployment_risk,
        gate_reason="Critical scenario run failed." if deployment_risk == "RISK" else None,
        scoring_version="2026-06-28.scenario-v1",
        score_breakdown=score_breakdown,
    )
    session.add(score_result)
    session.commit()
    session.refresh(score_result)
    return score_result


def test_record_ai_report_creates_report(session: Session) -> None:
    project, check_run = create_project_and_check_run(session)
    report = report_payload(
        project=project,
        check_run=check_run,
        generated_at=datetime(2026, 6, 30, 1, tzinfo=UTC),
    )

    ai_report = ai_reports.record_ai_report(session, report=report)

    stored_report = ai_reports.get_ai_report(session, check_run_id=check_run.id)
    assert stored_report.id == ai_report.id
    assert stored_report.check_run_id == check_run.id
    assert stored_report.generator == "deterministic"
    assert stored_report.summary == report.summary
    assert stored_report.overall_score == 55
    assert stored_report.grade == "D"
    assert stored_report.deployment_risk == "RISK"
    assert stored_report.gate_reason == "Critical scenario run failed."
    assert stored_report.report_json["check_run_id"] == str(check_run.id)


def test_record_ai_report_updates_existing_report(session: Session) -> None:
    project, check_run = create_project_and_check_run(session)
    first_report = report_payload(
        project=project,
        check_run=check_run,
        generated_at=datetime(2026, 6, 30, 1, tzinfo=UTC),
    )
    first_ai_report = ai_reports.record_ai_report(session, report=first_report)
    second_report = report_payload(
        project=project,
        check_run=check_run,
        generated_at=datetime(2026, 6, 30, 2, tzinfo=UTC),
        deployment_risk=AIDiagnosisDeploymentRisk.WARNING,
        grade="C",
        overall_score=72,
    )

    second_ai_report = ai_reports.record_ai_report(session, report=second_report)

    assert second_ai_report.id == first_ai_report.id
    assert second_ai_report.summary == "This run is marked as WARNING."
    assert second_ai_report.overall_score == 72
    assert second_ai_report.grade == "C"
    assert second_ai_report.deployment_risk == "WARNING"
    assert second_ai_report.gate_reason is None
    assert session.scalars(select(AIReport)).all() == [second_ai_report]


def test_generate_and_record_ai_report_uses_stored_check_run_results(session: Session) -> None:
    _, check_run = create_project_and_check_run(session)
    record_score_result(session, check_run=check_run)

    ai_report = ai_reports.generate_and_record_ai_report(
        session,
        check_run_id=check_run.id,
        generated_at=datetime(2026, 6, 30, 3, tzinfo=UTC),
    )
    report_score = cast(dict[str, object], ai_report.report_json["score"])

    assert ai_report.check_run_id == check_run.id
    assert ai_report.generator == "deterministic"
    assert ai_report.overall_score == 55
    assert ai_report.deployment_risk == "RISK"
    assert report_score["deployment_risk"] == "RISK"
    assert ai_report.report_json["top_issues"]
    assert ai_report.report_json["generation_warnings"] == [
        "평소 대비 판정이 없어 개선/회귀 영역이 비어 있습니다."
    ]


class FakeNarrativeGenerator:
    generator_name = "claude-test-model"

    def __init__(self) -> None:
        self.calls = 0

    def generate(
        self,
        *,
        diagnosis_input: object,
        report: AIDiagnosisReport,
    ) -> ai_report_narratives.AIReportNarrative:
        self.calls += 1
        return ai_report_narratives.AIReportNarrative(
            summary="LLM summary of the run.",
            issue_narratives=[],
        )


def test_generate_and_record_ai_report_records_llm_narrative(session: Session) -> None:
    _, check_run = create_project_and_check_run(session)
    record_score_result(session, check_run=check_run)

    ai_report = ai_reports.generate_and_record_ai_report(
        session,
        check_run_id=check_run.id,
        generated_at=datetime(2026, 6, 30, 3, tzinfo=UTC),
        narrative_generator=FakeNarrativeGenerator(),
    )

    assert ai_report.generator == "claude-test-model"
    assert ai_report.summary == "LLM summary of the run."
    assert ai_report.report_json["summary"] == "LLM summary of the run."
    assert ai_report.deployment_risk == "RISK"


def test_generate_and_record_skips_llm_for_clean_scheduled_run(session: Session) -> None:
    _, check_run = create_project_and_check_run(session)
    check_run.trigger_source = "scheduled"
    session.commit()
    record_score_result(
        session,
        check_run=check_run,
        deployment_risk="STABLE",
        grade="A",
        overall_score=99,
    )
    narrative_generator = FakeNarrativeGenerator()

    ai_report = ai_reports.generate_and_record_ai_report(
        session,
        check_run_id=check_run.id,
        narrative_generator=narrative_generator,
    )

    assert narrative_generator.calls == 0
    assert ai_report.generator == "deterministic"
    # 3단 서식 계약: 결론/원인/조치 각 줄이 라벨로 시작한다(리디자인 Phase 1).
    assert ai_report.summary.startswith("결론: ")
    assert "\n원인: 근거에서 확인된 주요 배포 이슈가 없습니다." in ai_report.summary
    assert "\n조치: " in ai_report.summary


def test_generate_and_record_keeps_llm_for_clean_deploy_run(session: Session) -> None:
    _, check_run = create_project_and_check_run(session)
    check_run.trigger_source = "deploy"
    session.commit()
    record_score_result(
        session,
        check_run=check_run,
        deployment_risk="STABLE",
        grade="A",
        overall_score=99,
    )
    narrative_generator = FakeNarrativeGenerator()

    ai_report = ai_reports.generate_and_record_ai_report(
        session,
        check_run_id=check_run.id,
        narrative_generator=narrative_generator,
    )

    assert narrative_generator.calls == 1
    assert ai_report.generator == "claude-test-model"


def test_generate_and_record_keeps_llm_for_scheduled_run_with_issues(session: Session) -> None:
    _, check_run = create_project_and_check_run(session)
    check_run.trigger_source = "scheduled"
    session.commit()
    record_score_result(session, check_run=check_run)
    narrative_generator = FakeNarrativeGenerator()

    ai_report = ai_reports.generate_and_record_ai_report(
        session,
        check_run_id=check_run.id,
        narrative_generator=narrative_generator,
    )

    assert narrative_generator.calls == 1
    assert ai_report.generator == "claude-test-model"
    assert ai_report.deployment_risk == "RISK"


def add_linked_scenario_run(
    session: Session,
    *,
    project: Project,
    check_run: CheckRun,
    status: ScenarioRunStatus,
) -> ScenarioRun:
    assert project.owner_id is not None
    scenario = TestScenario(
        project_id=project.id,
        name=f"Scenario {uuid4()}",
        description=None,
        is_active=True,
    )
    session.add(scenario)
    session.flush()
    scenario_run = ScenarioRun(
        project_id=project.id,
        scenario_id=scenario.id,
        check_run_id=check_run.id,
        requested_by_id=project.owner_id,
        status=status.value,
        trigger_source="check_run",
    )
    session.add(scenario_run)
    session.commit()
    session.refresh(scenario_run)
    return scenario_run


def test_generate_and_record_skips_llm_for_clean_scheduled_run_with_a_scenario_still_running(
    session: Session,
) -> None:
    project, check_run = create_project_and_check_run(session)
    check_run.trigger_source = "scheduled"
    session.commit()
    record_score_result(
        session,
        check_run=check_run,
        deployment_risk="STABLE",
        grade="A",
        overall_score=99,
    )
    scenario_run = add_linked_scenario_run(
        session,
        project=project,
        check_run=check_run,
        status=ScenarioRunStatus.RUNNING,
    )
    narrative_generator = FakeNarrativeGenerator()

    ai_report = ai_reports.generate_and_record_ai_report(
        session,
        check_run_id=check_run.id,
        narrative_generator=narrative_generator,
    )

    # 시나리오가 끝나면 리포트를 다시 만든다. 그때까지의 리포트는 "아직 도는 중"이라는
    # 사실만 다르므로 LLM 서술을 살 이유가 없다.
    assert narrative_generator.calls == 0
    assert ai_report.generator == "deterministic"
    top_issues = cast(list[dict[str, object]], ai_report.report_json["top_issues"])
    assert [issue["id"] for issue in top_issues] == [f"scenario-run-pending-{scenario_run.id}"]


def test_generate_and_record_keeps_llm_for_scheduled_run_with_an_issue_beside_a_running_scenario(
    session: Session,
) -> None:
    project, check_run = create_project_and_check_run(session)
    check_run.trigger_source = "scheduled"
    session.commit()
    record_score_result(
        session,
        check_run=check_run,
        deployment_risk="STABLE",
        grade="A",
        overall_score=99,
    )
    add_linked_scenario_run(
        session,
        project=project,
        check_run=check_run,
        status=ScenarioRunStatus.RUNNING,
    )
    finished_run = add_linked_scenario_run(
        session,
        project=project,
        check_run=check_run,
        status=ScenarioRunStatus.COMPLETED,
    )
    session.add(
        ConsoleError(
            scenario_run_id=finished_run.id,
            level="error",
            message="Uncaught TypeError: cannot read properties of undefined",
        )
    )
    session.commit()
    narrative_generator = FakeNarrativeGenerator()

    ai_reports.generate_and_record_ai_report(
        session,
        check_run_id=check_run.id,
        narrative_generator=narrative_generator,
    )

    # 끝난 시나리오가 남긴 콘솔 오류는 진짜 이슈다. 다른 시나리오가 아직 돈다고 묻히지 않는다.
    assert narrative_generator.calls == 1


def test_generate_and_record_keeps_llm_for_deploy_run_with_a_scenario_still_running(
    session: Session,
) -> None:
    project, check_run = create_project_and_check_run(session)
    check_run.trigger_source = "deploy"
    session.commit()
    record_score_result(
        session,
        check_run=check_run,
        deployment_risk="STABLE",
        grade="A",
        overall_score=99,
    )
    add_linked_scenario_run(
        session,
        project=project,
        check_run=check_run,
        status=ScenarioRunStatus.RUNNING,
    )
    narrative_generator = FakeNarrativeGenerator()

    ai_reports.generate_and_record_ai_report(
        session,
        check_run_id=check_run.id,
        narrative_generator=narrative_generator,
    )

    assert narrative_generator.calls == 1


def usual_range_breakdown(
    *,
    web_performance_status: str,
    current: int,
    confirmation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    web_performance_confirmation = {} if confirmation is None else {"confirmation": confirmation}
    return {
        "version": 2,
        "regression": {
            "rule": "usual-range-v1",
            "categories": [
                {
                    "key": "availability",
                    "status": "within_usual_range",
                    "current": 100,
                    "baseline": 100,
                    "delta": 0,
                    "tolerance": 0.0,
                    "history_count": 28,
                },
                {
                    "key": "web_performance",
                    "status": web_performance_status,
                    "current": current,
                    "baseline": 93,
                    "delta": current - 93,
                    "tolerance": 6.0,
                    "history_count": 28,
                    **web_performance_confirmation,
                },
            ],
        },
    }


def record_previous_run_comparison(
    session: Session,
    *,
    check_run: CheckRun,
    overall_score_delta: int,
) -> None:
    previous_check_run = CheckRun(
        project_id=check_run.project_id,
        requested_by_id=check_run.requested_by_id,
        status=CheckRunStatus.COMPLETED.value,
        trigger_source="manual",
    )
    session.add(previous_check_run)
    session.flush()
    session.add(
        RunComparison(
            check_run_id=check_run.id,
            baseline_check_run_id=previous_check_run.id,
            comparison_type="previous_run",
            overall_score_delta=overall_score_delta,
            availability_score_delta=0,
            web_performance_score_delta=overall_score_delta,
            accessibility_score_delta=0,
            seo_basic_quality_score_delta=0,
            response_time_delta_ms=0,
            performance_score_delta=overall_score_delta,
            deployment_risk_changed=False,
            summary="직전 검사와 비교했습니다.",
        )
    )
    session.commit()


def test_generate_and_record_skips_llm_for_scheduled_drop_within_usual_range(
    session: Session,
) -> None:
    _, check_run = create_project_and_check_run(session)
    check_run.trigger_source = "scheduled"
    session.commit()
    record_score_result(
        session,
        check_run=check_run,
        deployment_risk="STABLE",
        grade="A",
        overall_score=96,
        score_breakdown=usual_range_breakdown(
            web_performance_status="within_usual_range",
            current=90,
        ),
    )
    # 직전 검사보다 3점 낮다 — 측정 노이즈 범위다.
    record_previous_run_comparison(session, check_run=check_run, overall_score_delta=-3)
    narrative_generator = FakeNarrativeGenerator()

    ai_report = ai_reports.generate_and_record_ai_report(
        session,
        check_run_id=check_run.id,
        narrative_generator=narrative_generator,
    )

    assert narrative_generator.calls == 0
    assert ai_report.generator == "deterministic"
    assert ai_report.report_json["top_issues"] == []
    assert ai_report.report_json["regressed_areas"] == []
    assert ai_report.report_json["generation_warnings"] == []


def test_generate_and_record_keeps_llm_for_scheduled_usual_range_regression(
    session: Session,
) -> None:
    _, check_run = create_project_and_check_run(session)
    check_run.trigger_source = "scheduled"
    session.commit()
    record_score_result(
        session,
        check_run=check_run,
        deployment_risk="STABLE",
        grade="A",
        overall_score=92,
        score_breakdown=usual_range_breakdown(web_performance_status="regressed", current=84),
    )
    # 직전 검사와는 같다 — 떨어진 상태가 이어지는 중이다. 평소 수준보다는 여전히 낮다.
    record_previous_run_comparison(session, check_run=check_run, overall_score_delta=0)
    narrative_generator = FakeNarrativeGenerator()

    ai_report = ai_reports.generate_and_record_ai_report(
        session,
        check_run_id=check_run.id,
        narrative_generator=narrative_generator,
    )

    assert narrative_generator.calls == 1
    top_issues = cast(list[dict[str, object]], ai_report.report_json["top_issues"])
    assert [issue["id"] for issue in top_issues] == ["usual-range-regression"]
    regressed_areas = cast(list[dict[str, object]], ai_report.report_json["regressed_areas"])
    assert [area["metric_name"] for area in regressed_areas] == ["web_performance_score"]


def test_generate_and_record_skips_llm_for_scheduled_suspicion_cancelled_by_remeasuring(
    session: Session,
) -> None:
    _, check_run = create_project_and_check_run(session)
    check_run.trigger_source = "scheduled"
    session.commit()
    record_score_result(
        session,
        check_run=check_run,
        deployment_risk="STABLE",
        grade="A",
        overall_score=95,
        # 첫 측정(86점)은 평소 범위 아래였지만 다시 잰 두 번이 평소 범위였다 (ADR 0005).
        score_breakdown=usual_range_breakdown(
            web_performance_status="within_usual_range",
            current=86,
            confirmation={"outcome": "not_confirmed", "remeasured": [92, 89]},
        ),
    )
    record_previous_run_comparison(session, check_run=check_run, overall_score_delta=-7)
    narrative_generator = FakeNarrativeGenerator()

    ai_report = ai_reports.generate_and_record_ai_report(
        session,
        check_run_id=check_run.id,
        narrative_generator=narrative_generator,
    )

    # 한 번 튄 낮은 측정 때문에 경고도, LLM 호출도 생기지 않는다.
    assert narrative_generator.calls == 0
    assert ai_report.generator == "deterministic"
    assert ai_report.report_json["top_issues"] == []
    assert ai_report.report_json["regressed_areas"] == []
    assert ai_report.report_json["generation_warnings"] == []


def test_generate_and_record_reports_what_remeasuring_found_for_a_confirmed_regression(
    session: Session,
) -> None:
    _, check_run = create_project_and_check_run(session)
    check_run.trigger_source = "scheduled"
    session.commit()
    record_score_result(
        session,
        check_run=check_run,
        deployment_risk="STABLE",
        grade="A",
        overall_score=92,
        score_breakdown=usual_range_breakdown(
            web_performance_status="regressed",
            current=86,
            confirmation={"outcome": "confirmed", "remeasured": [85]},
        ),
    )
    narrative_generator = FakeNarrativeGenerator()

    ai_report = ai_reports.generate_and_record_ai_report(
        session,
        check_run_id=check_run.id,
        narrative_generator=narrative_generator,
    )

    assert narrative_generator.calls == 1
    regressed_areas = cast(list[dict[str, object]], ai_report.report_json["regressed_areas"])
    assert [area["summary"] for area in regressed_areas] == [
        "웹 성능 점수가 평소 수준(93점)보다 7점 낮습니다 — 평소 흔들림(±6점) 밖이고, "
        "바로 다시 잰 값(85점)도 밖이었습니다."
    ]


def test_get_ai_report_raises_when_report_is_missing(session: Session) -> None:
    with pytest.raises(ai_reports.AIReportNotFoundError):
        ai_reports.get_ai_report(session, check_run_id=uuid4())
