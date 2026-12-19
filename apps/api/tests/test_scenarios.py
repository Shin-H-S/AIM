from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from aim_api.database import Base, get_db
from aim_api.limits import MAX_SCENARIOS_PER_PROJECT
from aim_api.main import app
from aim_api.models.scenario import StepResultStatus
from aim_api.services import projects as project_service
from aim_api.services import scan_queue
from aim_api.services import scenarios as scenario_service
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session


@pytest.fixture()
def client(api_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(project_service, "validate_service_url", lambda _: None)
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


def signup_payload(email: str) -> dict[str, str]:
    return {
        "email": email,
        "password": "correct horse battery staple",
    }


def authenticated_headers(client: TestClient, email: str = "owner@example.com") -> dict[str, str]:
    signup_response = client.post("/auth/signup", json=signup_payload(email))
    assert signup_response.status_code in {201, 409}
    login_response = client.post("/auth/login", json=signup_payload(email))
    assert login_response.status_code == 200
    token = login_response.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def project_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "name": "AIM Website",
        "service_url": "https://example.com",
        "description": "Public production site",
        "environment": "production",
        "scan_interval_minutes": 60,
        "response_time_threshold_ms": 2_000,
        "quality_score_threshold": 80,
    }
    payload.update(overrides)
    return payload


def create_project(client: TestClient, headers: dict[str, str]) -> dict[str, Any]:
    response = client.post("/projects", json=project_payload(), headers=headers)
    assert response.status_code == 201
    return cast(dict[str, Any], response.json())


def scenario_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "name": "Login flow",
        "description": "Critical login page smoke test",
        "is_active": True,
        "steps": [
            {"action": "navigate", "target": "https://example.com/login"},
            {"action": "fill", "target": "[name=email]", "value": "user@example.com"},
            {"action": "click", "target": "button[type=submit]"},
            {"action": "assert_url", "value": "https://example.com/dashboard"},
        ],
    }
    payload.update(overrides)
    return payload


def create_scenario(
    client: TestClient,
    *,
    project_id: str,
    headers: dict[str, str],
    **overrides: Any,
) -> dict[str, Any]:
    response = client.post(
        f"/projects/{project_id}/scenarios",
        json=scenario_payload(**overrides),
        headers=headers,
    )
    assert response.status_code == 201
    return cast(dict[str, Any], response.json())


def test_create_scenario_requires_authentication(client: TestClient) -> None:
    response = client.post(f"/projects/{uuid4()}/scenarios", json=scenario_payload())

    assert response.status_code == 401


def test_create_scenario(client: TestClient) -> None:
    headers = authenticated_headers(client)
    project = create_project(client, headers)

    response = client.post(
        f"/projects/{project['id']}/scenarios",
        json=scenario_payload(name="  Login flow  "),
        headers=headers,
    )

    assert response.status_code == 201
    body = response.json()
    assert UUID(body["id"])
    assert body["project_id"] == project["id"]
    assert body["name"] == "Login flow"
    assert body["description"] == "Critical login page smoke test"
    assert body["is_active"] is True
    assert [step["step_order"] for step in body["steps"]] == [1, 2, 3, 4]
    assert body["steps"][0]["action"] == "navigate"
    assert body["steps"][1]["target"] == "[name=email]"
    assert body["steps"][1]["value"] == "user@example.com"
    assert body["created_at"]
    assert body["updated_at"]


@pytest.mark.parametrize(
    ("step", "expected_status"),
    [
        ({"action": "navigate"}, 422),
        ({"action": "click"}, 422),
        ({"action": "fill", "target": "#email"}, 422),
        ({"action": "wait"}, 422),
        ({"action": "assert_text_exists"}, 422),
        ({"action": "assert_url"}, 422),
        ({"action": "take_screenshot"}, 201),
    ],
)
def test_create_scenario_validates_action_requirements(
    client: TestClient,
    step: dict[str, Any],
    expected_status: int,
) -> None:
    headers = authenticated_headers(client)
    project = create_project(client, headers)

    response = client.post(
        f"/projects/{project['id']}/scenarios",
        json=scenario_payload(steps=[step]),
        headers=headers,
    )

    assert response.status_code == expected_status


