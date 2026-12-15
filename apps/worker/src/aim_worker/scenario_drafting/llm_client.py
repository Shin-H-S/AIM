"""LLM 호출과 그 기록."""

from pydantic import BaseModel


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
