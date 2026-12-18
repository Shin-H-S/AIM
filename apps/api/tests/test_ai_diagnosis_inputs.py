from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from aim_api.models.check_run import CheckRun, CheckRunStatus
from aim_api.models.project import Project
from aim_api.models.scanner_result import RunComparison, ScoreResult
from aim_api.models.scenario import (
    ScenarioRun,
    ScenarioRunStatus,
    StepResultStatus,
    TestScenario,
)
from aim_api.models.user import User
from aim_api.schemas.ai_diagnosis import (
    AIDiagnosisEvidenceKind,
    AIDiagnosisInput,
    AIDiagnosisSeverity,
    AIDiagnosisStatementType,
)
from aim_api.services import (
    ai_diagnosis_inputs,
    artifacts,
    check_runs,
    scanner_results,
    scenarios,
)
from sqlalchemy.orm import Session


def create_project_and_check_run(
    session: Session,
    *,
    status: CheckRunStatus = CheckRunStatus.FAILED,
    failure_reason: str | None = "Critical scenario run failed.",
) -> tuple[Project, CheckRun]:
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
        status=status.value,
        trigger_source="manual",
        failure_reason=failure_reason,
        started_at=datetime.now(UTC),
        finished_at=datetime.now(UTC),
    )
    session.add(check_run)
    session.commit()
    session.refresh(project)
    session.refresh(check_run)
    return project, check_run


def create_linked_failed_scenario_run(
    session: Session,
    *,
    project: Project,
    check_run: CheckRun,
) -> ScenarioRun:
    scenario = TestScenario(
        project_id=project.id,
        name="Login flow",
        description="Critical login flow",
        is_active=True,
    )
    session.add(scenario)
    session.flush()
    scenario_run = ScenarioRun(
        project_id=project.id,
        scenario_id=scenario.id,
        check_run_id=check_run.id,
        requested_by_id=check_run.requested_by_id,
        status=ScenarioRunStatus.FAILED.value,
        trigger_source="check_run",
        failure_reason="Expected dashboard element was not found.",
        started_at=datetime.now(UTC),
        finished_at=datetime.now(UTC),
        duration_ms=300,
    )
    session.add(scenario_run)
    session.commit()
    session.refresh(scenario_run)
    return scenario_run


def record_score_and_comparison(session: Session, *, check_run: CheckRun) -> None:
    session.add(
        ScoreResult(
            check_run_id=check_run.id,
            availability_score=0,
            functional_stability_score=0,
            web_performance_score=80,
            accessibility_score=90,
            seo_basic_quality_score=90,
            regression_stability_score=None,
            overall_score=55,
            evaluated_weight=90,
            grade="D",
            deployment_risk="RISK",
            gate_reason="Critical scenario run failed.",
            scoring_version="2026-06-28.scenario-v1",
        )
    )
    baseline_check_run = CheckRun(
        project_id=check_run.project_id,
        requested_by_id=check_run.requested_by_id,
        status=CheckRunStatus.COMPLETED.value,
        trigger_source="manual",
    )
    session.add(baseline_check_run)
    session.flush()
    session.add(
        RunComparison(
            check_run_id=check_run.id,
            baseline_check_run_id=baseline_check_run.id,
            comparison_type="previous_run",
            overall_score_delta=-20,
            availability_score_delta=-100,
            web_performance_score_delta=-5,
            accessibility_score_delta=0,
            seo_basic_quality_score_delta=0,
            response_time_delta_ms=1500,
            performance_score_delta=-5,
            deployment_risk_changed=True,
            summary="Overall score regressed by 20.",
        )
    )
    session.commit()


