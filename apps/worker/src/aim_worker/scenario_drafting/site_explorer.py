"""사이트를 읽기 전용으로 둘러본다. 열거나 누를 때마다 그 화면을 요약한다."""

import contextlib
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Protocol
from urllib.parse import urljoin

from aim_api.url_validation import has_same_hostname
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import JSHandle, Page, Request, Response
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from pydantic import BaseModel, ValidationError

from aim_worker.playwright_runner import (
    DEFAULT_STEP_TIMEOUT_MS,
    ErrorTextRestorer,
    step_error_message,
)
from aim_worker.scenario_drafting.page_summary import (
    PageElement,
    PageSummary,
    RawElement,
    can_press,
    choose_elements,
    path_in_site,
    selector_candidates,
)
from aim_worker.scenario_drafting.request_guard import RequestGuard, blame_clicks
from aim_worker.scenario_drafting.steps import one_line_error

# 화면이 이미 자리 잡은 뒤에 누르므로, 이만큼 기다려 안 눌리면 가려졌거나 사라진 것이다.
CLICK_TIMEOUT_MS = 5_000
# 읽는 사이에 쪽이 스스로 다른 쪽으로 넘어가면 다시 읽는다.
READ_ATTEMPTS = 3
READ_TIMEOUT_MS = 5_000
# 쪽이 죽었다는 소식은 실패한 호출보다 늦게 온다.
DEATH_NOTICE_MS = 100
LOWEST_ERROR_STATUS = 400
BROWSER_ERROR_PAGE = "chrome-error:"

READ_PAGE_SCRIPT = """() => {
  const INPUT_BUTTONS = ['submit', 'image', 'button', 'reset']
    .map((type) => `input[type=${type}]`).join(', ');
  const FOUND = 'h1, h2, h3, h4, h5, h6, [role=heading], a[href], button, summary, input, textarea,'
    + ' select, [role=button], [role=tab]';
  const clean = (text) => (text || '').replace(/\\s+/g, ' ').trim();
  const attribute = (node, name) => clean(node.getAttribute(name)) || null;

  const kindOf = (node) => {
    if (node.matches('h1, h2, h3, h4, h5, h6, [role=heading]')) return 'heading';
    if (node.matches('input, textarea, select') && !node.matches(INPUT_BUTTONS)) return 'input';
    if (node.matches('[role=tab]')) return 'tab';
    if (node.matches('a[href]')) return 'link';
    return node.matches('summary, [aria-expanded]') ? 'toggle' : 'button';
  };
  const textOf = (node, kind) => {
    if (node.matches(INPUT_BUTTONS)) return clean(node.value);
    if (kind !== 'input') return clean(node.innerText);
    const labels = [...(node.labels || [])].map((label) => label.innerText).join(' ');
    return clean(labels) || attribute(node, 'aria-label') || attribute(node, 'placeholder') || '';
  };
  const labelOf = (node) => {
    const pictures = [...node.querySelectorAll('img[alt], svg title')];
    const names = pictures.map((picture) => picture.getAttribute('alt') || picture.textContent);
    return clean([attribute(node, 'aria-label'), attribute(node, 'title'), ...names].join(' '));
  };
  // 머리말과 바닥글 안의 메뉴는 서로 다른 구획이다. 본문 안의 머리말은 본문이다.
  const landmarkOf = (node) =>
    ['main', 'header', 'footer', 'nav'].find((tag) => node.closest(tag)) || null;
  const opensElsewhere = (node) => {
    const target = (node.getAttribute('target') || '').toLowerCase();
    return node.hasAttribute('download') || !['', '_self', '_top', '_parent'].includes(target);
  };

  const nodes = [...document.querySelectorAll(FOUND)]
    .filter((node) => node.checkVisibility({visibilityProperty: true}));
  const elements = nodes.map((node) => {
    const kind = kindOf(node);
    return {
      tag: node.localName,
      kind,
      text: textOf(node, kind),
      aria_label: node.getAttribute('aria-label'),
      label: labelOf(node) || null,
      test_id: node.getAttribute('data-testid'),
      id: node.id || null,
      name: node.getAttribute('name'),
      href: node.matches('a[href]') ? node.getAttribute('href') : null,
      landmark: landmarkOf(node),
      in_form: Boolean(node.form || node.closest('form')),
      submits: node.matches('[type=submit], [type=image]'),
      disabled: node.matches(':disabled') || node.getAttribute('aria-disabled') === 'true',
      opens_elsewhere: opensElsewhere(node),
    };
  });
  const body = document.body ? document.body.innerText : '';
  return {nodes, seen: {title: document.title, base: document.baseURI, body, elements}};
}"""

