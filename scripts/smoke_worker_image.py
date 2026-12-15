"""워커 이미지 안에서 실행하는 스모크 테스트.

`scripts/check-image.sh`가 빌드한 이미지에 표준 입력으로 넣어, 이미지의 실행 계정으로
돌린다. 운영 코드가 브라우저를 띄우는 경로를 그대로 부르므로 Chromium·시스템
라이브러리·Lighthouse·파일 권한이 한꺼번에 맞아야 통과한다.

플래그를 여기에 베껴 쓰지 않고 운영 함수를 부르는 이유: 베낀 값은 운영 코드가 바뀌어도
옛 값으로 통과한다. 함수 이름이 바뀌면 mypy가 CI에서 먼저 잡는다.

두 브라우저가 주소 검사를 거쳐서만 연결하는지도 여기서 본다. 그것을 정하는 브라우저 인자의
이름과 뜻은 Chromium이 정하고 버전에 따라 바뀌므로, 실제 브라우저가 없는 pytest로는 알 수 없다.
"""

import contextlib
import http.server
import socket
import tempfile
import threading
from collections.abc import Iterator
from pathlib import Path

from aim_api.url_validation import ResolvedAddress
from aim_worker.browser_egress import BrowserEgressProxy
from aim_worker.lighthouse import (
    build_lighthouse_command,
    parse_lighthouse_output,
    read_category_score,
    run_lighthouse_command,
)
from aim_worker.playwright_runner import launch_browser, run_playwright_scenario
from playwright.sync_api import sync_playwright

LIGHTHOUSE_TIMEOUT_SECONDS = 120

# 공개 주소에 있는 셈 치는 서비스. 실제 연결은 아래 open_egress가 이 컨테이너 안으로 돌린다.
SERVICE_HOST = "service.example"
SERVICE_ADDRESS = "93.184.216.34"
SERVICE_URL = f"http://{SERVICE_HOST}/"
METADATA_ENDPOINT = ("169.254.169.254", 80)
TURN_ENDPOINT = ("127.0.0.1", 3478)

# 브라우저가 연결을 열 수 있는 방법마다 하나씩, 공개되지 않은 주소로 시도하는 페이지.
PAGE = """<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>AIM worker image smoke test</title>
  </head>
  <body>
    <main><h1>AIM worker image smoke test</h1></main>
    <img src="/redirect" alt="Redirected image" width="16" height="16">
    <script>
      new WebSocket("ws://127.0.0.1:{tcp_port}/");
      fetch("http://169.254.169.254/").catch(() => {{}});
      const connection = new RTCPeerConnection({{
        iceServers: [
          {{ urls: "stun:127.0.0.1:{udp_port}" }},
          {{ urls: "turn:127.0.0.1:3478?transport=tcp", username: "aim", credential: "aim" }},
        ],
      }});
      connection.createDataChannel("aim");
      connection.createOffer().then((offer) => connection.setLocalDescription(offer));
    </script>
  </body>
</html>
"""
PAGE_SETTLE_MS = 3000


class InternalService:
    """브라우저가 닿으면 안 되는 곳. 커널이 받아 둔 연결과 패킷만으로 닿았는지 안다."""

    def __init__(self) -> None:
        self.tcp = socket.create_server(("127.0.0.1", 0))
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.udp.bind(("127.0.0.1", 0))
        self.tcp.setblocking(False)
        self.udp.setblocking(False)
        self.tcp_endpoint: tuple[str, int] = self.tcp.getsockname()
        self.udp_port: int = self.udp.getsockname()[1]

    def contacts(self) -> list[str]:
        contacts = []
        with contextlib.suppress(BlockingIOError):
            self.tcp.accept()[0].close()
            contacts.append("TCP")
        with contextlib.suppress(BlockingIOError):
            self.udp.recv(1500)
            contacts.append("UDP")
        return contacts

    def close(self) -> None:
        self.tcp.close()
        self.udp.close()


@contextlib.contextmanager
def serve_page(internal: InternalService) -> Iterator[int]:
    page = PAGE.format(tcp_port=internal.tcp_endpoint[1], udp_port=internal.udp_port).encode()

    class ServiceHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{internal.tcp_endpoint[1]}/")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)

        def log_message(self, format: str, *args: object) -> None:
            pass

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), ServiceHandler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            yield server.server_port
        finally:
            server.shutdown()


def open_egress(service_port: int) -> BrowserEgressProxy:
    def resolve(hostname: str, port: int | None) -> list[ResolvedAddress]:
        _ = port
        return [ResolvedAddress(hostname, SERVICE_ADDRESS)] if hostname == SERVICE_HOST else []

    def connect(address: str, port: int) -> socket.socket:
        if (address, port) != (SERVICE_ADDRESS, 80):
            raise ConnectionRefusedError
        return socket.create_connection(("127.0.0.1", service_port))

    return BrowserEgressProxy(resolver=resolve, connect=connect)


def require_checked_connections(
    browser_name: str,
    egress: BrowserEgressProxy,
    internal: InternalService,
) -> None:
    contacts = internal.contacts()
    if contacts:
        raise SystemExit(f"{browser_name} reached a private address over {contacts}.")

    # 닿지 않은 것만으로는 부족하다. 페이지가 시도조차 하지 않았어도 닿지 않는다.
    expected = {internal.tcp_endpoint, METADATA_ENDPOINT, TURN_ENDPOINT}
    unseen = expected - set(egress.refused_destinations)
    if unseen:
        raise SystemExit(f"{browser_name} never asked the address check about {unseen}.")
    print(f"ok: {browser_name} connects only through the address check")


def check_scenario_browser(internal: InternalService, service_port: int) -> None:
    # 단계가 없어도 운영과 같은 인자로 Chromium을 띄우고 페이지를 연 뒤 닫는다.
    result = run_playwright_scenario([])
    if not result.is_successful:
        raise SystemExit(f"Scenario browser failed: {result.failure_reason}")
    print("ok: Playwright launched Chromium with the production launch options")

    with open_egress(service_port) as egress, sync_playwright() as playwright:
        browser = launch_browser(playwright, egress)
        page = browser.new_page()
        page.goto(SERVICE_URL)
        page.wait_for_timeout(PAGE_SETTLE_MS)
        browser.close()
    require_checked_connections("The scenario browser", egress, internal)


def check_lighthouse(internal: InternalService, service_port: int) -> None:
    with tempfile.TemporaryDirectory() as directory, open_egress(service_port) as egress:
        output_path = Path(directory) / "lighthouse.json"
        completed = run_lighthouse_command(
            build_lighthouse_command(
                lighthouse_command="lighthouse",
                service_url=SERVICE_URL,
                output_path=output_path,
                egress=egress,
            ),
            LIGHTHOUSE_TIMEOUT_SECONDS,
        )
        if completed.returncode != 0:
            raise SystemExit(
                f"Lighthouse exited with {completed.returncode}:\n{completed.stderr[-2000:]}"
            )

        score = read_category_score(parse_lighthouse_output(output_path), "performance")
        if score is None:
            raise SystemExit("Lighthouse finished without a performance score.")
        print(f"ok: Lighthouse audited a local page (performance {score})")
    require_checked_connections("The Lighthouse browser", egress, internal)


if __name__ == "__main__":
    internal_service = InternalService()
    with serve_page(internal_service) as page_port:
        check_scenario_browser(internal_service, page_port)
        check_lighthouse(internal_service, page_port)
    internal_service.close()
