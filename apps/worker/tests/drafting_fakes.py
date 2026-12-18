"""초안 시험에 쓰는 가짜: 대본대로 보여 주는 탐색기, 대본대로 답하는 검증기와 정책."""

from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from typing import Any

from aim_api.schemas.scenario import TestScenarioCreate
from aim_worker.scenario_drafting.llm_client import LlmCall
from aim_worker.scenario_drafting.page_summary import PageElement, PageSummary
from aim_worker.scenario_drafting.screen_watch import PageFailure
from aim_worker.scenario_drafting.site_explorer import ClickResult
from aim_worker.scenario_drafting.toolbox import ToolCall, ToolResult
from aim_worker.scenario_drafting.verification import Verification

SERVICE = "http://site.example/"
NOT_FOUND = PageFailure(reason="error_status", detail="HTTP 404")


def heading(text: str, selector: str) -> PageElement:
    return PageElement(
        ref=None, kind="heading", text=text, can_press=False, selector=selector, path=None
    )


def link(text: str, path: str, *, can_press: bool = True) -> PageElement:
    return PageElement(
        ref=None,
        kind="link",
        text=text,
        can_press=can_press,
        selector=f'a[href="{path}"]',
        path=path,
    )


def button(text: str, selector: str, *, can_press: bool = True) -> PageElement:
    return PageElement(
        ref=None, kind="button", text=text, can_press=can_press, selector=selector, path=None
    )


def toggle(text: str, selector: str, *, is_open: bool = False) -> PageElement:
    return PageElement(
        ref=None,
        kind="toggle",
        text=text,
        can_press=True,
        selector=selector,
        path=None,
        is_open=is_open,
    )


@dataclass(frozen=True)
class Screen:
    """보여 줄 화면. 참조 번호는 보여 줄 때마다 새로 붙는다(관찰 번호-순서)."""

    path: str
    elements: tuple[PageElement, ...] = ()
    text: str = ""
    is_guard_affected: bool = False


class FakeExplorer:
    def __init__(
        self,
        *screens: Screen,
        clicks: Mapping[str, Screen | PageFailure] | None = None,
        unsafe: Collection[str] = (),
        failures: Mapping[str, PageFailure] | None = None,
    ) -> None:
        self.asked: list[str] = []  # 연 경로와 누른 셀렉터
        self.blocked_requests = 0
        self._screens = {screen.path: screen for screen in screens}
        self._failures = failures or {}
        self._clicks = clicks or {}
        self._unsafe = unsafe
        self._observations = 0
        self._affected: set[int] = set()

    def open(self, path: str) -> PageSummary | PageFailure:
        self.asked.append(path)
        return self._show(self._failures.get(path) or self._screens.get(path) or NOT_FOUND)

    def click(self, selector: str) -> ClickResult:
        self.asked.append(selector)
        is_safe = selector not in self._unsafe
        self.blocked_requests += 0 if is_safe else 1
        return ClickResult(page=self._show(self._clicks[selector]), is_safe=is_safe)

    def guard_affected(self, observation: int) -> bool:
        return observation in self._affected

    def _show(self, screen: Screen | PageFailure) -> PageSummary | PageFailure:
        self._observations += 1
        if isinstance(screen, PageFailure):
            return screen
        if screen.is_guard_affected:
            self._affected.add(self._observations)
        return PageSummary(
            observation=self._observations,
            path=screen.path,
            title="쪽",
            body_text=screen.text,
            elements=tuple(
                element.model_copy(update={"ref": f"{self._observations}-{order}"})
                for order, element in enumerate(screen.elements, start=1)
            ),
            omitted=0,
            guard_affected=screen.is_guard_affected,
        )


class FakeVerifier:
    """받은 순서대로 답하고, 답이 떨어지면 통과시킨다."""

    def __init__(self, *answers: Verification) -> None:
        self.asked: list[TestScenarioCreate] = []
        self._answers = iter(answers)

    def __call__(self, scenario: TestScenarioCreate) -> Verification:
        self.asked.append(scenario)
        return next(self._answers, Verification(passed=True))


Line = ToolCall | Exception | Callable[[ToolResult], ToolCall]


class ScriptedPolicy:
    """대본의 줄을 차례로 낸다. 함수인 줄은 앞의 결과를 보고 정한다. 대본이 끝나면 마친다."""

    name = "scripted"

    def __init__(self, *script: Line, llm_calls: list[LlmCall] | None = None) -> None:
        self.llm_calls = llm_calls or []
        self.results: list[ToolResult] = []
        self.seconds_left: list[float] = []
        self._script = iter(script)

    def next_call(self, previous: ToolResult, *, seconds_left: float) -> ToolCall | None:
        self.results.append(previous)
        self.seconds_left.append(seconds_left)
        line = next(self._script, None)
        if isinstance(line, Exception):
            raise line
        return line if line is None or isinstance(line, ToolCall) else line(previous)


def open_page(path: str) -> ToolCall:
    return ToolCall(name="open_page", arguments={"path": path})


def click(ref: str) -> ToolCall:
    return ToolCall(name="click", arguments={"ref": ref})


def finish() -> ToolCall:
    return ToolCall(name="finish", arguments={"reason": "다 했습니다"})


def propose(name: str, *steps: tuple[str, str]) -> ToolCall:
    return ToolCall(
        name="propose_scenario",
        arguments={
            "name": name,
            "reason": "중요한 기능이다",
            "steps": [{"action": action, "value": value} for action, value in steps],
        },
    )


def llm_call(*, prompt_tokens: int = 1_000, stop_reason: str = "end_turn") -> LlmCall:
    return LlmCall(
        model="claude-test",
        input_tokens=prompt_tokens,
        cache_write_tokens=0,
        cache_read_tokens=0,
        output_tokens=10,
        latency_ms=5,
        stop_reason=stop_reason,
    )


def ref_of(result: ToolResult, *texts: str) -> str:
    """모델이 본 화면에서 이 글을 가진 하나뿐인 요소의 참조 번호."""
    page: Any = result.content["page"]
    refs = [item["ref"] for item in page["headings"] + page["elements"] if item["text"] in texts]
    assert len(refs) == 1, (texts, page)
    return str(refs[0])
