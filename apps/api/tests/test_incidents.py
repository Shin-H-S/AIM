from datetime import UTC, datetime
from uuid import UUID, uuid4

from aim_api.models.alert import (
    Alert,
    AlertChannel,
    AlertStatus,
    AlertType,
    Incident,
    IncidentStatus,
    IncidentTriggerType,
)
from aim_api.models.check_run import CheckRun, CheckRunStatus
from aim_api.models.project import Project
from aim_api.models.scanner_result import AvailabilityResult, ScoreResult
from aim_api.models.scenario import ScenarioRun, ScenarioRunStatus, TestScenario
from aim_api.models.user import User
from aim_api.services import incidents, scanner_results, score_results
from sqlalchemy import select
from sqlalchemy.orm import Session


def create_project(session: Session) -> tuple[User, Project]:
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
        alert_email_enabled=True,
    )
    session.add(project)
    session.commit()
    session.refresh(user)
    session.refresh(project)
    return user, project


def create_check_run(
    session: Session,
    *,
    project: Project,
    requested_by_id: UUID,
    status: CheckRunStatus,
    created_at: datetime,
) -> CheckRun:
    check_run = CheckRun(
        project_id=project.id,
        requested_by_id=requested_by_id,
        status=status.value,
        trigger_source="manual",
        queued_at=created_at,
        started_at=created_at,
        finished_at=created_at,
        created_at=created_at,
    )
    session.add(check_run)
    session.commit()
    session.refresh(check_run)
    return check_run


def record_score_for_availability(
    session: Session,
    *,
    project: Project,
    check_run: CheckRun,
    is_available: bool,
    status_code: int | None,
    response_time_ms: int | None,
    timed_out: bool = False,
    failure_reason: str | None = None,
) -> tuple[AvailabilityResult, ScoreResult]:
    availability_result = scanner_results.record_availability_result(
        session,
        check_run_id=check_run.id,
        service_url=project.service_url,
        final_url=project.service_url if is_available else None,
        is_available=is_available,
        status_code=status_code,
        response_time_ms=response_time_ms,
        redirect_count=0,
        uses_https=True,
        timed_out=timed_out,
        failure_reason=failure_reason,
    )
    score_result = score_results.record_score_result(
        session,
        check_run_id=check_run.id,
        project=project,
        availability_result=availability_result,
        ssl_result=None,
        lighthouse_result=None,
    )
    return availability_result, score_result


def test_sync_incidents_opens_connection_failure_and_pending_email_alert(
    session: Session,
) -> None:
    user, project = create_project(session)
    check_run = create_check_run(
        session,
        project=project,
        requested_by_id=user.id,
        status=CheckRunStatus.FAILED,
        created_at=datetime(2026, 7, 1, 1, tzinfo=UTC),
    )
    availability_result, score_result = record_score_for_availability(
        session,
        project=project,
        check_run=check_run,
        is_available=False,
        status_code=None,
        response_time_ms=None,
        timed_out=True,
        failure_reason="Connection timed out.",
    )

    result = incidents.sync_incidents_for_check_run(
        session,
        check_run=check_run,
        project=project,
        availability_result=availability_result,
        lighthouse_result=None,
        score_result=score_result,
    )

    assert len(result.opened_incidents) == 1
    incident = session.scalars(select(Incident)).one()
    assert incident.project_id == project.id
    assert incident.opened_check_run_id == check_run.id
    assert incident.trigger_type == IncidentTriggerType.SERVICE_CONNECTION_FAILURE.value
    assert incident.status == IncidentStatus.OPEN.value
    assert incident.resolved_at is None
    assert incident.evidence_json["timed_out"] is True

    alert = session.scalars(select(Alert)).one()
    assert alert.incident_id == incident.id
    assert alert.check_run_id == check_run.id
    assert alert.alert_type == AlertType.INCIDENT_OPENED.value
    assert alert.status == AlertStatus.PENDING.value
    assert alert.recipient_email == user.email


