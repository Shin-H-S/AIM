"""중계기에 브라우저와 같은 방식(SOCKS5)으로 말을 거는 시험용 클라이언트."""

import socket
from collections.abc import Sequence


def read_exactly(connection: socket.socket, size: int) -> bytes:
    data = b""
    while len(data) < size:
        chunk = connection.recv(size - len(data))
        if not chunk:
            raise ConnectionError("The proxy closed the connection.")
        data += chunk
    return data


def domain_address(host: str) -> bytes:
    """Chrome은 IP 주소도 이 도메인 형식으로 보낸다."""
    name = host.encode("ascii")
    return bytes([3, len(name)]) + name


def request_connection(
    proxy_port: int,
    address: bytes,
    port: int = 80,
    *,
    command: int = 1,
) -> socket.socket:
    """연결을 맡기고 답은 기다리지 않는다."""
    browser = socket.create_connection(("127.0.0.1", proxy_port), timeout=5)
    browser.sendall(b"\x05\x01\x00")
    assert read_exactly(browser, 2) == b"\x05\x00"
    browser.sendall(bytes([5, command, 0]) + address + port.to_bytes(2, "big"))
    return browser


def ask_proxy(
    proxy_port: int,
    address: bytes,
    port: int = 80,
    *,
    command: int = 1,
) -> tuple[socket.socket, bool]:
    """연결을 맡기고, 열린 소켓과 연결됐는지를 돌려준다."""
    browser = request_connection(proxy_port, address, port, command=command)
    reply = read_exactly(browser, 10)
    assert reply[0] == 5
    return browser, reply[1] == 0


def browser_can_reach(browser_arguments: Sequence[str], host: str) -> bool:
    """이 인자로 띄운 브라우저가 host에 연결할 수 있는지, 인자에 적힌 중계기에 물어본다."""
    prefix = "--proxy-server=socks5://127.0.0.1:"
    ports = [item.removeprefix(prefix) for item in browser_arguments if item.startswith(prefix)]
    assert len(ports) == 1, "The browser is not behind the egress proxy."
    # 이 인자가 없으면 Chrome은 루프백과 링크로컬을 중계기 없이 직접 연결한다.
    assert "--proxy-bypass-list=<-loopback>" in browser_arguments

    browser, is_connected = ask_proxy(int(ports[0]), domain_address(host))
    browser.close()
    return is_connected
