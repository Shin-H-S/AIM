"""개수 한도를 세는 요청 둘이 겹칠 때의 동작.

한도는 "세고, 모자라면 넣는다"로 지킨다. 두 요청이 동시에 세면 둘 다 "아직 하나
남았다"를 보고 둘 다 넣어 한도를 넘긴다. 순서대로 오는 경우는 `test_projects.py`와
`test_scenarios.py`가 API로 검증한다. 여기서는 두 트랜잭션이 정말로 겹쳤을 때 실제
PostgreSQL 행 잠금이 뒤에 온 쪽을 기다리게 하는지를 본다.
"""

import threading
from uuid import UUID, uuid4

import pytest
from aim_api.limits import MAX_PROJECTS_PER_USER, MAX_SCENARIOS_PER_PROJECT
from aim_api.models.project import Project
from aim_api.models.scenario import TestScenario
from aim_api.models.user import User

# Test로 시작하는 스키마 이름을 이 모듈에 직접 들여오면 pytest가 테스트 클래스로 모으려다
# 경고를 낸다. 모듈째 들여와 그 이름들이 이 파일의 이름 공간에 오르지 않게 한다.
from aim_api.schemas import scenario as scenario_schema
from aim_api.schemas.project import ProjectCreate
from aim_api.services import projects as project_service
from aim_api.services import scenarios as scenario_service
from pydantic import HttpUrl
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

# 다른 트랜잭션이 잠금 앞에서 멈출 때까지 기다리는 시간. 짧으면 겹침이 만들어지기
# 전에 커밋해 버려 결함을 놓칠 수 있을 뿐, 올바른 코드를 실패시키지는 않는다.
LOCK_WAIT_SECONDS = 0.5
THREAD_TIMEOUT_SECONDS = 10


def new_project(owner_id: UUID, name: str) -> Project:
    return Project(
        owner_id=owner_id,
        name=name,
        service_url="https://example.com/",
        environment="production",
    )


def create_owner_with_projects(session_factory: sessionmaker[Session], *, count: int) -> UUID:
    with session_factory() as session:
        owner = User(email=f"{uuid4()}@example.com", password_hash="hashed-password")
        session.add(owner)
        session.flush()
        session.add_all(new_project(owner.id, f"Project {index + 1}") for index in range(count))
        session.commit()
        return owner.id


def count_projects(session_factory: sessionmaker[Session], owner_id: UUID) -> int:
    with session_factory() as session:
        count = session.scalar(
            select(func.count()).select_from(Project).where(Project.owner_id == owner_id)
        )
        assert count is not None
        return count


def test_project_creation_waits_for_another_creation_on_the_same_account(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner_id = create_owner_with_projects(session_factory, count=MAX_PROJECTS_PER_USER - 1)
    reached_validation = threading.Event()
    monkeypatch.setattr(
        project_service,
        "validate_service_url",
        lambda _: reached_validation.set(),
    )
    outcomes: list[object] = []

    def create_late_project() -> None:
        try:
            with session_factory() as session:
                project_service.create_project(
                    session,
                    owner_id=owner_id,
                    payload=ProjectCreate(name="Late", service_url=HttpUrl("https://example.com")),
                )
        except BaseException as exc:
            outcomes.append(exc)
        else:
            outcomes.append("created")

    late_creation = threading.Thread(target=create_late_project, daemon=True)
    try:
        with session_factory() as first_session:
            # 먼저 온 요청이 계정 행을 잠그고 마지막 자리에 프로젝트를 넣으려는 순간.
            first_session.execute(
                select(User.id).where(User.id == owner_id).with_for_update(key_share=True)
            )
            late_creation.start()
            assert reached_validation.wait(THREAD_TIMEOUT_SECONDS)
            late_creation.join(LOCK_WAIT_SECONDS)
            assert late_creation.is_alive()
            first_session.add(new_project(owner_id, "First"))
            first_session.commit()
    finally:
        late_creation.join(THREAD_TIMEOUT_SECONDS)

    assert not late_creation.is_alive()
    # 뒤에 온 요청은 먼저 온 요청이 채운 자리를 보고 거절돼야 한다.
    assert len(outcomes) == 1
    assert isinstance(outcomes[0], project_service.ProjectLimitReachedError)
    assert count_projects(session_factory, owner_id) == MAX_PROJECTS_PER_USER


def create_project_with_scenarios(session_factory: sessionmaker[Session], *, count: int) -> UUID:
    owner_id = create_owner_with_projects(session_factory, count=0)
    with session_factory() as session:
        project = new_project(owner_id, "AIM Website")
        session.add(project)
        session.flush()
        session.add_all(
            TestScenario(project_id=project.id, name=f"Scenario {index + 1}")
            for index in range(count)
        )
        session.commit()
        return project.id


def count_scenarios(session_factory: sessionmaker[Session], project_id: UUID) -> int:
    with session_factory() as session:
        count = session.scalar(
            select(func.count())
            .select_from(TestScenario)
            .where(TestScenario.project_id == project_id)
        )
        assert count is not None
        return count


def test_scenario_creation_waits_for_another_creation_on_the_same_project(
    session_factory: sessionmaker[Session],
) -> None:
    project_id = create_project_with_scenarios(session_factory, count=MAX_SCENARIOS_PER_PROJECT - 1)
    started = threading.Event()
    outcomes: list[object] = []

    def create_late_scenario() -> None:
        started.set()
        try:
            with session_factory() as session:
                scenario_service.create_scenario(
                    session,
                    project_id=project_id,
                    payload=scenario_schema.TestScenarioCreate(
                        name="Late",
                        steps=[
                            scenario_schema.TestStepCreate(
                                action=scenario_schema.TestStepAction.NAVIGATE,
                                target="https://example.com/",
                            )
                        ],
                    ),
                )
        except BaseException as exc:
            outcomes.append(exc)
        else:
            outcomes.append("created")

    late_creation = threading.Thread(target=create_late_scenario, daemon=True)
    try:
        with session_factory() as first_session:
            # 먼저 온 요청이 프로젝트 행을 잠그고 마지막 자리에 시나리오를 넣으려는 순간.
            first_session.execute(
                select(Project.id).where(Project.id == project_id).with_for_update(key_share=True)
            )
            late_creation.start()
            assert started.wait(THREAD_TIMEOUT_SECONDS)
            late_creation.join(LOCK_WAIT_SECONDS)
            assert late_creation.is_alive()
            first_session.add(TestScenario(project_id=project_id, name="First"))
            first_session.commit()
    finally:
        late_creation.join(THREAD_TIMEOUT_SECONDS)

    assert not late_creation.is_alive()
    assert len(outcomes) == 1
    assert isinstance(outcomes[0], scenario_service.ScenarioLimitReachedError)
    assert count_scenarios(session_factory, project_id) == MAX_SCENARIOS_PER_PROJECT
