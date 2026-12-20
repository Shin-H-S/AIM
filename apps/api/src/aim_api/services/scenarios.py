from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from aim_api.limits import MAX_SCENARIOS_PER_PROJECT
from aim_api.models.project import Project
from aim_api.models.scanner_result import Artifact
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
from aim_api.schemas.scenario import TestScenarioCreate, TestScenarioUpdate, TestStepCreate


class ScenarioNotFoundError(Exception):
    """Raised when a test scenario does not exist for the requested project."""


class ScenarioRunNotFoundError(Exception):
    """Raised when a scenario run does not exist for the requested project."""


class ScenarioInactiveError(Exception):
    """Raised when an inactive scenario is requested to run."""


class ScenarioLimitReachedError(Exception):
    """Raised when the project already has the maximum number of scenarios."""


def calculate_duration_ms(*, started_at: datetime, finished_at: datetime) -> int:
    if started_at.tzinfo is None and finished_at.tzinfo is not None:
        finished_at = finished_at.replace(tzinfo=None)
    if started_at.tzinfo is not None and finished_at.tzinfo is None:
        started_at = started_at.replace(tzinfo=None)

    return int((finished_at - started_at).total_seconds() * 1000)


def build_step(*, scenario_id: UUID, step_order: int, payload: TestStepCreate) -> TestStep:
    return TestStep(
        scenario_id=scenario_id,
        step_order=step_order,
        action=payload.action.value,
        target=payload.target,
        value=payload.value,
        timeout_ms=payload.timeout_ms,
        is_critical=payload.is_critical,
    )


def replace_steps(
    session: Session,
    *,
    scenario_id: UUID,
    steps: list[TestStepCreate],
) -> None:
    session.execute(delete(TestStep).where(TestStep.scenario_id == scenario_id))
    for index, step_payload in enumerate(steps, start=1):
        session.add(build_step(scenario_id=scenario_id, step_order=index, payload=step_payload))


def count_scenarios(session: Session, *, project_id: UUID) -> int:
    statement = (
        select(func.count()).select_from(TestScenario).where(TestScenario.project_id == project_id)
    )
    return session.scalar(statement) or 0


def create_scenario(
    session: Session,
    *,
    project_id: UUID,
    payload: TestScenarioCreate,
) -> TestScenario:
    # 같은 프로젝트의 시나리오 생성을 한 줄로 세운다 — 세는 것과 넣는 것 사이에 다른
    # 생성이 끼어들면 둘 다 한 자리가 남았다고 본다(projects.lock_owner_row와 같은 이유).
    # FOR NO KEY UPDATE라 이 프로젝트에 검사 기록이 쌓이는 것은 막지 않는다.
    session.execute(
        select(Project.id).where(Project.id == project_id).with_for_update(key_share=True)
    )
    # 꺼 둔 시나리오도 센다. 켜진 것만 세면 켜고 끄는 길마다 같은 검사가 필요해진다.
    if count_scenarios(session, project_id=project_id) >= MAX_SCENARIOS_PER_PROJECT:
        raise ScenarioLimitReachedError

    scenario = TestScenario(
        project_id=project_id,
        name=payload.name,
        description=payload.description,
        is_active=payload.is_active,
    )
    session.add(scenario)
    session.flush()
    replace_steps(session, scenario_id=scenario.id, steps=payload.steps)
    session.commit()
    session.refresh(scenario)
    return scenario


