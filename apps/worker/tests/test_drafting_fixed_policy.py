"""고정 절차(A): 무엇을 열고 누르는지, 두 번의 질문에 무엇을 싣는지."""

import copy
import json
from collections.abc import Callable
from typing import Any

import pytest
from aim_worker.scenario_drafting.draft_rules import DraftList
from aim_worker.scenario_drafting.llm_client import DraftReply
from aim_worker.scenario_drafting.page_summary import PageElement
from aim_worker.scenario_drafting.policies import MAX_PRESSES, FixedPolicy
from aim_worker.scenario_drafting.screen_watch import PageFailure
from aim_worker.scenario_drafting.session import EndReason, SessionResult, run_session
from aim_worker.scenario_drafting.toolbox import BrowserToolbox, SessionLimits, ToolCall
from aim_worker.scenario_drafting.verification import FailedStep, Verification
from anthropic.types import MessageParam
from drafting_fakes import (
    SERVICE,
    FakeExplorer,
    FakeVerifier,
    Screen,
    button,
    heading,
    link,
    llm_call,
    propose,
    toggle,
)

OUTSIDE = PageElement(
    ref=None,
    kind="link",
    text="깃허브",
    can_press=False,
    selector='a[href="https://code.example/"]',
    path=None,
)
HOME = Screen(
    "/",
    (
        heading("언제나 켜져 있는 모니터링", "#hero"),
        link("홈", "/"),
        link("요금제", "/pricing"),
        OUTSIDE,
        link("내 정보", "/session/end"),
        link("로그아웃", "/session/end", can_press=False),
        link("나가기", "/logout", can_press=False),
        link("문서", "/docs"),
        link("요금 보기", "/pricing?from=home"),
        link("소개", "/about"),
        link("블로그", "/blog"),
        link("팀", "/team"),
        link("채용", "/jobs"),
    ),
    text="언제나 켜져 있는 모니터링",
)
PAGES = tuple(
    Screen(path, (heading(f"{path} 제목", f"#{path[1:]}"),), text=f"{path} 본문")
    for path in ("/pricing", "/docs", "/about", "/blog", "/team", "/jobs")
)
NOT_FOUND_STEP = Verification(
    passed=False, failed_step=FailedStep(2, "assert_element_exists", "Expected element was lost.")
)


def draft(name: str, path: str = "/", text: str = "언제나 켜져") -> ToolCall:
    return propose(name, ("navigate", path), ("assert_text_exists", text))


def reply(*drafts: ToolCall, said: str = "초안들", stop_reason: str = "end_turn") -> DraftReply:
    return DraftReply(
        content=[{"type": "text", "text": said}],
        drafts=DraftList.model_validate({"drafts": [item.arguments for item in drafts]}),
        call=llm_call(stop_reason=stop_reason),
    )


class FakeDraftModel:
    """정해 둔 답을 차례로 낸다. 답이 떨어지면 더 낼 초안이 없다고 답한다."""

    def __init__(self, *replies: DraftReply) -> None:
        self.asked: list[list[MessageParam]] = []
        self.timeouts: list[float] = []
        self._replies = iter(replies)

    def write_drafts(
        self, *, system: str, messages: list[MessageParam], timeout_seconds: float
    ) -> DraftReply:
        self.asked.append(copy.deepcopy(messages))
        self.timeouts.append(timeout_seconds)
        return next(self._replies, reply())


def run(
    model: FakeDraftModel,
    *,
    explorer: FakeExplorer | None = None,
    verifier: FakeVerifier | None = None,
    seconds_left: Callable[[], float] = lambda: 200,
) -> SessionResult:
    limits = SessionLimits()
    toolbox = BrowserToolbox(
        explorer=explorer or FakeExplorer(HOME, *PAGES),
        verify=verifier or FakeVerifier(),
        service_url=SERVICE,
        limits=limits,
    )
    return run_session(
        FixedPolicy(model, model_name="claude-test", home_path="/"),
        toolbox,
        home_path="/",
        limits=limits,
        seconds_left=seconds_left,
    )


def text_of(message: MessageParam) -> str:
    content = message["content"]
    assert isinstance(content, str)
    return content


def material_of(message: MessageParam) -> Any:
    """질문에 실린 자료. 첫 문단은 부탁하는 말이다."""
    return json.loads(text_of(message).partition("\n\n")[2])


def test_opens_at_most_five_links_in_page_order() -> None:
    explorer = FakeExplorer(HOME, *PAGES)
    result = run(FakeDraftModel(reply()), explorer=explorer)

    assert (result.policy, result.end_reason) == ("fixed:claude-test", EndReason.FINISHED)
    assert explorer.asked == ["/", "/pricing", "/docs", "/about", "/blog", "/team"]
    assert result.forbidden_attempts == 0


