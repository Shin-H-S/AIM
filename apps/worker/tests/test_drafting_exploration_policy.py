"""모델 주도 탐색(B): 대화가 어떻게 쌓이고, 모델의 답이 어떻게 다음 호출이 되는지."""

import copy
import json
import re
from itertools import pairwise
from typing import Any

import pytest
from aim_worker.scenario_drafting.draft_rules import ScenarioDraft
from aim_worker.scenario_drafting.llm_client import ModelReply, ToolUse
from aim_worker.scenario_drafting.policies import (
    EXPLORATION_SYSTEM_PROMPT,
    FIXED_SYSTEM_PROMPT,
    TOOL_DEFINITIONS,
    ExplorationPolicy,
)
from aim_worker.scenario_drafting.session import EndReason, ModelStoppedError
from aim_worker.scenario_drafting.toolbox import TOOL_NAMES, ToolCall, ToolResult
from anthropic import transform_schema
from anthropic.types import MessageParam, ToolParam
from drafting_fakes import llm_call

HOME = ToolResult(content={"page": {"path": "/", "title": "모니터링"}, "tool_calls_left": 29})
SEEN = ToolResult(content={"page": {"path": "/pricing"}, "tool_calls_left": 28})
REFUSED = ToolResult(content={"refused": "없는 참조 번호입니다."}, is_error=True)
OPEN = ToolUse(id="toolu_1", name="open_page", arguments={"path": "/pricing"})
CLICK = ToolUse(id="toolu_2", name="click", arguments={"ref": "2-1"})
FINISH = ToolUse(id="toolu_3", name="finish", arguments={"reason": "끝"})


def said(*uses: ToolUse, stop_reason: str = "tool_use") -> ModelReply:
    content: list[Any] = [{"type": "thinking", "thinking": "", "signature": "c2ln"}]
    content += [
        {"type": "tool_use", "id": use.id, "name": use.name, "input": use.arguments} for use in uses
    ]
    return ModelReply(content=content, tool_uses=uses, call=llm_call(stop_reason=stop_reason))


class FakeToolModel:
    def __init__(self, *replies: ModelReply) -> None:
        self.asked: list[list[MessageParam]] = []
        self.rules: list[tuple[str, list[ToolParam]]] = []
        self.timeouts: list[float] = []
        self._replies = iter(replies)

    def choose_tool(
        self,
        *,
        system: str,
        tools: list[ToolParam],
        messages: list[MessageParam],
        timeout_seconds: float,
    ) -> ModelReply:
        self.asked.append(copy.deepcopy(messages))
        self.rules.append((system, copy.deepcopy(tools)))
        self.timeouts.append(timeout_seconds)
        return next(self._replies)


def policy_with(model: FakeToolModel) -> ExplorationPolicy:
    return ExplorationPolicy(model, model_name="claude-test")


def results_in(message: MessageParam) -> list[Any]:
    content = message["content"]
    assert message["role"] == "user" and not isinstance(content, str)
    return list(content)


def test_first_message_carries_the_home_page() -> None:
    model = FakeToolModel(said(OPEN))
    policy = policy_with(model)
    call = policy.next_call(HOME, seconds_left=200)

    assert policy.name == "exploration:claude-test"
    assert call == ToolCall(name="open_page", arguments={"path": "/pricing"})
    (message,) = model.asked[0]
    assert message["role"] == "user"
    assert "모니터링" in str(message["content"])
    assert policy.llm_calls == [llm_call(stop_reason="tool_use")]


def test_history_is_only_appended() -> None:
    model = FakeToolModel(said(OPEN), said(CLICK), said(CLICK), said(OPEN), said(FINISH))
    policy = policy_with(model)
    for previous in (HOME, SEEN, REFUSED, SEEN, SEEN):
        policy.next_call(previous, seconds_left=200)

    for before, after in pairwise(model.asked):
        assert after[: len(before)] == before
        assert [message["role"] for message in after[len(before) :]] == ["assistant", "user"]
    assert model.asked[1][1]["content"] == said(OPEN).content
    assert model.rules == [(EXPLORATION_SYSTEM_PROMPT, TOOL_DEFINITIONS)] * 5