def test_build_ai_diagnosis_input_collects_deterministic_results(session: Session) -> None:
    project, check_run = create_project_and_check_run(session)
    scanner_results.record_availability_result(
        session,
        check_run_id=check_run.id,
        service_url="https://example.com",
        final_url=None,
        is_available=False,
        status_code=503,
        response_time_ms=2_500,
        redirect_count=0,
        uses_https=True,
        timed_out=False,
        failure_reason="HTTP 503",
    )
    scanner_results.record_ssl_result(
        session,
        check_run_id=check_run.id,
        service_url="https://example.com",
        is_applicable=True,
        is_valid=True,
        expires_at=datetime(2027, 6, 30, tzinfo=UTC),
        days_until_expiration=365,
        failure_reason=None,
    )
    scanner_results.record_lighthouse_result(
        session,
        check_run_id=check_run.id,
        service_url="https://example.com",
        is_successful=False,
        performance_score=None,
        accessibility_score=None,
        seo_score=None,
        best_practices_score=None,
        largest_contentful_paint_ms=None,
        cumulative_layout_shift=None,
        total_blocking_time_ms=None,
        raw_json_artifact_id=None,
        failure_reason="Lighthouse timed out.",
    )
    artifacts.record_artifact(
        session,
        check_run_id=check_run.id,
        artifact_type="lighthouse_raw_json",
        storage_backend="local",
        storage_path=f"check-runs/{check_run.id}/lighthouse/raw.json",
        content_type="application/json",
        size_bytes=17,
        checksum_sha256="a" * 64,
    )
    scenario_run = create_linked_failed_scenario_run(
        session,
        project=project,
        check_run=check_run,
    )
    step_result = scenarios.record_step_result(
        session,
        scenario_run_id=scenario_run.id,
        test_step_id=None,
        step_order=1,
        action="assert_element_exists",
        target="#dashboard",
        status=StepResultStatus.FAILED,
        started_at=datetime.now(UTC),
        finished_at=datetime.now(UTC),
        duration_ms=300,
        error_message="Expected dashboard element was not found.",
    )
    console_error = scenarios.record_console_error(
        session,
        scenario_run_id=scenario_run.id,
        level="error",
        message="Client crashed",
        source_url="https://example.com/app.js",
        line_number=10,
        column_number=2,
    )
    network_failure = scenarios.record_network_failure(
        session,
        scenario_run_id=scenario_run.id,
        request_url="https://example.com/api/session",
        method="GET",
        resource_type="fetch",
        failure_text="net::ERR_FAILED",
    )
    artifacts.record_artifact(
        session,
        scenario_run_id=scenario_run.id,
        artifact_type="failure_screenshot",
        storage_backend="local",
        storage_path=f"scenario-runs/{scenario_run.id}/failure.png",
        content_type="image/png",
        size_bytes=100,
        checksum_sha256="b" * 64,
    )
    record_score_and_comparison(session, check_run=check_run)

    diagnosis_input = ai_diagnosis_inputs.build_ai_diagnosis_input(
        session,
        check_run_id=check_run.id,
    )

    assert diagnosis_input.run_context.project_id == project.id
    assert diagnosis_input.run_context.service_url == project.service_url
    assert diagnosis_input.check_run.id == check_run.id
    assert diagnosis_input.score_result is not None
    assert diagnosis_input.score_result.deployment_risk == "RISK"
    assert diagnosis_input.comparison_result is not None
    assert len(diagnosis_input.scenario_evidence) == 1
    assert diagnosis_input.scenario_evidence[0].scenario_run.id == scenario_run.id
    assert diagnosis_input.scenario_evidence[0].step_results[0].id == step_result.id
    assert diagnosis_input.scenario_evidence[0].console_errors[0].id == console_error.id
    assert diagnosis_input.scenario_evidence[0].network_failures[0].id == network_failure.id
    assert len(diagnosis_input.artifacts) == 2

    evidence_kinds = {evidence.kind for evidence in diagnosis_input.evidence_items}
    assert AIDiagnosisEvidenceKind.SCORE_RESULT in evidence_kinds
    assert AIDiagnosisEvidenceKind.STEP_RESULT in evidence_kinds
    assert AIDiagnosisEvidenceKind.CONSOLE_ERROR in evidence_kinds
    assert AIDiagnosisEvidenceKind.NETWORK_FAILURE in evidence_kinds
    assert AIDiagnosisEvidenceKind.ARTIFACT in evidence_kinds

    statement_ids = {statement.id for statement in diagnosis_input.statements}
    assert "score-result-deployment-risk" in statement_ids
    assert "availability-unavailable" in statement_ids
    assert f"scenario-run-failed-{scenario_run.id}" in statement_ids
    assert f"failed-steps-{scenario_run.id}" in statement_ids
    assert f"console-errors-{scenario_run.id}" in statement_ids
    assert f"network-failures-{scenario_run.id}" in statement_ids
    assert all(
        statement.evidence_ids
        for statement in diagnosis_input.statements
        if statement.statement_type != AIDiagnosisStatementType.UNKNOWN_CAUSE
    )


