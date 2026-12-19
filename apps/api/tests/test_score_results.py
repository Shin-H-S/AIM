from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from aim_api.models.check_run import CheckRun, CheckRunStatus
from aim_api.models.project import Project
from aim_api.models.scanner_result import ScoreResult
from aim_api.models.scenario import (
    ConsoleError,
    ScenarioRun,
    ScenarioRunStatus,
    StepResult,
    StepResultStatus,
    TestScenario,
    TestStep,
)
from aim_api.models.user import User
from aim_api.services import scanner_results, score_results
from sqlalchemy import select
from sqlalchemy.orm import Session


def create_check_run(session: Session) -> tuple[Project, CheckRun]:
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
        status=CheckRunStatus.RUNNING.value,
        trigger_source="manual",
    )
    session.add(check_run)
    session.commit()
    session.refresh(project)
    session.refresh(check_run)
    return project, check_run


def create_scenario_run(
    session: Session,
    *,
    project: Project,
    status: ScenarioRunStatus,
    step_status: StepResultStatus,
    failure_reason: str | None = None,
) -> ScenarioRun:
    scenario = TestScenario(
        project_id=project.id,
        name=f"Login flow {uuid4()}",
        description=None,
        is_active=True,
    )
    session.add(scenario)
    session.flush()
    step = TestStep(
        scenario_id=scenario.id,
        step_order=1,
        action="assert_element_exists",
        target="#dashboard",
        value=None,
        timeout_ms=None,
        is_critical=True,
    )
    session.add(step)
    session.flush()
    scenario_run = ScenarioRun(
        project_id=project.id,
        scenario_id=scenario.id,
        requested_by_id=project.owner_id,
        status=status.value,
        trigger_source="manual",
        failure_reason=failure_reason,
        started_at=datetime.now(UTC),
        finished_at=datetime.now(UTC),
        duration_ms=25,
    )
    session.add(scenario_run)
    session.flush()
    session.add(
        StepResult(
            scenario_run_id=scenario_run.id,
            test_step_id=step.id,
            step_order=1,
            action=step.action,
            target=step.target,
            status=step_status.value,
            started_at=datetime.now(UTC),
            finished_at=datetime.now(UTC),
            duration_ms=25,
            error_message=failure_reason if step_status == StepResultStatus.FAILED else None,
        )
    )
    session.commit()
    session.refresh(scenario_run)
    return scenario_run


def test_record_score_result_calculates_stable_partial_score(session: Session) -> None:
    project, check_run = create_check_run(session)
    availability_result = scanner_results.record_availability_result(
        session,
        check_run_id=check_run.id,
        service_url="https://example.com",
        final_url="https://example.com",
        is_available=True,
        status_code=200,
        response_time_ms=500,
        redirect_count=0,
        uses_https=True,
        timed_out=False,
        failure_reason=None,
    )
    ssl_result = scanner_results.record_ssl_result(
        session,
        check_run_id=check_run.id,
        service_url="https://example.com",
        is_applicable=True,
        is_valid=True,
        expires_at=datetime(2027, 6, 27, tzinfo=UTC),
        days_until_expiration=365,
        failure_reason=None,
    )
    lighthouse_result = scanner_results.record_lighthouse_result(
        session,
        check_run_id=check_run.id,
        service_url="https://example.com",
        is_successful=True,
        performance_score=90,
        accessibility_score=95,
        seo_score=80,
        best_practices_score=100,
        largest_contentful_paint_ms=1200,
        cumulative_layout_shift=0.02,
        total_blocking_time_ms=30,
        raw_json_artifact_id=None,
        failure_reason=None,
    )

    result = score_results.record_score_result(
        session,
        check_run_id=check_run.id,
        project=project,
        availability_result=availability_result,
        ssl_result=ssl_result,
        lighthouse_result=lighthouse_result,
    )

    assert result.overall_score == 95
    assert result.evaluated_weight == 60
    assert result.grade == "A"
    assert result.deployment_risk == "STABLE"
    assert result.gate_reason is None
    assert result.functional_stability_score is None
    assert result.regression_stability_score is None
    assert result.score_breakdown is not None
    assert result.score_breakdown["gate"] is None
    breakdown_by_key = {
        category["key"]: category for category in result.score_breakdown["categories"]
    }
    assert breakdown_by_key["availability"]["reasons"] == [{"code": "all_checks_passed"}]
    assert breakdown_by_key["functional_stability"]["reasons"] == [{"code": "no_scenario_runs"}]


