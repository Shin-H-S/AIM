"""브라우저가 여는 모든 연결의 목적지를 검사하는 중계기.

검사할 것은 페이지가 요청한 URL이 아니라 브라우저가 실제로 연결하는 주소다. 그래서 검사를
연결 단계에 둔다. 브라우저는 모든 연결을 이 중계기(SOCKS5 프록시)에 맡기고, 중계기는 호스트
이름을 해석해 전부 공개 주소인지 확인한 뒤 **확인한 바로 그 주소로** 연결한다.

중계기는 바이트를 옮기기만 하고 내용을 보지 않는다. TLS는 브라우저와 대상 서버 사이에서
그대로 맺어지므로 인증서 오류나 HTTP/2는 직접 연결할 때와 같다.

이 방식을 고른 이유와 대안: docs/decisions/0004-browser-egress-address-check.md
"""

import contextlib
import logging
import os
import re
import selectors
import socket
import socketserver
import struct
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from ipaddress import ip_address
from typing import Any, Self
from urllib.parse import urlsplit

from aim_api.url_validation import (
    AddressResolver,
    HostResolutionError,
    UrlValidationError,
    resolve_public_addresses,
)

logger = logging.getLogger(__name__)

# 주소와 포트를 받아 연결을 시작한 소켓을 돌려준다. 연결이 끝나 있어도 된다.
Connector = Callable[[str, int], socket.socket]
Endpoint = tuple[str, int]
# 기다리는 소켓과, 그 소켓에서 기다리는 것(selectors.EVENT_READ 또는 EVENT_WRITE).
Awaited = tuple[socket.socket, int]

# 응답하지 않는 주소를 기다리는 한도. 시나리오 단계의 제한 시간(기본 10초)보다 길게 둔다 —
# 느린 서버는 지금처럼 단계의 시간 초과로 보고돼야 한다.
CONNECT_TIMEOUT_SECONDS = 30
# 기다리는 동안 중계기가 닫혔는지 확인하는 간격.
CLOSING_CHECK_SECONDS = 0.5
# 동시에 맡는 연결의 한도. Chrome은 프록시 하나에 32개까지만 연결하므로(WebSocket은 따로 32개)
# 정상적인 페이지는 닿지 않는다. 대상이 읽지 않는 업로드는 브라우저가 그만둬도 밀린 데이터에
# 가려 알아챌 수 없으므로, 그런 요청을 되풀이하는 페이지가 워커를 채우지 못하게 막는다.
MAX_OPEN_CONNECTIONS = 128
RELAY_CHUNK_BYTES = 64 * 1024
# SO_LINGER의 (켬, 0초): 닫을 때 정상 종료(FIN) 대신 강제 종료(RST)를 보낸다.
CLOSE_WITH_RESET = struct.pack("ii", 1, 0)
MAX_LOGGED_REFUSALS = 5

SOCKS_VERSION = 5
SOCKS_CONNECT = 1
SOCKS_IPV4 = 1
SOCKS_DOMAIN = 3
SOCKS_IPV6 = 4
SOCKS_IP_SIZES = {SOCKS_IPV4: 4, SOCKS_IPV6: 16}
SOCKS_NO_AUTHENTICATION = bytes([SOCKS_VERSION, 0])
# 뒤의 7바이트는 중계기가 쓴 주소를 적는 자리다. 브라우저는 읽기만 하고 쓰지 않는다.
SOCKS_SUCCEEDED = bytes([SOCKS_VERSION, 0, 0, SOCKS_IPV4, 0, 0, 0, 0, 0, 0])
SOCKS_FAILED = bytes([SOCKS_VERSION, 1, 0, SOCKS_IPV4, 0, 0, 0, 0, 0, 0])

