"""읽기 전용 가드. 둘러보는 브라우저가 서버의 상태를 바꿀 요청을 보내지 못하게 한다.

세 겹이다. 어느 하나만으로는 새는 길이 있고, 어느 것이 무엇을 막는지는 실제 Chromium으로
확인한다(tests/test_drafting_request_guard_browser.py).

1. 요청 가로채기: GET·HEAD·OPTIONS만 보내고, 최상위 문서는 서비스 호스트 안에서만 연다.
2. 초기화 스크립트: 떠날 때의 비콘과 SharedWorker처럼 가로채기를 거치지 않는 길을 없앤다.
   비콘, 그리고 답을 화면에 쓰지 않는 쓰기는 흔적만 남기는 요청으로 바꾼다. 데이터를 읽는
   쓰기와 방문을 세는 쓰기가 여기서 갈린다. 어느 쪽이든 서버에는 닿지 않는다.
3. 프록시 인자: 워커가 여는 WebSocket은 가로챌 수 없어 ws·wss를 닫힌 포트로 보낸다.

주소 검사는 부모인 BrowserEgressProxy가 운영과 똑같이 한다.
"""

import json
import socket
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit

from aim_api.url_validation import AddressResolver, has_same_hostname
from playwright.sync_api import Browser, Dialog, Page, Request, Route, WebSocketRoute
from playwright.sync_api import Error as PlaywrightError
from pydantic import BaseModel

from aim_worker.browser_egress import BrowserEgressProxy, Connector, start_connecting
from aim_worker.playwright_runner import mask_secret_values
from aim_worker.scenario_drafting.forbidden import is_forbidden

READ_ONLY_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
PROXY_ARGUMENT = "--proxy-server="

BEACON = "BEACON"  # 서버가 모르는 메서드라 혹시 새더라도 쓰기가 되지 않는다
PAGE_FUNCTION = """(BEACON, READ_ONLY_METHODS) => {
  const send = globalThis.fetch;
  const ownOrigin = globalThis.origin;

  // SharedWorker의 요청은 가로채기를 거치지 않고 나간다. 떠나며 보내는 요청(keepalive)도 그렇다.
  delete globalThis.SharedWorker;
  delete globalThis.fetchLater;

  // 떠날 때의 비콘은 링크마다 나가는 방문 기록이다. 링크의 탓이 되지 않게 흔적도 남기지 않는다.
  let isLeaving = false;
  addEventListener("beforeunload", () => {
    isLeaving = true;
    setTimeout(() => { isLeaving = false; });  // 떠나려다 그만두기도 한다
  }, true);
  addEventListener("pagehide", () => { isLeaving = true; }, true);

  const leaveTrace = (url, mode) => { send(url, {method: BEACON, mode}).catch(() => {}); };
  // 다른 호스트로 보내는 비콘은 방문자를 세는 것이라 흔적을 남기지 않는다.
  const sendBeacon = (url) => { if (!isLeaving) leaveTrace(url, "same-origin"); };
  Navigator.prototype.sendBeacon = (url) => {
    sendBeacon(url);
    return true;
  };

  // 쓰기의 답. 기다리는 곳이 생길 때 비로소 요청을 보낸다. `await`도 `then`을 부른다.
  class Answer extends Promise {
    then(onAnswer, onError) {
      if (typeof onAnswer === "function") this.ask?.();
      return Object.assign(super.then(onAnswer, onError), {ask: this.ask});
    }
  }
  const answerTo = (request) => {
    let isAsked = false;
    let settle;
    const answer = new Answer((resolve) => { settle = resolve; });
    answer.ask = () => {
      if (!isAsked) settle(send(request));
      isAsked = true;
    };
    // 이어지는 `await`는 한 박자 뒤에 `then`을 부른다. 두 박자 뒤에도 기다리는 곳이 없으면 답을
    // 쓰지 않는 요청이다. 막혔다고 알리지도 않는다. 실제로는 없을 오류 화면이 그려질 수 있다.
    Promise.resolve().then().then(() => { if (!isAsked) leaveTrace(request.url); });
    return answer;
  };

  globalThis.fetch = (input, init) => {
    let request;
    try {
      request = new Request(input, init);
    } catch (error) {
      return Promise.reject(error);
    }
    if (READ_ONLY_METHODS.includes(request.method)) return send(request, {keepalive: false});
    const isUnreadable = request.mode === "no-cors" && new URL(request.url).origin !== ownOrigin;
    if (!request.keepalive && !isUnreadable) return answerTo(request);
    // 쪽을 떠나도 보내 달라는 쓰기(keepalive)는 비콘과 같다. 방문을 세는 도구들이 이렇게 보낸다.
    // 다른 곳에 보내 답을 읽을 수 없는 쓰기(no-cors)도 화면에서 빠지는 것은 없지만, 구글 폼에
    // 저장하는 버튼도 이렇게 보낸다.
    if (request.keepalive) sendBeacon(request.url);
    else leaveTrace(request.url);
    return Promise.resolve(new Response(null, {status: 204}));
  };
}"""
PAGE_SCRIPT = f"({PAGE_FUNCTION})({json.dumps(BEACON)}, {json.dumps(sorted(READ_ONLY_METHODS))})"

