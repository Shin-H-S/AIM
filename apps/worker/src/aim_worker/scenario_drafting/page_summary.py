"""쪽에서 본 것을 정리한다.

셀렉터는 코드가 고르고 모델에게는 참조 번호만 보인다. 모델이 셀렉터를 지어내지 못하게 하려는
것이다. 쪽의 글은 사이트가 쓴 것이므로 길이를 자르고 비밀값을 가려서 싣는다.
"""

import re
from collections.abc import Collection, Sequence
from typing import Literal
from urllib.parse import SplitResult, urljoin, urlsplit

from pydantic import BaseModel

from aim_worker.playwright_runner import mask_secret_values
from aim_worker.scenario_drafting.forbidden import is_forbidden

MAX_BODY_CHARS = 1_200
MAX_HEADINGS = 15
MAX_HEADING_CHARS = 80
MAX_ELEMENTS = 40
MAX_ELEMENT_CHARS = 60
# 머리말과 바닥글이 긴 사이트에서 본문의 요소가 밀려나지 않게 한다.
MAX_HEADER_ELEMENTS = 15
MAX_FOOTER_ELEMENTS = 5

DEFAULT_PORTS = {"http": 80, "https": 443}
BY_TEXT = "text="
PLAIN_ID = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")
# 셀렉터의 큰따옴표 안에 그대로 넣을 수 있는 글.
QUOTABLE = re.compile(r'[^"\\\x00-\x1f]+')
# 화면 라이브러리가 붙이는 id. 다시 빌드하거나 화면이 바뀌면 번호가 달라진다.
LIBRARY_ID = re.compile(r"(?:radix|headlessui|react|mui|mantine|chakra|ember|mat|cdk|rc)\W?.*\d")
LETTER_DIGIT_SWITCH = re.compile(r"(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[A-Za-z])")


class RawElement(BaseModel):
    """쪽 안의 스크립트가 돌려준 요소. 사이트가 손댈 수 있는 값이라 검증해서 받는다."""

    tag: str
    kind: Literal["heading", "link", "button", "input", "tab", "toggle"]
    text: str
    aria_label: str | None
    label: str | None  # 화면의 글 말고 붙은 이름 전부(aria-label, title, 그림의 설명)
    test_id: str | None
    id: str | None
    name: str | None
    href: str | None
    landmark: Literal["main", "header", "footer", "nav"] | None
    in_form: bool
    submits: bool
    disabled: bool
    opens_elsewhere: bool  # 새 창이나 내려받기
    is_open: bool  # 이미 골라진 탭이나 펼쳐진 메뉴


class PageElement(BaseModel, frozen=True):
    ref: str | None  # 이 요소만 가리키는 셀렉터가 없으면 None
    kind: str
    text: str
    label: str | None = None  # 화면의 글 말고 따로 붙은 이름
    can_press: bool
    selector: str | None
    path: str | None  # 같은 오리진 링크가 가는 곳. 쿼리는 남기고 # 뒤는 뺀다
    is_open: bool = False

    @property
    def is_found_by_text(self) -> bool:
        """글로만 찾을 수 있는 요소인가. 글을 새로 쓰면 요소가 그대로 있어도 못 찾는다."""
        return self.selector is not None and self.selector.startswith(BY_TEXT)

    @property
    def full_name(self) -> str:
        """금지 판정에 쓴다. 글은 "나가기"인데 따로 붙은 이름이 "로그아웃"일 수 있다."""
        return f"{self.text} {self.label or ''}"


class PageSummary(BaseModel, frozen=True):
    observation: int
    path: str
    title: str
    body_text: str  # 자르지 않은 원문
    elements: tuple[PageElement, ...]
    omitted: int
    guard_affected: bool
    after_click: PageElement | None = None  # 주소가 아니라 이것을 눌러서 나온 화면이면


def looks_generated(element_id: str) -> bool:
    has_long_number = re.search(r"\d{3}", element_id) is not None
    is_from_library = ":" in element_id or LIBRARY_ID.match(element_id) is not None
    is_jumbled = any(
        len(LETTER_DIGIT_SWITCH.findall(part)) >= 3 for part in re.split(r"[-_]", element_id)
    )
    return has_long_number or is_from_library or is_jumbled


def selector_candidates(element: RawElement) -> list[str]:
    """이 요소를 가리킬 만한 셀렉터. 오래 갈 만한 것부터다. 하나만 맞는지는 쪽에서 확인한다."""
    candidates = []
    if element.test_id and QUOTABLE.fullmatch(element.test_id):
        candidates.append(f'[data-testid="{element.test_id}"]')
    if element.id and PLAIN_ID.fullmatch(element.id) and not looks_generated(element.id):
        candidates.append(f"#{element.id}")
    if element.kind == "input" and element.name and QUOTABLE.fullmatch(element.name):
        candidates.append(f'{element.tag}[name="{element.name}"]')
    if element.href and QUOTABLE.fullmatch(element.href):
        by_address = f'a[href="{element.href}"]'
        candidates.append(by_address)
        if element.landmark:
            candidates.append(f"{element.landmark} {by_address}")
    # 입력의 글은 이름표의 것이라 글로 찾으면 이름표가 나온다.
    is_short = len(element.text) <= MAX_ELEMENT_CHARS
    if element.kind != "input" and is_short and QUOTABLE.fullmatch(element.text):
        candidates.append(f'{BY_TEXT}"{element.text}"')
    if element.aria_label and QUOTABLE.fullmatch(element.aria_label):
        candidates.append(f'[aria-label="{element.aria_label}"]')
    return candidates