# 중계기가 실패를 어떤 번호로 답하든 Chrome은 이 문구 하나로 보고한다.
SOCKS_ERROR_TEXT = "net::ERR_SOCKS_CONNECTION_FAILED"
# 그래서 이유는 중계기가 기억한다. 문구는 Chrome이 직접 연결했다면 썼을 것과 맞춘다.
DESTINATION_NOT_ALLOWED = "net::ERR_BLOCKED_BY_CLIENT"
NAME_NOT_RESOLVED = "net::ERR_NAME_NOT_RESOLVED"
CONNECTION_REFUSED = "net::ERR_CONNECTION_REFUSED"
CONNECTION_TIMED_OUT = "net::ERR_CONNECTION_TIMED_OUT"
ADDRESS_UNREACHABLE = "net::ERR_ADDRESS_UNREACHABLE"

URL_PATTERN = re.compile(r"(?:https?|wss?)://[^\s'\"]+")
DEFAULT_PORTS = {"http": 80, "ws": 80, "https": 443, "wss": 443}


class ConnectionNotNeededError(Exception):
    """브라우저가 떠났거나 중계기가 닫혀, 이 연결을 더 이어 갈 이유가 없다."""


def start_connecting(address: str, port: int) -> socket.socket:
    """연결을 시작만 한다. 결과는 소켓에 쓸 수 있게 됐을 때 안다."""
    family = socket.AF_INET6 if ip_address(address).version == 6 else socket.AF_INET
    connection = socket.socket(family, socket.SOCK_STREAM)
    try:
        disable_send_delay(connection)
        connection.setblocking(False)
        with contextlib.suppress(BlockingIOError):
            connection.connect((address, port))
    except OSError:
        connection.close()
        raise
    return connection


def disable_send_delay(connection: socket.socket) -> None:
    """작은 조각을 모았다 보내는 지연을 끈다. Chrome도 직접 연결할 때 끄고 쓴다."""
    connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)


def reset(connection: socket.socket) -> None:
    """정상 종료(FIN) 대신 강제 종료(RST)로 끊는다."""
    with contextlib.suppress(OSError):
        connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, CLOSE_WITH_RESET)
    connection.close()


def connection_failure_text(error: OSError) -> str:
    if isinstance(error, ConnectionRefusedError):
        return CONNECTION_REFUSED
    if isinstance(error, TimeoutError):
        return CONNECTION_TIMED_OUT
    return ADDRESS_UNREACHABLE


def url_endpoint(url: str) -> Endpoint | None:
    try:
        parts = urlsplit(url)
        port = parts.port or DEFAULT_PORTS.get(parts.scheme)
    except ValueError:
        return None
    if parts.hostname is None or port is None:
        return None
    return parts.hostname, port


