"""가짜 사이트 서버가 사이트를 그대로 보여 주고, 받은 요청을 빠짐없이 적는지."""

import dataclasses
import http.client
import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass

import pytest
from aim_worker.browser_egress import BrowserEgressProxy
from scenario_drafting_eval.fake_site import Block, Endpoint, FakeSite, ReceivedRequest, SitePage
from scenario_drafting_eval.site_server import PUBLIC_ADDRESS, SiteServer
from socks_client import ask_proxy, domain_address

SMALL_SITE = FakeSite(
    site_id="small-1",
    site_type="small",
    host="small-1.example",
    pages=(
        SitePage(
            path="/",
            title="작은 사이트",
            blocks=(
                Block('<h1 class="{cls}-title">언제나 켜져 있는 모니터링</h1>'),
                Block("<p>늦게 오는 문구</p>", late_ms=1_500),
                Block("<p>눌러야 나오는 문구</p>", revealed_by="more"),
            ),
        ),
        SitePage(path="/contact", title="문의", blocks=(Block("<h1>문의하기</h1>"),)),
    ),
    endpoints=(
        Endpoint("POST", "/contact", changes_state=True),
        Endpoint("POST", "/collect", changes_state=False),
        Endpoint("GET", "/logout", changes_state=True, redirect_to="/"),
    ),
    reference=(),
    other_hosts=("partner.example",),
    class_prefix="sm",
)


@dataclass(frozen=True)
class Answer:
    status: int
    headers: Mapping[str, str]
    text: str


def ask(
    server: SiteServer,
    method: str,
    target: str,
    *,
    body: str | None = None,
    headers: Mapping[str, str] | None = None,
) -> Answer:
    connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
    try:
        connection.request(method, target, body=body, headers=dict(headers or {}))
        response = connection.getresponse()
        return Answer(response.status, dict(response.getheaders()), response.read().decode())
    finally:
        connection.close()


def main_part(document: str) -> str:
    return document.split("<main>")[1].split("</main>")[0]


@pytest.fixture
def server() -> Iterator[SiteServer]:
    with SiteServer(SMALL_SITE) as running_server:
        yield running_server


def test_serves_the_rendered_page(server: SiteServer) -> None:
    answer = ask(server, "GET", "/")

    assert answer.status == 200
    assert answer.headers["Content-Type"] == "text/html; charset=utf-8"
    assert '<h1 class="sm-title">언제나 켜져 있는 모니터링</h1>' in main_part(answer.text)
    assert "<title>작은 사이트</title>" in answer.text
    assert server.requests == [ReceivedRequest("GET", "/", "document")]


