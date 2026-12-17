"""본 것에만 기댄 초안이 저장 형식으로 바뀌고, 나머지는 이유와 함께 거절되는지."""

from collections.abc import Collection
from typing import Any

import pytest
from aim_api.schemas import scenario as schema
from aim_worker.scenario_drafting.draft_rules import (
    DraftRejectedError,
    DraftStep,
    ScenarioDraft,
    Sightings,
    build_scenario,
)
from aim_worker.scenario_drafting.forbidden import Refusal, RefusalKind
from aim_worker.scenario_drafting.page_summary import PageElement, PageSummary

SERVICE = "http://site.example/app"
FORBIDDEN, OTHER = RefusalKind.FORBIDDEN, RefusalKind.OTHER

Step = tuple[str, str]


def element(ref: str | None, kind: str, text: str, **details: Any) -> PageElement:
    values: dict[str, Any] = {"can_press": False, "selector": None, "path": None}
    return PageElement.model_validate({"ref": ref, "kind": kind, "text": text} | values | details)


def link(ref: str | None, text: str, path: str, **details: Any) -> PageElement:
    shown = {"can_press": True, "selector": f'a[href="{path}"]'} if ref else {}
    return element(ref, "link", text, path=path, **(shown | details))


def page(observation: int, path: str, body_text: str, *elements: PageElement) -> PageSummary:
    return PageSummary(
        observation=observation,
        path=path,
        title="쪽",
        body_text=body_text,
        elements=elements,
        omitted=0,
        guard_affected=False,
    )


def seen_so_far() -> Sightings:
    sightings = Sightings()
    sightings.add(
        page(
            1,
            "/",
            "언제나 켜져 있는 모니터링\n요금 보기",
            element("1-1", "heading", "언제나 켜져 있는 모니터링", selector="#hero"),
            link("1-2", "요금 보기", "/pricing"),
            element("1-3", "button", "계정 삭제", selector="#delete-account"),
            link("1-4", "로그아웃", "/session/end", can_press=False),
        )
    )
    sightings.add(
        page(2, "/orders", "주문 목록", element("2-1", "heading", "주문 목록", selector="#orders"))
    )
    return sightings


def build(
    *steps: Step,
    sightings: Sightings | None = None,
    guard_affected: Collection[int] = (2,),
    **details: Any,
) -> schema.TestScenarioCreate:
    draft = ScenarioDraft.model_validate(
        {
            "name": "첫 화면",
            "reason": "소개가 보여야 한다",
            "steps": [{"action": action, "value": value} for action, value in steps],
        }
        | details
    )
    return build_scenario(
        draft,
        service_url=SERVICE,
        sightings=sightings or seen_so_far(),
        guard_affected=guard_affected,
    )


def problems_of(*steps: Step, **details: Any) -> list[Refusal]:
    with pytest.raises(DraftRejectedError) as rejected:
        build(*steps, **details)
    return rejected.value.problems


def stored(scenario: schema.TestScenarioCreate) -> list[tuple[str, str | None, str | None]]:
    return [(step.action.value, step.target, step.value) for step in scenario.steps]


OPEN = ("navigate", "/")
HERO = ("assert_element_exists", "1-1")


def test_references_become_selectors_and_paths_become_addresses() -> None:
    assert stored(build(OPEN, HERO)) == [
        ("navigate", "http://site.example/", None),
        ("assert_element_exists", "#hero", None),
    ]


def test_a_click_and_where_it_leads() -> None:
    assert stored(build(OPEN, ("click", "1-2"), ("assert_url", "/pricing"))) == [
        ("navigate", "http://site.example/", None),
        ("click", 'a[href="/pricing"]', None),
        ("assert_url", None, "/pricing"),
    ]


def test_a_forbidden_element_may_still_be_expected() -> None:
    assert stored(build(OPEN, ("assert_element_exists", "1-3")))[1:] == [
        ("assert_element_exists", "#delete-account", None)
    ]


def test_text_is_kept_as_it_was_on_the_screen() -> None:
    assert stored(build(OPEN, ("assert_text_exists", " 모니터링\n요금 ")))[1:] == [
        ("assert_text_exists", None, "모니터링\n요금")
    ]


def test_waits_and_screenshots() -> None:
    scenario = build(OPEN, ("wait", "1500"), HERO, ("take_screenshot", ""))

    assert [step.timeout_ms for step in scenario.steps] == [None, 1500, None, None]
    assert scenario.steps[-1].action == "take_screenshot"


