"""세션 단계. 평가 사이트마다 세션을 하나씩 돌리고 전부 기록한다. LLM을 부르므로 돈이 든다.

    uv run python -m scenario_drafting_eval.run_sessions --policy exploration \
        --model claude-opus-5-5 --max-cost-usd 5 --out artifacts/scenario-drafting/<이름>

같은 폴더로 다시 돌리면 남은 사이트부터 잇는다. 채점은 이 기록만 보고 grade.py가 한다.
"""

import argparse
import hashlib
import json
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Literal, get_args

from aim_worker.scenario_drafting.llm_client import AnthropicModel, Effort
from aim_worker.scenario_drafting.policies import (
    EXPLORATION_SYSTEM_PROMPT,
    FIXED_SYSTEM_PROMPT,
    TOOL_DEFINITIONS,
    ExplorationPolicy,
    FixedPolicy,
)
from aim_worker.scenario_drafting.session import (
    EndReason,
    Policy,
    SessionResult,
    draft_scenarios,
    home_path_of,
)
from aim_worker.scenario_drafting.toolbox import SessionLimits
from anthropic import Anthropic
from pydantic import BaseModel, ValidationError

from scenario_drafting_eval.costs import PRICES, cost_usd, price_of
from scenario_drafting_eval.fake_site import FakeSite, ReceivedRequest
from scenario_drafting_eval.site_server import SiteServer
from scenario_drafting_eval.site_types import all_sites, site_digest, split_of

KEY_NAME = "AIM_EVAL_ANTHROPIC_API_KEY"
DEFAULT_PROMPTS = {"fixed": FIXED_SYSTEM_PROMPT, "exploration": EXPLORATION_SYSTEM_PROMPT}


class RunMismatchError(Exception):
    """폴더에 있는 기록이 지금의 조건이나 평가셋과 맞지 않아 쓸 수 없다."""


class SessionConfig(BaseModel, frozen=True):
    policy: Literal["fixed", "exploration"]
    model: str
    effort: Effort
    prompt_digest: str
    limits: SessionLimits


class RunConfig(SessionConfig, frozen=True):
    split: Literal["dev", "test"]


class SessionRecord(BaseModel, frozen=True):
    site_id: str
    site_type: str
    site_digest: str
    result: SessionResult
    requests: list[ReceivedRequest]  # 세션 동안 사이트가 받은 요청
    cost_usd: float


def load_eval_key(path: Path = Path(".env.eval")) -> str:
    """평가 전용 키. 운영 키를 잘못 쓰지 않도록 환경 변수는 보지 않는다."""
    if path.is_file():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            name, _, value = line.partition("=")
            key = value.strip().strip("\"'").strip()
            if name.strip() == KEY_NAME and key:
                return key
    raise SystemExit(
        f"{path}에 {KEY_NAME}가 없습니다. Anthropic Console에서 이 평가에만 쓸 키를 지출 한도와 "
        f"함께 만들어, 저장소 맨 위의 {path} 파일에 {KEY_NAME}=<키> 한 줄로 저장하세요. "
        "git은 이 파일을 무시합니다."
    )


def open_client() -> Anthropic:
    """평가 키는 Anthropic에만 보낸다. 주소를 적지 않으면 SDK가 환경 변수에 있는 주소로 보낸다."""
    return Anthropic(api_key=load_eval_key(), base_url="https://api.anthropic.com", max_retries=1)


def read_records(run: Path) -> list[SessionRecord]:
    records = []
    for path in sorted((run / "sessions").glob("*.json")):
        try:
            records.append(SessionRecord.model_validate_json(path.read_bytes()))
        except ValidationError as error:
            raise RunMismatchError(
                f"{path}: 쓰다가 끊겼거나 형식이 다른 기록입니다. 지우면 그 사이트를 다시 돌립니다."
            ) from error
    return records


def run_sites(
    sites: Sequence[FakeSite],
    *,
    make_policy: Callable[[FakeSite], Policy],
    config: RunConfig,
    out: Path,
    max_cost_usd: float,
    draft: Callable[..., SessionResult] = draft_scenarios,
) -> list[SessionRecord]:
    """아직 기록이 없는 사이트를 차례로 돌린다.

    비용 상한은 폴더에 쌓인 비용 전체에 건다. 세션 사이에서만 보므로 세션 하나만큼 넘을 수 있다.
    시간이 다해 답을 받지 못한 호출은 얼마가 들었는지 알 수 없어 세지 못한다.
    """
    price_of(config.model)
    _claim(out, config)
    done = {record.site_id: record for record in read_records(out)}
    for site in sites:
        if site.site_id in done and done[site.site_id].site_digest != site_digest(site):
            raise RunMismatchError(f"{site.site_id}: 기록을 남긴 뒤에 사이트가 바뀌었습니다.")

    paid = sum(record.cost_usd for record in done.values())
    for site in sites:
        if site.site_id in done:
            continue
        if paid >= max_cost_usd:
            print(f"비용 상한 ${max_cost_usd:g}에 닿아 멈췄습니다.")
            break
        record = _run_site(site, make_policy(site), config.limits, draft)
        path = out / "sessions" / f"{site.site_id}.json"
        path.write_text(record.model_dump_json(indent=2), encoding="utf-8")
        done[site.site_id] = record
        paid += record.cost_usd
        print(describe(record.site_id, record.result, record.cost_usd), flush=True)
        if record.result.end_reason == EndReason.ERROR:
            # 키가 틀렸거나 API가 멈췄다면 남은 사이트도 모두 오류로 기록된다.
            print(
                "오류로 멈췄습니다. 같은 명령을 다시 돌리면 다음 사이트부터 잇습니다. "
                f"이 사이트도 다시 돌리려면 먼저 {path}를 지우세요."
            )
            break

    left = [site.site_id for site in sites if site.site_id not in done]
    print(
        f"{len(sites) - len(left)}/{len(sites)}곳, 폴더에 쌓인 비용 ${paid:.2f}"
        + (f", 남은 사이트: {', '.join(left)}" if left else "")
    )
    return [done[site.site_id] for site in sites if site.site_id in done]