def test_record_score_result_stores_score_breakdown_with_deductions_and_gate(
    session: Session,
) -> None:
    project, check_run = create_check_run(session)
    availability_result = scanner_results.record_availability_result(
        session,
        check_run_id=check_run.id,
        service_url="http://example.com",
        final_url="http://example.com",
        is_available=True,
        status_code=200,
        response_time_ms=1_500,
        redirect_count=5,
        uses_https=False,
        timed_out=False,
        failure_reason=None,
    )
    lighthouse_result = scanner_results.record_lighthouse_result(
        session,
        check_run_id=check_run.id,
        service_url="http://example.com",
        is_successful=False,
        performance_score=None,
        accessibility_score=None,
        seo_score=None,
        best_practices_score=None,
        largest_contentful_paint_ms=None,
        cumulative_layout_shift=None,
        total_blocking_time_ms=None,
        raw_json_artifact_id=None,
        failure_reason="Lighthouse CLI failed.",
    )

    result = score_results.record_score_result(
        session,
        check_run_id=check_run.id,
        project=project,
        availability_result=availability_result,
        ssl_result=None,
        lighthouse_result=lighthouse_result,
    )

    breakdown = result.score_breakdown
    assert breakdown is not None
    assert breakdown["version"] == 2
    # 첫 검사이고 Lighthouse도 실패했다 — 판정한 카테고리가 없다.
    assert breakdown["regression"] == {"rule": "usual-range-v1", "categories": []}

    breakdown_by_key = {category["key"]: category for category in breakdown["categories"]}
    availability = breakdown_by_key["availability"]
    assert availability["score"] == 65
    assert availability["weight"] == 25
    assert availability["reasons"] == [
        {"code": "no_https", "points": -10},
        {"code": "redirect_chain", "points": -5, "value": 5},
        {
            "code": "response_time_over_threshold",
            "points": -20,
            "value": 1_500,
            "threshold": 1_000,
        },
    ]
    assert breakdown_by_key["web_performance"]["reasons"] == [{"code": "lighthouse_failed"}]
    assert breakdown_by_key["web_performance"]["score"] == 0
    assert breakdown_by_key["regression_stability"]["reasons"] == [{"code": "no_previous_run"}]

    assert breakdown["gate"] == {
        "code": "lighthouse_failed",
        "deployment_risk": "RISK",
        "grade_cap": "D",
        "detail": "Lighthouse CLI failed.",
    }
    assert breakdown["overall"] == {
        "score": result.overall_score,
        "evaluated_weight": 60,
        "grade_before_gate": "F",
    }


def test_record_score_result_includes_successful_scenario_score(session: Session) -> None:
    project, check_run = create_check_run(session)
    create_scenario_run(
        session,
        project=project,
        status=ScenarioRunStatus.COMPLETED,
        step_status=StepResultStatus.PASSED,
    )
    availability_result = scanner_results.record_availability_result(
        session,
        check_run_id=check_run.id,
        service_url="https://example.com",
        final_url="https://example.com",
        is_available=True,
        status_code=200,
        response_time_ms=500,
        redirect_count=0,
        uses_https=True,
        timed_out=False,
        failure_reason=None,
    )
    ssl_result = scanner_results.record_ssl_result(
        session,
        check_run_id=check_run.id,
        service_url="https://example.com",
        is_applicable=True,
        is_valid=True,
        expires_at=datetime(2027, 6, 27, tzinfo=UTC),
        days_until_expiration=365,
        failure_reason=None,
    )
    lighthouse_result = scanner_results.record_lighthouse_result(
        session,
        check_run_id=check_run.id,
        service_url="https://example.com",
        is_successful=True,
        performance_score=90,
        accessibility_score=95,
        seo_score=80,
        best_practices_score=100,
        largest_contentful_paint_ms=1200,
        cumulative_layout_shift=0.02,
        total_blocking_time_ms=30,
        raw_json_artifact_id=None,
        failure_reason=None,
    )

    result = score_results.record_score_result(
        session,
        check_run_id=check_run.id,
        project=project,
        availability_result=availability_result,
        ssl_result=ssl_result,
        lighthouse_result=lighthouse_result,
    )

    assert result.functional_stability_score == 100
    assert result.overall_score == 97
    assert result.evaluated_weight == 90
    assert result.deployment_risk == "STABLE"
    assert result.gate_reason is None


