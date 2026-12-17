"""마치기 전에 한 번 알려 주는 것: 보았지만 어느 제안도 확인하지 않은 요소와 누르지 않은 메뉴."""

from collections.abc import Collection, Sequence
from typing import Any

from aim_worker.scenario_drafting.draft_rules import ScenarioDraft, Sightings
from aim_worker.scenario_drafting.page_summary import PageElement, PageSummary
from aim_worker.scenario_drafting.toolbox import ToolCall
from aim_worker.scenario_drafting.unchecked import MAX_PER_SCREEN, what_is_left
from drafting_fakes import button, heading, link, propose, toggle


def screen(number: int, path: str, *elements: PageElement, **details: Any) -> PageSummary:
    numbered = (
        element.model_copy(update={"ref": f"{number}-{order}"})
        for order, element in enumerate(elements, start=1)
    )
    values: dict[str, Any] = {
        "observation": number,
        "path": path,
        "title": "쪽",
        "body_text": "",
        "elements": tuple(numbered),
        "omitted": 0,
        "guard_affected": False,
    }
    return PageSummary.model_validate(values | details)


def left(
    *screens: PageSummary,
    passed: Sequence[ToolCall] = (),
    pressed: Collection[str] = (),
    unsafe: Collection[str] = (),
    guard_affected: Collection[int] = (),
) -> list[dict[str, object]]:
    sightings = Sightings()
    for seen in screens:
        sightings.add(seen)
    for selector in unsafe:
        sightings.mark_unsafe(selector)
    return what_is_left(
        sightings,
        passed=[ScenarioDraft.model_validate(draft.arguments) for draft in passed],
        pressed=pressed,
        guard_affected=guard_affected,
    )


HOME = screen(
    1,
    "/",
    heading("언제나 켜져 있는 모니터링", "#hero"),
    link("요금제", "/pricing"),
    toggle("메뉴", "#menu"),
    button("시작하기", "#start"),
)


def test_what_no_passing_draft_checks_is_left() -> None:
    draft = propose("첫 화면", ("navigate", "/"), ("assert_element_exists", "1-1"))

    assert left(HOME, passed=[draft]) == [
        {
            "path": "/",
            "not_checked": {"1-4": "시작하기", "1-2": "요금제"},
            "not_pressed": {"1-3": "메뉴"},
        }
    ]


def test_pressing_in_a_draft_or_reading_the_text_is_a_check_too() -> None:
    draft = propose(
        "첫 화면",
        ("navigate", "/"),
        ("assert_text_exists", "켜져 있는"),
        ("click", "1-2"),
        ("assert_url", "/pricing"),
        ("click", "1-3"),
        ("assert_element_exists", " 1-4 "),
    )

    assert left(HOME, passed=[draft], pressed=["1-3"]) == []


def test_a_menu_that_was_only_looked_at_is_still_offered() -> None:
    """있는지 확인했다고 해서 그 뒤에 무엇이 있는지 본 것은 아니다."""
    draft = propose(
        "첫 화면",
        ("navigate", "/"),
        *(("assert_element_exists", f"1-{order}") for order in range(1, 5)),
    )

    assert left(HOME, passed=[draft]) == [{"path": "/", "not_pressed": {"1-3": "메뉴"}}]


def test_what_can_only_be_found_by_its_text_is_listed_apart() -> None:
    """소개 문구를 피하는 모델이, 글을 새로 써도 찾을 수 있는 제목까지 피하지 않게 한다."""
    home = screen(1, "/", heading("모니터링", "#hero"), heading("하는 일", 'text="하는 일"'))

    assert left(home) == [
        {
            "path": "/",
            "not_checked": {"1-1": "모니터링"},
            "not_checked_by_text": {"1-2": "하는 일"},
        }
    ]


def test_what_repeats_on_every_page_is_told_once() -> None:
    logo, support = link("에임", "/"), link("고객센터", "/support")
    home = screen(1, "/", logo, support, heading("홈", "#title"))
    pricing = screen(2, "/pricing", logo, support, heading("요금제", "#title"))
    draft = propose("로고", ("navigate", "/pricing"), ("assert_element_exists", "2-1"))

    assert left(home, pricing, passed=[draft]) == [
        {"path": "/", "not_checked": {"1-3": "홈", "1-2": "고객센터"}},
        # 셀렉터가 같아도 글이 다르면 다른 것이다.
        {"path": "/pricing", "not_checked": {"2-3": "요금제"}},
    ]


def test_only_closed_menus_that_nobody_pressed_are_offered() -> None:
    home = screen(
        1,
        "/",
        toggle("메뉴", "#menu"),
        toggle("소개", "#about", is_open=True),
        toggle("설정", "#settings"),
        toggle("알림 받기", "#notify"),
        button("보기 바꾸기", "#view"),
    )

    assert left(home, pressed=["1-1"], unsafe=["#notify"]) == [
        {
            "path": "/",
            "not_checked": {
                "1-1": "메뉴",
                "1-2": "소개",
                "1-4": "알림 받기",
                "1-5": "보기 바꾸기",
            },
            "not_pressed": {"1-3": "설정"},
        }
    ]


def test_a_screen_behind_a_click_says_how_it_was_opened() -> None:
    menu = toggle("메뉴", "#menu").model_copy(update={"ref": "1-3"})
    opened = screen(
        2, "/", toggle("메뉴", "#menu", is_open=True), link("문서", "/docs"), after_click=menu
    )
    everything_at_home = propose(
        "첫 화면",
        ("navigate", "/"),
        *(("assert_element_exists", f"1-{order}") for order in range(1, 5)),
    )

    assert left(HOME, opened, passed=[everything_at_home], pressed=["1-3"]) == [
        {
            "path": "/",
            "after_click": {"ref": "1-3", "text": "메뉴"},
            "not_checked": {"2-2": "문서"},
        }
    ]


def test_what_a_draft_could_not_use_is_not_offered() -> None:
    nameless = heading("가리킬 수 없는 제목", "#x")
    orders = screen(2, "/orders", heading("주문 목록", "#orders"))
    home = screen(1, "/", nameless)
    unreachable = home.model_copy(update={"elements": (nameless,)})

    assert left(unreachable, orders, guard_affected=[2]) == []


def test_long_pages_are_cut_after_the_headings_and_controls() -> None:
    links = [link(f"링크 {number}", f"/{number}") for number in range(MAX_PER_SCREEN)]
    home = screen(1, "/", *links, heading("제목", "#title"), button("token=abc" + "글" * 90, "#b"))

    (shown,) = left(home)
    names: Any = shown["not_checked"]

    assert len(names) == MAX_PER_SCREEN
    assert list(names)[:3] == [f"1-{MAX_PER_SCREEN + 1}", f"1-{MAX_PER_SCREEN + 2}", "1-1"]
    cut = names[f"1-{MAX_PER_SCREEN + 2}"]
    assert "abc" not in cut
    assert len(cut) <= 60
