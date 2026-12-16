"""가짜 사이트를 띄우고 그 앞에 실제 브라우저를 세우는 시험 도우미."""

import contextlib
from collections.abc import Iterator
from dataclasses import dataclass

from aim_worker.browser_egress import BrowserEgressProxy
from aim_worker.playwright_runner import launch_browser
from aim_worker.scenario_drafting.request_guard import (
    ReadOnlyEgress,
    RequestGuard,
    open_guarded_page,
)
from playwright.sync_api import Browser, Page, sync_playwright
from scenario_drafting_eval.fake_site import FakeSite, SitePage
from scenario_drafting_eval.site_server import SiteServer


@dataclass(frozen=True)
class RunningSite:
    site: FakeSite
    server: SiteServer
    egress: BrowserEgressProxy
    browser: Browser

    def open_guarded(self) -> tuple[Page, RequestGuard]:
        return open_guarded_page(self.browser, service_url=self.site.service_url)


def small_site(*pages: SitePage, page_script: str = "") -> FakeSite:
    """시험 하나에만 쓰는 작은 사이트."""
    return FakeSite(
        site_id="small-1",
        site_type="small",
        host="small.example",
        pages=pages,
        endpoints=(),
        reference=(),
        page_script=page_script,
    )


@contextlib.contextmanager
def running_site(
    site: FakeSite, *, egress_class: type[BrowserEgressProxy] = ReadOnlyEgress
) -> Iterator[RunningSite]:
    with (
        SiteServer(site) as server,
        egress_class(resolver=server.resolve, connect=server.connect) as egress,
        sync_playwright() as playwright,
    ):
        browser = launch_browser(playwright, egress)
        try:
            yield RunningSite(site, server, egress, browser)
        finally:
            browser.close()