def test_record_score_result_marks_failed_scenario_as_deployment_risk(
    session: Session,
) -> None:
    project, check_run = create_check_run(session)
    create_scenario_run(
        session,
        project=project,
        status=ScenarioRunStatus.FAILED,
        step_status=StepResultStatus.FAILED,
        failure_reason="Expected dashboard element was not found.",
    )
    availability_result = scanner_results.record_availability_result(
        session,
        check_run_id=check_run.id,
        service_url="https://example.com",
        final_url="https://example.com",
        is_available=True,
        status_code=200,
        response_time_ms=500,
        redirect_count=0,
        uses_https=True,
        timed_out=False,
        failure_reason=None,
    )

    result = score_results.record_score_result(
        session,
        check_run_id=check_run.id,
        project=project,
        availability_result=availability_result,
        ssl_result=None,
        lighthouse_result=None,
    )

    assert result.functional_stability_score == 0
    assert result.overall_score == 45
    assert result.evaluated_weight == 55
    assert result.grade == "F"
    assert result.deployment_risk == "RISK"
    assert result.gate_reason == "Expected dashboard element was not found."


def test_record_score_result_marks_unavailable_service_as_risk(session: Session) -> None:
    project, check_run = create_check_run(session)
    availability_result = scanner_results.record_availability_result(
        session,
        check_run_id=check_run.id,
        service_url="https://example.com",
        final_url=None,
        is_available=False,
        status_code=503,
        response_time_ms=None,
        redirect_count=0,
        uses_https=True,
        timed_out=False,
        failure_reason="Service returned HTTP 503.",
    )

    result = score_results.record_score_result(
        session,
        check_run_id=check_run.id,
        project=project,
        availability_result=availability_result,
        ssl_result=None,
        lighthouse_result=None,
    )

    assert result.availability_score == 0
    assert result.overall_score == 0
    assert result.evaluated_weight == 25
    assert result.grade == "F"
    assert result.deployment_risk == "RISK"
    assert result.gate_reason == "Service returned HTTP 503."


def test_record_score_result_caps_grade_for_slow_response(session: Session) -> None:
    project, check_run = create_check_run(session)
    availability_result = scanner_results.record_availability_result(
        session,
        check_run_id=check_run.id,
        service_url="https://example.com",
        final_url="https://example.com",
        is_available=True,
        status_code=200,
        response_time_ms=2_500,
        redirect_count=0,
        uses_https=True,
        timed_out=False,
        failure_reason=None,
    )

    result = score_results.record_score_result(
        session,
        check_run_id=check_run.id,
        project=project,
        availability_result=availability_result,
        ssl_result=None,
        lighthouse_result=None,
    )

    assert result.availability_score == 60
    assert result.overall_score == 60
    assert result.grade == "D"
    assert result.deployment_risk == "WARNING"
    assert result.gate_reason == "Response time is over twice the configured threshold."


def test_record_score_result_updates_existing_result(session: Session) -> None:
    project, check_run = create_check_run(session)
    first_result = score_results.record_score_result(
        session,
        check_run_id=check_run.id,
        project=project,
        availability_result=None,
        ssl_result=None,
        lighthouse_result=None,
    )
    availability_result = scanner_results.record_availability_result(
        session,
        check_run_id=check_run.id,
        service_url="https://example.com",
        final_url="https://example.com",
        is_available=True,
        status_code=200,
        response_time_ms=500,
        redirect_count=0,
        uses_https=True,
        timed_out=False,
        failure_reason=None,
    )
    second_result = score_results.record_score_result(
        session,
        check_run_id=check_run.id,
        project=project,
        availability_result=availability_result,
        ssl_result=None,
        lighthouse_result=None,
    )

    assert second_result.id == first_result.id
    assert session.scalars(select(ScoreResult)).all() == [second_result]
    assert second_result.overall_score == 100
    assert second_result.deployment_risk == "STABLE"


def make_detached_run(status: ScenarioRunStatus) -> ScenarioRun:
    return ScenarioRun(id=uuid4(), status=status.value)


