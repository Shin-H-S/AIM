"""초안을 새 컨텍스트에서 돌려 본다.

스텝은 저장된 시나리오와 같은 코드가 실행한다. 다만 요청 가드 아래에서 돌고, 스텝의 제한 시간이
짧고, 오류 화면이나 다른 호스트에 닿은 것도 실패로 본다.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from aim_api.models.scenario import StepResultStatus, TestStep
from aim_api.schemas.scenario import TestScenarioCreate, TestStepAction
from aim_api.url_validation import AddressResolver
from playwright.sync_api import Browser, Page
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from aim_worker.playwright_runner import ErrorTextRestorer, PageProtocol, execute_steps_on_page
from aim_worker.scenario_drafting.request_guard import ClickMark, blame_clicks, open_guarded_page
from aim_worker.scenario_drafting.screen_watch import ScreenWatch
from aim_worker.scenario_drafting.steps import (
    checked_step_executor,
    one_line_error,
    to_test_steps,
)

VERIFICATION_STEP_TIMEOUT_MS = 5_000
# 마지막에 누른 것이 조금 늦게 보내는 요청까지 본다.
LAST_CLICK_WAIT_MS = 500
# 스텝이 미뤄 둔 일(setTimeout)까지 시작된 뒤에 화면을 확인한다.
STEP_PAUSE_MS = 50


@dataclass(frozen=True)
class FailedStep:
    step_order: int
    action: str
    error: str


@dataclass(frozen=True)
class Verification:
    passed: bool
    failed_step: FailedStep | None = None
    unsafe_selectors: frozenset[str] = frozenset()  # 누르면 사이트에 쓰는 요소
    ran_out_of_time: bool = False


class DraftVerifier:
    """초안을 정해진 횟수만큼 돌려 본다. 한 번이라도 실패하면 거기서 멈춘다."""

    def __init__(
        self,
        *,
        browser: Browser,
        service_url: str,
        resolver: AddressResolver | None,
        restore_error_text: ErrorTextRestorer,
        seconds_left: Callable[[], float],
        runs: int,
    ) -> None:
        self._browser = browser
        self._service_url = service_url
        self._restore_error_text = restore_error_text
        self._seconds_left = seconds_left
        self._runs = runs
        self._execute_step = checked_step_executor(resolver)

    def __call__(self, scenario: TestScenarioCreate) -> Verification:
        steps = to_test_steps(scenario, step_timeout_ms=VERIFICATION_STEP_TIMEOUT_MS)
        verification = Verification(passed=True)
        for _ in range(self._runs):
            verification = self._run(steps)
            if not verification.passed:
                break
        return verification

    def _run(self, steps: Sequence[TestStep]) -> Verification:
        page, guard = open_guarded_page(self._browser, service_url=self._service_url)
        page.set_default_timeout(VERIFICATION_STEP_TIMEOUT_MS)
        screen = ScreenWatch(
            page, service_url=self._service_url, restore_error_text=self._restore_error_text
        )
        clicks: list[ClickMark] = []
        ran_out_of_time = False

        def execute(_: PageProtocol, step: TestStep) -> None:
            nonlocal ran_out_of_time
            try:
                if self._seconds_left() <= 0:
                    ran_out_of_time = True
                    raise TimeoutError("The session ran out of time.")
                if step.action == TestStepAction.CLICK and step.target is not None:
                    clicks.append(guard.mark_click(step.target))
                self._execute_step(page, step)
                if step is steps[-1] and clicks:
                    page.wait_for_timeout(LAST_CLICK_WAIT_MS)
                _check_screen(page, screen)
            except Exception:
                # 실행기는 실패한 화면의 증거를 모은다. 쪽이 멈췄다면 거기서 돌아오지 못한다.
                page.context.close()
                raise

        try:
            result = execute_steps_on_page(
                page=page,
                steps=steps,
                step_executor=execute,
                restore_error_text=self._restore_error_text,
            )
        finally:
            page.context.close()

        unsafe_selectors = blame_clicks(clicks, guard.blocked)
        failed = [item for item in result.step_results if item.status == StepResultStatus.FAILED]
        return Verification(
            passed=not failed and not unsafe_selectors,
            failed_step=(
                FailedStep(
                    failed[0].step_order,
                    failed[0].action,
                    one_line_error(failed[0].error_message or ""),
                )
                if failed and not ran_out_of_time
                else None
            ),
            unsafe_selectors=unsafe_selectors,
            ran_out_of_time=ran_out_of_time,
        )


def _check_screen(page: Page, screen: ScreenWatch) -> None:
    page.wait_for_timeout(STEP_PAUSE_MS)
    try:
        # 확인하는 도중에 쪽이 멈춰도 제한 시간을 지키는 호출이다. evaluate와 count는 그렇지 않다.
        page.locator(":root").wait_for(state="attached", timeout=VERIFICATION_STEP_TIMEOUT_MS)
    except PlaywrightTimeoutError as error:
        raise RuntimeError("The page stopped responding.") from error
    if failure := screen.failure():
        raise RuntimeError(failure.detail)
