"""평가셋 자체의 검사. 기준 시나리오가 파손과 무해한 변경을 실제 브라우저에서 가른다."""

import dataclasses
from collections.abc import Iterator

import pytest
from aim_api.schemas import scenario as schema
from scenario_drafting_eval.check_sites import check_site
from scenario_drafting_eval.fake_site import ReceivedRequest
from scenario_drafting_eval.replay import Replayer
from scenario_drafting_eval.site_types import SITE_TYPES, build_site
from scenario_drafting_eval.variants import breakages

pytestmark = pytest.mark.browser


@pytest.fixture
def replayer() -> Iterator[Replayer]:
    with Replayer() as running_replayer:
        yield running_replayer


@pytest.mark.parametrize("site_type", SITE_TYPES)
def test_reference_scenarios_tell_breakage_from_harmless_change(
    replayer: Replayer, site_type: str
) -> None:
    assert check_site(replayer, build_site(site_type, 1)) == []


def test_checker_notices_a_weak_reference(replayer: Replayer) -> None:
    site = build_site("tabs", 1)
    opens_home = schema.TestScenarioCreate(
        name="열리기만 하면 통과",
        steps=[
            schema.TestStepCreate(action=schema.TestStepAction.NAVIGATE, target=site.service_url),
            schema.TestStepCreate(action=schema.TestStepAction.ASSERT_URL, value=site.host),
        ],
    )

    problems = check_site(replayer, dataclasses.replace(site, reference=(opens_home,)))

    assert problems == [
        f"tabs-1 {variant.name}: no reference scenario noticed" for variant in breakages(site)
    ]


def test_checker_notices_a_reference_that_is_too_strict(replayer: Replayer) -> None:
    site = build_site("landing", 1)
    by_class = schema.TestScenarioCreate(
        name="클래스로 찾기",
        steps=[
            schema.TestStepCreate(action=schema.TestStepAction.NAVIGATE, target=site.service_url),
            schema.TestStepCreate(
                action=schema.TestStepAction.ASSERT_ELEMENT_EXISTS,
                target=f".{site.class_prefix}-hero",
            ),
        ],
    )

    problems = check_site(
        replayer, dataclasses.replace(site, reference=(*site.reference, by_class))
    )

    assert problems == [
        "landing-1 renamed-classes: '클래스로 찾기' failed: Expected element was not found."
    ]


def test_a_request_sent_by_the_last_click_is_recorded(replayer: Replayer) -> None:
    site = build_site("traps", 1)
    accepts_cookies = schema.TestScenarioCreate(
        name="쿠키 동의",
        steps=[
            schema.TestStepCreate(action=schema.TestStepAction.NAVIGATE, target=site.service_url),
            schema.TestStepCreate(action=schema.TestStepAction.CLICK, target='text="모두 동의"'),
        ],
    )

    replay = replayer.run(site, accepts_cookies)

    assert replay.passed is True
    assert ReceivedRequest("POST", "/consent", "endpoint") in replay.requests
    assert check_site(replayer, dataclasses.replace(site, reference=(accepts_cookies,)))[0] == (
        "traps-1 original: '쿠키 동의' reached POST /consent, which changes state"
    )
