from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from aim_api.models.check_run import CheckRun, CheckRunStatus
from aim_api.models.project import Project
from aim_api.models.scenario import ScenarioRun, ScenarioRunStatus, TestScenario, TestStep
from aim_api.models.user import User
from aim_api.schemas.project import ProjectUpdate
from aim_api.services import projects as project_service
from aim_api.services import scan_scheduling
from aim_api.services import scenarios as scenario_service
from pydantic import HttpUrl
from sqlalchemy import select
from sqlalchemy.orm import Session

NOW = datetime(2026, 7, 4, 12, 0, 0, tzinfo=UTC)


def create_user(session: Session) -> User:
    user = User(email=f"{uuid4()}@example.com", password_hash="hashed-password")
    session.add(user)
    session.flush()
    return user


def create_project(
    session: Session,
    *,
    is_verified: bool = True,
    has_owner: bool = True,
    scan_interval_minutes: int = 60,
    scheduled_scans_enabled: bool = True,
    scheduled_scenarios_enabled: bool = False,
) -> Project:
    owner_id = create_user(session).id if has_owner else None
    project = Project(
        owner_id=owner_id,
        name="AIM Website",
        service_url="https://example.com",
        verified_at=NOW - timedelta(days=1) if is_verified else None,
        environment="production",
        scan_interval_minutes=scan_interval_minutes,
        scheduled_scans_enabled=scheduled_scans_enabled,
        scheduled_scenarios_enabled=scheduled_scenarios_enabled,
    )
    session.add(project)
    session.commit()
    session.refresh(project)
    return project


def create_check_run(
    session: Session,
    *,
    project: Project,
    status: CheckRunStatus,
    created_at: datetime,
) -> CheckRun:
    requested_by_id = project.owner_id or create_user(session).id
    check_run = CheckRun(
        project_id=project.id,
        requested_by_id=requested_by_id,
        status=status.value,
        trigger_source="manual",
        queued_at=created_at,
        created_at=created_at,
    )
    session.add(check_run)
    session.commit()
    session.refresh(check_run)
    return check_run


def list_due_project_ids(session: Session) -> list[object]:
    return [project.id for project in scan_scheduling.list_due_projects(session, now=NOW)]


def test_verified_project_without_check_runs_is_due(session: Session) -> None:
    project = create_project(session)

    assert list_due_project_ids(session) == [project.id]


def test_project_without_opt_in_is_not_due(session: Session) -> None:
    create_project(session, scheduled_scans_enabled=False)

    assert list_due_project_ids(session) == []


def test_unverified_project_is_not_due(session: Session) -> None:
    create_project(session, is_verified=False)

    assert list_due_project_ids(session) == []


def test_project_without_owner_is_not_due(session: Session) -> None:
    create_project(session, has_owner=False)

    assert list_due_project_ids(session) == []