def list_scenarios(
    session: Session,
    *,
    project_id: UUID,
    limit: int,
    offset: int,
) -> list[TestScenario]:
    statement = (
        select(TestScenario)
        .where(TestScenario.project_id == project_id)
        .order_by(TestScenario.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(session.scalars(statement))


def list_active_scenarios(session: Session, *, project_id: UUID) -> list[TestScenario]:
    statement = (
        select(TestScenario)
        .where(TestScenario.project_id == project_id, TestScenario.is_active.is_(True))
        .order_by(TestScenario.created_at.asc(), TestScenario.id.asc())
    )
    return list(session.scalars(statement))


def get_scenario(session: Session, *, project_id: UUID, scenario_id: UUID) -> TestScenario:
    statement = select(TestScenario).where(
        TestScenario.id == scenario_id,
        TestScenario.project_id == project_id,
    )
    scenario = session.scalar(statement)
    if scenario is None:
        raise ScenarioNotFoundError

    return scenario


def update_scenario(
    session: Session,
    *,
    project_id: UUID,
    scenario_id: UUID,
    payload: TestScenarioUpdate,
) -> TestScenario:
    scenario = get_scenario(session, project_id=project_id, scenario_id=scenario_id)
    updated_fields = payload.model_fields_set

    if "name" in updated_fields and payload.name is not None:
        scenario.name = payload.name
    if "description" in updated_fields:
        scenario.description = payload.description
    if "is_active" in updated_fields and payload.is_active is not None:
        scenario.is_active = payload.is_active
    if "steps" in updated_fields and payload.steps is not None:
        replace_steps(session, scenario_id=scenario.id, steps=payload.steps)

    session.commit()
    session.refresh(scenario)
    return scenario


def delete_scenario(session: Session, *, project_id: UUID, scenario_id: UUID) -> None:
    scenario = get_scenario(session, project_id=project_id, scenario_id=scenario_id)
    session.delete(scenario)
    session.commit()


def get_scenario_project_id(session: Session, *, scenario_id: UUID) -> UUID | None:
    """시나리오가 속한 프로젝트의 id. 시나리오가 없으면 None."""
    return session.scalar(select(TestScenario.project_id).where(TestScenario.id == scenario_id))


def list_steps(session: Session, *, scenario_id: UUID) -> list[TestStep]:
    statement = (
        select(TestStep)
        .where(TestStep.scenario_id == scenario_id)
        .order_by(TestStep.step_order.asc())
    )
    return list(session.scalars(statement))


def create_scenario_run(
    session: Session,
    *,
    project_id: UUID,
    scenario_id: UUID,
    requested_by_id: UUID,
    check_run_id: UUID | None = None,
    trigger_source: str = "manual",
) -> ScenarioRun:
    scenario = get_scenario(session, project_id=project_id, scenario_id=scenario_id)
    if not scenario.is_active:
        raise ScenarioInactiveError

    scenario_run = ScenarioRun(
        project_id=project_id,
        scenario_id=scenario_id,
        check_run_id=check_run_id,
        requested_by_id=requested_by_id,
        status=ScenarioRunStatus.QUEUED.value,
        trigger_source=trigger_source,
    )
    session.add(scenario_run)
    session.commit()
    session.refresh(scenario_run)
    return scenario_run


def build_scenario_runs_for_check_run(
    *,
    project_id: UUID,
    check_run_id: UUID,
    requested_by_id: UUID,
    scenarios: Sequence[TestScenario],
) -> list[ScenarioRun]:
    """검사에 묶인 시나리오 실행을 만든다. 세션에 올리거나 커밋하지는 않는다."""
    return [
        ScenarioRun(
            project_id=project_id,
            scenario_id=scenario.id,
            check_run_id=check_run_id,
            requested_by_id=requested_by_id,
            status=ScenarioRunStatus.QUEUED.value,
            trigger_source="check_run",
        )
        for scenario in scenarios
    ]


def create_scenario_runs_for_check_run(
    session: Session,
    *,
    project_id: UUID,
    check_run_id: UUID,
    requested_by_id: UUID,
) -> list[ScenarioRun]:
    scenario_runs = build_scenario_runs_for_check_run(
        project_id=project_id,
        check_run_id=check_run_id,
        requested_by_id=requested_by_id,
        scenarios=list_active_scenarios(session, project_id=project_id),
    )
    session.add_all(scenario_runs)
    session.commit()
    for scenario_run in scenario_runs:
        session.refresh(scenario_run)

    return scenario_runs


def list_scenario_runs_for_check_run(
    session: Session,
    *,
    check_run_id: UUID,
) -> list[ScenarioRun]:
    statement = (
        select(ScenarioRun)
        .where(ScenarioRun.check_run_id == check_run_id)
        .order_by(ScenarioRun.created_at.asc(), ScenarioRun.id.asc())
    )
    return list(session.scalars(statement))


def list_scenario_runs_for_check_runs(
    session: Session,
    *,
    check_run_ids: list[UUID],
) -> dict[UUID, list[ScenarioRun]]:
    if not check_run_ids:
        return {}

    statement = (
        select(ScenarioRun)
        .where(ScenarioRun.check_run_id.in_(check_run_ids))
        .order_by(ScenarioRun.created_at.asc(), ScenarioRun.id.asc())
    )
    runs_by_check_run: dict[UUID, list[ScenarioRun]] = {}
    for scenario_run in session.scalars(statement):
        if scenario_run.check_run_id is None:
            continue
        runs_by_check_run.setdefault(scenario_run.check_run_id, []).append(scenario_run)
    return runs_by_check_run


def list_scenario_runs(
    session: Session,
    *,
    project_id: UUID,
    scenario_id: UUID,
    limit: int,
    offset: int,
) -> list[ScenarioRun]:
    statement = (
        select(ScenarioRun)
        .where(
            ScenarioRun.project_id == project_id,
            ScenarioRun.scenario_id == scenario_id,
        )
        .order_by(ScenarioRun.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(session.scalars(statement))


def get_scenario_run(
    session: Session,
    *,
    project_id: UUID,
    scenario_id: UUID,
    scenario_run_id: UUID,
) -> ScenarioRun:
    statement = select(ScenarioRun).where(
        ScenarioRun.id == scenario_run_id,
        ScenarioRun.project_id == project_id,
        ScenarioRun.scenario_id == scenario_id,
    )
    scenario_run = session.scalar(statement)
    if scenario_run is None:
        raise ScenarioRunNotFoundError

    return scenario_run


def get_scenario_run_by_id(session: Session, *, scenario_run_id: UUID) -> ScenarioRun:
    scenario_run = session.get(ScenarioRun, scenario_run_id)
    if scenario_run is None:
        raise ScenarioRunNotFoundError

    return scenario_run


def mark_scenario_run_running(session: Session, *, scenario_run_id: UUID) -> ScenarioRun:
    scenario_run = get_scenario_run_by_id(session, scenario_run_id=scenario_run_id)
    if scenario_run.status in {
        ScenarioRunStatus.COMPLETED.value,
        ScenarioRunStatus.FAILED.value,
        ScenarioRunStatus.CANCELLED.value,
    }:
        return scenario_run

    scenario_run.status = ScenarioRunStatus.RUNNING.value
    if scenario_run.started_at is None:
        scenario_run.started_at = datetime.now(UTC)
    session.commit()
    session.refresh(scenario_run)
    return scenario_run


def mark_scenario_run_failed(
    session: Session,
    *,
    scenario_run_id: UUID,
    failure_reason: str,
) -> ScenarioRun:
    scenario_run = get_scenario_run_by_id(session, scenario_run_id=scenario_run_id)
    if scenario_run.status in {
        ScenarioRunStatus.COMPLETED.value,
        ScenarioRunStatus.CANCELLED.value,
    }:
        return scenario_run

    finished_at = datetime.now(UTC)
    scenario_run.status = ScenarioRunStatus.FAILED.value
    scenario_run.failure_reason = failure_reason
    scenario_run.finished_at = finished_at
    if scenario_run.started_at is not None:
        scenario_run.duration_ms = calculate_duration_ms(
            started_at=scenario_run.started_at,
            finished_at=finished_at,
        )
    session.commit()
    session.refresh(scenario_run)
    return scenario_run


def mark_scenario_run_completed(session: Session, *, scenario_run_id: UUID) -> ScenarioRun:
    scenario_run = get_scenario_run_by_id(session, scenario_run_id=scenario_run_id)
    if scenario_run.status in {
        ScenarioRunStatus.FAILED.value,
        ScenarioRunStatus.CANCELLED.value,
    }:
        return scenario_run

    finished_at = datetime.now(UTC)
    scenario_run.status = ScenarioRunStatus.COMPLETED.value
    scenario_run.failure_reason = None
    scenario_run.finished_at = finished_at
    if scenario_run.started_at is not None:
        scenario_run.duration_ms = calculate_duration_ms(
            started_at=scenario_run.started_at,
            finished_at=finished_at,
        )
    session.commit()
    session.refresh(scenario_run)
    return scenario_run


def record_step_result(
    session: Session,
    *,
    scenario_run_id: UUID,
    test_step_id: UUID | None,
    step_order: int,
    action: str,
    target: str | None,
    status: StepResultStatus,
    started_at: datetime | None,
    finished_at: datetime | None,
    duration_ms: int | None,
    error_message: str | None,
    failure_screenshot_artifact_id: UUID | None = None,
    page_links: list[dict[str, str]] | None = None,
) -> StepResult:
    step_result = StepResult(
        scenario_run_id=scenario_run_id,
        test_step_id=test_step_id,
        step_order=step_order,
        action=action,
        target=target,
        status=status.value,
        started_at=started_at,
        finished_at=finished_at,
        duration_ms=duration_ms,
        error_message=error_message,
        failure_screenshot_artifact_id=failure_screenshot_artifact_id,
        page_links=page_links,
    )
    session.add(step_result)
    session.commit()
    session.refresh(step_result)
    return step_result


def clear_step_results(session: Session, *, scenario_run_id: UUID) -> None:
    session.execute(delete(StepResult).where(StepResult.scenario_run_id == scenario_run_id))
    session.commit()


def record_console_error(
    session: Session,
    *,
    scenario_run_id: UUID,
    level: str,
    message: str,
    source_url: str | None,
    line_number: int | None,
    column_number: int | None,
) -> ConsoleError:
    console_error = ConsoleError(
        scenario_run_id=scenario_run_id,
        level=level,
        message=message,
        source_url=source_url,
        line_number=line_number,
        column_number=column_number,
    )
    session.add(console_error)
    session.commit()
    session.refresh(console_error)
    return console_error


def record_network_failure(
    session: Session,
    *,
    scenario_run_id: UUID,
    request_url: str,
    method: str,
    resource_type: str | None,
    failure_text: str | None,
) -> NetworkFailure:
    network_failure = NetworkFailure(
        scenario_run_id=scenario_run_id,
        request_url=request_url,
        method=method,
        resource_type=resource_type,
        failure_text=failure_text,
    )
    session.add(network_failure)
    session.commit()
    session.refresh(network_failure)
    return network_failure


def clear_failure_evidence(session: Session, *, scenario_run_id: UUID) -> None:
    session.execute(delete(ConsoleError).where(ConsoleError.scenario_run_id == scenario_run_id))
    session.execute(delete(NetworkFailure).where(NetworkFailure.scenario_run_id == scenario_run_id))
    session.execute(delete(Artifact).where(Artifact.scenario_run_id == scenario_run_id))
    session.commit()


def list_step_results(session: Session, *, scenario_run_id: UUID) -> list[StepResult]:
    statement = (
        select(StepResult)
        .where(StepResult.scenario_run_id == scenario_run_id)
        .order_by(StepResult.step_order.asc())
    )
    return list(session.scalars(statement))


def list_console_errors(session: Session, *, scenario_run_id: UUID) -> list[ConsoleError]:
    statement = (
        select(ConsoleError)
        .where(ConsoleError.scenario_run_id == scenario_run_id)
        .order_by(ConsoleError.created_at.asc())
    )
    return list(session.scalars(statement))


def list_network_failures(session: Session, *, scenario_run_id: UUID) -> list[NetworkFailure]:
    statement = (
        select(NetworkFailure)
        .where(NetworkFailure.scenario_run_id == scenario_run_id)
        .order_by(NetworkFailure.created_at.asc())
    )
    return list(session.scalars(statement))