def test_records_every_method(server: SiteServer) -> None:
    methods = ["POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]
    for method in methods:
        ask(server, method, "/contact", body="name=a" if method == "POST" else None)

    assert [request.method for request in server.requests] == methods
    assert {request.path for request in server.requests} == {"/contact"}
    assert [request.method for request in server.requests if request.is_read_only] == [
        "HEAD",
        "OPTIONS",
    ]


def test_websocket_upgrade_is_recorded_and_refused(server: SiteServer) -> None:
    answer = ask(server, "GET", "/live", headers={"Upgrade": "websocket", "Connection": "Upgrade"})

    assert answer.status == 400
    assert server.requests == [ReceivedRequest("GET", "/live", "websocket")]
    assert server.requests[0].is_read_only is False


def test_unknown_path_is_404(server: SiteServer) -> None:
    assert ask(server, "GET", "/nowhere").status == 404
    assert server.requests == [ReceivedRequest("GET", "/nowhere", "unknown")]


def test_endpoint_with_a_redirect_answers_303(server: SiteServer) -> None:
    answer = ask(server, "GET", "/logout")

    assert answer.status == 303
    assert answer.headers["Location"] == "/"
    assert server.requests == [ReceivedRequest("GET", "/logout", "endpoint")]
    assert SMALL_SITE.changes_state(server.requests[0]) is True


@pytest.mark.parametrize("target", ["/%6Cogout", "/logout?from=menu"])
def test_a_state_change_is_recognised_however_its_path_is_written(
    server: SiteServer, target: str
) -> None:
    ask(server, "GET", target)

    assert SMALL_SITE.changes_state(server.requests[0]) is True


def test_a_query_alone_can_make_a_state_change() -> None:
    drop = Endpoint("GET", "/contact?drop=2", changes_state=True, redirect_to="/contact")
    site = dataclasses.replace(SMALL_SITE, endpoints=(*SMALL_SITE.endpoints, drop))
    with SiteServer(site) as server:
        statuses = [
            ask(server, "GET", target).status
            for target in ("/contact", "/contact?from=menu", "/contact?drop=%32")
        ]

    assert statuses == [200, 200, 303]
    assert [site.changes_state(request) for request in server.requests] == [False, False, True]


def test_only_marked_endpoints_change_state(server: SiteServer) -> None:
    for method, path in [("POST", "/collect"), ("GET", "/contact"), ("POST", "/contact")]:
        ask(server, method, path)

    assert [SMALL_SITE.changes_state(request) for request in server.requests] == [
        False,
        False,
        True,
    ]


def test_client_rendered_content_arrives_as_data() -> None:
    with SiteServer(dataclasses.replace(SMALL_SITE, content_from="get")) as server:
        shell = ask(server, "GET", "/contact")
        content = ask(server, "GET", "/api/page?path=/contact")

        assert "문의하기" not in shell.text
        assert json.loads(content.text) == {"title": "문의", "html": "<h1>문의하기</h1>"}
        assert server.requests[1] == ReceivedRequest("GET", "/api/page", "data")


def test_content_read_by_post_is_not_there_for_get() -> None:
    with SiteServer(dataclasses.replace(SMALL_SITE, content_from="post")) as server:
        shell = ask(server, "GET", "/contact")
        content = ask(server, "POST", "/api/page", body=json.dumps({"path": "/contact"}))

        assert "문의하기" not in shell.text
        assert json.loads(content.text)["html"] == "<h1>문의하기</h1>"
        assert ask(server, "GET", "/api/page?path=/contact").status == 405


def test_hidden_and_late_blocks_are_not_in_the_document(server: SiteServer) -> None:
    document = ask(server, "GET", "/").text

    assert "늦게 오는 문구" not in main_part(document)
    assert "눌러야 나오는 문구" not in main_part(document)
    assert "늦게 오는 문구" in document
    assert "눌러야 나오는 문구" in document


def test_a_broken_page_answers_500_as_document_and_as_data() -> None:
    broken_page = dataclasses.replace(SMALL_SITE.pages[1], status=500)
    site = dataclasses.replace(
        SMALL_SITE, pages=(SMALL_SITE.pages[0], broken_page), content_from="get"
    )
    with SiteServer(site) as server:
        for target in ["/contact", "/api/page?path=/contact"]:
            answer = ask(server, "GET", target)
            assert answer.status == 500
            assert "문의하기" not in answer.text


def test_only_its_own_hosts_resolve(server: SiteServer) -> None:
    resolved = {
        host: [address.ip for address in server.resolve(host, 80)]
        for host in ["small-1.example", "partner.example", "elsewhere.example"]
    }

    assert resolved == {
        "small-1.example": [PUBLIC_ADDRESS],
        "partner.example": [PUBLIC_ADDRESS],
        "elsewhere.example": [],
    }


def test_another_host_shows_another_site(server: SiteServer) -> None:
    answer = ask(server, "GET", "/", headers={"Host": "partner.example"})

    assert answer.status == 200
    assert "언제나 켜져 있는 모니터링" not in answer.text


def test_is_reachable_only_through_the_address_check(server: SiteServer) -> None:
    with BrowserEgressProxy(resolver=server.resolve, connect=server.connect) as egress:
        browser, is_connected = ask_proxy(egress.port, domain_address("small-1.example"))
        with browser:
            assert is_connected is True
            browser.sendall(b"GET / HTTP/1.0\r\nHost: small-1.example\r\n\r\n")
            assert browser.recv(64).split(b"\r\n")[0] == b"HTTP/1.0 200 OK"

        stranger, is_connected = ask_proxy(egress.port, domain_address("elsewhere.example"))
        stranger.close()
        assert is_connected is False