def test_build_ai_diagnosis_input_creates_minimal_no_risk_statement(session: Session) -> None:
    _, check_run = create_project_and_check_run(
        session,
        status=CheckRunStatus.COMPLETED,
        failure_reason=None,
    )

    diagnosis_input = ai_diagnosis_inputs.build_ai_diagnosis_input(
        session,
        check_run_id=check_run.id,
    )

    assert [evidence.id for evidence in diagnosis_input.evidence_items] == ["check-run-status"]
    assert len(diagnosis_input.statements) == 1
    assert diagnosis_input.statements[0].id == "no-risk-evidence"


def test_build_ai_diagnosis_input_raises_when_check_run_is_missing(session: Session) -> None:
    with pytest.raises(check_runs.CheckRunNotFoundError):
        ai_diagnosis_inputs.build_ai_diagnosis_input(
            session,
            check_run_id=uuid4(),
        )


def test_build_ai_diagnosis_input_collects_lighthouse_top_audits(session: Session) -> None:
    _, check_run = create_project_and_check_run(
        session,
        status=CheckRunStatus.COMPLETED,
        failure_reason=None,
    )
    scanner_results.record_lighthouse_result(
        session,
        check_run_id=check_run.id,
        service_url="https://example.com",
        is_successful=True,
        performance_score=45,
        accessibility_score=90,
        seo_score=88,
        best_practices_score=92,
        largest_contentful_paint_ms=4200,
        cumulative_layout_shift=0.2,
        total_blocking_time_ms=600,
        raw_json_artifact_id=None,
        failure_reason=None,
        top_audits=[
            {
                "id": "render-blocking-resources",
                "category": "performance",
                "title": "렌더링 차단 리소스 제거하기",
                "display_value": "잠재적 절감치: 1,860ms",
                "score": 0.4,
                "savings_ms": 1860,
                "savings_bytes": None,
            },
            {
                "id": "uses-optimized-images",
                "category": "performance",
                "title": "이미지를 효율적으로 인코딩하기",
                "display_value": None,
                "score": 0.5,
                "savings_ms": 900,
                "savings_bytes": 250_000,
            },
        ],
    )

    diagnosis_input = ai_diagnosis_inputs.build_ai_diagnosis_input(
        session,
        check_run_id=check_run.id,
    )

    evidence_by_id = {item.id: item for item in diagnosis_input.evidence_items}
    first_audit = evidence_by_id["lighthouse-audit-render-blocking-resources"]
    assert first_audit.kind == AIDiagnosisEvidenceKind.LIGHTHOUSE_RESULT
    assert first_audit.summary == (
        "Lighthouse improvement opportunity: 렌더링 차단 리소스 제거하기 (잠재적 절감치: 1,860ms)"
    )
    assert first_audit.details["savings_ms"] == 1860
    assert "lighthouse-audit-uses-optimized-images" in evidence_by_id

    statement_by_id = {statement.id: statement for statement in diagnosis_input.statements}
    opportunity = statement_by_id["lighthouse-improvement-opportunities"]
    assert opportunity.severity == AIDiagnosisSeverity.WARNING
    assert opportunity.category == "web_quality"
    assert "렌더링 차단 리소스 제거하기" in opportunity.summary
    assert opportunity.evidence_ids == [
        "lighthouse-result",
        "lighthouse-audit-render-blocking-resources",
        "lighthouse-audit-uses-optimized-images",
    ]