class BrowserEgressProxy(socketserver.ThreadingTCPServer):
    """브라우저 하나가 도는 동안 떠 있는 중계기.

    `with`로 브라우저보다 먼저 열고 나중에 닫는다. 닫으면 남아 있던 연결도 곧 모두 끊기고,
    새로 연결하지 않는다.
    """

    daemon_threads = True
    # 브라우저는 한꺼번에 수십 개를 연결한다. 기본값(5)이면 넘친 연결이 1초 뒤에야 다시
    # 시도돼, 측정한 로딩 시간에 중계기의 지연이 섞인다.
    request_queue_size = 128

    def __init__(
        self,
        *,
        resolver: AddressResolver | None = None,
        connect: Connector = start_connecting,
    ) -> None:
        super().__init__(("127.0.0.1", 0), BrowserConnectionHandler)
        self.connect = connect
        self.is_closing = False
        self._resolver = resolver
        self._addresses: dict[str, list[str]] = {}
        self._failures: dict[Endpoint, str] = {}
        self._last_failure: str | None = None
        self._open_connections: set[socket.socket] = set()
        self._turned_away_count = 0

    @property
    def port(self) -> int:
        return int(self.server_address[1])

    @property
    def browser_arguments(self) -> list[str]:
        """모든 연결을 이 중계기에 맡기도록 브라우저를 띄우는 인자."""
        return [
            f"--proxy-server=socks5://127.0.0.1:{self.port}",
            # Chrome은 localhost·루프백·링크로컬을 프록시 없이 직접 연결한다. 그 예외를 끈다.
            "--proxy-bypass-list=<-loopback>",
            # WebRTC의 UDP는 프록시를 거치지 않으므로 쓰지 않게 한다. 이 설정의 이름이
            # 시나리오용 headless shell과 Lighthouse용 Chromium에서 서로 달라 둘 다 넘긴다.
            "--webrtc-ip-handling-policy=disable_non_proxied_udp",
            "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
        ]

    @property
    def refused_destinations(self) -> list[Endpoint]:
        """공개 주소가 아니어서 연결하지 않은 목적지."""
        return [
            endpoint
            for endpoint, reason in list(self._failures.items())
            if reason == DESTINATION_NOT_ALLOWED
        ]

    def __enter__(self) -> Self:
        threading.Thread(
            target=self.serve_forever,
            kwargs={"poll_interval": 0.1},
            name="browser-egress",
            daemon=True,
        ).start()
        return self

    def __exit__(self, *_: object) -> None:
        self.is_closing = True
        self.shutdown()
        self.server_close()
        self._log_what_was_not_connected()

    def get_request(self) -> tuple[socket.socket, Any]:
        connection, address = super().get_request()
        self._open_connections.add(connection)
        return connection, address

    def verify_request(self, request: Any, client_address: Any) -> bool:
        if len(self._open_connections) <= MAX_OPEN_CONNECTIONS:
            return True
        self._turned_away_count += 1
        return False

    def close_request(self, request: Any) -> None:
        self._open_connections.discard(request)
        super().close_request(request)

    def checked_addresses(self, endpoint: Endpoint) -> list[str]:
        """연결해도 되는 주소. 없으면 이유를 기억해 두고 빈 목록을 돌려준다."""
        host, port = endpoint
        # 한 번 확인한 이름은 이 중계기가 닫힐 때까지 그 주소로 쓴다. 연결마다 다시 물으면
        # 그 시간이 로딩 시간에 섞인다. 실패한 해석은 기억하지 않는다.
        if host not in self._addresses:
            try:
                self._addresses[host] = resolve_public_addresses(
                    host, port, resolver=self._resolver
                )
            except HostResolutionError:
                self.remember_failure(endpoint, NAME_NOT_RESOLVED)
                return []
            except UrlValidationError:
                self.remember_failure(endpoint, DESTINATION_NOT_ALLOWED)
                return []
        return self._addresses[host]

    def remember_failure(self, endpoint: Endpoint, reason: str) -> None:
        self._failures[endpoint] = reason
        self._last_failure = reason

    def forget_failure(self, endpoint: Endpoint) -> None:
        self._failures.pop(endpoint, None)

    def restore_error_text(self, text: str, url: str | None = None) -> str:
        """중계기를 거치며 뭉개진 연결 실패 문구를 직접 연결했을 때의 문구로 되돌린다.

        그대로 저장하면 연결 거부와 시간 초과가 구분되지 않고, 사용자의 서비스에는 없는 프록시
        문제로 읽힌다. `url`은 문구 안에 주소가 없을 때 쓰는, 그 실패가 일어난 주소다.
        """
        if SOCKS_ERROR_TEXT not in text:
            return text

        # 리다이렉트된 곳에서 실패하면 문구에는 잘 연결된 출발지만 남는다. 그때는 마지막으로
        # 실패한 연결을 이유로 본다.
        reason = self._last_failure
        for candidate in [*URL_PATTERN.findall(text), url or ""]:
            endpoint = url_endpoint(candidate)
            if endpoint in self._failures:
                reason = self._failures[endpoint]
                break
        return text.replace(SOCKS_ERROR_TEXT, reason) if reason else text

    def _log_what_was_not_connected(self) -> None:
        refused = self.refused_destinations
        if refused:
            logger.warning(
                "Refused %d browser destination(s) that are not public: %s",
                len(refused),
                ", ".join(f"{host}:{port}" for host, port in refused[:MAX_LOGGED_REFUSALS]),
            )
        if self._turned_away_count:
            logger.warning(
                "Turned away %d browser connection(s) over the limit of %d",
                self._turned_away_count,
                MAX_OPEN_CONNECTIONS,
            )


