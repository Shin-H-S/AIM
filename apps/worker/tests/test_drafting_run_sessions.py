"""세션 단계 명령: 남기는 기록, 이어 돌리기, 비용 상한, 키. 브라우저와 LLM은 쓰지 않는다."""

import contextlib
import shutil
import socket
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from aim_worker.scenario_drafting.llm_client import LlmCall
from aim_worker.scenario_drafting.session import EndReason, SessionResult
from aim_worker.scenario_drafting.toolbox import SessionLimits
from drafting_fakes import ScriptedPolicy
from scenario_drafting_eval import run_sessions
from scenario_drafting_eval.costs import UnknownModelError, cost_usd
from scenario_drafting_eval.fake_site import FakeSite, ReceivedRequest
from scenario_drafting_eval.run_sessions import (
    RunConfig,
    RunMismatchError,
    SessionRecord,
    load_eval_key,
    run_sites,
)
from scenario_drafting_eval.site_types import all_sites, site_digest, split_of

OPUS = "claude-opus-5-5"
KEY = "sk-ant-eval-only"
SITES = [site for site in all_sites() if split_of(site) == "dev"][:5]
CONFIG = RunConfig(
    policy="fixed",
    model=OPUS,
    effort="medium",
    prompt_digest="0123",
    limits=SessionLimits(),
    split="dev",
)


def call(
    *, model: str = OPUS, fresh: int = 0, written: int = 0, read: int = 0, out: int = 0
) -> LlmCall:
    return LlmCall(
        model=model,
        input_tokens=fresh,
        cache_write_tokens=written,
        cache_read_tokens=read,
        output_tokens=out,
        latency_ms=1,
        stop_reason="end_turn",
    )


class FakeDraft:
    """브라우저 대신 홈만 한 번 받아 보는 세션. 한 번에 $0.4가 든다."""

    def __init__(self) -> None:
        self.service_urls: list[str] = []
        self.policies: list[str] = []

    def __call__(
        self,
        *,
        service_url: str,
        policy: ScriptedPolicy,
        limits: SessionLimits,
        resolver: Callable[..., object],
        connect: Callable[[str, int], socket.socket],
    ) -> SessionResult:
        _ = limits
        host = service_url.removeprefix("http://").rstrip("/")
        assert resolver(host, 80)
        with contextlib.closing(connect("203.0.113.1", 80)) as connection:
            connection.sendall(f"GET / HTTP/1.0\r\nHost: {host}\r\n\r\n".encode())
            connection.recv(1)
        self.service_urls.append(service_url)
        self.policies.append(policy.name)
        return SessionResult(
            policy=policy.name,
            end_reason=EndReason.FINISHED,
            seconds=1.5,
            llm_calls=[call(out=20_000)],
        )


def run(
    out: Path,
    sites: list[FakeSite],
    *,
    draft: FakeDraft,
    config: RunConfig = CONFIG,
    max_cost_usd: float = 100,
) -> list[SessionRecord]:
    return run_sites(
        sites,
        make_policy=lambda site: ScriptedPolicy(),
        config=config,
        out=out,
        max_cost_usd=max_cost_usd,
        draft=draft,
    )


def test_writes_one_file_per_site(tmp_path: Path) -> None:
    records = run(tmp_path, SITES[:2], draft=FakeDraft())

    assert RunConfig.model_validate_json((tmp_path / "run.json").read_bytes()) == CONFIG
    written = sorted((tmp_path / "sessions").iterdir())
    assert [path.stem for path in written] == sorted(site.site_id for site in SITES[:2])
    first = tmp_path / "sessions" / f"{SITES[0].site_id}.json"
    assert SessionRecord.model_validate_json(first.read_bytes()) == records[0]
    assert records[0].site_digest == site_digest(SITES[0])
    assert records[0].cost_usd == pytest.approx(0.4)
    assert records[0].requests == [ReceivedRequest("GET", "/", "document")]


def test_resumes_without_paying_twice(tmp_path: Path) -> None:
    run(tmp_path, SITES[:2], draft=FakeDraft())
    again = FakeDraft()
    records = run(tmp_path, SITES[:4], draft=again)

    assert again.service_urls == [site.service_url for site in SITES[2:4]]
    assert [record.site_id for record in records] == [site.site_id for site in SITES[:4]]


def test_another_setting_is_another_run(tmp_path: Path) -> None:
    run(tmp_path, SITES[:1], draft=FakeDraft())
    other = FakeDraft()
    changed = CONFIG.model_copy(update={"limits": SessionLimits(pages=6)})
    with pytest.raises(RunMismatchError):
        run(tmp_path, SITES[:2], draft=other, config=changed)

    assert other.service_urls == []
    assert RunConfig.model_validate_json((tmp_path / "run.json").read_bytes()) == CONFIG