def test_lighthouse_opportunity_statement_skipped_when_scores_meet_threshold(
    session: Session,
) -> None:
    _, check_run = create_project_and_check_run(
        session,
        status=CheckRunStatus.COMPLETED,
        failure_reason=None,
    )
    scanner_results.record_lighthouse_result(
        session,
        check_run_id=check_run.id,
        service_url="https://example.com",
        is_successful=True,
        performance_score=95,
        accessibility_score=96,
        seo_score=97,
        best_practices_score=98,
        largest_contentful_paint_ms=1200,
        cumulative_layout_shift=0.01,
        total_blocking_time_ms=50,
        raw_json_artifact_id=None,
        failure_reason=None,
        top_audits=[
            {
                "id": "unused-css-rules",
                "category": "performance",
                "title": "사용하지 않는 CSS 줄이기",
                "display_value": None,
                "score": 0.85,
                "savings_ms": 40,
                "savings_bytes": None,
            }
        ],
    )

    diagnosis_input = ai_diagnosis_inputs.build_ai_diagnosis_input(
        session,
        check_run_id=check_run.id,
    )

    statement_ids = [statement.id for statement in diagnosis_input.statements]
    assert "lighthouse-improvement-opportunities" not in statement_ids
    assert "lighthouse-audit-unused-css-rules" in [
        item.id for item in diagnosis_input.evidence_items
    ]


def judgment_entry(
    key: str,
    status: str,
    *,
    current: int,
    baseline: int,
    tolerance: float = 0.0,
) -> dict[str, Any]:
    return {
        "key": key,
        "status": status,
        "current": current,
        "baseline": baseline,
        "delta": current - baseline,
        "tolerance": tolerance,
        "history_count": 28,
    }


def usual_range_breakdown(*entries: dict[str, Any]) -> dict[str, Any]:
    return {"version": 2, "regression": {"rule": "usual-range-v1", "categories": list(entries)}}


def record_stable_score(
    session: Session,
    *,
    check_run: CheckRun,
    score_breakdown: dict[str, Any] | None,
) -> None:
    session.add(
        ScoreResult(
            check_run_id=check_run.id,
            availability_score=100,
            functional_stability_score=None,
            web_performance_score=84,
            accessibility_score=100,
            seo_basic_quality_score=96,
            regression_stability_score=82,
            overall_score=94,
            evaluated_weight=70,
            grade="A",
            deployment_risk="STABLE",
            gate_reason=None,
            scoring_version="2026-12-04.usual-range-v1",
            score_breakdown=score_breakdown,
        )
    )
    session.commit()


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


def test_regressed_judgment_becomes_a_warning_statement_with_evidence(session: Session) -> None:
    _, check_run = create_project_and_check_run(
        session,
        status=CheckRunStatus.COMPLETED,
        failure_reason=None,
    )
    record_stable_score(
        session,
        check_run=check_run,
        score_breakdown=usual_range_breakdown(
            judgment_entry("availability", "within_usual_range", current=100, baseline=100),
            judgment_entry("web_performance", "regressed", current=84, baseline=93, tolerance=6.0),
        ),
    )

    diagnosis_input = ai_diagnosis_inputs.build_ai_diagnosis_input(
        session,
        check_run_id=check_run.id,
    )

    statement_by_id = {statement.id: statement for statement in diagnosis_input.statements}
    regression = statement_by_id["usual-range-regression"]
    assert regression.statement_type == AIDiagnosisStatementType.CONFIRMED_OBSERVATION
    assert regression.severity == AIDiagnosisSeverity.WARNING
    assert regression.category == "regression"
    assert regression.summary == (
        "웹 성능 점수가 평소 수준(93점)보다 9점 낮습니다 — 평소 흔들림(±6점) 밖입니다."
    )
    assert regression.evidence_ids == ["regression-judgment"]

    evidence_by_id = {item.id: item for item in diagnosis_input.evidence_items}
    evidence = evidence_by_id["regression-judgment"]
    assert evidence.kind == AIDiagnosisEvidenceKind.REGRESSION_JUDGMENT
    assert evidence.details == {
        "rule": "usual-range-v1",
        "judged_count": 2,
        "regressed_count": 1,
        "improved_count": 0,
        "availability_status": "within_usual_range",
        "availability_current": 100,
        "availability_baseline": 100,
        "availability_delta": 0,
        "availability_tolerance": 0.0,
        "availability_history_count": 28,
        "web_performance_status": "regressed",
        "web_performance_current": 84,
        "web_performance_baseline": 93,
        "web_performance_delta": -9,
        "web_performance_tolerance": 6.0,
        "web_performance_history_count": 28,
    }


