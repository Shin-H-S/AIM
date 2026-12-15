"""저장하지 않은 시나리오를, 저장된 시나리오와 같은 방식으로 실행하기 위한 변환."""

from collections.abc import Callable

from aim_api.models.scenario import TestStep
from aim_api.schemas.scenario import TestScenarioCreate, TestStepAction
from aim_api.url_validation import AddressResolver, UrlValidationError, validate_service_url

from aim_worker.playwright_runner import (
    DEFAULT_STEP_TIMEOUT_MS,
    NAVIGATION_NOT_ALLOWED_MESSAGE,
    PageProtocol,
    execute_step,
    mask_secret_values,
)

MAX_ERROR_CHARS = 300


def to_test_steps(
    scenario: TestScenarioCreate, *, step_timeout_ms: int | None = None
) -> list[TestStep]:
    """step_timeout_ms를 주면 모든 스텝의 제한 시간이 된다. wait의 시간은 제한이 아니므로 둔다."""
    return [
        TestStep(
            step_order=order,
            action=step.action.value,
            target=step.target,
            value=step.value,
            timeout_ms=(
                step.timeout_ms
                if step_timeout_ms is None or step.action == TestStepAction.WAIT
                else step_timeout_ms
            ),
            is_critical=step.is_critical,
        )
        for order, step in enumerate(scenario.steps, start=1)
    ]


def one_line_error(message: str) -> str:
    """모델에게 보일 오류. 둘째 줄부터는 Playwright의 기록이고 쪽의 HTML이 섞여 있다."""
    return mask_secret_values(message.partition("\n")[0])[:MAX_ERROR_CHARS]


def checked_step_executor(
    resolver: AddressResolver | None,
) -> Callable[[PageProtocol, TestStep], None]:
    """execute_step과 같다. 다만 이동할 주소의 이름을 resolver로 풀어 검사한다."""

    def execute(page: PageProtocol, step: TestStep) -> None:
        if step.action != TestStepAction.NAVIGATE or step.target is None:
            execute_step(page, step)
            return
        try:
            validate_service_url(step.target, resolver=resolver)
        except UrlValidationError as exc:
            raise RuntimeError(NAVIGATION_NOT_ALLOWED_MESSAGE) from exc
        page.goto(
            step.target, wait_until="load", timeout=step.timeout_ms or DEFAULT_STEP_TIMEOUT_MS
        )

    return execute
