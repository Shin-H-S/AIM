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


def test_a_pressed_element_may_be_named_as_seen_after_the_click() -> None:
    """메뉴는 눌러서 연 뒤에도 화면에 있다. 모델은 어느 화면의 참조 번호든 쓸 수 있다."""
    menu = {"can_press": True, "selector": "#menu"}
    sightings = Sightings()
    sightings.add(page(1, "/", "메뉴", element("1-1", "toggle", "메뉴", **menu)))
    sightings.add(
        page(
            2,
            "/",
            "메뉴 요금",
            element("2-1", "toggle", "메뉴", is_open=True, **menu),
            link("2-2", "요금", "/pricing"),
        )
    )

    for ref in ("1-1", "2-1"):
        steps = (OPEN, ("click", ref), ("assert_element_exists", "2-2"))
        opened = build(*steps, sightings=sightings, guard_affected=())
        assert stored(opened)[1] == ("click", "#menu", None)


def test_opening_an_address_and_checking_it_again_is_no_check() -> None:
    opened, address = ("navigate", "/pricing"), ("assert_url", "/pricing")

    assert [problem.kind for problem in problems_of(opened, address)] == [OTHER]
    assert build(opened, address, ("assert_element_exists", "1-2"))
    assert problems_of(("navigate", "/pricing?plan=pro"), address)
    # 로그인하지 않은 사람을 다른 쪽으로 보내는지는 알 만한 것이다.
    assert build(opened, ("assert_url", "/login"))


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
