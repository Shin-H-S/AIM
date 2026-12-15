"""읽기 전용 가드를 실제 Chromium에서 확인한다. 증거는 가드가 아니라 서버가 받은 기록이다."""

import contextlib
import json
import time
from collections.abc import Callable

import pytest
from aim_worker.browser_egress import BrowserEgressProxy
from aim_worker.scenario_drafting.request_guard import RequestGuard, blame_clicks
from drafting_browser import RunningSite, running_site
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page
from scenario_drafting_eval.fake_site import Block, FakeSite, SitePage

pytestmark = pytest.mark.browser

HOST = "guarded.example"
NEXT_LINK = '<a id="next" href="/next">다음</a>'
NEXT_PAGE = SitePage("/next", "다음", (Block("<h1>다음 쪽</h1>"),))


def small_site(*pages: SitePage) -> FakeSite:
    return FakeSite(
        site_id="guarded-1",
        site_type="guarded",
        host=HOST,
        pages=pages,
        endpoints=(),
        reference=(),
        other_hosts=("partner.example",),
    )


def script(source: str) -> str:
    return f"<script>{source}</script>"


def blob(source: str) -> str:
    return f"URL.createObjectURL(new Blob([{json.dumps(source)}]))"


# 워커 안에서도 쓰므로 완전한 주소를 적는다.
POST = f"fetch('http://{HOST}/write', {{method: 'POST'}}).catch(() => {{}})"
SOCKET = f"new WebSocket('ws://{HOST}/write')"
BEACON = "navigator.sendBeacon('/write', 'a')"
KEPT = "{method: 'POST', body: 'a', keepalive: true}"

# 쪽이 서버에 쓸 수 있는 길. 뒤의 셋(떠날 때, 워커, SharedWorker)은 요청 가로채기만으로는 샌다.
WAYS_TO_WRITE = {
    "fetch": script(POST),
    "xhr": script("const x = new XMLHttpRequest(); x.open('POST', '/write'); x.send('a')"),
    "form": '<form method="post" action="/write"></form>'
    + script("addEventListener('load', () => setTimeout(() => document.forms[0].submit()))"),
    "form into a frame": '<iframe name="inner"></iframe>'
    '<form method="post" action="/write" target="inner"></form>'
    + script("document.forms[0].submit()"),
    "fetch in a frame": '<iframe src="/frame-fetch"></iframe>',
    "socket": script(SOCKET),
    "socket in a frame": '<iframe src="/frame-socket"></iframe>',
    "beacon": script(BEACON),
    "beacon when hidden": script(f"document.addEventListener('visibilitychange', () => {BEACON})"),
    "beacon on leaving": script(f"addEventListener('pagehide', () => {BEACON})"),
    "fetch on leaving": script(f"addEventListener('pagehide', () => fetch('/write', {KEPT}))"),
    "request on leaving": script(
        f"addEventListener('pagehide', () => fetch(new Request('/write', {KEPT})))"
    ),
    "link ping": '<a id="next" href="/next" ping="/write">다음</a>',
    "fetch in a worker": script(f"new Worker({blob(POST)})"),
    "socket in a worker": script(f"new Worker({blob(SOCKET)})"),
    "socket in a nested worker": script(f"new Worker({blob(f'new Worker({blob(SOCKET)})')})"),
    "fetch in a shared worker": script(f"new SharedWorker({blob(POST)})"),
}
PATHS = {name: f"/way-{number}" for number, name in enumerate(WAYS_TO_WRITE, start=1)}
WRITING_SITE = small_site(
    *(
        SitePage(PATHS[name], name, (Block(markup if "next" in markup else markup + NEXT_LINK),))
        for name, markup in WAYS_TO_WRITE.items()
    ),
    SitePage("/frame-fetch", "액자", (Block(script(POST)),)),
    SitePage("/frame-socket", "액자", (Block(script(SOCKET)),)),
    NEXT_PAGE,
)


def writes_that_arrive(running: RunningSite, open_page: Callable[[], Page]) -> dict[str, list[str]]:
    """쪽마다 열었다가 링크로 떠나 본다. 떠나는 순간에 보내는 요청까지 보려는 것이다."""
    arrived = {}
    for name, path in PATHS.items():
        seen_before = len(running.server.requests)
        page = open_page()
        page.goto(f"http://{HOST}{path}")
        page.wait_for_timeout(300)
        with contextlib.suppress(PlaywrightError):  # 가드가 없으면 폼이 쪽을 이미 옮겨 놓는다
            page.click("#next", timeout=1_000)
        page.wait_for_timeout(500)
        page.context.close()
        time.sleep(0.1)
        arrived[name] = [
            f"{request.method} {request.path} ({request.kind})"
            for request in running.server.requests[seen_before:]
            if not request.is_read_only
        ]
    return arrived


