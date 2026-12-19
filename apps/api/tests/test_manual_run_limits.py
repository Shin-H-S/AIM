"""직접 시작하는 검사·시나리오 실행의 계정당 횟수 한도.

IP 기준 한도(test_rate_limit.py)는 로그인 전 엔드포인트용이다. 여기서 보는 한도는
로그인한 계정을 기준으로 센다 — 같은 계정의 프로젝트는 한도를 함께 쓰고, 다른 계정과
정기 검사·배포 훅은 그 한도를 쓰지 않는다.
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

import pytest
from aim_api.config import Settings
from aim_api.database import get_db
from aim_api.limits import (
    MANUAL_RUN_WINDOW_SECONDS,
    MAX_MANUAL_CHECK_RUNS_PER_HOUR,
    MAX_MANUAL_SCENARIO_RUNS_PER_HOUR,
)
from aim_api.main import app
from aim_api.models.check_run import CheckRun, CheckRunStatus
from aim_api.models.project import Project
from aim_api.models.scenario import ScenarioRun
from aim_api.services import projects as project_service
from aim_api.services import rate_limit, scan_queue
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

CHECK_RUN_SCOPE = "manual-check-run"
SCENARIO_RUN_SCOPE = "manual-scenario-run"


class ScopedRateLimiter:
    """스코프별로 통과·차단을 정하는 가짜 한도기.

    한도를 켜면 가입·로그인도 같은 한도기를 거친다. 전부 막으면 테스트 계정부터 만들 수
    없으므로, 막을 스코프만 골라 막는다.
    """

    def __init__(self, *, denied_scopes: frozenset[str] = frozenset()) -> None:
        self.denied_scopes = denied_scopes
        self.hits: list[tuple[str, int, int]] = []

    def hit(self, *, key: str, limit: int, window_seconds: int) -> bool:
        self.hits.append((key, limit, window_seconds))
        return scope_of(key) not in self.denied_scopes

    def hits_for(self, scope: str) -> list[tuple[str, int, int]]:
        return [hit for hit in self.hits if scope_of(hit[0]) == scope]


def scope_of(key: str) -> str:
    return key.split(":")[1]


def install_limiter(
    monkeypatch: pytest.MonkeyPatch,
    *,
    denied_scopes: frozenset[str] = frozenset(),
    enabled: bool = True,
) -> ScopedRateLimiter:
    limiter = ScopedRateLimiter(denied_scopes=denied_scopes)
    monkeypatch.setattr(rate_limit, "get_rate_limiter", lambda: limiter)
    # 스위트 전체는 한도를 끄고 돈다(conftest.py). 이 파일은 한도 자체를 보므로 직접 켠다.
    monkeypatch.setattr(rate_limit, "get_settings", lambda: Settings(rate_limit_enabled=enabled))
    return limiter


@pytest.fixture()
def client(api_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(project_service, "validate_service_url", lambda _: None)
    monkeypatch.setattr(scan_queue, "enqueue_check_run", lambda *, check_run_id: str(check_run_id))
    monkeypatch.setattr(
        scan_queue,
        "enqueue_scenario_run",
        lambda *, scenario_run_id: str(scenario_run_id),
    )
    return api_client


@contextmanager
def get_testing_session() -> Iterator[Session]:
    override_database = cast(Callable[[], Iterator[Session]], app.dependency_overrides[get_db])
    dependency = override_database()
    session = next(dependency)
    try:
        yield session
    finally:
        for _ in dependency:
            pass


def authenticated_headers(client: TestClient, email: str = "owner@example.com") -> dict[str, str]:
    credentials = {"email": email, "password": "correct horse battery staple"}
    signup_response = client.post("/auth/signup", json=credentials)
    assert signup_response.status_code in {201, 409}
    login_response = client.post("/auth/login", json=credentials)
    assert login_response.status_code == 200
    return {"Authorization": f"Bearer {login_response.json()['access_token']}"}


def create_verified_project(client: TestClient, headers: dict[str, str]) -> dict[str, Any]:
    response = client.post(
        "/projects",
        json={"name": "AIM Website", "service_url": "https://example.com"},
        headers=headers,
    )
    assert response.status_code == 201
    project = cast(dict[str, Any], response.json())
    with get_testing_session() as session:
        stored = session.get(Project, UUID(project["id"]))
        assert stored is not None
        stored.verified_at = datetime.now(UTC)
        session.commit()
    return project


def create_scenario(client: TestClient, headers: dict[str, str], project_id: str) -> dict[str, Any]:
    response = client.post(
        f"/projects/{project_id}/scenarios",
        json={
            "name": "Landing page",
            "steps": [{"action": "navigate", "target": "https://example.com/"}],
        },
        headers=headers,
    )
    assert response.status_code == 201
    return cast(dict[str, Any], response.json())


def count_rows(model: type[CheckRun] | type[ScenarioRun]) -> int:
    with get_testing_session() as session:
        count = session.scalar(select(func.count()).select_from(model))
        assert count is not None
        return count


def account_key(scope: str, project: dict[str, Any]) -> str:
    return f"rate-limit:{scope}:account:{project['owner_id']}"


def test_manual_check_run_is_refused_past_the_account_limit(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    limiter = install_limiter(monkeypatch, denied_scopes=frozenset({CHECK_RUN_SCOPE}))
    headers = authenticated_headers(client)
    project = create_verified_project(client, headers)

    response = client.post(f"/projects/{project['id']}/check-runs", json={}, headers=headers)

    assert response.status_code == 429
    assert response.headers["Retry-After"] == "3600"
    assert response.json() == {"detail": "Too many requests. Try again later."}
    assert limiter.hits_for(CHECK_RUN_SCOPE) == [
        (account_key(CHECK_RUN_SCOPE, project), 20, 3600),
    ]
    assert count_rows(CheckRun) == 0


def test_manual_check_run_within_the_account_limit_is_created(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    limiter = install_limiter(monkeypatch)
    headers = authenticated_headers(client)
    project = create_verified_project(client, headers)

    response = client.post(f"/projects/{project['id']}/check-runs", json={}, headers=headers)

    assert response.status_code == 201
    assert [hit[0] for hit in limiter.hits_for(CHECK_RUN_SCOPE)] == [
        account_key(CHECK_RUN_SCOPE, project)
    ]


def test_manual_check_run_limit_is_shared_by_the_projects_of_one_account(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    limiter = install_limiter(monkeypatch)
    headers = authenticated_headers(client)
    first_project = create_verified_project(client, headers)
    second_project = create_verified_project(client, headers)

    for project in (first_project, second_project):
        response = client.post(f"/projects/{project['id']}/check-runs", json={}, headers=headers)
        assert response.status_code == 201

    keys = [hit[0] for hit in limiter.hits_for(CHECK_RUN_SCOPE)]
    assert keys == [account_key(CHECK_RUN_SCOPE, first_project)] * 2


def test_manual_check_run_limit_is_counted_per_account(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    limiter = install_limiter(monkeypatch)
    first_headers = authenticated_headers(client, email="first@example.com")
    second_headers = authenticated_headers(client, email="second@example.com")
    first_project = create_verified_project(client, first_headers)
    second_project = create_verified_project(client, second_headers)

    client.post(f"/projects/{first_project['id']}/check-runs", json={}, headers=first_headers)
    client.post(f"/projects/{second_project['id']}/check-runs", json={}, headers=second_headers)

    keys = [hit[0] for hit in limiter.hits_for(CHECK_RUN_SCOPE)]
    assert keys == [
        account_key(CHECK_RUN_SCOPE, first_project),
        account_key(CHECK_RUN_SCOPE, second_project),
    ]
    assert first_project["owner_id"] != second_project["owner_id"]


def test_request_without_login_does_not_use_up_the_manual_check_run_limit(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    limiter = install_limiter(monkeypatch)
    project = create_verified_project(client, authenticated_headers(client))

    response = client.post(f"/projects/{project['id']}/check-runs", json={})

    assert response.status_code == 401
    assert limiter.hits_for(CHECK_RUN_SCOPE) == []


def test_manual_run_limits_follow_the_rate_limit_switch(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    limiter = install_limiter(
        monkeypatch,
        denied_scopes=frozenset({CHECK_RUN_SCOPE, SCENARIO_RUN_SCOPE}),
        enabled=False,
    )
    headers = authenticated_headers(client)
    project = create_verified_project(client, headers)
    scenario = create_scenario(client, headers, project["id"])

    check_run_response = client.post(
        f"/projects/{project['id']}/check-runs", json={}, headers=headers
    )
    scenario_run_response = client.post(
        f"/projects/{project['id']}/scenarios/{scenario['id']}/runs", json={}, headers=headers
    )

    assert check_run_response.status_code == 201
    assert scenario_run_response.status_code == 201
    assert limiter.hits == []


def test_deploy_hook_does_not_use_up_the_manual_check_run_limit(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    limiter = install_limiter(monkeypatch, denied_scopes=frozenset({CHECK_RUN_SCOPE}))
    headers = authenticated_headers(client)
    project = create_verified_project(client, headers)
    token_response = client.post(
        f"/projects/{project['id']}/tokens", json={"name": "ci"}, headers=headers
    )
    assert token_response.status_code == 201

    response = client.post(
        f"/hooks/projects/{project['id']}/check-runs",
        json={},
        headers={"Authorization": f"Bearer {token_response.json()['token']}"},
    )

    # 수동 한도가 꽉 찬 계정이어도 배포 훅은 자기 한도(IP 기준)만 본다.
    assert response.status_code == 201
    assert limiter.hits_for(CHECK_RUN_SCOPE) == []


def test_manual_scenario_run_is_refused_past_the_account_limit(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    limiter = install_limiter(monkeypatch, denied_scopes=frozenset({SCENARIO_RUN_SCOPE}))
    headers = authenticated_headers(client)
    project = create_verified_project(client, headers)
    scenario = create_scenario(client, headers, project["id"])

    response = client.post(
        f"/projects/{project['id']}/scenarios/{scenario['id']}/runs", json={}, headers=headers
    )

    assert response.status_code == 429
    assert response.headers["Retry-After"] == "3600"
    assert response.json() == {"detail": "Too many requests. Try again later."}
    assert limiter.hits_for(SCENARIO_RUN_SCOPE) == [
        (account_key(SCENARIO_RUN_SCOPE, project), 60, 3600),
    ]
    assert count_rows(ScenarioRun) == 0


def test_manual_scenario_run_within_the_account_limit_is_created(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    limiter = install_limiter(monkeypatch)
    headers = authenticated_headers(client)
    project = create_verified_project(client, headers)
    scenario = create_scenario(client, headers, project["id"])

    response = client.post(
        f"/projects/{project['id']}/scenarios/{scenario['id']}/runs", json={}, headers=headers
    )

    assert response.status_code == 201
    assert [hit[0] for hit in limiter.hits_for(SCENARIO_RUN_SCOPE)] == [
        account_key(SCENARIO_RUN_SCOPE, project)
    ]


def test_scenarios_run_by_a_manual_check_count_as_one_check_not_as_scenario_runs(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    limiter = install_limiter(monkeypatch, denied_scopes=frozenset({SCENARIO_RUN_SCOPE}))
    headers = authenticated_headers(client)
    project = create_verified_project(client, headers)
    create_scenario(client, headers, project["id"])

    response = client.post(f"/projects/{project['id']}/check-runs", json={}, headers=headers)

    # 검사에 딸려 도는 시나리오는 그 검사 한 번으로 센다.
    assert response.status_code == 201
    assert count_rows(ScenarioRun) == 1
    assert len(limiter.hits_for(CHECK_RUN_SCOPE)) == 1
    assert limiter.hits_for(SCENARIO_RUN_SCOPE) == []


# --- 조사 요청 ------------------------------------------------------------------------
#
# 결과 화면의 "조사" 버튼은 검사를 다시 돌린다(조사 에이전트의 재검사). 따로 세지 않으면
# 수동 검사 한도를 다 쓴 계정이 이 버튼으로 검사를 계속 시작할 수 있다. 그래서 조사
# 요청은 직접 시작하는 검사와 같은 한도에서 센다. 장애가 열려 저절로 시작되는 조사는
# 이 길을 지나지 않는다.


def create_finished_check_run(project: dict[str, Any]) -> str:
    with get_testing_session() as session:
        check_run = CheckRun(
            project_id=UUID(project["id"]),
            requested_by_id=UUID(project["owner_id"]),
            status=CheckRunStatus.COMPLETED.value,
            trigger_source="scheduled",
        )
        session.add(check_run)
        session.commit()
        return str(check_run.id)


def capture_investigation_requests(monkeypatch: pytest.MonkeyPatch) -> list[UUID]:
    requested: list[UUID] = []

    def fake_enqueue(
        *, check_run_id: UUID, incident_id: UUID | None = None, trigger: str = "incident"
    ) -> str:
        requested.append(check_run_id)
        return "task-1"

    monkeypatch.setattr(scan_queue, "enqueue_agent_investigation", fake_enqueue)
    return requested


def investigation_url(project: dict[str, Any], check_run_id: str) -> str:
    return f"/projects/{project['id']}/check-runs/{check_run_id}/investigation"


def test_investigation_request_is_refused_once_the_manual_check_limit_is_used_up(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    limiter = install_limiter(monkeypatch, denied_scopes=frozenset({CHECK_RUN_SCOPE}))
    requested = capture_investigation_requests(monkeypatch)
    headers = authenticated_headers(client)
    project = create_verified_project(client, headers)
    check_run_id = create_finished_check_run(project)

    response = client.post(investigation_url(project, check_run_id), headers=headers)

    assert response.status_code == 429
    assert response.headers["Retry-After"] == "3600"
    assert response.json() == {"detail": "Too many requests. Try again later."}
    assert limiter.hits_for(CHECK_RUN_SCOPE) == [
        (account_key(CHECK_RUN_SCOPE, project), 20, 3600),
    ]
    assert requested == []


def test_investigation_request_uses_the_same_count_as_manual_checks(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    limiter = install_limiter(monkeypatch)
    requested = capture_investigation_requests(monkeypatch)
    headers = authenticated_headers(client)
    project = create_verified_project(client, headers)
    check_run_id = create_finished_check_run(project)

    check_response = client.post(f"/projects/{project['id']}/check-runs", json={}, headers=headers)
    investigation_response = client.post(investigation_url(project, check_run_id), headers=headers)

    assert check_response.status_code == 201
    assert investigation_response.status_code == 202
    assert requested == [UUID(check_run_id)]
    # 검사 한 번과 조사 요청 한 번이 같은 열쇠에 쌓인다.
    assert [hit[0] for hit in limiter.hits_for(CHECK_RUN_SCOPE)] == [
        account_key(CHECK_RUN_SCOPE, project)
    ] * 2


def test_reading_an_investigation_does_not_use_up_the_manual_check_limit(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    limiter = install_limiter(monkeypatch)
    headers = authenticated_headers(client)
    project = create_verified_project(client, headers)
    check_run_id = create_finished_check_run(project)

    response = client.get(investigation_url(project, check_run_id), headers=headers)

    assert response.status_code == 404
    assert limiter.hits_for(CHECK_RUN_SCOPE) == []


def test_investigation_request_without_login_does_not_use_up_the_manual_check_limit(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    limiter = install_limiter(monkeypatch)
    project = create_verified_project(client, authenticated_headers(client))
    check_run_id = create_finished_check_run(project)

    response = client.post(investigation_url(project, check_run_id))

    assert response.status_code == 401
    assert limiter.hits_for(CHECK_RUN_SCOPE) == []


def test_manual_run_limits_match_the_documented_values() -> None:
    """한도 값은 안내 페이지와 문서에 적혀 있다 — 조용히 바뀌지 않게 고정한다."""
    assert MAX_MANUAL_CHECK_RUNS_PER_HOUR == 20
    assert MAX_MANUAL_SCENARIO_RUNS_PER_HOUR == 60
    assert MANUAL_RUN_WINDOW_SECONDS == 3600
