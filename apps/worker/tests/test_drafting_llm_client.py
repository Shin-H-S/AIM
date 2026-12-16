"""LLM에 보내는 요청의 모양과, 답에서 남기는 것. 네트워크는 쓰지 않는다."""

import json
from typing import Any

import httpx
import pytest
from aim_worker.scenario_drafting.draft_rules import DraftList
from aim_worker.scenario_drafting.llm_client import AnthropicModel, LlmCall, ToolUse
from anthropic import Anthropic, transform_schema
from anthropic.types import MessageParam, ToolParam

THINKING: dict[str, Any] = {
    "type": "thinking",
    "thinking": "",
    "signature": "c2lnbmF0dXJl",
}
DRAFTS = {
    "drafts": [
        {
            "name": "첫 화면",
            "reason": "가장 많이 보는 화면이다",
            "steps": [{"action": "navigate", "value": "/"}],
        }
    ]
}
QUESTION: list[MessageParam] = [{"role": "user", "content": "초안을 만드세요."}]
TOOLS: list[ToolParam] = [{"name": "finish", "input_schema": {"type": "object"}, "strict": True}]


def text(content: str) -> dict[str, Any]:
    return {"type": "text", "text": content}


def tool_use(number: int, name: str, **arguments: object) -> dict[str, Any]:
    return {"type": "tool_use", "id": f"toolu_{number}", "name": name, "input": arguments}


class FakeApi:
    """정해 둔 답(내용과 종료 사유, 응답, 또는 시간 초과)을 차례로 주고 받은 요청을 적어 둔다."""

    def __init__(
        self, *answers: tuple[list[dict[str, Any]], str] | httpx.Response | httpx.ReadTimeout
    ) -> None:
        self.bodies: list[dict[str, Any]] = []
        self.timeouts: list[float] = []
        self._answers = iter(answers)
        client = Anthropic(
            api_key="test",
            max_retries=1,
            http_client=httpx.Client(transport=httpx.MockTransport(self._answer)),
        )
        self.model = AnthropicModel(client, model="claude-test", effort="medium")

    def _answer(self, request: httpx.Request) -> httpx.Response:
        self.bodies.append(json.loads(request.content))
        self.timeouts.append(request.extensions["timeout"]["read"])
        answer = next(self._answers)
        if isinstance(answer, httpx.ReadTimeout):
            raise answer
        if isinstance(answer, httpx.Response):
            return answer
        content, stop_reason = answer
        return httpx.Response(
            200,
            json={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "claude-test",
                "content": content,
                "stop_reason": stop_reason,
                "stop_sequence": None,
                "usage": {
                    "input_tokens": 11,
                    "cache_creation_input_tokens": 22,
                    "cache_read_input_tokens": 33,
                    "output_tokens": 44,
                },
            },
        )


def test_a_drafting_request_sends_only_what_it_needs() -> None:
    api = FakeApi(([THINKING, text(json.dumps(DRAFTS))], "end_turn"))
    reply = api.model.write_drafts(system="규칙", messages=QUESTION, timeout_seconds=12)

    assert api.bodies == [
        {
            "model": "claude-test",
            "max_tokens": 16_000,
            "system": "규칙",
            "messages": QUESTION,
            "output_config": {
                "effort": "medium",
                "format": {"type": "json_schema", "schema": transform_schema(DraftList)},
            },
        }
    ]
    assert api.timeouts == [12]
    assert reply.drafts == DraftList.model_validate(DRAFTS)


def test_a_tool_request_sends_only_what_it_needs() -> None:
    api = FakeApi(([THINKING, tool_use(1, "finish", reason="끝")], "tool_use"))
    reply = api.model.choose_tool(system="규칙", tools=TOOLS, messages=QUESTION, timeout_seconds=90)

    assert api.bodies == [
        {
            "model": "claude-test",
            "max_tokens": 16_000,
            "system": "규칙",
            "messages": QUESTION,
            "tools": TOOLS,
            "tool_choice": {"type": "auto", "disable_parallel_tool_use": True},
            "cache_control": {"type": "ephemeral"},
            "output_config": {"effort": "medium"},
        }
    ]
    assert api.timeouts == [90]
    assert reply.tool_uses == (ToolUse(id="toolu_1", name="finish", arguments={"reason": "끝"}),)


def test_every_token_is_written_down() -> None:
    api = FakeApi(([text("끝")], "end_turn"))
    call = api.model.choose_tool(system="", tools=TOOLS, messages=QUESTION, timeout_seconds=90).call

    assert call == LlmCall(
        model="claude-test",
        input_tokens=11,
        cache_write_tokens=22,
        cache_read_tokens=33,
        output_tokens=44,
        latency_ms=call.latency_ms,
        stop_reason="end_turn",
    )
    assert call.latency_ms >= 0


def test_what_the_model_said_goes_back_unchanged() -> None:
    # 생각 블록은 한 글자라도 달라지면 API가 거절한다. SDK가 모르는 새 블록도 그대로 돌려보낸다.
    said = [THINKING, {"type": "brand_new", "data": {"n": 1}}, tool_use(1, "finish", reason="끝")]
    api = FakeApi((said, "tool_use"), ([text("끝")], "end_turn"))
    first = api.model.choose_tool(system="", tools=TOOLS, messages=QUESTION, timeout_seconds=90)
    history: list[MessageParam] = [*QUESTION, {"role": "assistant", "content": first.content}]
    api.model.choose_tool(system="", tools=TOOLS, messages=history, timeout_seconds=90)

    assert api.bodies[1]["messages"] == [*QUESTION, {"role": "assistant", "content": said}]


@pytest.mark.parametrize(
    ("content", "stop_reason"),
    [
        ([THINKING, text('{"drafts": [{"name": "첫')], "max_tokens"),
        ([], "refusal"),
        ([text("초안을 만들 수 없습니다.")], "end_turn"),
    ],
)
def test_an_answer_without_drafts_still_leaves_its_cost(
    content: list[dict[str, Any]], stop_reason: str
) -> None:
    api = FakeApi((content, stop_reason))
    reply = api.model.write_drafts(system="", messages=QUESTION, timeout_seconds=90)

    assert reply.drafts is None
    assert (reply.call.stop_reason, reply.call.output_tokens) == (stop_reason, 44)


def test_a_busy_api_is_asked_again() -> None:
    busy = httpx.Response(529, headers={"retry-after-ms": "1"})
    api = FakeApi(busy, ([text("끝")], "end_turn"))
    reply = api.model.choose_tool(system="", tools=TOOLS, messages=QUESTION, timeout_seconds=90)

    assert reply.call.stop_reason == "end_turn"


def test_a_silent_api_is_waited_for_once() -> None:
    # 다시 시도하면 제한 시간이 처음부터 다시 흘러 세션의 시간 상한을 훌쩍 넘긴다.
    api = FakeApi(httpx.ReadTimeout(""), ([text("끝")], "end_turn"))
    with pytest.raises(TimeoutError):
        api.model.choose_tool(system="", tools=TOOLS, messages=QUESTION, timeout_seconds=90)

    assert api.timeouts == [90]


def test_tool_uses_keep_their_order() -> None:
    said = [tool_use(1, "click", ref="1-1"), text("그리고"), tool_use(2, "finish", reason="끝")]
    api = FakeApi((said, "tool_use"))
    reply = api.model.choose_tool(system="", tools=TOOLS, messages=QUESTION, timeout_seconds=90)

    assert [use.name for use in reply.tool_uses] == ["click", "finish"]
