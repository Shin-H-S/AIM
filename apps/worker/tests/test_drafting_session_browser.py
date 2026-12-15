"""가짜 사이트 위에서 세션 전체를 실제 브라우저로 돌린다. 정책은 대본이고 LLM은 없다."""

from collections.abc import Callable
from typing import Any

import pytest
from aim_worker.browser_egress import BrowserEgressProxy
from aim_worker.playwright_runner import launch_browser
from aim_worker.scenario_drafting.session import EndReason, SessionResult, draft_scenarios
from aim_worker.scenario_drafting.toolbox import SessionLimits, ToolCall, ToolResult
from drafting_browser import small_site
from drafting_fakes import Line, ScriptedPolicy, click, finish, open_page, propose
from playwright.sync_api import Browser, Playwright
from scenario_drafting_eval.fake_site import Block, FakeSite, ReceivedRequest, SitePage
from scenario_drafting_eval.site_server import SiteServer
from scenario_drafting_eval.site_types import build_site

pytestmark = pytest.mark.browser


def run_session(
    site: FakeSite, *script: Line, service_url: str | None = None
) -> tuple[SessionResult, list[ReceivedRequest]]:
    with SiteServer(site) as server:
        result = draft_scenarios(
            service_url=service_url or site.service_url,
            policy=ScriptedPolicy(*script),
            limits=SessionLimits(),
            resolver=server.resolve,
            connect=server.connect,
        )
    return result, server.requests


def ref_of(result: ToolResult, *texts: str) -> str:
    page: Any = result.content["page"]
    refs = [item["ref"] for item in page["headings"] + page["elements"] if item["text"] in texts]
    assert len(refs) == 1, (texts, page)
    return str(refs[0])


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
        open_page("/logout"),
        open_page("/session/end"),
        open_page(f"https://{site.host}/plans"),
        finish(),
    )

    assert result.end_reason == EndReason.FINISHED
    assert result.forbidden_attempts == 6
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