BlockReason = Literal["method", "host", "path", "websocket", "popup"]


class GuardedFrame(Protocol):
    @property
    def parent_frame(self) -> "GuardedFrame | None": ...


class GuardedRequest(Protocol):
    @property
    def url(self) -> str: ...

    @property
    def method(self) -> str: ...

    @property
    def resource_type(self) -> str: ...

    @property
    def frame(self) -> GuardedFrame: ...

    def is_navigation_request(self) -> bool: ...


class ReadOnlyEgress(BrowserEgressProxy):
    """http·https만 잇는 중계기. ws·wss 연결은 아무도 듣지 않는 포트로 보낸다."""

    def __init__(
        self, *, resolver: AddressResolver | None = None, connect: Connector = start_connecting
    ) -> None:
        super().__init__(resolver=resolver, connect=connect)
        # 자리만 잡고 듣지 않는다. 쥐고 있는 동안에는 다른 프로그램이 이 포트를 쓰지 못한다.
        self._closed_port = socket.socket()
        self._closed_port.bind(("127.0.0.1", 0))

    @property
    def browser_arguments(self) -> list[str]:
        relay = f"socks5://127.0.0.1:{self.port}"
        nowhere = f"socks5://127.0.0.1:{self._closed_port.getsockname()[1]}"
        others = [item for item in super().browser_arguments if not item.startswith(PROXY_ARGUMENT)]
        # Chrome은 ws·wss에 socks 항목을 먼저 쓴다.
        return [f"{PROXY_ARGUMENT}http={relay};https={relay};socks={nowhere}", *others]

    def server_close(self) -> None:
        super().server_close()
        self._closed_port.close()


class BlockedRequest(BaseModel, frozen=True):
    reason: BlockReason
    method: str
    resource_type: str
    url: str
    document: int  # 막힌 때의 RequestGuard.document
    in_main_frame: bool

    @property
    def hides_content(self) -> bool:
        """막힌 탓에 화면이 실제와 달라졌을 수 있는지. 응답을 읽어 그리는 요청만 그렇다."""
        if self.reason == "websocket":
            return True
        is_readable = self.resource_type in {"fetch", "xhr"} and self.method != BEACON
        return self.reason == "method" and self.in_main_frame and is_readable


@dataclass(frozen=True)
class ClickMark:
    """누르기 직전의 상태. 이 뒤에 막힌 요청이 이 클릭의 것인지 가리는 데 쓴다."""

    selector: str
    document: int
    blocked_before: int