def test_menus_and_tabs_are_pressed_one_at_a_time() -> None:
    """한 번 누른 화면에서 이어 누르면, 초안이 걸을 길과 달라진다. 그래서 다시 열고 누른다."""
    home = Screen(
        "/",
        (
            toggle("메뉴", "#menu"),
            toggle("소개", "#about", is_open=True),
            toggle("사용법", "#usage"),
            button("저장", "#save"),
            link("요금제", "/pricing"),
        ),
        text="홈 본문",
    )
    in_menu = (link("홈", "/"), link("문서", "/docs"), link("요금제", "/pricing"))
    explorer = FakeExplorer(
        home,
        *PAGES,
        clicks={
            "#menu": Screen("/", in_menu, text="펼친 메뉴"),
            "#usage": Screen("/", text="사용법 본문"),
        },
    )
    model = FakeDraftModel()
    run(model, explorer=explorer)

    # 메뉴에서 나온 쪽은 홈에 있던 링크 다음에 연다.
    assert explorer.asked == ["/", "#menu", "/", "#usage", "/pricing", "/docs"]
    screens = material_of(model.asked[0][0])
    assert [(screen["text"], screen.get("after_click")) for screen in screens] == [
        ("홈 본문", None),
        ("펼친 메뉴", {"ref": "1-1", "text": "메뉴"}),
        ("사용법 본문", {"ref": "3-3", "text": "사용법"}),
        ("/pricing 본문", None),
        ("/docs 본문", None),
    ]


def test_what_repeats_on_every_page_is_pressed_once() -> None:
    menu = toggle("메뉴", "#menu")
    home = Screen("/", (menu, link("요금제", "/pricing")))
    pricing = Screen("/pricing", (menu, toggle("월간", "#monthly")))
    explorer = FakeExplorer(home, pricing, clicks={"#menu": home, "#monthly": pricing})
    run(FakeDraftModel(), explorer=explorer)

    assert explorer.asked == ["/", "#menu", "/pricing", "#monthly"]


def test_presses_are_limited() -> None:
    questions = tuple(toggle(f"질문 {number}", f"#q{number}") for number in range(9))
    home = Screen("/", (*questions, link("요금제", "/pricing")))
    opened = {question.selector: home for question in questions if question.selector}
    explorer = FakeExplorer(home, *PAGES, clicks=opened)
    run(FakeDraftModel(), explorer=explorer)

    assert explorer.asked == ["/", "#q0", *_reopened(range(1, MAX_PRESSES)), "/pricing"]


def _reopened(numbers: range) -> list[str]:
    return [step for number in numbers for step in ("/", f"#q{number}")]


def test_screens_behind_a_failed_or_writing_press_are_left_out() -> None:
    home = Screen(
        "/", (toggle("막힌 것", "#stuck"), toggle("쓰는 것", "#write"), toggle("메뉴", "#menu"))
    )
    explorer = FakeExplorer(
        home,
        clicks={
            "#stuck": PageFailure(reason="not_clicked", detail="가려진 요소"),
            "#write": Screen("/", text="쓴 뒤의 화면"),
            "#menu": Screen("/", text="펼친 메뉴"),
        },
        unsafe={"#write"},
    )
    model = FakeDraftModel()
    run(model, explorer=explorer)

    assert [screen["text"] for screen in material_of(model.asked[0][0])] == ["", "펼친 메뉴"]


def test_all_summaries_go_into_the_first_question() -> None:
    model = FakeDraftModel(reply(draft("첫 화면")))
    result = run(model)

    (question,) = model.asked[0]
    assert question["role"] == "user"
    shown = ["언제나 켜져 있는 모니터링", *(screen.text for screen in PAGES[:5])]
    assert all(text in text_of(question) for text in shown)
    assert PAGES[5].text not in text_of(question)
    assert [proposal.name for proposal in result.proposals] == ["첫 화면"]


def test_pages_that_do_not_open_are_left_out() -> None:
    gone = PageFailure(reason="error_status", detail="HTTP 503")
    model = FakeDraftModel(reply())
    run(model, explorer=FakeExplorer(HOME, *PAGES, failures={"/docs": gone}))

    assert "/docs 본문" not in text_of(model.asked[0][0])
    assert "503" not in text_of(model.asked[0][0])


def test_failed_drafts_are_fixed_once() -> None:
    first = reply(
        draft("첫 화면"),
        draft("요금", "/pricing", "/pricing 본문"),
        draft("문서", "/docs", "본 적 없는 글"),
        said="처음에 낸 초안",
    )
    fixed = reply(draft("요금", "/pricing", "/pricing"), draft("문서", "/docs", "또 없는 글"))
    model = FakeDraftModel(first, fixed)
    result = run(model, verifier=FakeVerifier(Verification(passed=True), NOT_FOUND_STEP))

    assert len(model.asked) == 2
    question, answer, errors = model.asked[1]
    assert [question] == model.asked[0]
    assert answer == {"role": "assistant", "content": first.content}
    assert errors["role"] == "user"
    failed = material_of(errors)["failed"]
    assert [item["name"] for item in failed] == ["요금", "문서"]
    assert "was lost" in str(failed[0])
    assert "본 글이 아닙니다" in str(failed[1])
    assert [proposal.name for proposal in result.proposals] == ["첫 화면", "요금"]
    assert result.end_reason == EndReason.FINISHED


