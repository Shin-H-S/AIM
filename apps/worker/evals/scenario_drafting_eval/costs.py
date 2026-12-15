"""LLM 호출의 값. 2026-11-03 문서의 정가다. 새 모델은 여기에 더한 뒤에 쓴다."""

from collections.abc import Iterable
from dataclasses import dataclass

from aim_worker.scenario_drafting.llm_client import LlmCall

HAIKU = "claude-haiku-5-5"
# Haiku 5.5는 프롬프트가 이보다 긴 호출을 통째로 다섯 배로 받는다.
HAIKU_LONG_PROMPT_TOKENS = 100_000
HAIKU_LONG_PROMPT_FACTOR = 5


class UnknownModelError(Exception):
    """값을 모르는 모델. 비용 상한을 지킬 수 없어 부르지 않는다."""


@dataclass(frozen=True)
class Price:
    """백만 토큰의 값(USD)."""

    fresh_input: float
    output: float
    cache_read: float
    cache_write: float


PRICES = {
    "claude-opus-5-5": Price(fresh_input=4, output=20, cache_read=0.20, cache_write=5),
    "claude-sonnet-5-5": Price(fresh_input=2, output=10, cache_read=0.10, cache_write=2.5),
    HAIKU: Price(fresh_input=0.10, output=0.50, cache_read=0.01, cache_write=0.125),
}


def price_of(model: str) -> Price:
    if model not in PRICES:
        raise UnknownModelError(f"{model}의 값을 모릅니다. 아는 모델: {', '.join(PRICES)}")
    return PRICES[model]


def cost_usd(calls: Iterable[LlmCall]) -> float:
    return sum(_cost_of(call) for call in calls)


def _cost_of(call: LlmCall) -> float:
    price = price_of(call.model)
    cost = (
        call.input_tokens * price.fresh_input
        + call.output_tokens * price.output
        + call.cache_read_tokens * price.cache_read
        + call.cache_write_tokens * price.cache_write
    ) / 1_000_000
    is_long = call.model == HAIKU and call.prompt_tokens > HAIKU_LONG_PROMPT_TOKENS
    return cost * HAIKU_LONG_PROMPT_FACTOR if is_long else cost