def create_scenarios(
    client: TestClient,
    *,
    project_id: str,
    headers: dict[str, str],
    count: int,
    **overrides: Any,
) -> None:
    for index in range(count):
        create_scenario(
            client,
            project_id=project_id,
            headers=headers,
            name=f"Scenario {index + 1}",
            **overrides,
        )


def list_scenario_names(
    client: TestClient, *, project_id: str, headers: dict[str, str]
) -> list[str]:
    response = client.get(f"/projects/{project_id}/scenarios", headers=headers)
    assert response.status_code == 200
    return [scenario["name"] for scenario in response.json()]


def test_create_scenario_allows_the_last_scenario_under_the_project_limit(
    client: TestClient,
) -> None:
    headers = authenticated_headers(client)
    project = create_project(client, headers)
    create_scenarios(
        client, project_id=project["id"], headers=headers, count=MAX_SCENARIOS_PER_PROJECT - 1
    )

    response = client.post(
        f"/projects/{project['id']}/scenarios",
        json=scenario_payload(name="Last"),
        headers=headers,
    )

    assert response.status_code == 201


def test_create_scenario_rejects_a_scenario_past_the_project_limit(client: TestClient) -> None:
    headers = authenticated_headers(client)
    project = create_project(client, headers)
    create_scenarios(
        client, project_id=project["id"], headers=headers, count=MAX_SCENARIOS_PER_PROJECT
    )

    response = client.post(
        f"/projects/{project['id']}/scenarios",
        json=scenario_payload(name="One too many"),
        headers=headers,
    )

    assert response.status_code == 409
    assert response.json() == {"detail": "Scenario limit reached."}
    names = list_scenario_names(client, project_id=project["id"], headers=headers)
    assert len(names) == MAX_SCENARIOS_PER_PROJECT
    assert "One too many" not in names


def test_scenario_limit_counts_scenarios_that_are_turned_off(client: TestClient) -> None:
    headers = authenticated_headers(client)
    project = create_project(client, headers)
    create_scenarios(
        client,
        project_id=project["id"],
        headers=headers,
        count=MAX_SCENARIOS_PER_PROJECT,
        is_active=False,
    )

    response = client.post(
        f"/projects/{project['id']}/scenarios",
        json=scenario_payload(),
        headers=headers,
    )

    assert response.status_code == 409


def test_scenario_limit_is_counted_per_project(client: TestClient) -> None:
    headers = authenticated_headers(client)
    full_project = create_project(client, headers)
    other_project = create_project(client, headers)
    create_scenarios(
        client, project_id=full_project["id"], headers=headers, count=MAX_SCENARIOS_PER_PROJECT
    )

    response = client.post(
        f"/projects/{other_project['id']}/scenarios",
        json=scenario_payload(),
        headers=headers,
    )

    assert response.status_code == 201


def test_deleting_a_scenario_frees_a_slot_under_the_project_limit(client: TestClient) -> None:
    headers = authenticated_headers(client)
    project = create_project(client, headers)
    create_scenarios(
        client, project_id=project["id"], headers=headers, count=MAX_SCENARIOS_PER_PROJECT
    )
    removed = client.get(f"/projects/{project['id']}/scenarios", headers=headers).json()[0]
    delete_response = client.delete(
        f"/projects/{project['id']}/scenarios/{removed['id']}", headers=headers
    )
    assert delete_response.status_code == 204

    response = client.post(
        f"/projects/{project['id']}/scenarios",
        json=scenario_payload(name="Replacement"),
        headers=headers,
    )

    assert response.status_code == 201


