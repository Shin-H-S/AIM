"""고정 절차(A): 무엇을 열고, 한 번에 무엇을 묻고, 떨어진 초안을 어떻게 한 번 고치는지."""

import copy
from collections.abc import Callable

import pytest
from aim_worker.scenario_drafting.draft_rules import DraftList
from aim_worker.scenario_drafting.llm_client import DraftReply
from aim_worker.scenario_drafting.page_summary import PageElement
from aim_worker.scenario_drafting.policies import FixedPolicy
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
    heading,
    link,
    llm_call,
    propose,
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
    """정해 둔 답을 차례로 낸다. 답이 떨어진 뒤에 부르면 StopIteration이 난다."""

    def __init__(self, *replies: DraftReply) -> None:
        self.asked: list[list[MessageParam]] = []
        self.timeouts: list[float] = []
        self._replies = iter(replies)

    def write_drafts(
        self, *, system: str, messages: list[MessageParam], timeout_seconds: float
    ) -> DraftReply:
        self.asked.append(copy.deepcopy(messages))
        self.timeouts.append(timeout_seconds)
        return next(self._replies)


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


def test_opens_at_most_five_links_in_page_order() -> None:
    explorer = FakeExplorer(HOME, *PAGES)
    result = run(FakeDraftModel(reply()), explorer=explorer)

    assert (result.policy, result.end_reason) == ("fixed:claude-test", EndReason.FINISHED)
    assert explorer.asked == ["/", "/pricing", "/docs", "/about", "/blog", "/team"]
    assert result.forbidden_attempts == 0


def test_all_summaries_go_into_one_call() -> None:
    model = FakeDraftModel(reply(draft("첫 화면")))
    result = run(model)

    assert len(model.asked) == len(result.llm_calls) == 1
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
    assert all(text in text_of(errors) for text in ("요금", "was lost", "문서", "본 글이 아닙니다"))
    assert "첫 화면" not in text_of(errors)
    assert [proposal.name for proposal in result.proposals] == ["첫 화면", "요금"]
    assert result.end_reason == EndReason.FINISHED


def test_a_repeated_draft_is_not_worth_another_call() -> None:
    model = FakeDraftModel(reply(draft("첫 화면"), draft("소개 문구")))
    result = run(model)

    assert len(model.asked) == 1
    assert [proposal.name for proposal in result.proposals] == ["첫 화면"]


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


@pytest.mark.parametrize(("seconds_left", "timeout"), [(200, 90), (12, 12)])
def test_timeout_is_capped(seconds_left: float, timeout: float) -> None:
    model = FakeDraftModel(reply())
    run(model, seconds_left=lambda: seconds_left)

    assert model.timeouts == [timeout]


def test_timeout_follows_the_clock() -> None:
    model, explorer = FakeDraftModel(reply()), FakeExplorer(HOME, *PAGES)
    run(model, explorer=explorer, seconds_left=lambda: 80 - 10 * len(explorer.asked))

    assert model.timeouts == [20]


def test_links_are_judged_by_every_name_they_have() -> None:
    news = link("새 소식", "/news").model_copy(update={"label": "구독하기"})
    explorer = FakeExplorer(Screen("/", (news, link("요금제", "/pricing"))), *PAGES)
    result = run(FakeDraftModel(reply()), explorer=explorer)

    assert explorer.asked == ["/", "/pricing"]
    assert result.forbidden_attempts == 0
