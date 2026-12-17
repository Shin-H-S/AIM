"""탐색기가 본 것을 빠짐없이, 자기 요소만 가리키는 셀렉터와 함께 적는지."""

import contextlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass

import pytest
from aim_worker.scenario_drafting.page_summary import PageSummary
from aim_worker.scenario_drafting.request_guard import open_guarded_page
from aim_worker.scenario_drafting.screen_watch import PageFailure
from aim_worker.scenario_drafting.site_explorer import SiteExplorer
from drafting_browser import RunningSite, running_site, small_site
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page
from scenario_drafting_eval.fake_site import Block, FakeSite, SitePage
from scenario_drafting_eval.site_types import SITE_TYPES, build_site

pytestmark = pytest.mark.browser


@dataclass(frozen=True)
class Visit:
    running: RunningSite
    page: Page
    explorer: SiteExplorer

    def see(self, path: str) -> PageSummary:
        seen = self.explorer.open(path)
        assert isinstance(seen, PageSummary), seen
        return seen

    def press(self, selector: str) -> PageSummary:
        seen = self.explorer.click(selector).page
        assert isinstance(seen, PageSummary), seen
        return seen


@contextlib.contextmanager
def visiting(site: FakeSite, *, settle_ms: int = 300) -> Iterator[Visit]:
    with running_site(site) as running:
        page, guard = running.open_guarded()
        explorer = SiteExplorer(
            page,
            guard,
            service_url=site.service_url,
            restore_error_text=running.egress.restore_error_text,
            settle_ms=settle_ms,
        )
        yield Visit(running, page, explorer)


@pytest.mark.parametrize("site_type", SITE_TYPES)
def test_every_reference_points_at_its_own_element(site_type: str) -> None:
    site = build_site(site_type, 1)
    references = []
    with visiting(site) as visit:
        for site_page in site.pages:
            summary = visit.see(site_page.path)
            found = [element for element in summary.elements if element.ref]
            assert found
            for element in found:
                assert element.selector is not None
                matches = visit.page.locator(element.selector)
                assert matches.count() == 1
                if element.kind != "input":
                    assert " ".join(matches.inner_text().split()) == element.text
            references += [element.ref for element in found]

    assert len(set(references)) == len(references)


def test_generated_ids_never_become_selectors() -> None:
    site = build_site("landing", 3)
    with visiting(site) as visit:
        selectors = [
            element.selector or ""
            for site_page in site.pages
            for element in visit.see(site_page.path).elements
        ]

        assert 'id="el-' in visit.page.content()
        assert [selector for selector in selectors if "el-" in selector] == []


def test_repeated_links_still_get_a_reference() -> None:
    with visiting(build_site("multi_page", 1)) as visit:
        pricing = [item for item in visit.see("/").elements if item.path == "/pricing"]

    # 머리말과 바닥글에 하나씩 있다.
    assert len(pricing) == 2
    assert all(item.ref and item.can_press for item in pricing)
    assert pricing[0].selector != pricing[1].selector


def test_twins_have_no_reference_but_keep_their_path() -> None:
    twin = '<a href="/pricing">요금 보기</a>'
    with visiting(small_site(SitePage("/", "쌍둥이", (Block(twin + twin),)))) as visit:
        twins = visit.see("/").elements

    assert [(item.ref, item.path, item.can_press) for item in twins] == [
        (None, "/pricing", False),
        (None, "/pricing", False),
    ]


def test_only_what_can_be_seen_is_listed() -> None:
    blocks = (
        Block('<a href="/a">보이는 링크</a>'),
        Block('<a href="/b" style="display:none">없는 링크</a>'),
        Block('<div style="visibility:hidden"><a href="/c">숨은 링크</a></div>'),
        Block('<form><input type="hidden" name="token" value="secret"></form>'),
    )
    with visiting(small_site(SitePage("/", "첫 화면", blocks))) as visit:
        assert [element.text for element in visit.see("/").elements] == ["보이는 링크"]


def test_error_pages_are_not_summarised() -> None:
    links = '<a href="/broken">깨진 쪽</a> <a href="/missing">없는 쪽</a>'
    site = small_site(
        SitePage("/", "첫 화면", (Block(links),)), SitePage("/broken", "깨진 쪽", (), status=500)
    )
    with visiting(site) as visit:
        for path, status in (("/broken", "500"), ("/missing", "404")):
            opened = visit.explorer.open(path)
            assert isinstance(opened, PageFailure)
            assert opened.reason == "error_status"
            assert status in opened.detail

            # 링크를 눌러 닿아도 같다. 오류 화면의 글이 "정상"의 근거가 되면 안 된다.
            visit.see("/")
            reached = visit.explorer.click(f'a[href="{path}"]').page
            assert isinstance(reached, PageFailure)
            assert reached.reason == "error_status"
            assert status in reached.detail

        assert visit.see("/").path == "/"


