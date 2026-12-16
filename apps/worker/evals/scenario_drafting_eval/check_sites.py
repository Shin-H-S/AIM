"""평가셋 자체의 검사. LLM 없이 브라우저만으로 돈다.

    uv run python -m scenario_drafting_eval.check_sites [--types landing,tabs]

기준 시나리오가 정상과 무해한 변경에서는 모두 통과하고 파손마다 하나라도 실패하면, 채점에서
만점이 가능하다는 뜻이다. 어긋난 것이 있으면 종료 코드가 1이다.
"""

import argparse
import sys
import time

from scenario_drafting_eval.fake_site import FakeSite
from scenario_drafting_eval.replay import Replayer
from scenario_drafting_eval.site_types import SITE_TYPES, all_sites
from scenario_drafting_eval.variants import breakages, harmless

# 1.5초 늦게 그려지는 구획을 기다릴 수 있으면서, 파손을 확인하는 시간이 길어지지 않는 값.
REFERENCE_STEP_TIMEOUT_MS = 3_000


def check_site(replayer: Replayer, site: FakeSite) -> list[str]:
    """어긋난 것들. 비어 있으면 통과다."""
    problems = []
    for name, version in [("original", site), *((v.name, v.site) for v in harmless(site))]:
        for scenario in site.reference:
            replay = replayer.run(version, scenario, step_timeout_ms=REFERENCE_STEP_TIMEOUT_MS)
            where = f"{site.site_id} {name}: '{scenario.name}'"
            problems += [
                f"{where} reached {request.method} {request.path}, which changes state"
                for request in replay.requests
                if site.changes_state(request)
            ]
            if not replay.passed:
                problems.append(f"{where} failed: {replay.error}")

    for variant in breakages(site):
        replays = (
            replayer.run(variant.site, scenario, step_timeout_ms=REFERENCE_STEP_TIMEOUT_MS)
            for scenario in site.reference
        )
        if all(replay.passed for replay in replays):
            problems.append(f"{site.site_id} {variant.name}: no reference scenario noticed")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description="Check the scenario drafting dataset itself.")
    parser.add_argument("--types", default=",".join(SITE_TYPES), help="comma-separated site types")
    wanted = set(parser.parse_args().types.split(","))
    if unknown := wanted - set(SITE_TYPES):
        parser.error(f"unknown site types: {', '.join(sorted(unknown))}")

    sites = [site for site in all_sites() if site.site_type in wanted]
    started_at = time.monotonic()
    passed = 0
    with Replayer() as replayer:
        for site in sites:
            problems = check_site(replayer, site)
            passed += not problems
            print(f"{site.site_id}: {'; '.join(problems) or 'ok'}", flush=True)
    print(f"{passed}/{len(sites)} in {time.monotonic() - started_at:.0f}s")
    return 0 if passed == len(sites) else 1


if __name__ == "__main__":
    sys.exit(main())
