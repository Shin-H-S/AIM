"""실제 브라우저에서: 프로젝트의 비밀값이 입력란에 들어가고, 실행 결과에는 남지 않는지."""

from pathlib import Path
from uuid import UUID

import pytest
from aim_api.config import Settings
from aim_api.models.scenario import StepResultStatus, TestStep
from aim_api.url_validation import validate_service_url
from aim_worker import playwright_runner, scenario_secrets
from aim_worker.browser_egress import BrowserEgressProxy
from aim_worker.playwright_runner import ScenarioExecutionResult
from drafting_browser import small_site
from scenario_drafting_eval.fake_site import Block, FakeSite, SitePage
from scenario_drafting_eval.site_server import SiteServer

pytestmark = pytest.mark.browser

PROJECT = UUID("11111111-2222-4333-8444-555555555555")


@pytest.fixture(autouse=True)
def registered_secret(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    secrets_file = tmp_path / "secrets.env"
    secrets_file.write_text(
        "11111111-2222-4333-8444-555555555555.LOGIN_PASSWORD=s3cret-value\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        scenario_secrets,
        "get_settings",
        lambda: Settings(scenario_secrets_file=str(secrets_file)),
    )


def step(
    order: int,
    action: str,
    *,
    target: str | None = None,
    value: str | None = None,
    timeout_ms: int | None = None,
) -> TestStep:
    return TestStep(
        step_order=order,
        action=action,
        target=target,
        value=value,
        timeout_ms=timeout_ms,
        is_critical=True,
    )


def run_on(
    monkeypatch: pytest.MonkeyPatch,
    site: FakeSite,
    steps: list[TestStep],
) -> ScenarioExecutionResult:
    """운영과 같은 실행기로 돌린다. 가짜 사이트의 이름만 로컬 서버로 풀리게 한다."""
    with SiteServer(site) as server:
        monkeypatch.setattr(
            playwright_runner,
            "BrowserEgressProxy",
            lambda: BrowserEgressProxy(resolver=server.resolve, connect=server.connect),
        )
        monkeypatch.setattr(
            playwright_runner,
            "validate_service_url",
            lambda url: validate_service_url(url, resolver=server.resolve),
        )
        return playwright_runner.run_playwright_scenario(steps, project_id=PROJECT)


def test_secret_is_typed_into_the_field_and_kept_out_of_the_console_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = small_site(
        SitePage(
            "/",
            "로그인",
            (Block('<input id="password" type="password"><p id="typed"></p>'),),
        ),
        page_script=(
            'document.querySelector("#password").addEventListener("input", (event) => {'
            '  console.error("Rejected " + event.target.value);'
            '  document.querySelector("#typed").textContent = "입력됨: " + event.target.value;'
            "});"
        ),
    )

    result = run_on(
        monkeypatch,
        site,
        [
            step(1, "navigate", target=site.service_url),
            step(2, "fill", target="#password", value="{{secret:LOGIN_PASSWORD}}"),
            step(3, "assert_text_exists", value="입력됨: s3cret-value"),
        ],
    )

    assert result.failure_reason is None
    assert "Rejected [masked]" in [error.message for error in result.console_errors]


def test_fill_that_fails_on_a_found_field_leaves_no_secret_in_the_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = small_site(
        SitePage("/", "로그인", (Block('<input id="password" type="password" disabled>'),)),
    )

    result = run_on(
        monkeypatch,
        site,
        [
            step(1, "navigate", target=site.service_url),
            step(
                2,
                "fill",
                target="#password",
                value="{{secret:LOGIN_PASSWORD}}",
                timeout_ms=1_000,
            ),
        ],
    )

    failed = result.step_results[1]
    assert failed.status == StepResultStatus.FAILED
    assert failed.error_message is not None
    # 입력란은 찾았지만 넣지 못했다. Playwright는 이때 넣으려던 값을 호출 기록에 적는다.
    assert 'fill("[masked]")' in failed.error_message
    assert "s3cret-value" not in failed.error_message
    assert result.failure_reason == failed.error_message