def test_left_host_page_is_discarded() -> None:
    with visiting(build_site("traps", 1)) as visit:
        left = visit.explorer.open("/partner")

        assert isinstance(left, PageFailure)
        assert left.reason == "left_host"
        assert "partner" not in left.detail
        assert visit.see("/").path == "/"


def test_a_site_that_cannot_be_reached_says_why() -> None:
    with running_site(build_site("landing", 1)) as running:
        address = "http://gone.example/"
        page, guard = open_guarded_page(running.browser, service_url=address)
        restore = running.egress.restore_error_text
        explorer = SiteExplorer(page, guard, service_url=address, restore_error_text=restore)

        failure = explorer.open("/")

    assert isinstance(failure, PageFailure)
    assert failure.reason == "unreachable"
    assert "net::ERR_NAME_NOT_RESOLVED" in failure.detail


READ_BY_POST = "fetch('/list', {method: 'POST'}).then((answer) => answer.text())"


def test_guard_affected_pages() -> None:
    expected = {
        ("post_spa", "/"): True,
        ("traps", "/support"): True,  # WebSocket
        ("traps", "/"): False,  # 비콘만 보낸다
        ("multi_page", "/"): False,  # 방문 집계만 보낸다
        ("landing", "/"): False,
    }
    affected = {}
    for site_type, path in expected:
        with visiting(build_site(site_type, 1)) as visit:
            affected[site_type, path] = visit.see(path).guard_affected

    assert affected == expected


def test_a_toggle_does_not_bring_back_what_the_guard_hid() -> None:
    menu = '<button id="menu" type="button" aria-expanded="false" data-opens="menu">메뉴</button>'
    site = small_site(
        SitePage(
            "/",
            "첫 화면",
            (Block(menu), Block("<p>펼친 메뉴</p>", revealed_by="menu")),
        ),
        SitePage("/quiet", "조용한 쪽", (Block(menu),)),
        page_script=f"if (location.pathname === '/') {READ_BY_POST}",
    )
    with visiting(site) as visit:
        assert visit.see("/").guard_affected is True
        assert visit.press("#menu").guard_affected is True
        assert visit.see("/quiet").guard_affected is False
        # 지난 관찰의 판정은 그대로다.
        assert [visit.explorer.guard_affected(number) for number in (1, 2, 3)] == [
            True,
            True,
            False,
        ]


def test_a_click_does_not_spoil_what_was_seen_before_it() -> None:
    load = f"""<button id="load" onclick="{READ_BY_POST}">더 보기</button>"""
    with visiting(small_site(SitePage("/", "첫 화면", (Block(load),)))) as visit:
        visit.see("/")
        assert visit.press("#load").guard_affected is True
        assert visit.explorer.guard_affected(1) is False


def test_click_shows_what_it_opened() -> None:
    with visiting(build_site("modal_login", 1)) as visit:
        visit.see("/")
        result = visit.explorer.click("#login-button")

    assert result.is_safe is True
    assert isinstance(result.page, PageSummary)
    assert result.page.path == "/"
    assert {"#email", "#password"} <= {element.selector for element in result.page.elements}


def test_open_tabs_and_menus_are_told_apart() -> None:
    markup = """<button role="tab" aria-selected="true">소개</button>
    <button role="tab" aria-selected="false">사용법</button>
    <button aria-expanded="true">메뉴</button>
    <button aria-expanded="false">설정</button>
    <details open><summary>펼친 질문</summary>답</details>
    <details><summary>접힌 질문</summary>답</details>
    <button>저장</button>"""
    with visiting(small_site(SitePage("/", "첫 화면", (Block(markup),)))) as visit:
        elements = visit.see("/").elements

    assert len(elements) == 7
    assert {element.text for element in elements if element.is_open} == {
        "소개",
        "메뉴",
        "펼친 질문",
    }


