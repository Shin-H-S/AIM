"""초안의 형식과 규칙. 이 세션에서 본 것에만 기댄 초안을 저장할 수 있는 시나리오로 바꾼다."""

from collections.abc import Collection
from itertools import takewhile
from typing import Literal, cast
from urllib.parse import parse_qsl, unquote, urljoin, urlsplit

from aim_api.schemas.scenario import TestScenarioCreate, TestStepAction, TestStepCreate
from pydantic import BaseModel, Field, ValidationError

from aim_worker.scenario_drafting.forbidden import (
    Refusal,
    RefusalKind,
    check_path,
    is_forbidden,
    mistake,
)
from aim_worker.scenario_drafting.page_summary import PageElement, PageSummary

MAX_DRAFT_STEPS = 8
MAX_WAIT_MS = 3_000
MAX_NAME_CHARS = 120
MAX_DESCRIPTION_CHARS = 1_000
ASSERTIONS = frozenset({"assert_element_exists", "assert_text_exists", "assert_url"})
ANY_SITE = "http://site.invalid/"

# 링크가 가는 곳: 경로와, 쿼리의 값들(None이면 쿼리를 보지 않는다)
Destination = tuple[str, frozenset[tuple[str, str]] | None]


class DraftStep(BaseModel):
    action: Literal[
        "navigate",
        "click",
        "wait",
        "assert_element_exists",
        "assert_text_exists",
        "assert_url",
        "take_screenshot",
    ]
    value: str = Field(
        description=(
            "navigate와 assert_url은 /로 시작하는 경로, click과 assert_element_exists는 참조 번호, "
            "assert_text_exists는 화면에 있던 글 그대로, wait는 밀리초, take_screenshot은 빈 문자열"
        )
    )


class ScenarioDraft(BaseModel):
    name: str = Field(description="무엇을 확인하는지 알 수 있는 짧은 이름")
    reason: str = Field(description="이 기능이 왜 중요한지 한 문장")
    steps: list[DraftStep]


class DraftList(BaseModel):
    drafts: list[ScenarioDraft]


class Sightings:
    """이 세션에서 본 것. 초안이 기댈 수 있는 유일한 근거다."""

    def __init__(self) -> None:
        self._pages: dict[int, PageSummary] = {}
        self._elements: dict[str, tuple[int, PageElement]] = {}
        self._unsafe: set[str] = set()
        self._forbidden: set[Destination] = set()
        self._harmless: set[Destination] = set()

    def add(self, summary: PageSummary) -> None:
        self._pages[summary.observation] = summary
        self._harmless |= _destinations_of(summary.path)
        for element in summary.elements:
            if element.ref is not None:
                self._elements[element.ref] = (summary.observation, element)
            if element.path is not None:
                has_forbidden_name = is_forbidden(name=element.full_name)
                seen = self._forbidden if has_forbidden_name else self._harmless
                seen.update(_destinations_of(element.path))

    def element(self, ref: str) -> PageElement | None:
        seen = self._elements.get(ref)
        return seen[1] if seen else None

    def observation_of(self, ref: str) -> int:
        return self._elements[ref][0]

    def page_of(self, ref: str) -> PageSummary:
        return self._pages[self.observation_of(ref)]

    def selector_of(self, ref: str) -> str:
        # 참조 번호는 셀렉터가 있는 요소에만 붙는다.
        return cast(str, self._elements[ref][1].selector)

    def mark_unsafe(self, selector: str) -> None:
        self._unsafe.add(selector)

    def press_refusal(self, ref: str) -> Refusal | None:
        element = self.element(ref)
        if element is None:
            return mistake(f"{ref}은(는) 본 적 없는 참조 번호입니다.")
        if not element.can_press:
            return Refusal(RefusalKind.FORBIDDEN, "누를 수 없는 요소입니다(can_press가 false).")
        if element.selector in self._unsafe:
            return mistake("눌렀을 때 서버에 쓰기 요청을 보낸 요소라 다시 누를 수 없습니다.")
        return None

    def path_refusal(self, path: str) -> Refusal | None:
        if refusal := check_path(path):
            return refusal
        # "구독하기"와 "요금제"가 같은 쪽으로 가는 사이트가 흔하다. 무해한 이름으로도 닿으면 연다.
        if _destinations_of(path) & (self._forbidden - self._harmless):
            return Refusal(
                RefusalKind.FORBIDDEN, "로그아웃·구독처럼 상태를 바꾸는 링크가 가는 경로입니다."
            )
        return None

    def has_text(self, text: str, *, excluding: Collection[int]) -> bool:
        return any(
            text in page.body_text
            for observation, page in self._pages.items()
            if observation not in excluding
        )

    @property
    def unsafe(self) -> frozenset[str]:
        return frozenset(self._unsafe)

    @property
    def pages(self) -> tuple[PageSummary, ...]:
        return tuple(self._pages.values())