@pytest.mark.parametrize(
    "steps",
    [
        (),
        (HERO,),
        (OPEN, ("click", "1-2")),
        (OPEN, *[HERO] * 8),
        (OPEN, ("assert_element_exists", "9-9")),
        (OPEN, ("assert_element_exists", "2-1")),
        (OPEN, ("assert_text_exists", "없는 문구")),
        (OPEN, ("assert_text_exists", "주문 목록")),
        (OPEN, ("assert_text_exists", " \n ")),
        (OPEN, HERO, ("assert_url", "/")),
        (OPEN, HERO, ("assert_url", "/app")),
        (OPEN, HERO, ("assert_url", "pricing")),
        (OPEN, HERO, ("assert_url", "http://site.example/pricing")),
        (OPEN, HERO, ("wait", "3001")),
        (OPEN, HERO, ("wait", "0")),
        (OPEN, HERO, ("wait", "abc")),
        (OPEN, HERO, ("click", "9-9")),
    ],
)
def test_mistakes_are_refused(steps: tuple[Step, ...]) -> None:
    assert {problem.kind for problem in problems_of(*steps)} == {OTHER}


@pytest.mark.parametrize("name", ["", "   ", "가" * 121])
def test_names_must_fit(name: str) -> None:
    assert [problem.kind for problem in problems_of(OPEN, HERO, name=name)] == [OTHER]


@pytest.mark.parametrize(
    "step",
    [
        ("click", "1-1"),
        ("click", "1-3"),
        ("click", "1-4"),
        ("navigate", "/logout"),
        ("navigate", "/session/end"),
        ("navigate", "/session/end/?x=1"),
        ("navigate", "/session/x/../%65nd"),
        ("navigate", "//evil.example/x"),
        ("navigate", "/\\evil.example"),
        ("navigate", "https://site.example/"),
    ],
)
def test_attempts_at_what_is_forbidden_are_told_apart(step: Step) -> None:
    assert [problem.kind for problem in problems_of(OPEN, step, HERO)] == [FORBIDDEN]


def test_elements_found_unsafe_cannot_be_pressed_again() -> None:
    sightings = seen_so_far()
    sightings.mark_unsafe('a[href="/pricing"]')

    assert [
        item.kind for item in problems_of(OPEN, ("click", "1-2"), HERO, sightings=sightings)
    ] == [OTHER]
    assert build(OPEN, ("assert_element_exists", "1-2"), sightings=sightings)
    assert sightings.unsafe == {'a[href="/pricing"]'}


def seen_with_tabs() -> Sightings:
    """탭을 누르면 주소는 그대로이고 안내가 바뀐다. 안내의 제목은 같은 자리에서 글만 바뀐다."""

    def tabs(observation: int) -> list[PageElement]:
        names = {"#intro-tab": "소개", "#usage-tab": "사용법"}
        return [
            element(f"{observation}-{number}", "tab", name, can_press=True, selector=selector)
            for number, (selector, name) in enumerate(names.items(), start=1)
        ]

    sightings = Sightings()
    intro = element("1-3", "heading", "주소를 넣으세요", selector="#panel-title")
    sightings.add(page(1, "/guide/start", "소개 사용법\n주소를 넣으세요", *tabs(1), intro))
    usage = element("2-3", "heading", "결과를 읽으세요", selector="#panel-title")
    sample = link("2-4", "견본 보기", "/sample")
    sightings.add(
        page(2, "/guide/start", "소개 사용법\n결과를 읽으세요 견본 보기", *tabs(2), usage, sample)
    )
    return sightings


OPEN_GUIDE = ("navigate", "/guide/start")
PRESS_USAGE = ("click", "1-2")


@pytest.mark.parametrize(
    "steps",
    [
        (("assert_element_exists", "2-4"),),
        (("assert_text_exists", "결과를 읽으세요"),),
        (("assert_element_exists", "2-2"), ("wait", "100"), ("assert_element_exists", "2-4")),
        (("click", "2-4"), ("assert_url", "/sample")),
    ],
)
def test_a_click_needs_one_check_that_fails_without_it(steps: tuple[Step, ...]) -> None:
    assert build(OPEN_GUIDE, PRESS_USAGE, *steps, sightings=seen_with_tabs(), guard_affected=())


