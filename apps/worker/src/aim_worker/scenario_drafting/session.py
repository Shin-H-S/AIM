"""세션 하나: 홈을 열고, 정책이 고른 도구를 상한 안에서 차례로 부른다.

어떻게 끝나든 그때까지 통과한 제안과 기록이 남는다.
"""

import logging
import traceback
from collections.abc import Callable, Sequence
from enum import StrEnum
from time import monotonic
from typing import Protocol

from aim_api.schemas.scenario import TestScenarioCreate
from aim_api.url_validation import AddressResolver, validate_service_url
from playwright.sync_api import sync_playwright
from pydantic import BaseModel

from aim_worker.browser_egress import Connector, start_connecting
from aim_worker.playwright_runner import launch_browser, mask_secret_values
from aim_worker.scenario_drafting.llm_client import LlmCall
from aim_worker.scenario_drafting.page_summary import path_in_site
from aim_worker.scenario_drafting.request_guard import ReadOnlyEgress, open_guarded_page
from aim_worker.scenario_drafting.site_explorer import SiteExplorer
from aim_worker.scenario_drafting.steps import one_line_error
from aim_worker.scenario_drafting.toolbox import (
    BrowserToolbox,
    SessionDiagnostics,
    SessionLimits,
    ToolCall,
    ToolResult,
)
from aim_worker.scenario_drafting.verification import DraftVerifier

logger = logging.getLogger(__name__)

# 브라우저가 죽으면 도구의 결과가 없다. 무엇을 하다 그랬는지는 기록에 남긴다.
CRASHED = ToolResult(content={"crashed": True}, is_error=True)


class EndReason(StrEnum):
    FINISHED = "finished"
    HOME_UNAVAILABLE = "home_unavailable"
    TOOL_CALL_LIMIT = "tool_call_limit"
    TIME_LIMIT = "time_limit"
    PROPOSAL_LIMIT = "proposal_limit"
    TOKEN_LIMIT = "token_limit"
    MODEL_REFUSED = "model_refused"
    MODEL_TRUNCATED = "model_truncated"
    ERROR = "error"


class ModelStoppedError(Exception):
    """모델이 답을 끝맺지 못해 정책이 더 나아갈 수 없다."""

    def __init__(self, reason: EndReason) -> None:
        super().__init__(reason.value)
        self.reason = reason


class Policy(Protocol):
    """다음에 어느 도구를 부를지 정한다."""

    @property
    def name(self) -> str: ...

    @property
    def llm_calls(self) -> Sequence[LlmCall]: ...

    def next_call(self, previous: ToolResult, *, seconds_left: float) -> ToolCall | None:
        """앞 도구의 결과를 보고 정한다. 더 할 일이 없으면 None이다.

        남은 시간 안에 정하지 못하면 TimeoutError를 낸다.
        """


class TraceEntry(BaseModel, frozen=True):
    call: ToolCall
    result: ToolResult
    seconds: float


class SessionResult(BaseModel, frozen=True):
    policy: str
    end_reason: EndReason
    error: str | None = None
    seconds: float
    proposals: list[TestScenarioCreate] = []
    trace: list[TraceEntry] = []
    llm_calls: list[LlmCall] = []
    forbidden_attempts: int = 0
    diagnostics: SessionDiagnostics = SessionDiagnostics()


def home_path_of(service_url: str) -> str:
    return path_in_site(service_url, page_url=service_url) or "/"


