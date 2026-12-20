import logging
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from aim_api.config import get_settings
from aim_api.database import SessionLocal
from aim_api.models.check_run import CheckRun, CheckRunStatus
from aim_api.models.project import Project
from aim_api.models.scanner_result import AvailabilityResult, LighthouseResult, ScoreResult
from aim_api.models.scenario import ScenarioRun, ScenarioRunStatus, StepResultStatus
from aim_api.services import ai_reports as ai_report_service
from aim_api.services import alert_delivery as alert_delivery_service
from aim_api.services import artifact_retention as artifact_retention_service
from aim_api.services import artifacts as artifact_service
from aim_api.services import check_runs as check_run_service
from aim_api.services import deploy_summaries as deploy_summary_service
from aim_api.services import incidents as incident_service
from aim_api.services import regression_judgments as regression_judgment_service
from aim_api.services import run_comparisons as run_comparison_service
from aim_api.services import scan_queue
from aim_api.services import scan_scheduling as scan_scheduling_service
from aim_api.services import scanner_results as scanner_result_service
from aim_api.services import scenarios as scenario_service
from aim_api.services import score_results as score_result_service
from aim_api.services.scan_queue import (
    DELIVER_EMAIL_ALERTS_TASK_NAME,
    PURGE_EXPIRED_ARTIFACTS_TASK_NAME,
    RUN_AGENT_INVESTIGATION_TASK_NAME,
    RUN_AI_REPORT_TASK_NAME,
    RUN_CHECK_RUN_TASK_NAME,
    RUN_SCENARIO_RUN_TASK_NAME,
    SCHEDULE_CHECK_RUNS_TASK_NAME,
)
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from aim_worker.agent import investigation as agent_investigation_service
from aim_worker.artifacts import (
    CHECK_RUN_DIRECTORY,
    SCENARIO_RUN_DIRECTORY,
    RunDirectory,
    StoredArtifact,
    delete_local_artifact,
    delete_run_directory,
    list_run_directories,
    newest_modification,
    store_binary_artifact,
    store_json_artifact,
)
from aim_worker.availability import scan_http_availability
from aim_worker.celery_app import celery_app
from aim_worker.lighthouse import LighthouseScanResult, run_lighthouse_scan
from aim_worker.playwright_runner import ExecutedStepResult, run_playwright_scenario
from aim_worker.ssl_inspection import inspect_ssl_certificate

SCAN_WORKER_FAILED_REASON = "Scan worker failed."
CHECK_RUN_PROJECT_NOT_FOUND_REASON = "Project for check run was not found."
SCENARIO_WORKER_FAILED_REASON = "Scenario worker failed."
AI_REPORT_GENERATION_FAILED_MESSAGE = "Failed to generate AI report for check run."
AI_REPORT_ENQUEUE_FAILED_MESSAGE = "Failed to enqueue AI report generation task."
INCIDENT_SYNC_FAILED_MESSAGE = "Failed to sync incidents for check run."
EMAIL_ALERT_DELIVERY_FAILED_MESSAGE = "Failed to deliver pending email alerts."
EMAIL_ALERT_DELIVERY_ENQUEUE_FAILED_MESSAGE = "Failed to enqueue email alert delivery task."
SCHEDULED_CHECK_RUN_SCAN_FAILED_MESSAGE = "Failed to schedule due check runs."
SCHEDULED_CHECK_RUN_ENQUEUE_FAILED_REASON = "Scan queue is unavailable."
AGENT_INVESTIGATION_FAILED_MESSAGE = "Failed to run agent investigation for check run."
AGENT_INVESTIGATION_ENQUEUE_FAILED_MESSAGE = "Failed to enqueue agent investigation task."
ARTIFACT_PURGE_FAILED_MESSAGE = "Failed to purge expired artifacts."
ORPHANED_RUN_DIRECTORY_PURGE_FAILED_MESSAGE = "Failed to remove orphaned run directories."
REMEASUREMENT_FAILED_REASON = "Lighthouse remeasurement failed."
REMEASUREMENT_ERROR_MESSAGE = "Performance remeasurement raised an error."
REMEASUREMENT_SKIPPED_MESSAGE = "Skipped performance remeasurement: not enough time left."

CHECK_RUN_SOFT_TIME_LIMIT_SECONDS = 240
CHECK_RUN_TIME_LIMIT_SECONDS = 300
# 재측정이 제한 시간을 다 쓰고 끝나도 결과 저장·채점·경보 판단을 마칠 시간을 남긴다.
REMEASURE_RESERVE_SECONDS = 30
# 이보다 짧게밖에 줄 수 없으면 다시 재지 않는다. 측정 한 번은 보통 13초 안팎이다.
REMEASURE_MIN_TIMEOUT_SECONDS = 45
# 기록이 없는 실행 폴더라도 마지막으로 쓰인 지 이만큼은 지나야 지운다. 실행 행이 방금
# 지워졌어도 그 실행의 작업은 아직 파일을 쓰고 있을 수 있다(작업 제한 시간은 5분).
ORPHANED_RUN_DIRECTORY_GRACE_PERIOD = timedelta(hours=1)
# 실행 폴더 종류마다, 그 폴더 이름(실행 id)이 살아 있는지 물어볼 표.
RUN_MODEL_BY_DIRECTORY: dict[str, type[CheckRun] | type[ScenarioRun]] = {
    CHECK_RUN_DIRECTORY: CheckRun,
    SCENARIO_RUN_DIRECTORY: ScenarioRun,
}
logger = logging.getLogger(__name__)