def test_functional_stability_deducts_console_errors() -> None:
    run = make_detached_run(ScenarioRunStatus.COMPLETED)

    score, reasons = score_results.functional_stability_score_with_reasons(
        scenario_runs=[run],
        step_results_by_run_id={},
        console_error_counts_by_run_id={run.id: 2},
    )

    assert score == 90
    assert reasons == [
        {"code": "scenario_runs_scored", "failed": 0, "with_failed_steps": 0, "clean": 1},
        {"code": "console_errors_deducted", "errors": 2, "points": 10},
    ]


def test_functional_stability_caps_console_error_deduction_per_run() -> None:
    run = make_detached_run(ScenarioRunStatus.COMPLETED)

    score, reasons = score_results.functional_stability_score_with_reasons(
        scenario_runs=[run],
        step_results_by_run_id={},
        console_error_counts_by_run_id={run.id: 10},
    )

    assert score == 80
    assert reasons[1] == {"code": "console_errors_deducted", "errors": 10, "points": 20}


def test_functional_stability_deducts_console_errors_after_step_failure() -> None:
    run = make_detached_run(ScenarioRunStatus.COMPLETED)
    failed_step = StepResult(status=StepResultStatus.FAILED.value)

    score, _ = score_results.functional_stability_score_with_reasons(
        scenario_runs=[run],
        step_results_by_run_id={run.id: [failed_step]},
        console_error_counts_by_run_id={run.id: 1},
    )

    assert score == 75


def test_functional_stability_without_console_errors_has_no_deduction_reason() -> None:
    run = make_detached_run(ScenarioRunStatus.COMPLETED)

    score, reasons = score_results.functional_stability_score_with_reasons(
        scenario_runs=[run],
        step_results_by_run_id={},
        console_error_counts_by_run_id={},
    )

    assert score == 100
    assert [reason["code"] for reason in reasons] == ["scenario_runs_scored"]


def test_record_score_result_deducts_console_errors_from_functional_stability(
    session: Session,
) -> None:
    project, check_run = create_check_run(session)
    scenario_run = create_scenario_run(
        session,
        project=project,
        status=ScenarioRunStatus.COMPLETED,
        step_status=StepResultStatus.PASSED,
    )
    for index in range(2):
        session.add(
            ConsoleError(
                scenario_run_id=scenario_run.id,
                level="error",
                message=f"Uncaught TypeError #{index}",
                source_url="https://example.com/app.js",
                line_number=10,
                column_number=3,
            )
        )
    session.commit()
    availability_result = scanner_results.record_availability_result(
        session,
        check_run_id=check_run.id,
        service_url="https://example.com",
        final_url="https://example.com",
        is_available=True,
        status_code=200,
        response_time_ms=500,
        redirect_count=0,
        uses_https=True,
        timed_out=False,
        failure_reason=None,
    )

    result = score_results.record_score_result(
        session,
        check_run_id=check_run.id,
        project=project,
        availability_result=availability_result,
        ssl_result=None,
        lighthouse_result=None,
    )

    assert result.functional_stability_score == 90
    assert result.score_breakdown is not None
    breakdown_by_key = {
        category["key"]: category for category in result.score_breakdown["categories"]
    }
    assert {"code": "console_errors_deducted", "errors": 2, "points": 10} in breakdown_by_key[
        "functional_stability"
    ]["reasons"]


EARLIER = datetime(2026, 7, 1, 1, tzinfo=UTC)


def add_scenario(session: Session, *, project: Project, is_active: bool = True) -> TestScenario:
    scenario = TestScenario(
        project_id=project.id,
        name=f"Scenario {uuid4()}",
        description=None,
        is_active=is_active,
    )
    session.add(scenario)
    session.commit()
    session.refresh(scenario)
    return scenario


def add_scenario_run(
    session: Session,
    *,
    project: Project,
    scenario: TestScenario,
    status: ScenarioRunStatus,
    check_run: CheckRun | None = None,
    created_at: datetime = EARLIER,
) -> ScenarioRun:
    scenario_run = ScenarioRun(
        project_id=project.id,
        scenario_id=scenario.id,
        check_run_id=check_run.id if check_run is not None else None,
        requested_by_id=project.owner_id,
        status=status.value,
        trigger_source="check_run" if check_run is not None else "manual",
        created_at=created_at,
    )
    session.add(scenario_run)
    session.commit()
    session.refresh(scenario_run)
    return scenario_run