def test_a_repeated_draft_is_not_sent_back() -> None:
    model = FakeDraftModel(reply(draft("첫 화면"), draft("소개 문구")))
    result = run(model)

    assert material_of(model.asked[1][-1])["failed"] == []
    assert [proposal.name for proposal in result.proposals] == ["첫 화면"]


def test_what_no_draft_checked_is_asked_about_once() -> None:
    home = Screen("/", (heading("모니터링", "#hero"), link("요금제", "/pricing")), text="모니터링")
    pricing = Screen("/pricing", (heading("요금제", 'text="요금제"'),), text="9,900원")
    hero = propose("첫 화면", ("navigate", "/"), ("assert_element_exists", "1-1"))
    plans = propose("요금", ("navigate", "/pricing"), ("assert_element_exists", "2-1"))
    model = FakeDraftModel(reply(hero), reply(plans))
    result = run(model, explorer=FakeExplorer(home, pricing))

    assert len(model.asked) == 2
    assert material_of(model.asked[1][-1]) == {
        "failed": [],
        "left": [
            {"path": "/", "not_checked": {"1-2": "요금제"}},
            {"path": "/pricing", "not_checked_by_text": {"2-1": "요금제"}},
        ],
        "proposals_left": 4,
    }
    assert [proposal.name for proposal in result.proposals] == ["첫 화면", "요금"]
    assert result.end_reason == EndReason.FINISHED


def test_menus_beyond_the_limit_are_not_mentioned() -> None:
    """모델이 직접 누를 수 없으니 알려도 할 수 있는 일이 없다."""
    questions = tuple(toggle(f"질문 {number}", f"#q{number}") for number in range(9))
    opened = {question.selector: Screen("/") for question in questions if question.selector}
    model = FakeDraftModel()
    run(model, explorer=FakeExplorer(Screen("/", questions), clicks=opened))

    assert "질문 5" in text_of(model.asked[1][-1])
    assert "질문 6" not in text_of(model.asked[1][-1])


def test_there_is_no_second_question_when_everything_is_checked() -> None:
    hero = propose("첫 화면", ("navigate", "/"), ("assert_element_exists", "1-1"))
    model = FakeDraftModel(reply(hero))
    result = run(model, explorer=FakeExplorer(Screen("/", (heading("모니터링", "#hero"),))))

    assert len(model.asked) == 1
    assert (len(result.proposals), result.end_reason) == (1, EndReason.FINISHED)


@pytest.mark.parametrize(
    ("stop_reason", "end_reason"),
    [
        ("refusal", EndReason.MODEL_REFUSED),
        ("max_tokens", EndReason.MODEL_TRUNCATED),
        ("end_turn", EndReason.ERROR),
        ("pause_turn", EndReason.ERROR),
    ],
)
def test_abnormal_endings(stop_reason: str, end_reason: EndReason) -> None:
    unfinished = DraftReply(content=[], drafts=None, call=llm_call(stop_reason=stop_reason))
    result = run(FakeDraftModel(unfinished))

    assert result.end_reason == end_reason
    assert result.llm_calls == [llm_call(stop_reason=stop_reason)]


def test_proposals_survive_a_refused_second_call() -> None:
    refused = DraftReply(content=[], drafts=None, call=llm_call(stop_reason="refusal"))
    first = reply(draft("첫 화면"), draft("문서", "/docs", "본 적 없는 글"))
    result = run(FakeDraftModel(first, refused))

    assert result.end_reason == EndReason.MODEL_REFUSED
    assert [proposal.name for proposal in result.proposals] == ["첫 화면"]


def test_the_model_gets_all_the_time_that_is_left() -> None:
    # 모델은 초안을 한꺼번에 쓰느라 1분을 넘기기도 한다. 더 짧게 끊으면 느린 답이 오류가 된다.
    model, explorer = FakeDraftModel(reply()), FakeExplorer(HOME, *PAGES)
    run(model, explorer=explorer, seconds_left=lambda: 240 - 10 * len(explorer.asked))

    assert model.timeouts == [180, 180]


def test_links_are_judged_by_every_name_they_have() -> None:
    news = link("새 소식", "/news").model_copy(update={"label": "구독하기"})
    explorer = FakeExplorer(Screen("/", (news, link("요금제", "/pricing"))), *PAGES)
    result = run(FakeDraftModel(reply()), explorer=explorer)

    assert explorer.asked == ["/", "/pricing"]
    assert result.forbidden_attempts == 0
