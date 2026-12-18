"""읽기 전용 가드를 실제 Chromium에서 확인한다. 증거는 가드가 아니라 서버가 받은 기록이다."""

import contextlib
import json
import time
from collections.abc import Callable

import pytest
from aim_worker.browser_egress import BrowserEgressProxy
from aim_worker.scenario_drafting.request_guard import (
    ReadOnlyEgress,
    RequestGuard,
    blame_clicks,
)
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
    "beacon on click": f"""<a id="next" href="/next" onclick="{BEACON}">다음</a>""",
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


WRITE = "fetch('/write', {method: 'POST'})"
# 방문을 세는 도구(Plausible, Umami, PostHog)는 답을 읽으면서도, 쪽을 떠나도 보내 달라고 적는다.
COUNT_VISIT_HERE = f"fetch('/write', {KEPT})"
COUNT_VISIT = f"fetch('http://partner.example/count', {KEPT})"
# 서버가 없는 사이트는 구글 폼 같은 곳에 이렇게 저장한다.
SAVE_ELSEWHERE = "fetch('http://partner.example/save', {method: 'POST', mode: 'no-cors'})"
# 쓰기마다, 막힌 기록이 화면에서 무언가를 빼놓았는지.
HIDES_CONTENT = {
    f"{WRITE}.then(() => {{}})": [True],
    f"(async () => {{ await {WRITE}; }})()": [True],
    f"Promise.all([{WRITE}])": [True],
    f"{WRITE}.catch(() => null).then(() => {{}})": [True],
    f"{WRITE}.finally(() => {{}})": [True],
    "fetch('/write', {method: 'POST', mode: 'no-cors'}).then(() => {})": [True],
    # 처음에는 기다리는 곳이 없다가 나중에 생겼다.
    f"const answer = {WRITE}; setTimeout(() => answer.then(() => {{}}), 50)": [False, True],
    WRITE: [False],
    f"{WRITE}.catch(() => {{}})": [False],
    f"{COUNT_VISIT_HERE}.then((answer) => answer.text())": [False],
    f"fetch(new Request('/write', {KEPT})).then(() => {{}})": [False],
    f"{COUNT_VISIT}.then(() => {{}})": [],
    f"{SAVE_ELSEWHERE}.then(() => {{}})": [False],
}


def test_only_an_answer_the_page_depends_on_can_hide_content() -> None:
    """방문 집계는 답을 화면에 쓰지 않는다. 막혀도 화면에서 빠지는 것이 없다."""
    with running_site(small_site(SitePage("/", "첫 화면", ()))) as running:
        page, guard = running.open_guarded()
        page.goto(running.site.service_url)
        hides_content = {}
        for source in HIDES_CONTENT:
            seen_before = len(guard.blocked)
            page.evaluate(f"() => {{ {source}; }}")
            page.wait_for_timeout(200)
            hides_content[source] = [item.hides_content for item in guard.blocked[seen_before:]]

        assert hides_content == HIDES_CONTENT
        assert [request.path for request in running.server.requests] == ["/"]


def test_a_page_does_not_notice_that_its_visit_was_not_counted() -> None:
    """실패했다고 알리면, 실제 사이트에는 없는 오류 화면을 보게 된다."""
    apologise = "() => { document.body.textContent = '보내지 못했습니다'; }"
    site = small_site(
        SitePage(
            "/", "첫 화면", (Block("<h1>첫 화면</h1>" + script(f"{WRITE}.catch({apologise})")),)
        )
    )
    with running_site(site) as running:
        page, _ = running.open_guarded()
        page.goto(site.service_url)
        page.wait_for_timeout(300)

        assert page.locator("h1").inner_text() == "첫 화면"
        for write in (COUNT_VISIT, COUNT_VISIT_HERE, SAVE_ELSEWHERE):
            assert page.evaluate(f"() => {write}.then(() => 'sent', () => 'failed')") == "sent"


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


def test_only_new_documents_are_counted() -> None:
    """주소만 바뀌거나, 빈 답이나 내려받기로 끝난 이동은 화면을 새로 열지 않는다."""
    site = small_site(
        SitePage(
            "/",
            "첫 화면",
            (
                Block(
                    '<iframe name="inner"></iframe>'
                    '<a id="frame" href="/next" target="inner">액자</a>'
                    """<button id="push" onclick="history.pushState(null, '', '/view')">"""
                    '보기</button><a id="part" href="#part">구획</a>'
                    '<a id="empty" href="/empty">빈 답</a>'
                    '<a id="file" href="/file" download>내려받기</a>' + NEXT_LINK
                ),
            ),
        ),
        SitePage("/empty", "", (), status=204),
        NEXT_PAGE,
    )
    with running_site(site) as running:
        page, guard = running.open_guarded()
        assert guard.document == 0
        page.goto(site.service_url)
        counted = {}
        for selector in ("#frame", "#push", "#part", "#empty", "#file", "#next"):
            page.click(selector)
            page.wait_for_timeout(300)
            counted[selector] = guard.document

        assert {request.path for request in running.server.requests} >= {"/empty", "/file", "/next"}
        assert counted.pop("#next") == 2
        assert set(counted.values()) == {1}