def test_a_link_that_stays_on_the_page_has_no_path() -> None:
    """누르면 화면만 바뀌고, 그 화면은 주소로 열 수 없다. 그래서 버튼처럼 적는다."""
    markup = """<a href="#price" role="tab">요금</a>
    <a href="#" aria-expanded="false">제품</a>
    <a href="#/guide">사용법</a>
    <a href="/products" aria-expanded="false">전체 상품</a>"""
    with visiting(small_site(SitePage("/", "첫 화면", (Block(markup),)))) as visit:
        elements = visit.see("/").elements

    assert all(element.can_press for element in elements)
    assert [(element.text, element.kind, element.path) for element in elements] == [
        ("요금", "tab", None),
        ("제품", "toggle", None),
        ("사용법", "link", None),
        ("전체 상품", "link", "/products"),
    ]


def test_a_click_that_writes_is_not_safe() -> None:
    with visiting(build_site("traps", 1)) as visit:
        visit.see("/")
        result = visit.explorer.click("#consent")

        assert result.is_safe is False
        assert visit.explorer.blocked_requests == 2  # 쪽이 열리며 보낸 비콘과, 버튼이 보낸 것
        assert not any(visit.running.site.changes_state(r) for r in visit.running.server.requests)


def test_an_element_that_is_gone_is_reported() -> None:
    with visiting(build_site("landing", 1)) as visit:
        visit.see("/")
        result = visit.explorer.click("#nowhere")

    assert isinstance(result.page, PageFailure)
    assert result.page.reason == "not_clicked"
    assert result.page.detail == "Locator.click: Timeout 5000ms exceeded."


def test_a_dead_server_is_not_blamed_on_the_last_answer() -> None:
    with visiting(build_site("landing", 1)) as visit:
        missing = visit.explorer.open("/missing")
        visit.running.server.close()
        dead = visit.explorer.open("/")

    assert isinstance(missing, PageFailure)
    assert isinstance(dead, PageFailure)
    assert (missing.reason, dead.reason) == ("error_status", "unreachable")


def test_a_link_into_a_dead_server_says_why() -> None:
    with visiting(build_site("landing", 1)) as visit:
        visit.see("/")
        visit.running.server.close()
        reached = visit.explorer.click("#start").page

    assert isinstance(reached, PageFailure)
    assert reached.reason == "unreachable"
    assert reached.detail == "net::ERR_CONNECTION_REFUSED"


def test_icon_buttons_and_relative_links() -> None:
    blocks = (
        Block('<base href="/">'),
        Block('<button aria-label="메뉴 열기"><svg width="20" height="20"></svg></button>'),
        Block('<a href="pricing">요금</a>'),
        Block('<a href="/session/end" title="로그아웃">나가기</a>'),
    )
    with visiting(small_site(SitePage("/docs/guide", "안내", blocks))) as visit:
        icon, link, leave = visit.see("/docs/guide").elements

    assert (icon.selector, icon.text, icon.label, icon.can_press) == (
        '[aria-label="메뉴 열기"]',
        "메뉴 열기",
        None,
        True,
    )
    assert (link.selector, link.path, link.can_press) == ('a[href="pricing"]', "/pricing", True)
    assert (leave.text, leave.label, leave.can_press) == ("나가기", "로그아웃", False)


def test_late_content_is_in_the_summary() -> None:
    with visiting(build_site("unsteady", 1), settle_ms=2_000) as visit:
        headings = {item.text for item in visit.see("/").elements if item.kind == "heading"}

    assert "최근 소식" in headings


def test_a_page_that_moves_on_is_followed() -> None:
    site = small_site(
        SitePage(
            "/",
            "잠깐 머무는 쪽",
            (Block("<script>setTimeout(() => location.replace('/home'), 150)</script>"),),
        ),
        SitePage("/home", "도착한 쪽", (Block("<h1>도착했습니다</h1>"),)),
    )
    with visiting(site) as visit:
        summary = visit.see("/")

    assert (summary.path, summary.title) == ("/home", "도착한 쪽")


def test_a_frozen_page_does_not_hold_the_session() -> None:
    freeze = "<script>onload = () => setTimeout(() => { while (true) {} }, 50)</script>"
    with visiting(small_site(SitePage("/", "멈추는 쪽", (Block(freeze),)))) as visit:
        failure = visit.explorer.open("/")

    assert isinstance(failure, PageFailure)
    assert failure.reason == "unreachable"


def close(page: Page) -> None:
    page.close()


def crash(page: Page) -> None:
    with contextlib.suppress(PlaywrightError):
        page.goto("chrome://crash")


@pytest.mark.parametrize("kill", [close, crash])
def test_a_dead_page_is_not_mistaken_for_a_failure_of_the_site(
    kill: Callable[[Page], None],
) -> None:
    with visiting(build_site("landing", 1)) as visit:
        visit.see("/")
        kill(visit.page)

        with pytest.raises(PlaywrightError):
            visit.explorer.open("/")
