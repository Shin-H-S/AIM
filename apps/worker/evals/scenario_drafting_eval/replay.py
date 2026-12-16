"""시나리오를, 저장된 뒤 운영에서 만날 조건으로 가짜 사이트에서 실행한다.

운영과 같이 주소 검사만 있고 메서드 제한은 없다. 채점과 평가셋 자체 검사가 함께 쓴다.
"""

import contextlib
import socket
from dataclasses import dataclass
from typing import Self

from aim_api.schemas.scenario import TestScenarioCreate, TestStepAction
from aim_api.url_validation import ResolvedAddress
from aim_worker.browser_egress import BrowserEgressProxy
from aim_worker.playwright_runner import execute_steps_on_page, launch_browser
from aim_worker.scenario_drafting.steps import checked_step_executor, to_test_steps
from playwright.sync_api import sync_playwright

from scenario_drafting_eval.fake_site import FakeSite, ReceivedRequest
from scenario_drafting_eval.site_server import SiteServer

# 마지막에 누른 것이 보낸 요청까지 서버에 닿은 뒤에 기록을 읽는다.
LAST_REQUESTS_WAIT_MS = 300


@dataclass(frozen=True)
class Replay:
    passed: bool
    error: str | None
    requests: tuple[ReceivedRequest, ...]


class Replayer:
    """`with`로 쓴다. 브라우저는 하나를 열어 두고, 실행마다 새 컨텍스트와 새 서버를 쓴다."""

    def __init__(self) -> None:
        self._server: SiteServer | None = None

    def __enter__(self) -> Self:
        with contextlib.ExitStack() as opened:
            self._egress = opened.enter_context(
                BrowserEgressProxy(resolver=self._resolve, connect=self._connect)
            )
            playwright = opened.enter_context(sync_playwright())
            self._browser = launch_browser(playwright, self._egress)
            opened.callback(self._browser.close)
            self._opened = opened.pop_all()
        return self

    def __exit__(self, *_: object) -> None:
        self._opened.close()

    def run(
        self, site: FakeSite, scenario: TestScenarioCreate, *, step_timeout_ms: int | None = None
    ) -> Replay:
        with SiteServer(site) as server, self._browser.new_context() as context:
            self._server = server
            page = context.new_page()
            result = execute_steps_on_page(
                page=page,
                steps=to_test_steps(scenario, step_timeout_ms=step_timeout_ms),
                step_executor=checked_step_executor(self._resolve),
                restore_error_text=self._egress.restore_error_text,
            )
            if any(step.action == TestStepAction.CLICK for step in scenario.steps):
                page.wait_for_timeout(LAST_REQUESTS_WAIT_MS)
            return Replay(result.is_successful, result.failure_reason, tuple(server.requests))

    # 중계기는 하나지만 서버는 실행마다 바뀐다. 이름 풀기와 연결을 지금 도는 서버로 넘긴다.

    def _resolve(self, hostname: str, port: int | None) -> list[ResolvedAddress]:
        return self._server.resolve(hostname, port) if self._server else []

    def _connect(self, address: str, port: int) -> socket.socket:
        if self._server is None:
            raise ConnectionRefusedError("No fake site is running.")
        return self._server.connect(address, port)