def store_failure_screenshot_artifact(
    *,
    scenario_run_id: UUID,
    step_order: int,
    payload: bytes | None,
) -> StoredArtifact | None:
    if payload is None:
        return None

    storage_path = f"{SCENARIO_RUN_DIRECTORY}/{scenario_run_id}/steps/{step_order}/failure.png"
    return store_binary_artifact(
        artifact_type="scenario_failure_screenshot",
        storage_path=storage_path,
        content_type="image/png",
        payload=payload,
    )


def record_ai_report_for_terminal_check_run(session: Session, *, check_run_id: UUID) -> None:
    try:
        check_run = check_run_service.get_check_run_by_id(
            session,
            check_run_id=check_run_id,
        )
    except check_run_service.CheckRunNotFoundError:
        return

    if check_run.status not in {
        CheckRunStatus.COMPLETED.value,
        CheckRunStatus.FAILED.value,
    }:
        return

    ai_report_service.generate_and_record_ai_report(
        session,
        check_run_id=check_run_id,
    )


def enqueue_ai_report_generation(*, check_run_id: UUID) -> str:
    return scan_queue.enqueue_ai_report(check_run_id=check_run_id)


def enqueue_email_alert_delivery(*, check_run_id: UUID) -> str:
    return scan_queue.enqueue_email_alert_delivery(check_run_id=check_run_id)


def enqueue_ai_report_for_terminal_check_run(session: Session, *, check_run_id: UUID) -> None:
    try:
        check_run = check_run_service.get_check_run_by_id(
            session,
            check_run_id=check_run_id,
        )
    except check_run_service.CheckRunNotFoundError:
        return

    if check_run.status not in {
        CheckRunStatus.COMPLETED.value,
        CheckRunStatus.FAILED.value,
    }:
        return

    try:
        enqueue_ai_report_generation(check_run_id=check_run_id)
    except scan_queue.ScanQueueUnavailableError:
        logger.exception(
            AI_REPORT_ENQUEUE_FAILED_MESSAGE,
            extra={"check_run_id": str(check_run_id)},
        )


def enqueue_email_alert_delivery_for_check_run(*, check_run_id: UUID) -> None:
    try:
        enqueue_email_alert_delivery(check_run_id=check_run_id)
    except scan_queue.ScanQueueUnavailableError:
        logger.exception(
            EMAIL_ALERT_DELIVERY_ENQUEUE_FAILED_MESSAGE,
            extra={"check_run_id": str(check_run_id)},
        )


def page_links_payload(
    step_result: ExecutedStepResult,
) -> list[dict[str, str]] | None:
    """실패 스텝의 페이지 링크를 저장 형태로 바꾼다.

    실패 스텝은 링크가 하나도 없어도 빈 배열로 남긴다 — "찾아봤지만 없었다"는
    UI 파손을 가리키는 진짜 증거라, "수집하지 않았다"(None)와 구분돼야 한다.
    """
    if step_result.status != StepResultStatus.FAILED:
        return None
    return [{"path": link.path, "text": link.text} for link in step_result.page_links]


def has_pending_linked_scenario_runs(session: Session, *, check_run_id: UUID) -> bool:
    """검사에 묶인 시나리오 중 아직 종결되지 않은 것이 있는지."""
    pending = session.scalar(
        select(ScenarioRun.id)
        .where(
            ScenarioRun.check_run_id == check_run_id,
            ScenarioRun.status.notin_(
                [
                    ScenarioRunStatus.COMPLETED.value,
                    ScenarioRunStatus.FAILED.value,
                    ScenarioRunStatus.CANCELLED.value,
                ]
            ),
        )
        .limit(1)
    )
    return pending is not None


def sync_check_run_incidents(
    session: Session,
    *,
    check_run_id: UUID,
    project: Project,
    availability_result: AvailabilityResult | None,
    lighthouse_result: LighthouseResult | None,
    score_result: ScoreResult,
) -> None:
    try:
        check_run = check_run_service.get_check_run_by_id(
            session,
            check_run_id=check_run_id,
        )
    except check_run_service.CheckRunNotFoundError:
        return

    if check_run.status not in {
        CheckRunStatus.COMPLETED.value,
        CheckRunStatus.FAILED.value,
    }:
        return

    if has_pending_linked_scenario_runs(session, check_run_id=check_run_id):
        # 시나리오가 아직 도는 중이면 '실패 없음'으로 보여 인시던트가 잘못 해소된다.
        # 마지막 시나리오가 끝날 때 재수렴이 이 함수를 다시 부르므로 그때 평가한다.
        return

    try:
        sync_result = incident_service.sync_incidents_for_check_run(
            session,
            check_run=check_run,
            project=project,
            availability_result=availability_result,
            lighthouse_result=lighthouse_result,
            score_result=score_result,
        )
        deploy_summary_alerts = deploy_summary_service.create_deploy_summary_alerts(
            session,
            check_run=check_run,
            project=project,
            score_result=score_result,
        )
        if sync_result.alerts or deploy_summary_alerts:
            enqueue_email_alert_delivery_for_check_run(check_run_id=check_run_id)
        # 인시던트가 새로 열리면 조사 에이전트를 붙인다 — 실패해도 기존
        # 인시던트·알림 흐름에는 영향이 없어야 한다.
        if sync_result.opened_incidents:
            try:
                scan_queue.enqueue_agent_investigation(
                    check_run_id=check_run_id,
                    incident_id=sync_result.opened_incidents[0].id,
                )
            except scan_queue.ScanQueueUnavailableError:
                logger.exception(
                    AGENT_INVESTIGATION_ENQUEUE_FAILED_MESSAGE,
                    extra={"check_run_id": str(check_run_id)},
                )
    except Exception:
        session.rollback()
        logger.exception(
            INCIDENT_SYNC_FAILED_MESSAGE,
            extra={"check_run_id": str(check_run_id), "project_id": str(project.id)},
        )


def enqueue_scheduled_check_run(*, check_run_id: UUID) -> str:
    return scan_queue.enqueue_check_run(check_run_id=check_run_id)


def enqueue_scheduled_scenario_run(*, scenario_run_id: UUID) -> str:
    return scan_queue.enqueue_scenario_run(scenario_run_id=scenario_run_id)


@celery_app.task(  # type: ignore[untyped-decorator]
    name=SCHEDULE_CHECK_RUNS_TASK_NAME,
    soft_time_limit=60,
    time_limit=90,
)
def schedule_due_check_runs() -> dict[str, int]:
    scheduled_count = 0
    enqueue_failed_count = 0
    with SessionLocal() as session, scan_scheduling_service.scheduler_lock(session) as acquired:
        if not acquired:
            # 다른 스케줄러가 이번 회차를 돌고 있다. 주기적으로 다시 오므로
            # 기다리지 않고 넘긴다 — 기다리면 같은 일을 두 번 하게 된다.
            logger.info("Another scheduler holds the lock; skipping this tick.")
            return {
                "due_project_count": 0,
                "scheduled_count": 0,
                "enqueue_failed_count": 0,
            }

        try:
            due_projects = scan_scheduling_service.list_due_projects(session)
        except Exception:
            session.rollback()
            logger.exception(SCHEDULED_CHECK_RUN_SCAN_FAILED_MESSAGE)
            raise

        for project in due_projects:
            try:
                check_run = scan_scheduling_service.create_scheduled_check_run(
                    session,
                    project=project,
                )
            except IntegrityError:
                # 자동 트리거 검사가 이미 활성이다(부분 유니크 인덱스가 거절).
                # 큐를 쌓지 않는 것이 목적이므로 이 프로젝트는 다음 회차에 본다.
                session.rollback()
                logger.info(
                    "Skipped a scheduled check run that is already active.",
                    extra={"project_id": str(project.id)},
                )
                continue

            # 프로젝트가 켰다면 검사와 함께 만들어진 시나리오 실행이 있다. 배포·수동
            # 검사와 같은 작업으로 돌린다.
            scenario_runs = scenario_service.list_scenario_runs_for_check_run(
                session,
                check_run_id=check_run.id,
            )
            try:
                enqueue_scheduled_check_run(check_run_id=check_run.id)
                for scenario_run in scenario_runs:
                    enqueue_scheduled_scenario_run(scenario_run_id=scenario_run.id)
            except scan_queue.ScanQueueUnavailableError:
                enqueue_failed_count += 1
                check_run_service.mark_check_run_failed(
                    session,
                    check_run_id=check_run.id,
                    failure_reason=SCHEDULED_CHECK_RUN_ENQUEUE_FAILED_REASON,
                )
                # 대기 상태로 두면 아직 도는 실행처럼 보여 다음 정기 검사가 시나리오를
                # 건너뛴다. 이미 큐에 들어간 것은 워커가 집어도 실패 상태라 실행하지 않는다.
                for scenario_run in scenario_runs:
                    scenario_service.mark_scenario_run_failed(
                        session,
                        scenario_run_id=scenario_run.id,
                        failure_reason=SCHEDULED_CHECK_RUN_ENQUEUE_FAILED_REASON,
                    )
                logger.exception(
                    SCHEDULED_CHECK_RUN_SCAN_FAILED_MESSAGE,
                    extra={
                        "project_id": str(project.id),
                        "check_run_id": str(check_run.id),
                    },
                )
                continue

            scheduled_count += 1
            logger.info(
                "Scheduled check run enqueued.",
                extra={
                    "project_id": str(project.id),
                    "check_run_id": str(check_run.id),
                    "task_id": str(check_run.id),
                    "scenario_run_count": len(scenario_runs),
                },
            )

    return {
        "due_project_count": scheduled_count + enqueue_failed_count,
        "scheduled_count": scheduled_count,
        "enqueue_failed_count": enqueue_failed_count,
    }


@celery_app.task(  # type: ignore[untyped-decorator]
    name=DELIVER_EMAIL_ALERTS_TASK_NAME,
    soft_time_limit=60,
    time_limit=90,
)
def deliver_pending_email_alerts() -> dict[str, int]:
    # Celery task 이름은 배포 중 큐 호환을 위해 유지한다. email과 webhook 채널을 모두 발송한다.
    with SessionLocal() as session:
        try:
            result = alert_delivery_service.deliver_pending_alerts(session)
        except Exception:
            session.rollback()
            logger.exception(EMAIL_ALERT_DELIVERY_FAILED_MESSAGE)
            raise

    return {
        "sent_count": result.sent_count,
        "failed_count": result.failed_count,
        "skipped_count": result.skipped_count,
    }


def purge_orphaned_run_directories(session: Session, *, now: datetime, limit: int) -> int:
    """기록이 없는 실행 폴더를 지우고 지운 개수를 돌려준다.

    프로젝트나 시나리오를 지우면 그 검사·시나리오 실행의 행과 아티팩트 행은 외래 키를
    따라 함께 지워지지만 파일은 남는다. 아티팩트 행이 없으니 보존 기간 정리도 그 파일을
    찾지 못한다. 여기서는 반대 방향으로 찾는다 — 디스크의 실행 폴더 가운데 실행 행이
    없는 것.

    지우지 않는 것: 실행 행이 있는 폴더, 마지막으로 쓰인 지 유예 시간이 안 된 폴더,
    이름이 실행 id가 아닌 항목(list_run_directories), 그리고 실행 표가 통째로 비어
    있을 때의 그 종류 전체(find_run_ids_without_record).

    지우지 못했거나 확인하지 못한 폴더가 있으면, 할 수 있는 것을 모두 한 뒤에 실패로
    끝낸다. 조용히 넘어가면 지워야 할 파일이 남아 있다는 것을 아무도 모른다. 표가 비어
    확인하지 못한 경우도 여기에 든다 — 복구 도중일 수도 있지만, 그 표의 마지막 행까지
    지워진 뒤라면 남은 폴더는 지워야 할 파일이다. 어느 쪽인지는 운영자가 본다.
    """
    cutoff = now - ORPHANED_RUN_DIRECTORY_GRACE_PERIOD
    deleted_count = 0
    failed_count = 0
    unchecked_count = 0

    for kind, run_model in RUN_MODEL_BY_DIRECTORY.items():
        directories = list_run_directories(kind)
        if not directories:
            continue

        recordless_run_ids = artifact_retention_service.find_run_ids_without_record(
            session,
            run_model=run_model,
            run_ids=[directory.run_id for directory in directories],
        )
        if recordless_run_ids is None:
            waiting_count = count_directories_past_grace(directories, cutoff=cutoff)
            if waiting_count:
                unchecked_count += waiting_count
                logger.warning(
                    "Skipped orphaned run directory cleanup because the run table is empty.",
                    extra={"run_directory": kind, "directory_count": waiting_count},
                )
            continue

        for directory in directories:
            if deleted_count >= limit:
                break
            if directory.run_id not in recordless_run_ids:
                continue

            try:
                if newest_modification(directory.path) > cutoff:
                    continue
                delete_run_directory(directory.path)
            except (OSError, ValueError):
                # ValueError는 delete_run_directory가 경로를 믿지 못해 거절한 것이다.
                failed_count += 1
                logger.exception(
                    "Failed to remove an orphaned run directory.",
                    extra={"run_directory": kind, "run_id": str(directory.run_id)},
                )
                continue

            deleted_count += 1

    logger.info(
        "Removed orphaned run directories.",
        extra={
            "deleted_orphan_directory_count": deleted_count,
            "failed_orphan_directory_count": failed_count,
            "unchecked_orphan_directory_count": unchecked_count,
        },
    )
    problems: list[str] = []
    if failed_count:
        problems.append(f"{failed_count} could not be removed")
    if unchecked_count:
        problems.append(f"{unchecked_count} left in place because their run table is empty")
    if problems:
        raise RuntimeError(f"Orphaned run directories need attention: {'; '.join(problems)}.")

    return deleted_count


def count_directories_past_grace(directories: list[RunDirectory], *, cutoff: datetime) -> int:
    """마지막으로 쓰인 지 유예 시간이 지난 폴더의 수. 시각을 읽지 못한 폴더도 센다."""
    count = 0
    for directory in directories:
        try:
            if newest_modification(directory.path) > cutoff:
                continue
        except OSError:
            pass
        count += 1

    return count


@celery_app.task(  # type: ignore[untyped-decorator]
    name=PURGE_EXPIRED_ARTIFACTS_TASK_NAME,
    soft_time_limit=240,
    time_limit=300,
)
def purge_expired_artifacts() -> dict[str, int]:
    """보존 기간이 지난 아티팩트의 파일과 레코드를 지우고, 기록 없는 실행 폴더를 지운다.

    삭제 순서는 파일 → 레코드다. 반대로 하면 레코드가 사라진 뒤 파일 삭제가
    실패했을 때 그 파일을 다시 찾아낼 방법이 없어 영구 고아가 된다. 이 순서면
    중간에 실패해도 다음 실행이 같은 레코드를 다시 집어 마저 지운다.

    레코드마다 커밋하는 이유도 같다 — 배치 도중 실패해도 이미 지운 파일의
    레코드는 남지 않는다.

    기록 없는 실행 폴더는 그 뒤에 따로 지운다(purge_orphaned_run_directories). 그
    단계가 실패해도 앞에서 지운 것은 이미 커밋돼 있다.
    """
    settings = get_settings()
    policy = artifact_retention_service.ArtifactRetentionPolicy(
        default_days=settings.artifact_retention_days,
        incident_days=settings.artifact_incident_retention_days,
    )

    deleted_file_count = 0
    missing_file_count = 0
    deleted_record_count = 0

    with SessionLocal() as session:
        try:
            expired_artifacts = artifact_retention_service.list_expired_artifacts(
                session,
                now=datetime.now(UTC),
                policy=policy,
                limit=settings.artifact_purge_batch_size,
            )

            for artifact in expired_artifacts:
                artifact_id = artifact.id
                storage_path = artifact.storage_path

                if artifact.storage_backend == "local":
                    if delete_local_artifact(storage_path):
                        deleted_file_count += 1
                    else:
                        missing_file_count += 1

                artifact_retention_service.delete_artifact_record(session, artifact_id=artifact_id)
                deleted_record_count += 1
        except Exception:
            session.rollback()
            logger.exception(ARTIFACT_PURGE_FAILED_MESSAGE)
            raise

    logger.info(
        "Purged expired artifacts.",
        extra={
            "deleted_record_count": deleted_record_count,
            "deleted_file_count": deleted_file_count,
            "missing_file_count": missing_file_count,
        },
    )

    with SessionLocal() as session:
        try:
            deleted_orphan_directory_count = purge_orphaned_run_directories(
                session,
                now=datetime.now(UTC),
                limit=settings.artifact_purge_batch_size,
            )
        except Exception:
            logger.exception(ORPHANED_RUN_DIRECTORY_PURGE_FAILED_MESSAGE)
            raise

    return {
        "deleted_record_count": deleted_record_count,
        "deleted_file_count": deleted_file_count,
        "missing_file_count": missing_file_count,
        "deleted_orphan_directory_count": deleted_orphan_directory_count,
    }


