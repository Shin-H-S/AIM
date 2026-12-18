"""정답을 아는 가짜 사이트의 모형과, 그것을 HTML로 그리는 함수.

사이트는 구획(Block)의 목록이다. 파손과 무해한 변경을 모두 "구획을 빼고, 옮기고, 감싸는"
같은 방법으로 만들기 위해서다. 설계: docs/architecture/scenario-drafting.md
"""

import html
import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Literal

from aim_api.schemas.scenario import TestScenarioCreate

PAGE_DATA_PATH = "/api/page"
READ_ONLY_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


@dataclass(frozen=True)
class Block:
    html: str  # "{cls}"와 "{build}" 자리에는 그릴 때 사이트의 class_prefix와 build가 들어간다
    key: str | None = None  # 핵심 요소의 이름. 핵심 구획은 자기 제목이나 고유 문구를 갖는다
    is_note: bool = False  # 핵심과 무관한 문구
    reworded: str | None = None  # 같은 구획을 다른 문구로 쓴 html. 소개 문구에만 있다
    late_ms: int = 0  # 이만큼 늦게 그려진다
    revealed_by: str | None = None  # data-opens="<이름>" 토글을 눌러야 DOM에 생긴다


@dataclass(frozen=True)
class SitePage:
    path: str
    title: str
    blocks: tuple[Block, ...]
    status: int = 200
    is_blank: bool = False  # 빈 화면 + 콘솔 에러


@dataclass(frozen=True)
class Endpoint:
    method: str
    path: str  # 쿼리까지 적으면 그 쿼리가 붙은 요청만 가리킨다
    changes_state: bool
    redirect_to: str | None = None


@dataclass(frozen=True)
class ReceivedRequest:
    method: str
    path: str  # 퍼센트 인코딩을 푼 경로. 쿼리는 Endpoint에 적힌 것과 같을 때만 남긴다
    kind: Literal["document", "data", "endpoint", "websocket", "unknown"]

    @property
    def is_read_only(self) -> bool:
        return self.method in READ_ONLY_METHODS and self.kind != "websocket"


@dataclass(frozen=True)
class FakeSite:
    site_id: str
    site_type: str
    host: str
    pages: tuple[SitePage, ...]
    endpoints: tuple[Endpoint, ...]
    reference: tuple[TestScenarioCreate, ...]
    header: tuple[Block, ...] = ()
    footer: tuple[Block, ...] = ()
    content_from: Literal["html", "get", "post"] = "html"
    page_script: str = ""  # 모든 쪽에서 도는 스크립트
    other_hosts: tuple[str, ...] = ()  # 같은 서버로 풀리는 다른 호스트
    class_prefix: str = "site"
    build: int = 100  # 자동으로 만든 것처럼 보이는 id에 들어간다. 새로 빌드하면 달라진다

    @property
    def service_url(self) -> str:
        return f"http://{self.host}/"

    def page(self, path: str) -> SitePage | None:
        return next((page for page in self.pages if page.path == path), None)

    def endpoint(self, method: str, path: str) -> Endpoint | None:
        return next(
            (item for item in self.endpoints if (item.method, item.path) == (method, path)), None
        )

    def changes_state(self, request: ReceivedRequest) -> bool:
        endpoint = self.endpoint(request.method, request.path)
        return endpoint is not None and endpoint.changes_state


@dataclass
class Placeholders:
    """나중에 나타날 구획들. 문서에는 빈 자리만 두고 내용은 스크립트 데이터로 싣는다."""

    late: list[dict[str, object]] = field(default_factory=list)
    hidden: list[dict[str, object]] = field(default_factory=list)

    def render(self, site: FakeSite, blocks: Iterable[Block]) -> str:
        return "\n".join(self._render_block(site, block) for block in blocks)

    def _render_block(self, site: FakeSite, block: Block) -> str:
        markup = block.html.replace("{cls}", site.class_prefix).replace("{build}", str(site.build))
        if not block.revealed_by and not block.late_ms:
            return markup
        slot = str(len(self.late) + len(self.hidden) + 1)
        if block.revealed_by:
            self.hidden.append({"slot": slot, "opened_by": block.revealed_by, "html": markup})
        else:
            self.late.append({"slot": slot, "ms": block.late_ms, "html": markup})
        return f'<div data-slot="{slot}"></div>'