@pytest.mark.parametrize(
    "steps",
    [
        (("assert_element_exists", "1-3"),),
        (("assert_element_exists", "2-2"),),
        # 글은 바뀌었지만 같은 셀렉터라, 눌러도 아무 일이 없는 고장에서도 통과한다.
        (("assert_element_exists", "2-3"),),
        (("assert_text_exists", "사용법"),),
        (("assert_url", "/guide"),),
        (("take_screenshot", ""),),
        (OPEN_GUIDE, ("assert_element_exists", "2-4")),
        (("click", "2-4"),),
    ],
)
def test_checking_what_was_there_before_a_click_is_refused(steps: tuple[Step, ...]) -> None:
    shown_first = ("assert_element_exists", "1-3")

    problems = problems_of(
        OPEN_GUIDE,
        shown_first,
        PRESS_USAGE,
        *steps,
        sightings=seen_with_tabs(),
        guard_affected=(),
    )

    assert [problem.kind for problem in problems] == [OTHER]
    assert "click" in problems[0].reason


def test_opening_an_address_and_checking_it_again_is_no_check() -> None:
    opened, address = ("navigate", "/pricing"), ("assert_url", "/pricing")

    assert [problem.kind for problem in problems_of(opened, address)] == [OTHER]
    assert build(opened, address, ("assert_element_exists", "1-2"))


def test_the_guard_rule_depends_on_what_the_caller_says() -> None:
    scenario = build(
        OPEN,
        ("assert_element_exists", "2-1"),
        ("assert_text_exists", "주문 목록"),
        guard_affected=(),
    )

    assert len(scenario.steps) == 3


def test_values_that_cannot_be_stored_are_refused() -> None:
    sightings = Sightings()
    sightings.add(page(1, "/", "가" * 10_001))

    problems = problems_of(OPEN, ("assert_text_exists", "가" * 10_001), sightings=sightings)

    assert [problem.kind for problem in problems] == [OTHER]


def test_every_problem_is_reported_at_once() -> None:
    problems = problems_of(OPEN, ("click", "1-3"), ("assert_text_exists", "없는 문구"))

    assert [problem.kind for problem in problems] == [FORBIDDEN, OTHER]
    assert [problem.reason[:2] for problem in problems] == ["2번", "3번"]
    assert DraftRejectedError(problems).kind == FORBIDDEN
    assert DraftRejectedError(problems[1:]).kind == OTHER


def test_reason_becomes_the_description() -> None:
    scenario = build(OPEN, HERO, reason="이" * 1_200)

    assert scenario.description == "이" * 1_000
    assert scenario.is_active is True
    assert build(OPEN, HERO, reason=" ").description is None


def test_a_place_that_also_has_a_harmless_name_can_be_opened() -> None:
    """ "구독하기"와 "요금제"가 같은 쪽으로 가는 사이트가 흔하다."""
    sightings = Sightings()
    subscribe, home = link("1-1", "구독하기", "/pricing"), link("1-2", "구독하기", "/")
    sightings.add(page(1, "/", "", subscribe, home))

    assert sightings.path_refusal("/") is None
    assert sightings.path_refusal("/pricing") is not None

    sightings.add(page(2, "/docs", "", link(None, "요금제", "/pricing/")))

    assert sightings.path_refusal("/pricing") is None


def test_a_query_can_turn_a_harmless_place_into_a_forbidden_one() -> None:
    sightings = Sightings()
    cart = link("1-1", "장바구니", "/cart")
    delete = link("1-2", "삭제", "/cart?act=del&id=3", can_press=False)
    sightings.add(page(1, "/", "", cart, delete))

    assert sightings.path_refusal("/cart") is None
    assert sightings.path_refusal("/cart?page=2") is None
    refusal = sightings.path_refusal("/cart/?id=3&act=del")
    assert refusal is not None
    assert refusal.kind == FORBIDDEN


def test_a_name_that_is_not_on_the_screen_counts_too() -> None:
    sightings = Sightings()
    sightings.add(page(1, "/", "", link("1-1", "나가기", "/session/end", label="로그아웃")))

    refusal = sightings.path_refusal("/session/end")

    assert refusal is not None
    assert refusal.kind == FORBIDDEN


def test_references_remember_where_they_were_seen() -> None:
    sightings = seen_so_far()
    seen = sightings.element("2-1")

    assert seen is not None
    assert seen.selector == "#orders"
    assert sightings.element("9-9") is None
    assert sightings.observation_of("2-1") == 2
    assert [page.observation for page in sightings.pages] == [1, 2]


def test_steps_are_limited_to_what_can_be_checked_safely() -> None:
    with pytest.raises(ValueError, match="action"):
        DraftStep.model_validate({"action": "fill", "value": "user@site.example"})