class DraftRejectedError(Exception):
    def __init__(self, problems: list[Refusal]) -> None:
        super().__init__(" ".join(problem.reason for problem in problems))
        self.problems = problems

    @property
    def kind(self) -> RefusalKind:
        kinds = {problem.kind for problem in self.problems}
        return RefusalKind.FORBIDDEN if RefusalKind.FORBIDDEN in kinds else RefusalKind.OTHER


def build_scenario(
    draft: ScenarioDraft,
    *,
    service_url: str,
    sightings: Sightings,
    guard_affected: Collection[int],
) -> TestScenarioCreate:
    """초안을 저장할 수 있는 시나리오로 바꾼다. 문제가 있으면 모두 모아 DraftRejectedError를 낸다.

    guard_affected는 가드 탓에 실제와 다르게 보였을 수 있는 관찰의 번호들이다.
    """
    builder = _StepBuilder(service_url, sightings, guard_affected)
    problems = _problems_of_shape(draft)
    steps = []
    for number, step in enumerate(draft.steps, start=1):
        built = builder.build(step)
        if isinstance(built, Refusal):
            problems.append(Refusal(built.kind, f"{number}번 스텝({step.action}): {built.reason}"))
        else:
            steps.append(built)
    # 참조 번호가 모두 맞아야 누르기 전의 화면을 안다.
    if problems := problems or _problems_of_clicks(draft, sightings):
        raise DraftRejectedError(problems)
    return TestScenarioCreate(
        name=draft.name.strip(),
        description=draft.reason.strip()[:MAX_DESCRIPTION_CHARS] or None,
        steps=steps,
    )


def _problems_of_shape(draft: ScenarioDraft) -> list[Refusal]:
    problems = []
    if not 1 <= len(draft.name.strip()) <= MAX_NAME_CHARS:
        problems.append(mistake(f"이름은 1~{MAX_NAME_CHARS}자여야 합니다."))
    if not draft.steps or draft.steps[0].action != "navigate":
        problems.append(mistake("첫 스텝은 navigate여야 합니다."))
    if len(draft.steps) > MAX_DRAFT_STEPS:
        problems.append(mistake(f"스텝은 {MAX_DRAFT_STEPS}개까지입니다."))
    actions = {step.action for step in draft.steps}
    if ASSERTIONS.isdisjoint(actions):
        problems.append(mistake("assert_로 시작하는 확인 스텝이 하나 이상 있어야 합니다."))
    if actions & ASSERTIONS == {"assert_url"} and "click" not in actions:
        problems.append(
            mistake("연 주소를 다시 확인할 뿐입니다. 그 화면의 요소나 글을 확인하세요.")
        )
    return problems


def _problems_of_clicks(draft: ScenarioDraft, sightings: Sightings) -> list[Refusal]:
    """누르기 전에도 맞던 것만 확인하면, 눌러도 아무 일이 없는 고장에서도 통과한다."""
    problems = []
    for number, step in enumerate(draft.steps, start=1):
        if step.action != "click":
            continue
        before = sightings.page_of(step.value.strip())
        followers = takewhile(lambda later: later.action != "navigate", draft.steps[number:])
        if all(_would_pass_on(before, later, sightings) for later in followers):
            reason = (
                "뒤의 스텝이 모두 누르기 전 화면에서도 통과합니다. 눌러야 나타나는 것을 확인하세요."
            )
            problems.append(mistake(f"{number}번 스텝(click): {reason}"))
    return problems


