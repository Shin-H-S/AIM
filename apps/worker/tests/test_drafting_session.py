"""세션이 어떻게 끝나든 그때까지의 제안과 기록이 남고, 상한을 넘겨 정책에게 묻지 않는지."""

from typing import Any

import pytest
from aim_api.url_validation import ResolvedAddress
from aim_worker.scenario_drafting.forbidden import RefusalKind
from aim_worker.scenario_drafting.llm_client import LlmCall
from aim_worker.scenario_drafting.screen_watch import PageFailure
from aim_worker.scenario_drafting.session import (
    EndReason,
    ModelStoppedError,
    SessionResult,
    draft_scenarios,
    home_path_of,
    run_session,
)
from aim_worker.scenario_drafting.site_explorer import ClickResult
from aim_worker.scenario_drafting.toolbox import (
    BrowserToolbox,
    SessionLimits,
    ToolCall,
    ToolResult,
)
from drafting_fakes import (
    SERVICE,
    FakeExplorer,
    FakeVerifier,
    Line,
    Screen,
    ScriptedPolicy,
    button,
    click,
    finish,
    heading,
    llm_call,
    open_page,
    propose,
)
from playwright.sync_api import Error as PlaywrightError

HOME = Screen("/", (heading("언제나 켜져 있는 모니터링", "#hero"), button("메뉴", "#menu")))


def draft(name: str = "첫 화면", *, wait: int = 1) -> ToolCall:
    """통과하는 초안. wait가 다르면 다른 초안이다."""
    return propose(name, ("navigate", "/"), ("wait", str(wait)), ("assert_element_exists", "1-1"))


class CrashingExplorer(FakeExplorer):
    def click(self, selector: str) -> ClickResult:
        raise PlaywrightError("Locator.click: Target crashed\nCall log:\n  - <div>token=abc</div>")


class Clock:
    def __init__(self) -> None:
        self.left = 100.0

    def __call__(self) -> float:
        return self.left


def run(
    policy: ScriptedPolicy,
    *,
    explorer: FakeExplorer | None = None,
    clock: Clock | None = None,
    **limits: Any,
) -> SessionResult:
    session_limits = SessionLimits(**limits)
    toolbox = BrowserToolbox(
        explorer=explorer or FakeExplorer(HOME),
        verify=FakeVerifier(),
        service_url=SERVICE,
        limits=session_limits,
    )
    return run_session(
        policy, toolbox, home_path="/", limits=session_limits, seconds_left=clock or Clock()
    )


@pytest.mark.parametrize(
    ("ending", "reason"),
    [
        ((), EndReason.FINISHED),
        ((finish(), finish(), RuntimeError("asked after the end")), EndReason.FINISHED),
        ((open_page("/"),) * 30, EndReason.TOOL_CALL_LIMIT),
        ((ModelStoppedError(EndReason.MODEL_REFUSED),), EndReason.MODEL_REFUSED),
        ((ModelStoppedError(EndReason.MODEL_TRUNCATED),), EndReason.MODEL_TRUNCATED),
        # 정책은 남은 시간을 모두 주고 모델을 기다린다. 그 안에 답이 없으면 시간이 다한 것이다.
        ((TimeoutError("The model did not answer in time."),), EndReason.TIME_LIMIT),
        ((RuntimeError("the model answered nonsense"),), EndReason.ERROR),
        ((click("1-2"),), EndReason.ERROR),
    ],
)
def test_session_keeps_proposals_however_it_ends(
    ending: tuple[Line, ...], reason: EndReason
) -> None:
    policy = ScriptedPolicy(draft(), *ending, llm_calls=[llm_call()])
    result = run(policy, explorer=CrashingExplorer(HOME))

    assert result.end_reason == reason
    assert [proposal.name for proposal in result.proposals] == ["첫 화면"]
    assert (result.error is not None) is (reason == EndReason.ERROR)
    assert (result.policy, result.llm_calls) == ("scripted", [llm_call()])
    assert [entry.call for entry in result.trace[:2]] == [open_page("/"), draft()]


def test_a_policy_may_go_on_after_it_heard_what_is_left() -> None:
    menu = propose("메뉴", ("navigate", "/"), ("assert_element_exists", "1-2"))
    policy = ScriptedPolicy(draft(), finish(), menu, finish(), RuntimeError("asked after the end"))
    result = run(policy)

    assert result.end_reason == EndReason.FINISHED
    assert [proposal.name for proposal in result.proposals] == ["첫 화면", "메뉴"]
    assert policy.results[2].content["left"] == [{"path": "/", "not_checked": {"1-2": "메뉴"}}]


def test_the_call_that_crashed_the_browser_is_written_down() -> None:
    result = run(ScriptedPolicy(click("1-2")), explorer=CrashingExplorer(HOME))

    assert [entry.call for entry in result.trace] == [open_page("/"), click("1-2")]
    assert result.trace[-1].result.is_error