def test_regressed_categories_share_one_statement(session: Session) -> None:
    _, check_run = create_project_and_check_run(
        session,
        status=CheckRunStatus.COMPLETED,
        failure_reason=None,
    )
    record_stable_score(
        session,
        check_run=check_run,
        score_breakdown=usual_range_breakdown(
            judgment_entry("web_performance", "regressed", current=84, baseline=93, tolerance=6.0),
            judgment_entry("accessibility", "regressed", current=95, baseline=100),
        ),
    )

    diagnosis_input = ai_diagnosis_inputs.build_ai_diagnosis_input(
        session,
        check_run_id=check_run.id,
    )

    regression_statements = [
        statement for statement in diagnosis_input.statements if statement.category == "regression"
    ]
    assert [statement.id for statement in regression_statements] == ["usual-range-regression"]
    assert regression_statements[0].summary == (
        "웹 성능 점수가 평소 수준(93점)보다 9점 낮습니다 — 평소 흔들림(±6점) 밖입니다. "
        "접근성 점수가 평소 수준(100점)보다 5점 낮습니다 — 평소 흔들림(±0점) 밖입니다."
    )


def test_drop_from_previous_run_within_usual_range_is_not_a_regression(session: Session) -> None:
    _, check_run = create_project_and_check_run(
        session,
        status=CheckRunStatus.COMPLETED,
        failure_reason=None,
    )
    record_stable_score(
        session,
        check_run=check_run,
        score_breakdown=usual_range_breakdown(
            judgment_entry("availability", "within_usual_range", current=100, baseline=100),
            judgment_entry(
                "web_performance",
                "within_usual_range",
                current=88,
                baseline=93,
                tolerance=6.0,
            ),
        ),
    )
    record_previous_run_comparison(session, check_run=check_run, overall_score_delta=-5)

    diagnosis_input = ai_diagnosis_inputs.build_ai_diagnosis_input(
        session,
        check_run_id=check_run.id,
    )

    # 직전 검사보다 5점 낮지만 평소 흔들림 안이다 — 경고하지 않는다.
    assert [statement.id for statement in diagnosis_input.statements] == [
        "score-result-deployment-risk"
    ]
    evidence_by_id = {item.id: item for item in diagnosis_input.evidence_items}
    # 직전 대비 사실은 근거로 그대로 남는다.
    assert evidence_by_id["run-comparison"].details["overall_score_delta"] == -5
    assert evidence_by_id["regression-judgment"].details["regressed_count"] == 0


def remeasured(entry: dict[str, Any], outcome: str, *scores: int) -> dict[str, Any]:
    """다시 재서 확인한 결과가 붙은 판정 (ADR 0005)."""
    return {**entry, "confirmation": {"outcome": outcome, "remeasured": list(scores)}}


def build_diagnosis_input_from_judgments(
    session: Session,
    *entries: dict[str, Any],
) -> AIDiagnosisInput:
    _, check_run = create_project_and_check_run(
        session,
        status=CheckRunStatus.COMPLETED,
        failure_reason=None,
    )
    record_stable_score(
        session,
        check_run=check_run,
        score_breakdown=usual_range_breakdown(*entries),
    )
    return ai_diagnosis_inputs.build_ai_diagnosis_input(session, check_run_id=check_run.id)


SUSPECTED_PERFORMANCE = judgment_entry(
    "web_performance",
    "regressed",
    current=87,
    baseline=93,
    tolerance=4.88,
)
STEADY_AVAILABILITY = judgment_entry(
    "availability",
    "within_usual_range",
    current=100,
    baseline=100,
)


def test_confirmed_regression_warning_tells_what_remeasuring_found(session: Session) -> None:
    diagnosis_input = build_diagnosis_input_from_judgments(
        session,
        STEADY_AVAILABILITY,
        remeasured(SUSPECTED_PERFORMANCE, "confirmed", 86),
    )

    statement_by_id = {statement.id: statement for statement in diagnosis_input.statements}
    assert statement_by_id["usual-range-regression"].summary == (
        "웹 성능 점수가 평소 수준(93점)보다 6점 낮습니다 — 평소 흔들림(±4.8점) 밖이고, "
        "바로 다시 잰 값(86점)도 밖이었습니다."
    )
    evidence_by_id = {item.id: item for item in diagnosis_input.evidence_items}
    evidence = evidence_by_id["regression-judgment"]
    assert evidence.details["web_performance_confirmation"] == "confirmed"
    assert evidence.details["web_performance_remeasured"] == "86"
    # 다시 재지 않은 항목에는 확인 결과가 없다.
    assert "availability_confirmation" not in evidence.details
    assert "availability_remeasured" not in evidence.details
    # 경고문이 이미 말하므로 근거 요약에서 되풀이하지 않는다.
    assert evidence.summary == (
        "Usual-range regression judgment: 1 regressed, 0 improved, 1 within the usual range "
        "(of 2 judged categories)."
    )


