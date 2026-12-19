import contextlib
from collections.abc import Callable
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

import pytest
from aim_api.config import Settings
from aim_api.models.scenario import StepResultStatus, TestStep
from aim_api.url_validation import UrlValidationError
from aim_worker import playwright_runner, scenario_secrets
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from socks_client import browser_can_reach


class FakeLocator:
    def __init__(
        self,
        *,
        selector: str,
        count: int = 1,
        text: str = "",
        renders_after_checks: int = 0,
    ) -> None:
        self.selector = selector
        self._count = count
        self._text = text
        # load 이벤트 뒤에 클라이언트에서 그려지는 화면을 흉내 낸다: 처음 N번의
        # 확인에는 아직 요소도 문구도 없다.
        self._checks_before_render = renders_after_checks
        self.clicks: list[int] = []
        self.fills: list[tuple[str, int]] = []

    def click(self, *, timeout: int) -> None:
        self.clicks.append(timeout)

    def fill(self, value: str, *, timeout: int) -> None:
        self.fills.append((value, timeout))

    def _is_rendered(self) -> bool:
        if self._checks_before_render > 0:
            self._checks_before_render -= 1
            return False
        return True

    def count(self) -> int:
        return self._count if self._is_rendered() else 0

    def inner_text(self, *, timeout: int) -> str:
        _ = timeout
        return self._text if self._is_rendered() else ""


class FakePage:
    def __init__(self) -> None:
        self._url = "https://example.com"
        self.goto_calls: list[tuple[str, str, float]] = []
        self.waits: list[int] = []
        self.screenshots = 0
        self.locators: dict[str, FakeLocator] = {
            "#email": FakeLocator(selector="#email"),
            "#submit": FakeLocator(selector="#submit"),
            "#dashboard": FakeLocator(selector="#dashboard"),
            "#missing": FakeLocator(selector="#missing", count=0),
            "body": FakeLocator(selector="body", text="Welcome to dashboard"),
        }

    @property
    def url(self) -> str:
        return self._url

    @url.setter
    def url(self, value: str) -> None:
        self._url = value

    def goto(
        self,
        url: str,
        *,
        wait_until: Literal["commit", "domcontentloaded", "load", "networkidle"] | None,
        timeout: float | None,
    ) -> object:
        assert wait_until is not None
        assert timeout is not None
        self.goto_calls.append((url, wait_until, timeout))
        self.url = url
        return object()

    def locator(self, selector: str) -> FakeLocator:
        return self.locators[selector]

    def wait_for_timeout(self, timeout: int) -> None:
        self.waits.append(timeout)

    def wait_for_url(self, url: Callable[[str], bool], *, timeout: float | None) -> None:
        assert timeout is not None
        if not url(self._url):
            raise PlaywrightTimeoutError("Timed out waiting for URL.")

    def screenshot(self, *, full_page: bool) -> bytes:
        assert full_page is True
        self.screenshots += 1
        return b"fake-screenshot"

    def evaluate(self, expression: str) -> object:
        _ = expression
        return []


class FakeRoute:
    def __init__(self) -> None:
        self.aborted = False
        self.continued = False

    def abort(self) -> None:
        self.aborted = True

    def continue_(self) -> None:
        self.continued = True


class FakeRequest:
    def __init__(
        self,
        url: str,
        *,
        method: str = "GET",
        resource_type: str = "fetch",
        failure: str | None = "net::ERR_FAILED",
    ) -> None:
        self.url = url
        self.method = method
        self.resource_type = resource_type
        self.failure = failure


class FakeConsoleMessage:
    def __init__(
        self,
        *,
        message_type: str,
        text: str,
        location: dict[str, str | int],
    ) -> None:
        self.type = message_type
        self.text = text
        self.location = location


def make_step(
    *,
    order: int,
    action: str,
    target: str | None = None,
    value: str | None = None,
    timeout_ms: int | None = None,
    is_critical: bool = True,
) -> TestStep:
    return TestStep(
        id=uuid4(),
        scenario_id=uuid4(),
        step_order=order,
        action=action,
        target=target,
        value=value,
        timeout_ms=timeout_ms,
        is_critical=is_critical,
    )