def test_list_scenarios(client: TestClient) -> None:
    headers = authenticated_headers(client)
    project = create_project(client, headers)
    first_scenario = create_scenario(
        client, project_id=project["id"], headers=headers, name="First"
    )
    second_scenario = create_scenario(
        client,
        project_id=project["id"],
        headers=headers,
        name="Second",
    )

    response = client.get(f"/projects/{project['id']}/scenarios", headers=headers)

    assert response.status_code == 200
    body = response.json()
    assert [scenario["id"] for scenario in body] == [second_scenario["id"], first_scenario["id"]]


def test_get_scenario(client: TestClient) -> None:
    headers = authenticated_headers(client)
    project = create_project(client, headers)
    scenario = create_scenario(client, project_id=project["id"], headers=headers)

    response = client.get(
        f"/projects/{project['id']}/scenarios/{scenario['id']}",
        headers=headers,
    )

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == scenario["id"]
    assert [step["step_order"] for step in body["steps"]] == [1, 2, 3, 4]


def test_update_scenario_replaces_steps(client: TestClient) -> None:
    headers = authenticated_headers(client)
    project = create_project(client, headers)
    scenario = create_scenario(client, project_id=project["id"], headers=headers)

    response = client.patch(
        f"/projects/{project['id']}/scenarios/{scenario['id']}",
        json={
            "name": "Checkout smoke",
            "description": None,
            "is_active": False,
            "steps": [
                {"action": "navigate", "target": "https://example.com/cart"},
                {"action": "assert_text_exists", "value": "Cart"},
            ],
        },
        headers=headers,
    )

    assert response.status_code == 200
    body = response.json()
    assert body["name"] == "Checkout smoke"
    assert body["description"] is None
    assert body["is_active"] is False
    assert [step["step_order"] for step in body["steps"]] == [1, 2]
    assert [step["action"] for step in body["steps"]] == ["navigate", "assert_text_exists"]


def test_update_scenario_requires_at_least_one_field(client: TestClient) -> None:
    headers = authenticated_headers(client)
    project = create_project(client, headers)
    scenario = create_scenario(client, project_id=project["id"], headers=headers)

    response = client.patch(
        f"/projects/{project['id']}/scenarios/{scenario['id']}",
        json={},
        headers=headers,
    )

    assert response.status_code == 422


def test_delete_scenario(client: TestClient) -> None:
    headers = authenticated_headers(client)
    project = create_project(client, headers)
    scenario = create_scenario(client, project_id=project["id"], headers=headers)

    delete_response = client.delete(
        f"/projects/{project['id']}/scenarios/{scenario['id']}",
        headers=headers,
    )
    get_response = client.get(
        f"/projects/{project['id']}/scenarios/{scenario['id']}",
        headers=headers,
    )

    assert delete_response.status_code == 204
    assert get_response.status_code == 404


def test_create_scenario_run(client: TestClient) -> None:
    headers = authenticated_headers(client)
    project = create_project(client, headers)
    scenario = create_scenario(client, project_id=project["id"], headers=headers)

    response = client.post(
        f"/projects/{project['id']}/scenarios/{scenario['id']}/runs",
        json={},
        headers=headers,
    )

    assert response.status_code == 201
    body = response.json()
    assert UUID(body["id"])
    assert body["project_id"] == project["id"]
    assert body["scenario_id"] == scenario["id"]
    assert body["check_run_id"] is None
    assert UUID(body["requested_by_id"])
    assert body["status"] == "QUEUED"
    assert body["trigger_source"] == "manual"
    assert body["failure_reason"] is None
    assert body["queued_at"]
    assert body["started_at"] is None
    assert body["finished_at"] is None
    assert body["duration_ms"] is None