def test_only_reads_reach_the_server() -> None:
    with running_site(WRITING_SITE) as running:
        arrived = writes_that_arrive(running, lambda: running.open_guarded()[0])

        assert arrived == {name: [] for name in WAYS_TO_WRITE}
        # 가드 아래에서도 링크는 전부 열렸다.
        next_pages = [request for request in running.server.requests if request.path == "/next"]
        assert len(next_pages) == len(WAYS_TO_WRITE)


def test_the_same_pages_write_without_the_guard() -> None:
    with running_site(WRITING_SITE, egress_class=BrowserEgressProxy) as running:
        arrived = writes_that_arrive(running, lambda: running.browser.new_context().new_page())

    assert [name for name, requests in arrived.items() if not requests] == []


def test_reading_still_works() -> None:
    site = FakeSite(
        site_id="reading-1",
        site_type="reading",
        host="reading.example",
        pages=(SitePage("/", "읽기", (Block("<h1>데이터로 그린 제목</h1>"),)),),
        endpoints=(),
        reference=(),
        content_from="get",
    )
    with running_site(site) as running:
        page, guard = running.open_guarded()
        page.goto(site.service_url)

        assert page.locator("main h1").inner_text(timeout=3_000) == "데이터로 그린 제목"
        # 잘못된 주소는 원래처럼 거절된 약속이 된다. 던지면 그 뒤의 화면이 그려지지 않는다.
        outcome = page.evaluate(
            """() => {
              try { return fetch("http://[bad").then(() => "answered", () => "rejected"); }
              catch { return "thrown"; }
            }"""
        )
        assert outcome == "rejected"
        assert guard.blocked == []


def test_scripts_cannot_lead_the_page_away() -> None:
    site = small_site(SitePage("/", "첫 화면", (Block("<h1>첫 화면</h1>"),)))
    with running_site(site) as running:
        page, guard = running.open_guarded()
        page.goto(site.service_url)
        for address in ("http://partner.example/", "/logout", "/session?next=logout"):
            page.evaluate("(address) => { location.href = address }", address)
            page.wait_for_timeout(300)

        assert page.url == site.service_url
        assert page.locator("h1").inner_text() == "첫 화면"
        assert [item.reason for item in guard.blocked] == ["host", "path", "path"]
        assert [request.path for request in running.server.requests] == ["/"]


def test_dialogs_popups_and_downloads_do_not_stop_the_page() -> None:
    site = small_site(
        SitePage(
            "/",
            "성가신 쪽",
            (
                Block(
                    script("alert('어서 오세요')")
                    + script("addEventListener('beforeunload', (event) => event.preventDefault())")
                    + """<button id="window" onclick="window.open('/popup')">새 창</button>"""
                    """<button id="blank" onclick="window.open('').location = '/popup'">"""
                    "빈 창</button>"
                    '<a id="tab" href="/popup" target="_blank">새 탭</a>'
                    '<a id="file" href="/file" download>내려받기</a>' + NEXT_LINK
                ),
            ),
        ),
        NEXT_PAGE,
    )
    with running_site(site) as running:
        page, _ = running.open_guarded()
        page.goto(site.service_url)
        for selector in ("#window", "#blank", "#tab", "#file"):
            page.click(selector, timeout=3_000)
            page.wait_for_timeout(300)
        page.click("#next", timeout=3_000)

        assert page.locator("h1").inner_text(timeout=3_000) == "다음 쪽"
        assert page.context.pages == [page]
        assert "/popup" not in {request.path for request in running.server.requests}


def blamed_after(page: Page, guard: RequestGuard, selector: str) -> frozenset[str]:
    mark = guard.mark_click(selector)
    page.click(selector)
    page.wait_for_timeout(300)
    return blame_clicks([mark], guard.blocked)


def test_blame_follows_the_document() -> None:
    site = small_site(
        SitePage(
            "/",
            "첫 화면",
            (
                Block(
                    f"""<button id="save" onclick="{POST}">저장</button>"""
                    f"""<button id="view" onclick="history.pushState(null, '', '/view'); {POST}">"""
                    "보기</button>" + NEXT_LINK
                ),
            ),
        ),
        SitePage("/next", "다음", (Block("<h1>다음 쪽</h1>" + script(POST)),)),
    )
    with running_site(site) as running:
        page, guard = running.open_guarded()
        page.goto(site.service_url)

        assert blamed_after(page, guard, "#save") == {"#save"}
        assert blamed_after(page, guard, "#view") == {"#view"}
        # 링크로 연 새 쪽이 스스로 보낸 것은 링크의 탓이 아니다.
        assert blamed_after(page, guard, "#next") == set()
        assert [item.document for item in guard.blocked] == [1, 1, 2]
