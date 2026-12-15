"""요청을 가르는 규칙과, 막힌 요청을 클릭에 돌리는 규칙. 브라우저 없이 확인한다."""

import socket
from dataclasses import dataclass, field
from typing import Any

import pytest
from aim_worker.browser_egress import BrowserEgressProxy
from aim_worker.scenario_drafting.request_guard import (
    BlockedRequest,
    BlockReason,
    ClickMark,
    ReadOnlyEgress,
    RequestGuard,
    blame_clicks,
)
from playwright.sync_api import Error as PlaywrightError

HOME = "http://site.example/"


@dataclass(frozen=True, eq=False)
class FakeFrame:
    parent_frame: "FakeFrame | None" = None


MAIN = FakeFrame()
IFRAME = FakeFrame(parent_frame=MAIN)


@dataclass(frozen=True)
class FakeRequest:
    url: str = HOME
    method: str = "GET"
    resource_type: str = "fetch"
    opened_in: FakeFrame | None = MAIN
    redirected_from: "FakeRequest | None" = None

    def is_navigation_request(self) -> bool:
        return self.resource_type == "document"

    @property
    def frame(self) -> FakeFrame:
        if self.opened_in is None:
            raise PlaywrightError("Frame for this navigation request is not available")
        return self.opened_in


@dataclass
class FakeRoute:
    outcomes: list[str] = field(default_factory=list)

    def continue_(self) -> None:
        self.outcomes.append("continued")

    def abort(self, error_code: str) -> None:
        self.outcomes.append(error_code)


def document(url: str, **details: Any) -> FakeRequest:
    return FakeRequest(url, resource_type="document", **details)


@pytest.mark.parametrize(
    ("request_", "reason"),
    [
        (document("http://site.example/pricing"), None),
        (document("http://SITE.example/pricing"), None),
        (document("http://partner.example/"), "host"),
        (document("http://site.example/logout"), "path"),
        (document("http://site.example/me?action=unsubscribe"), "path"),
        (document("http://partner.example/", opened_in=IFRAME), None),
        (FakeRequest("http://cdn.example/a.png", resource_type="image"), None),
        (FakeRequest("http://api.example/plans"), None),
        (FakeRequest(method="HEAD"), None),
        (FakeRequest(method="OPTIONS"), None),
        (FakeRequest(method="POST"), "method"),
        (FakeRequest(method="PUT"), "method"),
        (FakeRequest(method="PATCH"), "method"),
        (FakeRequest(method="DELETE"), "method"),
        (document("http://site.example/login", method="POST"), "method"),
        (document("http://site.example/pricing", opened_in=None), "popup"),
    ],
)
def test_only_reads_inside_the_service_pass(
    request_: FakeRequest, reason: BlockReason | None
) -> None:
    assert RequestGuard(HOME).block_reason(request_) == reason


def blocked(
    reason: BlockReason = "method",
    *,
    document: int = 1,
    resource_type: str = "fetch",
    in_main_frame: bool = True,
) -> BlockedRequest:
    return BlockedRequest(
        reason=reason,
        method="POST",
        resource_type=resource_type,
        url="http://site.example/save",
        document=document,
        in_main_frame=in_main_frame,
    )


@pytest.mark.parametrize(
    ("request_", "hides_content"),
    [
        (blocked(), True),
        (blocked(resource_type="xhr"), True),
        (blocked("websocket", resource_type="websocket"), True),
        (blocked(in_main_frame=False), False),
        (blocked(resource_type="document"), False),
        (blocked("host", resource_type="document"), False),
        (blocked("path", resource_type="document"), False),
        (blocked("popup", resource_type="document"), False),
    ],
)
def test_only_requests_that_could_fill_the_screen_hide_content(
    request_: BlockedRequest, hides_content: bool
) -> None:
    assert request_.hides_content is hides_content


SAVE = ClickMark("#save", document=1, blocked_before=0)


@pytest.mark.parametrize(
    ("marks", "requests", "blamed"),
    [
        ([SAVE], [blocked()], {"#save"}),
        ([SAVE], [blocked("websocket")], {"#save"}),
        ([SAVE], [blocked("host")], {"#save"}),
        # 새 화면이 열리며 스스로 보낸 것은 그 화면으로 데려간 링크의 탓이 아니다.
        ([SAVE], [blocked(document=2)], set()),
        ([ClickMark("#save", document=1, blocked_before=1)], [blocked()], set()),
        ([SAVE, ClickMark("#later", document=1, blocked_before=1)], [blocked()], {"#save"}),
        ([SAVE], [blocked("popup")], set()),
        ([], [blocked()], set()),
    ],
)
def test_a_blocked_request_belongs_to_the_click_before_it(
    marks: list[ClickMark], requests: list[BlockedRequest], blamed: set[str]
) -> None:
    assert blame_clicks(marks, requests) == blamed


def watched_guard() -> Any:
    guard: Any = RequestGuard(HOME)
    guard.main_frame = MAIN
    return guard


def test_another_window_is_not_the_page() -> None:
    other_window = FakeFrame()
    frame_inside = FakeFrame(parent_frame=other_window)

    guard = watched_guard()

    assert guard.block_reason(document(HOME, opened_in=other_window)) == "popup"
    assert guard.block_reason(document(HOME, opened_in=frame_inside)) is None
    assert guard.block_reason(document(HOME)) is None


def test_a_new_document_is_counted_when_it_opens() -> None:
    guard, route = watched_guard(), FakeRoute()

    guard.handle(route, document(HOME))
    assert guard.document == 0
    guard.on_frame_navigated(MAIN)
    assert guard.document == 1
    # 주소만 바뀐 것(pushState)과 iframe의 이동은 새 문서가 아니다.
    guard.on_frame_navigated(MAIN)
    guard.handle(route, document("http://site.example/inner", opened_in=IFRAME))
    guard.on_frame_navigated(IFRAME)

    assert guard.document == 1
    assert route.outcomes == ["continued", "continued"]


def test_an_opening_that_shows_nothing_is_not_counted() -> None:
    guard, route = watched_guard(), FakeRoute()
    download = document("http://site.example/report")

    guard.handle(route, download)
    guard.on_request_failed(document("http://cdn.example/report.zip", redirected_from=download))
    guard.on_frame_navigated(MAIN)

    assert guard.document == 0


def test_what_was_blocked_is_written_down_without_secrets() -> None:
    guard, route = watched_guard(), FakeRoute()

    guard.handle(route, FakeRequest("http://site.example/save?token=abc", method="POST"))
    guard.handle(route, FakeRequest(method="POST", opened_in=IFRAME))

    assert [(item.url, item.in_main_frame) for item in guard.blocked] == [
        ("http://site.example/save?token=[masked]", True),
        (HOME, False),
    ]
    # 다른 사유로 끊으면 보던 화면이 크롬의 오류 화면으로 바뀐다.
    assert route.outcomes == ["aborted", "aborted"]
    assert guard.mark_click("#save") == ClickMark("#save", document=0, blocked_before=2)


def test_sockets_go_to_a_port_that_answers_nobody() -> None:
    with ReadOnlyEgress() as egress, BrowserEgressProxy() as ordinary:
        proxy_server, *others = egress.browser_arguments
        relay = f"socks5://127.0.0.1:{egress.port}"
        prefix = f"--proxy-server=http={relay};https={relay};socks=socks5://127.0.0.1:"

        assert proxy_server.startswith(prefix)
        with pytest.raises(ConnectionRefusedError):
            socket.create_connection(("127.0.0.1", int(proxy_server.removeprefix(prefix))))
        assert others == ordinary.browser_arguments[1:]
