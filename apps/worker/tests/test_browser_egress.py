import contextlib
import errno
import logging
import queue
import socket
import socketserver
import struct
import threading
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from aim_api.url_validation import HostResolutionError, ResolvedAddress
from aim_worker import browser_egress
from aim_worker.browser_egress import BrowserEgressProxy
from socks_client import ask_proxy, domain_address, read_exactly, request_connection

PUBLIC_IP = "93.184.216.34"
OTHER_PUBLIC_IP = "93.184.216.35"

ADDRESSES = {
    "site.example": [PUBLIC_IP],
    "two.example": [PUBLIC_IP, OTHER_PUBLIC_IP],
    "down.example": [OTHER_PUBLIC_IP],
    "internal.example": ["10.0.0.5"],
    "mixed.example": [PUBLIC_IP, "10.0.0.5"],
    "gone.example": [],
}

SOCKS_ERROR = "net::ERR_SOCKS_CONNECTION_FAILED"


def resolve(hostname: str, port: int | None) -> list[ResolvedAddress]:
    _ = port
    return [ResolvedAddress(host=hostname, ip=ip) for ip in ADDRESSES[hostname]]


def wait_for(condition: Callable[[], bool], *, seconds: float = 5) -> bool:
    deadline = threading.Event()
    for _ in range(int(seconds / 0.02)):
        if condition():
            return True
        deadline.wait(0.02)
    return condition()


def is_closed(connection: socket.socket) -> bool:
    """상대가 연결을 끊었는지 끝까지 읽어 본다. 받지 않은 데이터를 두고 끊으면 RST가 온다."""
    connection.settimeout(5)
    with contextlib.suppress(ConnectionError):
        while connection.recv(64 * 1024):
            pass
    return True


def send_until_full(connection: socket.socket) -> None:
    """상대가 읽지 않아 더 보낼 수 없을 때까지 보낸다."""
    connection.settimeout(0.2)
    with contextlib.suppress(TimeoutError):
        while True:
            connection.sendall(bytes(64 * 1024))


class ShoutingServer(socketserver.ThreadingTCPServer):
    """공개 주소에 있는 셈 치는 대상 서버. 받은 글자를 대문자로 돌려준다."""

    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), ShoutingHandler)
        self.port = int(self.server_address[1])
        # 연결마다, 상대가 정상으로 끝냈는지(finished) 강제로 끊었는지(cut).
        self.endings: queue.SimpleQueue[str] = queue.SimpleQueue()


class ShoutingHandler(socketserver.BaseRequestHandler):
    request: socket.socket
    server: ShoutingServer

    def handle(self) -> None:
        try:
            while data := self.request.recv(1024):
                if data == b"cut":
                    self.cut_the_connection()
                    return
                while data == b"never end":
                    self.request.sendall(bytes(1024))
                self.request.sendall(data.upper())
        except ConnectionError:
            self.server.endings.put("cut")
        else:
            self.server.endings.put("finished")

    def cut_the_connection(self) -> None:
        """서버가 죽은 것처럼, 끝났다는 신호(FIN) 없이 강제로 끊는다(RST)."""
        self.request.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        self.request.close()


class Connector:
    """검사를 통과한 연결이 향한 주소를 적고, 실제로는 시험용 서버에 잇는다."""

    def __init__(self, server: ShoutingServer) -> None:
        self.port = server.port
        self.attempts: list[tuple[str, int]] = []
        self.errors: dict[str, OSError] = {}

    def __call__(self, address: str, port: int) -> socket.socket:
        self.attempts.append((address, port))
        if address in self.errors:
            raise self.errors[address]
        return socket.create_connection(("127.0.0.1", self.port))


class UnansweredConnector:
    """응답하지 않는 주소. 시작은 했지만 끝나지 않는 연결을 돌려준다."""

    def __init__(self) -> None:
        self.attempts: list[str] = []
        self._other_ends: list[socket.socket] = []

    def __call__(self, address: str, port: int) -> socket.socket:
        _ = port
        self.attempts.append(address)
        connection, other_end = socket.socketpair()
        self._other_ends.append(other_end)
        # 연결 중인 소켓은 아직 쓸 수 없는 소켓이다. 가득 채운 소켓도 그렇게 보인다.
        send_until_full(connection)
        return connection


@pytest.fixture
def server() -> Iterator[ShoutingServer]:
    with ShoutingServer() as running_server:
        threading.Thread(target=running_server.serve_forever, args=(0.01,), daemon=True).start()
        yield running_server
        running_server.shutdown()