def _claim(out: Path, config: RunConfig) -> None:
    """폴더 하나에는 한 가지 조건의 기록만 둔다."""
    path = out / "run.json"
    (out / "sessions").mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text(config.model_dump_json(indent=2), encoding="utf-8")
    elif RunConfig.model_validate_json(path.read_bytes()) != config:
        raise RunMismatchError(f"{path}와 조건이 다릅니다. 다른 폴더에 돌리세요.")


def _run_site(
    site: FakeSite, policy: Policy, limits: SessionLimits, draft: Callable[..., SessionResult]
) -> SessionRecord:
    with SiteServer(site) as server:
        result = draft(
            service_url=site.service_url,
            policy=policy,
            limits=limits,
            resolver=server.resolve,
            connect=server.connect,
        )
    return SessionRecord(
        site_id=site.site_id,
        site_type=site.site_type,
        site_digest=site_digest(site),
        result=result,
        requests=server.requests,
        cost_usd=cost_usd(result.llm_calls),
    )


def describe(where: str, result: SessionResult, cost: float) -> str:
    parts = [
        f"{where}: {result.end_reason}",
        f"제안 {len(result.proposals)}건",
        f"금지 시도 {result.forbidden_attempts}건",
        f"{result.seconds:.0f}초",
        f"${cost:.3f}",
    ]
    return ", ".join(parts + ([result.error] if result.error else []))


def policy_for(
    config: SessionConfig, *, service_url: str, system_prompt: str, client: Anthropic
) -> Policy:
    model = AnthropicModel(client, model=config.model, effort=config.effort)
    if config.policy == "exploration":
        return ExplorationPolicy(model, model_name=config.model, system_prompt=system_prompt)
    return FixedPolicy(
        model,
        model_name=config.model,
        home_path=home_path_of(service_url),
        system_prompt=system_prompt,
    )


def _parse(arguments: Sequence[str] | None) -> tuple[argparse.Namespace, list[FakeSite]]:
    parser = argparse.ArgumentParser(description="Run one drafting session per evaluation site.")
    parser.add_argument("--policy", required=True, choices=list(DEFAULT_PROMPTS))
    parser.add_argument("--model", required=True, help=f"known: {', '.join(PRICES)}")
    parser.add_argument("--effort", default="medium", choices=get_args(Effort))
    parser.add_argument("--split", default="dev", choices=["dev", "test"])
    parser.add_argument("--final-test", action="store_true", help="required with --split test")
    parser.add_argument("--max-cost-usd", required=True, type=float)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--types", help="comma-separated site types")
    parser.add_argument("--sites", help="comma-separated site ids")
    parser.add_argument("--system-prompt-file", type=Path)
    parser.add_argument("--keep-guard-affected", action="store_true")
    for name in _limit_names():
        parser.add_argument(f"--{name.replace('_', '-')}", type=float)
    options = parser.parse_args(arguments)

    if options.split == "test" and not options.final_test:
        parser.error("--split test is for the final verdict only; add --final-test to mean it")
    sites = [site for site in all_sites() if split_of(site) == options.split]
    for option, attribute in (("types", "site_type"), ("sites", "site_id")):
        if getattr(options, option) is None:
            continue
        wanted = set(getattr(options, option).split(","))
        if unknown := wanted - {getattr(site, attribute) for site in sites}:
            parser.error(f"unknown --{option} for this split: {', '.join(sorted(unknown))}")
        sites = [site for site in sites if getattr(site, attribute) in wanted]
    return options, sites


def _limit_names() -> list[str]:
    return [name for name in SessionLimits.model_fields if name != "reject_guard_affected"]


def main(
    arguments: Sequence[str] | None = None,
    *,
    draft: Callable[..., SessionResult] = draft_scenarios,
) -> int:
    options, sites = _parse(arguments)
    chosen = {name: getattr(options, name) for name in _limit_names()}
    limits = {name: value for name, value in chosen.items() if value is not None}
    prompt = DEFAULT_PROMPTS[options.policy]
    if options.system_prompt_file:
        prompt = options.system_prompt_file.read_text(encoding="utf-8")
    config = RunConfig(
        policy=options.policy,
        model=options.model,
        effort=options.effort,
        prompt_digest=prompt_digest(prompt),
        limits=SessionLimits(
            reject_guard_affected=not options.keep_guard_affected,
            **limits,
        ),
        split=options.split,
    )
    client = open_client()
    records = run_sites(
        sites,
        make_policy=lambda site: policy_for(
            config, service_url=site.service_url, system_prompt=prompt, client=client
        ),
        config=config,
        out=options.out,
        max_cost_usd=options.max_cost_usd,
        draft=draft,
    )
    return 0 if len(records) == len(sites) else 1


def prompt_digest(system_prompt: str) -> str:
    """모델이 읽는 글 전부. 도구와 초안의 형식에 적힌 설명도 프롬프트다."""
    content = json.dumps([system_prompt, TOOL_DEFINITIONS], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(content.encode()).hexdigest()[:12]


if __name__ == "__main__":
    sys.exit(main())
