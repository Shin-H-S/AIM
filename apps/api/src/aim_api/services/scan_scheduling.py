from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from aim_api.limits import MIN_SCAN_INTERVAL_MINUTES
from aim_api.models.check_run import CheckRun, CheckRunStatus
from aim_api.models.project import Project
from aim_api.models.scenario import ScenarioRun, ScenarioRunStatus, TestScenario, TestStep
from aim_api.schemas.scenario import TestStepAction
from aim_api.services import scenarios as scenario_service
from aim_api.url_validation import has_same_hostname

SCHEDULED_TRIGGER_SOURCE = "scheduled"

# 끝나지 않은 시나리오 실행이 이보다 오래됐으면 버려진 것으로 본다. 시나리오 실행의
# 제한 시간(240초)보다 넉넉히 길어야 하고, 워커가 죽어 RUNNING으로 남은 실행 하나가
# 정기 시나리오를 영영 막지 않을 만큼은 짧아야 한다.
SCHEDULED_SCENARIO_BACKLOG_WINDOW = timedelta(hours=1)

UNFINISHED_SCENARIO_RUN_STATUSES = (
    ScenarioRunStatus.QUEUED.value,
    ScenarioRunStatus.RUNNING.value,
)

# 정기 스캔 스케줄러의 advisory lock 키. 임의의 상수이며, 같은 데이터베이스에서
# 다른 용도로 재사용하지 않기만 하면 된다.
SCHEDULER_ADVISORY_LOCK_KEY = 8_413_207_001

ACTIVE_CHECK_RUN_STATUSES = (
    CheckRunStatus.QUEUED.value,
    CheckRunStatus.RUNNING.value,
    CheckRunStatus.ANALYZING.value,
)


@contextmanager
def scheduler_lock(session: Session) -> Iterator[bool]:
    """정기 스캔 스케줄링을 한 번에 하나만 돌게 만든다.

    "만료된 프로젝트를 읽고 → 검사를 만든다"는 read-then-write라, beat가 둘이면
    같은 프로젝트에 검사가 두 개 생긴다. 지금까지 무사했던 이유는 코드가 아니라
    "beat 1개"라는 배포 형상뿐이었다.

    pg_try_advisory_lock은 기다리지 않고 즉시 실패를 알려준다 — 스케줄러는
    주기적으로 다시 도니까, 잠금을 못 얻으면 이번 회차를 건너뛰는 것이 맞다.
    잠금은 세션 단위라 끝나고 반드시 푼다.
    """
    acquired = bool(
        session.scalar(
            text("SELECT pg_try_advisory_lock(:key)"),
            {"key": SCHEDULER_ADVISORY_LOCK_KEY},
        )
    )

    try:
        yield acquired
    finally:
        if acquired:
            session.execute(
                text("SELECT pg_advisory_unlock(:key)"),
                {"key": SCHEDULER_ADVISORY_LOCK_KEY},
            )
            session.commit()


def as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def get_latest_check_run_created_at_by_project(session: Session) -> dict[UUID, datetime]:
    statement = select(CheckRun.project_id, func.max(CheckRun.created_at)).group_by(
        CheckRun.project_id
    )
    return {project_id: created_at for project_id, created_at in session.execute(statement)}


def get_project_ids_with_active_check_run(session: Session) -> set[UUID]:
    statement = (
        select(CheckRun.project_id).where(CheckRun.status.in_(ACTIVE_CHECK_RUN_STATUSES)).distinct()
    )
    return set(session.scalars(statement))


def effective_scan_interval_minutes(project: Project) -> int:
    """스케줄러가 실제로 쓰는 주기 — 저장된 값이 하한보다 짧으면 하한.

    API는 하한보다 짧은 주기를 받지 않는다. 그래도 하한이 생기기 전에 저장됐거나
    API를 거치지 않고 들어온 값이 있을 수 있어, 그 값을 고쳐 쓰지 않고 읽을 때 보정한다.
    """
    return max(project.scan_interval_minutes, MIN_SCAN_INTERVAL_MINUTES)


def is_project_due(
    project: Project,
    *,
    now: datetime,
    latest_check_run_created_at: datetime | None,
) -> bool:
    if latest_check_run_created_at is None:
        return True

    next_due_at = as_utc(latest_check_run_created_at) + timedelta(
        minutes=effective_scan_interval_minutes(project)
    )
    return next_due_at <= as_utc(now)


def list_due_projects(session: Session, *, now: datetime | None = None) -> list[Project]:
    """Return opted-in verified projects whose scan interval has elapsed with no active run."""
    current_time = now or datetime.now(UTC)
    statement = select(Project).where(
        Project.verified_at.is_not(None),
        Project.owner_id.is_not(None),
        Project.scheduled_scans_enabled.is_(True),
    )
    verified_projects = list(session.scalars(statement))
    if not verified_projects:
        return []

    latest_run_at_by_project = get_latest_check_run_created_at_by_project(session)
    active_project_ids = get_project_ids_with_active_check_run(session)

    return [
        project
        for project in verified_projects
        if project.id not in active_project_ids
        and is_project_due(
            project,
            now=current_time,
            latest_check_run_created_at=latest_run_at_by_project.get(project.id),
        )
    ]