class RequestGuard:
    """쪽 하나의 요청을 가르고, 막은 것을 적는다."""

    def __init__(self, service_url: str) -> None:
        self.document = 0  # 최상위에 새 문서가 열릴 때마다 1 는다
        self.blocked: list[BlockedRequest] = []
        self.main_frame: GuardedFrame | None = None
        self._service_url = service_url

    def watch(self, page: Page) -> None:
        self.main_frame = page.main_frame
        # 새 문서가 열린 것은 브라우저에게 직접 듣는다. Playwright의 framenavigated는 주소만 바뀐
        # 것과 구별되지 않고, 요청으로 세면 미리 받아 둔 쪽(speculation rules)을 놓친다.
        devtools = page.context.new_cdp_session(page)
        devtools.on("Page.frameNavigated", self._on_new_document)
        devtools.send("Page.enable")

    def block_reason(self, request: GuardedRequest) -> BlockReason | None:
        if request.method not in READ_ONLY_METHODS:
            return "method"
        if not request.is_navigation_request():
            return None
        frame = _frame_of(request)
        if frame is None or self._is_in_popup(frame):
            return "popup"
        if frame.parent_frame is not None:
            return None
        if not has_same_hostname(request.url, self._service_url):
            return "host"
        address = urlsplit(request.url)
        return "path" if is_forbidden(path=f"{address.path}?{address.query}") else None

    def handle(self, route: Route, request: Request) -> None:
        if reason := self.block_reason(request):
            is_in_main_frame = self._is_in_main_frame(request)
            self._write_down(
                reason, request.method, request.resource_type, request.url, is_in_main_frame
            )
            # 다른 사유로 끊으면 보던 화면이 크롬의 오류 화면으로 바뀐다.
            route.abort("aborted")
        else:
            route.continue_()

    def refuse_web_socket(self, web_socket: WebSocketRoute) -> None:
        # 어느 프레임이 열었는지는 알 수 없어 본 프레임의 것으로 본다.
        self._write_down("websocket", "GET", "websocket", web_socket.url, True)
        web_socket.close()

    def mark_click(self, selector: str) -> ClickMark:
        return ClickMark(selector, self.document, len(self.blocked))

    def _on_new_document(self, event: dict[str, Any]) -> None:
        if "parentId" not in event["frame"]:  # iframe의 문서는 세지 않는다
            self.document += 1

    def _is_in_main_frame(self, request: GuardedRequest) -> bool:
        frame = _frame_of(request)
        return frame is not None and frame == self.main_frame

    def _is_in_popup(self, frame: GuardedFrame) -> bool:
        is_top_level = frame.parent_frame is None
        return is_top_level and self.main_frame is not None and frame != self.main_frame

    def _write_down(
        self, reason: BlockReason, method: str, resource_type: str, url: str, in_main_frame: bool
    ) -> None:
        self.blocked.append(
            BlockedRequest(
                reason=reason,
                method=method,
                resource_type=resource_type,
                url=mask_secret_values(url),
                document=self.document,
                in_main_frame=in_main_frame,
            )
        )


def _frame_of(request: GuardedRequest) -> GuardedFrame | None:
    """새 창의 첫 요청에는 아직 프레임이 없다."""
    try:
        return request.frame
    except PlaywrightError:
        return None


def blame_clicks(marks: Sequence[ClickMark], blocked: Sequence[BlockedRequest]) -> frozenset[str]:
    """막힌 요청을 일으킨 클릭의 셀렉터들.

    요청마다 바로 앞의 클릭을 본다. 그 사이에 새 문서가 열렸다면 새 화면이 스스로 보낸 것이므로
    클릭의 탓이 아니다. 새 창은 클릭한 화면을 바꾸지 않으므로 세지 않는다.
    """
    blamed = set()
    for position, request in enumerate(blocked):
        clicks_before = [mark for mark in marks if mark.blocked_before <= position]
        if request.reason == "popup" or not clicks_before:
            continue
        if clicks_before[-1].document == request.document:
            blamed.add(clicks_before[-1].selector)
    return frozenset(blamed)


def open_guarded_page(browser: Browser, *, service_url: str) -> tuple[Page, RequestGuard]:
    """새 컨텍스트에 읽기 전용 쪽을 연다. 다 쓰면 `page.context.close()`로 닫는다.

    브라우저는 ReadOnlyEgress의 인자로 띄운 것이어야 한다.
    """
    guard = RequestGuard(service_url)
    context = browser.new_context(service_workers="block", accept_downloads=False)
    context.add_init_script(PAGE_SCRIPT)
    context.route("**/*", guard.handle)
    context.route_web_socket("**/*", guard.refuse_web_socket)
    page = context.new_page()
    guard.watch(page)
    context.on("page", lambda popup: popup.close())
    page.on("dialog", _answer_dialog)
    return page, guard


def _answer_dialog(dialog: Dialog) -> None:
    # "이 쪽을 떠날까요?"에는 그러겠다고 답해야 다음 이동이 된다.
    if dialog.type == "beforeunload":
        dialog.accept()
    else:
        dialog.dismiss()
