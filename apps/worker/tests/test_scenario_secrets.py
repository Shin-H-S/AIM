from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

import pytest
from aim_api.config import Settings
from aim_api.models.scenario import TestStep
from aim_worker import playwright_runner, scenario_secrets
from aim_worker.scenario_secrets import ScenarioSecretError, ScenarioSecrets

# 비밀값은 프로젝트마다 따로 등록한다. 파일에는 "<프로젝트 id>.<이름>=<값>"으로 적고,
# 환경 변수 이름에는 하이픈을 뺀 대문자 id가 들어간다. 아래 키는 모두 손으로 적었다.
PROJECT = UUID("11111111-2222-4333-8444-555555555555")
OTHER_PROJECT = UUID("aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee")
PROJECT_ENV_PREFIX = "SCENARIO_SECRET_11111111222243338444555555555555_"


@pytest.fixture(autouse=True)
def without_secrets_file(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        scenario_secrets,
        "get_settings",
        lambda: Settings(scenario_secrets_file=None),
    )


def use_secrets_file(monkeypatch: pytest.MonkeyPatch, path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    monkeypatch.setattr(
        scenario_secrets,
        "get_settings",
        lambda: Settings(scenario_secrets_file=str(path)),
    )


def test_resolves_the_projects_secret_from_the_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_secrets_file(
        monkeypatch,
        tmp_path / "scenario-secrets.env",
        "# 주석과 빈 줄은 무시된다\n\n"
        "11111111-2222-4333-8444-555555555555.LOGIN_PASSWORD=from-file\n"
        "11111111-2222-4333-8444-555555555555.OTHER=unused\n",
    )

    assert ScenarioSecrets(PROJECT).resolve_references("{{secret:LOGIN_PASSWORD}}") == "from-file"


def test_the_same_name_holds_a_separate_value_in_each_project(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_secrets_file(
        monkeypatch,
        tmp_path / "scenario-secrets.env",
        "11111111-2222-4333-8444-555555555555.LOGIN_PASSWORD=ours\n"
        "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee.LOGIN_PASSWORD=theirs\n",
    )

    assert ScenarioSecrets(PROJECT).resolve_references("{{secret:LOGIN_PASSWORD}}") == "ours"
    assert (
        ScenarioSecrets(OTHER_PROJECT).resolve_references("{{secret:LOGIN_PASSWORD}}") == "theirs"
    )


@pytest.mark.parametrize(
    ("file_content", "environment"),
    [
        pytest.param("", {}, id="registered nowhere"),
        pytest.param(
            "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee.LOGIN_PASSWORD=theirs\n",
            {},
            id="another project's line in the file",
        ),
        pytest.param(
            "LOGIN_PASSWORD=shared\n",
            {},
            id="a line in the file without a project id",
        ),
        pytest.param(
            "",
            {"SCENARIO_SECRET_AAAAAAAABBBB4CCC8DDDEEEEEEEEEEEE_LOGIN_PASSWORD": "theirs"},
            id="another project's environment variable",
        ),
        pytest.param(
            "",
            {"SCENARIO_SECRET_LOGIN_PASSWORD": "shared"},
            id="an environment variable without a project id",
        ),
    ],
)
def test_reference_fails_the_same_way_wherever_else_the_name_is_registered(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    file_content: str,
    environment: dict[str, str],
) -> None:
    use_secrets_file(monkeypatch, tmp_path / "scenario-secrets.env", file_content)
    for name, value in environment.items():
        monkeypatch.setenv(name, value)

    with pytest.raises(ScenarioSecretError) as raised:
        ScenarioSecrets(PROJECT).resolve_references("{{secret:LOGIN_PASSWORD}}")

    # 이름이 다른 곳에 등록돼 있는지는 문구로 가를 수 없다.
    assert str(raised.value) == (
        "Scenario secret LOGIN_PASSWORD is not configured for this project."
    )


def test_resolves_the_projects_secret_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "SCENARIO_SECRET_11111111222243338444555555555555_LOGIN_PASSWORD",
        "from-env",
    )

    assert ScenarioSecrets(PROJECT).resolve_references("{{secret:LOGIN_PASSWORD}}") == "from-env"


def test_environment_variable_name_holds_the_project_id_in_upper_case(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 리눅스는 환경 변수 이름의 대소문자를 가린다. id의 a~f도 대문자로 적은 이름을 찾는다.
    monkeypatch.setenv(
        "SCENARIO_SECRET_AAAAAAAABBBB4CCC8DDDEEEEEEEEEEEE_LOGIN_PASSWORD",
        "from-env",
    )

    assert (
        ScenarioSecrets(OTHER_PROJECT).resolve_references("{{secret:LOGIN_PASSWORD}}") == "from-env"
    )


def test_environment_wins_over_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_secrets_file(
        monkeypatch,
        tmp_path / "scenario-secrets.env",
        "11111111-2222-4333-8444-555555555555.LOGIN_PASSWORD=from-file\n",
    )
    monkeypatch.setenv(PROJECT_ENV_PREFIX + "LOGIN_PASSWORD", "from-env")

    assert ScenarioSecrets(PROJECT).resolve_references("{{secret:LOGIN_PASSWORD}}") == "from-env"


def test_resolves_multiple_references_inside_text(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(PROJECT_ENV_PREFIX + "FIRST", "one")
    monkeypatch.setenv(PROJECT_ENV_PREFIX + "SECOND", "two")

    resolved = ScenarioSecrets(PROJECT).resolve_references(
        "x-{{secret:FIRST}}-{{ secret:SECOND }}-y"
    )

    assert resolved == "x-one-two-y"


def test_plain_values_pass_through_unchanged() -> None:
    assert ScenarioSecrets(PROJECT).resolve_references("plain visible value") == (
        "plain visible value"
    )
    assert ScenarioSecrets(None).resolve_references("plain visible value") == "plain visible value"


def test_resolves_nothing_when_the_project_is_unknown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_secrets_file(
        monkeypatch,
        tmp_path / "scenario-secrets.env",
        "LOGIN_PASSWORD=shared\n11111111-2222-4333-8444-555555555555.LOGIN_PASSWORD=ours\n",
    )
    monkeypatch.setenv("SCENARIO_SECRET_LOGIN_PASSWORD", "shared")

    with pytest.raises(ScenarioSecretError):
        ScenarioSecrets(None).resolve_references("{{secret:LOGIN_PASSWORD}}")


def test_unreadable_file_counts_as_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        scenario_secrets,
        "get_settings",
        lambda: Settings(scenario_secrets_file=str(tmp_path / "does-not-exist.env")),
    )

    with pytest.raises(ScenarioSecretError):
        ScenarioSecrets(PROJECT).resolve_references("{{secret:LOGIN_PASSWORD}}")


def test_mask_hides_every_value_the_run_resolved(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(PROJECT_ENV_PREFIX + "LOGIN_EMAIL", "monitor@example.com")
    monkeypatch.setenv(PROJECT_ENV_PREFIX + "LOGIN_PASSWORD", "s3cret-value")
    secrets = ScenarioSecrets(PROJECT)
    secrets.resolve_references("{{secret:LOGIN_EMAIL}}")
    secrets.resolve_references("{{secret:LOGIN_PASSWORD}}")

    masked = secrets.mask('fill("s3cret-value") failed for monitor@example.com, s3cret-value')

    assert masked == 'fill("[masked]") failed for [masked], [masked]'


def test_mask_leaves_text_alone_when_the_run_resolved_nothing() -> None:
    assert ScenarioSecrets(PROJECT).mask("Expected text was not found.") == (
        "Expected text was not found."
    )


def test_mask_leaves_no_fragment_of_values_that_overlap_in_the_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(PROJECT_ENV_PREFIX + "FIRST", "abc-123")
    monkeypatch.setenv(PROJECT_ENV_PREFIX + "SECOND", "123-xyz")
    secrets = ScenarioSecrets(PROJECT)
    secrets.resolve_references("{{secret:FIRST}}{{secret:SECOND}}")

    # "abc-123"을 먼저 가리면 "-xyz"가, "123-xyz"를 먼저 가리면 "abc-"가 남는다.
    assert secrets.mask("<abc-123-xyz>") == "<[masked]>"


def test_mask_hides_a_value_that_repeats_over_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(PROJECT_ENV_PREFIX + "PIN", "1212")
    secrets = ScenarioSecrets(PROJECT)
    secrets.resolve_references("{{secret:PIN}}")

    # 앞의 "1212"만 찾고 넘어가면 뒤의 "12"가 남는다.
    assert secrets.mask("pin 121212 rejected") == "pin [masked] rejected"


@pytest.mark.parametrize(
    ("value", "text", "masked"),
    [
        pytest.param(
            "monitor@example.com",
            "https://example.com/login?user=monitor%40example.com&next=%2F",
            "https://example.com/login?user=[masked]&next=%2F",
            id="an address in a query string",
        ),
        pytest.param(
            "p@ss word/1",
            "https://example.com/login?pw=p%40ss+word%2F1",
            "https://example.com/login?pw=[masked]",
            id="a form field, where a space becomes a plus sign",
        ),
        pytest.param(
            "p@ss word/1",
            "https://example.com/login?pw=p@ss%20word%2f1",
            "https://example.com/login?pw=[masked]",
            id="only some characters encoded, in lower case",
        ),
        pytest.param(
            "비밀",
            "https://example.com/search?q=%EB%B9%84%EB%B0%80",
            "https://example.com/search?q=[masked]",
            id="characters outside ASCII",
        ),
    ],
)
def test_mask_hides_a_value_written_in_url_encoding(
    monkeypatch: pytest.MonkeyPatch,
    value: str,
    text: str,
    masked: str,
) -> None:
    """요청 주소에 실린 값은 대개 인코딩된 꼴이다."""
    monkeypatch.setenv(PROJECT_ENV_PREFIX + "LOGIN", value)
    secrets = ScenarioSecrets(PROJECT)
    secrets.resolve_references("{{secret:LOGIN}}")

    assert secrets.mask(text) == masked


class RecordingLocator:
    def __init__(self) -> None:
        self.fills: list[tuple[str, int]] = []

    def fill(self, value: str, *, timeout: int) -> None:
        self.fills.append((value, timeout))

    def click(self, *, timeout: int) -> None:
        raise AssertionError("click should not be called")

    def count(self) -> int:
        return 1

    def inner_text(self, *, timeout: int) -> str:
        raise AssertionError("inner_text should not be called")


class SingleLocatorPage:
    def __init__(self) -> None:
        self.target_locator = RecordingLocator()
        self.url = "https://example.com"

    def goto(
        self,
        url: str,
        *,
        wait_until: Literal["commit", "domcontentloaded", "load", "networkidle"] | None,
        timeout: float | None,
    ) -> object:
        raise AssertionError("goto should not be called")

    def locator(self, selector: str) -> RecordingLocator:
        _ = selector
        return self.target_locator

    def wait_for_timeout(self, timeout: int) -> None:
        raise AssertionError("wait should not be called")

    def wait_for_url(self, url: object, *, timeout: float | None) -> None:
        raise AssertionError("wait_for_url should not be called")

    def screenshot(self, *, full_page: bool) -> bytes:
        raise AssertionError("screenshot should not be called")

    def evaluate(self, expression: str) -> object:
        _ = expression
        return []


def build_fill_step(value: str) -> TestStep:
    return TestStep(
        id=uuid4(),
        scenario_id=uuid4(),
        step_order=1,
        action="fill",
        target="#password",
        value=value,
        timeout_ms=None,
        is_critical=True,
    )


def test_fill_step_injects_the_projects_secret_at_execution_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(PROJECT_ENV_PREFIX + "LOGIN_PASSWORD", "runtime-only")
    page = SingleLocatorPage()

    playwright_runner.execute_step(
        page,
        build_fill_step("{{secret:LOGIN_PASSWORD}}"),
        ScenarioSecrets(PROJECT),
    )

    assert page.target_locator.fills == [("runtime-only", 10_000)]


def test_fill_step_fails_without_filling_when_the_secret_is_not_configured() -> None:
    page = SingleLocatorPage()

    with pytest.raises(ScenarioSecretError, match="NOPE"):
        playwright_runner.execute_step(
            page,
            build_fill_step("{{secret:NOPE}}"),
            ScenarioSecrets(PROJECT),
        )

    assert page.target_locator.fills == []


def test_fill_step_resolves_no_reference_when_it_runs_without_a_project(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """저장되지 않은 시나리오(초안 검증)는 어느 프로젝트의 것도 아니다."""
    monkeypatch.setenv("SCENARIO_SECRET_LOGIN_PASSWORD", "shared")
    page = SingleLocatorPage()

    with pytest.raises(ScenarioSecretError):
        playwright_runner.execute_step(page, build_fill_step("{{secret:LOGIN_PASSWORD}}"))

    assert page.target_locator.fills == []
