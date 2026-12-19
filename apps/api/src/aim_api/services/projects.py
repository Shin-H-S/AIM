import logging
from uuid import UUID

from pydantic import HttpUrl
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from aim_api.limits import MAX_PROJECTS_PER_USER
from aim_api.models.check_run import CheckRun, CheckRunStatus
from aim_api.models.project import Project
from aim_api.models.scanner_result import ScoreResult
from aim_api.models.user import User
from aim_api.schemas.project import ProjectCreate, ProjectUpdate
from aim_api.url_validation import has_same_hostname, validate_service_url

logger = logging.getLogger(__name__)


def validated_webhook_url(url: HttpUrl | None) -> str | None:
    if url is None:
        return None

    normalized = str(url)
    validate_service_url(normalized)
    return normalized


BASELINE_ELIGIBLE_STATUSES = (
    CheckRunStatus.COMPLETED.value,
    CheckRunStatus.FAILED.value,
    CheckRunStatus.CANCELLED.value,
)


class ProjectNotFoundError(Exception):
    """Raised when a project does not exist."""


class ProjectLimitReachedError(Exception):
    """Raised when the account already owns the maximum number of projects."""


class BaselineCheckRunNotFoundError(Exception):
    """Raised when the requested baseline check run does not exist for the project."""


class BaselineCheckRunNotComparableError(Exception):
    """Raised when a check run cannot serve as a baseline (not terminal or no score)."""


def lock_owner_row(session: Session, owner_id: UUID) -> None:
    """같은 계정의 프로젝트 생성을 한 줄로 세운다.

    상한은 "세고, 모자라면 넣는다"로 지킨다. 세는 것과 넣는 것 사이에 같은 계정의
    다른 생성이 끼어들면 둘 다 한 자리가 남았다고 보고 둘 다 넣는다. 계정 행을
    잡으면 뒤에 온 요청은 앞 요청이 커밋한 뒤의 개수를 센다.

    FOR NO KEY UPDATE로 잡는다. 사용자 행을 가리키는 다른 쓰기(검사 실행의
    requested_by_id 등)가 거는 FOR KEY SHARE와는 부딪히지 않는다.
    """
    session.execute(select(User.id).where(User.id == owner_id).with_for_update(key_share=True))


def count_projects(session: Session, *, owner_id: UUID) -> int:
    statement = select(func.count()).select_from(Project).where(Project.owner_id == owner_id)
    return session.scalar(statement) or 0


def create_project(session: Session, *, owner_id: UUID, payload: ProjectCreate) -> Project:
    # 주소 확인은 DNS를 조회한다. 행 잠금을 쥔 채 네트워크를 기다리지 않도록 먼저 끝낸다.
    validate_service_url(str(payload.service_url))
    alert_webhook_url = validated_webhook_url(payload.alert_webhook_url)

    lock_owner_row(session, owner_id)
    if count_projects(session, owner_id=owner_id) >= MAX_PROJECTS_PER_USER:
        raise ProjectLimitReachedError

    project = Project(
        owner_id=owner_id,
        name=payload.name,
        service_url=str(payload.service_url),
        description=payload.description,
        environment=payload.environment.value,
        scoring_preset=payload.scoring_preset.value,
        scan_interval_minutes=payload.scan_interval_minutes,
        scheduled_scans_enabled=payload.scheduled_scans_enabled,
        scheduled_scenarios_enabled=payload.scheduled_scenarios_enabled,
        response_time_threshold_ms=payload.response_time_threshold_ms,
        quality_score_threshold=payload.quality_score_threshold,
        alert_email_enabled=payload.alert_email_enabled,
        alert_recipient_email=str(payload.alert_recipient_email)
        if payload.alert_recipient_email is not None
        else None,
        alert_webhook_url=alert_webhook_url,
    )
    session.add(project)
    session.commit()
    session.refresh(project)
    return project