def test_sync_incidents_uses_project_alert_recipient_email(session: Session) -> None:
    user, project = create_project(session)
    project.alert_recipient_email = "alerts@example.com"
    session.commit()
    check_run = create_check_run(
        session,
        project=project,
        requested_by_id=user.id,
        status=CheckRunStatus.FAILED,
        created_at=datetime(2026, 7, 1, 1, tzinfo=UTC),
    )
    availability_result, score_result = record_score_for_availability(
        session,
        project=project,
        check_run=check_run,
        is_available=False,
        status_code=None,
        response_time_ms=None,
        failure_reason="Connection timed out.",
    )

    incidents.sync_incidents_for_check_run(
        session,
        check_run=check_run,
        project=project,
        availability_result=availability_result,
        lighthouse_result=None,
        score_result=score_result,
    )

    alert = session.scalars(select(Alert)).one()
    assert alert.recipient_email == "alerts@example.com"


def test_sync_incidents_skips_email_alert_when_project_alert_email_is_disabled(
    session: Session,
) -> None:
    user, project = create_project(session)
    project.alert_email_enabled = False
    session.commit()
    check_run = create_check_run(
        session,
        project=project,
        requested_by_id=user.id,
        status=CheckRunStatus.FAILED,
        created_at=datetime(2026, 7, 1, 1, tzinfo=UTC),
    )
    availability_result, score_result = record_score_for_availability(
        session,
        project=project,
        check_run=check_run,
        is_available=False,
        status_code=None,
        response_time_ms=None,
        failure_reason="Connection timed out.",
    )

    result = incidents.sync_incidents_for_check_run(
        session,
        check_run=check_run,
        project=project,
        availability_result=availability_result,
        lighthouse_result=None,
        score_result=score_result,
    )

    assert len(result.opened_incidents) == 1
    assert result.alerts == []
    assert session.scalars(select(Incident)).one()
    assert session.scalars(select(Alert)).all() == []


def test_sync_incidents_creates_webhook_alert_when_webhook_url_is_set(
    session: Session,
) -> None:
    user, project = create_project(session)
    project.alert_email_enabled = False
    project.alert_webhook_url = "https://hooks.slack.com/services/T000/B000/XXXX"
    session.commit()
    check_run = create_check_run(
        session,
        project=project,
        requested_by_id=user.id,
        status=CheckRunStatus.FAILED,
        created_at=datetime(2026, 7, 1, 1, tzinfo=UTC),
    )
    availability_result, score_result = record_score_for_availability(
        session,
        project=project,
        check_run=check_run,
        is_available=False,
        status_code=None,
        response_time_ms=None,
        failure_reason="Connection timed out.",
    )

    incidents.sync_incidents_for_check_run(
        session,
        check_run=check_run,
        project=project,
        availability_result=availability_result,
        lighthouse_result=None,
        score_result=score_result,
    )

    alert = session.scalars(select(Alert)).one()
    assert alert.channel == AlertChannel.WEBHOOK.value
    assert alert.status == AlertStatus.PENDING.value
    assert alert.recipient_email is None
    assert alert.subject
    assert alert.body


def test_sync_incidents_creates_alerts_for_both_channels(session: Session) -> None:
    user, project = create_project(session)
    project.alert_webhook_url = "https://hooks.slack.com/services/T000/B000/XXXX"
    session.commit()
    check_run = create_check_run(
        session,
        project=project,
        requested_by_id=user.id,
        status=CheckRunStatus.FAILED,
        created_at=datetime(2026, 7, 1, 1, tzinfo=UTC),
    )
    availability_result, score_result = record_score_for_availability(
        session,
        project=project,
        check_run=check_run,
        is_available=False,
        status_code=None,
        response_time_ms=None,
        failure_reason="Connection timed out.",
    )

    result = incidents.sync_incidents_for_check_run(
        session,
        check_run=check_run,
        project=project,
        availability_result=availability_result,
        lighthouse_result=None,
        score_result=score_result,
    )

    assert len(result.opened_incidents) == 1
    alerts = session.scalars(select(Alert)).all()
    assert {alert.channel for alert in alerts} == {
        AlertChannel.EMAIL.value,
        AlertChannel.WEBHOOK.value,
    }
    assert all(alert.incident_id == result.opened_incidents[0].id for alert in alerts)
    assert len({alert.subject for alert in alerts}) == 1