def test_execute_supported_steps(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(playwright_runner, "validate_service_url", lambda _: None)
    page = FakePage()
    steps = [
        make_step(order=1, action="navigate", target="https://example.com/login"),
        make_step(order=2, action="fill", target="#email", value="user@example.com"),
        make_step(order=3, action="click", target="#submit"),
        make_step(order=4, action="wait", timeout_ms=50),
        make_step(order=5, action="assert_element_exists", target="#dashboard"),
        make_step(order=6, action="assert_text_exists", value="dashboard"),
        make_step(order=7, action="assert_url", value="https://example.com/login"),
        make_step(order=8, action="take_screenshot"),
    ]

    result = playwright_runner.execute_steps_on_page(page=page, steps=steps)

    assert result.is_successful is True
    assert result.failure_reason is None
    assert result.console_errors == []
    assert result.network_failures == []
    assert [step_result.status for step_result in result.step_results] == [
        StepResultStatus.PASSED,
        StepResultStatus.PASSED,
        StepResultStatus.PASSED,
        StepResultStatus.PASSED,
        StepResultStatus.PASSED,
        StepResultStatus.PASSED,
        StepResultStatus.PASSED,
        StepResultStatus.PASSED,
    ]
    assert page.goto_calls == [("https://example.com/login", "load", 10_000)]
    assert page.locators["#email"].fills == [("user@example.com", 10_000)]
    assert page.locators["#submit"].clicks == [10_000]
    assert page.waits == [50]
    assert page.screenshots == 1


def test_assert_url_matches_url_fragment() -> None:
    page = FakePage()
    page.url = "https://example.com/login?utm_source=mail"

    playwright_runner.execute_step(page, make_step(order=1, action="assert_url", value="/login"))

    with pytest.raises(RuntimeError, match="did not contain"):
        playwright_runner.execute_step(
            page,
            make_step(order=2, action="assert_url", value="https://example.com/home"),
        )


def test_assert_text_exists_waits_for_text_rendered_after_load() -> None:
    page = FakePage()
    page.locators["body"] = FakeLocator(
        selector="body",
        text="Welcome to dashboard",
        renders_after_checks=2,
    )

    playwright_runner.execute_step(
        page,
        make_step(order=1, action="assert_text_exists", value="dashboard"),
    )

    # 문구가 나타난 확인에서 멈춘다 — 남은 timeout을 끝까지 쓰지 않는다.
    assert len(page.waits) == 2


def test_assert_element_exists_waits_for_element_rendered_after_load() -> None:
    page = FakePage()
    page.locators["#late"] = FakeLocator(selector="#late", renders_after_checks=2)

    playwright_runner.execute_step(
        page,
        make_step(order=1, action="assert_element_exists", target="#late"),
    )

    assert len(page.waits) == 2


@pytest.mark.parametrize(
    ("action", "target", "value", "expected_error"),
    [
        ("assert_element_exists", "#missing", None, "Expected element was not found."),
        ("assert_text_exists", None, "never rendered", "Expected text was not found."),
    ],
)
def test_assertion_fails_only_after_waiting_out_the_step_timeout(
    action: str,
    target: str | None,
    value: str | None,
    expected_error: str,
) -> None:
    page = FakePage()

    with pytest.raises(RuntimeError) as raised:
        playwright_runner.execute_step(
            page,
            make_step(order=1, action=action, target=target, value=value, timeout_ms=350),
        )

    assert str(raised.value) == expected_error
    assert sum(page.waits) == 350


def test_assertion_checks_once_more_after_the_last_wait() -> None:
    """timeout을 다 쓴 직후에 나타난 요소를 놓치지 않는다."""
    page = FakePage()
    page.locators["#late"] = FakeLocator(selector="#late", renders_after_checks=1)

    playwright_runner.execute_step(
        page,
        make_step(order=1, action="assert_element_exists", target="#late", timeout_ms=1),
    )

    assert page.waits == [1]


def test_critical_failure_skips_remaining_steps() -> None:
    page = FakePage()
    steps = [
        make_step(order=1, action="assert_element_exists", target="#missing"),
        make_step(order=2, action="click", target="#submit"),
    ]

    result = playwright_runner.execute_steps_on_page(page=page, steps=steps)

    assert result.is_successful is False
    assert result.failure_reason == "Expected element was not found."
    assert [step_result.status for step_result in result.step_results] == [
        StepResultStatus.FAILED,
        StepResultStatus.SKIPPED,
    ]
    assert result.step_results[0].failure_screenshot == b"fake-screenshot"
    assert page.screenshots == 1


def test_non_critical_failure_continues_remaining_steps() -> None:
    page = FakePage()
    steps = [
        make_step(
            order=1,
            action="assert_element_exists",
            target="#missing",
            is_critical=False,
        ),
        make_step(order=2, action="click", target="#submit"),
    ]

    result = playwright_runner.execute_steps_on_page(page=page, steps=steps)

    assert result.is_successful is True
    assert result.failure_reason is None
    assert [step_result.status for step_result in result.step_results] == [
        StepResultStatus.FAILED,
        StepResultStatus.PASSED,
    ]
    assert result.step_results[0].failure_screenshot == b"fake-screenshot"
    assert page.screenshots == 1


def test_navigate_rejects_unsafe_url(monkeypatch: pytest.MonkeyPatch) -> None:
    page = FakePage()

    def reject_service_url(_: str) -> None:
        raise UrlValidationError("private IP")

    monkeypatch.setattr(playwright_runner, "validate_service_url", reject_service_url)

    result = playwright_runner.execute_steps_on_page(
        page=page,
        steps=[make_step(order=1, action="navigate", target="http://127.0.0.1")],
    )

    assert result.is_successful is False
    assert result.step_results[0].status == StepResultStatus.FAILED
    assert result.step_results[0].error_message == "Navigation URL is not allowed."
    assert result.step_results[0].failure_screenshot == b"fake-screenshot"
    assert page.goto_calls == []


def test_browser_request_handler_aborts_unsafe_url(monkeypatch: pytest.MonkeyPatch) -> None:
    route = FakeRoute()
    request = FakeRequest("http://127.0.0.1/admin")

    def reject_service_url(_: str) -> None:
        raise UrlValidationError("private IP")

    monkeypatch.setattr(playwright_runner, "validate_service_url", reject_service_url)

    playwright_runner.handle_browser_request(route, request)

    assert route.aborted is True
    assert route.continued is False


def test_browser_request_handler_continues_safe_url(monkeypatch: pytest.MonkeyPatch) -> None:
    route = FakeRoute()
    request = FakeRequest("https://example.com")
    monkeypatch.setattr(playwright_runner, "validate_service_url", lambda _: None)

    playwright_runner.handle_browser_request(route, request)

    assert route.aborted is False
    assert route.continued is True


def test_collect_console_error_masks_secret_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(playwright_runner, "validate_service_url", lambda _: None)
    console_errors: list[playwright_runner.ConsoleErrorEvidence] = []
    message = FakeConsoleMessage(
        message_type="error",
        text="Login failed token=abc123 password=super-secret",
        location={
            "url": "https://example.com/app.js?api_key=secret-key",
            "lineNumber": 12,
            "columnNumber": 3,
        },
    )

    playwright_runner.collect_console_error(console_errors, message)

    assert len(console_errors) == 1
    assert console_errors[0].level == "error"
    assert console_errors[0].message == "Login failed token=[masked] password=[masked]"
    assert console_errors[0].source_url == "https://example.com/app.js?api_key=[masked]"
    assert console_errors[0].line_number == 12
    assert console_errors[0].column_number == 3


def test_collect_console_error_ignores_non_error_messages() -> None:
    console_errors: list[playwright_runner.ConsoleErrorEvidence] = []
    message = FakeConsoleMessage(
        message_type="warning",
        text="This is only a warning",
        location={},
    )

    playwright_runner.collect_console_error(console_errors, message)

    assert console_errors == []


def test_collect_network_failure_masks_secret_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(playwright_runner, "validate_service_url", lambda _: None)
    network_failures: list[playwright_runner.NetworkFailureEvidence] = []
    request = FakeRequest(
        "https://example.com/api?token=abc123",
        method="POST",
        resource_type="xhr",
        failure="authorization: Bearer abc123",
    )

    playwright_runner.collect_network_failure(network_failures, request)

    assert len(network_failures) == 1
    assert network_failures[0].request_url == "https://example.com/api?token=[masked]"
    assert network_failures[0].method == "POST"
    assert network_failures[0].resource_type == "xhr"
    assert network_failures[0].failure_text == "authorization: Bearer [masked]"


def test_collect_network_failure_hides_unsafe_url(monkeypatch: pytest.MonkeyPatch) -> None:
    def reject_service_url(_: str) -> None:
        raise UrlValidationError("private IP")

    monkeypatch.setattr(playwright_runner, "validate_service_url", reject_service_url)
    network_failures: list[playwright_runner.NetworkFailureEvidence] = []
    request = FakeRequest("http://127.0.0.1/admin")

    playwright_runner.collect_network_failure(network_failures, request)

    assert len(network_failures) == 1
    assert network_failures[0].request_url == playwright_runner.BLOCKED_URL_PLACEHOLDER
    assert network_failures[0].failure_text == "Blocked unsafe request URL."


def test_evidence_tells_why_a_connection_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(playwright_runner, "validate_service_url", lambda _: None)
    console_errors: list[playwright_runner.ConsoleErrorEvidence] = []
    network_failures: list[playwright_runner.NetworkFailureEvidence] = []

    def name_the_url(text: str, url: str | None = None) -> str:
        return f"{text} ({url})"

    playwright_runner.collect_console_error(
        console_errors,
        FakeConsoleMessage(
            message_type="error",
            text="Failed to load resource",
            location={"url": "https://example.com/app.js"},
        ),
        name_the_url,
    )
    playwright_runner.collect_network_failure(
        network_failures,
        FakeRequest("https://example.com/api", failure="failed"),
        name_the_url,
    )

    assert console_errors[0].message == "Failed to load resource (https://example.com/app.js)"
    assert network_failures[0].failure_text == "failed (https://example.com/api)"


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        (
            "net::ERR_CONNECTION_REFUSED",
            "Page.goto: net::ERR_CONNECTION_REFUSED at https://example.com",
        ),
        # 이동한 곳이 막혔으면, 처음부터 막힌 주소로 이동하려 한 것과 같은 문구로 알린다.
        ("net::ERR_BLOCKED_BY_CLIENT", "Navigation URL is not allowed."),
    ],
)
def test_failed_navigation_tells_why_the_connection_failed(
    monkeypatch: pytest.MonkeyPatch,
    reason: str,
    expected: str,
) -> None:
    monkeypatch.setattr(playwright_runner, "validate_service_url", lambda _: None)

    class UnreachablePage(FakePage):
        def goto(
            self,
            url: str,
            *,
            wait_until: Literal["commit", "domcontentloaded", "load", "networkidle"] | None,
            timeout: float | None,
        ) -> object:
            raise RuntimeError(f"Page.goto: PROXY_ERROR at {url}")

    result = playwright_runner.execute_steps_on_page(
        page=UnreachablePage(),
        steps=[make_step(order=1, action="navigate", target="https://example.com")],
        restore_error_text=lambda text, url=None: text.replace("PROXY_ERROR", reason),
    )

    assert result.failure_reason == expected
    assert result.step_results[0].error_message == expected


