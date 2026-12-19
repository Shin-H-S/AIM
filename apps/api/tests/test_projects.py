from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from aim_api.database import Base
from aim_api.limits import MAX_PROJECTS_PER_USER
from aim_api.models import Project
from aim_api.services import domain_verification
from aim_api.services import projects as project_service
from aim_api.url_validation import UrlValidationError
from fastapi.testclient import TestClient


@pytest.fixture()
def client(api_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(project_service, "validate_service_url", lambda _: None)
    return api_client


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


def create_project(client: TestClient, **overrides: Any) -> dict[str, Any]:
    headers = overrides.pop("headers", authenticated_headers(client))
    response = client.post("/projects", json=project_payload(**overrides), headers=headers)
    assert response.status_code == 201
    return cast(dict[str, Any], response.json())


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


def test_create_project_requires_authentication(client: TestClient) -> None:
    response = client.post("/projects", json=project_payload())

    assert response.status_code == 401
    # auto_error=False 전환으로 401 본문이 우리 메시지로 바뀌었다 — 계약은 401 그 자체다.
    assert response.json() == {"detail": "Could not validate credentials."}


def test_create_project(client: TestClient) -> None:
    response = client.post(
        "/projects",
        json=project_payload(name="  AIM API  "),
        headers=authenticated_headers(client),
    )

    assert response.status_code == 201
    body = response.json()
    assert UUID(body["id"])
    assert UUID(body["owner_id"])
    assert body["name"] == "AIM API"
    assert body["service_url"] == "https://example.com/"
    assert body["description"] == "Public production site"
    assert body["environment"] == "production"
    assert body["scan_interval_minutes"] == 60
    assert body["response_time_threshold_ms"] == 2_000
    assert body["quality_score_threshold"] == 80
    assert body["alert_email_enabled"] is False
    assert body["alert_recipient_email"] is None
    assert body["alert_webhook_url"] is None
    assert body["is_verified"] is False
    assert body["created_at"]
    assert body["updated_at"]


def test_list_projects(client: TestClient) -> None:
    headers = authenticated_headers(client)
    first_project = create_project(client, headers=headers, name="First")
    second_project = create_project(client, headers=headers, name="Second")

    response = client.get("/projects", headers=headers)

    assert response.status_code == 200
    body = response.json()
    assert [project["id"] for project in body] == [second_project["id"], first_project["id"]]


def test_get_project(client: TestClient) -> None:
    headers = authenticated_headers(client)
    project = create_project(client, headers=headers)

    response = client.get(f"/projects/{project['id']}", headers=headers)

    assert response.status_code == 200
    assert response.json()["id"] == project["id"]
    assert response.json()["is_verified"] is False


def test_get_project_returns_404_for_missing_project(client: TestClient) -> None:
    response = client.get(f"/projects/{uuid4()}", headers=authenticated_headers(client))

    assert response.status_code == 404
    assert response.json() == {"detail": "Project not found."}


def test_update_project(client: TestClient) -> None:
    headers = authenticated_headers(client)
    project = create_project(client, headers=headers)

    response = client.patch(
        f"/projects/{project['id']}",
        json={
            "name": "Updated AIM",
            "description": None,
            "environment": "staging",
            "quality_score_threshold": 90,
            "alert_email_enabled": True,
            "alert_recipient_email": " Alerts@Example.COM ",
        },
        headers=headers,
    )

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == project["id"]
    assert body["name"] == "Updated AIM"
    assert body["description"] is None
    assert body["environment"] == "staging"
    assert body["quality_score_threshold"] == 90
    assert body["alert_email_enabled"] is True
    assert body["alert_recipient_email"] == "alerts@example.com"


def test_create_project_stores_alert_webhook_url(client: TestClient) -> None:
    webhook_url = "https://hooks.slack.com/services/T000/B000/XXXX"

    project = create_project(client, alert_webhook_url=webhook_url)

    assert project["alert_webhook_url"] == webhook_url


def test_create_project_rejects_unsafe_alert_webhook_url(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def reject_loopback_url(url: str) -> None:
        if "127.0.0.1" in url:
            raise UrlValidationError("Service URL host is not allowed.")

    monkeypatch.setattr(project_service, "validate_service_url", reject_loopback_url)

    response = client.post(
        "/projects",
        json=project_payload(alert_webhook_url="https://127.0.0.1/hook"),
        headers=authenticated_headers(client),
    )

    assert response.status_code == 422


def test_update_project_sets_and_clears_alert_webhook_url(client: TestClient) -> None:
    headers = authenticated_headers(client)
    project = create_project(client, headers=headers)
    webhook_url = "https://hooks.slack.com/services/T000/B000/XXXX"

    set_response = client.patch(
        f"/projects/{project['id']}",
        json={"alert_webhook_url": webhook_url},
        headers=headers,
    )

    assert set_response.status_code == 200
    assert set_response.json()["alert_webhook_url"] == webhook_url

    clear_response = client.patch(
        f"/projects/{project['id']}",
        json={"alert_webhook_url": None},
        headers=headers,
    )

    assert clear_response.status_code == 200
    assert clear_response.json()["alert_webhook_url"] is None


def test_update_project_requires_at_least_one_field(client: TestClient) -> None:
    headers = authenticated_headers(client)
    project = create_project(client, headers=headers)

    response = client.patch(f"/projects/{project['id']}", json={}, headers=headers)

    assert response.status_code == 422


def test_delete_project(client: TestClient) -> None:
    headers = authenticated_headers(client)
    project = create_project(client, headers=headers)

    delete_response = client.delete(f"/projects/{project['id']}", headers=headers)
    get_response = client.get(f"/projects/{project['id']}", headers=headers)

    assert delete_response.status_code == 204
    assert get_response.status_code == 404


@pytest.mark.parametrize("minutes", [1, 29])
def test_create_project_rejects_a_scan_interval_below_the_floor(
    client: TestClient, minutes: int
) -> None:
    response = client.post(
        "/projects",
        json=project_payload(scan_interval_minutes=minutes),
        headers=authenticated_headers(client),
    )

    assert response.status_code == 422


def test_create_project_accepts_the_shortest_allowed_scan_interval(client: TestClient) -> None:
    response = client.post(
        "/projects",
        json=project_payload(scan_interval_minutes=30),
        headers=authenticated_headers(client),
    )

    assert response.status_code == 201
    assert response.json()["scan_interval_minutes"] == 30


def test_update_project_rejects_a_scan_interval_below_the_floor(client: TestClient) -> None:
    headers = authenticated_headers(client)
    project = create_project(client, headers=headers)

    response = client.patch(
        f"/projects/{project['id']}", json={"scan_interval_minutes": 29}, headers=headers
    )

    assert response.status_code == 422
    stored = client.get(f"/projects/{project['id']}", headers=headers).json()
    assert stored["scan_interval_minutes"] == 60


def test_update_project_accepts_the_shortest_allowed_scan_interval(client: TestClient) -> None:
    headers = authenticated_headers(client)
    project = create_project(client, headers=headers)

    response = client.patch(
        f"/projects/{project['id']}", json={"scan_interval_minutes": 30}, headers=headers
    )

    assert response.status_code == 200
    assert response.json()["scan_interval_minutes"] == 30


def create_projects(client: TestClient, headers: dict[str, str], count: int) -> None:
    for index in range(count):
        create_project(client, headers=headers, name=f"Project {index + 1}")


def test_create_project_allows_the_last_project_under_the_account_limit(
    client: TestClient,
) -> None:
    headers = authenticated_headers(client)
    create_projects(client, headers, MAX_PROJECTS_PER_USER - 1)

    response = client.post("/projects", json=project_payload(name="Last"), headers=headers)

    assert response.status_code == 201


def test_create_project_rejects_a_project_past_the_account_limit(client: TestClient) -> None:
    headers = authenticated_headers(client)
    create_projects(client, headers, MAX_PROJECTS_PER_USER)

    response = client.post("/projects", json=project_payload(name="One too many"), headers=headers)

    assert response.status_code == 409
    assert response.json() == {"detail": "Project limit reached."}
    names = [project["name"] for project in client.get("/projects", headers=headers).json()]
    assert len(names) == MAX_PROJECTS_PER_USER
    assert "One too many" not in names


def test_project_limit_is_counted_per_account(client: TestClient) -> None:
    create_projects(
        client, authenticated_headers(client, email="full@example.com"), MAX_PROJECTS_PER_USER
    )

    response = client.post(
        "/projects",
        json=project_payload(),
        headers=authenticated_headers(client, email="other@example.com"),
    )

    assert response.status_code == 201


def test_deleting_a_project_frees_a_slot_under_the_account_limit(client: TestClient) -> None:
    headers = authenticated_headers(client)
    create_projects(client, headers, MAX_PROJECTS_PER_USER)
    removed = client.get("/projects", headers=headers).json()[0]
    assert client.delete(f"/projects/{removed['id']}", headers=headers).status_code == 204

    response = client.post("/projects", json=project_payload(name="Replacement"), headers=headers)

    assert response.status_code == 201


def test_unsafe_service_url_is_still_reported_at_the_account_limit(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """상한에 걸린 계정도 주소 오류는 주소 오류로 듣는다 — 검증이 잠금보다 먼저다."""
    headers = authenticated_headers(client)
    create_projects(client, headers, MAX_PROJECTS_PER_USER)

    def reject(_: str) -> None:
        raise UrlValidationError("blocked")

    monkeypatch.setattr(project_service, "validate_service_url", reject)

    response = client.post("/projects", json=project_payload(), headers=headers)

    assert response.status_code == 422
    assert response.json() == {"detail": "Service URL is not allowed."}


def test_create_project_rejects_invalid_environment(client: TestClient) -> None:
    response = client.post(
        "/projects",
        json=project_payload(environment="qa"),
        headers=authenticated_headers(client),
    )

    assert response.status_code == 422


def test_create_project_rejects_non_http_service_url(client: TestClient) -> None:
    response = client.post(
        "/projects",
        json=project_payload(service_url="file:///tmp/aim"),
        headers=authenticated_headers(client),
    )

    assert response.status_code == 422


def test_create_project_rejects_invalid_alert_recipient_email(client: TestClient) -> None:
    response = client.post(
        "/projects",
        json=project_payload(alert_recipient_email="not-an-email"),
        headers=authenticated_headers(client),
    )

    assert response.status_code == 422


def test_create_project_rejects_unsafe_service_url(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def reject_service_url(_: str) -> None:
        raise UrlValidationError("Internal details must not be exposed.")

    monkeypatch.setattr(project_service, "validate_service_url", reject_service_url)

    response = client.post(
        "/projects",
        json=project_payload(service_url="https://internal.example.com"),
        headers=authenticated_headers(client),
    )

    assert response.status_code == 422
    assert response.json() == {"detail": "Service URL is not allowed."}
    assert "internal.example.com" not in response.text


def test_update_project_rejects_unsafe_service_url(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = authenticated_headers(client)
    project = create_project(client, headers=headers)

    def reject_service_url(_: str) -> None:
        raise UrlValidationError("Internal details must not be exposed.")

    monkeypatch.setattr(project_service, "validate_service_url", reject_service_url)

    response = client.patch(
        f"/projects/{project['id']}",
        json={"service_url": "https://internal.example.com"},
        headers=headers,
    )

    assert response.status_code == 422
    assert response.json() == {"detail": "Service URL is not allowed."}
    assert "Internal details" not in response.text


def test_get_project_verification(client: TestClient) -> None:
    headers = authenticated_headers(client)
    project = create_project(client, headers=headers)

    response = client.get(f"/projects/{project['id']}/verification", headers=headers)

    assert response.status_code == 200
    body = response.json()
    assert body["project_id"] == project["id"]
    assert body["verification_token"].startswith("aim_verify_")
    assert body["meta_tag"] == (
        f'<meta name="aim-verification" content="{body["verification_token"]}" />'
    )
    assert body["is_verified"] is False
    assert body["verified_at"] is None


def test_other_user_cannot_get_project_verification(client: TestClient) -> None:
    owner_headers = authenticated_headers(client, "owner@example.com")
    other_headers = authenticated_headers(client, "other@example.com")
    owner_project = create_project(client, headers=owner_headers)

    response = client.get(f"/projects/{owner_project['id']}/verification", headers=other_headers)

    assert response.status_code == 404


def test_verify_project_domain(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = authenticated_headers(client)
    project = create_project(client, headers=headers)
    verification = client.get(f"/projects/{project['id']}/verification", headers=headers).json()
    token = verification["verification_token"]

    monkeypatch.setattr(
        domain_verification,
        "fetch_verification_html",
        lambda _: f'<html><head><meta name="aim-verification" content="{token}" /></head></html>',
    )

    response = client.post(f"/projects/{project['id']}/verify", headers=headers)
    project_response = client.get(f"/projects/{project['id']}", headers=headers)

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "verified"
    assert body["is_verified"] is True
    assert body["verified_at"] is not None
    assert project_response.json()["is_verified"] is True


def test_verify_project_domain_fails_without_meta_tag(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = authenticated_headers(client)
    project = create_project(client, headers=headers)

    monkeypatch.setattr(
        domain_verification,
        "fetch_verification_html",
        lambda _: "<html><head></head><body>No token</body></html>",
    )

    response = client.post(f"/projects/{project['id']}/verify", headers=headers)

    assert response.status_code == 400
    assert response.json() == {"detail": "Domain verification failed."}
    assert "No token" not in response.text


def create_verified_project(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    headers: dict[str, str],
) -> dict[str, Any]:
    """https://example.com 을 실제 인증 엔드포인트로 인증한 프로젝트."""
    project = create_project(client, headers=headers)
    verification = client.get(f"/projects/{project['id']}/verification", headers=headers).json()
    token = verification["verification_token"]
    monkeypatch.setattr(
        domain_verification,
        "fetch_verification_html",
        lambda _: f'<html><head><meta name="aim-verification" content="{token}" /></head></html>',
    )

    response = client.post(f"/projects/{project['id']}/verify", headers=headers)

    assert response.status_code == 200
    assert response.json()["is_verified"] is True
    return project


@pytest.mark.parametrize(
    "new_service_url",
    [
        "https://example.org",
        "https://www.example.com",
        "https://app.example.com",
        "https://example.com.attacker.test",
        "https://attacker.test/example.com",
        "https://attacker.test/?next=https://example.com",
    ],
)
def test_update_project_resets_verification_when_the_host_changes(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    new_service_url: str,
) -> None:
    headers = authenticated_headers(client)
    project = create_verified_project(client, monkeypatch, headers)

    response = client.patch(
        f"/projects/{project['id']}",
        json={"service_url": new_service_url},
        headers=headers,
    )

    assert response.status_code == 200
    assert response.json()["is_verified"] is False
    verification = client.get(f"/projects/{project['id']}/verification", headers=headers).json()
    assert verification["is_verified"] is False
    assert verification["verified_at"] is None


@pytest.mark.parametrize(
    "new_service_url",
    [
        "https://example.com/pricing",
        "https://example.com/?ref=aim",
        "https://EXAMPLE.com",
        "http://example.com",
        "https://example.com:8443",
    ],
)
def test_update_project_keeps_verification_when_the_host_is_unchanged(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    new_service_url: str,
) -> None:
    headers = authenticated_headers(client)
    project = create_verified_project(client, monkeypatch, headers)
    verified_at = client.get(f"/projects/{project['id']}/verification", headers=headers).json()[
        "verified_at"
    ]

    response = client.patch(
        f"/projects/{project['id']}",
        json={"service_url": new_service_url},
        headers=headers,
    )

    assert response.status_code == 200
    assert response.json()["is_verified"] is True
    verification = client.get(f"/projects/{project['id']}/verification", headers=headers).json()
    assert verification["verified_at"] == verified_at


def test_update_project_keeps_verification_when_the_service_url_is_not_sent(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = authenticated_headers(client)
    project = create_verified_project(client, monkeypatch, headers)

    response = client.patch(
        f"/projects/{project['id']}",
        json={"name": "Renamed", "scan_interval_minutes": 120},
        headers=headers,
    )

    assert response.status_code == 200
    assert response.json()["is_verified"] is True


def test_rejected_service_url_leaves_verification_untouched(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = authenticated_headers(client)
    project = create_verified_project(client, monkeypatch, headers)

    def reject_service_url(_: str) -> None:
        raise UrlValidationError("Internal details must not be exposed.")

    monkeypatch.setattr(project_service, "validate_service_url", reject_service_url)

    response = client.patch(
        f"/projects/{project['id']}",
        json={"service_url": "https://internal.example.org"},
        headers=headers,
    )
    stored = client.get(f"/projects/{project['id']}", headers=headers).json()

    assert response.status_code == 422
    assert stored["service_url"] == "https://example.com/"
    assert stored["is_verified"] is True


def test_host_change_blocks_new_check_runs_until_the_new_host_is_verified(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = authenticated_headers(client)
    project = create_verified_project(client, monkeypatch, headers)

    client.patch(
        f"/projects/{project['id']}",
        json={"service_url": "https://example.org"},
        headers=headers,
    )
    response = client.post(f"/projects/{project['id']}/check-runs", json={}, headers=headers)

    assert response.status_code == 409
    assert response.json() == {
        "detail": "Project must be verified before creating a check run.",
    }


def test_same_meta_tag_verifies_the_new_host_after_a_host_change(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = authenticated_headers(client)
    project = create_verified_project(client, monkeypatch, headers)
    token = client.get(f"/projects/{project['id']}/verification", headers=headers).json()[
        "verification_token"
    ]
    client.patch(
        f"/projects/{project['id']}",
        json={"service_url": "https://example.org"},
        headers=headers,
    )
    fetched_urls: list[str] = []

    def serve_meta_tag(url: str) -> str:
        fetched_urls.append(url)
        return f'<html><head><meta name="aim-verification" content="{token}" /></head></html>'

    monkeypatch.setattr(domain_verification, "fetch_verification_html", serve_meta_tag)

    unverified = client.get(f"/projects/{project['id']}/verification", headers=headers).json()
    response = client.post(f"/projects/{project['id']}/verify", headers=headers)

    # 토큰은 그대로다 — 사이트를 새 도메인으로 옮긴 사용자는 태그를 다시 심지 않아도 된다.
    assert unverified["verification_token"] == token
    assert unverified["is_verified"] is False
    assert response.status_code == 200
    assert response.json()["is_verified"] is True
    # 재인증은 새 주소를 확인한다.
    assert fetched_urls == ["https://example.org/"]


def test_verification_is_not_stamped_on_a_host_swapped_in_while_the_tag_was_being_fetched(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = authenticated_headers(client)
    project = create_project(client, headers=headers)
    token = client.get(f"/projects/{project['id']}/verification", headers=headers).json()[
        "verification_token"
    ]

    def serve_meta_tag_after_the_host_changes(_: str) -> str:
        # 인증 확인이 example.com의 응답을 기다리는 사이에 서비스 URL이 다른 호스트로 바뀐다.
        # 응답 시간은 대상 사이트가 정하므로, 이 틈은 사이트 주인이 원하는 만큼 벌릴 수 있다.
        swapped = client.patch(
            f"/projects/{project['id']}",
            json={"service_url": "https://example.org"},
            headers=headers,
        )
        assert swapped.status_code == 200
        return f'<html><head><meta name="aim-verification" content="{token}" /></head></html>'

    monkeypatch.setattr(
        domain_verification,
        "fetch_verification_html",
        serve_meta_tag_after_the_host_changes,
    )

    response = client.post(f"/projects/{project['id']}/verify", headers=headers)
    stored = client.get(f"/projects/{project['id']}", headers=headers).json()

    # 태그는 example.com에서 확인했다 — 그 증명을 example.org에 찍으면 안 된다.
    assert response.status_code == 400
    assert response.json() == {"detail": "Domain verification failed."}
    assert stored["service_url"] == "https://example.org/"
    assert stored["is_verified"] is False


def test_host_change_resets_a_verification_that_landed_while_the_new_url_was_being_validated(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = authenticated_headers(client)
    project = create_project(client, headers=headers)
    token = client.get(f"/projects/{project['id']}/verification", headers=headers).json()[
        "verification_token"
    ]
    monkeypatch.setattr(
        domain_verification,
        "fetch_verification_html",
        lambda _: f'<html><head><meta name="aim-verification" content="{token}" /></head></html>',
    )

    def verify_the_old_host_then_accept(_: str) -> None:
        # 새 URL의 DNS를 확인하는 사이에, 다른 요청이 example.com 인증을 끝낸다.
        verified = client.post(f"/projects/{project['id']}/verify", headers=headers)
        assert verified.status_code == 200
        assert verified.json()["is_verified"] is True

    monkeypatch.setattr(project_service, "validate_service_url", verify_the_old_host_then_accept)

    response = client.patch(
        f"/projects/{project['id']}",
        json={"service_url": "https://example.org"},
        headers=headers,
    )
    verification = client.get(f"/projects/{project['id']}/verification", headers=headers).json()

    # URL 변경은 요청을 시작할 때 읽어 둔 "미인증"을 믿으면 안 된다.
    assert response.status_code == 200
    assert response.json()["service_url"] == "https://example.org/"
    assert response.json()["is_verified"] is False
    assert verification["is_verified"] is False
    assert verification["verified_at"] is None


def test_list_projects_returns_only_current_users_projects(client: TestClient) -> None:
    owner_headers = authenticated_headers(client, "owner@example.com")
    other_headers = authenticated_headers(client, "other@example.com")
    owner_project = create_project(client, headers=owner_headers, name="Owner Project")
    create_project(client, headers=other_headers, name="Other Project")

    response = client.get("/projects", headers=owner_headers)

    assert response.status_code == 200
    body = response.json()
    assert [project["id"] for project in body] == [owner_project["id"]]


def test_other_user_cannot_read_project(client: TestClient) -> None:
    owner_headers = authenticated_headers(client, "owner@example.com")
    other_headers = authenticated_headers(client, "other@example.com")
    owner_project = create_project(client, headers=owner_headers)

    response = client.get(f"/projects/{owner_project['id']}", headers=other_headers)

    assert response.status_code == 404
    assert response.json() == {"detail": "Project not found."}


def test_other_user_cannot_update_project(client: TestClient) -> None:
    owner_headers = authenticated_headers(client, "owner@example.com")
    other_headers = authenticated_headers(client, "other@example.com")
    owner_project = create_project(client, headers=owner_headers)

    response = client.patch(
        f"/projects/{owner_project['id']}",
        json={"name": "Hijacked"},
        headers=other_headers,
    )
    owner_response = client.get(f"/projects/{owner_project['id']}", headers=owner_headers)

    assert response.status_code == 404
    assert owner_response.json()["name"] == "AIM Website"


def test_other_user_cannot_delete_project(client: TestClient) -> None:
    owner_headers = authenticated_headers(client, "owner@example.com")
    other_headers = authenticated_headers(client, "other@example.com")
    owner_project = create_project(client, headers=owner_headers)

    response = client.delete(f"/projects/{owner_project['id']}", headers=other_headers)
    owner_response = client.get(f"/projects/{owner_project['id']}", headers=owner_headers)

    assert response.status_code == 404
    assert owner_response.status_code == 200


def test_project_table_is_registered_in_metadata() -> None:
    assert Project.__tablename__ in Base.metadata.tables


def test_project_scheduled_scans_default_off_and_toggle(client: TestClient) -> None:
    headers = authenticated_headers(client)
    created = create_project(client, headers=headers)

    assert created["scheduled_scans_enabled"] is False

    enable_response = client.patch(
        f"/projects/{created['id']}",
        json={"scheduled_scans_enabled": True},
        headers=headers,
    )

    assert enable_response.status_code == 200
    assert enable_response.json()["scheduled_scans_enabled"] is True

    disable_response = client.patch(
        f"/projects/{created['id']}",
        json={"scheduled_scans_enabled": False},
        headers=headers,
    )

    assert disable_response.status_code == 200
    assert disable_response.json()["scheduled_scans_enabled"] is False


def test_project_scheduled_scenarios_default_off_and_toggle(client: TestClient) -> None:
    headers = authenticated_headers(client)
    created = create_project(client, headers=headers)

    assert created["scheduled_scenarios_enabled"] is False

    enable_response = client.patch(
        f"/projects/{created['id']}",
        json={"scheduled_scenarios_enabled": True},
        headers=headers,
    )

    assert enable_response.status_code == 200
    assert enable_response.json()["scheduled_scenarios_enabled"] is True
    # 시나리오 포함을 켜도 정기 검사 자체는 켜지지 않는다 — 두 설정은 따로다.
    assert enable_response.json()["scheduled_scans_enabled"] is False

    disable_response = client.patch(
        f"/projects/{created['id']}",
        json={"scheduled_scenarios_enabled": False},
        headers=headers,
    )

    assert disable_response.status_code == 200
    assert disable_response.json()["scheduled_scenarios_enabled"] is False


def test_project_can_be_created_with_scheduled_scenarios_enabled(client: TestClient) -> None:
    created = create_project(client, scheduled_scenarios_enabled=True)

    assert created["scheduled_scenarios_enabled"] is True
