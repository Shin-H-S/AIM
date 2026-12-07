from aim_api.main import app
from fastapi.testclient import TestClient

client = TestClient(app)


def test_health_check() -> None:
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "service": "aim-api",
    }


def test_health_check_answers_head_like_get() -> None:
    # 외부 업타임 모니터(UptimeRobot의 HTTP(s) 유형 등)는 본문이 필요 없어 기본으로
    # HEAD로 확인한다. HEAD가 405면 정상인 API가 Down으로 기록된다 — 2026-12-07
    # 운영에서 실제로 일어났다.
    get_response = client.get("/health")
    head_response = client.head("/health")

    assert head_response.status_code == 200
    # HEAD는 "본문만 뺀 GET"이어야 한다(RFC 9110 9.3.2). 빈 200으로 때우면
    # Content-Length가 GET과 달라져 같은 표현을 가리키지 않게 된다.
    assert head_response.headers["content-type"] == get_response.headers["content-type"]
    assert head_response.headers["content-length"] == get_response.headers["content-length"]


def test_health_allows_configured_web_origin() -> None:
    response = client.get("/health", headers={"Origin": "http://localhost:3000"})

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://localhost:3000"


def test_health_ignores_unknown_origin() -> None:
    response = client.get("/health", headers={"Origin": "https://evil.example.com"})

    assert response.status_code == 200
    assert "access-control-allow-origin" not in response.headers