def test_project_moved_to_another_host_is_not_due_until_reverified(
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(project_service, "validate_service_url", lambda _: None)
    project = create_project(session)
    assert project.owner_id is not None
    assert list_due_project_ids(session) == [project.id]

    project_service.update_project(
        session,
        owner_id=project.owner_id,
        project_id=project.id,
        payload=ProjectUpdate(service_url=HttpUrl("https://example.org")),
    )

    # 인증은 example.com에 대한 것이었다 — 인증하지 않은 호스트로는 정기 검사가 나가지 않는다.
    assert list_due_project_ids(session) == []


def test_project_with_recent_check_run_is_not_due(session: Session) -> None:
    project = create_project(session, scan_interval_minutes=60)
    create_check_run(
        session,
        project=project,
        status=CheckRunStatus.COMPLETED,
        created_at=NOW - timedelta(minutes=30),
    )

    assert list_due_project_ids(session) == []


def test_project_with_elapsed_interval_is_due(session: Session) -> None:
    project = create_project(session, scan_interval_minutes=60)
    create_check_run(
        session,
        project=project,
        status=CheckRunStatus.COMPLETED,
        created_at=NOW - timedelta(minutes=60),
    )

    assert list_due_project_ids(session) == [project.id]


def test_failed_check_run_also_counts_as_last_scan(session: Session) -> None:
    project = create_project(session, scan_interval_minutes=60)
    create_check_run(
        session,
        project=project,
        status=CheckRunStatus.FAILED,
        created_at=NOW - timedelta(minutes=30),
    )

    assert list_due_project_ids(session) == []


@pytest.mark.parametrize(
    "active_status",
    [CheckRunStatus.QUEUED, CheckRunStatus.RUNNING, CheckRunStatus.ANALYZING],
)
def test_project_with_active_check_run_is_not_due(
    session: Session,
    active_status: CheckRunStatus,
) -> None:
    project = create_project(session, scan_interval_minutes=60)
    create_check_run(
        session,
        project=project,
        status=active_status,
        created_at=NOW - timedelta(hours=5),
    )

    assert list_due_project_ids(session) == []


def test_due_check_uses_latest_check_run(session: Session) -> None:
    project = create_project(session, scan_interval_minutes=60)
    create_check_run(
        session,
        project=project,
        status=CheckRunStatus.COMPLETED,
        created_at=NOW - timedelta(hours=5),
    )
    create_check_run(
        session,
        project=project,
        status=CheckRunStatus.COMPLETED,
        created_at=NOW - timedelta(minutes=10),
    )

    assert list_due_project_ids(session) == []


def test_due_check_respects_per_project_interval(session: Session) -> None:
    frequent_project = create_project(session, scan_interval_minutes=30)
    infrequent_project = create_project(session, scan_interval_minutes=240)
    for project in (frequent_project, infrequent_project):
        create_check_run(
            session,
            project=project,
            status=CheckRunStatus.COMPLETED,
            created_at=NOW - timedelta(minutes=60),
        )

    assert list_due_project_ids(session) == [frequent_project.id]


def test_interval_stored_below_the_floor_is_scheduled_at_the_floor(session: Session) -> None:
    """API를 거치지 않고 들어온 짧은 주기는 하한(30분)으로 본다."""
    project = create_project(session, scan_interval_minutes=5)
    create_check_run(
        session,
        project=project,
        status=CheckRunStatus.COMPLETED,
        created_at=NOW - timedelta(minutes=29),
    )

    assert list_due_project_ids(session) == []


def test_interval_stored_below_the_floor_becomes_due_once_the_floor_has_passed(
    session: Session,
) -> None:
    project = create_project(session, scan_interval_minutes=5)
    create_check_run(
        session,
        project=project,
        status=CheckRunStatus.COMPLETED,
        created_at=NOW - timedelta(minutes=30),
    )

    assert list_due_project_ids(session) == [project.id]


@pytest.mark.parametrize(
    ("stored", "expected"), [(1, 30), (29, 30), (30, 30), (31, 31), (360, 360)]
)
def test_effective_scan_interval_never_goes_below_the_floor(
    session: Session, stored: int, expected: int
) -> None:
    project = create_project(session, scan_interval_minutes=stored)

    assert scan_scheduling.effective_scan_interval_minutes(project) == expected


def test_create_scheduled_check_run_records_trigger_source(session: Session) -> None:
    project = create_project(session)

    check_run = scan_scheduling.create_scheduled_check_run(session, project=project)

    assert check_run.project_id == project.id
    assert check_run.requested_by_id == project.owner_id
    assert check_run.status == CheckRunStatus.QUEUED.value
    assert check_run.trigger_source == scan_scheduling.SCHEDULED_TRIGGER_SOURCE


def test_create_scheduled_check_run_requires_owner(session: Session) -> None:
    project = create_project(session, has_owner=False)

    with pytest.raises(ValueError, match="project owner"):
        scan_scheduling.create_scheduled_check_run(session, project=project)


def create_scenario(
    session: Session,
    *,
    project: Project,
    navigate_targets: tuple[str, ...] = ("https://example.com/login",),
    is_active: bool = True,
) -> TestScenario:
    scenario = TestScenario(
        project_id=project.id,
        name="Login flow",
        description=None,
        is_active=is_active,
    )
    session.add(scenario)
    session.flush()
    for step_order, target in enumerate(navigate_targets, start=1):
        session.add(
            TestStep(
                scenario_id=scenario.id,
                step_order=step_order,
                action="navigate",
                target=target,
            )
        )
    session.add(
        TestStep(
            scenario_id=scenario.id,
            step_order=len(navigate_targets) + 1,
            action="assert_text_exists",
            value="Dashboard",
        )
    )
    session.commit()
    session.refresh(scenario)
    return scenario


def create_unfinished_scenario_run(
    session: Session,
    *,
    project: Project,
    scenario: TestScenario,
    created_at: datetime,
) -> ScenarioRun:
    assert project.owner_id is not None
    scenario_run = ScenarioRun(
        project_id=project.id,
        scenario_id=scenario.id,
        requested_by_id=project.owner_id,
        status=ScenarioRunStatus.RUNNING.value,
        trigger_source="manual",
        started_at=created_at,
        created_at=created_at,
    )
    session.add(scenario_run)
    session.commit()
    session.refresh(scenario_run)
    return scenario_run


def list_scenario_runs(session: Session, *, check_run: CheckRun) -> list[ScenarioRun]:
    return list(
        session.scalars(select(ScenarioRun).where(ScenarioRun.check_run_id == check_run.id))
    )


def test_scheduled_check_run_carries_no_scenario_runs_by_default(session: Session) -> None:
    project = create_project(session)
    create_scenario(session, project=project)

    check_run = scan_scheduling.create_scheduled_check_run(session, project=project, now=NOW)

    assert list_scenario_runs(session, check_run=check_run) == []


def test_scheduled_check_run_carries_active_scenarios_when_project_opts_in(
    session: Session,
) -> None:
    project = create_project(session, scheduled_scenarios_enabled=True)
    active_scenario = create_scenario(session, project=project)
    create_scenario(session, project=project, is_active=False)

    check_run = scan_scheduling.create_scheduled_check_run(session, project=project, now=NOW)

    scenario_runs = list_scenario_runs(session, check_run=check_run)
    assert [scenario_run.scenario_id for scenario_run in scenario_runs] == [active_scenario.id]
    scenario_run = scenario_runs[0]
    assert scenario_run.project_id == project.id
    assert scenario_run.requested_by_id == project.owner_id
    assert scenario_run.status == ScenarioRunStatus.QUEUED.value
    # 배포·수동 검사에 묶인 실행과 같은 표시를 쓴다 — 점수와 인시던트가 같은 길로 읽는다.
    assert scenario_run.trigger_source == "check_run"


def test_scheduled_check_run_leaves_out_scenarios_that_visit_another_host(
    session: Session,
) -> None:
    project = create_project(session, scheduled_scenarios_enabled=True)
    stays_home = create_scenario(session, project=project)
    create_scenario(
        session,
        project=project,
        navigate_targets=("https://example.com/login", "https://other.example/account"),
    )

    check_run = scan_scheduling.create_scheduled_check_run(session, project=project, now=NOW)

    # 소유권은 example.com에 대해서만 확인됐다 — 다른 호스트로는 반복 요청을 보내지 않는다.
    scenario_runs = list_scenario_runs(session, check_run=check_run)
    assert [scenario_run.scenario_id for scenario_run in scenario_runs] == [stays_home.id]


@pytest.mark.parametrize(
    ("navigate_targets", "expected"),
    [
        (["https://example.com/login"], True),
        (["https://EXAMPLE.com/login", "https://example.com./dashboard"], True),
        # navigate가 없는 시나리오는 어디로도 요청을 보내지 않는다.
        ([], True),
        (["https://example.com/login", "https://other.example/"], False),
        (["https://app.example.com/"], False),
        (["https://example.com@other.example/"], False),
        (["/login"], False),
        # 브라우저는 역슬래시를 '/'로 읽어 other.example로 간다. 파이썬은 이 주소의
        # 호스트를 example.com으로 읽으므로, 호스트 비교만으로는 통과해 버린다.
        (["https://other.example\\@example.com/"], False),
    ],
)
def test_navigates_within_verified_host(navigate_targets: list[str], expected: bool) -> None:
    assert (
        scan_scheduling.navigates_within_verified_host(
            service_url="https://example.com",
            navigate_targets=navigate_targets,
        )
        is expected
    )


def test_scheduled_check_run_carries_no_scenarios_while_earlier_runs_are_unfinished(
    session: Session,
) -> None:
    project = create_project(session, scheduled_scenarios_enabled=True)
    scenario = create_scenario(session, project=project)
    create_unfinished_scenario_run(
        session,
        project=project,
        scenario=scenario,
        created_at=NOW - timedelta(minutes=10),
    )

    check_run = scan_scheduling.create_scheduled_check_run(session, project=project, now=NOW)

    # 검사는 만든다 — 가용성 확인까지 미룰 이유는 없다. 시나리오만 쌓지 않는다.
    assert check_run.status == CheckRunStatus.QUEUED.value
    assert list_scenario_runs(session, check_run=check_run) == []


def test_scheduled_check_run_ignores_unfinished_runs_older_than_the_backlog_window(
    session: Session,
) -> None:
    project = create_project(session, scheduled_scenarios_enabled=True)
    scenario = create_scenario(session, project=project)
    # 워커가 죽어 RUNNING으로 남은 실행 하나가 정기 시나리오를 영영 막아서는 안 된다.
    create_unfinished_scenario_run(
        session,
        project=project,
        scenario=scenario,
        created_at=NOW - scan_scheduling.SCHEDULED_SCENARIO_BACKLOG_WINDOW - timedelta(minutes=1),
    )

    check_run = scan_scheduling.create_scheduled_check_run(session, project=project, now=NOW)

    scenario_runs = list_scenario_runs(session, check_run=check_run)
    assert [scenario_run.scenario_id for scenario_run in scenario_runs] == [scenario.id]


def test_scheduled_check_run_is_not_left_behind_when_its_scenario_runs_cannot_be_created(
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = create_project(session, scheduled_scenarios_enabled=True)
    create_scenario(session, project=project)

    def failing_build(**_: object) -> list[ScenarioRun]:
        raise RuntimeError("scenario runs could not be built")

    monkeypatch.setattr(scenario_service, "build_scenario_runs_for_check_run", failing_build)

    with pytest.raises(RuntimeError, match="could not be built"):
        scan_scheduling.create_scheduled_check_run(session, project=project, now=NOW)
    # 스케줄러의 잠금은 나가면서 커밋한다. 그 커밋이 만들다 만 검사를 저장하면 안 된다.
    session.commit()

    # 큐에 들어가지 못한 검사가 활성으로 남으면 이 프로젝트의 다음 정기 검사를 계속 막는다.
    assert list(session.scalars(select(CheckRun))) == []
