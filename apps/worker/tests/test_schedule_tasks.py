from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from aim_api.models.check_run import CheckRun, CheckRunStatus
from aim_api.models.project import Project
from aim_api.models.scenario import ScenarioRun, ScenarioRunStatus, TestScenario, TestStep
from aim_api.models.user import User
from aim_api.services import scan_queue
from aim_api.services import scenarios as scenario_service
from aim_api.services.scan_queue import SCHEDULE_CHECK_RUNS_TASK_NAME
from aim_api.services.scan_scheduling import SCHEDULED_TRIGGER_SOURCE
from aim_worker import tasks
from aim_worker.celery_app import celery_app
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker


@pytest.fixture()
def session(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[Session]:
    monkeypatch.setattr(tasks, "SessionLocal", session_factory)
    with session_factory() as testing_session:
        yield testing_session


@pytest.fixture()
def scheduled_check_run_queue(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    enqueued_check_run_ids: list[str] = []

    def fake_enqueue_scheduled_check_run(*, check_run_id: UUID) -> str:
        enqueued_check_run_ids.append(str(check_run_id))
        return str(check_run_id)

    monkeypatch.setattr(
        tasks,
        "enqueue_scheduled_check_run",
        fake_enqueue_scheduled_check_run,
    )
    return enqueued_check_run_ids


@pytest.fixture()
def scheduled_scenario_run_queue(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    enqueued_scenario_run_ids: list[str] = []

    def fake_enqueue_scheduled_scenario_run(*, scenario_run_id: UUID) -> str:
        enqueued_scenario_run_ids.append(str(scenario_run_id))
        return str(scenario_run_id)

    monkeypatch.setattr(
        tasks,
        "enqueue_scheduled_scenario_run",
        fake_enqueue_scheduled_scenario_run,
    )
    return enqueued_scenario_run_ids


def create_project(
    session: Session,
    *,
    is_verified: bool = True,
    scan_interval_minutes: int = 60,
    scheduled_scans_enabled: bool = True,
    scheduled_scenarios_enabled: bool = False,
) -> Project:
    user = User(email=f"{uuid4()}@example.com", password_hash="hashed-password")
    session.add(user)
    session.flush()
    project = Project(
        owner_id=user.id,
        name="AIM Website",
        service_url="https://example.com",
        verified_at=datetime.now(UTC) - timedelta(days=1) if is_verified else None,
        environment="production",
        scan_interval_minutes=scan_interval_minutes,
        scheduled_scans_enabled=scheduled_scans_enabled,
        scheduled_scenarios_enabled=scheduled_scenarios_enabled,
    )
    session.add(project)
    session.commit()
    session.refresh(project)
    return project


def create_recent_check_run(session: Session, *, project: Project) -> CheckRun:
    check_run = CheckRun(
        project_id=project.id,
        requested_by_id=project.owner_id,
        status=CheckRunStatus.COMPLETED.value,
        trigger_source="manual",
        created_at=datetime.now(UTC) - timedelta(minutes=1),
    )
    session.add(check_run)
    session.commit()
    session.refresh(check_run)
    return check_run


def list_check_runs(session: Session) -> list[CheckRun]:
    return list(session.scalars(select(CheckRun)))


def create_scenario(session: Session, *, project: Project) -> TestScenario:
    scenario = TestScenario(
        project_id=project.id,
        name="Login flow",
        description=None,
        is_active=True,
    )
    session.add(scenario)
    session.flush()
    session.add(
        TestStep(
            scenario_id=scenario.id,
            step_order=1,
            action="navigate",
            target="https://example.com/login",
        )
    )
    session.commit()
    session.refresh(scenario)
    return scenario


def list_scenario_runs(session: Session) -> list[ScenarioRun]:
    return list(session.scalars(select(ScenarioRun)))


def test_schedule_due_check_runs_creates_and_enqueues_scheduled_run(
    session: Session,
    scheduled_check_run_queue: list[str],
) -> None:
    project = create_project(session)

    result = tasks.schedule_due_check_runs.run()

    assert result == {
        "due_project_count": 1,
        "scheduled_count": 1,
        "enqueue_failed_count": 0,
    }
    check_runs = list_check_runs(session)
    assert len(check_runs) == 1
    scheduled_run = check_runs[0]
    assert scheduled_run.project_id == project.id
    assert scheduled_run.requested_by_id == project.owner_id
    assert scheduled_run.status == CheckRunStatus.QUEUED.value
    assert scheduled_run.trigger_source == SCHEDULED_TRIGGER_SOURCE
    assert scheduled_check_run_queue == [str(scheduled_run.id)]


def test_schedule_due_check_runs_skips_project_without_opt_in(
    session: Session,
    scheduled_check_run_queue: list[str],
) -> None:
    create_project(session, scheduled_scans_enabled=False)

    result = tasks.schedule_due_check_runs.run()

    assert result == {
        "due_project_count": 0,
        "scheduled_count": 0,
        "enqueue_failed_count": 0,
    }
    assert list_check_runs(session) == []
    assert scheduled_check_run_queue == []


def test_schedule_due_check_runs_skips_unverified_project(
    session: Session,
    scheduled_check_run_queue: list[str],
) -> None:
    create_project(session, is_verified=False)

    result = tasks.schedule_due_check_runs.run()

    assert result == {
        "due_project_count": 0,
        "scheduled_count": 0,
        "enqueue_failed_count": 0,
    }
    assert list_check_runs(session) == []
    assert scheduled_check_run_queue == []


def test_schedule_due_check_runs_skips_project_scanned_recently(
    session: Session,
    scheduled_check_run_queue: list[str],
) -> None:
    project = create_project(session)
    recent_check_run = create_recent_check_run(session, project=project)

    result = tasks.schedule_due_check_runs.run()

    assert result == {
        "due_project_count": 0,
        "scheduled_count": 0,
        "enqueue_failed_count": 0,
    }
    assert [check_run.id for check_run in list_check_runs(session)] == [recent_check_run.id]
    assert scheduled_check_run_queue == []


def test_schedule_due_check_runs_marks_run_failed_when_queue_unavailable(
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    create_project(session)

    def failing_enqueue(*, check_run_id: UUID) -> str:
        raise scan_queue.ScanQueueUnavailableError

    monkeypatch.setattr(tasks, "enqueue_scheduled_check_run", failing_enqueue)

    result = tasks.schedule_due_check_runs.run()

    assert result == {
        "due_project_count": 1,
        "scheduled_count": 0,
        "enqueue_failed_count": 1,
    }
    check_runs = list_check_runs(session)
    assert len(check_runs) == 1
    failed_run = check_runs[0]
    assert failed_run.status == CheckRunStatus.FAILED.value
    assert failed_run.failure_reason == tasks.SCHEDULED_CHECK_RUN_ENQUEUE_FAILED_REASON


def test_schedule_due_check_runs_enqueues_scenarios_for_opted_in_project(
    session: Session,
    scheduled_check_run_queue: list[str],
    scheduled_scenario_run_queue: list[str],
) -> None:
    project = create_project(session, scheduled_scenarios_enabled=True)
    scenario = create_scenario(session, project=project)

    result = tasks.schedule_due_check_runs.run()

    assert result == {
        "due_project_count": 1,
        "scheduled_count": 1,
        "enqueue_failed_count": 0,
    }
    scheduled_run = list_check_runs(session)[0]
    scenario_runs = list_scenario_runs(session)
    assert len(scenario_runs) == 1
    scenario_run = scenario_runs[0]
    assert scenario_run.scenario_id == scenario.id
    assert scenario_run.check_run_id == scheduled_run.id
    assert scenario_run.status == ScenarioRunStatus.QUEUED.value
    assert scheduled_check_run_queue == [str(scheduled_run.id)]
    assert scheduled_scenario_run_queue == [str(scenario_run.id)]


def test_schedule_due_check_runs_leaves_scenarios_out_without_opt_in(
    session: Session,
    scheduled_check_run_queue: list[str],
    scheduled_scenario_run_queue: list[str],
) -> None:
    project = create_project(session)
    create_scenario(session, project=project)

    result = tasks.schedule_due_check_runs.run()

    assert result["scheduled_count"] == 1
    assert len(scheduled_check_run_queue) == 1
    assert list_scenario_runs(session) == []
    assert scheduled_scenario_run_queue == []


def test_schedule_due_check_runs_leaves_no_check_behind_when_scenario_runs_cannot_be_built(
    session: Session,
    scheduled_check_run_queue: list[str],
    scheduled_scenario_run_queue: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = create_project(session, scheduled_scenarios_enabled=True)
    create_scenario(session, project=project)

    def failing_build(**_: object) -> list[ScenarioRun]:
        raise RuntimeError("scenario runs could not be built")

    monkeypatch.setattr(scenario_service, "build_scenario_runs_for_check_run", failing_build)

    with pytest.raises(RuntimeError, match="could not be built"):
        tasks.schedule_due_check_runs.run()

    # 스케줄러의 잠금은 나가면서 커밋한다. 만들다 만 검사가 그때 저장되면 큐에 들어가지 못한
    # 채 활성으로 남아 이 프로젝트의 정기 검사를 계속 막는다.
    assert list_check_runs(session) == []
    assert list_scenario_runs(session) == []
    assert scheduled_check_run_queue == []
    assert scheduled_scenario_run_queue == []


def test_schedule_due_check_runs_fails_check_and_scenarios_when_scenario_cannot_be_enqueued(
    session: Session,
    scheduled_check_run_queue: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = create_project(session, scheduled_scenarios_enabled=True)
    create_scenario(session, project=project)

    def failing_enqueue(*, scenario_run_id: UUID) -> str:
        raise scan_queue.ScanQueueUnavailableError

    monkeypatch.setattr(tasks, "enqueue_scheduled_scenario_run", failing_enqueue)

    result = tasks.schedule_due_check_runs.run()

    assert result == {
        "due_project_count": 1,
        "scheduled_count": 0,
        "enqueue_failed_count": 1,
    }
    # 검사는 이미 큐에 들어갔지만, 실패로 남겨 두면 워커가 집었을 때 실행하지 않는다.
    failed_run = list_check_runs(session)[0]
    assert failed_run.status == CheckRunStatus.FAILED.value
    assert failed_run.failure_reason == tasks.SCHEDULED_CHECK_RUN_ENQUEUE_FAILED_REASON
    scenario_run = list_scenario_runs(session)[0]
    # 대기 상태로 남으면 다음 정기 검사가 "아직 도는 실행이 있다"고 보고 시나리오를 건너뛴다.
    assert scenario_run.status == ScenarioRunStatus.FAILED.value
    assert scenario_run.failure_reason == tasks.SCHEDULED_CHECK_RUN_ENQUEUE_FAILED_REASON


def test_schedule_due_check_runs_fails_scenarios_when_check_cannot_be_enqueued(
    session: Session,
    scheduled_scenario_run_queue: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = create_project(session, scheduled_scenarios_enabled=True)
    create_scenario(session, project=project)

    def failing_enqueue(*, check_run_id: UUID) -> str:
        raise scan_queue.ScanQueueUnavailableError

    monkeypatch.setattr(tasks, "enqueue_scheduled_check_run", failing_enqueue)

    result = tasks.schedule_due_check_runs.run()

    assert result["enqueue_failed_count"] == 1
    assert list_check_runs(session)[0].status == CheckRunStatus.FAILED.value
    assert list_scenario_runs(session)[0].status == ScenarioRunStatus.FAILED.value
    assert scheduled_scenario_run_queue == []


def test_beat_schedule_registers_scheduler_task() -> None:
    beat_entries = celery_app.conf.beat_schedule.values()

    assert SCHEDULE_CHECK_RUNS_TASK_NAME in {entry["task"] for entry in beat_entries}