@dataclass(eq=False)
class Flow:
    """연결의 한 방향. 받는 쪽이 밀려 있으면 쥔 조각을 다 보낼 때까지 더 읽지 않는다."""

    source: socket.socket
    target: socket.socket
    unsent: bytes = b""
    is_over: bool = False

    @property
    def awaited(self) -> Awaited:
        """더 옮기려면 기다려야 하는 것."""
        if self.unsent:
            return self.target, selectors.EVENT_WRITE
        return self.source, selectors.EVENT_READ

    def move(self) -> None:
        """한 조각을 옮긴다. 아직 옮길 수 없으면 그대로 둔다."""
        with contextlib.suppress(BlockingIOError):
            if not self.unsent:
                self.unsent = self.source.recv(RELAY_CHUNK_BYTES)
                self.is_over = not self.unsent
            if self.unsent:
                self.unsent = self.unsent[self.target.send(self.unsent) :]


class BrowserConnectionHandler(socketserver.BaseRequestHandler):
    """브라우저가 맡긴 연결 하나. 스레드 하나가 양쪽 소켓을 끝까지 맡는다.

    소켓은 모두 기다리지 않는 방식(non-blocking)으로 쓰고, 기다리는 일은 `_wait`에서만 한다.
    그래야 어디서 막혀 있든 중계기가 닫힐 때 함께 끝난다. 이름 해석만은 도중에 멈출 수 없어,
    해석기가 답하거나 포기한 뒤에 끝난다.
    """

    request: socket.socket
    server: BrowserEgressProxy

    def setup(self) -> None:
        self._selector = selectors.DefaultSelector()
        self._watched: dict[socket.socket, int] = {}

    def finish(self) -> None:
        self._selector.close()

    def handle(self) -> None:
        # 취소된 요청의 연결은 도중에 끊긴다. 브라우저의 정상 동작이므로 조용히 끝낸다.
        with contextlib.suppress(OSError, ConnectionNotNeededError):
            self.request.setblocking(False)
            disable_send_delay(self.request)
            endpoint = self._read_endpoint()
            destination = self._open_destination(endpoint) if endpoint else None
            if destination is None:
                self.request.sendall(SOCKS_FAILED)
                return
            with destination:
                self.request.sendall(SOCKS_SUCCEEDED)
                self._relay(destination)

    def _read_endpoint(self) -> Endpoint | None:
        """SOCKS5 요청에서 목적지를 읽는다. 나가는 TCP 연결이 아니면 None이다."""
        version, method_count = self._read(2)
        if version != SOCKS_VERSION:
            raise ConnectionError("The client does not speak SOCKS5.")
        self._read(method_count)
        self.request.sendall(SOCKS_NO_AUTHENTICATION)

        _, command, _, address_type = self._read(4)
        if address_type == SOCKS_DOMAIN:
            host = self._read(self._read(1)[0]).decode("ascii", errors="replace")
        elif address_type in SOCKS_IP_SIZES:
            host = str(ip_address(self._read(SOCKS_IP_SIZES[address_type])))
        else:
            return None
        port = int.from_bytes(self._read(2), "big")
        return (host, port) if command == SOCKS_CONNECT else None

    def _read(self, size: int) -> bytes:
        data = b""
        while len(data) < size:
            self._wait((self.request, selectors.EVENT_READ))
            chunk = self.request.recv(size - len(data))
            if not chunk:
                raise ConnectionError("The browser closed the connection.")
            data += chunk
        return data

    def _open_destination(self, endpoint: Endpoint) -> socket.socket | None:
        """검사를 통과한 주소로 연결한다. 실패하면 이유를 기억해 두고 None을 돌려준다."""
        addresses = self.server.checked_addresses(endpoint)
        deadline = time.monotonic() + CONNECT_TIMEOUT_SECONDS
        first_error: OSError | None = None
        for address in addresses:
            try:
                destination = self._connect(address, endpoint[1], deadline)
            except OSError as exc:
                first_error = first_error or exc
                continue
            self.server.forget_failure(endpoint)
            return destination

        if first_error:
            self.server.remember_failure(endpoint, connection_failure_text(first_error))
        return None

    def _connect(self, address: str, port: int, deadline: float) -> socket.socket:
        self._check_still_needed(deadline)
        destination = self.server.connect(address, port)
        try:
            destination.setblocking(False)
            ready = self._wait(
                (destination, selectors.EVENT_WRITE),
                (self.request, selectors.EVENT_READ),
                deadline=deadline,
            )
            # 브라우저는 연결됐다는 답을 받기 전에는 아무것도 보내지 않는다. 읽을 것이 생겼다면
            # 연결을 끊고 떠난 것이다.
            if self.request in ready:
                raise ConnectionNotNeededError
            error_number = destination.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
            if error_number:
                raise OSError(error_number, os.strerror(error_number))
        except BaseException:
            destination.close()
            raise
        return destination

    def _relay(self, destination: socket.socket) -> None:
        """브라우저가 연결을 닫을 때까지 양방향으로 바이트를 옮긴다."""
        upload = Flow(self.request, destination)
        download = Flow(destination, self.request)
        flows = [download, upload]
        try:
            # 브라우저는 볼일이 끝나야 연결을 닫는다. 그때는 대상에서 더 받을 것도 없다.
            while upload in flows:
                ready = self._wait(*[flow.awaited for flow in flows])
                for flow in [flow for flow in flows if flow.awaited[0] in ready]:
                    flow.move()
                    if flow.is_over:
                        flows.remove(flow)
                        flow.target.shutdown(socket.SHUT_WR)
        except (OSError, ConnectionNotNeededError):
            # 보내다 끊겼어도 대상이 끊기 전에 보낸 응답은 남아 있을 수 있다. 직접 연결한
            # 브라우저라면 받았을 것이므로 마저 전한다.
            if upload.unsent:
                self._finish(download)
            # 강제로 끊긴 연결은 강제로 끊어 전한다. 정상 종료로 바꿔 전하면 브라우저는 도중에
            # 잘린 응답을 다 받은 것으로 보고, 실패한 로딩이 정상으로 기록된다.
            reset(self.request)
            reset(destination)

    def _finish(self, flow: Flow) -> None:
        with contextlib.suppress(OSError, ConnectionNotNeededError):
            while not flow.is_over:
                self._wait(flow.awaited)
                flow.move()

    def _wait(self, *awaited: Awaited, deadline: float | None = None) -> set[socket.socket]:
        """기다리던 것이 하나라도 준비되면 그 소켓들을 돌려준다."""
        events: dict[socket.socket, int] = {}
        for connection, event in awaited:
            events[connection] = events.get(connection, 0) | event

        # 중계하는 동안은 거의 늘 같은 것을 다시 기다린다. 매번 새로 등록하면 조각 하나를 옮기는
        # 데 드는 시간이 크게 는다.
        if events != self._watched:
            self._selector.close()
            self._selector = selectors.DefaultSelector()
            for connection, event in events.items():
                self._selector.register(connection, event, data=connection)
            self._watched = events

        while True:
            self._check_still_needed(deadline)
            if ready := self._selector.select(CLOSING_CHECK_SECONDS):
                return {key.data for key, _ in ready}

    def _check_still_needed(self, deadline: float | None) -> None:
        if self.server.is_closing:
            raise ConnectionNotNeededError
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError
