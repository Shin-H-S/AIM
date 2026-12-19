"""계정 삭제 절차(docs/deployment/account-deletion.md)가 기대는 사실.

그 절차는 운영자가 사용자 행 하나를 지우는 SQL 한 문장이다. 계정에 딸린 모든 행이
함께 사라지는지는 모델이 아니라 마이그레이션이 만든 외래 키에 달려 있으므로, 실제
PostgreSQL 스키마에서 확인한다.
"""

from datetime import UTC, datetime
from uuid import uuid4

from aim_api.database import Base
from aim_api.models.agent_investigation import AgentInvestigation
from aim_api.models.ai_report import AIReport
from aim_api.models.alert import (
    Alert,
    AlertChannel,
    AlertType,
    Incident,
    IncidentSeverity,
    IncidentStatus,
    IncidentTriggerType,
)
from aim_api.models.check_run import CheckRun, CheckRunStatus
from aim_api.models.email_verification_token import EmailVerificationToken
from aim_api.models.password_reset_token import PasswordResetToken
from aim_api.models.project import Project
from aim_api.models.project_api_token import ProjectApiToken
from aim_api.models.scanner_result import (
    Artifact,
    AvailabilityResult,
    LighthouseResult,
    RunComparison,
    ScoreResult,
    SslResult,
)
from aim_api.models.scenario import (
    ConsoleError,
    NetworkFailure,
    ScenarioRun,
    ScenarioRunStatus,
    StepResult,
    StepResultStatus,
    TestScenario,
    TestStep,
)
from aim_api.models.user import User
from sqlalchemy import text
from sqlalchemy.orm import Session

NOW = datetime(2026, 12, 19, 9, 0, tzinfo=UTC)
SERVICE_URL = "https://example.com"

# 계정 삭제 절차가 실행하는 문장 그대로다. ORM의 삭제는 쓰지 않는다 — ORM이 대신
# 지워 주면 데이터베이스가 스스로 지우는지를 볼 수 없다.
DELETE_ACCOUNT = text("DELETE FROM users WHERE id = :user_id")


def row_counts(session: Session) -> dict[str, int]:
    return {
        table.name: session.execute(text(f'SELECT count(*) FROM "{table.name}"')).scalar_one()
        for table in Base.metadata.sorted_tables
    }


def populate_account(session: Session, *, email: str) -> User:
    """계정 하나에 딸릴 수 있는 행을 모든 표에 하나 이상 만든다.

    선택 연결(해소한 검사, 조사에 평가를 남긴 사용자, 실패 화면 캡처 등)도 모두 채운다.
    삭제가 막히는 일은 그런 연결에서 생기기 때문이다.
    """
    user = User(email=email, password_hash="not-a-real-hash", email_verified_at=NOW)
    session.add(user)
    session.flush()
    session.add_all(
        [
            EmailVerificationToken(user_id=user.id, token_hash=uuid4().hex, expires_at=NOW),
            PasswordResetToken(user_id=user.id, token_hash=uuid4().hex, expires_at=NOW),
        ]
    )

    project = Project(owner_id=user.id, name="Account deletion", service_url=SERVICE_URL)
    session.add(project)
    session.flush()
    session.add(ProjectApiToken(project_id=project.id, token_hash=uuid4().hex, name="deploy"))

    baseline_run = CheckRun(
        project_id=project.id,
        requested_by_id=user.id,
        status=CheckRunStatus.COMPLETED.value,
    )
    check_run = CheckRun(
        project_id=project.id,
        requested_by_id=user.id,
        status=CheckRunStatus.FAILED.value,
    )
    recheck_run = CheckRun(
        project_id=project.id,
        requested_by_id=user.id,
        status=CheckRunStatus.COMPLETED.value,
    )
    session.add_all([baseline_run, check_run, recheck_run])
    session.flush()
    project.baseline_check_run_id = baseline_run.id

    scenario = TestScenario(project_id=project.id, name="Login")
    session.add(scenario)
    session.flush()
    step = TestStep(scenario_id=scenario.id, step_order=1, action="navigate", target=SERVICE_URL)
    scenario_run = ScenarioRun(
        project_id=project.id,
        scenario_id=scenario.id,
        requested_by_id=user.id,
        check_run_id=check_run.id,
        status=ScenarioRunStatus.FAILED.value,
    )
    session.add_all([step, scenario_run])
    session.flush()

    lighthouse_json = Artifact(
        check_run_id=check_run.id,
        artifact_type="lighthouse_json",
        storage_backend="local",
        storage_path=f"check-runs/{check_run.id}/lighthouse.json",
        content_type="application/json",
        size_bytes=2,
        checksum_sha256="0" * 64,
    )
    screenshot = Artifact(
        scenario_run_id=scenario_run.id,
        artifact_type="failure_screenshot",
        storage_backend="local",
        storage_path=f"scenario-runs/{scenario_run.id}/step-1.png",
        content_type="image/png",
        size_bytes=2,
        checksum_sha256="0" * 64,
    )
    session.add_all([lighthouse_json, screenshot])
    session.flush()

    incident = Incident(
        project_id=project.id,
        opened_check_run_id=check_run.id,
        resolved_check_run_id=recheck_run.id,
        trigger_type=IncidentTriggerType.CRITICAL_SCENARIO_FAILURE.value,
        severity=IncidentSeverity.RISK.value,
        status=IncidentStatus.RESOLVED.value,
        resolved_at=NOW,
        title="Login scenario failed",
        summary="Step 1 failed.",
    )
    session.add(incident)
    session.flush()

    session.add_all(
        [
            AvailabilityResult(
                check_run_id=check_run.id,
                service_url=SERVICE_URL,
                is_available=True,
                uses_https=True,
            ),
            SslResult(check_run_id=check_run.id, service_url=SERVICE_URL, is_applicable=True),
            LighthouseResult(
                check_run_id=check_run.id,
                service_url=SERVICE_URL,
                is_successful=True,
                raw_json_artifact_id=lighthouse_json.id,
            ),
            ScoreResult(
                check_run_id=check_run.id,
                overall_score=40,
                evaluated_weight=100,
                grade="F",
                deployment_risk="RISK",
                scoring_version="test",
            ),
            RunComparison(
                check_run_id=check_run.id,
                baseline_check_run_id=baseline_run.id,
                comparison_type="previous",
                deployment_risk_changed=True,
                summary="Worse than the previous run.",
            ),
            AIReport(
                check_run_id=check_run.id,
                schema_version="test",
                input_schema_version="test",
                summary="The login scenario failed.",
                overall_score=40,
                grade="F",
                deployment_risk="RISK",
                report_json={},
                generated_at=NOW,
            ),
            StepResult(
                scenario_run_id=scenario_run.id,
                test_step_id=step.id,
                step_order=1,
                action="navigate",
                status=StepResultStatus.FAILED.value,
                failure_screenshot_artifact_id=screenshot.id,
            ),
            ConsoleError(scenario_run_id=scenario_run.id, level="error", message="boom"),
            NetworkFailure(
                scenario_run_id=scenario_run.id,
                request_url=f"{SERVICE_URL}/api",
                method="GET",
            ),
            Alert(
                project_id=project.id,
                incident_id=incident.id,
                check_run_id=check_run.id,
                alert_type=AlertType.INCIDENT_OPENED.value,
                trigger_type=IncidentTriggerType.CRITICAL_SCENARIO_FAILURE.value,
                channel=AlertChannel.EMAIL.value,
                recipient_email=email,
                subject="Incident opened",
                body="Login scenario failed.",
            ),
            AgentInvestigation(
                project_id=project.id,
                check_run_id=check_run.id,
                incident_id=incident.id,
                recheck_check_run_id=recheck_run.id,
                feedback_by_id=user.id,
                feedback_verdict="accurate",
                trigger="incident",
                root_cause="service_down",
                confidence="high",
                summary="The service was down.",
                recommendation="Check the server.",
                generator="rules",
                duration_ms=1,
            ),
        ]
    )
    session.commit()
    return user


def test_deleting_the_user_row_removes_every_row_of_the_account(session: Session) -> None:
    user = populate_account(session, email="leaving@example.com")
    before = row_counts(session)
    # 표가 새로 생겼는데 여기서 채우지 않으면, 그 표가 계정 삭제 때 어떻게 되는지를
    # 아무도 확인하지 않은 것이다. 그때 이 줄이 실패한다.
    assert [name for name, count in before.items() if count == 0] == []

    session.execute(DELETE_ACCOUNT, {"user_id": user.id})
    session.commit()

    assert {name: count for name, count in row_counts(session).items() if count != 0} == {}


def test_deleting_the_user_row_leaves_other_accounts_untouched(session: Session) -> None:
    populate_account(session, email="staying@example.com")
    kept = row_counts(session)
    leaving = populate_account(session, email="leaving@example.com")

    session.execute(DELETE_ACCOUNT, {"user_id": leaving.id})
    session.commit()

    assert row_counts(session) == kept