def test_the_tool_call_limit_includes_the_home_page() -> None:
    policy = ScriptedPolicy(*(open_page("/"),) * 9)
    result = run(policy, tool_calls=3)

    assert [entry.result.content["tool_calls_left"] for entry in result.trace] == [2, 1, 0]
    assert len(policy.results) == 2


def test_no_question_is_asked_after_the_time_is_up() -> None:
    clock = Clock()

    def take_long(_: ToolResult) -> ToolCall:
        clock.left = 0
        return draft()

    policy = ScriptedPolicy(open_page("/"), take_long, finish())
    result = run(policy, clock=clock)

    assert result.end_reason == EndReason.TIME_LIMIT
    assert policy.seconds_left == [100, 100]
    assert len(result.proposals) == 1


def test_no_question_is_asked_after_the_tokens_are_spent() -> None:
    def spend(_: ToolResult) -> ToolCall:
        policy.llm_calls.append(llm_call(prompt_tokens=400_000))
        return draft()

    policy = ScriptedPolicy(spend, finish(), llm_calls=[llm_call(prompt_tokens=600_000)])
    result = run(policy)

    assert result.end_reason == EndReason.TOKEN_LIMIT
    assert len(policy.results) == 1
    assert len(result.proposals) == 1


def test_the_token_limit_counts_cached_input_too() -> None:
    call = LlmCall(
        model="claude-test",
        input_tokens=1,
        cache_write_tokens=20,
        cache_read_tokens=300,
        output_tokens=4_000,
        latency_ms=1,
        stop_reason="end_turn",
    )

    assert call.prompt_tokens == 321


def test_the_fifth_proposal_ends_the_session() -> None:
    policy = ScriptedPolicy(*(draft(f"초안 {wait}", wait=wait) for wait in range(1, 8)))
    result = run(policy)

    assert result.end_reason == EndReason.PROPOSAL_LIMIT
    assert [proposal.name for proposal in result.proposals] == [f"초안 {n}" for n in range(1, 6)]
    assert len(policy.results) == 5


@pytest.mark.parametrize("reason", ["unreachable", "error_status", "left_host"])
def test_unavailable_home_ends_without_asking_the_policy(reason: Any) -> None:
    policy = ScriptedPolicy(draft())
    failure = PageFailure(reason=reason, detail="이유")
    result = run(policy, explorer=FakeExplorer(failures={"/": failure}))

    assert result.end_reason == EndReason.HOME_UNAVAILABLE
    assert policy.results == []
    assert result.trace[0].result.content["page_failure"] == {"reason": reason, "detail": "이유"}


@pytest.mark.parametrize(
    ("service_url", "path"),
    [
        ("http://site.example/app", "/app"),
        ("http://site.example/app/#top", "/app/"),
        ("http://site.example/?lang=ko", "/?lang=ko"),
        ("http://site.example", "/"),
    ],
)
def test_home_is_the_registered_path(service_url: str, path: str) -> None:
    assert home_path_of(service_url) == path


def test_error_text_is_masked(caplog: pytest.LogCaptureFixture) -> None:
    from_policy = run(ScriptedPolicy(RuntimeError("token=abc")))
    from_browser = run(ScriptedPolicy(click("1-2")), explorer=CrashingExplorer(HOME))

    assert from_policy.error == "RuntimeError: token=[masked]"
    assert from_browser.error == "Error: Locator.click: Target crashed"
    assert "Target crashed" in caplog.text
    assert "abc" not in caplog.text


def test_the_result_counts_what_was_tried() -> None:
    policy = ScriptedPolicy(open_page("/logout"), click("9-9"))
    result = run(policy)

    assert result.forbidden_attempts == 1
    assert result.diagnostics.other_refusals == 1
    assert [entry.result.refusal for entry in result.trace] == [
        None,
        RefusalKind.FORBIDDEN,
        RefusalKind.OTHER,
    ]


def test_a_result_can_be_written_down_and_read_back() -> None:
    policy = ScriptedPolicy(draft(), draft("둘째"), click("1-2"), llm_calls=[llm_call()])
    result = run(policy, explorer=FakeExplorer(HOME, clicks={"#menu": HOME}))

    assert SessionResult.model_validate_json(result.model_dump_json()) == result


def test_an_address_that_is_not_allowed_never_opens_a_browser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = []
    monkeypatch.setattr(
        "aim_worker.scenario_drafting.session.sync_playwright", lambda: started.append(True)
    )

    def inside(host: str, port: int | None) -> list[ResolvedAddress]:
        return [ResolvedAddress(host=host, ip="10.0.0.5")]

    policy = ScriptedPolicy(draft())
    result = draft_scenarios(
        service_url=SERVICE, policy=policy, limits=SessionLimits(), resolver=inside
    )

    assert started == []
    assert result.end_reason == EndReason.ERROR
    assert result.error is not None
    assert result.error.startswith("UrlValidationError")
    assert "10.0.0.5" not in result.error
    assert (policy.results, result.proposals, result.trace) == ([], [], [])
