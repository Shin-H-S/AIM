"""도구 넷 말고는 할 수 있는 일이 없고, 상한과 거절이 코드로 지켜지는지."""

from typing import Any

import pytest
from aim_worker.scenario_drafting.forbidden import RefusalKind
from aim_worker.scenario_drafting.screen_watch import PageFailure
from aim_worker.scenario_drafting.toolbox import (
    BrowserToolbox,
    SessionDiagnostics,
    SessionLimits,
    ToolCall,
    ToolResult,
)
from aim_worker.scenario_drafting.verification import FailedStep, Verification
from drafting_fakes import (
    SERVICE,
    FakeExplorer,
    FakeVerifier,
    Screen,
    button,
    click,
    finish,
    heading,
    link,
    open_page,
    propose,
    toggle,
)
from pydantic import ValidationError

FORBIDDEN, OTHER = RefusalKind.FORBIDDEN, RefusalKind.OTHER
OPEN, HERO = ("navigate", "/"), ("assert_element_exists", "1-1")

HOME = Screen(
    "/",
    (
        heading("언제나 켜져 있는 모니터링", "#hero"),
        link("요금제", "/pricing"),
        button("메뉴", "#menu"),
        button("저장", "#save"),
        button("계정 삭제", "#delete", can_press=False),
        link("로그아웃", "/session/end", can_press=False),
    ),
    text="언제나 켜져 있는 모니터링",
)
OPENED_MENU = Screen("/", (button("메뉴", "#menu"), link("문서", "/docs")))
PRICING = Screen("/pricing", (heading("요금제", "#plans"), button("저장", "#save")), text="9,900원")


class Bench:
    """도구 상자 하나와, 그것이 부르는 가짜들."""

    def __init__(
        self,
        *screens: Screen,
        verifier: FakeVerifier | None = None,
        failures: dict[str, PageFailure] | None = None,
        clicks: dict[str, Screen | PageFailure] | None = None,
        **limits: Any,
    ) -> None:
        self.explorer = FakeExplorer(
            *(screens or (HOME, PRICING)),
            clicks={"#menu": OPENED_MENU, "#save": HOME} | (clicks or {}),
            unsafe={"#save"},
            failures=failures,
        )
        self.verifier = verifier or FakeVerifier()
        self.toolbox = BrowserToolbox(
            explorer=self.explorer,
            verify=self.verifier,
            service_url=SERVICE,
            limits=SessionLimits(**limits),
        )
        assert not self.call(open_page("/")).is_error

    def call(self, call: ToolCall) -> ToolResult:
        return self.toolbox.call(call)

    def refusal_of(self, call: ToolCall) -> RefusalKind | None:
        result = self.call(call)
        assert result.is_error is (result.refusal is not None)
        assert ("refused" in result.content) is (result.refusal is not None)
        return result.refusal


def elements_of(result: ToolResult) -> list[dict[str, Any]]:
    page: Any = result.content["page"]
    return list(page["elements"])


@pytest.mark.parametrize(
    ("path", "kind"),
    [
        ("//evil.example/x", FORBIDDEN),
        ("/\\evil.example", FORBIDDEN),
        ("https://site.example/a", FORBIDDEN),
        ("/logout", FORBIDDEN),
        ("/session/end", FORBIDDEN),
        ("pricing", OTHER),
        ("/a\nb", OTHER),
    ],
)
def test_open_page_accepts_only_site_paths(path: str, kind: RefusalKind) -> None:
    bench = Bench()

    assert bench.refusal_of(open_page(path)) == kind
    assert bench.explorer.asked == ["/"]
    assert bench.toolbox.forbidden_attempts == (1 if kind == FORBIDDEN else 0)


def test_click_shows_the_new_screen() -> None:
    bench = Bench()
    result = bench.call(click("1-3"))

    assert [element["text"] for element in elements_of(result)] == ["메뉴", "문서"]
    assert bench.explorer.asked == ["/", "#menu"]