class RedirectedPage(FakePage):
    """주소를 열었더니 갈 수 없는 곳으로 리다이렉트된 페이지. 연결은 Chrome처럼 프록시에 맡긴다."""

    def __init__(self, browser_arguments: list[str], redirect_host: str) -> None:
        super().__init__()
        self._browser_arguments = browser_arguments
        self._redirect_host = redirect_host
        self._listeners: dict[str, Callable[[object], None]] = {}

    def on(self, event: str, listener: Callable[[object], None]) -> None:
        self._listeners[event] = listener

    def goto(
        self,
        url: str,
        *,
        wait_until: Literal["commit", "domcontentloaded", "load", "networkidle"] | None,
        timeout: float | None,
    ) -> object:
        assert browser_can_reach(self._browser_arguments, self._redirect_host) is False
        # 프록시가 왜 거절했는지 Chrome은 모른다. 어디에나 이 문구만 남긴다.
        error = "net::ERR_SOCKS_CONNECTION_FAILED"
        self._listeners["requestfailed"](FakeRequest(url, failure=error))
        self._listeners["console"](
            FakeConsoleMessage(
                message_type="error",
                text=f"Failed to load resource: {error}",
                location={"url": url},
            )
        )
        raise RuntimeError(f"Page.goto: {error} at {url}")


