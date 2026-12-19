import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Literal, Protocol
from urllib.parse import urlsplit
from uuid import UUID

from aim_api.models.scenario import StepResultStatus, TestStep
from aim_api.url_validation import UrlValidationError, validate_service_url
from playwright.sync_api import Browser, ConsoleMessage, Playwright, Request, sync_playwright
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from aim_worker.browser_egress import DESTINATION_NOT_ALLOWED, BrowserEgressProxy
from aim_worker.scenario_secrets import ScenarioSecrets

DEFAULT_STEP_TIMEOUT_MS = 10_000
BODY_SELECTOR = "body"
BLOCKED_URL_PLACEHOLDER = "[blocked-url]"
NAVIGATION_NOT_ALLOWED_MESSAGE = "Navigation URL is not allowed."
SECRET_VALUE_PATTERN = re.compile(
    r"(?i)(password|passwd|pwd|token|secret|api[_-]?key)(\s*[=:]\s*)([^\s&]+)"
)
BEARER_TOKEN_PATTERN = re.compile(r"(?i)(bearer\s+)([A-Za-z0-9._~+/=-]+)")


class LocatorProtocol(Protocol):
    def click(self, *, timeout: int) -> None: ...

    def fill(self, value: str, *, timeout: int) -> None: ...

    def count(self) -> int: ...

    def inner_text(self, *, timeout: int) -> str: ...


class PageProtocol(Protocol):
    @property
    def url(self) -> str: ...

    def goto(
        self,
        url: str,
        *,
        wait_until: Literal["commit", "domcontentloaded", "load", "networkidle"] | None,
        timeout: float | None,
    ) -> object: ...

    def locator(self, selector: str) -> LocatorProtocol: ...

    def wait_for_timeout(self, timeout: int) -> None: ...

    def wait_for_url(self, url: Callable[[str], bool], *, timeout: float | None) -> None: ...

    def screenshot(self, *, full_page: bool) -> bytes: ...

    def evaluate(self, expression: str) -> object: ...


class RouteProtocol(Protocol):
    def abort(self) -> None: ...

    def continue_(self) -> None: ...


class RequestProtocol(Protocol):
    @property
    def url(self) -> str: ...

    @property
    def method(self) -> str: ...

    @property
    def resource_type(self) -> str: ...

    @property
    def failure(self) -> str | None: ...


class ConsoleMessageProtocol(Protocol):
    @property
    def type(self) -> str: ...

    @property
    def text(self) -> str: ...

    @property
    def location(self) -> Mapping[str, object]: ...


class ErrorTextRestorer(Protocol):
    """연결 실패 문구를 원래 이유로 되돌리는 함수(BrowserEgressProxy.restore_error_text)."""

    def __call__(self, text: str, url: str | None = None) -> str: ...


def keep_error_text(text: str, url: str | None = None) -> str:
    _ = url
    return text


@dataclass(frozen=True)
class PageLinkEvidence:
    """실패 지점 페이지에 남아 있던 내부 링크(경로와 표시 문구)."""

    path: str
    text: str


@dataclass(frozen=True)
class ExecutedStepResult:
    test_step_id: UUID | None
    step_order: int
    action: str
    target: str | None
    status: StepResultStatus
    started_at: datetime | None
    finished_at: datetime | None
    duration_ms: int | None
    error_message: str | None
    failure_screenshot: bytes | None = None
    page_links: tuple[PageLinkEvidence, ...] = ()


@dataclass(frozen=True)
class ConsoleErrorEvidence:
    level: str
    message: str
    source_url: str | None
    line_number: int | None
    column_number: int | None


@dataclass(frozen=True)
class NetworkFailureEvidence:
    request_url: str
    method: str
    resource_type: str | None
    failure_text: str | None


@dataclass(frozen=True)
class ScenarioExecutionResult:
    is_successful: bool
    failure_reason: str | None
    step_results: list[ExecutedStepResult]
    console_errors: list[ConsoleErrorEvidence]
    network_failures: list[NetworkFailureEvidence]


def calculate_duration_ms(*, started_at: datetime, finished_at: datetime) -> int:
    return int((finished_at - started_at).total_seconds() * 1000)


def step_timeout_ms(step: TestStep) -> int:
    return step.timeout_ms or DEFAULT_STEP_TIMEOUT_MS