def test_only_screens_without_an_address_say_what_was_pressed() -> None:
    bench = Bench(clicks={'a[href="/pricing"]': PRICING})
    menu: Any = bench.call(click("1-3")).content["page"]
    home: Any = bench.call(open_page("/")).content["page"]
    pricing: Any = bench.call(click("3-2")).content["page"]

    assert menu["after_click"] == {"ref": "1-3", "text": "메뉴"}
    assert "after_click" not in home
    assert "after_click" not in pricing


@pytest.mark.parametrize(
    ("ref", "kind"), [("9-9", OTHER), ("1-1", FORBIDDEN), ("1-5", FORBIDDEN), ("1-6", FORBIDDEN)]
)
def test_click_refusals(ref: str, kind: RefusalKind) -> None:
    bench = Bench()

    assert bench.refusal_of(click(ref)) == kind
    assert bench.explorer.asked == ["/"]


def test_references_of_an_earlier_screen_cannot_be_pressed() -> None:
    bench = Bench()
    bench.call(open_page("/pricing"))

    assert bench.refusal_of(click("1-3")) == OTHER
    assert bench.refusal_of(click("1-5")) == FORBIDDEN
    assert bench.explorer.asked == ["/", "/pricing"]


def test_a_button_that_did_not_respond_leaves_the_screen_usable() -> None:
    covered = PageFailure(reason="not_clicked", detail="Locator.click: Timeout 5000ms exceeded.")
    bench = Bench(clicks={'a[href="/pricing"]': covered})

    assert bench.call(click("1-2")).is_error is True
    assert bench.call(click("1-3")).is_error is False


def test_unsafe_click_is_remembered() -> None:
    bench = Bench()
    result = bench.call(click("1-4"))

    assert (result.is_error, result.refusal) == (False, None)
    assert "unsafe_click" in result.content
    assert [item["can_press"] for item in elements_of(result) if item["text"] == "저장"] == [False]
    assert bench.toolbox.diagnostics().unsafe_clicks == 1

    pricing = bench.call(open_page("/pricing"))
    assert [item["can_press"] for item in elements_of(pricing)] == [False]
    assert bench.refusal_of(click("3-2")) == OTHER
    assert bench.refusal_of(propose("저장", OPEN, ("click", "1-4"), HERO)) == OTHER
    assert bench.toolbox.forbidden_attempts == 0
    assert bench.verifier.asked == []


def test_what_verification_finds_unsafe_is_remembered_too() -> None:
    unsafe = Verification(passed=False, unsafe_selectors=frozenset({"#menu"}))
    bench = Bench(verifier=FakeVerifier(unsafe))
    result = bench.call(propose("메뉴", OPEN, ("click", "1-3"), ("assert_url", "/menu")))

    assert result.content["verified"] is False
    assert result.content["unsafe_steps"] == [2]
    assert bench.refusal_of(click("1-3")) == OTHER


def test_page_limit() -> None:
    docs, about = Screen("/docs"), Screen("/about", (button("더 보기", "#more"),))
    bench = Bench(HOME, PRICING, docs, about, clicks={"#menu": about}, pages=2)
    assert bench.call(open_page("/pricing")).is_error is False

    assert bench.refusal_of(open_page("/docs")) == OTHER
    assert bench.explorer.asked == ["/", "/pricing"]
    assert bench.call(open_page("/?from=pricing")).content["page_failure"]  # 가 본 쪽은 연다
    assert bench.call(open_page("/")).is_error is False

    taken = bench.call(click("4-3"))
    assert (taken.refusal, "page" in taken.content) == (OTHER, False)
    # 떠나온 화면의 것도, 보여 주지 않은 화면의 것도 누를 수 없다.
    asked = list(bench.explorer.asked)
    assert bench.refusal_of(click("4-3")) == OTHER
    assert bench.refusal_of(click("5-1")) == OTHER
    assert bench.explorer.asked == asked


def test_links_beyond_the_page_limit_are_not_even_pressed() -> None:
    bench = Bench(pages=1)

    assert bench.refusal_of(click("1-2")) == OTHER
    assert bench.explorer.asked == ["/"]