def test_sync_incidents_does_not_duplicate_existing_open_incident(
    session: Session,
) -> None:
    user, project = create_project(session)
    first_run = create_check_run(
        session,
        project=project,
        requested_by_id=user.id,
        status=CheckRunStatus.FAILED,
        created_at=datetime(2026, 7, 1, 1, tzinfo=UTC),
    )
    first_availability, first_score = record_score_for_availability(
        session,
        project=project,
        check_run=first_run,
        is_available=False,
        status_code=None,
        response_time_ms=None,
        failure_reason="DNS resolution failed.",
    )
    incidents.sync_incidents_for_check_run(
        session,
        check_run=first_run,
        project=project,
        availability_result=first_availability,
        lighthouse_result=None,
        score_result=first_score,
    )

    second_run = create_check_run(
        session,
        project=project,
        requested_by_id=user.id,
        status=CheckRunStatus.FAILED,
        created_at=datetime(2026, 7, 1, 2, tzinfo=UTC),
    )
    second_availability, second_score = record_score_for_availability(
        session,
        project=project,
        check_run=second_run,
        is_available=False,
        status_code=None,
        response_time_ms=None,
        failure_reason="Connection timed out.",
    )

    result = incidents.sync_incidents_for_check_run(
        session,
        check_run=second_run,
        project=project,
        availability_result=second_availability,
        lighthouse_result=None,
        score_result=second_score,
    )

    incident = session.scalars(select(Incident)).one()
    assert result.opened_incidents == []
    assert incident.opened_check_run_id == first_run.id
    assert incident.summary == "Connection timed out."
    assert session.scalars(select(Alert)).all()[0].alert_type == AlertType.INCIDENT_OPENED.value
    assert len(session.scalars(select(Alert)).all()) == 1


def test_sync_incidents_resolves_recovered_incident_and_records_recovery_alert(
    session: Session,
) -> None:
    user, project = create_project(session)
    failed_run = create_check_run(
        session,
        project=project,
        requested_by_id=user.id,
        status=CheckRunStatus.FAILED,
        created_at=datetime(2026, 7, 1, 1, tzinfo=UTC),
    )
    failed_availability, failed_score = record_score_for_availability(
        session,
        project=project,
        check_run=failed_run,
        is_available=False,
        status_code=None,
        response_time_ms=None,
        failure_reason="Connection timed out.",
    )
    incidents.sync_incidents_for_check_run(
        session,
        check_run=failed_run,
        project=project,
        availability_result=failed_availability,
        lighthouse_result=None,
        score_result=failed_score,
    )

    recovered_run = create_check_run(
        session,
        project=project,
        requested_by_id=user.id,
        status=CheckRunStatus.COMPLETED,
        created_at=datetime(2026, 7, 1, 2, tzinfo=UTC),
    )
    recovered_availability, recovered_score = record_score_for_availability(
        session,
        project=project,
        check_run=recovered_run,
        is_available=True,
        status_code=200,
        response_time_ms=300,
    )

    result = incidents.sync_incidents_for_check_run(
        session,
        check_run=recovered_run,
        project=project,
        availability_result=recovered_availability,
        lighthouse_result=None,
        score_result=recovered_score,
    )

    assert len(result.resolved_incidents) == 1
    incident = session.scalars(select(Incident)).one()
    assert incident.status == IncidentStatus.RESOLVED.value
    assert incident.resolved_check_run_id == recovered_run.id
    assert incident.resolved_at is not None
    alerts = session.scalars(select(Alert).order_by(Alert.created_at.asc(), Alert.id.asc())).all()
    assert [alert.alert_type for alert in alerts] == [
        AlertType.INCIDENT_OPENED.value,
        AlertType.INCIDENT_RECOVERED.value,
    ]