class FakeBrowser:
    """페이지 하나를 여는 브라우저이자 그 컨텍스트."""

    def __init__(self, page: FakePage) -> None:
        self._page = page
        self.routes: dict[str, object] = {}

    def new_context(self) -> "FakeBrowser":
        return self

    def route(self, pattern: str, handler: object) -> None:
        self.routes[pattern] = handler

    def new_page(self) -> FakePage:
        return self._page

    def close(self) -> None:
        pass


@pytest.mark.parametrize(
    ("redirect_host", "expected_step_error", "expected_reason"),
    [
        ("169.254.169.254", "Navigation URL is not allowed.", "net::ERR_BLOCKED_BY_CLIENT"),
        # 실제 해석기로 본다. 이런 이름은 질의가 나가기 전에 실패한다.
        (
            "a..b",
            "Page.goto: net::ERR_NAME_NOT_RESOLVED at https://example.com/start",
            "net::ERR_NAME_NOT_RESOLVED",
        ),
    ],
)
def test_scenario_does_not_follow_a_redirect_it_must_not_or_cannot(
    monkeypatch: pytest.MonkeyPatch,
    redirect_host: str,
    expected_step_error: str,
    expected_reason: str,
) -> None:
    browsers: list[FakeBrowser] = []

    class FakeChromium:
        def launch(self, *, headless: bool, args: list[str]) -> FakeBrowser:
            assert headless is True
            browsers.append(FakeBrowser(RedirectedPage(args, redirect_host)))
            return browsers[-1]

    class FakePlaywright:
        chromium = FakeChromium()

    monkeypatch.setattr(
        playwright_runner,
        "sync_playwright",
        lambda: contextlib.nullcontext(FakePlaywright()),
    )
    monkeypatch.setattr(playwright_runner, "validate_service_url", lambda _: None)

    result = playwright_runner.run_playwright_scenario(
        [make_step(order=1, action="navigate", target="https://example.com/start")]
    )

    assert result.failure_reason == expected_step_error
    assert [failure.failure_text for failure in result.network_failures] == [expected_reason]
    assert [error.message for error in result.console_errors] == [
        f"Failed to load resource: {expected_reason}"
    ]
    assert [browser.routes for browser in browsers] == [
        {"**/*": playwright_runner.handle_browser_request}
    ]


def test_collect_network_failure_ignores_client_aborted_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(playwright_runner, "validate_service_url", lambda _: None)
    network_failures: list[playwright_runner.NetworkFailureEvidence] = []

    # Next.js RSC 프리페치 취소처럼 클라이언트가 스스로 중단한 요청은 노이즈다.
    playwright_runner.collect_network_failure(
        network_failures,
        FakeRequest("https://example.com/?_rsc=abc123", failure="net::ERR_ABORTED"),
    )

    assert network_failures == []

    # 실제 네트워크 실패는 계속 수집된다.
    playwright_runner.collect_network_failure(
        network_failures,
        FakeRequest("https://example.com/api", failure="net::ERR_FAILED"),
    )

    assert len(network_failures) == 1


class FakePageWithLinks(FakePage):
    def __init__(self, links: object, url: str = "https://example.com/") -> None:
        super().__init__()
        self._url = url
        self._links = links

    def evaluate(self, expression: str) -> object:
        _ = expression
        return self._links


def test_capture_page_links_keeps_internal_links_only() -> None:
    """외부 링크(SNS·문서)는 이사 흔적이 아니라 잡음이라 버린다."""
    page = FakePageWithLinks(
        [
            {"href": "https://example.com/login", "text": "  로그인하러\n가기 "},
            {"href": "https://twitter.com/someone", "text": "트위터"},
            {"href": "https://example.com/login", "text": "중복"},
            {"href": "mailto:a@example.com", "text": "메일"},
        ]
    )

    links = playwright_runner.capture_page_links(page)

    assert [(link.path, link.text) for link in links] == [("/login", "로그인하러 가기")]


def test_capture_page_links_masks_secrets_and_caps_count() -> None:
    page = FakePageWithLinks(
        [{"href": f"https://example.com/p{index}", "text": ""} for index in range(30)]
        + [{"href": "https://example.com/cb?token=abc123", "text": "콜백"}]
    )

    links = playwright_runner.capture_page_links(page)

    assert len(links) == playwright_runner.MAX_PAGE_LINKS
    leaked = [link for link in playwright_runner.capture_page_links(page) if "abc123" in link.path]
    assert leaked == []


def test_capture_page_links_survives_evaluate_failure() -> None:
    """링크 수집 실패가 시나리오 실행을 막아서는 안 된다."""

    class Exploding(FakePage):
        def evaluate(self, expression: str) -> object:
            raise RuntimeError("evaluate blew up")

    assert playwright_runner.capture_page_links(Exploding()) == []


def test_failed_step_carries_page_links() -> None:
    page = FakePageWithLinks(
        [{"href": "https://example.com/login", "text": "로그인"}],
        url="https://example.com/",
    )

    result = playwright_runner.execute_steps_on_page(
        page=page,
        steps=[make_step(order=1, action="assert_element_exists", target="#missing")],
    )

    failed = result.step_results[0]
    assert failed.status == StepResultStatus.FAILED
    assert [(link.path, link.text) for link in failed.page_links] == [("/login", "로그인")]


# 비밀값은 프로젝트마다 따로 등록한다: 파일의 "<프로젝트 id>.<이름>=<값>" 줄.
PROJECT = UUID("11111111-2222-4333-8444-555555555555")
SECRET_NOT_CONFIGURED = "Scenario secret LOGIN_PASSWORD is not configured for this project."


@pytest.fixture(autouse=True)
def without_secrets_file(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        scenario_secrets,
        "get_settings",
        lambda: Settings(scenario_secrets_file=None),
    )