def validate_navigation_url(url: str) -> None:
    try:
        validate_service_url(url)
    except UrlValidationError as exc:
        raise RuntimeError(NAVIGATION_NOT_ALLOWED_MESSAGE) from exc


def mask_secret_values(text: str) -> str:
    masked_text = BEARER_TOKEN_PATTERN.sub(r"\1[masked]", text)
    return SECRET_VALUE_PATTERN.sub(r"\1\2[masked]", masked_text)


# 증거로 남길 글에서 비밀값을 가리는 함수. 기본은 이름을 보고 가리는 mask_secret_values이고,
# 시나리오 실행은 그 앞에 자기가 푼 비밀값을 가리는 단계를 붙여 넘긴다.
TextMask = Callable[[str], str]


def sanitize_evidence_url(url: str | None, mask_text: TextMask = mask_secret_values) -> str | None:
    if url is None:
        return None
    if not url.startswith(("http://", "https://")):
        return url

    try:
        validate_service_url(url)
    except UrlValidationError:
        return BLOCKED_URL_PLACEHOLDER

    return mask_text(url)


def handle_browser_request(route: RouteProtocol, request: RequestProtocol) -> None:
    if request.url.startswith(("http://", "https://")):
        try:
            validate_service_url(request.url)
        except UrlValidationError:
            route.abort()
            return

    route.continue_()


def collect_console_error(
    console_errors: list[ConsoleErrorEvidence],
    message: ConsoleMessageProtocol,
    restore_error_text: ErrorTextRestorer = keep_error_text,
    mask_text: TextMask = mask_secret_values,
) -> None:
    if message.type != "error":
        return

    location = message.location
    source_url = str(location["url"]) if location.get("url") else None
    line_number = location.get("lineNumber")
    column_number = location.get("columnNumber")
    console_errors.append(
        ConsoleErrorEvidence(
            level=message.type,
            message=mask_text(restore_error_text(message.text, source_url)),
            source_url=sanitize_evidence_url(source_url, mask_text),
            line_number=line_number if isinstance(line_number, int) else None,
            column_number=column_number if isinstance(column_number, int) else None,
        )
    )


# 클라이언트가 스스로 취소한 요청. Next.js의 RSC/스크립트 프리페치 취소처럼 정상
# 동작에서 상시 발생하므로 서비스 실패의 근거로 수집하지 않는다.
CLIENT_ABORTED_FAILURE_TEXTS = frozenset({"net::ERR_ABORTED"})


def collect_network_failure(
    network_failures: list[NetworkFailureEvidence],
    request: RequestProtocol,
    restore_error_text: ErrorTextRestorer = keep_error_text,
    mask_text: TextMask = mask_secret_values,
) -> None:
    if request.failure in CLIENT_ABORTED_FAILURE_TEXTS:
        return

    sanitized_url = sanitize_evidence_url(request.url, mask_text)
    failure_text = (
        "Blocked unsafe request URL."
        if sanitized_url == BLOCKED_URL_PLACEHOLDER
        else mask_text(restore_error_text(request.failure or "Request failed.", request.url))
    )
    network_failures.append(
        NetworkFailureEvidence(
            request_url=sanitized_url or BLOCKED_URL_PLACEHOLDER,
            method=request.method,
            resource_type=request.resource_type,
            failure_text=failure_text,
        )
    )


# 단언을 다시 확인하는 간격. load 이벤트 뒤 클라이언트에서 그려지는 화면은 대개
# 수십~수백 ms 안에 나타난다(운영 실측: 대시보드 안내 문구가 load 뒤 0.1초 안팎에 렌더).
ASSERTION_POLL_INTERVAL_MS = 100


def wait_until(page: PageProtocol, condition: Callable[[], bool], *, timeout_ms: int) -> bool:
    """condition이 참이 될 때까지 timeout_ms 동안 다시 확인한다. 끝내 거짓이면 False.

    한 번만 확인하면 load 이벤트 뒤에 그려지는 화면(하이드레이션 뒤 렌더)을 놓쳐,
    정상인 페이지에서 단언이 실패한다. 대기는 반드시 page.wait_for_timeout으로 한다 —
    time.sleep은 Playwright의 이벤트 처리(요청 가로채기 포함)를 멈춰 페이지 로딩을 막는다.
    남은 시간은 요청한 대기 시간으로만 센다. 확인 자체에 걸린 시간은 빼지 않으므로
    끝내 실패하는 단언은 timeout보다 조금 더 걸릴 수 있다.
    """
    remaining_ms = timeout_ms
    while not condition():
        if remaining_ms <= 0:
            return False
        interval_ms = min(ASSERTION_POLL_INTERVAL_MS, remaining_ms)
        page.wait_for_timeout(interval_ms)
        remaining_ms -= interval_ms
    return True