def test_regression_that_could_not_be_remeasured_says_so(session: Session) -> None:
    diagnosis_input = build_diagnosis_input_from_judgments(
        session,
        remeasured(SUSPECTED_PERFORMANCE, "unavailable"),
    )

    statement_by_id = {statement.id: statement for statement in diagnosis_input.statements}
    assert statement_by_id["usual-range-regression"].summary == (
        "웹 성능 점수가 평소 수준(93점)보다 6점 낮습니다 — 평소 흔들림(±4.8점) 밖입니다. "
        "다시 재서 확인하지는 못했습니다."
    )
    evidence_by_id = {item.id: item for item in diagnosis_input.evidence_items}
    evidence = evidence_by_id["regression-judgment"]
    assert evidence.details["web_performance_confirmation"] == "unavailable"
    assert evidence.details["web_performance_remeasured"] is None


def test_suspicion_cancelled_by_remeasuring_is_evidence_but_not_a_warning(
    session: Session,
) -> None:
    diagnosis_input = build_diagnosis_input_from_judgments(
        session,
        STEADY_AVAILABILITY,
        remeasured(
            {**SUSPECTED_PERFORMANCE, "status": "within_usual_range"},
            "not_confirmed",
            92,
            89,
        ),
    )

    # 첫 측정은 평소 범위 아래였지만 다시 잰 값이 평소 범위다 — 경고하지 않는다.
    assert [statement.id for statement in diagnosis_input.statements] == [
        "score-result-deployment-risk"
    ]
    evidence_by_id = {item.id: item for item in diagnosis_input.evidence_items}
    evidence = evidence_by_id["regression-judgment"]
    assert evidence.details["regressed_count"] == 0
    assert evidence.details["web_performance_status"] == "within_usual_range"
    assert evidence.details["web_performance_current"] == 87
    assert evidence.details["web_performance_confirmation"] == "not_confirmed"
    assert evidence.details["web_performance_remeasured"] == "92, 89"
    # 허용폭을 넘은 첫 측정이 왜 회귀가 아닌지를 근거가 스스로 설명한다.
    assert evidence.summary == (
        "Usual-range regression judgment: 0 regressed, 0 improved, 2 within the usual range "
        "(of 2 judged categories). "
        "웹 성능의 첫 측정(87점)은 평소 수준(93점)보다 6점 낮았지만, "
        "바로 다시 잰 두 번(92점, 89점)이 모두 평소 흔들림(±4.8점) 안이라 회귀로 보지 않습니다."
    )


@pytest.mark.parametrize(
    "score_breakdown",
    [
        None,
        # 새 규칙 이전에 채점된 검사.
        {"version": 1, "categories": []},
        # 첫 검사 — 판정한 카테고리가 없다.
        {"version": 2, "regression": {"rule": "usual-range-v1", "categories": []}},
    ],
)
def test_run_without_a_judgment_has_no_regression_signal(
    session: Session,
    score_breakdown: dict[str, Any] | None,
) -> None:
    _, check_run = create_project_and_check_run(
        session,
        status=CheckRunStatus.COMPLETED,
        failure_reason=None,
    )
    record_stable_score(session, check_run=check_run, score_breakdown=score_breakdown)
    record_previous_run_comparison(session, check_run=check_run, overall_score_delta=-5)

    diagnosis_input = ai_diagnosis_inputs.build_ai_diagnosis_input(
        session,
        check_run_id=check_run.id,
    )

    assert "regression" not in {statement.category for statement in diagnosis_input.statements}
    assert "regression-judgment" not in {item.id for item in diagnosis_input.evidence_items}