def navigates_within_verified_host(*, service_url: str, navigate_targets: Iterable[str]) -> bool:
    """navigate 단계가 모두 서비스 URL과 같은 호스트로 가는가.

    소유권은 호스트 단위로 확인된다. 반복해서 도는 검사는 그 호스트로만 요청을 보낸다.

    역슬래시가 든 주소는 받지 않는다. 브라우저는 그것을 '/'로 읽으므로
    `https://other.example\\@example.com/`은 other.example로 가는데, 여기서는 그 주소의
    호스트가 example.com으로 읽힌다.
    """
    return all(
        "\\" not in target and has_same_hostname(service_url, target) for target in navigate_targets
    )


def has_recent_unfinished_scenario_runs(
    session: Session,
    *,
    project_id: UUID,
    now: datetime,
) -> bool:
    statement = (
        select(ScenarioRun.id)
        .where(
            ScenarioRun.project_id == project_id,
            ScenarioRun.status.in_(UNFINISHED_SCENARIO_RUN_STATUSES),
            ScenarioRun.created_at > as_utc(now) - SCHEDULED_SCENARIO_BACKLOG_WINDOW,
        )
        .limit(1)
    )
    return session.scalar(statement) is not None


def list_schedulable_scenarios(
    session: Session,
    *,
    project: Project,
    now: datetime | None = None,
) -> list[TestScenario]:
    """이번 정기 검사에 함께 돌릴 시나리오.

    프로젝트가 켰을 때만, 활성 시나리오 가운데 인증된 호스트 안에서만 움직이는 것을 고른다.
    앞선 시나리오 실행이 아직 끝나지 않았으면 이번에는 하나도 붙이지 않는다 — 정기 검사는
    사람이 누르지 않아도 계속 생기므로, 끝나는 속도보다 빨리 쌓이면 큐가 끝없이 자란다.
    """
    if not project.scheduled_scenarios_enabled:
        return []
    if has_recent_unfinished_scenario_runs(
        session,
        project_id=project.id,
        now=now or datetime.now(UTC),
    ):
        return []

    scenarios = scenario_service.list_active_scenarios(session, project_id=project.id)
    if not scenarios:
        return []

    navigate_targets_by_scenario_id: dict[UUID, list[str]] = {}
    navigate_steps = session.execute(
        select(TestStep.scenario_id, TestStep.target).where(
            TestStep.scenario_id.in_([scenario.id for scenario in scenarios]),
            TestStep.action == TestStepAction.NAVIGATE.value,
        )
    )
    for scenario_id, target in navigate_steps:
        navigate_targets_by_scenario_id.setdefault(scenario_id, []).append(target or "")

    return [
        scenario
        for scenario in scenarios
        if navigates_within_verified_host(
            service_url=project.service_url,
            navigate_targets=navigate_targets_by_scenario_id.get(scenario.id, []),
        )
    ]


def create_scheduled_check_run(
    session: Session,
    *,
    project: Project,
    now: datetime | None = None,
) -> CheckRun:
    """정기 검사를 만든다. 함께 돌릴 시나리오가 있으면 그 실행도 같은 트랜잭션에 넣는다.

    검사만 남으면 큐에 들어가지 못한 채 활성으로 남아 이 프로젝트의 다음 정기 검사를 계속
    막는다. 그래서 둘을 한꺼번에 커밋한다 — 시나리오 실행을 만들다 실패하면 검사도 남지
    않고, 다음 회차가 다시 시도한다.
    """
    if project.owner_id is None:
        raise ValueError("Cannot create a scheduled check run without a project owner.")

    scenarios = list_schedulable_scenarios(session, project=project, now=now)
    check_run = CheckRun(
        project_id=project.id,
        requested_by_id=project.owner_id,
        status=CheckRunStatus.QUEUED.value,
        trigger_source=SCHEDULED_TRIGGER_SOURCE,
    )
    session.add(check_run)
    try:
        if scenarios:
            session.flush()
            session.add_all(
                scenario_service.build_scenario_runs_for_check_run(
                    project_id=project.id,
                    check_run_id=check_run.id,
                    requested_by_id=project.owner_id,
                    scenarios=scenarios,
                )
            )
        session.commit()
    except Exception:
        # 만들다 만 검사를 세션에 두지 않는다. 부르는 쪽(스케줄러 잠금)은 나가면서 커밋하므로,
        # 여기서 버리지 않으면 시나리오 실행 없는 검사만 저장된다.
        session.rollback()
        raise
    session.refresh(check_run)
    return check_run