@pytest.fixture
def connector(server: ShoutingServer) -> Connector:
    return Connector(server)


@pytest.fixture
def egress(connector: Connector) -> Iterator[BrowserEgressProxy]:
    with BrowserEgressProxy(resolver=resolve, connect=connector) as proxy:
        yield proxy


def test_relays_both_ways_through_the_address_it_checked(
    egress: BrowserEgressProxy,
    server: ShoutingServer,
    connector: Connector,
) -> None:
    browser, is_connected = ask_proxy(egress.port, domain_address("site.example"), 443)

    assert is_connected is True
    assert connector.attempts == [(PUBLIC_IP, 443)]
    with browser:
        browser.sendall(b"hello")
        assert read_exactly(browser, 5) == b"HELLO"
        browser.sendall(b"again")
        assert read_exactly(browser, 5) == b"AGAIN"
    assert server.endings.get(timeout=5) == "finished"


class TakesLittleAtATime(socket.socket):
    """한 번에 두 글자씩만, 그것도 한 번 걸러 받는 대상."""

    def __init__(self) -> None:
        connection, self.other_end = socket.socketpair()
        super().__init__(fileno=connection.detach())
        self._is_ready = False

    def send(self, data: Any, *_: object) -> int:
        self._is_ready = not self._is_ready
        if not self._is_ready:
            raise BlockingIOError
        return super().send(data[:2])


def test_a_slow_destination_gets_every_byte_in_order() -> None:
    destination = TakesLittleAtATime()
    with BrowserEgressProxy(
        resolver=resolve,
        connect=lambda address, port: destination,
    ) as egress:
        browser, _ = ask_proxy(egress.port, domain_address("site.example"))

        with browser, destination.other_end as receiver:
            browser.sendall(b"every byte, in order")
            receiver.settimeout(5)
            assert read_exactly(receiver, 20) == b"every byte, in order"


def test_lets_go_of_a_silent_destination_when_the_browser_leaves() -> None:
    connection, destination = socket.socketpair()
    with (
        destination,
        BrowserEgressProxy(resolver=resolve, connect=lambda address, port: connection) as egress,
    ):
        idle_threads = threading.active_count()
        browser, _ = ask_proxy(egress.port, domain_address("site.example"))

        browser.close()
        assert wait_for(lambda: threading.active_count() <= idle_threads)


def test_a_connection_the_destination_cut_does_not_look_finished(
    egress: BrowserEgressProxy,
) -> None:
    browser, _ = ask_proxy(egress.port, domain_address("site.example"))

    with browser:
        browser.sendall(b"cut")
        # 정상 종료로 전하면 브라우저는 도중에 잘린 응답을 다 받은 것으로 본다.
        with pytest.raises(ConnectionResetError):
            read_exactly(browser, 1)


class CutWhileUploading(socket.socket):
    """업로드를 다 받지 않고, 할 말만 보낸 뒤 강제로 끊은 대상.

    Linux는 강제로 끊겼다는 오류를 먼저 부른 쪽에 한 번만 준다. 보내다가 그 오류를 받으면 읽는
    쪽에는 남은 데이터와 정상 종료만 보인다. 실제로는 그때그때 다른 순서를 여기서는 정해 둔다.
    """

    def __init__(self, last_words: bytes) -> None:
        connection, self._other_end = socket.socketpair()
        super().__init__(fileno=connection.detach())
        self._last_words = last_words
        self._is_cut = False
        self.last_words_were_read = threading.Event()

    def send(self, *_: object) -> int:
        self._is_cut = True
        self._other_end.close()
        raise ConnectionResetError

    def recv(self, *_: object) -> bytes:
        if not self._is_cut:
            raise BlockingIOError
        if self._last_words:
            last_words, self._last_words = self._last_words, b""
            return last_words
        self.last_words_were_read.wait(timeout=5)
        return b""


@pytest.mark.parametrize("last_words", [b"", b"413 Too Large"])
def test_an_upload_the_destination_cut_does_not_look_finished(last_words: bytes) -> None:
    destination = CutWhileUploading(last_words)
    with BrowserEgressProxy(
        resolver=resolve,
        connect=lambda address, port: destination,
    ) as egress:
        browser, _ = ask_proxy(egress.port, domain_address("site.example"))

        with browser:
            browser.sendall(b"upload")
            # 끊기 전에 보낸 응답은 직접 연결한 브라우저라면 받았을 것이다.
            assert read_exactly(browser, len(last_words)) == last_words
            destination.last_words_were_read.set()
            with pytest.raises(ConnectionResetError):
                read_exactly(browser, 1)