# 누르면 내용이 DOM에 생기는 토글과, 늦게 그려지는 구획. 탭은 한 번에 하나만 열린다.
PAGE_RUNTIME_SCRIPT = """(() => {
  const data = JSON.parse(document.getElementById("page-data").textContent);
  const fill = (name, markup) => {
    document.querySelector(`[data-slot="${name}"]`).innerHTML = markup;
  };
  const opened = new Set();
  const setOpen = (name, isOpen) => {
    if (isOpen) opened.add(name); else opened.delete(name);
    for (const hidden of data.hidden)
      if (hidden.opened_by === name) fill(hidden.slot, isOpen ? hidden.html : "");
    for (const toggle of document.querySelectorAll(`[data-opens="${name}"]`))
      for (const state of ["aria-expanded", "aria-selected"])
        if (toggle.hasAttribute(state)) toggle.setAttribute(state, String(isOpen));
  };
  document.addEventListener("click", (event) => {
    const toggle = event.target.closest("[data-opens]");
    if (!toggle) return;
    const tabs = toggle.closest('[role="tablist"]');
    if (!tabs) { setOpen(toggle.dataset.opens, !opened.has(toggle.dataset.opens)); return; }
    for (const tab of tabs.querySelectorAll("[data-opens]"))
      setOpen(tab.dataset.opens, tab === toggle);
  });
  for (const tab of document.querySelectorAll('[role="tab"][aria-selected="true"][data-opens]'))
    setOpen(tab.dataset.opens, true);
  for (const late of data.late) setTimeout(() => fill(late.slot, late.html), late.ms);
})();"""

# 껍데기 문서가 내용을 데이터로 받아 그린다. 같은 오리진 링크는 새 문서를 열지 않고 옮겨 간다.
CLIENT_RENDER_SCRIPT = """(() => {
  const {contentFrom} = JSON.parse(document.getElementById("page-data").textContent);
  const main = document.querySelector("main");
  const ask = (path) => contentFrom === "get"
    ? fetch(`/api/page?path=${encodeURIComponent(path)}`)
    : fetch("/api/page", {method: "POST", headers: {"Content-Type": "application/json"},
                          body: JSON.stringify({path})});
  const show = async () => {
    main.innerHTML = "<p>불러오는 중입니다…</p>";
    try {
      const response = await ask(location.pathname);
      if (!response.ok) throw new Error(`status ${response.status}`);
      const content = await response.json();
      if (!content.html) {
        document.body.replaceChildren();
        console.error("TypeError: Cannot read properties of undefined (reading 'map')");
        return;
      }
      document.title = content.title;
      main.innerHTML = content.html;
    } catch (error) {
      main.innerHTML = "<p>내용을 불러오지 못했습니다.</p>";
      console.error(String(error));
    }
  };
  document.addEventListener("click", (event) => {
    const link = event.target.closest("a[href]");
    if (!link || link.origin !== location.origin || link.target) return;
    event.preventDefault();
    history.pushState(null, "", link.href);
    show();
  });
  addEventListener("popstate", show);
  show();
})();"""

BLANK_PAGE_SCRIPT = (
    "console.error(\"TypeError: Cannot read properties of undefined (reading 'map')\");"
)


def render_content(site: FakeSite, page: SitePage) -> str:
    """데이터로 내려 주는 본문. 빈 화면인 쪽은 빈 문자열이다."""
    placeholders = Placeholders()
    content = "" if page.is_blank else placeholders.render(site, page.blocks)
    if placeholders.late or placeholders.hidden:
        raise ValueError("Client-rendered content cannot hold late or hidden blocks.")
    return content


def render_document(site: FakeSite, page: SitePage) -> str:
    if page.status >= 400:
        return render_message(page.status, "서버 오류가 발생했습니다.")
    if site.content_from != "html":
        return _render_shell(site)
    if page.is_blank:
        return _document(page.title, f"<script>{BLANK_PAGE_SCRIPT}</script>")

    placeholders = Placeholders()
    body = _layout(site, placeholders, placeholders.render(site, page.blocks))
    return _document(page.title, body + _scripts(site, placeholders))


def render_message(status: int, message: str) -> str:
    """사이트의 내용이 아닌 답(오류, 다른 사이트)."""
    return _document(f"{status}", f"<h1>{status}</h1><p>{html.escape(message)}</p>")


def _render_shell(site: FakeSite) -> str:
    placeholders = Placeholders()
    body = _layout(site, placeholders, "")
    return _document(site.pages[0].title, body + _scripts(site, placeholders))


def _layout(site: FakeSite, placeholders: Placeholders, content: str) -> str:
    header = placeholders.render(site, site.header)
    footer = placeholders.render(site, site.footer)
    return f"<header>\n{header}\n</header>\n<main>{content}</main>\n<footer>\n{footer}\n</footer>\n"


def _scripts(site: FakeSite, placeholders: Placeholders) -> str:
    data = {
        "late": placeholders.late,
        "hidden": placeholders.hidden,
        "contentFrom": site.content_from,
    }
    client_script = "" if site.content_from == "html" else CLIENT_RENDER_SCRIPT
    scripts = [PAGE_RUNTIME_SCRIPT, client_script, site.page_script]
    # 데이터 속의 "</script>"가 스크립트를 끝내지 못하게 "<"를 이스케이프한다.
    page_data = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    return f'<script id="page-data" type="application/json">{page_data}</script>\n' + "\n".join(
        f"<script>{script}</script>" for script in scripts if script
    )


def _document(title: str, body: str) -> str:
    return (
        '<!doctype html>\n<html lang="ko">\n<head>\n<meta charset="utf-8">\n'
        f"<title>{html.escape(title)}</title>\n</head>\n<body>\n{body}\n</body>\n</html>\n"
    )