def execute_step(
    page: PageProtocol, step: TestStep, secrets: ScenarioSecrets | None = None
) -> None:
    timeout_ms = step_timeout_ms(step)

    match step.action:
        case "navigate":
            if step.target is None:
                raise RuntimeError("navigate step requires target.")
            validate_navigation_url(step.target)
            page.goto(step.target, wait_until="load", timeout=timeout_ms)
        case "click":
            if step.target is None:
                raise RuntimeError("click step requires target.")
            page.locator(step.target).click(timeout=timeout_ms)
        case "fill":
            if step.target is None or step.value is None:
                raise RuntimeError("fill step requires target and value.")
            # DB에는 {{secret:NAME}} 참조만 저장되고 실제 값은 실행 시점에만 주입된다.
            # 비밀값 없이 불린 실행(어느 프로젝트의 것도 아닌 실행)은 참조를 풀지 못한다.
            if secrets is None:
                secrets = ScenarioSecrets(None)
            page.locator(step.target).fill(
                secrets.resolve_references(step.value),
                timeout=timeout_ms,
            )
        case "wait":
            if step.timeout_ms is None:
                raise RuntimeError("wait step requires timeout_ms.")
            page.wait_for_timeout(step.timeout_ms)
        case "assert_element_exists":
            if step.target is None:
                raise RuntimeError("assert_element_exists step requires target.")
            element = page.locator(step.target)
            if not wait_until(page, lambda: element.count() > 0, timeout_ms=timeout_ms):
                raise RuntimeError("Expected element was not found.")
        case "assert_text_exists":
            if step.value is None:
                raise RuntimeError("assert_text_exists step requires value.")
            expected_text = step.value
            body = page.locator(BODY_SELECTOR)
            if not wait_until(
                page,
                lambda: expected_text in body.inner_text(timeout=timeout_ms),
                timeout_ms=timeout_ms,
            ):
                raise RuntimeError("Expected text was not found.")
        case "assert_url":
            if step.value is None:
                raise RuntimeError("assert_url step requires value.")
            # 부분 일치로 검사하되, SPA 리다이렉트가 끝날 때까지 timeout 동안 기다린다 —
            # 즉시 1회 검사하면 로그인 제출 직후처럼 URL 전환 중인 화면에서 항상 실패한다.
            expected_fragment = step.value
            try:
                page.wait_for_url(
                    lambda current_url: expected_fragment in current_url,
                    timeout=timeout_ms,
                )
            except PlaywrightTimeoutError as exc:
                raise RuntimeError(
                    "Current URL did not contain the expected URL fragment."
                ) from exc
        case "take_screenshot":
            page.screenshot(full_page=True)
        case _:
            raise RuntimeError("Unsupported scenario step action.")


def capture_failure_screenshot(page: PageProtocol) -> bytes | None:
    try:
        return page.screenshot(full_page=True)
    except Exception:
        return None


# 실패 지점 페이지의 내부 링크 — "기대 요소가 다른 곳으로 옮겨갔는가"를 판단할 유일한
# 단서다. 요소가 이사했으면 대개 그리로 가는 진입점(CTA·메뉴)이 남고, 진짜 파손이면
# 아무 흔적도 없다. 판정은 하지 않고 사실만 수집한다 — 해석은 조사 단계의 몫이다.
PAGE_LINKS_SCRIPT = """() => Array.from(document.querySelectorAll('a[href]'))
    .map((anchor) => ({
        href: anchor.href,
        text: (anchor.textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 80),
    }))"""
MAX_PAGE_LINKS = 20


def capture_page_links(
    page: PageProtocol, mask_text: TextMask = mask_secret_values
) -> list[PageLinkEvidence]:
    """실패 시점 페이지의 같은 오리진 링크를 모은다. 실패해도 조사를 막지 않는다."""
    try:
        raw = page.evaluate(PAGE_LINKS_SCRIPT)
    except Exception:
        return []
    if not isinstance(raw, list):
        return []

    try:
        page_origin = urlsplit(page.url)
    except Exception:
        return []

    links: list[PageLinkEvidence] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        href = item.get("href")
        text = item.get("text")
        if not isinstance(href, str) or not href:
            continue
        parts = urlsplit(href)
        # 외부 링크는 이사 흔적이 아니라 잡음이다(SNS·문서 등).
        if parts.scheme not in ("http", "https") or parts.netloc != page_origin.netloc:
            continue
        path = parts.path or "/"
        if parts.query:
            path = f"{path}?{parts.query}"
        if path in seen:
            continue
        seen.add(path)
        # 공백 정리는 스크립트에서도 하지만 여기서 한 번 더 한다 — 브라우저가 준
        # 값을 그대로 믿지 않는다(증거 문자열은 카드에 그대로 실린다).
        normalized_text = " ".join(text.split())[:80] if isinstance(text, str) else ""
        links.append(
            PageLinkEvidence(
                path=mask_text(path),
                text=mask_text(normalized_text),
            )
        )
        if len(links) >= MAX_PAGE_LINKS:
            break
    return links


def failed_step_result(
    *,
    step: TestStep,
    started_at: datetime,
    finished_at: datetime,
    error_message: str,
    failure_screenshot: bytes | None,
    page_links: tuple[PageLinkEvidence, ...] = (),
) -> ExecutedStepResult:
    return ExecutedStepResult(
        test_step_id=step.id,
        step_order=step.step_order,
        action=step.action,
        target=step.target,
        status=StepResultStatus.FAILED,
        started_at=started_at,
        finished_at=finished_at,
        duration_ms=calculate_duration_ms(started_at=started_at, finished_at=finished_at),
        error_message=error_message,
        failure_screenshot=failure_screenshot,
        page_links=page_links,
    )


def passed_step_result(
    *,
    step: TestStep,
    started_at: datetime,
    finished_at: datetime,
) -> ExecutedStepResult:
    return ExecutedStepResult(
        test_step_id=step.id,
        step_order=step.step_order,
        action=step.action,
        target=step.target,
        status=StepResultStatus.PASSED,
        started_at=started_at,
        finished_at=finished_at,
        duration_ms=calculate_duration_ms(started_at=started_at, finished_at=finished_at),
        error_message=None,
    )


def skipped_step_result(*, step: TestStep) -> ExecutedStepResult:
    return ExecutedStepResult(
        test_step_id=step.id,
        step_order=step.step_order,
        action=step.action,
        target=step.target,
        status=StepResultStatus.SKIPPED,
        started_at=None,
        finished_at=None,
        duration_ms=None,
        error_message="Skipped after a critical step failed.",
    )


def step_error_message(error: Exception, restore_error_text: ErrorTextRestorer) -> str:
    message = restore_error_text(str(error)) or "Scenario step failed."
    # 이동한 곳이 막혔으면, 처음부터 막힌 주소로 이동하려 한 것과 같은 문구로 알린다.
    return NAVIGATION_NOT_ALLOWED_MESSAGE if DESTINATION_NOT_ALLOWED in message else message


def execute_steps_on_page(
    *,
    page: PageProtocol,
    steps: Sequence[TestStep],
    step_executor: Callable[[PageProtocol, TestStep], None] = execute_step,
    restore_error_text: ErrorTextRestorer = keep_error_text,
    mask_text: TextMask = mask_secret_values,
) -> ScenarioExecutionResult:
    step_results: list[ExecutedStepResult] = []
    first_critical_failure: str | None = None

    for index, step in enumerate(steps):
        if first_critical_failure is not None:
            step_results.extend(
                skipped_step_result(step=remaining_step) for remaining_step in steps[index:]
            )
            break

        started_at = datetime.now(UTC)
        try:
            step_executor(page, step)
        except Exception as exc:
            finished_at = datetime.now(UTC)
            error_message = step_error_message(exc, restore_error_text)
            failure_screenshot = capture_failure_screenshot(page)
            page_links = tuple(capture_page_links(page, mask_text))
            step_results.append(
                failed_step_result(
                    step=step,
                    started_at=started_at,
                    finished_at=finished_at,
                    error_message=error_message,
                    failure_screenshot=failure_screenshot,
                    page_links=page_links,
                )
            )
            if step.is_critical:
                first_critical_failure = error_message
            continue

        finished_at = datetime.now(UTC)
        step_results.append(
            passed_step_result(
                step=step,
                started_at=started_at,
                finished_at=finished_at,
            )
        )

    return ScenarioExecutionResult(
        is_successful=first_critical_failure is None,
        failure_reason=first_critical_failure,
        step_results=step_results,
        console_errors=[],
        network_failures=[],
    )


def launch_browser(playwright: Playwright, egress: BrowserEgressProxy) -> Browser:
    """시나리오용 브라우저를 띄운다. 이 브라우저는 egress를 거쳐서만 연결한다."""
    return playwright.chromium.launch(
        headless=True,
        args=[
            # Same container constraint as the Lighthouse chrome-flags: Chromium's
            # sandbox cannot start under Docker's default seccomp profile.
            "--no-sandbox",
            "--disable-dev-shm-usage",
            *egress.browser_arguments,
        ],
    )


def mask_resolved_secrets(
    result: ScenarioExecutionResult, secrets: ScenarioSecrets
) -> ScenarioExecutionResult:
    """이 실행이 푼 비밀값이 결과의 글(오류, 콘솔, 요청, 링크)에 들어 있으면 가린다.

    브라우저는 실패한 fill의 호출 기록에 넣으려던 값을 적고, 페이지는 입력받은 값을 콘솔·요청
    주소·링크에 실을 수 있다. 스크린샷은 가리지 못한다.
    """

    def hide(text: str | None) -> str | None:
        return None if text is None else secrets.mask(text)

    return ScenarioExecutionResult(
        is_successful=result.is_successful,
        failure_reason=hide(result.failure_reason),
        step_results=[
            replace(
                step_result,
                error_message=hide(step_result.error_message),
                page_links=tuple(
                    PageLinkEvidence(path=secrets.mask(link.path), text=secrets.mask(link.text))
                    for link in step_result.page_links
                ),
            )
            for step_result in result.step_results
        ],
        console_errors=[
            replace(error, message=secrets.mask(error.message), source_url=hide(error.source_url))
            for error in result.console_errors
        ],
        network_failures=[
            replace(
                failure,
                request_url=secrets.mask(failure.request_url),
                failure_text=hide(failure.failure_text),
            )
            for failure in result.network_failures
        ],
    )


def run_playwright_scenario(
    steps: Sequence[TestStep], *, project_id: UUID | None = None
) -> ScenarioExecutionResult:
    """steps를 브라우저에서 실행한다. 비밀값 참조는 project_id의 것만 풀고, 없으면 풀지 않는다."""
    secrets = ScenarioSecrets(project_id)
    console_errors: list[ConsoleErrorEvidence] = []
    network_failures: list[NetworkFailureEvidence] = []

    def run_step(page: PageProtocol, step: TestStep) -> None:
        execute_step(page, step, secrets)

    def mask_text(text: str) -> str:
        # 이 실행이 푼 비밀값을 먼저 가린다. 이름을 보고 가리는 쪽은 값을 공백이나 &에서 끊어서,
        # 순서가 반대면 그런 글자가 든 값의 뒷부분이 남는다.
        return mask_secret_values(secrets.mask(text))

    with BrowserEgressProxy() as egress, sync_playwright() as playwright:
        browser = launch_browser(playwright, egress)
        try:
            context = browser.new_context()
            # 연결할 주소는 egress가 검사한다. 여기서는 연결 전에 URL만 보고 거를 수 있는
            # 요청을 끊는다(자격 증명이 든 URL 등).
            context.route("**/*", handle_browser_request)
            page = context.new_page()

            def on_console_message(message: ConsoleMessage) -> None:
                collect_console_error(console_errors, message, egress.restore_error_text, mask_text)

            def on_request_failed(request: Request) -> None:
                collect_network_failure(
                    network_failures, request, egress.restore_error_text, mask_text
                )

            page.on("console", on_console_message)
            page.on("requestfailed", on_request_failed)
            execution_result = execute_steps_on_page(
                page=page,
                steps=steps,
                step_executor=run_step,
                restore_error_text=egress.restore_error_text,
                mask_text=mask_text,
            )
        finally:
            browser.close()

    # 단계 오류처럼 위의 가림을 거치지 않는 글이 있어서 결과 전체를 한 번 더 가린다. 브라우저가
    # 닫힌 뒤에 하므로, 닫히는 동안 들어온 증거도 빠지지 않는다.
    return mask_resolved_secrets(
        ScenarioExecutionResult(
            is_successful=execution_result.is_successful,
            failure_reason=execution_result.failure_reason,
            step_results=execution_result.step_results,
            console_errors=console_errors,
            network_failures=network_failures,
        ),
        secrets,
    )
