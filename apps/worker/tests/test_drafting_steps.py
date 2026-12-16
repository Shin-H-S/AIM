"""저장 형식의 시나리오가 운영과 같은 방식으로 실행되는지. 브라우저 없이 확인한다."""

from typing import Any

import pytest
from aim_api.schemas import scenario as schema
from aim_api.url_validation import ResolvedAddress
from aim_worker.playwright_runner import NAVIGATION_NOT_ALLOWED_MESSAGE, PageProtocol
from aim_worker.scenario_drafting.steps import (
    checked_step_executor,
    one_line_error,
    to_test_steps,
)

Call = tuple[str, dict[str, Any]]


class RecordingPage:
    """부른 것만 적는 가짜 화면. `locator`도 자신을 돌려준다."""

    def __init__(self) -> None:
        self.calls: list[Call] = []

    def goto(self, url: str, **options: Any) -> None:
        self.calls.append((f"goto {url}", options))

    def locator(self, selector: str) -> "RecordingPage":
        self.calls.append((f"locator {selector}", {}))
        return self

    def click(self, **options: Any) -> None:
        self.calls.append(("click", options))


def only_the_site_resolves(hostname: str, port: int | None) -> list[ResolvedAddress]:
    _ = port
    if hostname != "site.example":
        return []
    return [ResolvedAddress(host=hostname, ip="93.184.216.34")]


def run_step(page: RecordingPage, step: schema.TestStepCreate, *, step_timeout_ms: int) -> None:
    scenario = schema.TestScenarioCreate(name="한 스텝", steps=[step])
    (test_step,) = to_test_steps(scenario, step_timeout_ms=step_timeout_ms)
    fake: Any = page
    as_page: PageProtocol = fake
    checked_step_executor(only_the_site_resolves)(as_page, test_step)


def navigate(url: str) -> schema.TestStepCreate:
    return schema.TestStepCreate(action=schema.TestStepAction.NAVIGATE, target=url)


def test_errors_shown_to_the_model_have_no_page_source() -> None:
    message = (
        "Locator.click: Timeout 5000ms exceeded.\n"
        'Call log:\n  - <a href="/x">남의 글</a> intercepts pointer events'
    )

    assert one_line_error(message) == "Locator.click: Timeout 5000ms exceeded."
    assert one_line_error("goto http://site.example/?token=abc failed") == (
        "goto http://site.example/?token=[masked] failed"
    )
    assert len(one_line_error("가" * 1_000)) == 300


def test_steps_keep_their_order_and_content() -> None:
    scenario = schema.TestScenarioCreate(
        name="가격 확인",
        steps=[
            navigate("http://site.example/"),
            schema.TestStepCreate(action=schema.TestStepAction.CLICK, target="#pricing"),
            schema.TestStepCreate(
                action=schema.TestStepAction.ASSERT_TEXT_EXISTS, value="29,000원", is_critical=False
            ),
        ],
    )

    steps = to_test_steps(scenario)

    assert [(step.step_order, step.action, step.target, step.value) for step in steps] == [
        (1, "navigate", "http://site.example/", None),
        (2, "click", "#pricing", None),
        (3, "assert_text_exists", None, "29,000원"),
    ]
    assert [step.is_critical for step in steps] == [True, True, False]


def test_the_time_limit_leaves_waits_alone() -> None:
    scenario = schema.TestScenarioCreate(
        name="기다렸다 확인",
        steps=[
            navigate("http://site.example/"),
            schema.TestStepCreate(action=schema.TestStepAction.WAIT, timeout_ms=1_500),
        ],
    )

    assert [step.timeout_ms for step in to_test_steps(scenario)] == [None, 1_500]
    assert [step.timeout_ms for step in to_test_steps(scenario, step_timeout_ms=3_000)] == [
        3_000,
        1_500,
    ]


def test_navigation_goes_where_the_given_resolver_allows() -> None:
    page = RecordingPage()

    run_step(page, navigate("http://site.example/pricing"), step_timeout_ms=3_000)

    assert page.calls == [
        ("goto http://site.example/pricing", {"wait_until": "load", "timeout": 3_000})
    ]


@pytest.mark.parametrize("url", ["http://elsewhere.example/", "http://127.0.0.1/", "file:///etc"])
def test_navigation_elsewhere_never_reaches_the_browser(url: str) -> None:
    page = RecordingPage()

    with pytest.raises(RuntimeError, match=NAVIGATION_NOT_ALLOWED_MESSAGE):
        run_step(page, navigate(url), step_timeout_ms=3_000)

    assert page.calls == []


def test_other_steps_run_as_in_production() -> None:
    page = RecordingPage()

    run_step(
        page,
        schema.TestStepCreate(action=schema.TestStepAction.CLICK, target="#pricing"),
        step_timeout_ms=3_000,
    )

    assert page.calls == [("locator #pricing", {}), ("click", {"timeout": 3_000})]