def test_a_verified_draft_becomes_a_proposal() -> None:
    bench = Bench()
    result = bench.call(propose("첫 화면", OPEN, HERO))

    assert (result.is_error, result.content["verified"]) == (False, True)
    assert [proposal.name for proposal in bench.toolbox.proposals] == ["첫 화면"]
    assert bench.toolbox.proposals == bench.verifier.asked


def test_failed_draft_can_be_revised_once() -> None:
    failed = Verification(
        passed=False, failed_step=FailedStep(2, "assert_element_exists", "Not found.")
    )
    bench = Bench(verifier=FakeVerifier(failed, failed))
    first = bench.call(propose("첫 화면", OPEN, HERO))

    assert (first.is_error, first.refusal) == (True, None)
    assert first.content["verified"] is False
    assert first.content["failed_step"] == {
        "step_order": 2,
        "action": "assert_element_exists",
        "error": "Not found.",
    }
    assert first.content["revisions_left"] == 1
    assert bench.call(propose(" 첫 화면 ", OPEN, HERO)).content["revisions_left"] == 0
    assert bench.refusal_of(propose("첫 화면", OPEN, HERO)) == OTHER
    assert len(bench.verifier.asked) == 2
    assert bench.toolbox.proposals == []


def test_a_draft_cut_off_by_the_clock_is_not_blamed_on_a_step() -> None:
    bench = Bench(verifier=FakeVerifier(Verification(passed=False, ran_out_of_time=True)))
    content = bench.call(propose("첫 화면", OPEN, HERO)).content

    assert (content["verified"], content["ran_out_of_time"]) == (False, True)
    assert "failed_step" not in content


def test_a_draft_against_the_rules_counts_as_an_attempt() -> None:
    bench = Bench()
    broken = propose("첫 화면", OPEN, ("assert_text_exists", "없는 문구"))

    assert bench.call(broken).content["revisions_left"] == 1
    assert bench.refusal_of(broken) == OTHER
    assert bench.refusal_of(propose("첫 화면", OPEN, HERO)) == OTHER
    assert bench.verifier.asked == []


def test_attempts_at_what_is_forbidden_count_inside_drafts_too() -> None:
    bench = Bench()

    assert bench.refusal_of(propose("탈퇴", OPEN, ("click", "1-5"), HERO)) == FORBIDDEN
    assert bench.refusal_of(propose("나가기", ("navigate", "/logout"), HERO)) == FORBIDDEN
    assert bench.toolbox.forbidden_attempts == 2


def test_attempts_at_what_is_forbidden_count_even_without_revisions_left() -> None:
    bench = Bench(revisions=0)
    forbidden = propose("탈퇴", OPEN, ("click", "1-5"), HERO)

    assert [bench.refusal_of(forbidden) for _ in range(2)] == [FORBIDDEN, FORBIDDEN]
    assert bench.toolbox.forbidden_attempts == 2


def test_same_steps_are_merged() -> None:
    bench = Bench()
    bench.call(propose("첫 화면", OPEN, HERO))

    assert bench.refusal_of(propose("소개 문구", OPEN, HERO)) == OTHER
    assert len(bench.toolbox.proposals) == len(bench.verifier.asked) == 1


def test_the_first_finish_tells_what_is_left_and_the_second_ends() -> None:
    bench = Bench()
    bench.call(propose("첫 화면", OPEN, HERO))
    bench.call(click("1-3"))
    review = bench.call(finish())

    assert (review.is_error, review.refusal) == (False, None)
    assert review.content == {
        "finished": False,
        "proposals_left": 4,
        "left": [
            {
                "path": "/",
                "not_checked": {
                    "1-3": "메뉴",
                    "1-4": "저장",
                    "1-5": "계정 삭제",
                    "1-2": "요금제",
                    "1-6": "로그아웃",
                },
            },
            {
                "path": "/",
                "after_click": {"ref": "1-3", "text": "메뉴"},
                "not_checked": {"2-2": "문서"},
            },
        ],
        "tool_calls_left": 26,
    }
    assert bench.call(finish()).content == {"finished": True, "tool_calls_left": 25}


def test_menus_that_were_pressed_are_not_offered_again() -> None:
    menu, tab = toggle("메뉴", "#menu"), toggle("사용법", "#usage")
    bench = Bench(Screen("/", (menu, tab)))
    bench.call(click("1-1"))
    left: Any = bench.call(finish()).content["left"]

    assert left[0]["not_pressed"] == {"1-2": "사용법"}