def test_sync_incidents_detects_repeated_5xx_response(session: Session) -> None:
    user, project = create_project(session)
    previous_run = create_check_run(
        session,
        project=project,
        requested_by_id=user.id,
        status=CheckRunStatus.FAILED,
        created_at=datetime(2026, 7, 1, 1, tzinfo=UTC),
    )
    record_score_for_availability(
        session,
        project=project,
        check_run=previous_run,
        is_available=False,
        status_code=503,
        response_time_ms=120,
        failure_reason="Service returned HTTP 503.",
    )
    current_run = create_check_run(
        session,
        project=project,
        requested_by_id=user.id,
        status=CheckRunStatus.FAILED,
        created_at=datetime(2026, 7, 1, 2, tzinfo=UTC),
    )
    current_availability, current_score = record_score_for_availability(
        session,
        project=project,
        check_run=current_run,
        is_available=False,
        status_code=502,
        response_time_ms=100,
        failure_reason="Service returned HTTP 502.",
    )

    incidents.sync_incidents_for_check_run(
        session,
        check_run=current_run,
        project=project,
        availability_result=current_availability,
        lighthouse_result=None,
        score_result=current_score,
    )

    incident = session.scalars(select(Incident)).one()
    assert incident.trigger_type == IncidentTriggerType.REPEATED_5XX_RESPONSE.value
    assert incident.evidence_json["status_code"] == 502


def test_sync_incidents_detects_response_time_and_performance_thresholds(
    session: Session,
) -> None:
    user, project = create_project(session)
    check_run = create_check_run(
        session,
        project=project,
        requested_by_id=user.id,
        status=CheckRunStatus.COMPLETED,
        created_at=datetime(2026, 7, 1, 1, tzinfo=UTC),
    )
    availability_result, _ = record_score_for_availability(
        session,
        project=project,
        check_run=check_run,
        is_available=True,
        status_code=200,
        response_time_ms=1_500,
    )
    lighthouse_result = scanner_results.record_lighthouse_result(
        session,
        check_run_id=check_run.id,
        service_url=project.service_url,
        is_successful=True,
        performance_score=60,
        accessibility_score=95,
        seo_score=90,
        best_practices_score=90,
        largest_contentful_paint_ms=2_000,
        cumulative_layout_shift=0.02,
        total_blocking_time_ms=50,
        raw_json_artifact_id=None,
        failure_reason=None,
    )
    score_result = score_results.record_score_result(
        session,
        check_run_id=check_run.id,
        project=project,
        availability_result=availability_result,
        ssl_result=None,
        lighthouse_result=lighthouse_result,
    )

    incidents.sync_incidents_for_check_run(
        session,
        check_run=check_run,
        project=project,
        availability_result=availability_result,
        lighthouse_result=lighthouse_result,
        score_result=score_result,
    )

    trigger_types = {
        incident.trigger_type
        for incident in session.scalars(select(Incident).order_by(Incident.trigger_type)).all()
    }
    assert trigger_types == {
        IncidentTriggerType.PERFORMANCE_SCORE_BELOW_THRESHOLD.value,
        IncidentTriggerType.RESPONSE_TIME_ABOVE_THRESHOLD.value,
    }
    assert len(session.scalars(select(Alert)).all()) == 2


def test_sync_incidents_detects_failed_linked_scenario(session: Session) -> None:
    user, project = create_project(session)
    check_run = create_check_run(
        session,
        project=project,
        requested_by_id=user.id,
        status=CheckRunStatus.COMPLETED,
        created_at=datetime(2026, 7, 1, 1, tzinfo=UTC),
    )
    scenario = TestScenario(
        project_id=project.id,
        name="Login flow",
        description=None,
        is_active=True,
    )
    session.add(scenario)
    session.flush()
    scenario_run = ScenarioRun(
        project_id=project.id,
        scenario_id=scenario.id,
        check_run_id=check_run.id,
        requested_by_id=user.id,
        status=ScenarioRunStatus.FAILED.value,
        trigger_source="check_run",
        failure_reason="Expected dashboard element was not found.",
        started_at=datetime(2026, 7, 1, 1, tzinfo=UTC),
        finished_at=datetime(2026, 7, 1, 1, tzinfo=UTC),
    )
    session.add(scenario_run)
    session.commit()

    availability_result, score_result = record_score_for_availability(
        session,
        project=project,
        check_run=check_run,
        is_available=True,
        status_code=200,
        response_time_ms=200,
    )

    incidents.sync_incidents_for_check_run(
        session,
        check_run=check_run,
        project=project,
        availability_result=availability_result,
        lighthouse_result=None,
        score_result=score_result,
    )

    incident = session.scalars(select(Incident)).one()
    assert incident.trigger_type == IncidentTriggerType.CRITICAL_SCENARIO_FAILURE.value
    assert incident.evidence_json["scenario_run_id"] == str(scenario_run.id)
    assert session.scalars(select(Alert)).one().alert_type == AlertType.INCIDENT_OPENED.value


