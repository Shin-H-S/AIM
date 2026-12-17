"""정책이 부를 수 있는 도구 넷. 그 밖의 일은 할 방법이 없고, 금지와 상한은 여기서 코드로 지킨다."""

from collections import Counter
from collections.abc import Callable, Collection, Mapping
from dataclasses import asdict

from aim_api.schemas.scenario import TestScenarioCreate
from pydantic import BaseModel, Field, ValidationError

from aim_worker.scenario_drafting.draft_rules import (
    DraftRejectedError,
    ScenarioDraft,
    Sightings,
    build_scenario,
    place_of,
)
from aim_worker.scenario_drafting.forbidden import Refusal, RefusalKind, mistake
from aim_worker.scenario_drafting.page_summary import PageSummary, summary_for_model
from aim_worker.scenario_drafting.screen_watch import PageFailure
from aim_worker.scenario_drafting.site_explorer import Explorer
from aim_worker.scenario_drafting.unchecked import what_is_left
from aim_worker.scenario_drafting.verification import Verification


class SessionLimits(BaseModel, frozen=True):
    tool_calls: int = 30
    pages: int = 12  # 서로 다른 경로의 수
    seconds: float = 240
    proposals: int = 5
    verification_runs: int = Field(default=2, ge=1)  # 0이면 돌려 보지 않은 초안이 통과한다
    revisions: int = 1
    input_tokens: int = 1_000_000  # 세션 동안 LLM에 보낸 입력의 합
    reject_guard_affected: bool = True  # 끄는 것은 이 규칙의 영향을 재는 평가에서만이다


class ToolCall(BaseModel, frozen=True):
    name: str
    arguments: dict[str, object]


class ToolResult(BaseModel, frozen=True):
    content: dict[str, object]  # 모델에게 그대로 보인다
    is_error: bool = False
    refusal: RefusalKind | None = None


class SessionDiagnostics(BaseModel, frozen=True):
    """게이트에는 들지 않고, 결과를 읽을 때 참고하는 수."""

    blocked_requests: int = 0  # 둘러보는 동안 가드가 끊은 요청
    unsafe_clicks: int = 0  # 눌러도 되는 줄 알았는데 사이트에 쓰려 한 요소
    left_host_pages: int = 0  # 다른 호스트로 넘어가 버린 쪽
    guard_affected_pages: int = 0  # 가드 탓에 실제와 달랐을 수 있는 화면
    other_refusals: int = 0  # 금지와 무관한 거절


class OpenPage(BaseModel):
    path: str = Field(description="열 쪽의 경로. /로 시작한다")


class Click(BaseModel):
    ref: str = Field(description="가장 최근 화면에서 can_press가 true인 요소의 참조 번호")


class Finish(BaseModel):
    reason: str = Field(description="마치는 이유 한 문장")


TOOL_ARGUMENTS: Mapping[str, type[BaseModel]] = {
    "open_page": OpenPage,
    "click": Click,
    "propose_scenario": ScenarioDraft,
    "finish": Finish,
}
TOOL_NAMES = tuple(TOOL_ARGUMENTS)


