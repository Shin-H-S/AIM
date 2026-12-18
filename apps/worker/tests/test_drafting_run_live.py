"""실제 사이트에서 한 번 돌리는 명령: 다시 돌려 세기, 기록, 거절. 브라우저와 LLM은 쓰지 않는다."""

from collections.abc import Callable, Iterable, Sequence
from pathlib import Path

import pytest
from aim_api.models.scenario import TestStep
from aim_api.schemas import scenario as schema
from aim_worker.playwright_runner import ScenarioExecutionResult
from aim_worker.scenario_drafting.llm_client import LlmCall
from aim_worker.scenario_drafting.session import (
    EndReason,
    ModelStoppedError,
    Policy,
    SessionResult,
)
from aim_worker.scenario_drafting.toolbox import SessionLimits, ToolResult
from drafting_fakes import ScriptedPolicy, finish
from scenario_drafting_eval import run_live
from scenario_drafting_eval.run_live import CostCapped, LiveRun

HAIKU = "claude-haiku-5-5"
# 이름을 풀 일이 없도록 공인 주소를 바로 적었다. 세션이 가짜라 접속하지는 않는다.
SITE = "https://93.184.216.34/"
NOTHING = ToolResult(content={})


def scenario(name: str) -> schema.TestScenarioCreate:
    steps = [
        schema.TestStepCreate(action=schema.TestStepAction.NAVIGATE, target=SITE),
        schema.TestStepCreate(
            action=schema.TestStepAction.ASSERT_TEXT_EXISTS, target=None, value=name
        ),
    ]
    return schema.TestScenarioCreate(name=name, steps=steps)


def llm_call(*, output_tokens: int) -> LlmCall:
    return LlmCall(
        model=HAIKU,
        input_tokens=0,
        cache_write_tokens=0,
        cache_read_tokens=0,
        output_tokens=output_tokens,
        latency_ms=1,
        stop_reason="end_turn",
    )


class FakeDraft:
    """둘러보지 않고 정해 둔 제안을 내는 세션. 한 번에 $0.01이 든다."""

    def __init__(
        self, *names: str, end_reason: EndReason = EndReason.FINISHED, error: str | None = None
    ) -> None:
        self.service_urls: list[str] = []
        self.policies: list[Policy] = []
        self.limits: list[SessionLimits] = []
        self._names = names
        self._end_reason = end_reason
        self._error = error

    def __call__(self, *, service_url: str, policy: Policy, limits: SessionLimits) -> SessionResult:
        self.service_urls.append(service_url)
        self.policies.append(policy)
        self.limits.append(limits)
        return SessionResult(
            policy=policy.name,
            end_reason=self._end_reason,
            error=self._error,
            seconds=12,
            proposals=[scenario(name) for name in self._names],
            llm_calls=[llm_call(output_tokens=20_000)],
        )


class FakeRunner:
    """운영의 실행기 대신 답한다. 이름마다 차례대로 쓸 답을 주면, 떨어진 뒤로는 통과시킨다."""

    def __init__(self, answers: dict[str, Iterable[str | Exception | None]] | None = None) -> None:
        self.ran: list[str] = []
        self._answers = {name: iter(lines) for name, lines in (answers or {}).items()}

    def __call__(self, steps: Sequence[TestStep]) -> ScenarioExecutionResult:
        assert [step.step_order for step in steps] == [1, 2]
        name = steps[-1].value or ""
        self.ran.append(name)
        answer = next(self._answers.get(name, iter(())), None)
        if isinstance(answer, Exception):
            raise answer
        return ScenarioExecutionResult(
            is_successful=answer is None,
            failure_reason=answer,
            step_results=[],
            console_errors=[],
            network_failures=[],
        )


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env.eval").write_text(
        "AIM_EVAL_ANTHROPIC_API_KEY=sk-ant-eval-only\n", encoding="utf-8"
    )
    return tmp_path


def command(*extra: str) -> list[str]:
    required = ["--url", SITE, "--policy", "fixed", "--model", HAIKU, "--max-cost-usd", "0.05"]
    return [*required, "--out", "live/site.json", *extra]


def recorded(folder: Path) -> LiveRun:
    return LiveRun.model_validate_json((folder / "live" / "site.json").read_bytes())