FAILED_AT = datetime(2026, 7, 1, 1, tzinfo=UTC)
NEXT_CHECK_AT = datetime(2026, 7, 1, 7, tzinfo=UTC)


def create_scenario(session: Session, *, project: Project) -> TestScenario:
    scenario = TestScenario(
        project_id=project.id,
        name="Login flow",
        description=None,
        is_active=True,
    )
    session.add(scenario)
    session.commit()
    session.refresh(scenario)
    return scenario


def create_scenario_run(
    session: Session,
    *,
    project: Project,
    scenario: TestScenario,
    requested_by_id: UUID,
    status: ScenarioRunStatus,
    ran_at: datetime,
    check_run: CheckRun | None = None,
) -> ScenarioRun:
    scenario_run = ScenarioRun(
        project_id=project.id,
        scenario_id=scenario.id,
        check_run_id=check_run.id if check_run is not None else None,
        requested_by_id=requested_by_id,
        status=status.value,
        trigger_source="check_run" if check_run is not None else "manual",
        failure_reason=(
            "Expected dashboard element was not found."
            if status == ScenarioRunStatus.FAILED
            else None
        ),
        started_at=ran_at,
        finished_at=ran_at,
        created_at=ran_at,
    )
    session.add(scenario_run)
    session.commit()
    session.refresh(scenario_run)
    return scenario_run


def sync_available_check_run(
    session: Session,
    *,
    project: Project,
    check_run: CheckRun,
) -> tuple[incidents.IncidentSyncResult, ScoreResult]:
    availability_result, score_result = record_score_for_availability(
        session,
        project=project,
        check_run=check_run,
        is_available=True,
        status_code=200,
        response_time_ms=200,
    )
    sync_result = incidents.sync_incidents_for_check_run(
        session,
        check_run=check_run,
        project=project,
        availability_result=availability_result,
        lighthouse_result=None,
        score_result=score_result,
    )
    return sync_result, score_result


def open_scenario_failure_incident(session: Session) -> tuple[User, Project, TestScenario]:
    """시나리오가 실패한 검사를 하나 만들어 시나리오 실패 인시던트를 연다."""
    user, project = create_project(session)
    scenario = create_scenario(session, project=project)
    failed_check_run = create_check_run(
        session,
        project=project,
        requested_by_id=user.id,
        status=CheckRunStatus.COMPLETED,
        created_at=FAILED_AT,
    )
    create_scenario_run(
        session,
        project=project,
        scenario=scenario,
        requested_by_id=user.id,
        status=ScenarioRunStatus.FAILED,
        ran_at=FAILED_AT,
        check_run=failed_check_run,
    )
    sync_available_check_run(session, project=project, check_run=failed_check_run)
    incident = session.scalars(select(Incident)).one()
    assert incident.trigger_type == IncidentTriggerType.CRITICAL_SCENARIO_FAILURE.value
    assert incident.status == IncidentStatus.OPEN.value
    return user, project, scenario


def create_check_run_without_scenarios(
    session: Session,
    *,
    project: Project,
    requested_by_id: UUID,
) -> CheckRun:
    return create_check_run(
        session,
        project=project,
        requested_by_id=requested_by_id,
        status=CheckRunStatus.COMPLETED,
        created_at=NEXT_CHECK_AT,
    )


def alert_types(session: Session) -> list[str]:
    alerts = session.scalars(select(Alert).order_by(Alert.created_at.asc(), Alert.id.asc())).all()
    return [alert.alert_type for alert in alerts]


def test_check_without_scenarios_keeps_scenario_incident_open_while_failure_stands(
    session: Session,
) -> None:
    user, project, _ = open_scenario_failure_incident(session)
    check_run = create_check_run_without_scenarios(
        session,
        project=project,
        requested_by_id=user.id,
    )

    result, score_result = sync_available_check_run(session, project=project, check_run=check_run)

    # 이 검사는 시나리오를 돌리지 않았다. 점수는 마지막 실패 결과를 다시 써서 여전히
    # 위험인데, 그 검사가 인시던트를 '복구'로 닫으면 안 된다.
    assert score_result.deployment_risk == "RISK"
    assert result.resolved_incidents == []
    incident = session.scalars(select(Incident)).one()
    assert incident.status == IncidentStatus.OPEN.value
    assert incident.resolved_check_run_id is None
    assert alert_types(session) == [AlertType.INCIDENT_OPENED.value]


def test_check_without_scenarios_resolves_scenario_incident_after_the_scenario_passed(
    session: Session,
) -> None:
    user, project, scenario = open_scenario_failure_incident(session)
    # 고친 뒤 그 시나리오만 따로 돌려 통과했다(검사에 묶이지 않은 실행).
    create_scenario_run(
        session,
        project=project,
        scenario=scenario,
        requested_by_id=user.id,
        status=ScenarioRunStatus.COMPLETED,
        ran_at=datetime(2026, 7, 1, 3, tzinfo=UTC),
    )
    check_run = create_check_run_without_scenarios(
        session,
        project=project,
        requested_by_id=user.id,
    )

    result, score_result = sync_available_check_run(session, project=project, check_run=check_run)

    assert score_result.deployment_risk == "STABLE"
    assert len(result.resolved_incidents) == 1
    incident = session.scalars(select(Incident)).one()
    assert incident.status == IncidentStatus.RESOLVED.value
    assert incident.resolved_check_run_id == check_run.id
    assert alert_types(session) == [
        AlertType.INCIDENT_OPENED.value,
        AlertType.INCIDENT_RECOVERED.value,
    ]


def test_check_without_scenarios_resolves_scenario_incident_after_scenario_is_deactivated(
    session: Session,
) -> None:
    user, project, scenario = open_scenario_failure_incident(session)
    scenario.is_active = False
    session.commit()
    check_run = create_check_run_without_scenarios(
        session,
        project=project,
        requested_by_id=user.id,
    )

    result, score_result = sync_available_check_run(session, project=project, check_run=check_run)

    # 꺼 둔 시나리오는 어떤 검사도 다시 돌리지 않는다. 그 실패를 붙들고 있으면
    # 인시던트가 영영 닫히지 않는다. 점수도 같은 결과를 읽는다 — 복구 알림이 나간 검사가
    # 여전히 시나리오 실패로 채점되면 안 된다.
    assert len(result.resolved_incidents) == 1
    assert session.scalars(select(Incident)).one().status == IncidentStatus.RESOLVED.value
    assert score_result.deployment_risk == "STABLE"


def test_check_without_scenarios_resolves_scenario_incident_after_scenario_is_deleted(
    session: Session,
) -> None:
    user, project, scenario = open_scenario_failure_incident(session)
    session.delete(scenario)
    session.commit()
    session.expire_all()
    check_run = create_check_run_without_scenarios(
        session,
        project=project,
        requested_by_id=user.id,
    )

    result, _ = sync_available_check_run(session, project=project, check_run=check_run)

    assert len(result.resolved_incidents) == 1
    assert session.scalars(select(Incident)).one().status == IncidentStatus.RESOLVED.value