class CutAfterAnswering(socket.socket):
    """응답을 정상으로 끝낸 뒤, 그래도 올라오는 업로드를 강제로 끊는 대상."""

    def __init__(self) -> None:
        connection, other_end = socket.socketpair()
        other_end.close()
        super().__init__(fileno=connection.detach())
        self.upload_was_sent = threading.Event()
        self.end_was_read = threading.Event()

    def recv(self, *_: object) -> bytes:
        self.upload_was_sent.wait(timeout=5)
        return b""

    def send(self, *_: object) -> int:
        self.end_was_read.wait(timeout=5)
        raise ConnectionResetError


def test_a_finished_answer_looks_finished_even_if_the_upload_is_cut() -> None:
    destination = CutAfterAnswering()
    with BrowserEgressProxy(
        resolver=resolve,
        connect=lambda address, port: destination,
    ) as egress:
        browser, _ = ask_proxy(egress.port, domain_address("site.example"))

        with browser:
            browser.sendall(b"upload")
            destination.upload_was_sent.set()
            assert browser.recv(1) == b""
            destination.end_was_read.set()


@pytest.mark.parametrize(
    "address",
    [
        domain_address("localhost"),
        domain_address("127.0.0.1"),
        domain_address("0.0.0.0"),
        domain_address("10.0.0.5"),
        domain_address("169.254.169.254"),
        domain_address("metadata.google.internal"),
        domain_address("::1"),
        domain_address("internal.example"),
        domain_address("mixed.example"),
        b"\x01" + socket.inet_aton("127.0.0.1"),
        b"\x01" + socket.inet_aton("169.254.169.254"),
        b"\x04" + socket.inet_pton(socket.AF_INET6, "::1"),
        b"\x04" + socket.inet_pton(socket.AF_INET6, "fe80::1"),
    ],
)
def test_refuses_destinations_aim_must_not_reach(
    egress: BrowserEgressProxy,
    connector: Connector,
    address: bytes,
) -> None:
    browser, is_connected = ask_proxy(egress.port, address)

    with browser:
        assert is_connected is False
    assert connector.attempts == []


def test_refuses_a_name_dns_cannot_carry(connector: Connector) -> None:
    # 실제 해석기로 본다. 이런 이름은 질의가 나가기 전에 실패한다.
    with BrowserEgressProxy(connect=connector) as egress:
        browser, is_connected = ask_proxy(egress.port, domain_address("a..b"))

    with browser:
        assert is_connected is False


@pytest.mark.parametrize("command", [2, 3])
def test_refuses_everything_but_outgoing_tcp(
    egress: BrowserEgressProxy,
    connector: Connector,
    command: int,
) -> None:
    # 2는 들어오는 연결 받기, 3은 UDP 중계. 둘 다 검사 밖의 통로가 된다.
    browser, is_connected = ask_proxy(egress.port, domain_address("site.example"), command=command)

    with browser:
        assert is_connected is False
    assert connector.attempts == []


def test_keeps_serving_after_a_client_that_does_not_speak_socks(
    egress: BrowserEgressProxy,
) -> None:
    with socket.create_connection(("127.0.0.1", egress.port), timeout=5) as stranger:
        stranger.sendall(b"GET / HTTP/1.1\r\nHost: site.example\r\n\r\n")
        assert is_closed(stranger)

    browser, is_connected = ask_proxy(egress.port, domain_address("site.example"))
    with browser:
        assert is_connected is True