@celery_app.task(  # type: ignore[untyped-decorator]
    name=RUN_AI_REPORT_TASK_NAME,
    soft_time_limit=60,
    time_limit=90,
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_jitter=True,
    max_retries=3,
)
def generate_ai_report(check_run_id: str) -> None:
    parsed_check_run_id = UUID(check_run_id)
    with SessionLocal() as session:
        try:
            record_ai_report_for_terminal_check_run(
                session,
                check_run_id=parsed_check_run_id,
            )
        except Exception:
            session.rollback()
            logger.exception(
                AI_REPORT_GENERATION_FAILED_MESSAGE,
                extra={"check_run_id": str(parsed_check_run_id)},
            )
            raise


@celery_app.task(  # type: ignore[untyped-decorator]
    name=RUN_AGENT_INVESTIGATION_TASK_NAME,
    # 재검사(ACT 도구)가 검사 1회를 폴링으로 기다릴 수 있어 여유를 둔다.
    soft_time_limit=420,
    time_limit=480,
)
def run_agent_investigation(
    check_run_id: str,
    incident_id: str | None = None,
    trigger: str = "incident",
) -> None:
    parsed_check_run_id = UUID(check_run_id)
    parsed_incident_id = UUID(incident_id) if incident_id else None
    with SessionLocal() as session:
        try:
            agent_investigation_service.run_agent_investigation_for_check_run(
                session,
                check_run_id=parsed_check_run_id,
                incident_id=parsed_incident_id,
                trigger=trigger,
            )
        except Exception:
            session.rollback()
            logger.exception(
                AGENT_INVESTIGATION_FAILED_MESSAGE,
                extra={"check_run_id": str(parsed_check_run_id)},
            )
            raise


def monotonic_seconds() -> float:
    return time.monotonic()


def remeasure_timeout_seconds(task_started_at: float) -> int | None:
    """지금 다시 잰다면 줄 수 있는 제한 시간. 검사 작업에 남은 시간이 모자라면 None이다."""
    remaining = (
        CHECK_RUN_SOFT_TIME_LIMIT_SECONDS
        - (monotonic_seconds() - task_started_at)
        - REMEASURE_RESERVE_SECONDS
    )
    if remaining < REMEASURE_MIN_TIMEOUT_SECONDS:
        return None

    return min(get_settings().lighthouse_timeout_seconds, int(remaining))


def build_remeasurement(
    *,
    performance_score: int | None = None,
    largest_contentful_paint_ms: int | None = None,
    total_blocking_time_ms: int | None = None,
    cumulative_layout_shift: float | None = None,
    failure_reason: str | None = None,
) -> dict[str, Any]:
    """`lighthouse_results.performance_remeasurements`에 저장하는 재측정 한 번."""
    return {
        "performance_score": performance_score,
        "largest_contentful_paint_ms": largest_contentful_paint_ms,
        "total_blocking_time_ms": total_blocking_time_ms,
        "cumulative_layout_shift": cumulative_layout_shift,
        "failure_reason": failure_reason,
        "measured_at": datetime.now(UTC).isoformat(),
    }


def measure_performance_again(
    service_url: str,
    *,
    timeout_seconds: int,
    check_run_id: UUID,
) -> dict[str, Any]:
    """Lighthouse를 한 번 더 돌려 저장할 형태로 돌려준다.

    실패한 측정과 측정 중의 오류는 점수 없는 시도로만 남긴다 — 다시 재는 일이 검사를
    실패로 바꾸면 안 된다. 오류의 내용은 저장하지 않고 로그에만 남긴다.
    """
    try:
        result = run_lighthouse_scan(service_url, timeout_seconds=timeout_seconds)
    except Exception:
        logger.exception(REMEASUREMENT_ERROR_MESSAGE, extra={"check_run_id": str(check_run_id)})
        return build_remeasurement(failure_reason=REMEASUREMENT_FAILED_REASON)

    if not result.is_successful:
        return build_remeasurement(
            failure_reason=result.failure_reason or REMEASUREMENT_FAILED_REASON
        )

    return build_remeasurement(
        performance_score=result.performance_score,
        largest_contentful_paint_ms=result.largest_contentful_paint_ms,
        total_blocking_time_ms=result.total_blocking_time_ms,
        cumulative_layout_shift=result.cumulative_layout_shift,
    )


def remeasure_suspected_performance(
    session: Session,
    *,
    project_id: UUID,
    check_run_id: UUID,
    service_url: str,
    first_result: LighthouseScanResult,
    task_started_at: float,
) -> list[dict[str, Any]] | None:
    """웹 성능의 첫 측정이 평소 범위 아래면 그 자리에서 최대 두 번 다시 잰다.

    돌려주는 값은 Lighthouse 결과와 함께 저장할 재측정 목록이다(다시 재지 않았으면 None).
    한 번 튀는 낮은 측정을 회귀로 부르지 않기 위한 것으로, 점수는 첫 측정 그대로다. 더 잴지는
    채점이 판정에 쓰는 것과 같은 규칙이 정한다
    (docs/decisions/0005-confirm-regression-by-remeasuring.md).
    """
    if not first_result.is_successful:
        return None

    history = regression_judgment_service.load_category_history(
        session,
        project_id=project_id,
        check_run_id=check_run_id,
    )[regression_judgment_service.REMEASURED_CATEGORY_KEY]
    # 이력은 읽기만 했으니 여기서 트랜잭션을 닫는다. 열어 둔 채 다시 재면 수십 초 동안 읽은
    # 테이블의 잠금이 남아, 그 사이에 그 테이블을 고치는 마이그레이션이 기다리게 되고
    # 뒤따르는 조회까지 막힌다.
    session.commit()
    remeasurements: list[dict[str, Any]] = []
    while regression_judgment_service.needs_remeasurement(
        history=history,
        first_score=first_result.performance_score,
        attempts=[remeasurement["performance_score"] for remeasurement in remeasurements],
    ):
        timeout_seconds = remeasure_timeout_seconds(task_started_at)
        if timeout_seconds is None:
            logger.info(
                REMEASUREMENT_SKIPPED_MESSAGE,
                extra={"project_id": str(project_id), "check_run_id": str(check_run_id)},
            )
            break

        remeasurements.append(
            measure_performance_again(
                service_url,
                timeout_seconds=timeout_seconds,
                check_run_id=check_run_id,
            )
        )

    return remeasurements or None