def list_projects(session: Session, *, owner_id: UUID, limit: int, offset: int) -> list[Project]:
    statement = (
        select(Project)
        .where(Project.owner_id == owner_id)
        .order_by(Project.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(session.scalars(statement))


def get_project(session: Session, *, owner_id: UUID, project_id: UUID) -> Project:
    statement = select(Project).where(Project.id == project_id, Project.owner_id == owner_id)
    project = session.scalar(statement)
    if project is None:
        raise ProjectNotFoundError

    return project


def lock_project_row(session: Session, project: Project) -> None:
    """프로젝트 행을 잠그고 최신 값으로 다시 읽는다.

    서비스 URL 변경과 도메인 인증 확인은 둘 다 "지금의 URL과 인증 상태"를 읽고
    그 판단으로 쓴다. 한쪽이 읽고 쓰는 사이에 다른 쪽이 커밋하면 새 호스트에 옛
    호스트의 인증이 남는다 — 인증하지 않은 호스트로 검사가 나가는 상태다. 두
    흐름 모두 판단 직전에 이 잠금을 잡아 서로를 기다리게 한다.

    아직 flush하지 않은 변경은 다시 읽으면서 사라지므로 다른 필드를 고치기 전에
    부른다. 외래 키가 참조하는 열은 바꾸지 않으니 FOR NO KEY UPDATE로 잡아, 같은
    프로젝트에 검사 기록이 쌓이는 것은 막지 않는다.
    """
    session.refresh(project, with_for_update={"key_share": True})


def change_service_url(session: Session, *, project: Project, new_service_url: str) -> None:
    lock_project_row(session, project)
    if project.is_verified and not has_same_hostname(project.service_url, new_service_url):
        # 소유권은 호스트 단위로 증명된다 — 다른 호스트로 옮기면 그 증명은 더 이상
        # 유효하지 않다. 토큰은 그대로 두어, 새 호스트에 같은 태그가 있으면 다시
        # 확인만 하면 된다.
        project.verified_at = None
        logger.info(
            "Domain verification reset because the service URL moved to another host.",
            extra={"project_id": str(project.id)},
        )
    project.service_url = new_service_url


def update_project(
    session: Session,
    *,
    owner_id: UUID,
    project_id: UUID,
    payload: ProjectUpdate,
) -> Project:
    project = get_project(session, owner_id=owner_id, project_id=project_id)
    updated_fields = payload.model_fields_set

    # DNS를 확인하는 검증은 행을 잠그기 전에 끝낸다 — 잠금을 쥔 채 네트워크를
    # 기다리지 않는다.
    new_service_url: str | None = None
    if "service_url" in updated_fields and payload.service_url is not None:
        new_service_url = str(payload.service_url)
        validate_service_url(new_service_url)
    new_alert_webhook_url = (
        validated_webhook_url(payload.alert_webhook_url)
        if "alert_webhook_url" in updated_fields
        else None
    )

    # 서비스 URL은 다른 필드보다 먼저 바꾼다 — 행을 잠그며 다시 읽기 때문이다.
    if new_service_url is not None:
        change_service_url(session, project=project, new_service_url=new_service_url)
    if "name" in updated_fields and payload.name is not None:
        project.name = payload.name
    if "description" in updated_fields:
        project.description = payload.description
    if "environment" in updated_fields and payload.environment is not None:
        project.environment = payload.environment.value
    if "scoring_preset" in updated_fields and payload.scoring_preset is not None:
        project.scoring_preset = payload.scoring_preset.value
    if "scan_interval_minutes" in updated_fields and payload.scan_interval_minutes is not None:
        project.scan_interval_minutes = payload.scan_interval_minutes
    if "scheduled_scans_enabled" in updated_fields and payload.scheduled_scans_enabled is not None:
        project.scheduled_scans_enabled = payload.scheduled_scans_enabled
    if (
        "scheduled_scenarios_enabled" in updated_fields
        and payload.scheduled_scenarios_enabled is not None
    ):
        project.scheduled_scenarios_enabled = payload.scheduled_scenarios_enabled
    if (
        "response_time_threshold_ms" in updated_fields
        and payload.response_time_threshold_ms is not None
    ):
        project.response_time_threshold_ms = payload.response_time_threshold_ms
    if "quality_score_threshold" in updated_fields and payload.quality_score_threshold is not None:
        project.quality_score_threshold = payload.quality_score_threshold
    if "alert_email_enabled" in updated_fields and payload.alert_email_enabled is not None:
        project.alert_email_enabled = payload.alert_email_enabled
    if "alert_recipient_email" in updated_fields:
        project.alert_recipient_email = (
            str(payload.alert_recipient_email)
            if payload.alert_recipient_email is not None
            else None
        )
    if "alert_webhook_url" in updated_fields:
        project.alert_webhook_url = new_alert_webhook_url

    session.commit()
    session.refresh(project)
    return project


def delete_project(session: Session, *, owner_id: UUID, project_id: UUID) -> None:
    project = get_project(session, owner_id=owner_id, project_id=project_id)
    session.delete(project)
    session.commit()


def set_baseline_check_run(
    session: Session,
    *,
    project: Project,
    check_run_id: UUID,
) -> Project:
    check_run = session.get(CheckRun, check_run_id)
    if check_run is None or check_run.project_id != project.id:
        raise BaselineCheckRunNotFoundError

    if check_run.status not in BASELINE_ELIGIBLE_STATUSES:
        raise BaselineCheckRunNotComparableError

    score_result = session.scalar(
        select(ScoreResult).where(ScoreResult.check_run_id == check_run.id)
    )
    if score_result is None:
        raise BaselineCheckRunNotComparableError

    project.baseline_check_run_id = check_run.id
    session.commit()
    session.refresh(project)
    return project


def clear_baseline_check_run(session: Session, *, project: Project) -> Project:
    project.baseline_check_run_id = None
    session.commit()
    session.refresh(project)
    return project