def test_a_record_of_a_changed_site_is_not_reused(tmp_path: Path) -> None:
    (record,) = run(tmp_path, SITES[:1], draft=FakeDraft())
    old = record.model_copy(update={"site_digest": "old"})
    (tmp_path / "sessions" / f"{record.site_id}.json").write_text(
        old.model_dump_json(), encoding="utf-8"
    )
    with pytest.raises(RunMismatchError):
        run(tmp_path, SITES[:2], draft=FakeDraft())


def test_a_run_without_its_records_starts_over(tmp_path: Path) -> None:
    run(tmp_path, SITES[:1], draft=FakeDraft())
    shutil.rmtree(tmp_path / "sessions")
    again = FakeDraft()
    records = run(tmp_path, SITES[:2], draft=again)

    assert len(records) == len(again.service_urls) == 2


def test_a_record_that_was_cut_short_is_named(tmp_path: Path) -> None:
    run(tmp_path, SITES[:1], draft=FakeDraft())
    (record,) = (tmp_path / "sessions").iterdir()
    record.write_text(record.read_text(encoding="utf-8")[:200], encoding="utf-8")
    again = FakeDraft()
    with pytest.raises(RunMismatchError, match=record.name):
        run(tmp_path, SITES[:2], draft=again)

    assert again.service_urls == []