def refresh_linked_check_run_score(session: Session, *, scenario_run: ScenarioRun) -> None:
    if scenario_run.check_run_id is None:
        return

    try:
        check_run = check_run_service.get_check_run_by_id(
            session,
            check_run_id=scenario_run.check_run_id,
        )
    except check_run_service.CheckRunNotFoundError:
        return

    project = session.get(Project, check_run.project_id)
    if project is None:
        return

    availability_result = scanner_result_service.get_availability_result(
        session,
        check_run_id=check_run.id,
    )
    if availability_result is None:
        return

    ssl_result = scanner_result_service.get_ssl_result(
        session,
        check_run_id=check_run.id,
    )
    lighthouse_result = scanner_result_service.get_lighthouse_result(
        session,
        check_run_id=check_run.id,
    )
    score_result = score_result_service.record_score_result(
        session,
        check_run_id=check_run.id,
        project=project,
        availability_result=availability_result,
        ssl_result=ssl_result,
        lighthouse_result=lighthouse_result,
    )
    run_comparison_service.record_previous_run_comparison(
        session,
        check_run=check_run,
        current_score_result=score_result,
        current_availability_result=availability_result,
        current_lighthouse_result=lighthouse_result,
    )
    sync_check_run_incidents(
        session,
        check_run_id=check_run.id,
        project=project,
        availability_result=availability_result,
        lighthouse_result=lighthouse_result,
        score_result=score_result,
    )
    enqueue_ai_report_for_terminal_check_run(session, check_run_id=check_run.id)


@celery_app.task(  # type: ignore[untyped-decorator]
    name=RUN_SCENARIO_RUN_TASK_NAME,
    soft_time_limit=180,
    time_limit=240,
)
def run_scenario_run(scenario_run_id: str) -> None:
    parsed_scenario_run_id = UUID(scenario_run_id)
    with SessionLocal() as session:
        try:
            scenario_run = scenario_service.mark_scenario_run_running(
                session,
                scenario_run_id=parsed_scenario_run_id,
            )
        except scenario_service.ScenarioRunNotFoundError:
            return

        if scenario_run.status != ScenarioRunStatus.RUNNING.value:
            return

        steps = scenario_service.list_steps(session, scenario_id=scenario_run.scenario_id)
        # 비밀값은 단계를 가진 시나리오의 프로젝트 것만 쓴다. 실행 기록에 적힌 프로젝트가 아니라
        # 시나리오에서 읽는다.
        scenario_project_id = scenario_service.get_scenario_project_id(
            session,
            scenario_id=scenario_run.scenario_id,
        )
        scenario_service.clear_step_results(
            session,
            scenario_run_id=parsed_scenario_run_id,
        )
        scenario_service.clear_failure_evidence(
            session,
            scenario_run_id=parsed_scenario_run_id,
        )
        try:
            execution_result = run_playwright_scenario(steps, project_id=scenario_project_id)
        except Exception:
            scenario_service.mark_scenario_run_failed(
                session,
                scenario_run_id=parsed_scenario_run_id,
                failure_reason=SCENARIO_WORKER_FAILED_REASON,
            )
            raise

        for step_result in execution_result.step_results:
            failure_screenshot_artifact_id = None
            try:
                stored_screenshot = store_failure_screenshot_artifact(
                    scenario_run_id=parsed_scenario_run_id,
                    step_order=step_result.step_order,
                    payload=step_result.failure_screenshot,
                )
                if stored_screenshot is not None:
                    screenshot_artifact = artifact_service.record_artifact(
                        session,
                        scenario_run_id=parsed_scenario_run_id,
                        artifact_type=stored_screenshot.artifact_type,
                        storage_backend=stored_screenshot.storage_backend,
                        storage_path=stored_screenshot.storage_path,
                        content_type=stored_screenshot.content_type,
                        size_bytes=stored_screenshot.size_bytes,
                        checksum_sha256=stored_screenshot.checksum_sha256,
                    )
                    failure_screenshot_artifact_id = screenshot_artifact.id
            except Exception:
                logger.exception(
                    "Failed to store scenario failure screenshot.",
                    extra={
                        "scenario_run_id": str(parsed_scenario_run_id),
                        "step_order": step_result.step_order,
                    },
                )

            scenario_service.record_step_result(
                session,
                scenario_run_id=parsed_scenario_run_id,
                test_step_id=step_result.test_step_id,
                step_order=step_result.step_order,
                action=step_result.action,
                target=step_result.target,
                status=step_result.status,
                started_at=step_result.started_at,
                finished_at=step_result.finished_at,
                duration_ms=step_result.duration_ms,
                error_message=step_result.error_message,
                failure_screenshot_artifact_id=failure_screenshot_artifact_id,
                page_links=page_links_payload(step_result),
            )

        for console_error in execution_result.console_errors:
            scenario_service.record_console_error(
                session,
                scenario_run_id=parsed_scenario_run_id,
                level=console_error.level,
                message=console_error.message,
                source_url=console_error.source_url,
                line_number=console_error.line_number,
                column_number=console_error.column_number,
            )

        for network_failure in execution_result.network_failures:
            scenario_service.record_network_failure(
                session,
                scenario_run_id=parsed_scenario_run_id,
                request_url=network_failure.request_url,
                method=network_failure.method,
                resource_type=network_failure.resource_type,
                failure_text=network_failure.failure_text,
            )

        if execution_result.is_successful:
            completed_scenario_run = scenario_service.mark_scenario_run_completed(
                session,
                scenario_run_id=parsed_scenario_run_id,
            )
            refresh_linked_check_run_score(session, scenario_run=completed_scenario_run)
            return

        failed_scenario_run = scenario_service.mark_scenario_run_failed(
            session,
            scenario_run_id=parsed_scenario_run_id,
            failure_reason=execution_result.failure_reason or "Scenario failed.",
        )
        refresh_linked_check_run_score(session, scenario_run=failed_scenario_run)


