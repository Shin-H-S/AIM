from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from aim_api.config import get_settings
from aim_api.models.alert import (
    Alert,
    AlertChannel,
    AlertStatus,
    AlertType,
    Incident,
    IncidentSeverity,
    IncidentStatus,
    IncidentTriggerType,
)
from aim_api.models.check_run import CheckRun, CheckRunStatus
from aim_api.models.project import Project
from aim_api.models.scanner_result import AvailabilityResult, LighthouseResult, ScoreResult
from aim_api.models.scenario import ScenarioRun, ScenarioRunStatus, TestScenario
from aim_api.models.user import User
from aim_api.services import score_results as score_result_service


@dataclass(frozen=True)
class IncidentTrigger:
    trigger_type: IncidentTriggerType
    severity: IncidentSeverity
    title: str
    summary: str
    evidence: dict[str, Any]


@dataclass(frozen=True)
class IncidentSyncResult:
    opened_incidents: list[Incident]
    resolved_incidents: list[Incident]
    alerts: list[Alert]


def sync_incidents_for_check_run(
    session: Session,
    *,
    check_run: CheckRun,
    project: Project,
    availability_result: AvailabilityResult | None,
    lighthouse_result: LighthouseResult | None,
    score_result: ScoreResult,
) -> IncidentSyncResult:
    active_triggers = evaluate_incident_triggers(
        session,
        check_run=check_run,
        project=project,
        availability_result=availability_result,
        lighthouse_result=lighthouse_result,
        score_result=score_result,
    )
    active_triggers_by_type = {trigger.trigger_type.value: trigger for trigger in active_triggers}
    open_incidents = list_open_incidents(session, project_id=project.id)
    open_incidents_by_type = {incident.trigger_type: incident for incident in open_incidents}

    opened_incidents: list[Incident] = []
    resolved_incidents: list[Incident] = []
    alerts: list[Alert] = []
    now = datetime.now(UTC)

    for trigger in active_triggers:
        existing_incident = open_incidents_by_type.get(trigger.trigger_type.value)
        if existing_incident is not None:
            existing_incident.severity = trigger.severity.value
            existing_incident.title = trigger.title
            existing_incident.summary = trigger.summary
            existing_incident.evidence_json = trigger.evidence
            continue

        incident = Incident(
            project_id=project.id,
            opened_check_run_id=check_run.id,
            trigger_type=trigger.trigger_type.value,
            severity=trigger.severity.value,
            status=IncidentStatus.OPEN.value,
            title=trigger.title,
            summary=trigger.summary,
            evidence_json=trigger.evidence,
            started_at=check_run.finished_at or now,
        )
        session.add(incident)
        session.flush()
        opened_incidents.append(incident)
        alerts.extend(
            create_pending_alerts(
                session,
                project=project,
                incident=incident,
                check_run_id=check_run.id,
                alert_type=AlertType.INCIDENT_OPENED,
            )
        )

    for incident in open_incidents:
        if incident.trigger_type in active_triggers_by_type:
            continue
        if (
            incident.trigger_type == IncidentTriggerType.CRITICAL_SCENARIO_FAILURE.value
            and has_standing_scenario_failure(
                session,
                project_id=project.id,
                check_run_id=check_run.id,
            )
        ):
            # 이번 검사는 시나리오를 돌리지 않았고, 마지막 결과는 여전히 실패다.
            # 복구를 본 적이 없으니 닫지 않는다.
            continue

        incident.status = IncidentStatus.RESOLVED.value
        incident.resolved_check_run_id = check_run.id
        incident.resolved_at = check_run.finished_at or now
        resolved_incidents.append(incident)
        alerts.extend(
            create_pending_alerts(
                session,
                project=project,
                incident=incident,
                check_run_id=check_run.id,
                alert_type=AlertType.INCIDENT_RECOVERED,
            )
        )

    session.commit()
    for incident in [*opened_incidents, *resolved_incidents]:
        session.refresh(incident)
    for alert in alerts:
        session.refresh(alert)

    return IncidentSyncResult(
        opened_incidents=opened_incidents,
        resolved_incidents=resolved_incidents,
        alerts=alerts,
    )