def test_stops_at_the_cost_cap(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    draft = FakeDraft()
    records = run(tmp_path, SITES, draft=draft, max_cost_usd=1)

    assert len(records) == len(draft.service_urls) == 3
    printed = capsys.readouterr().out
    assert all(site.site_id in printed.splitlines()[-1] for site in SITES[3:])


def test_the_cap_covers_what_was_already_paid(tmp_path: Path) -> None:
    run(tmp_path, SITES, draft=FakeDraft(), max_cost_usd=1)
    again = FakeDraft()
    run(tmp_path, SITES, draft=again, max_cost_usd=1)

    assert again.service_urls == []


def test_stops_at_the_first_session_that_broke(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # 키를 잘못 넣었을 때 남은 사이트까지 모두 오류로 기록되면, 지우기 전에는 이어 돌릴 수 없다.
    class BrokenDraft(FakeDraft):
        def __call__(self, **session: Any) -> SessionResult:
            result = super().__call__(**session)
            error = {"end_reason": EndReason.ERROR, "error": "AuthenticationError: 401"}
            return result.model_copy(update=error)

    draft = BrokenDraft()
    records = run(tmp_path, SITES[:3], draft=draft)

    assert len(records) == len(draft.service_urls) == 1
    printed = capsys.readouterr().out
    assert "AuthenticationError: 401" in printed
    assert "같은 명령을 다시 돌리면 다음 사이트부터" in printed

    again = FakeDraft()
    run(tmp_path, SITES[:3], draft=again)
    assert again.service_urls == [site.service_url for site in SITES[1:3]]


def test_unknown_model_is_refused_before_any_call(tmp_path: Path) -> None:
    draft = FakeDraft()
    unknown = CONFIG.model_copy(update={"model": "claude-unheard-of"})
    with pytest.raises(UnknownModelError):
        run(tmp_path, SITES[:1], draft=draft, config=unknown)

    assert draft.service_urls == []
    assert list(tmp_path.iterdir()) == []


def test_cost() -> None:
    million = 1_000_000
    assert cost_usd([call(fresh=million, written=million, read=million, out=million)]) == 29.2
    haiku = "claude-haiku-5-5"
    long = call(model=haiku, fresh=1, read=100_000, out=1_000)
    short = long.model_copy(update={"input_tokens": 0})
    assert cost_usd([short]) == pytest.approx(0.0015)
    assert cost_usd([long]) == pytest.approx((0.1e-6 + 0.0015) * 5)
    assert cost_usd([short, long]) == pytest.approx(cost_usd([short]) + cost_usd([long]))


# 명령 ---------------------------------------------------------------------------------


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-production")
    return tmp_path


def command(*extra: str, split: str = "dev") -> list[str]:
    required = ["--policy", "exploration", "--model", OPUS, "--max-cost-usd", "5"]
    sites = ",".join(site.site_id for site in SITES[:2])
    return [*required, "--split", split, "--sites", sites, "--out", "out", *extra]


def test_the_command_runs_the_chosen_sites(folder: Path) -> None:
    (folder / ".env.eval").write_text(f"AIM_EVAL_ANTHROPIC_API_KEY={KEY}\n", encoding="utf-8")
    (folder / "prompt.txt").write_text("다른 규칙", encoding="utf-8")
    draft = FakeDraft()
    options = ["--tool-calls", "12", "--revisions", "0", "--keep-guard-affected"]
    assert run_sessions.main(command(*options), draft=draft) == 0
    assert (
        run_sessions.main(
            [*command("--system-prompt-file", "prompt.txt"), "--out", "other"], draft=draft
        )
        == 0
    )

    assert draft.service_urls == [site.service_url for site in SITES[:2]] * 2
    assert set(draft.policies) == {f"exploration:{OPUS}"}
    config = RunConfig.model_validate_json((folder / "out" / "run.json").read_bytes())
    assert (config.policy, config.model, config.effort) == ("exploration", OPUS, "medium")
    assert config.limits == SessionLimits(tool_calls=12, revisions=0, reject_guard_affected=False)
    other = RunConfig.model_validate_json((folder / "other" / "run.json").read_bytes())
    assert other.limits == SessionLimits()
    assert other.prompt_digest != config.prompt_digest


def test_key_comes_only_from_the_eval_file(
    folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    draft = FakeDraft()
    with pytest.raises(SystemExit, match="AIM_EVAL_ANTHROPIC_API_KEY"):
        run_sessions.main(command(), draft=draft)
    assert draft.service_urls == []

    # 윈도우의 편집기는 앞에 BOM을 붙이기도 한다.
    (folder / ".env.eval").write_text(
        f'AIM_EVAL_ANTHROPIC_API_KEY = "{KEY}"\n# 평가 전용\nOTHER=1\n', encoding="utf-8-sig"
    )
    assert load_eval_key() == KEY
    assert run_sessions.main(command(), draft=draft) == 0
    captured = capsys.readouterr()
    written = [path.read_text(encoding="utf-8") for path in (folder / "out").rglob("*.json")]
    assert len(written) == 3
    assert not any("sk-ant" in text for text in [captured.out, captured.err, *written])


@pytest.mark.parametrize("written", ['"{}"', "'{} '", '" {}" ', "{} "])
def test_spaces_and_quotes_are_not_part_of_the_key(folder: Path, written: str) -> None:
    # 공백이 든 키는 보낼 수 없는 헤더가 된다. 그 오류 글에는 키가 그대로 적혀 로그에 남는다.
    line = f"AIM_EVAL_ANTHROPIC_API_KEY={written.format(KEY)}"
    (folder / ".env.eval").write_text(line, encoding="utf-8")

    assert load_eval_key() == KEY


def test_the_key_is_sent_to_anthropic_only(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (folder / ".env.eval").write_text(f"AIM_EVAL_ANTHROPIC_API_KEY={KEY}\n", encoding="utf-8")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://gateway.example")
    client = run_sessions.open_client()

    assert (client.api_key, client.base_url.host) == (KEY, "api.anthropic.com")


def test_final_split_needs_an_explicit_flag(
    folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (folder / ".env.eval").write_text(f"AIM_EVAL_ANTHROPIC_API_KEY={KEY}\n", encoding="utf-8")
    test_site = next(site for site in all_sites() if split_of(site) == "test")
    wanted = ["--sites", test_site.site_id]
    draft = FakeDraft()
    with pytest.raises(SystemExit):
        run_sessions.main([*command(split="test"), *wanted], draft=draft)
    assert "--final-test" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        run_sessions.main([*command(split="dev"), *wanted], draft=draft)
    assert draft.service_urls == []

    assert run_sessions.main([*command("--final-test", split="test"), *wanted], draft=draft) == 0
    assert draft.service_urls == [test_site.service_url]


@pytest.mark.parametrize("missing", ["--model", "--max-cost-usd"])
def test_model_and_cost_cap_have_no_default(folder: Path, missing: str) -> None:
    _ = folder
    arguments = command()
    where = arguments.index(missing)
    with pytest.raises(SystemExit):
        run_sessions.main([*arguments[:where], *arguments[where + 2 :]], draft=FakeDraft())


def test_the_command_reports_an_unfinished_run(folder: Path) -> None:
    (folder / ".env.eval").write_text(f"AIM_EVAL_ANTHROPIC_API_KEY={KEY}\n", encoding="utf-8")
    arguments = [*command(), "--max-cost-usd", "0.3"]

    assert run_sessions.main(arguments, draft=FakeDraft()) == 1