def test_every_proposal_runs_three_times_the_way_it_would_be_saved(
    folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    draft = FakeDraft("홈", "요금제")
    runner = FakeRunner({"요금제": [None, "Step 2 failed: text not found", None]})
    assert run_live.main(command(), draft=draft, run_scenario=runner) == 0

    assert draft.service_urls == [SITE]
    assert runner.ran == ["홈"] * 3 + ["요금제"] * 3
    live = recorded(folder)
    assert [(rerun.name, rerun.passes) for rerun in live.reruns] == [("홈", 3), ("요금제", 2)]
    assert live.reruns[1].failures == ["Step 2 failed: text not found"]
    assert live.result.proposals == [scenario("홈"), scenario("요금제")]
    assert live.cost_usd == pytest.approx(0.01)
    assert (live.config.policy, live.config.model) == ("fixed", HAIKU)
    assert live.config.limits == draft.limits[0] == SessionLimits()

    printed = capsys.readouterr().out
    assert "홈: 3/3" in printed
    assert "요금제: 2/3" in printed
    assert "Step 2 failed: text not found" in printed


def test_without_proposals_only_the_reason_is_reported(
    folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    runner = FakeRunner()
    draft = FakeDraft(end_reason=EndReason.HOME_UNAVAILABLE)
    assert run_live.main(command(), draft=draft, run_scenario=runner) == 0

    assert runner.ran == []
    assert recorded(folder).reruns == []
    assert "home_unavailable, 제안 0건" in capsys.readouterr().out


def test_a_session_that_broke_is_reported_as_such(
    folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    draft = FakeDraft(end_reason=EndReason.ERROR, error="AuthenticationError: 401")
    assert run_live.main(command(), draft=draft, run_scenario=FakeRunner()) == 1

    assert recorded(folder).result.error == "AuthenticationError: 401"
    assert "AuthenticationError: 401" in capsys.readouterr().out


def test_a_crash_while_running_again_is_a_failed_run(folder: Path) -> None:
    # 운영에서도 실행기의 예외는 실패로 남는다. 여기서 멈추면 돈을 낸 세션의 기록까지 잃는다.
    runner = FakeRunner({"홈": [RuntimeError("Browser closed\n<html>…</html>")]})
    run_live.main(command(), draft=FakeDraft("홈"), run_scenario=runner)

    (rerun,) = recorded(folder).reruns
    assert (rerun.passes, rerun.failures) == (2, ["RuntimeError: Browser closed"])


@pytest.mark.parametrize(
    ("refused", "why"),
    [
        (("--url", "http://127.0.0.1/"), "non-public"),
        (("--url", "http://localhost/"), "not allowed"),
        (("--model", "claude-unheard-of"), "claude-unheard-of"),
    ],
)
def test_nothing_starts_when_the_request_is_refused(
    folder: Path, capsys: pytest.CaptureFixture[str], refused: tuple[str, str], why: str
) -> None:
    draft = FakeDraft("홈")
    with pytest.raises(SystemExit):
        run_live.main(command(*refused), draft=draft, run_scenario=FakeRunner())

    assert why in capsys.readouterr().err
    assert draft.service_urls == []
    assert not (folder / "live").exists()


def test_the_session_is_recorded_before_anything_runs_again(folder: Path) -> None:
    """세션에는 돈이 들었다. 다시 돌리다가 멈춰도 그 기록은 남아야 한다."""

    def stop(steps: Sequence[TestStep]) -> ScenarioExecutionResult:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run_live.main(command(), draft=FakeDraft("홈"), run_scenario=stop)

    live = recorded(folder)
    assert (live.result.proposals, live.reruns) == ([scenario("홈")], [])


def test_nothing_is_paid_for_when_there_is_no_place_for_the_record(folder: Path) -> None:
    (folder / "live").write_text("폴더가 아니라 파일이다", encoding="utf-8")
    draft = FakeDraft("홈")
    with pytest.raises(FileExistsError):
        run_live.main(command(), draft=draft, run_scenario=FakeRunner())

    assert draft.service_urls == []


def test_an_earlier_record_is_kept(folder: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run_live.main(command(), draft=FakeDraft("홈"), run_scenario=FakeRunner())
    before = recorded(folder)
    again = FakeDraft("다른 제안")
    with pytest.raises(SystemExit):
        run_live.main(command(), draft=again, run_scenario=FakeRunner())

    assert "site.json" in capsys.readouterr().err
    assert again.service_urls == []
    assert recorded(folder) == before


def test_a_session_ends_once_it_has_cost_too_much() -> None:
    paid = [llm_call(output_tokens=10_000)]  # $0.005
    policy = CostCapped(ScriptedPolicy(finish(), finish(), llm_calls=paid), max_cost_usd=0.01)
    assert policy.next_call(NOTHING, seconds_left=60) == finish()

    paid.append(llm_call(output_tokens=10_000))
    assert ended_by(lambda: policy.next_call(NOTHING, seconds_left=60)) == EndReason.TOKEN_LIMIT


def test_the_command_caps_the_session(folder: Path) -> None:
    _ = folder
    draft = FakeDraft()
    run_live.main(command("--max-cost-usd", "0"), draft=draft, run_scenario=FakeRunner())

    (policy,) = draft.policies
    assert policy.name == f"fixed:{HAIKU}"
    assert ended_by(lambda: policy.next_call(NOTHING, seconds_left=60)) == EndReason.TOKEN_LIMIT


def ended_by(step: Callable[[], object]) -> EndReason:
    with pytest.raises(ModelStoppedError) as stopped:
        step()
    return stopped.value.reason
