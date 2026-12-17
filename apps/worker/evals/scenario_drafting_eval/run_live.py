"""직접 운영하는 실제 사이트에서 세션을 하나 돌리고, 나온 제안을 운영의 실행기로 다시 돌린다.

    uv run python -m scenario_drafting_eval.run_live --url https://… --policy fixed \
        --model claude-haiku-5-5 --max-cost-usd 0.05 \
        --out artifacts/scenario-drafting/live/<이름>.json

LLM을 부르므로 돈이 든다. 둘러보는 동안은 읽기 전용이지만, 다시 돌릴 때는 저장된 시나리오와 같이
메서드 제한이 없다. 그래서 남의 사이트에는 쓰지 않는다.
"""

import argparse
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from aim_api.models.scenario import TestStep
from aim_api.schemas.scenario import TestScenarioCreate
from aim_api.url_validation import UrlValidationError, validate_service_url
from aim_worker.playwright_runner import ScenarioExecutionResult, run_playwright_scenario
from aim_worker.scenario_drafting.llm_client import LlmCall
from aim_worker.scenario_drafting.session import (
    EndReason,
    ModelStoppedError,
    Policy,
    SessionResult,
    draft_scenarios,
)
from aim_worker.scenario_drafting.steps import one_line_error, to_test_steps
from aim_worker.scenario_drafting.toolbox import SessionLimits, ToolCall, ToolResult
from pydantic import BaseModel

from scenario_drafting_eval.costs import PRICES, cost_usd
from scenario_drafting_eval.run_sessions import (
    DEFAULT_PROMPTS,
    SessionConfig,
    describe,
    open_client,
    policy_for,
    prompt_digest,
)

RERUNS = 3
RunScenario = Callable[[Sequence[TestStep]], ScenarioExecutionResult]


class Rerun(BaseModel, frozen=True):
    """제안 하나를 운영의 실행기로 RERUNS번 다시 돌린 결과."""

    name: str
    passes: int
    failures: list[str]


class LiveRun(BaseModel, frozen=True):
    service_url: str
    config: SessionConfig
    result: SessionResult
    cost_usd: float
    reruns: list[Rerun]


class CostCapped:
    """쓴 돈이 상한에 닿으면 세션을 끝내는 정책. 부르기 전에만 보므로 호출 하나만큼 넘을 수 있다."""

    def __init__(self, policy: Policy, *, max_cost_usd: float) -> None:
        self._policy = policy
        self._max_cost_usd = max_cost_usd

    @property
    def name(self) -> str:
        return self._policy.name

    @property
    def llm_calls(self) -> Sequence[LlmCall]:
        return self._policy.llm_calls

    def next_call(self, previous: ToolResult, *, seconds_left: float) -> ToolCall | None:
        if cost_usd(self.llm_calls) >= self._max_cost_usd:
            raise ModelStoppedError(EndReason.TOKEN_LIMIT)
        return self._policy.next_call(previous, seconds_left=seconds_left)


def run_again(scenario: TestScenarioCreate, run_scenario: RunScenario) -> Rerun:
    steps = to_test_steps(scenario)
    failures = [
        failure for _ in range(RERUNS) if (failure := _failure_of(run_scenario, steps)) is not None
    ]
    return Rerun(name=scenario.name, passes=RERUNS - len(failures), failures=failures)


def _failure_of(run_scenario: RunScenario, steps: Sequence[TestStep]) -> str | None:
    try:
        outcome = run_scenario(steps)
    except Exception as crash:
        return one_line_error(f"{type(crash).__name__}: {crash}")
    return None if outcome.is_successful else outcome.failure_reason or "이유를 남기지 않은 실패"


def render(live: LiveRun) -> str:
    lines = [describe(live.service_url, live.result, live.cost_usd)]
    for scenario, rerun in zip(live.result.proposals, live.reruns, strict=True):
        lines += ["", f"{rerun.name}: {rerun.passes}/{RERUNS}"]
        for step in scenario.steps:
            details = [part for part in (step.target, step.value) if part]
            lines.append(f"  - {' '.join([step.action.value, *details])}")
        lines += [f"  실패: {failure}" for failure in rerun.failures]
    return "\n".join(lines)


def _parse(arguments: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run one drafting session on a site you operate.")
    parser.add_argument("--url", required=True)
    parser.add_argument("--policy", required=True, choices=list(DEFAULT_PROMPTS))
    parser.add_argument("--model", required=True, choices=list(PRICES))
    parser.add_argument("--max-cost-usd", required=True, type=float)
    parser.add_argument("--out", required=True, type=Path, help="JSON file to write")
    options = parser.parse_args(arguments)
    try:
        validate_service_url(options.url)
    except UrlValidationError as error:
        parser.error(f"--url: {error}")
    if options.out.exists():
        parser.error(f"--out: {options.out} already exists")
    return options


def main(
    arguments: Sequence[str] | None = None,
    *,
    draft: Callable[..., SessionResult] = draft_scenarios,
    run_scenario: RunScenario = run_playwright_scenario,
) -> int:
    options = _parse(arguments)
    prompt = DEFAULT_PROMPTS[options.policy]
    config = SessionConfig(
        policy=options.policy,
        model=options.model,
        effort="medium",
        prompt_digest=prompt_digest(prompt),
        limits=SessionLimits(),
    )
    policy = policy_for(config, service_url=options.url, system_prompt=prompt, client=open_client())
    # 세션에는 돈이 든다. 적을 자리부터 잡고, 다시 돌리다가 멈춰도 남도록 세션을 먼저 적는다.
    options.out.parent.mkdir(parents=True, exist_ok=True)
    options.out.touch()
    result = draft(
        service_url=options.url,
        policy=CostCapped(policy, max_cost_usd=options.max_cost_usd),
        limits=config.limits,
    )
    live = LiveRun(
        service_url=options.url,
        config=config,
        result=result,
        cost_usd=cost_usd(result.llm_calls),
        reruns=[],
    )
    options.out.write_text(live.model_dump_json(indent=2), encoding="utf-8")
    reruns = [run_again(scenario, run_scenario) for scenario in result.proposals]
    live = live.model_copy(update={"reruns": reruns})
    options.out.write_text(live.model_dump_json(indent=2), encoding="utf-8")
    print(render(live))
    return 1 if result.end_reason == EndReason.ERROR else 0


if __name__ == "__main__":
    sys.exit(main())