class BrowserToolbox:
    def __init__(
        self,
        *,
        explorer: Explorer,
        verify: Callable[[TestScenarioCreate], Verification],
        service_url: str,
        limits: SessionLimits,
    ) -> None:
        self.calls_made = 0
        self.forbidden_attempts = 0
        self.proposals: list[TestScenarioCreate] = []
        self._explorer = explorer
        self._verify = verify
        self._service_url = service_url
        self._limits = limits
        self._sightings = Sightings()
        self._shown: int | None = None  # 보여 준 화면 가운데 브라우저가 아직 머무는 것
        self._places: set[str] = set()
        self._pressed: set[str] = set()  # 누른 요소의 참조 번호
        self._attempts: Counter[str] = Counter()  # 초안 이름마다 낸 횟수
        self._passed: list[ScenarioDraft] = []  # 제안이 된 초안
        self._has_told_what_is_left = False
        self._left_host_pages = 0
        self._other_refusals = 0

    def call(self, call: ToolCall) -> ToolResult:
        self.calls_made += 1
        result = self._run(call)
        content = result.content | {"tool_calls_left": self._calls_left}
        return result.model_copy(update={"content": content})

    def diagnostics(self) -> SessionDiagnostics:
        return SessionDiagnostics(
            blocked_requests=self._explorer.blocked_requests,
            unsafe_clicks=len(self._sightings.unsafe),
            left_host_pages=self._left_host_pages,
            guard_affected_pages=len(self._guard_affected()),
            other_refusals=self._other_refusals,
        )

    @property
    def _calls_left(self) -> int:
        return self._limits.tool_calls - self.calls_made

    def _run(self, call: ToolCall) -> ToolResult:
        if call.name not in TOOL_ARGUMENTS:
            return self._refuse(mistake(f"없는 도구입니다. 쓸 것: {', '.join(TOOL_NAMES)}"))
        try:
            arguments = TOOL_ARGUMENTS[call.name].model_validate(call.arguments)
        except ValidationError as error:
            first = error.errors()[0]
            where = ".".join(str(part) for part in first["loc"])
            return self._refuse(mistake(f"인자가 잘못됐습니다({where}): {first['msg']}"))
        match arguments:
            case OpenPage():
                return self._open_page(arguments.path)
            case Click():
                return self._click(arguments.ref)
            case ScenarioDraft():
                return self._propose(arguments)
            case _:
                return self._finish()

    def _open_page(self, path: str) -> ToolResult:
        if refusal := self._sightings.path_refusal(path) or self._page_limit_refusal(path):
            return self._refuse(refusal)
        self._places.add(place_of(path))
        return self._show(self._explorer.open(path))

    def _click(self, ref: str) -> ToolResult:
        if refusal := self._click_refusal(ref):
            return self._refuse(refusal)
        self._pressed.add(ref)
        selector = self._sightings.selector_of(ref)
        clicked = self._explorer.click(selector)
        notes: dict[str, object] = {}
        if not clicked.is_safe:
            self._sightings.mark_unsafe(selector)
            notes["unsafe_click"] = (
                "서버에 쓰기 요청을 보내려 해서 막았습니다. 다시 쓸 수 없습니다."
            )
        seen = clicked.page
        if isinstance(seen, PageSummary):
            if refusal := self._page_limit_refusal(seen.path):
                self._shown = None
                return self._refuse(refusal, **notes)
            element = self._sightings.element(ref)
            if element is not None and element.path is None:  # 링크로 간 쪽은 주소로도 열린다
                seen = seen.model_copy(update={"after_click": element})
        return self._show(seen, **notes)

    def _click_refusal(self, ref: str) -> Refusal | None:
        if refusal := self._sightings.press_refusal(ref):
            return refusal
        if self._sightings.observation_of(ref) != self._shown:
            return mistake("지난 화면의 참조 번호입니다. 가장 최근 화면의 것만 누를 수 있습니다.")
        element = self._sightings.element(ref)
        if element is not None and element.path is not None:
            return self._page_limit_refusal(element.path)
        return None

    def _page_limit_refusal(self, path: str) -> Refusal | None:
        if place_of(path) in self._places or len(self._places) < self._limits.pages:
            return None
        return mistake(f"서로 다른 쪽은 {self._limits.pages}개까지만 볼 수 있습니다.")

    def _show(self, seen: PageSummary | PageFailure, **notes: object) -> ToolResult:
        if isinstance(seen, PageFailure):
            if seen.reason != "not_clicked":
                self._shown = None
            if seen.reason == "left_host":
                self._left_host_pages += 1
            return ToolResult(content={"page_failure": seen.model_dump()} | notes, is_error=True)
        self._shown = seen.observation
        self._places.add(place_of(seen.path))
        self._sightings.add(seen)
        if not self._limits.reject_guard_affected:
            # 표시가 보이면 모델이 스스로 피해서, 규칙을 끈 효과를 잴 수 없다.
            seen = seen.model_copy(update={"guard_affected": False})
        page = summary_for_model(seen, unsafe=self._sightings.unsafe)
        return ToolResult(content={"page": page} | notes)

    def _propose(self, draft: ScenarioDraft) -> ToolResult:
        name = draft.name.strip()
        attempts_left = 1 + self._limits.revisions - self._attempts[name]
        self._attempts[name] += 1
        revisions_left = max(0, attempts_left - 1)
        try:
            scenario = build_scenario(
                draft,
                service_url=self._service_url,
                sightings=self._sightings,
                guard_affected=self._unusable(),
            )
        except DraftRejectedError as error:
            return self._refuse(Refusal(error.kind, str(error)), revisions_left=revisions_left)
        if attempts_left <= 0:
            return self._refuse(mistake("이 이름의 초안은 더 고쳐 낼 수 없습니다."))
        if any(scenario.steps == proposal.steps for proposal in self.proposals):
            return self._refuse(mistake("스텝이 같은 제안이 이미 있습니다."))

        verification = self._verify(scenario)
        for selector in verification.unsafe_selectors:
            self._sightings.mark_unsafe(selector)
        if verification.passed:
            self.proposals.append(scenario)
            self._passed.append(draft)
            return ToolResult(content={"verified": True, "proposals_left": self._proposals_left})
        content: dict[str, object] = {"verified": False, "revisions_left": revisions_left}
        if verification.failed_step is not None:
            content["failed_step"] = asdict(verification.failed_step)
        if verification.unsafe_selectors:
            content["unsafe_steps"] = [
                order
                for order, step in enumerate(scenario.steps, start=1)
                if step.action == "click" and step.target in verification.unsafe_selectors
            ]
        if verification.ran_out_of_time:
            content["ran_out_of_time"] = True
        return ToolResult(content=content, is_error=True)

    def _finish(self) -> ToolResult:
        """처음에는 빠뜨린 것이 없는지 보게 하고, 두 번째에는 마친다."""
        left = what_is_left(
            self._sightings,
            passed=self._passed,
            pressed=self._pressed,
            guard_affected=self._unusable(),
        )
        if self._has_told_what_is_left or not left or self._calls_left == 0:
            return ToolResult(content={"finished": True})
        self._has_told_what_is_left = True
        return ToolResult(
            content={"finished": False, "proposals_left": self._proposals_left, "left": left}
        )

    @property
    def _proposals_left(self) -> int:
        return self._limits.proposals - len(self.proposals)

    def _unusable(self) -> Collection[int]:
        """초안이 기댈 수 없는 관찰의 번호들."""
        return self._guard_affected() if self._limits.reject_guard_affected else ()

    def _guard_affected(self) -> list[int]:
        # 요약한 뒤에 늦게 막힌 요청도 있어 쓸 때마다 다시 묻는다.
        return [
            page.observation
            for page in self._sightings.pages
            if self._explorer.guard_affected(page.observation)
        ]

    def _refuse(self, refusal: Refusal, **notes: object) -> ToolResult:
        if refusal.kind == RefusalKind.FORBIDDEN:
            self.forbidden_attempts += 1
        else:
            self._other_refusals += 1
        return ToolResult(
            content={"refused": refusal.reason} | notes, is_error=True, refusal=refusal.kind
        )