def test_only_the_first_of_several_tool_calls_runs() -> None:
    model = FakeToolModel(said(OPEN, CLICK, FINISH), said(FINISH))
    policy = policy_with(model)
    assert policy.next_call(HOME, seconds_left=200) == ToolCall(
        name="open_page", arguments={"path": "/pricing"}
    )
    policy.next_call(SEEN, seconds_left=200)

    results = results_in(model.asked[1][-1])
    assert [result["tool_use_id"] for result in results] == ["toolu_1", "toolu_2", "toolu_3"]
    assert [result["is_error"] for result in results] == [False, True, True]


def test_errors_go_back_as_errors() -> None:
    model = FakeToolModel(said(CLICK), said(FINISH))
    policy = policy_with(model)
    policy.next_call(HOME, seconds_left=200)
    policy.next_call(REFUSED, seconds_left=200)

    (result,) = results_in(model.asked[1][-1])
    assert (result["type"], result["is_error"]) == ("tool_result", True)
    assert json.loads(result["content"])["refused"] == "없는 참조 번호입니다."


def test_the_model_sees_how_much_is_left() -> None:
    model = FakeToolModel(said(OPEN), said(FINISH))
    policy = policy_with(model)
    policy.next_call(HOME, seconds_left=231.4)
    policy.next_call(SEEN, seconds_left=198.6)

    assert '"seconds_left": 231' in str(model.asked[0][0]["content"])
    (result,) = results_in(model.asked[1][-1])
    left = json.loads(result["content"])
    assert (left["tool_calls_left"], left["seconds_left"]) == (28, 199)


def test_the_model_may_stop_without_a_tool() -> None:
    policy = policy_with(FakeToolModel(said(stop_reason="end_turn")))

    assert policy.next_call(HOME, seconds_left=200) is None
    assert len(policy.llm_calls) == 1


@pytest.mark.parametrize(
    ("stop_reason", "end_reason"),
    [("refusal", EndReason.MODEL_REFUSED), ("max_tokens", EndReason.MODEL_TRUNCATED)],
)
def test_a_cut_off_tool_call_is_not_run(stop_reason: str, end_reason: EndReason) -> None:
    policy = policy_with(FakeToolModel(said(OPEN, stop_reason=stop_reason)))
    with pytest.raises(ModelStoppedError) as stopped:
        policy.next_call(HOME, seconds_left=200)

    assert stopped.value.reason == end_reason
    assert len(policy.llm_calls) == 1


@pytest.mark.parametrize("reply", [said(OPEN, stop_reason="pause_turn"), said()])
def test_other_stops_are_errors(reply: ModelReply) -> None:
    with pytest.raises(RuntimeError):
        policy_with(FakeToolModel(reply)).next_call(HOME, seconds_left=200)


def test_the_model_gets_all_the_time_that_is_left() -> None:
    model = FakeToolModel(said(OPEN), said(FINISH))
    policy = policy_with(model)
    policy.next_call(HOME, seconds_left=200)
    policy.next_call(SEEN, seconds_left=12)

    assert model.timeouts == [200, 12]


@pytest.mark.parametrize("prompt", [FIXED_SYSTEM_PROMPT, EXPLORATION_SYSTEM_PROMPT])
def test_marks_that_mean_nothing_by_themselves_are_explained(prompt: str) -> None:
    marks = {"guard_affected", "by_text", "is_open", "after_click"}
    marks |= {"left", "not_checked", "not_checked_by_text"}

    assert marks - set(re.findall("[a-z_]+", prompt)) == set()


def test_the_model_knows_that_the_first_finish_does_not_end() -> None:
    (description,) = [tool["description"] for tool in TOOL_DEFINITIONS if tool["name"] == "finish"]

    assert "다시 부르면" in description
    assert "not_pressed" in EXPLORATION_SYSTEM_PROMPT


def test_definitions_match_the_toolbox() -> None:
    by_name = {tool["name"]: tool for tool in TOOL_DEFINITIONS}

    assert tuple(by_name) == TOOL_NAMES
    assert all(tool["strict"] and tool["description"] for tool in TOOL_DEFINITIONS)
    assert by_name["propose_scenario"]["input_schema"] == transform_schema(ScenarioDraft)