def test_turns_away_connections_over_the_limit(
    connector: Connector,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(browser_egress, "MAX_OPEN_CONNECTIONS", 1)

    def is_served(proxy_port: int) -> bool:
        try:
            browser, is_connected = ask_proxy(proxy_port, domain_address("site.example"))
        except ConnectionError:
            return False
        browser.close()
        return is_connected

    with (
        caplog.at_level(logging.WARNING),
        BrowserEgressProxy(resolver=resolve, connect=connector) as egress,
    ):
        browser, is_connected = ask_proxy(egress.port, domain_address("site.example"))
        assert is_connected is True
        assert is_served(egress.port) is False
        browser.close()
        assert wait_for(lambda: is_served(egress.port))

    assert "over the limit of 1" in caplog.text


def test_looks_a_host_up_once_but_retries_a_failed_lookup(connector: Connector) -> None:
    lookups: list[str] = []

    def flaky_resolver(hostname: str, port: int | None) -> list[ResolvedAddress]:
        _ = port
        lookups.append(hostname)
        if len(lookups) == 1:
            raise HostResolutionError("Service URL host could not be resolved.")
        return [ResolvedAddress(host=hostname, ip=PUBLIC_IP)]

    with BrowserEgressProxy(resolver=flaky_resolver, connect=connector) as egress:
        outcomes = []
        for _ in range(3):
            browser, is_connected = ask_proxy(egress.port, domain_address("site.example"))
            browser.close()
            outcomes.append(is_connected)

    assert outcomes == [False, True, True]
    assert lookups == ["site.example", "site.example"]


def test_tries_the_next_address_when_one_does_not_answer(
    egress: BrowserEgressProxy,
    connector: Connector,
) -> None:
    connector.errors[PUBLIC_IP] = ConnectionRefusedError()

    browser, is_connected = ask_proxy(egress.port, domain_address("two.example"))

    with browser:
        assert is_connected is True
    assert connector.attempts == [(PUBLIC_IP, 80), (OTHER_PUBLIC_IP, 80)]


def test_the_first_address_that_failed_is_the_reason(
    egress: BrowserEgressProxy,
    connector: Connector,
) -> None:
    # IPv6로 나갈 길이 없는 컨테이너에서 뒤따르는 IPv6 주소는 늘 "닿을 수 없음"으로 끝난다.
    connector.errors[PUBLIC_IP] = ConnectionRefusedError()
    connector.errors[OTHER_PUBLIC_IP] = OSError(errno.ENETUNREACH, "unreachable")

    ask_proxy(egress.port, domain_address("two.example"))[0].close()

    assert (
        egress.restore_error_text(SOCKS_ERROR, "http://two.example/")
        == "net::ERR_CONNECTION_REFUSED"
    )


def test_all_addresses_of_a_host_share_one_time_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(browser_egress, "CONNECT_TIMEOUT_SECONDS", 0.1)
    connect = UnansweredConnector()

    with BrowserEgressProxy(resolver=resolve, connect=connect) as egress:
        browser, is_connected = ask_proxy(egress.port, domain_address("two.example"))
        browser.close()

    assert is_connected is False
    assert connect.attempts == [PUBLIC_IP]
    assert (
        egress.restore_error_text(SOCKS_ERROR, "http://two.example/")
        == "net::ERR_CONNECTION_TIMED_OUT"
    )


def test_stops_connecting_when_the_browser_leaves() -> None:
    connect = UnansweredConnector()
    with BrowserEgressProxy(resolver=resolve, connect=connect) as egress:
        idle_threads = threading.active_count()
        browser = request_connection(egress.port, domain_address("two.example"))
        assert wait_for(lambda: connect.attempts == [PUBLIC_IP])

        browser.close()
        assert wait_for(lambda: threading.active_count() <= idle_threads)

    # 대상이 실패한 것이 아니다. 다음 주소를 시도하지도, 실패로 기억하지도 않는다.
    assert connect.attempts == [PUBLIC_IP]
    assert egress.restore_error_text(SOCKS_ERROR, "http://two.example/") == SOCKS_ERROR


@pytest.mark.parametrize(
    ("family", "address"),
    [(socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")],
)
def test_dials_the_address_and_port_it_is_given(
    family: socket.AddressFamily,
    address: str,
) -> None:
    with socket.create_server((address, 0), family=family) as listener:
        port = listener.getsockname()[1]
        with browser_egress.start_connecting(address, port) as connection:
            # 연결되기를 여기서 기다리면, 응답 없는 주소에서는 중계기가 닫혀도 끝낼 수 없다.
            assert connection.getblocking() is False
            listener.settimeout(5)
            accepted, caller = listener.accept()
            with accepted:
                assert caller == connection.getsockname()


@pytest.fixture
def local_egress(monkeypatch: pytest.MonkeyPatch) -> Iterator[BrowserEgressProxy]:
    """이 컴퓨터로 실제로 연결하는 중계기.

    공개 주소에는 시험용 서버를 띄울 수 없으므로, 검사를 통과한 주소가 루프백인 셈 친다.
    """
    monkeypatch.setattr(
        browser_egress,
        "resolve_public_addresses",
        lambda hostname, port, *, resolver: ["127.0.0.1"],
    )
    with BrowserEgressProxy() as proxy:
        yield proxy


def test_connects_without_a_test_connector(
    local_egress: BrowserEgressProxy,
    server: ShoutingServer,
) -> None:
    browser, is_connected = ask_proxy(
        local_egress.port, domain_address("site.example"), server.port
    )

    with browser:
        assert is_connected is True
        browser.sendall(b"hello")
        assert read_exactly(browser, 5) == b"HELLO"


def test_reports_a_port_nobody_listens_on_as_refused(local_egress: BrowserEgressProxy) -> None:
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        port = unused.getsockname()[1]
        browser, is_connected = ask_proxy(local_egress.port, domain_address("site.example"), port)
        browser.close()

    assert is_connected is False
    assert (
        local_egress.restore_error_text(SOCKS_ERROR, f"http://site.example:{port}/")
        == "net::ERR_CONNECTION_REFUSED"
    )


@pytest.mark.parametrize(
    ("error", "expected_reason"),
    [
        (ConnectionRefusedError(), "net::ERR_CONNECTION_REFUSED"),
        (TimeoutError(), "net::ERR_CONNECTION_TIMED_OUT"),
        (OSError(errno.ENETUNREACH, "unreachable"), "net::ERR_ADDRESS_UNREACHABLE"),
    ],
)
def test_restores_why_the_destination_could_not_be_reached(
    egress: BrowserEgressProxy,
    connector: Connector,
    error: OSError,
    expected_reason: str,
) -> None:
    connector.errors[OTHER_PUBLIC_IP] = error
    browser, is_connected = ask_proxy(egress.port, domain_address("down.example"), 443)
    browser.close()
    assert is_connected is False

    assert (
        egress.restore_error_text(f"Page.goto: {SOCKS_ERROR} at https://down.example/login")
        == f"Page.goto: {expected_reason} at https://down.example/login"
    )


@pytest.mark.parametrize(
    ("text", "url", "expected"),
    [
        # 요청 실패: 문구에는 주소가 없고 따로 온다.
        (SOCKS_ERROR, "http://down.example/a.js", "net::ERR_CONNECTION_REFUSED"),
        (SOCKS_ERROR, "http://internal.example/a.js", "net::ERR_BLOCKED_BY_CLIENT"),
        # 없는 이름은 막은 것이 아니다. 사용자가 고칠 것이 서로 다르다.
        (SOCKS_ERROR, "http://gone.example/a.js", "net::ERR_NAME_NOT_RESOLVED"),
        # WebSocket: 따로 온 주소는 스크립트의 위치이고, 실패한 주소는 문구 안에 있다.
        (
            f"WebSocket connection to 'ws://internal.example/ws' failed: {SOCKS_ERROR}",
            "http://down.example/app.js",
            "WebSocket connection to 'ws://internal.example/ws' failed: net::ERR_BLOCKED_BY_CLIENT",
        ),
        # 리다이렉트: 문구의 주소는 잘 연결된 출발지다. 마지막으로 실패한 연결이 이유다.
        (
            f"Page.goto: {SOCKS_ERROR} at http://site.example/start",
            None,
            "Page.goto: net::ERR_BLOCKED_BY_CLIENT at http://site.example/start",
        ),
        ("net::ERR_CERT_DATE_INVALID", "http://down.example/", "net::ERR_CERT_DATE_INVALID"),
    ],
)
def test_restores_the_reason_of_the_connection_the_text_is_about(
    egress: BrowserEgressProxy,
    connector: Connector,
    text: str,
    url: str | None,
    expected: str,
) -> None:
    connector.errors[OTHER_PUBLIC_IP] = ConnectionRefusedError()
    for host in ("site.example", "down.example", "gone.example", "internal.example"):
        browser, _ = ask_proxy(egress.port, domain_address(host))
        browser.close()

    assert egress.restore_error_text(text, url) == expected


def test_a_recovered_destination_is_no_longer_the_reason(
    egress: BrowserEgressProxy,
    connector: Connector,
) -> None:
    connector.errors[PUBLIC_IP] = ConnectionRefusedError()
    ask_proxy(egress.port, domain_address("site.example"))[0].close()
    connector.errors.clear()
    for host in ("site.example", "internal.example"):
        ask_proxy(egress.port, domain_address(host))[0].close()

    # site.example은 다시 연결됐고, 거기서 리다이렉트된 곳이 막혔다.
    assert (
        egress.restore_error_text(f"{SOCKS_ERROR} at http://site.example/start")
        == "net::ERR_BLOCKED_BY_CLIENT at http://site.example/start"
    )


def test_is_reachable_from_this_machine_only(egress: BrowserEgressProxy) -> None:
    assert egress.socket.getsockname()[0] == "127.0.0.1"


# 워커 프로세스는 오래 산다. 검사가 끝난 뒤에도 남는 것이 있으면 검사마다 쌓인다.


def test_closing_cuts_connections_that_are_still_open(
    server: ShoutingServer,
    connector: Connector,
) -> None:
    threads_before = threading.active_count()
    with BrowserEgressProxy(resolver=resolve, connect=connector) as egress:
        browser, is_connected = ask_proxy(egress.port, domain_address("site.example"))
        assert is_connected is True

    with browser:
        assert is_closed(browser)
    assert server.endings.get(timeout=5) == "cut"
    assert wait_for(lambda: threading.active_count() <= threads_before)


def test_closing_ends_a_download_that_never_ends(
    server: ShoutingServer,
    connector: Connector,
) -> None:
    with BrowserEgressProxy(resolver=resolve, connect=connector) as egress:
        browser, _ = ask_proxy(egress.port, domain_address("site.example"))
        browser.sendall(b"never end")
        reader = threading.Thread(target=is_closed, args=(browser,), daemon=True)
        reader.start()

    with browser:
        assert server.endings.get(timeout=5) == "cut"
        reader.join(timeout=5)
        assert not reader.is_alive()


def test_closing_ends_an_upload_the_destination_does_not_read() -> None:
    threads_before = threading.active_count()
    connection, destination = socket.socketpair()
    with BrowserEgressProxy(
        resolver=resolve,
        connect=lambda address, port: connection,
    ) as egress:
        browser, _ = ask_proxy(egress.port, domain_address("site.example"))
        send_until_full(browser)

    with browser, destination:
        assert wait_for(lambda: threading.active_count() <= threads_before)
        assert is_closed(destination)


def test_closing_gives_up_connections_that_are_still_being_opened() -> None:
    threads_before = threading.active_count()
    connect = UnansweredConnector()
    with BrowserEgressProxy(resolver=resolve, connect=connect) as egress:
        browser = request_connection(egress.port, domain_address("two.example"))
        assert wait_for(lambda: connect.attempts == [PUBLIC_IP])

    with browser:
        assert wait_for(lambda: threading.active_count() <= threads_before)
    assert connect.attempts == [PUBLIC_IP]


def test_does_not_start_connecting_after_closing(connector: Connector) -> None:
    threads_before = threading.active_count()
    is_resolving = threading.Event()
    is_proxy_closed = threading.Event()
    closed_before_the_answer: list[bool] = []

    def slow_resolver(hostname: str, port: int | None) -> list[ResolvedAddress]:
        is_resolving.set()
        closed_before_the_answer.append(is_proxy_closed.wait(timeout=5))
        return resolve(hostname, port)

    with BrowserEgressProxy(resolver=slow_resolver, connect=connector) as egress:
        browser = request_connection(egress.port, domain_address("site.example"))
        assert is_resolving.wait(timeout=5)
    is_proxy_closed.set()

    with browser:
        assert wait_for(lambda: threading.active_count() <= threads_before)
    assert closed_before_the_answer == [True]
    assert connector.attempts == []


def test_closing_stops_accepting_connections(connector: Connector) -> None:
    with BrowserEgressProxy(resolver=resolve, connect=connector) as egress:
        port = egress.port

    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=5)


def test_lists_the_destinations_it_refused(
    egress: BrowserEgressProxy,
    connector: Connector,
) -> None:
    connector.errors[OTHER_PUBLIC_IP] = ConnectionRefusedError()
    for host, port in (
        ("internal.example", 8080),
        ("site.example", 80),
        ("down.example", 80),
        ("gone.example", 80),
    ):
        ask_proxy(egress.port, domain_address(host), port)[0].close()

    # 연결이 거부된 down.example과 이름이 없는 gone.example은 막은 것이 아니다.
    assert egress.refused_destinations == [("internal.example", 8080)]


def test_logs_refused_destinations_once_per_run(
    connector: Connector,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with (
        caplog.at_level(logging.WARNING),
        BrowserEgressProxy(resolver=resolve, connect=connector) as egress,
    ):
        for host in ("internal.example", "internal.example", "site.example", "localhost"):
            browser, _ = ask_proxy(egress.port, domain_address(host))
            browser.close()

    assert [record.getMessage() for record in caplog.records] == [
        "Refused 2 browser destination(s) that are not public: internal.example:80, localhost:80"
    ]