def evaluate_incident_triggers(
    session: Session,
    *,
    check_run: CheckRun,
    project: Project,
    availability_result: AvailabilityResult | None,
    lighthouse_result: LighthouseResult | None,
    score_result: ScoreResult,
) -> list[IncidentTrigger]:
    triggers: list[IncidentTrigger] = []

    if availability_result is not None:
        if is_service_connection_failure(availability_result):
            triggers.append(
                IncidentTrigger(
                    trigger_type=IncidentTriggerType.SERVICE_CONNECTION_FAILURE,
                    severity=IncidentSeverity.RISK,
                    title="서비스 연결 실패",
                    summary=availability_result.failure_reason or "서비스에 연결할 수 없습니다.",
                    evidence={
                        "check_run_id": str(check_run.id),
                        "availability_result_id": str(availability_result.id),
                        "timed_out": availability_result.timed_out,
                        "failure_reason": availability_result.failure_reason,
                    },
                )
            )

        if is_repeated_5xx_response(
            session,
            check_run=check_run,
            availability_result=availability_result,
        ):
            triggers.append(
                IncidentTrigger(
                    trigger_type=IncidentTriggerType.REPEATED_5XX_RESPONSE,
                    severity=IncidentSeverity.RISK,
                    title="5xx 응답 반복 감지",
                    summary="이번 검사와 직전 검사가 연속으로 5xx 응답을 반환했습니다.",
                    evidence={
                        "check_run_id": str(check_run.id),
                        "availability_result_id": str(availability_result.id),
                        "status_code": availability_result.status_code,
                    },
                )
            )

        if (
            availability_result.is_available
            and availability_result.response_time_ms is not None
            and availability_result.response_time_ms > project.response_time_threshold_ms
        ):
            triggers.append(
                IncidentTrigger(
                    trigger_type=IncidentTriggerType.RESPONSE_TIME_ABOVE_THRESHOLD,
                    severity=IncidentSeverity.WARNING,
                    title="응답 시간 임계값 초과",
                    summary=(
                        f"응답 시간 {availability_result.response_time_ms}ms가 설정된 임계값 "
                        f"{project.response_time_threshold_ms}ms를 초과했습니다."
                    ),
                    evidence={
                        "check_run_id": str(check_run.id),
                        "availability_result_id": str(availability_result.id),
                        "response_time_ms": availability_result.response_time_ms,
                        "threshold_ms": project.response_time_threshold_ms,
                    },
                )
            )

    if (
        lighthouse_result is not None
        and lighthouse_result.is_successful
        and lighthouse_result.performance_score is not None
        and lighthouse_result.performance_score < project.quality_score_threshold
    ):
        triggers.append(
            IncidentTrigger(
                trigger_type=IncidentTriggerType.PERFORMANCE_SCORE_BELOW_THRESHOLD,
                severity=IncidentSeverity.WARNING,
                title="성능 점수 임계값 미달",
                summary=(
                    f"성능 점수 {lighthouse_result.performance_score}점이 설정된 임계값 "
                    f"{project.quality_score_threshold}점에 미치지 못했습니다."
                ),
                evidence={
                    "check_run_id": str(check_run.id),
                    "lighthouse_result_id": str(lighthouse_result.id),
                    "performance_score": lighthouse_result.performance_score,
                    "threshold": project.quality_score_threshold,
                },
            )
        )

    failed_scenario_run = get_failed_linked_scenario_run(
        session,
        check_run_id=check_run.id,
    )
    if failed_scenario_run is not None:
        triggers.append(
            IncidentTrigger(
                trigger_type=IncidentTriggerType.CRITICAL_SCENARIO_FAILURE,
                severity=IncidentSeverity.RISK,
                title="핵심 시나리오 실패",
                summary=failed_scenario_run.failure_reason
                or "연결된 핵심 시나리오 실행이 실패했습니다.",
                evidence={
                    "check_run_id": str(check_run.id),
                    "scenario_run_id": str(failed_scenario_run.id),
                    "failure_reason": failed_scenario_run.failure_reason,
                    "deployment_risk": score_result.deployment_risk,
                },
            )
        )

    return triggers


def is_service_connection_failure(availability_result: AvailabilityResult) -> bool:
    return not availability_result.is_available and availability_result.status_code is None


def is_5xx_status(status_code: int | None) -> bool:
    return status_code is not None and 500 <= status_code <= 599


def is_repeated_5xx_response(
    session: Session,
    *,
    check_run: CheckRun,
    availability_result: AvailabilityResult,
) -> bool:
    if not is_5xx_status(availability_result.status_code):
        return False

    previous_availability_result = get_previous_availability_result(
        session,
        project_id=check_run.project_id,
        check_run_id=check_run.id,
    )
    return previous_availability_result is not None and is_5xx_status(
        previous_availability_result.status_code
    )


def get_previous_availability_result(
    session: Session,
    *,
    project_id: UUID,
    check_run_id: UUID,
) -> AvailabilityResult | None:
    current_check_run = session.get(CheckRun, check_run_id)
    if current_check_run is None:
        return None

    terminal_statuses = [
        CheckRunStatus.COMPLETED.value,
        CheckRunStatus.FAILED.value,
        CheckRunStatus.CANCELLED.value,
    ]
    return session.scalar(
        select(AvailabilityResult)
        .join(CheckRun, CheckRun.id == AvailabilityResult.check_run_id)
        .where(
            CheckRun.project_id == project_id,
            CheckRun.id != check_run_id,
            CheckRun.status.in_(terminal_statuses),
            CheckRun.created_at < current_check_run.created_at,
        )
        .order_by(CheckRun.created_at.desc(), CheckRun.id.desc())
        .limit(1)
    )


def get_failed_linked_scenario_run(
    session: Session,
    *,
    check_run_id: UUID,
) -> ScenarioRun | None:
    return session.scalar(
        select(ScenarioRun)
        .where(
            ScenarioRun.check_run_id == check_run_id,
            ScenarioRun.status == ScenarioRunStatus.FAILED.value,
        )
        .order_by(ScenarioRun.finished_at.desc(), ScenarioRun.id.desc())
        .limit(1)
    )


def has_standing_scenario_failure(
    session: Session,
    *,
    project_id: UUID,
    check_run_id: UUID,
) -> bool:
    """이번 검사의 점수가 쓰는 시나리오 결과에, 지금도 켜져 있는 시나리오의 실패가 남아 있는가.

    시나리오를 돌리지 않은 검사(정기 검사의 기본)는 점수를 매길 때 시나리오별 마지막
    결과를 다시 쓴다. 그 결과가 실패인 채라면 이 검사는 복구를 본 적이 없다 — 그런데도
    인시던트를 닫으면 점수는 위험인데 복구 알림이 나간다.

    점수와 같은 근거를 읽으므로, 그사이 시나리오를 따로 돌려 통과했거나 시나리오를
    지웠다면 실패가 남아 있지 않아 닫힌다. 꺼 둔 시나리오의 실패는 세지 않는다 —
    어떤 검사도 그 시나리오를 다시 돌리지 않으니, 붙들고 있으면 영영 닫히지 않는다.
    """
    failed_scenario_ids = {
        scenario_run.scenario_id
        for scenario_run in score_result_service.list_latest_terminal_scenario_runs(
            session,
            project_id=project_id,
            check_run_id=check_run_id,
        )
        if scenario_run.status == ScenarioRunStatus.FAILED.value
    }
    if not failed_scenario_ids:
        return False

    active_failed_scenario_id = session.scalar(
        select(TestScenario.id)
        .where(
            TestScenario.id.in_(failed_scenario_ids),
            TestScenario.is_active.is_(True),
        )
        .limit(1)
    )
    return active_failed_scenario_id is not None


def list_open_incidents(session: Session, *, project_id: UUID) -> list[Incident]:
    return list(
        session.scalars(
            select(Incident)
            .where(
                Incident.project_id == project_id,
                Incident.status == IncidentStatus.OPEN.value,
            )
            .order_by(Incident.started_at.asc(), Incident.id.asc())
        )
    )


def list_incidents(
    session: Session,
    *,
    project_id: UUID,
    limit: int,
    offset: int,
) -> list[Incident]:
    return list(
        session.scalars(
            select(Incident)
            .where(Incident.project_id == project_id)
            .order_by(Incident.started_at.desc(), Incident.id.desc())
            .limit(limit)
            .offset(offset)
        )
    )


def list_alerts(
    session: Session,
    *,
    project_id: UUID,
    limit: int,
    offset: int,
) -> list[Alert]:
    return list(
        session.scalars(
            select(Alert)
            .where(Alert.project_id == project_id)
            .order_by(Alert.created_at.desc(), Alert.id.desc())
            .limit(limit)
            .offset(offset)
        )
    )


def create_pending_alerts(
    session: Session,
    *,
    project: Project,
    incident: Incident,
    check_run_id: UUID,
    alert_type: AlertType,
) -> list[Alert]:
    subject = build_alert_subject(project=project, incident=incident, alert_type=alert_type)
    body = build_alert_body(project=project, incident=incident, alert_type=alert_type)
    alerts: list[Alert] = []

    if project.alert_email_enabled:
        owner_email = get_project_owner_email(session, project=project)
        alerts.append(
            build_pending_alert(
                project=project,
                incident=incident,
                check_run_id=check_run_id,
                alert_type=alert_type,
                channel=AlertChannel.EMAIL,
                recipient_email=project.alert_recipient_email or owner_email,
                subject=subject,
                body=body,
            )
        )

    if project.alert_webhook_url:
        alerts.append(
            build_pending_alert(
                project=project,
                incident=incident,
                check_run_id=check_run_id,
                alert_type=alert_type,
                channel=AlertChannel.WEBHOOK,
                recipient_email=None,
                subject=subject,
                body=body,
            )
        )

    session.add_all(alerts)
    return alerts


def build_pending_alert(
    *,
    project: Project,
    incident: Incident,
    check_run_id: UUID,
    alert_type: AlertType,
    channel: AlertChannel,
    recipient_email: str | None,
    subject: str,
    body: str,
) -> Alert:
    return Alert(
        project_id=project.id,
        incident_id=incident.id,
        check_run_id=check_run_id,
        alert_type=alert_type.value,
        trigger_type=incident.trigger_type,
        channel=channel.value,
        status=AlertStatus.PENDING.value,
        recipient_email=recipient_email,
        subject=subject,
        body=body,
        delivery_attempts=0,
    )


def get_project_owner_email(session: Session, *, project: Project) -> str | None:
    if project.owner_id is None:
        return None

    owner = session.get(User, project.owner_id)
    return owner.email if owner is not None else None


def build_alert_subject(
    *,
    project: Project,
    incident: Incident,
    alert_type: AlertType,
) -> str:
    if alert_type == AlertType.INCIDENT_RECOVERED:
        return f"[AIM] {project.name}: 복구 — {incident.title}"

    return f"[AIM] {project.name}: 장애 발생 — {incident.title}"


SEVERITY_KO = {
    IncidentSeverity.WARNING.value: "주의",
    IncidentSeverity.RISK.value: "위험",
}


def build_alert_body(
    *,
    project: Project,
    incident: Incident,
    alert_type: AlertType,
) -> str:
    if alert_type == AlertType.INCIDENT_RECOVERED:
        resolved_at = incident.resolved_at.isoformat() if incident.resolved_at else "알 수 없음"
        return (
            f"프로젝트: {project.name}\n"
            f"장애: {incident.title}\n"
            f"상태: 해소됨\n"
            f"해소 시각: {resolved_at}\n"
            f"요약: 장애 조건이 더 이상 감지되지 않습니다."
        )

    severity_label = SEVERITY_KO.get(incident.severity, incident.severity)
    return (
        f"프로젝트: {project.name}\n"
        f"장애: {incident.title}\n"
        f"심각도: {severity_label}\n"
        f"상태: 진행 중\n"
        f"시작 시각: {incident.started_at.isoformat()}\n"
        f"요약: {incident.summary}"
    )


def latest_check_run_at_by_project(
    session: Session,
    *,
    project_ids: Sequence[UUID],
) -> dict[UUID, datetime]:
    """프로젝트별 마지막 검사 시각. 검사가 없으면 키 자체가 없다."""
    if not project_ids:
        return {}

    rows = session.execute(
        select(CheckRun.project_id, func.max(CheckRun.created_at))
        .where(CheckRun.project_id.in_(project_ids))
        .group_by(CheckRun.project_id)
    ).all()
    return {project_id: created_at for project_id, created_at in rows}


def is_stale(
    last_checked_at: datetime | None,
    *,
    now: datetime | None = None,
    staleness_days: int | None = None,
) -> bool:
    """이 인시던트가 '지금'이 아니라 '과거'를 말하고 있는가.

    해소는 그 프로젝트의 **다음 검사**가 돌아야만 평가된다
    (sync_incidents_for_check_run). 그래서 검사가 멈춘 프로젝트의 인시던트는
    대상 서비스가 회복돼도 영원히 OPEN으로 남는다 — 사실이 틀린 건 아니지만
    현재 상태처럼 읽히면 곤란하다.

    "마지막으로 확인한 시점"을 기준으로 오래된 것을 구분해, 지금 조치가 필요한
    장애와 버려진 프로젝트의 화석이 같은 숫자로 세어지지 않게 한다.
    """
    if last_checked_at is None:
        # 검사가 한 번도 없으면 확인된 적이 없는 것이다.
        return True

    threshold_days = (
        staleness_days if staleness_days is not None else get_settings().incident_staleness_days
    )
    current_time = now or datetime.now(UTC)
    return (current_time - as_utc(last_checked_at)) > timedelta(days=threshold_days)


def as_utc(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