def register_secrets(monkeypatch: pytest.MonkeyPatch, path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    monkeypatch.setattr(
        scenario_secrets,
        "get_settings",
        lambda: Settings(scenario_secrets_file=str(path)),
    )


class ListeningPage(FakePage):
    """실행기가 붙인 콘솔·요청 수신기를 기억해 두고, 시험이 정한 때에 알린다."""

    def __init__(self) -> None:
        super().__init__()
        self._listeners: dict[str, Callable[[object], None]] = {}

    def on(self, event: str, listener: Callable[[object], None]) -> None:
        self._listeners[event] = listener

    def emit(self, event: str, payload: object) -> None:
        self._listeners[event](payload)


def run_scenario_in_fake_browser(
    monkeypatch: pytest.MonkeyPatch,
    browser: FakeBrowser,
    steps: list[TestStep],
    *,
    project_id: UUID | None = None,
) -> playwright_runner.ScenarioExecutionResult:
    class FakeChromium:
        def launch(self, *, headless: bool, args: list[str]) -> FakeBrowser:
            _ = headless, args
            return browser

    class FakePlaywright:
        chromium = FakeChromium()

    monkeypatch.setattr(
        playwright_runner,
        "sync_playwright",
        lambda: contextlib.nullcontext(FakePlaywright()),
    )
    monkeypatch.setattr(playwright_runner, "validate_service_url", lambda _: None)
    return playwright_runner.run_playwright_scenario(steps, project_id=project_id)


def fill_password_step() -> TestStep:
    return make_step(
        order=1,
        action="fill",
        target="#password",
        value="{{secret:LOGIN_PASSWORD}}",
    )


def test_scenario_fills_a_secret_registered_for_its_project(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    register_secrets(
        monkeypatch,
        tmp_path / "secrets.env",
        "11111111-2222-4333-8444-555555555555.LOGIN_PASSWORD=s3cret-value\n",
    )
    page = ListeningPage()
    page.locators["#password"] = FakeLocator(selector="#password")

    result = run_scenario_in_fake_browser(
        monkeypatch,
        FakeBrowser(page),
        [fill_password_step()],
        project_id=PROJECT,
    )

    assert result.is_successful is True
    assert page.locators["#password"].fills == [("s3cret-value", 10_000)]


@pytest.mark.parametrize(
    ("registered", "project_id"),
    [
        pytest.param(
            "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee.LOGIN_PASSWORD=theirs\n",
            PROJECT,
            id="registered for another project",
        ),
        pytest.param("LOGIN_PASSWORD=shared\n", PROJECT, id="registered without a project id"),
        pytest.param(
            "11111111-2222-4333-8444-555555555555.LOGIN_PASSWORD=ours\n",
            None,
            id="the run has no project",
        ),
    ],
)
def test_scenario_fills_nothing_when_the_secret_is_not_its_projects(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    registered: str,
    project_id: UUID | None,
) -> None:
    register_secrets(monkeypatch, tmp_path / "secrets.env", registered)
    page = ListeningPage()
    page.locators["#password"] = FakeLocator(selector="#password")

    result = run_scenario_in_fake_browser(
        monkeypatch,
        FakeBrowser(page),
        [fill_password_step()],
        project_id=project_id,
    )

    assert result.is_successful is False
    assert result.failure_reason == SECRET_NOT_CONFIGURED
    assert result.step_results[0].error_message == SECRET_NOT_CONFIGURED
    assert page.locators["#password"].fills == []


class DisabledField(FakeLocator):
    """찾았지만 입력할 수 없는 입력란. Playwright는 넣으려던 값을 오류의 호출 기록에 적는다."""

    def fill(self, value: str, *, timeout: int) -> None:
        raise PlaywrightTimeoutError(
            f"Locator.fill: Timeout {timeout}ms exceeded.\n"
            "Call log:\n"
            f'  - waiting for locator("{self.selector}")\n'
            '    - locator resolved to <input disabled id="password"/>\n'
            f'    - fill("{value}")\n'
            "  - attempting fill action"
        )


def test_failed_fill_leaves_no_secret_in_the_result(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    register_secrets(
        monkeypatch,
        tmp_path / "secrets.env",
        "11111111-2222-4333-8444-555555555555.LOGIN_PASSWORD=s3cret-value\n",
    )
    page = ListeningPage()
    page.locators["#password"] = DisabledField(selector="#password")

    result = run_scenario_in_fake_browser(
        monkeypatch,
        FakeBrowser(page),
        [fill_password_step()],
        project_id=PROJECT,
    )

    expected_error = (
        "Locator.fill: Timeout 10000ms exceeded.\n"
        "Call log:\n"
        '  - waiting for locator("#password")\n'
        '    - locator resolved to <input disabled id="password"/>\n'
        '    - fill("[masked]")\n'
        "  - attempting fill action"
    )
    assert result.failure_reason == expected_error
    assert result.step_results[0].error_message == expected_error


class AccountPage(ListeningPage):
    """입력받은 주소를 콘솔 오류, 실패한 요청, 화면의 링크에 그대로 싣는 페이지."""

    def __init__(self) -> None:
        super().__init__()
        self.locators["#email"] = EchoingField(self)
        self.shown_account: str | None = None

    def evaluate(self, expression: str) -> object:
        _ = expression
        if self.shown_account is None:
            return []
        return [
            {
                "href": f"https://example.com/users/{self.shown_account}",
                "text": self.shown_account,
            }
        ]


class EchoingField(FakeLocator):
    def __init__(self, page: AccountPage) -> None:
        super().__init__(selector="#email")
        self._page = page

    def fill(self, value: str, *, timeout: int) -> None:
        super().fill(value, timeout=timeout)
        self._page.shown_account = value
        self._page.emit(
            "console",
            FakeConsoleMessage(
                message_type="error",
                text=f"No account for {value}",
                location={"url": f"https://example.com/app.js?user={value}"},
            ),
        )
        self._page.emit(
            "requestfailed",
            FakeRequest(f"https://example.com/api/users/{value}", failure=f"No route to {value}"),
        )


def test_evidence_collected_during_the_run_does_not_show_the_secret(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    register_secrets(
        monkeypatch,
        tmp_path / "secrets.env",
        "11111111-2222-4333-8444-555555555555.LOGIN_EMAIL=monitor@example.com\n",
    )
    page = AccountPage()

    result = run_scenario_in_fake_browser(
        monkeypatch,
        FakeBrowser(page),
        [
            make_step(order=1, action="fill", target="#email", value="{{secret:LOGIN_EMAIL}}"),
            make_step(order=2, action="assert_element_exists", target="#missing"),
        ],
        project_id=PROJECT,
    )

    assert page.locators["#email"].fills == [("monitor@example.com", 10_000)]
    assert [(error.message, error.source_url) for error in result.console_errors] == [
        ("No account for [masked]", "https://example.com/app.js?user=[masked]")
    ]
    assert [(failure.request_url, failure.failure_text) for failure in result.network_failures] == [
        ("https://example.com/api/users/[masked]", "No route to [masked]")
    ]
    assert [(link.path, link.text) for link in result.step_results[1].page_links] == [
        ("/users/[masked]", "[masked]")
    ]


class NoisyClosingBrowser(FakeBrowser):
    """닫히는 동안에도 페이지의 콘솔 오류가 하나 더 들어오는 브라우저."""

    def __init__(self, page: ListeningPage, last_words: str) -> None:
        super().__init__(page)
        self._listening_page = page
        self._last_words = last_words

    def close(self) -> None:
        self._listening_page.emit(
            "console",
            FakeConsoleMessage(message_type="error", text=self._last_words, location={}),
        )


def test_evidence_that_arrives_while_the_browser_closes_is_kept_without_the_secret(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    register_secrets(
        monkeypatch,
        tmp_path / "secrets.env",
        "11111111-2222-4333-8444-555555555555.LOGIN_PASSWORD=s3cret-value\n",
    )
    page = ListeningPage()
    page.locators["#password"] = FakeLocator(selector="#password")

    result = run_scenario_in_fake_browser(
        monkeypatch,
        NoisyClosingBrowser(page, last_words="Session s3cret-value was dropped"),
        [fill_password_step()],
        project_id=PROJECT,
    )

    assert [error.message for error in result.console_errors] == ["Session [masked] was dropped"]


class PasswordLoggingField(FakeLocator):
    """입력받은 값을 "password=<값>" 꼴로 콘솔 오류와 실패한 요청에 남기는 입력란."""

    def __init__(self, page: ListeningPage) -> None:
        super().__init__(selector="#password")
        self._page = page

    def fill(self, value: str, *, timeout: int) -> None:
        super().fill(value, timeout=timeout)
        self._page.emit(
            "console",
            FakeConsoleMessage(
                message_type="error",
                text=f"Rejected password={value}",
                location={},
            ),
        )
        self._page.emit(
            "requestfailed",
            FakeRequest(
                # 브라우저는 주소의 공백을 %20으로 바꾸고 &는 그대로 둔다.
                "https://example.com/login?password=" + value.replace(" ", "%20"),
                failure=f"password: {value} was refused",
            ),
        )


def test_secret_holding_a_separator_leaves_no_tail_behind_a_recognised_name(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """이름을 보고 가리는 규칙은 값을 공백이나 &에서 끊는다. 끊긴 뒷부분도 남지 않는다."""
    register_secrets(
        monkeypatch,
        tmp_path / "secrets.env",
        "11111111-2222-4333-8444-555555555555.LOGIN_PASSWORD=correct horse&battery\n",
    )
    page = ListeningPage()
    page.locators["#password"] = PasswordLoggingField(page)

    result = run_scenario_in_fake_browser(
        monkeypatch,
        FakeBrowser(page),
        [fill_password_step()],
        project_id=PROJECT,
    )

    assert page.locators["#password"].fills == [("correct horse&battery", 10_000)]
    assert [error.message for error in result.console_errors] == ["Rejected password=[masked]"]
    assert [(failure.request_url, failure.failure_text) for failure in result.network_failures] == [
        ("https://example.com/login?password=[masked]", "password: [masked] was refused")
    ]
