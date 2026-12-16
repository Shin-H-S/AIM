"""지금 화면이 이 서비스의 정상 화면인지 본다. 둘러볼 때와 검증할 때 같은 기준을 쓴다."""

from typing import Literal

from aim_api.url_validation import has_same_hostname
from playwright.sync_api import Page, Request, Response
from pydantic import BaseModel

from aim_worker.playwright_runner import ErrorTextRestorer

LOWEST_ERROR_STATUS = 400
BROWSER_ERROR_PAGE = "chrome-error:"


class PageFailure(BaseModel, frozen=True):
    """쓸 수 있는 화면을 얻지 못했다."""

    reason: Literal["unreachable", "error_status", "left_host", "not_clicked"]
    detail: str


class ScreenWatch:
    """쪽 하나의 본 화면이 무엇으로 열렸는지 지켜본다."""

    def __init__(
        self, page: Page, *, service_url: str, restore_error_text: ErrorTextRestorer
    ) -> None:
        self._page = page
        self._service_url = service_url
        self._restore_error_text = restore_error_text
        self._status: int | None = None  # 본 화면의 이동이 마지막으로 받은 응답
        self._failed_navigation = ""
        page.on("response", self._on_response)
        page.on("requestfailed", self._on_request_failed)

    def forget_status(self) -> None:
        """새로 열기 전에 부른다. 답을 받지 못하고 끝나면 앞 화면의 상태 코드가 남는다."""
        self._status = None

    def failure(self) -> PageFailure | None:
        """지금 화면을 쓰면 안 되는 이유. 써도 되면 None이다."""
        if failure := self.status_failure():
            return failure
        if self._page.url.startswith(BROWSER_ERROR_PAGE):
            return PageFailure(reason="unreachable", detail=self._failed_navigation)
        if not has_same_hostname(self._page.url, self._service_url):
            return PageFailure(
                reason="left_host", detail="The site redirected to a different host."
            )
        return None

    def status_failure(self) -> PageFailure | None:
        if self._status is None or self._status < LOWEST_ERROR_STATUS:
            return None
        return PageFailure(reason="error_status", detail=f"HTTP {self._status}")

    def _on_response(self, response: Response) -> None:
        if self._is_page_navigation(response.request):
            self._status = response.status

    def _on_request_failed(self, request: Request) -> None:
        if self._is_page_navigation(request):
            self._failed_navigation = self._restore_error_text(request.failure or "", request.url)

    def _is_page_navigation(self, request: Request) -> bool:
        return request.is_navigation_request() and request.frame == self._page.main_frame