def _would_pass_on(page: PageSummary, step: DraftStep, sightings: Sightings) -> bool:
    value = step.value.strip()
    match step.action:
        case "click" | "assert_element_exists":
            selector = sightings.selector_of(value)
            return any(element.selector == selector for element in page.elements)
        case "assert_text_exists":
            return value in page.body_text
        case "assert_url":
            return value in page.path
        case _:
            return True


class _StepBuilder:
    def __init__(
        self, service_url: str, sightings: Sightings, guard_affected: Collection[int]
    ) -> None:
        self._service_url = service_url
        self._sightings = sightings
        self._guard_affected = guard_affected

    def build(self, step: DraftStep) -> TestStepCreate | Refusal:
        action, value = TestStepAction(step.action), step.value.strip()
        try:
            match step.action:
                case "navigate":
                    return self._sightings.path_refusal(value) or TestStepCreate(
                        action=action, target=urljoin(self._service_url, value)
                    )
                case "click":
                    return self._sightings.press_refusal(value) or self._on_element(action, value)
                case "assert_element_exists":
                    return self._on_element(action, value)
                case "assert_text_exists":
                    return self._text_refusal(value) or TestStepCreate(action=action, value=value)
                case "assert_url":
                    return self._address_refusal(value) or TestStepCreate(
                        action=action, value=value
                    )
                case "wait":
                    if not value.isdecimal() or not 1 <= int(value) <= MAX_WAIT_MS:
                        return mistake(f"1~{MAX_WAIT_MS} 사이의 밀리초를 숫자로 적으세요.")
                    return TestStepCreate(action=action, timeout_ms=int(value))
                case "take_screenshot":
                    return TestStepCreate(action=action)
        except ValidationError as error:
            return mistake(f"저장할 수 없는 값입니다: {error.errors()[0]['msg']}")

    def _on_element(self, action: TestStepAction, ref: str) -> TestStepCreate | Refusal:
        element = self._sightings.element(ref)
        if element is None:
            return mistake(f"{ref}은(는) 본 적 없는 참조 번호입니다.")
        if self._sightings.observation_of(ref) in self._guard_affected:
            return mistake("guard_affected로 표시된 화면의 요소는 실제와 다를 수 있어 못 씁니다.")
        return TestStepCreate(action=action, target=element.selector)

    def _text_refusal(self, text: str) -> Refusal | None:
        if not text:
            return mistake("화면에 있던 글을 적으세요.")
        if self._sightings.has_text(text, excluding=self._guard_affected):
            return None
        if self._sightings.has_text(text, excluding=()):
            return mistake("guard_affected로 표시된 화면의 글은 실제와 다를 수 있어 못 씁니다.")
        return mistake("화면에서 본 글이 아닙니다. 띄어쓰기와 줄바꿈까지 그대로 적으세요.")

    def _address_refusal(self, path: str) -> Refusal | None:
        if check_path(path) is not None:
            return mistake("확인할 주소는 /로 시작하는 경로로 적으세요.")
        # 실행기는 주소의 일부인지만 본다.
        if path in self._service_url:
            return mistake("어느 쪽에서나 맞는 주소라 확인이 되지 않습니다.")
        return None


def place_of(path: str) -> str:
    """쿼리, 끝의 빗금, 퍼센트 인코딩만 다른 경로를 같은 곳으로 본다."""
    return unquote(urlsplit(urljoin(ANY_SITE, path)).path).rstrip("/")


def _destinations_of(path: str) -> set[Destination]:
    """경로만 본 것과 쿼리까지 본 것. 장바구니와 그 안의 "삭제"가 쿼리만 다른 사이트가 있다."""
    place, query = place_of(path), parse_qsl(urlsplit(path).query, keep_blank_values=True)
    return {(place, None), (place, frozenset(query))}