def can_press(element: RawElement, *, page_url: str) -> bool:
    """눌러도 화면만 바뀔 만한 요소인가. 같은 사이트의 링크, 폼 밖의 버튼, 탭, 토글만 누른다."""
    if element.kind in {"heading", "input"} or element.disabled:
        return False
    if element.in_form or element.submits or element.opens_elsewhere:
        return False
    if is_forbidden(name=element.text) or is_forbidden(name=element.label or ""):
        return False
    if element.href is None:
        return True
    address = _in_same_origin(element.href, page_url=page_url)
    if address is None:
        return False
    # "#/logout"처럼 # 뒤로 화면을 고르는 사이트도 있다.
    return not is_forbidden(path=f"{address.path}?{address.query}#{address.fragment}")


def path_of(element: RawElement, *, page_url: str) -> str | None:
    """링크가 여는 주소. 쪽 안에 머무는 링크("#…")는 눌러야 화면이 바뀌므로 단추처럼 주소가 없다."""
    if not element.href or element.href.startswith("#"):
        return None
    return path_in_site(element.href, page_url=page_url)


def path_in_site(address: str, *, page_url: str) -> str | None:
    """같은 오리진의 주소면 경로와 쿼리, 아니면 None."""
    parts = _in_same_origin(address, page_url=page_url)
    if parts is None:
        return None
    path = parts.path or "/"
    return f"{path}?{parts.query}" if parts.query else path


def _in_same_origin(address: str, *, page_url: str) -> SplitResult | None:
    try:
        target, page = urlsplit(urljoin(page_url, address)), urlsplit(page_url)
        is_same_origin = _origin(target) == _origin(page)
    except ValueError:
        return None
    return target if is_same_origin else None


def _origin(address: SplitResult) -> tuple[str, str | None, int | None]:
    return address.scheme, address.hostname, address.port or DEFAULT_PORTS.get(address.scheme)


def choose_elements(elements: Sequence[RawElement]) -> list[int]:
    """요약에 실을 요소의 자리. 문서의 순서 그대로다."""
    headings, header, body, footer = [], [], [], []
    for position, element in enumerate(elements):
        if element.kind == "heading":
            headings.append(position)
        elif element.landmark in {"header", "nav"}:
            header.append(position)
        elif element.landmark == "footer":
            footer.append(position)
        else:
            body.append(position)
    edges = header[:MAX_HEADER_ELEMENTS] + footer[:MAX_FOOTER_ELEMENTS]
    return sorted(headings[:MAX_HEADINGS] + edges + body[: MAX_ELEMENTS - len(edges)])


def way_to(summary: PageSummary) -> dict[str, object]:
    """이 화면에 이르는 길. 주소만 열어서는 나오지 않는 화면이면 누른 요소도 적는다."""
    way: dict[str, object] = {"path": mask_secret_values(summary.path)}
    if (clicked := summary.after_click) is not None:
        way["after_click"] = {"ref": clicked.ref, "text": shown_text(clicked.text)}
    return way


def summary_for_model(summary: PageSummary, *, unsafe: Collection[str] = ()) -> dict[str, object]:
    """모델에게 보일 모양. unsafe는 눌러 보니 안전하지 않았던 셀렉터들이다."""
    headings: list[dict[str, object]] = []
    elements: list[dict[str, object]] = []
    for element in summary.elements:
        by_text: dict[str, object] = {"by_text": True} if element.is_found_by_text else {}
        if element.kind == "heading":
            text = shown_text(element.text, MAX_HEADING_CHARS)
            headings.append({"ref": element.ref, "text": text} | by_text)
            continue
        shown: dict[str, object] = {
            "ref": element.ref,
            "kind": element.kind,
            "text": shown_text(element.text),
            "can_press": element.can_press and element.selector not in unsafe,
        }
        if element.label is not None:
            shown["label"] = shown_text(element.label)
        if element.path is not None:
            shown["path"] = mask_secret_values(element.path)
        if element.is_open:
            shown["is_open"] = True
        elements.append(shown | by_text)

    page = way_to(summary) | {
        "title": shown_text(summary.title, MAX_HEADING_CHARS),
        "headings": headings,
        "elements": elements,
        "text": shown_text(summary.body_text, MAX_BODY_CHARS),
    }
    if len(summary.body_text) > MAX_BODY_CHARS:
        page["text_is_cut"] = True
    if summary.omitted:
        page["omitted_elements"] = summary.omitted
    if summary.guard_affected:
        page["guard_affected"] = True
    return page


def shown_text(text: str, limit: int = MAX_ELEMENT_CHARS) -> str:
    # 먼저 가리고 자른다. 거꾸로 하면 잘린 비밀값의 앞부분이 남을 수 있다.
    return mask_secret_values(text)[:limit]