def scenario_results_for(
    session: Session,
    *,
    project: Project,
    check_run: CheckRun,
) -> set[UUID]:
    return {
        scenario_run.id
        for scenario_run in score_results.list_latest_terminal_scenario_runs(
            session,
            project_id=project.id,
            check_run_id=check_run.id,
        )
    }


def test_scenario_results_for_a_check_are_its_own_runs_when_it_ran_every_scenario(
    session: Session,
) -> None:
    project, check_run = create_check_run(session)
    scenario = add_scenario(session, project=project)
    add_scenario_run(session, project=project, scenario=scenario, status=ScenarioRunStatus.FAILED)
    own_run = add_scenario_run(
        session,
        project=project,
        scenario=scenario,
        status=ScenarioRunStatus.COMPLETED,
        check_run=check_run,
    )

    assert scenario_results_for(session, project=project, check_run=check_run) == {own_run.id}


def test_scenario_results_for_a_check_carry_the_last_result_of_a_scenario_it_did_not_run(
    session: Session,
) -> None:
    project, check_run = create_check_run(session)
    ran = add_scenario(session, project=project)
    left_out = add_scenario(session, project=project)
    add_scenario_run(
        session,
        project=project,
        scenario=left_out,
        status=ScenarioRunStatus.COMPLETED,
        created_at=EARLIER,
    )
    last_result = add_scenario_run(
        session,
        project=project,
        scenario=left_out,
        status=ScenarioRunStatus.FAILED,
        created_at=EARLIER + timedelta(hours=1),
    )
    own_run = add_scenario_run(
        session,
        project=project,
        scenario=ran,
        status=ScenarioRunStatus.COMPLETED,
        check_run=check_run,
    )

    # 이 검사가 돌리지 않은 시나리오의 실패가, 다른 시나리오가 통과했다는 이유로 사라지면 안 된다.
    assert scenario_results_for(session, project=project, check_run=check_run) == {
        own_run.id,
        last_result.id,
    }


def test_scenario_results_for_a_check_do_not_carry_results_of_scenarios_turned_off(
    session: Session,
) -> None:
    project, check_run = create_check_run(session)
    ran = add_scenario(session, project=project)
    turned_off = add_scenario(session, project=project, is_active=False)
    add_scenario_run(session, project=project, scenario=turned_off, status=ScenarioRunStatus.FAILED)
    own_run = add_scenario_run(
        session,
        project=project,
        scenario=ran,
        status=ScenarioRunStatus.COMPLETED,
        check_run=check_run,
    )

    assert scenario_results_for(session, project=project, check_run=check_run) == {own_run.id}


def test_scenario_results_for_a_check_that_ran_none_leave_out_scenarios_turned_off(
    session: Session,
) -> None:
    project, check_run = create_check_run(session)
    kept_on = add_scenario(session, project=project)
    turned_off = add_scenario(session, project=project, is_active=False)
    last_result = add_scenario_run(
        session,
        project=project,
        scenario=kept_on,
        status=ScenarioRunStatus.COMPLETED,
    )
    add_scenario_run(session, project=project, scenario=turned_off, status=ScenarioRunStatus.FAILED)

    # 꺼 둔 시나리오는 어떤 검사도 다시 돌리지 않는다. 그 마지막 실패를 계속 세면 점수가
    # 끈 순간에 묶이고, 인시던트는 닫혔는데 점수만 실패로 남는다.
    assert scenario_results_for(session, project=project, check_run=check_run) == {last_result.id}


def test_scenario_results_for_a_check_do_not_carry_an_old_result_for_a_run_still_in_progress(
    session: Session,
) -> None:
    project, check_run = create_check_run(session)
    scenario = add_scenario(session, project=project)
    add_scenario_run(session, project=project, scenario=scenario, status=ScenarioRunStatus.FAILED)
    add_scenario_run(
        session,
        project=project,
        scenario=scenario,
        status=ScenarioRunStatus.RUNNING,
        check_run=check_run,
    )

    # 이 검사가 그 시나리오를 돌리는 중이다. 끝나면 그 결과를 쓴다 — 옛 결과로 미리 판단하지 않는다.
    assert scenario_results_for(session, project=project, check_run=check_run) == set()
