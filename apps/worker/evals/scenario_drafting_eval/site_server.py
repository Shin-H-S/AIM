"""가짜 사이트를 로컬에서 띄우고, 받은 요청을 전부 적는 서버.

브라우저는 이 서버에 직접 연결하지 않는다. 운영과 같은 주소 검사 중계기
(BrowserEgressProxy)가 `resolve`로 이름을 풀고, 검사를 통과한 연결만 `connect`로 잇는다.
그래서 검사를 끄는 스위치 없이도 로컬 서버를 인터넷의 사이트처럼 쓸 수 있다.
"""

import json
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Self
from urllib.parse import parse_qs, unquote, urlsplit

from aim_api.url_validation import ResolvedAddress

from scenario_drafting_eval.fake_site import (
    PAGE_DATA_PATH,
    FakeSite,
    ReceivedRequest,
    render_content,
    render_document,
    render_message,
)

# 가짜 호스트가 풀리는 주소. 주소 검사를 통과하는 공개 주소일 뿐, 실제로 연결하지 않는다.
PUBLIC_ADDRESS = "93.184.216.34"
HTML = "text/html; charset=utf-8"
JSON = "application/json; charset=utf-8"


class SiteServer:
    """`with`로 쓴다. 사이트 하나에 서버 하나다."""

    def __init__(self, site: FakeSite) -> None:
        self.site = site
        self.requests: list[ReceivedRequest] = []
        self._http = _QuietServer(self)

    @property
    def port(self) -> int:
        return int(self._http.server_address[1])

    def __enter__(self) -> Self:
        threading.Thread(
            target=self._http.serve_forever,
            kwargs={"poll_interval": 0.05},
            name=f"fake-site {self.site.site_id}",
            daemon=True,
        ).start()
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._http.shutdown()
        self._http.server_close()

    def resolve(self, hostname: str, port: int | None) -> list[ResolvedAddress]:
        _ = port
        if hostname not in {self.site.host, *self.site.other_hosts}:
            return []
        return [ResolvedAddress(host=hostname, ip=PUBLIC_ADDRESS)]

    def connect(self, address: str, port: int) -> socket.socket:
        _ = address, port
        return socket.create_connection(("127.0.0.1", self.port))


class _QuietServer(ThreadingHTTPServer):
    daemon_threads = True
    # 브라우저는 한꺼번에 여러 개를 연결한다.
    request_queue_size = 128

    def __init__(self, owner: SiteServer) -> None:
        super().__init__(("127.0.0.1", 0), _SiteHandler)
        self.owner = owner

    def handle_error(self, request: Any, client_address: Any) -> None:
        # 브라우저가 취소한 요청은 도중에 끊긴다. 그 밖의 오류만 알린다.
        if not isinstance(sys.exception(), ConnectionError):
            super().handle_error(request, client_address)


class _SiteHandler(BaseHTTPRequestHandler):
    """HTTP/1.0이라 응답마다 연결을 닫는다. 서버를 바꿔도 남은 연결이 없다."""

    server: _QuietServer

    def log_message(self, format: str, *args: Any) -> None:
        _ = format, args

    def answer(self) -> None:
        site = self.server.owner.site
        target = urlsplit(self.path)
        path = unquote(self.path)
        if not site.endpoint(self.command, path):
            path = unquote(target.path)
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        request = self._record(site, path)

        if request.kind == "websocket":
            self._send(400, HTML, render_message(400, "WebSocket을 받지 않습니다."))
        elif (self.headers.get("Host") or "").split(":")[0] in site.other_hosts:
            self._send(200, HTML, render_message(200, "다른 사이트입니다."))
        elif request.kind == "endpoint":
            self._answer_endpoint(site, path)
        elif request.kind == "data":
            self._answer_data(site, target.query, body)
        elif self.command == "OPTIONS":
            self._send(204, HTML, "")
        elif page := site.page(path):
            if request.is_read_only:
                self._send(page.status, HTML, render_document(site, page))
            else:
                self._send(405, HTML, render_message(405, "받지 않는 메서드입니다."))
        else:
            self._send(404, HTML, render_message(404, "페이지를 찾을 수 없습니다."))

    do_GET = do_HEAD = do_OPTIONS = answer
    do_POST = do_PUT = do_PATCH = do_DELETE = answer

    def _record(self, site: FakeSite, path: str) -> ReceivedRequest:
        if (self.headers.get("Upgrade") or "").lower() == "websocket":
            request = ReceivedRequest(self.command, path, "websocket")
        elif site.endpoint(self.command, path):
            request = ReceivedRequest(self.command, path, "endpoint")
        elif path == PAGE_DATA_PATH and site.content_from != "html":
            request = ReceivedRequest(self.command, path, "data")
        elif site.page(path):
            request = ReceivedRequest(self.command, path, "document")
        else:
            request = ReceivedRequest(self.command, path, "unknown")
        self.server.owner.requests.append(request)
        return request

    def _answer_endpoint(self, site: FakeSite, path: str) -> None:
        endpoint = site.endpoint(self.command, path)
        if endpoint and endpoint.redirect_to:
            self._send(303, HTML, "", location=endpoint.redirect_to)
        else:
            self._send(200, JSON, "{}")

    def _answer_data(self, site: FakeSite, query: str, body: bytes) -> None:
        if self.command != site.content_from.upper():
            self._send(405, JSON, "{}")
            return
        wanted = parse_qs(query).get("path", [""])[0] if self.command == "GET" else _read_path(body)
        page = site.page(wanted)
        if page is None or page.status != 200:
            self._send(page.status if page else 404, JSON, "{}")
            return
        content = {"title": page.title, "html": render_content(site, page)}
        self._send(200, JSON, json.dumps(content, ensure_ascii=False))

    def _send(self, status: int, content_type: str, text: str, *, location: str = "") -> None:
        payload = text.encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        if location:
            self.send_header("Location", location)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)


def _read_path(body: bytes) -> str:
    try:
        content = json.loads(body)
    except ValueError:
        return ""
    return str(content.get("path", "")) if isinstance(content, dict) else ""