@celery_app.task(  # type: ignore[untyped-decorator]
    name=RUN_CHECK_RUN_TASK_NAME,
    soft_time_limit=CHECK_RUN_SOFT_TIME_LIMIT_SECONDS,
    time_limit=CHECK_RUN_TIME_LIMIT_SECONDS,
)
def run_check_run(check_run_id: str) -> None:
    task_started_at = monotonic_seconds()
    parsed_check_run_id = UUID(check_run_id)
    with SessionLocal() as session:
        try:
            check_run = check_run_service.mark_check_run_running(
                session,
                check_run_id=parsed_check_run_id,
            )
        except check_run_service.CheckRunNotFoundError:
            return

        if check_run.status != CheckRunStatus.RUNNING.value:
            return

        project = session.get(Project, check_run.project_id)
        if project is None:
            check_run_service.mark_check_run_failed(
                session,
                check_run_id=parsed_check_run_id,
                failure_reason=CHECK_RUN_PROJECT_NOT_FOUND_REASON,
            )
            return

        if not project.is_verified:
            # 검사가 큐에서 기다리는 사이 서비스 URL의 호스트가 바뀌면 도메인 인증이
            # 풀린다. 인증하지 않은 호스트로는 요청을 보내지 않는다. 대상 서비스가
            # 실패한 것이 아니라 검사를 하지 않은 것이므로 실패가 아닌 취소로 남긴다.
            logger.warning(
                "Check run cancelled because the project domain is not verified.",
                extra={
                    "project_id": str(project.id),
                    "check_run_id": str(parsed_check_run_id),
                },
            )
            check_run_service.cancel_check_run(
                session,
                project_id=project.id,
                check_run_id=parsed_check_run_id,
            )
            return

        try:
            availability_result = scan_http_availability(project.service_url)
        except Exception:
            check_run_service.mark_check_run_failed(
                session,
                check_run_id=parsed_check_run_id,
                failure_reason=SCAN_WORKER_FAILED_REASON,
            )
            raise

        saved_availability_result = scanner_result_service.record_availability_result(
            session,
            check_run_id=parsed_check_run_id,
            service_url=availability_result.service_url,
            final_url=availability_result.final_url,
            is_available=availability_result.is_available,
            status_code=availability_result.status_code,
            response_time_ms=availability_result.response_time_ms,
            redirect_count=availability_result.redirect_count,
            uses_https=availability_result.uses_https,
            timed_out=availability_result.timed_out,
            failure_reason=availability_result.failure_reason,
        )

        # ssl 검사는 가용성과 무관하게 수행한다. 인증서가 깨지면 가용성 HTTP
        # 요청 자체가 TLS 단계에서 실패하는데, 그때 ssl 검사를 건너뛰면 "ssl
        # 검사가 존재하는 이유인 바로 그 상황"의 증거가 비어 조사가
        # service_down으로 오판한다(2026-07-31 ssl-lab 실험이 잡은 결함).
        # 진짜 다운(TCP 불달)은 검사기가 is_valid=None(판단 불가)으로 구분한다.
        ssl_result = inspect_ssl_certificate(
            availability_result.final_url or project.service_url,
        )
        saved_ssl_result = scanner_result_service.record_ssl_result(
            session,
            check_run_id=parsed_check_run_id,
            service_url=ssl_result.service_url,
            is_applicable=ssl_result.is_applicable,
            is_valid=ssl_result.is_valid,
            expires_at=ssl_result.expires_at,
            days_until_expiration=ssl_result.days_until_expiration,
            failure_reason=ssl_result.failure_reason,
        )

        if availability_result.is_available:
            if ssl_result.is_applicable and ssl_result.is_valid is False:
                score_result = score_result_service.record_score_result(
                    session,
                    check_run_id=parsed_check_run_id,
                    project=project,
                    availability_result=saved_availability_result,
                    ssl_result=saved_ssl_result,
                    lighthouse_result=None,
                )
                run_comparison_service.record_previous_run_comparison(
                    session,
                    check_run=check_run,
                    current_score_result=score_result,
                    current_availability_result=saved_availability_result,
                    current_lighthouse_result=None,
                )
                terminal_check_run = check_run_service.mark_check_run_failed(
                    session,
                    check_run_id=parsed_check_run_id,
                    failure_reason=ssl_result.failure_reason or "SSL certificate is invalid.",
                )
                sync_check_run_incidents(
                    session,
                    check_run_id=terminal_check_run.id,
                    project=project,
                    availability_result=saved_availability_result,
                    lighthouse_result=None,
                    score_result=score_result,
                )
                enqueue_ai_report_for_terminal_check_run(
                    session,
                    check_run_id=parsed_check_run_id,
                )
                return

            check_run_service.mark_check_run_analyzing(
                session,
                check_run_id=parsed_check_run_id,
            )
            try:
                lighthouse_target_url = availability_result.final_url or project.service_url
                lighthouse_result = run_lighthouse_scan(lighthouse_target_url)
                # 첫 측정과 다시 잰 값은 아래에서 한 번에 저장한다. 그 전까지는 Lighthouse
                # 결과가 아직 없는 검사라, 다시 재는 동안 연결된 시나리오가 끝나 채점돼도
                # 첫 측정만 반영된 중간 상태가 생기지 않는다.
                performance_remeasurements = remeasure_suspected_performance(
                    session,
                    project_id=project.id,
                    check_run_id=parsed_check_run_id,
                    service_url=lighthouse_target_url,
                    first_result=lighthouse_result,
                    task_started_at=task_started_at,
                )
                raw_json_artifact_id = None
                if lighthouse_result.raw_json is not None:
                    stored_artifact = store_json_artifact(
                        check_run_id=parsed_check_run_id,
                        artifact_type="lighthouse_raw_json",
                        payload=lighthouse_result.raw_json,
                        relative_path="lighthouse/raw.json",
                    )
                    raw_json_artifact = artifact_service.record_artifact(
                        session,
                        check_run_id=parsed_check_run_id,
                        artifact_type=stored_artifact.artifact_type,
                        storage_backend=stored_artifact.storage_backend,
                        storage_path=stored_artifact.storage_path,
                        content_type=stored_artifact.content_type,
                        size_bytes=stored_artifact.size_bytes,
                        checksum_sha256=stored_artifact.checksum_sha256,
                    )
                    raw_json_artifact_id = raw_json_artifact.id

                saved_lighthouse_result = scanner_result_service.record_lighthouse_result(
                    session,
                    check_run_id=parsed_check_run_id,
                    service_url=lighthouse_result.service_url,
                    is_successful=lighthouse_result.is_successful,
                    performance_score=lighthouse_result.performance_score,
                    accessibility_score=lighthouse_result.accessibility_score,
                    seo_score=lighthouse_result.seo_score,
                    best_practices_score=lighthouse_result.best_practices_score,
                    largest_contentful_paint_ms=lighthouse_result.largest_contentful_paint_ms,
                    cumulative_layout_shift=lighthouse_result.cumulative_layout_shift,
                    total_blocking_time_ms=lighthouse_result.total_blocking_time_ms,
                    raw_json_artifact_id=raw_json_artifact_id,
                    failure_reason=lighthouse_result.failure_reason,
                    top_audits=lighthouse_result.top_audits,
                    performance_remeasurements=performance_remeasurements,
                )
            except Exception:
                check_run_service.mark_check_run_failed(
                    session,
                    check_run_id=parsed_check_run_id,
                    failure_reason=SCAN_WORKER_FAILED_REASON,
                )
                raise

            score_result = score_result_service.record_score_result(
                session,
                check_run_id=parsed_check_run_id,
                project=project,
                availability_result=saved_availability_result,
                ssl_result=saved_ssl_result,
                lighthouse_result=saved_lighthouse_result,
            )
            run_comparison_service.record_previous_run_comparison(
                session,
                check_run=check_run,
                current_score_result=score_result,
                current_availability_result=saved_availability_result,
                current_lighthouse_result=saved_lighthouse_result,
            )
            if not lighthouse_result.is_successful:
                terminal_check_run = check_run_service.mark_check_run_failed(
                    session,
                    check_run_id=parsed_check_run_id,
                    failure_reason=lighthouse_result.failure_reason or "Lighthouse scan failed.",
                )
                sync_check_run_incidents(
                    session,
                    check_run_id=terminal_check_run.id,
                    project=project,
                    availability_result=saved_availability_result,
                    lighthouse_result=saved_lighthouse_result,
                    score_result=score_result,
                )
                enqueue_ai_report_for_terminal_check_run(
                    session,
                    check_run_id=parsed_check_run_id,
                )
                return

            terminal_check_run = check_run_service.mark_check_run_completed(
                session,
                check_run_id=parsed_check_run_id,
            )
            sync_check_run_incidents(
                session,
                check_run_id=terminal_check_run.id,
                project=project,
                availability_result=saved_availability_result,
                lighthouse_result=saved_lighthouse_result,
                score_result=score_result,
            )
            enqueue_ai_report_for_terminal_check_run(
                session,
                check_run_id=parsed_check_run_id,
            )
            return

        failure_reason = availability_result.failure_reason or "Service is unavailable."
        score_result = score_result_service.record_score_result(
            session,
            check_run_id=parsed_check_run_id,
            project=project,
            availability_result=saved_availability_result,
            # 불달이어도 ssl 증거는 넘긴다 — 인증서 문제로 불달이 된 경우
            # 조사·리포트가 진짜 원인(ssl)을 볼 수 있어야 한다.
            ssl_result=saved_ssl_result,
            lighthouse_result=None,
        )
        run_comparison_service.record_previous_run_comparison(
            session,
            check_run=check_run,
            current_score_result=score_result,
            current_availability_result=saved_availability_result,
            current_lighthouse_result=None,
        )
        terminal_check_run = check_run_service.mark_check_run_failed(
            session,
            check_run_id=parsed_check_run_id,
            failure_reason=failure_reason,
        )
        sync_check_run_incidents(
            session,
            check_run_id=terminal_check_run.id,
            project=project,
            availability_result=saved_availability_result,
            lighthouse_result=None,
            score_result=score_result,
        )
        enqueue_ai_report_for_terminal_check_run(
            session,
            check_run_id=parsed_check_run_id,
        )
