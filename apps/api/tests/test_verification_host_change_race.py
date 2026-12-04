"""서비스 URL 변경과 도메인 인증 확인이 겹칠 때의 동작.

두 요청은 같은 프로젝트 행을 서로 다른 트랜잭션에서 고친다. 한쪽이 읽어 둔
값을 믿고 쓰는 사이에 다른 쪽이 커밋하면 "새 호스트 + 옛 호스트의 인증"이라는
조합이 만들어진다 — 인증하지 않은 호스트로 정기 검사가 나가는 상태다.

순서를 정해 겹치는 경우는 `test_projects.py`가 API로 검증한다. 여기서는 두
트랜잭션이 정말로 동시에 마지막 단계에 있을 때, 실제 PostgreSQL 행 잠금이
한쪽을 기다리게 하는지를 본다.
"""

import threading
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from aim_api.models.project import Project
from aim_api.models.user import User
from aim_api.schemas.project import ProjectUpdate
from aim_api.services import domain_verification
from aim_api.services import projects as project_service
from pydantic import HttpUrl
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

# 다른 트랜잭션이 잠금 앞에서 멈출 때까지 기다리는 시간. 짧으면 겹침이 만들어지기
# 전에 커밋해 버려 결함을 놓칠 수 있을 뿐, 올바른 코드를 실패시키지는 않는다.
LOCK_WAIT_SECONDS = 0.5
THREAD_TIMEOUT_SECONDS = 10


def create_unverified_project(session_factory: sessionmaker[Session]) -> tuple[UUID, UUID, str]:
    with session_factory() as session:
        owner = User(email=f"{uuid4()}@example.com", password_hash="hashed-password")
        session.add(owner)
        session.flush()
        project = Project(
            owner_id=owner.id,
            name="AIM Website",
            service_url="https://example.com/",
            environment="production",
        )
        session.add(project)
        session.commit()
        project = domain_verification.ensure_verification_token(session, project)
        return project.id, owner.id, domain_verification.require_verification_token(project)


def read_project(session_factory: sessionmaker[Session], project_id: UUID) -> Project:
    with session_factory() as session:
        project = session.get(Project, project_id)
        assert project is not None
        return project


def test_host_change_waits_for_a_verification_that_is_being_stamped(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_id, owner_id, _ = create_unverified_project(session_factory)
    reached_validation = threading.Event()
    monkeypatch.setattr(
        project_service,
        "validate_service_url",
        lambda _: reached_validation.set(),
    )
    failures: list[BaseException] = []

    def change_host() -> None:
        try:
            with session_factory() as session:
                project_service.update_project(
                    session,
                    owner_id=owner_id,
                    project_id=project_id,
                    payload=ProjectUpdate(service_url=HttpUrl("https://example.org")),
                )
        except BaseException as exc:
            failures.append(exc)

    host_change = threading.Thread(target=change_host, daemon=True)
    try:
        with session_factory() as verifying_session:
            # 인증 확인이 태그를 확인하고 인증 시각을 찍으려는 순간.
            project = verifying_session.scalar(
                select(Project).where(Project.id == project_id).with_for_update(key_share=True)
            )
            assert project is not None
            host_change.start()
            assert reached_validation.wait(THREAD_TIMEOUT_SECONDS)
            host_change.join(LOCK_WAIT_SECONDS)
            assert host_change.is_alive()
            project.verified_at = datetime.now(UTC)
            verifying_session.commit()
    finally:
        host_change.join(THREAD_TIMEOUT_SECONDS)

    assert not host_change.is_alive()
    assert failures == []
    stored = read_project(session_factory, project_id)
    assert stored.service_url == "https://example.org/"
    # 방금 찍힌 인증은 example.com에 대한 것이다 — 호스트가 바뀌었으니 남으면 안 된다.
    assert stored.verified_at is None


def test_verification_waits_for_a_host_change_that_is_being_committed(
    session_factory: sessionmaker[Session],
) -> None:
    project_id, owner_id, token = create_unverified_project(session_factory)
    fetched = threading.Event()
    outcomes: list[object] = []

    def serve_meta_tag(_: str) -> str:
        fetched.set()
        return f'<html><head><meta name="aim-verification" content="{token}" /></head></html>'

    def verify() -> None:
        try:
            with session_factory() as session:
                project = project_service.get_project(
                    session,
                    owner_id=owner_id,
                    project_id=project_id,
                )
                domain_verification.verify_project_domain(
                    session,
                    project,
                    html_fetcher=serve_meta_tag,
                )
        except BaseException as exc:
            outcomes.append(exc)
        else:
            outcomes.append("verified")

    verification = threading.Thread(target=verify, daemon=True)
    try:
        with session_factory() as changing_session:
            # URL 변경이 행을 잠그고 새 호스트를 쓰려는 순간.
            project = changing_session.scalar(
                select(Project).where(Project.id == project_id).with_for_update(key_share=True)
            )
            assert project is not None
            project.service_url = "https://example.org/"
            changing_session.flush()
            verification.start()
            assert fetched.wait(THREAD_TIMEOUT_SECONDS)
            verification.join(LOCK_WAIT_SECONDS)
            assert verification.is_alive()
            changing_session.commit()
    finally:
        verification.join(THREAD_TIMEOUT_SECONDS)

    assert not verification.is_alive()
    # 태그는 example.com에서 확인했다 — 그 사이 주소가 바뀌었으면 인증은 실패여야 한다.
    assert len(outcomes) == 1
    assert isinstance(outcomes[0], domain_verification.DomainVerificationError)
    stored = read_project(session_factory, project_id)
    assert stored.service_url == "https://example.org/"
    assert stored.verified_at is None