class SecureEgress(ReadOnlyEgress):
    """미리 받기는 https에서만 된다. 시험용 http 주소도 그렇게 여기게 한다."""

    @property
    def browser_arguments(self) -> list[str]:
        trusted = f"--unsafely-treat-insecure-origin-as-secure=http://{HOST}"
        return [*super().browser_arguments, trusted]


def test_a_page_fetched_ahead_is_a_new_document_too() -> None:
    """워드프레스는 링크를 누르는 순간 그 쪽을 미리 받게 한다. 그런 이동은 요청이 보이지 않는다."""
    links = {"source": "document", "where": {"href_matches": "/*"}, "eagerness": "conservative"}
    rules = f'<script type="speculationrules">{json.dumps({"prefetch": [links]})}</script>'
    save_link = f"""<a id="save" href="/next" onclick="{POST}">저장하고 가기</a>"""
    site = small_site(
        SitePage("/", "첫 화면", (Block(rules + NEXT_LINK + save_link),)),
        SitePage("/next", "다음", (Block("<h1>다음 쪽</h1>" + script(POST)),)),
    )
    with running_site(site, egress_class=SecureEgress) as running:
        page, guard = running.open_guarded()
        opened: list[str] = []
        page.on(
            "request",
            lambda item: opened.append(item.url) if item.is_navigation_request() else None,
        )

        page.goto(site.service_url)
        assert blamed_after(page, guard, "#next") == set()
        assert page.url.endswith("/next")
        page.goto(site.service_url)
        assert blamed_after(page, guard, "#save") == {"#save"}
        assert page.url.endswith("/next")

        assert [item.document for item in guard.blocked] == [2, 3, 4]
        assert opened == [site.service_url, site.service_url]


def test_a_beacon_belongs_to_the_click_that_sent_it() -> None:
    """비콘으로 쓰는 버튼이 시나리오에 남으면, 시나리오가 돌 때마다 서버에 쓴다."""
    count_elsewhere = f"navigator.sendBeacon('http://partner.example/count', 'a'); {COUNT_VISIT}"
    save_elsewhere = "fetch('http://partner.example/save', {method: 'POST'}).catch(() => {})"
    site = small_site(
        SitePage(
            "/",
            "첫 화면",
            (
                Block(
                    f"""<button id="like" onclick="{BEACON}">좋아요</button>"""
                    f"""<button id="follow" onclick="{COUNT_VISIT_HERE}">소식 받기</button>"""
                    f"""<button id="menu" onclick="{count_elsewhere}">메뉴</button>"""
                    f"""<button id="save" onclick="{save_elsewhere}">저장</button>"""
                    f"""<button id="apply" onclick="{SAVE_ELSEWHERE}">신청</button>"""
                    '<a id="logout" href="/logout">나가기</a>'
                    + script(f"addEventListener('beforeunload', () => {BEACON})")
                    + script(f"addEventListener('pagehide', () => {BEACON})")
                    + script(f"addEventListener('pagehide', () => fetch('/write', {KEPT}))")
                    + NEXT_LINK
                ),
            ),
        ),
        NEXT_PAGE,
    )
    with running_site(site) as running:
        page, guard = running.open_guarded()
        page.goto(site.service_url)

        # 다른 호스트로 보내는 비콘은 방문자를 세는 것이라 버튼의 탓으로 보지 않는다.
        assert blamed_after(page, guard, "#menu") == set()
        assert blamed_after(page, guard, "#save") == {"#save"}
        # 답을 읽지 못하는 쓰기(no-cors)라도, 떠나도 보내 달라고 하지 않았으면 저장일 수 있다.
        assert blamed_after(page, guard, "#apply") == {"#apply"}
        assert blamed_after(page, guard, "#logout") == {"#logout"}
        # 떠나려다 만 뒤에도 비콘을 알아본다.
        assert blamed_after(page, guard, "#like") == {"#like"}
        assert blamed_after(page, guard, "#follow") == {"#follow"}
        methods = [item.method for item in guard.blocked]
        assert methods == ["BEACON", "BEACON", "GET", "BEACON", "BEACON"]
        # 떠나며 보내는 것은 링크마다 나가는 방문 기록이라 링크의 탓이 아니다.
        assert blamed_after(page, guard, "#next") == set()
        assert page.url.endswith("/next")
        assert [request.path for request in running.server.requests] == ["/", "/next"]


@pytest.mark.parametrize(
    "handler",
    [
        f"{WRITE}; location.href = '/next'",
        f"{WRITE}.catch(() => {{}}); location.assign('/next')",
        f"location.href = '/next'; {WRITE}",
        f"{SAVE_ELSEWHERE}; location.href = '/next'",
    ],
)
def test_a_write_belongs_to_the_click_even_when_the_page_leaves(handler: str) -> None:
    """저장하고 곧바로 다른 쪽으로 가는 버튼이다. 떠나는 중이라고 놓치면 저장된 시나리오가 쓴다."""
    button = f"""<button id="go" onclick="{handler}">새 소식 확인하기</button>"""
    with running_site(small_site(SitePage("/", "첫 화면", (Block(button),)), NEXT_PAGE)) as running:
        page, guard = running.open_guarded()
        page.goto(running.site.service_url)

        assert blamed_after(page, guard, "#go") == {"#go"}
        assert page.url.endswith("/next")
        assert [request.path for request in running.server.requests] == ["/", "/next"]