def test_create_scenario_run_enqueues_worker_task(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    enqueued_scenario_run_ids: list[str] = []

    def fake_enqueue_scenario_run(*, scenario_run_id: UUID) -> str:
        enqueued_scenario_run_ids.append(str(scenario_run_id))
        return str(scenario_run_id)

    monkeypatch.setattr(scan_queue, "enqueue_scenario_run", fake_enqueue_scenario_run)
    headers = authenticated_headers(client)
    project = create_project(client, headers)
    scenario = create_scenario(client, project_id=project["id"], headers=headers)

    response = client.post(
        f"/projects/{project['id']}/scenarios/{scenario['id']}/runs",
        json={},
        headers=headers,
    )

    assert response.status_code == 201
    assert enqueued_scenario_run_ids == [response.json()["id"]]


def test_create_scenario_run_rejects_inactive_scenario(client: TestClient) -> None:
    headers = authenticated_headers(client)
    project = create_project(client, headers)
    scenario = create_scenario(
        client,
        project_id=project["id"],
        headers=headers,
        is_active=False,
    )

    response = client.post(
        f"/projects/{project['id']}/scenarios/{scenario['id']}/runs",
        json={},
        headers=headers,
    )

    assert response.status_code == 409
    assert response.json() == {
        "detail": "Scenario must be active before creating a scenario run.",
    }


def test_create_scenario_run_returns_503_when_queue_is_unavailable(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_enqueue_scenario_run(*, scenario_run_id: UUID) -> str:
        _ = scenario_run_id
        raise scan_queue.ScanQueueUnavailableError

    monkeypatch.setattr(scan_queue, "enqueue_scenario_run", fake_enqueue_scenario_run)
    headers = authenticated_headers(client)
    project = create_project(client, headers)
    scenario = create_scenario(client, project_id=project["id"], headers=headers)

    response = client.post(
        f"/projects/{project['id']}/scenarios/{scenario['id']}/runs",
        json={},
        headers=headers,
    )

    assert response.status_code == 503
    assert response.json() == {"detail": "Scan queue is unavailable."}
    with get_testing_session() as session:
        scenario_runs = scenario_service.list_scenario_runs(
            session,
            project_id=UUID(project["id"]),
            scenario_id=UUID(scenario["id"]),
            limit=50,
            offset=0,
        )
        assert len(scenario_runs) == 1
        assert scenario_runs[0].status == "FAILED"
        assert scenario_runs[0].failure_reason == "Scan queue is unavailable."
        assert scenario_runs[0].finished_at is not None


def test_list_scenario_runs(client: TestClient) -> None:
    headers = authenticated_headers(client)
    project = create_project(client, headers)
    scenario = create_scenario(client, project_id=project["id"], headers=headers)
    first_run_response = client.post(
        f"/projects/{project['id']}/scenarios/{scenario['id']}/runs",
        json={},
        headers=headers,
    )
    second_run_response = client.post(
        f"/projects/{project['id']}/scenarios/{scenario['id']}/runs",
        json={},
        headers=headers,
    )
    assert first_run_response.status_code == 201
    assert second_run_response.status_code == 201

    response = client.get(
        f"/projects/{project['id']}/scenarios/{scenario['id']}/runs",
        headers=headers,
    )

    assert response.status_code == 200
    body = response.json()
    assert [scenario_run["id"] for scenario_run in body] == [
        second_run_response.json()["id"],
        first_run_response.json()["id"],
    ]


def test_get_scenario_run_includes_step_results(client: TestClient) -> None:
    headers = authenticated_headers(client)
    project = create_project(client, headers)
    scenario = create_scenario(client, project_id=project["id"], headers=headers)
    create_run_response = client.post(
        f"/projects/{project['id']}/scenarios/{scenario['id']}/runs",
        json={},
        headers=headers,
    )
    assert create_run_response.status_code == 201
    scenario_run = create_run_response.json()

    with get_testing_session() as session:
        scenario_service.record_step_result(
            session,
            scenario_run_id=UUID(scenario_run["id"]),
            test_step_id=UUID(scenario["steps"][0]["id"]),
            step_order=1,
            action="navigate",
            target="https://example.com/login",
            status=StepResultStatus.PASSED,
            started_at=datetime.now(UTC),
            finished_at=datetime.now(UTC),
            duration_ms=10,
            error_message=None,
        )
        scenario_service.record_console_error(
            session,
            scenario_run_id=UUID(scenario_run["id"]),
            level="error",
            message="Client crashed",
            source_url="https://example.com/app.js",
            line_number=10,
            column_number=2,
        )
        scenario_service.record_network_failure(
            session,
            scenario_run_id=UUID(scenario_run["id"]),
            request_url="https://example.com/api",
            method="GET",
            resource_type="fetch",
            failure_text="net::ERR_FAILED",
        )

    response = client.get(
        f"/projects/{project['id']}/scenarios/{scenario['id']}/runs/{scenario_run['id']}",
        headers=headers,
    )

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == scenario_run["id"]
    assert len(body["step_results"]) == 1
    assert body["step_results"][0]["status"] == "PASSED"
    assert body["step_results"][0]["action"] == "navigate"
    assert body["step_results"][0]["duration_ms"] == 10
    assert body["step_results"][0]["failure_screenshot_artifact_id"] is None
    assert len(body["console_errors"]) == 1
    assert body["console_errors"][0]["level"] == "error"
    assert body["console_errors"][0]["message"] == "Client crashed"
    assert body["console_errors"][0]["source_url"] == "https://example.com/app.js"
    assert body["console_errors"][0]["line_number"] == 10
    assert body["console_errors"][0]["column_number"] == 2
    assert len(body["network_failures"]) == 1
    assert body["network_failures"][0]["request_url"] == "https://example.com/api"
    assert body["network_failures"][0]["method"] == "GET"
    assert body["network_failures"][0]["resource_type"] == "fetch"
    assert body["network_failures"][0]["failure_text"] == "net::ERR_FAILED"


def test_other_user_cannot_manage_scenario(client: TestClient) -> None:
    owner_headers = authenticated_headers(client, email="owner@example.com")
    other_headers = authenticated_headers(client, email="other@example.com")
    project = create_project(client, owner_headers)
    scenario = create_scenario(client, project_id=project["id"], headers=owner_headers)

    list_response = client.get(f"/projects/{project['id']}/scenarios", headers=other_headers)
    get_response = client.get(
        f"/projects/{project['id']}/scenarios/{scenario['id']}",
        headers=other_headers,
    )

    assert list_response.status_code == 404
    assert list_response.json() == {"detail": "Project not found."}
    assert get_response.status_code == 404
    assert get_response.json() == {"detail": "Project not found."}


def test_other_user_cannot_manage_scenario_runs(client: TestClient) -> None:
    owner_headers = authenticated_headers(client, email="owner@example.com")
    other_headers = authenticated_headers(client, email="other@example.com")
    project = create_project(client, owner_headers)
    scenario = create_scenario(client, project_id=project["id"], headers=owner_headers)
    run_response = client.post(
        f"/projects/{project['id']}/scenarios/{scenario['id']}/runs",
        json={},
        headers=owner_headers,
    )
    assert run_response.status_code == 201

    list_response = client.get(
        f"/projects/{project['id']}/scenarios/{scenario['id']}/runs",
        headers=other_headers,
    )
    get_response = client.get(
        f"/projects/{project['id']}/scenarios/{scenario['id']}/runs/{run_response.json()['id']}",
        headers=other_headers,
    )

    assert list_response.status_code == 404
    assert list_response.json() == {"detail": "Project not found."}
    assert get_response.status_code == 404
    assert get_response.json() == {"detail": "Project not found."}


def test_scenario_tables_are_registered_in_metadata() -> None:
    assert "test_scenarios" in Base.metadata.tables
    assert "test_steps" in Base.metadata.tables
    assert "scenario_runs" in Base.metadata.tables
    assert "step_results" in Base.metadata.tables
    assert "artifacts" in Base.metadata.tables
    assert "console_errors" in Base.metadata.tables
    assert "network_failures" in Base.metadata.tables