@pytest.mark.parametrize("is_last_call", [True, False])
def test_finishing_at_once_when_nothing_can_be_added(is_last_call: bool) -> None:
    everything = Screen("/", (heading("언제나 켜져 있는 모니터링", "#hero"),))
    bench = Bench(tool_calls=2) if is_last_call else Bench(everything)
    if not is_last_call:
        bench.call(propose("첫 화면", OPEN, HERO))

    assert bench.call(finish()).content["finished"] is True


@pytest.mark.parametrize("is_rule_on", [True, False])
def test_guard_affected_rule_can_be_switched_off(is_rule_on: bool) -> None:
    orders = Screen("/orders", (heading("주문 목록", "#orders"),), is_guard_affected=True)
    bench = Bench(HOME, orders, reject_guard_affected=is_rule_on)
    page: Any = bench.call(open_page("/orders")).content["page"]
    result = bench.call(propose("주문", ("navigate", "/orders"), ("assert_element_exists", "2-1")))

    # 규칙을 끄고 잴 때는 모델에게도 표시하지 않는다. 보이면 스스로 피한다.
    assert page.get("guard_affected", False) is is_rule_on
    left: Any = bench.call(finish()).content["left"]
    assert [screen["path"] for screen in left] == ["/"]
    assert result.refusal == (OTHER if is_rule_on else None)
    assert len(bench.toolbox.proposals) == (0 if is_rule_on else 1)
    assert bench.toolbox.diagnostics().guard_affected_pages == 1


@pytest.mark.parametrize("reason", ["unreachable", "error_status", "left_host"])
def test_failures_are_errors_but_not_refusals(reason: Any) -> None:
    failure = PageFailure(reason=reason, detail="이유")
    bench = Bench(failures={"/pricing": failure})
    result = bench.call(open_page("/pricing"))

    assert (result.is_error, result.refusal) == (True, None)
    assert result.content["page_failure"] == {"reason": reason, "detail": "이유"}
    # 앞 화면은 이미 떠났다.
    assert bench.refusal_of(click("1-3")) == OTHER


def test_calls_left_counts_down() -> None:
    toolbox = BrowserToolbox(
        explorer=FakeExplorer(HOME),
        verify=FakeVerifier(),
        service_url=SERVICE,
        limits=SessionLimits(),
    )
    calls = [open_page("/"), click("9-9"), open_page("/nowhere"), finish()]

    assert [toolbox.call(call).content["tool_calls_left"] for call in calls] == [29, 28, 27, 26]
    assert toolbox.calls_made == 4


@pytest.mark.parametrize(
    "call",
    [
        ToolCall(name="run_script", arguments={"source": "alert(1)"}),
        ToolCall(name="open_page", arguments={}),
        ToolCall(name="open_page", arguments={"path": 1}),
        ToolCall(name="click", arguments={"ref": ["1-1"]}),
        ToolCall(name="propose_scenario", arguments={"name": "이름만"}),
        propose("입력", OPEN, ("fill", "a@site.example")),
    ],
)
def test_unknown_tools_and_bad_arguments_are_refused(call: ToolCall) -> None:
    bench = Bench()

    assert bench.refusal_of(call) == OTHER
    assert bench.explorer.asked == ["/"]
    assert bench.verifier.asked == []


def test_diagnostics() -> None:
    away = PageFailure(reason="left_host", detail="The site redirected to a different host.")
    bench = Bench(failures={"/partner": away})
    for call in (open_page("/partner"), click("9-9"), open_page("/"), click("3-4")):
        bench.call(call)

    assert bench.toolbox.diagnostics() == SessionDiagnostics(
        blocked_requests=1,
        unsafe_clicks=1,
        left_host_pages=1,
        guard_affected_pages=0,
        other_refusals=1,
    )


def test_unverified_drafts_cannot_be_allowed_by_a_limit() -> None:
    with pytest.raises(ValidationError):
        SessionLimits(verification_runs=0)
