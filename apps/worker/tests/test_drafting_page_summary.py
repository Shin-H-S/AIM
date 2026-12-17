"""셀렉터 후보, 누를 수 있는지의 판정, 모델에게 보이는 요약. 브라우저 없이 확인한다."""

from typing import Any

import pytest
from aim_worker.scenario_drafting.page_summary import (
    PageElement,
    PageSummary,
    RawElement,
    can_press,
    choose_elements,
    looks_generated,
    selector_candidates,
    summary_for_model,
)

PAGE_URL = "http://site.example/"


def raw(**details: Any) -> RawElement:
    values: dict[str, Any] = {
        "tag": "button",
        "kind": "button",
        "text": "열기",
        "aria_label": None,
        "label": None,
        "test_id": None,
        "id": None,
        "name": None,
        "href": None,
        "landmark": "main",
        "in_form": False,
        "submits": False,
        "disabled": False,
        "opens_elsewhere": False,
        "is_open": False,
    }
    return RawElement.model_validate(values | details)


def link(href: str, text: str = "바로가기", **details: Any) -> RawElement:
    return raw(tag="a", kind="link", href=href, text=text, **details)


def test_candidates_go_from_the_most_stable_to_the_least() -> None:
    element = link("/signup", "시작하기", test_id="cta", id="signup", landmark="nav")

    assert selector_candidates(element) == [
        '[data-testid="cta"]',
        "#signup",
        'a[href="/signup"]',
        'nav a[href="/signup"]',
        'text="시작하기"',
    ]


def test_inputs_are_found_by_name() -> None:
    email = raw(tag="input", kind="input", text="이메일", name="email", in_form=True)
    message = raw(tag="textarea", kind="input", text="내용", name="message", in_form=True)

    assert selector_candidates(email) == ['input[name="email"]']
    assert selector_candidates(message) == ['textarea[name="message"]']


def test_icon_buttons_are_found_by_their_label() -> None:
    icon = raw(text="", aria_label="메뉴 열기")
    search = raw(tag="input", kind="input", text="검색", name="q", aria_label="검색")

    assert selector_candidates(icon) == ['[aria-label="메뉴 열기"]']
    assert selector_candidates(search) == ['input[name="q"]', '[aria-label="검색"]']


@pytest.mark.parametrize(
    "details",
    [
        {"id": "el-48213"},
        {"id": "메뉴"},
        {"id": "a.b"},
        {"id": "2nd"},
        {"test_id": 'quote"d'},
        {"aria_label": 'quote"d'},
        {"name": "ignored-for-buttons"},
    ],
)
def test_unstable_or_unquotable_marks_are_not_used(details: dict[str, str]) -> None:
    assert selector_candidates(raw(**details)) == ['text="열기"']


@pytest.mark.parametrize("text", ["", '"따옴표"', "역\\슬래시", "두\n줄", "가" * 61])
def test_text_that_cannot_be_quoted_is_not_used(text: str) -> None:
    assert selector_candidates(raw(text=text)) == []


def test_the_longest_usable_text_is_sixty_letters() -> None:
    assert selector_candidates(raw(text="가" * 60)) == [f'text="{"가" * 60}"']


@pytest.mark.parametrize(
    "element_id",
    [":r1:", "radix-12", "ember1234", "input-48213", "a8f3c2d1", "el-48213", "Button_root__3xK2p"],
)
def test_generated_ids_are_recognised(element_id: str) -> None:
    assert looks_generated(element_id) is True


@pytest.mark.parametrize(
    "element_id", ["login", "main-nav", "section-2", "plan-pro", "tab-1", "i18n-menu"]
)
def test_written_ids_are_not(element_id: str) -> None:
    assert looks_generated(element_id) is False


@pytest.mark.parametrize(
    "element",
    [
        link("/pricing"),
        link("http://site.example/pricing"),
        link("#faq"),
        raw(),
        raw(kind="tab", text="요약"),
        raw(tag="summary", kind="toggle", text="배송 안내"),
    ],
)
def test_elements_that_only_change_the_view_can_be_pressed(element: RawElement) -> None:
    assert can_press(element, page_url=PAGE_URL) is True


@pytest.mark.parametrize(
    "element",
    [
        link("https://partner.example/"),
        link("http://site.example:8080/"),
        link("mailto:help@site.example"),
        link("javascript:void(0)"),
        link("/guide.pdf", opens_elsewhere=True),
        link("/pricing", in_form=True),
        raw(in_form=True),
        raw(submits=True),
        raw(tag="input", kind="input", text="이메일"),
        raw(disabled=True),
        raw(tag="h1", kind="heading", text="요금제"),
        raw(text="계정 삭제"),
        raw(text="×", label="계정 삭제"),
        link("/logout", "나가기"),
        link("/#/logout", "나가기"),
    ],
)
def test_other_elements_cannot(element: RawElement) -> None:
    assert can_press(element, page_url=PAGE_URL) is False


