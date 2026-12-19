"""개수 한도를 세는 요청 둘이 겹칠 때의 동작.

한도는 "세고, 모자라면 넣는다"로 지킨다. 두 요청이 동시에 세면 둘 다 "아직 하나
남았다"를 보고 둘 다 넣어 한도를 넘긴다. 순서대로 오는 경우는 `test_projects.py`와
`test_scenarios.py`가 API로 검증한다. 여기서는 두 트랜잭션이 정말로 겹쳤을 때 실제
PostgreSQL 행 잠금이 뒤에 온 쪽을 기다리게 하는지를 본다.
"""

import threading
from uuid import UUID, uuid4

import pytest
from aim_api.limits import MAX_PROJECTS_PER_USER
from aim_api.models.project import Project
from aim_api.models.user import User
from aim_api.schemas.project import ProjectCreate
from aim_api.services import projects as project_service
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
