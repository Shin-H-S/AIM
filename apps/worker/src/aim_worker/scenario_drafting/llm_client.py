"""LLM 호출과 그 기록."""

from dataclasses import dataclass
from time import monotonic
from typing import Any, Literal, Protocol

from anthropic import (
    Anthropic,
    APIRequest,
    APIResponse,
    APITimeoutError,
    CallNext,
    transform_schema,
)
from anthropic.types import Message, MessageParam, ToolParam
from pydantic import BaseModel, ValidationError

from aim_worker.scenario_drafting.draft_rules import DraftList

MAX_OUTPUT_TOKENS = 16_000
Effort = Literal["low", "medium", "high", "xhigh", "max"]


class LlmCall(BaseModel, frozen=True):
    """호출 한 번에 든 것. 토큰 수는 응답에 적힌 그대로다."""

    model: str
    input_tokens: int  # 캐시를 거치지 않은 입력
    cache_write_tokens: int
    cache_read_tokens: int
    output_tokens: int
    latency_ms: int
    stop_reason: str

    @property
    def prompt_tokens(self) -> int:
        return self.input_tokens + self.cache_write_tokens + self.cache_read_tokens


@dataclass(frozen=True)
class ToolUse:
    id: str
    name: str
    arguments: dict[str, object]


@dataclass(frozen=True)
class ModelReply:
    content: list[Any]  # 다음 요청에 그대로 실어 보낼 답
    tool_uses: tuple[ToolUse, ...]
    call: LlmCall


@dataclass(frozen=True)
class DraftReply:
    content: list[Any]
    drafts: DraftList | None  # 답을 끝맺지 못했거나 초안의 모양이 아니면 None
    call: LlmCall


class DraftModel(Protocol):
    """초안을 한 번에 받는다."""

    def write_drafts(
        self, *, system: str, messages: list[MessageParam], timeout_seconds: float
    ) -> DraftReply: ...


class ToolModel(Protocol):
    """다음에 쓸 도구를 고르게 한다."""

    def choose_tool(
        self,
        *,
        system: str,
        tools: list[ToolParam],
        messages: list[MessageParam],
        timeout_seconds: float,
    ) -> ModelReply: ...


class AnthropicModel:
    """생각의 깊이는 effort로만 정한다. thinking과 temperature는 새 모델이 받지 않는다."""

    def __init__(self, client: Anthropic, *, model: str, effort: Effort) -> None:
        self._client = client.with_middleware(_wait_only_once)
        self._model = model
        self._effort: Effort = effort

    def write_drafts(
        self, *, system: str, messages: list[MessageParam], timeout_seconds: float
    ) -> DraftReply:
        started = monotonic()
        # messages.parse는 잘린 답에서 예외를 내므로, 왜 잘렸는지와 비용을 잃는다.
        message = self._client.messages.create(
            model=self._model,
            max_tokens=MAX_OUTPUT_TOKENS,
            system=system,
            messages=messages,
            output_config={
                "effort": self._effort,
                "format": {"type": "json_schema", "schema": transform_schema(DraftList)},
            },
            timeout=timeout_seconds,
        )
        return DraftReply(
            content=_content_of(message),
            drafts=_drafts_in(message),
            call=self._record(message, started),
        )

    def choose_tool(
        self,
        *,
        system: str,
        tools: list[ToolParam],
        messages: list[MessageParam],
        timeout_seconds: float,
    ) -> ModelReply:
        started = monotonic()
        message = self._client.messages.create(
            model=self._model,
            max_tokens=MAX_OUTPUT_TOKENS,
            system=system,
            messages=messages,
            tools=tools,
            # 새 모델은 도구를 강제하는 설정을 받지 않는다.
            tool_choice={"type": "auto", "disable_parallel_tool_use": True},
            cache_control={"type": "ephemeral"},
            output_config={"effort": self._effort},
            timeout=timeout_seconds,
        )
        return ModelReply(
            content=_content_of(message),
            tool_uses=tuple(
                ToolUse(id=block.id, name=block.name, arguments=block.input)
                for block in message.content
                if block.type == "tool_use"
            ),
            call=self._record(message, started),
        )

    def _record(self, message: Message, started: float) -> LlmCall:
        return LlmCall(
            model=self._model,
            input_tokens=message.usage.input_tokens,
            cache_write_tokens=message.usage.cache_creation_input_tokens or 0,
            cache_read_tokens=message.usage.cache_read_input_tokens or 0,
            output_tokens=message.usage.output_tokens,
            latency_ms=round((monotonic() - started) * 1000),
            stop_reason=message.stop_reason or "",
        )


def _wait_only_once(request: APIRequest, call_next: CallNext) -> APIResponse[Any]:
    """SDK의 재시도에서 시간 초과를 뺀다. 빼지 않으면 제한 시간을 처음부터 다시 기다린다."""
    try:
        return call_next(request)
    except APITimeoutError:
        # SDK는 원인(__cause__)까지 보고 다시 시도할지 정하므로 원인을 잇지 않는다.
        raise TimeoutError("The model did not answer in time.") from None


def _content_of(message: Message) -> list[Any]:
    return [block.to_dict(mode="json") for block in message.content]


def _drafts_in(message: Message) -> DraftList | None:
    text = "".join(block.text for block in message.content if block.type == "text")
    try:
        return DraftList.model_validate_json(text)
    except ValidationError:
        return None