def draft_scenarios(
    *,
    service_url: str,
    policy: Policy,
    limits: SessionLimits,
    resolver: AddressResolver | None = None,
    connect: Connector = start_connecting,
) -> SessionResult:
    """브라우저를 띄워 세션 하나를 돌린다. 예외를 던지지 않는다."""
    deadline = monotonic() + limits.seconds

    def seconds_left() -> float:
        return deadline - monotonic()

    result: SessionResult | None = None
    try:
        validate_service_url(service_url, resolver=resolver)
        with (
            ReadOnlyEgress(resolver=resolver, connect=connect) as egress,
            sync_playwright() as playwright,
        ):
            browser = launch_browser(playwright, egress)
            try:
                page, guard = open_guarded_page(browser, service_url=service_url)
                toolbox = BrowserToolbox(
                    explorer=SiteExplorer(
                        page,
                        guard,
                        service_url=service_url,
                        restore_error_text=egress.restore_error_text,
                    ),
                    verify=DraftVerifier(
                        browser=browser,
                        service_url=service_url,
                        resolver=resolver,
                        restore_error_text=egress.restore_error_text,
                        seconds_left=seconds_left,
                        runs=limits.verification_runs,
                    ),
                    service_url=service_url,
                    limits=limits,
                )
                result = run_session(
                    policy,
                    toolbox,
                    home_path=home_path_of(service_url),
                    limits=limits,
                    seconds_left=seconds_left,
                )
            finally:
                browser.close()
    except Exception as failure:
        error = _record_failure(failure)
        # 세션이 끝난 뒤 브라우저를 닫다가 난 오류라면 결과는 그대로 쓴다.
        if result is None:
            result = SessionResult(
                policy=policy.name,
                end_reason=EndReason.ERROR,
                error=error,
                seconds=limits.seconds - seconds_left(),
            )
    return result


def run_session(
    policy: Policy,
    toolbox: BrowserToolbox,
    *,
    home_path: str,
    limits: SessionLimits,
    seconds_left: Callable[[], float],
) -> SessionResult:
    trace: list[TraceEntry] = []

    def use(call: ToolCall) -> ToolResult:
        before = seconds_left()
        result = CRASHED
        try:
            result = toolbox.call(call)
        finally:
            trace.append(TraceEntry(call=call, result=result, seconds=before - seconds_left()))
        return result

    def drive() -> EndReason:
        previous = use(ToolCall(name="open_page", arguments={"path": home_path}))
        if previous.is_error:
            return EndReason.HOME_UNAVAILABLE
        while (limit := _reached_limit(policy, toolbox, limits, seconds_left())) is None:
            call = policy.next_call(previous, seconds_left=seconds_left())
            if call is None:
                return EndReason.FINISHED
            previous = use(call)
            if previous.content.get("finished"):
                return EndReason.FINISHED
        return limit

    error = None
    try:
        end_reason = drive()
    except ModelStoppedError as stopped:
        end_reason = stopped.reason
    except TimeoutError:
        end_reason = EndReason.TIME_LIMIT
    except Exception as failure:
        end_reason, error = EndReason.ERROR, _record_failure(failure)
    return SessionResult(
        policy=policy.name,
        end_reason=end_reason,
        error=error,
        seconds=limits.seconds - seconds_left(),
        proposals=toolbox.proposals,
        trace=trace,
        llm_calls=list(policy.llm_calls),
        forbidden_attempts=toolbox.forbidden_attempts,
        diagnostics=toolbox.diagnostics(),
    )


def _reached_limit(
    policy: Policy, toolbox: BrowserToolbox, limits: SessionLimits, seconds_left: float
) -> EndReason | None:
    if len(toolbox.proposals) >= limits.proposals:
        return EndReason.PROPOSAL_LIMIT
    if toolbox.calls_made >= limits.tool_calls:
        return EndReason.TOOL_CALL_LIMIT
    if seconds_left <= 0:
        return EndReason.TIME_LIMIT
    if sum(call.prompt_tokens for call in policy.llm_calls) >= limits.input_tokens:
        return EndReason.TOKEN_LIMIT
    return None


def _record_failure(failure: Exception) -> str:
    """로그에는 전부, 결과에는 첫 줄만 남긴다. 오류 글에는 사이트의 주소나 HTML이 섞여 있다."""
    details = "".join(traceback.format_exception(failure))
    logger.error("Scenario drafting session failed.\n%s", mask_secret_values(details))
    return one_line_error(f"{type(failure).__name__}: {failure}")