def test_the_body_gets_what_the_edges_do_not_use() -> None:
    header = [link(f"/h{n}", landmark="header") for n in range(20)]
    nav = [link(f"/n{n}", landmark="nav") for n in range(5)]
    body = [raw(text=f"버튼 {n}") for n in range(30)]
    footer = [link(f"/f{n}", landmark="footer") for n in range(20)]
    headings = [raw(tag="h2", kind="heading", text=f"제목 {n}") for n in range(20)]

    everything = [*header, *nav, *body, *footer, *headings]
    chosen = choose_elements(everything)

    # 머리말·내비 15, 바닥글 5, 본문 20. 제목은 따로 15개까지다. 순서는 문서의 순서 그대로다.
    assert chosen == [*range(15), *range(25, 45), *range(55, 60), *range(75, 90)]


def test_a_small_page_is_shown_whole() -> None:
    everything = [link("/", landmark="header"), raw(), raw(kind="heading", tag="h1", landmark=None)]

    assert choose_elements(everything) == [0, 1, 2]


def element(number: int, **details: Any) -> PageElement:
    values: dict[str, Any] = {
        "ref": f"3-{number}",
        "kind": "button",
        "text": "열기",
        "can_press": True,
        "selector": f"#button-{number}",
        "path": None,
    }
    return PageElement.model_validate(values | details)


def summary(*elements: PageElement, **details: Any) -> PageSummary:
    values: dict[str, Any] = {
        "observation": 3,
        "path": "/pricing",
        "title": "요금제",
        "body_text": "요금제\n29,000원",
        "elements": elements,
        "omitted": 0,
        "guard_affected": False,
    }
    return PageSummary.model_validate(values | details)


def test_the_model_sees_references_and_never_selectors() -> None:
    page = summary(
        element(1, kind="heading", text="요금제", can_press=False, selector="#plans-title"),
        element(2, kind="link", text="문서", path="/docs", selector='a[href="/docs"]'),
        element(
            3, kind="link", text="문서", path="/docs", ref=None, can_press=False, selector=None
        ),
    )

    shown = summary_for_model(page)

    assert shown == {
        "path": "/pricing",
        "title": "요금제",
        "headings": [{"ref": "3-1", "text": "요금제"}],
        "elements": [
            {"ref": "3-2", "kind": "link", "text": "문서", "path": "/docs", "can_press": True},
            {"ref": None, "kind": "link", "text": "문서", "path": "/docs", "can_press": False},
        ],
        "text": "요금제\n29,000원",
    }


def test_a_separate_name_is_shown_next_to_the_text() -> None:
    page = summary(element(1, kind="link", text="나가기", label="로그아웃", path="/session/end"))

    assert summary_for_model(page)["elements"] == [
        {
            "ref": "3-1",
            "kind": "link",
            "text": "나가기",
            "label": "로그아웃",
            "path": "/session/end",
            "can_press": True,
        }
    ]


def test_what_is_only_found_by_its_words_says_so() -> None:
    """글을 새로 쓰면 못 찾는다. 소개 문구에 쓰면 거짓 경보가 된다."""
    page = summary(
        element(1, kind="heading", text="봄맞이 행사", selector='text="봄맞이 행사"'),
        element(2, selector='text="열기"'),
        element(3),
    )

    shown: Any = summary_for_model(page)

    assert shown["headings"] == [{"ref": "3-1", "text": "봄맞이 행사", "by_text": True}]
    assert [item.get("by_text") for item in shown["elements"]] == [True, None]


def test_what_was_opened_by_a_click_says_so() -> None:
    page = summary(
        element(1, kind="tab", text="사용법", is_open=True),
        element(2, kind="tab", text="소개"),
        after_click=element(5, kind="tab", text="사용법" * 30),
    )

    shown: Any = summary_for_model(page)

    assert shown["after_click"] == {"ref": "3-5", "text": ("사용법" * 30)[:60]}
    assert [item.get("is_open") for item in shown["elements"]] == [True, None]


def test_long_pages_are_cut_and_say_so() -> None:
    page = summary(
        element(1, kind="heading", text="제" * 100),
        element(2, text="글" * 100),
        body_text="본" * 2_000,
        omitted=7,
        guard_affected=True,
    )

    shown = summary_for_model(page)

    assert shown["headings"] == [{"ref": "3-1", "text": "제" * 80}]
    assert shown["elements"] == [
        {"ref": "3-2", "kind": "button", "text": "글" * 60, "can_press": True}
    ]
    assert shown["text"] == "본" * 1_200
    assert shown["text_is_cut"] is True
    assert shown["omitted_elements"] == 7
    assert shown["guard_affected"] is True


def test_secrets_on_the_page_are_masked() -> None:
    page = summary(
        element(1, kind="link", text="token=abc", path="/me?token=abc"),
        title="password=abc",
        path="/reset?token=abc",
        body_text="api_key=abc",
    )

    shown = summary_for_model(page)

    assert "abc" not in str(shown)
    assert str(shown).count("[masked]") == 5


def test_elements_found_unsafe_can_no_longer_be_pressed() -> None:
    page = summary(element(1), element(2))

    shown: Any = summary_for_model(page, unsafe={"#button-2"})

    assert [item["can_press"] for item in shown["elements"]] == [True, False]
