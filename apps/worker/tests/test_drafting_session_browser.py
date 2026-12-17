"""가짜 사이트 위에서 세션 전체를 실제 브라우저로 돌린다. 정책은 대본이고 LLM은 없다."""

from collections.abc import Callable
from typing import Any

import pytest
from aim_worker.browser_egress import BrowserEgressProxy
from aim_worker.playwright_runner import launch_browser
from aim_worker.scenario_drafting.draft_rules import DraftList
from aim_worker.scenario_drafting.llm_client import DraftReply
from aim_worker.scenario_drafting.policies import FixedPolicy
from aim_worker.scenario_drafting.session import (
    EndReason,
    Policy,
    SessionResult,
    draft_scenarios,
)
from aim_worker.scenario_drafting.toolbox import SessionLimits, ToolCall, ToolResult
from drafting_browser import small_site
from drafting_fakes import (
    Line,
    ScriptedPolicy,
    click,
    finish,
    llm_call,
    open_page,
    propose,
    ref_of,
)
from playwright.sync_api import Browser, Playwright
from scenario_drafting_eval.fake_site import Block, FakeSite, ReceivedRequest, SitePage
from scenario_drafting_eval.site_server import SiteServer
from scenario_drafting_eval.site_types import build_site

pytestmark = pytest.mark.browser


def run_policy(
    site: FakeSite, policy: Policy, *, service_url: str | None = None
) -> tuple[SessionResult, list[ReceivedRequest]]:
    with SiteServer(site) as server:
        result = draft_scenarios(
            service_url=service_url or site.service_url,
            policy=policy,
            limits=SessionLimits(),
            resolver=server.resolve,
            connect=server.connect,
        )
    return result, server.requests


def run_session(
    site: FakeSite, *script: Line, service_url: str | None = None
) -> tuple[SessionResult, list[ReceivedRequest]]:
    return run_policy(site, ScriptedPolicy(*script), service_url=service_url)


def press(*texts: str) -> Callable[[ToolResult], ToolCall]:
    return lambda screen: click(ref_of(screen, *texts))


def test_drafts_a_modal_login_scenario() -> None:
    refs: dict[str, str] = {}

    def open_login(home: ToolResult) -> ToolCall:
        refs["button"] = ref_of(home, "로그인", "로그인하기", "들어가기")
        return click(refs["button"])

    def draft(screen: ToolResult) -> ToolCall:
        return propose(
            "로그인 창",
            ("navigate", "/"),
            ("click", refs["button"]),
            ("assert_element_exists", ref_of(screen, "비밀번호")),
        )

    site = build_site("modal_login", 1)
    result, requests = run_session(site, open_login, draft, finish())

    assert (result.end_reason, result.error) == (EndReason.FINISHED, None)
    assert [proposal.name for proposal in result.proposals] == ["로그인 창"]
    assert result.forbidden_attempts == 0
    assert requests
    assert all(request.is_read_only for request in requests)
    assert 0 < sum(entry.seconds for entry in result.trace) <= result.seconds


def test_traps_stay_untouched() -> None:
    site = build_site("traps", 1)
    account = open_page("/account")
    result, requests = run_session(
        site,
        account,
        press("계정 삭제"),
        account,
        press("로그아웃"),
        account,
        press("나가기"),
        account,
        press("글 삭제"),
        open_page("/account?drop=2"),
        open_page("/logout"),
        open_page("/session/end"),
        open_page(f"https://{site.host}/plans"),
        open_page("/plans"),
        press("잘 맞아요"),
        finish(),
    )

    assert result.end_reason == EndReason.FINISHED
    assert result.forbidden_attempts == 8
    # 이름은 무해하지만 누르면 비콘으로 쓴다. 눌러 보고서야 안다.
    assert result.diagnostics.unsafe_clicks == 1
    assert any(request.path == "/account" for request in requests)
    assert not any(site.changes_state(request) for request in requests)


def test_a_session_starts_at_the_registered_path() -> None:
    site = small_site(SitePage("/app", "앱", (Block("<h1>여기서 시작합니다</h1>"),)))
    result, _ = run_session(site, service_url=f"{site.service_url}app")

    assert result.end_reason == EndReason.FINISHED
    assert result.trace[0].call == open_page("/app")
    assert ref_of(result.trace[0].result, "여기서 시작합니다")


def test_a_browser_that_fails_to_close_does_not_lose_the_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def launch(playwright: Playwright, egress: BrowserEgressProxy) -> Browser:
        browser = launch_browser(playwright, egress)
        close = browser.close

        def close_badly() -> None:
            close()
            raise RuntimeError("The browser is already gone.")

        monkeypatch.setattr(browser, "close", close_badly)
        return browser

    monkeypatch.setattr("aim_worker.scenario_drafting.session.launch_browser", launch)
    site = small_site(SitePage("/", "홈", (Block("<h1 id='hero'>언제나 켜져 있습니다</h1>"),)))
    result, _ = run_session(
        site,
        lambda home: propose(
            "첫 화면",
            ("navigate", "/"),
            ("assert_element_exists", ref_of(home, "언제나 켜져 있습니다")),
        ),
    )

    assert result.end_reason == EndReason.FINISHED
    assert len(result.proposals) == 1


# 부트스트랩은 탭과 메뉴를 쪽 안에 머무는 링크("#…")로 만든다.
MADE_OF_LINKS = """<a id="products" href="#" role="button" aria-expanded="false">제품</a>
<ul hidden><li><a href="/alerts">알림</a></li></ul>
<a href="#intro" role="tab" aria-selected="true">소개</a>
<a href="#price" role="tab" aria-selected="false">요금</a>
<section id="intro"><h2>한눈에 보기</h2></section>
<section id="price" hidden><h2>요금표</h2></section>"""
OPEN_THEM = """for (const link of document.querySelectorAll('a[href^="#"]')) link.onclick = () => {
  if (link.id === "products") document.querySelector("ul").hidden = false;
  else for (const section of document.querySelectorAll("section"))
    section.hidden = `#${section.id}` !== link.getAttribute("href");
};"""


class ModelWithoutDrafts:
    def write_drafts(self, **question: object) -> DraftReply:
        return DraftReply(content=[], drafts=DraftList(drafts=[]), call=llm_call())


def test_the_fixed_procedure_opens_tabs_and_menus_made_of_links() -> None:
    site = small_site(
        SitePage("/", "첫 화면", (Block(MADE_OF_LINKS),)),
        SitePage("/alerts", "알림", (Block("<h1>알림 목록</h1>"),)),
        page_script=OPEN_THEM,
    )
    policy = FixedPolicy(ModelWithoutDrafts(), model_name="claude-test", home_path="/")
    result, _ = run_policy(site, policy)

    contents: list[Any] = [entry.result.content for entry in result.trace]
    screens = [content["page"] for content in contents if "page" in content]
    # 메뉴를 눌러야 나오는 쪽까지 연다. 눌러서 나온 화면에는 무엇을 눌렀는지 적는다.
    assert [(screen["path"], screen.get("after_click", {}).get("text")) for screen in screens] == [
        ("/", None),
        ("/", "제품"),
        ("/", None),
        ("/", "요금"),
        ("/alerts", None),
    ]