# 글로 찾으면 버튼이 아니라 버튼 안의 글 조각이 나온다. 그것을 눌러도 같은 버튼이 눌린다.
IS_ONLY_MATCH_SCRIPT = """(found, [nodes, position]) =>
  found.length === 1 && nodes[position].contains(found[0])"""


class PageFailure(BaseModel, frozen=True):
    """요약할 화면을 얻지 못했다."""

    reason: Literal["unreachable", "error_status", "left_host", "not_clicked"]
    detail: str


class ClickResult(BaseModel, frozen=True):
    page: PageSummary | PageFailure
    is_safe: bool  # 누른 탓에 막힌 요청이 없었는가


class Explorer(Protocol):
    def open(self, path: str) -> PageSummary | PageFailure: ...

    def click(self, selector: str) -> ClickResult: ...

    def guard_affected(self, observation: int) -> bool: ...

    @property
    def blocked_requests(self) -> int: ...


class _SeenPage(BaseModel):
    """쪽 안의 스크립트가 돌려준 것."""

    title: str
    base: str
    body: str
    elements: list[RawElement]


@dataclass
class _Observation:
    blocked_before: int
    document: int | None = None  # 요약을 얻지 못했으면 None


class SiteExplorer:
    """가드를 단 쪽 하나로 사이트를 둘러본다.

    브라우저나 쪽이 죽은 것은 사이트의 문제가 아니므로 PageFailure로 바꾸지 않고 그대로 던진다.
    """

    def __init__(
        self,
        page: Page,
        guard: RequestGuard,
        *,
        service_url: str,
        restore_error_text: ErrorTextRestorer,
        settle_ms: int = 2_000,
    ) -> None:
        self._page = page
        self._guard = guard
        self._service_url = service_url
        self._restore_error_text = restore_error_text
        self._settle_ms = settle_ms
        self._observations: list[_Observation] = []
        self._status: int | None = None  # 본 화면의 이동이 마지막으로 받은 응답
        self._failed_navigation = ""
        self._has_crashed = False
        page.on("response", self._on_response)
        page.on("requestfailed", self._on_request_failed)
        page.on("crash", self._on_crash)

    def open(self, path: str) -> PageSummary | PageFailure:
        self._begin_observation()
        self._status = None
        try:
            self._page.goto(
                urljoin(self._service_url, path), wait_until="load", timeout=DEFAULT_STEP_TIMEOUT_MS
            )
        except PlaywrightError as error:
            self._raise_if_dead(error)
            return self._status_failure() or self._failure("unreachable", error)
        return self._observe()

    def click(self, selector: str) -> ClickResult:
        self._begin_observation()
        mark = self._guard.mark_click(selector)
        seen: PageSummary | PageFailure
        try:
            self._page.locator(selector).click(timeout=CLICK_TIMEOUT_MS)
        except PlaywrightError as error:
            self._raise_if_dead(error)
            seen = self._failure("not_clicked", error)
        else:
            # 그림이 늦게 오는 쪽도 있다. 다 오지 않아도 보이는 것은 요약한다.
            with contextlib.suppress(PlaywrightTimeoutError):
                self._page.wait_for_load_state("load", timeout=DEFAULT_STEP_TIMEOUT_MS)
            seen = self._observe()
        return ClickResult(page=seen, is_safe=not blame_clicks([mark], self._guard.blocked))

    def guard_affected(self, observation: int) -> bool:
        """그 관찰의 화면이 가드 탓에 실제와 달랐을 수 있는가.

        요약한 뒤에 늦게 막힌 요청도 있으므로 물을 때마다 다시 본다. 같은 문서에서 앞서 막힌 것은
        토글을 눌러도 되돌아오지 않으므로 함께 센다.
        """
        seen = self._observations[observation - 1]
        following = self._observations[observation : observation + 1]
        until = following[0].blocked_before if following else len(self._guard.blocked)
        return any(
            request.hides_content and request.document == seen.document
            for request in self._guard.blocked[:until]
        )

    @property
    def blocked_requests(self) -> int:
        return len(self._guard.blocked)

    def _begin_observation(self) -> None:
        self._observations.append(_Observation(blocked_before=len(self._guard.blocked)))

    def _observe(self) -> PageSummary | PageFailure:
        for _ in range(READ_ATTEMPTS):
            self._page.wait_for_timeout(self._settle_ms)
            try:
                return self._failure_on_screen() or self._summarise()
            except PlaywrightTimeoutError:
                return PageFailure(reason="unreachable", detail="The page stopped responding.")
            except (PlaywrightError, ValidationError) as error:
                self._raise_if_dead(error)
        return PageFailure(reason="unreachable", detail="The page kept changing while being read.")

    def _failure_on_screen(self) -> PageFailure | None:
        if failure := self._status_failure():
            return failure
        if self._page.url.startswith(BROWSER_ERROR_PAGE):
            return PageFailure(reason="unreachable", detail=self._failed_navigation)
        if not has_same_hostname(self._page.url, self._service_url):
            # 다른 사이트의 화면은 쓰지 않고 바로 떠난다.
            self._page.goto("about:blank")
            return PageFailure(
                reason="left_host", detail="The site redirected to a different host."
            )
        return None

    def _status_failure(self) -> PageFailure | None:
        if self._status is None or self._status < LOWEST_ERROR_STATUS:
            return None
        return PageFailure(reason="error_status", detail=f"HTTP {self._status}")

    def _summarise(self) -> PageSummary:
        # evaluate에는 제한 시간이 없어, 스크립트가 끝없이 도는 쪽에서는 돌아오지 않는다.
        reading = self._page.wait_for_function(READ_PAGE_SCRIPT, timeout=READ_TIMEOUT_MS)
        nodes = reading.get_property("nodes")
        seen = _SeenPage.model_validate(reading.get_property("seen").json_value())
        chosen = choose_elements(seen.elements)
        number = len(self._observations)
        elements = []
        for order, position in enumerate(chosen, start=1):
            raw = seen.elements[position]
            selector = self._selector_of(nodes, position, selector_candidates(raw))
            elements.append(
                PageElement(
                    ref=f"{number}-{order}" if selector else None,
                    kind=raw.kind,
                    text=raw.text or raw.label or "",
                    label=raw.label if raw.text and raw.label != raw.text else None,
                    can_press=selector is not None and can_press(raw, page_url=seen.base),
                    selector=selector,
                    path=path_in_site(raw.href, page_url=seen.base) if raw.href else None,
                )
            )
        # 여기까지 nodes를 읽을 수 있었으니 그사이 다른 문서로 넘어가지 않았다.
        self._observations[-1].document = self._guard.document
        return PageSummary(
            observation=number,
            path=path_in_site(self._page.url, page_url=self._page.url) or "/",
            title=seen.title,
            body_text=seen.body,
            elements=tuple(elements),
            omitted=len(seen.elements) - len(chosen),
            guard_affected=self.guard_affected(number),
        )

    def _selector_of(self, nodes: JSHandle, position: int, candidates: Sequence[str]) -> str | None:
        for selector in candidates:
            # 실행기가 쓰는 것과 같은 방법으로 찾는다. CSS로 세면 셰도 DOM 안의 것이 빠진다.
            if self._page.locator(selector).evaluate_all(IS_ONLY_MATCH_SCRIPT, [nodes, position]):
                return selector
        return None

    def _failure(
        self, reason: Literal["unreachable", "not_clicked"], error: PlaywrightError
    ) -> PageFailure:
        message = step_error_message(error, self._restore_error_text)
        return PageFailure(reason=reason, detail=one_line_error(message))

    def _raise_if_dead(self, error: Exception) -> None:
        with contextlib.suppress(PlaywrightError):
            self._page.wait_for_timeout(DEATH_NOTICE_MS)
        if self._has_crashed or self._page.is_closed():
            raise error

    def _on_response(self, response: Response) -> None:
        if self._is_page_navigation(response.request):
            self._status = response.status

    def _on_request_failed(self, request: Request) -> None:
        if self._is_page_navigation(request):
            self._failed_navigation = self._restore_error_text(request.failure or "", request.url)

    def _is_page_navigation(self, request: Request) -> bool:
        return request.is_navigation_request() and request.frame == self._page.main_frame

    def _on_crash(self, page: Page) -> None:
        self._has_crashed = True