def test_check_with_passing_linked_scenario_resolves_scenario_incident(session: Session) -> None:
    user, project, scenario = open_scenario_failure_incident(session)
    check_run = create_check_run_without_scenarios(
        session,
        project=project,
        requested_by_id=user.id,
    )
    create_scenario_run(
        session,
        project=project,
        scenario=scenario,
        requested_by_id=user.id,
        status=ScenarioRunStatus.COMPLETED,
        ran_at=NEXT_CHECK_AT,
        check_run=check_run,
    )

    result, _ = sync_available_check_run(session, project=project, check_run=check_run)

    assert len(result.resolved_incidents) == 1
    incident = session.scalars(select(Incident)).one()
    assert incident.status == IncidentStatus.RESOLVED.value
    assert incident.resolved_check_run_id == check_run.id
    assert alert_types(session) == [
        AlertType.INCIDENT_OPENED.value,
        AlertType.INCIDENT_RECOVERED.value,
    ]


def test_check_that_ran_only_some_scenarios_keeps_incident_open_for_one_it_left_out(
    session: Session,
) -> None:
    user, project, _failed_scenario = open_scenario_failure_incident(session)
    other_scenario = create_scenario(session, project=project)
    # 정기 검사는 인증된 호스트 안에서만 움직이는 시나리오만 돌린다. 실패했던 시나리오가
    # 거기서 빠지면, 이 검사에는 다른 시나리오의 통과 결과만 묶인다.
    check_run = create_check_run_without_scenarios(
        session,
        project=project,
        requested_by_id=user.id,
    )
    create_scenario_run(
        session,
        project=project,
        scenario=other_scenario,
        requested_by_id=user.id,
        status=ScenarioRunStatus.COMPLETED,
        ran_at=NEXT_CHECK_AT,
        check_run=check_run,
    )

    result, score_result = sync_available_check_run(session, project=project, check_run=check_run)

    # 실패했던 시나리오는 다시 돌지 않았다. 다른 시나리오가 통과했다고 복구는 아니다.
    assert score_result.deployment_risk == "RISK"
    assert result.resolved_incidents == []
    incident = session.scalars(select(Incident)).one()
    assert incident.status == IncidentStatus.OPEN.value
    assert alert_types(session) == [AlertType.INCIDENT_OPENED.value]


def test_check_without_scenarios_still_resolves_other_incidents(session: Session) -> None:
    user, project = create_project(session)
    scenario = create_scenario(session, project=project)
    down_check_run = create_check_run(
        session,
        project=project,
        requested_by_id=user.id,
        status=CheckRunStatus.FAILED,
        created_at=FAILED_AT,
    )
    create_scenario_run(
        session,
        project=project,
        scenario=scenario,
        requested_by_id=user.id,
        status=ScenarioRunStatus.FAILED,
        ran_at=FAILED_AT,
        check_run=down_check_run,
    )
    down_availability, down_score = record_score_for_availability(
        session,
        project=project,
        check_run=down_check_run,
        is_available=False,
        status_code=None,
        response_time_ms=None,
        failure_reason="Connection timed out.",
    )
    incidents.sync_incidents_for_check_run(
        session,
        check_run=down_check_run,
        project=project,
        availability_result=down_availability,
        lighthouse_result=None,
        score_result=down_score,
    )
    assert {incident.trigger_type for incident in session.scalars(select(Incident))} == {
        IncidentTriggerType.SERVICE_CONNECTION_FAILURE.value,
        IncidentTriggerType.CRITICAL_SCENARIO_FAILURE.value,
    }
    check_run = create_check_run_without_scenarios(
        session,
        project=project,
        requested_by_id=user.id,
    )

    result, _ = sync_available_check_run(session, project=project, check_run=check_run)

    # 연결은 이번 검사가 직접 확인했으니 닫고, 시나리오는 확인한 적이 없으니 둔다.
    assert [incident.trigger_type for incident in result.resolved_incidents] == [
        IncidentTriggerType.SERVICE_CONNECTION_FAILURE.value
    ]
    statuses = {
        incident.trigger_type: incident.status for incident in session.scalars(select(Incident))
    }
    assert statuses == {
        IncidentTriggerType.SERVICE_CONNECTION_FAILURE.value: IncidentStatus.RESOLVED.value,
        IncidentTriggerType.CRITICAL_SCENARIO_FAILURE.value: IncidentStatus.OPEN.value,
    }
