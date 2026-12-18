import contextlib
import json
import queue
import signal
import socket
import subprocess
import sys
import threading
from collections.abc import Iterator, Sequence
from pathlib import Path

import pytest
from aim_api.config import get_settings
from aim_api.url_validation import ResolvedAddress
from aim_worker import lighthouse
from aim_worker.lighthouse import (
    extract_top_audits,
    run_lighthouse_command,
    run_lighthouse_scan,
)
from celery.exceptions import SoftTimeLimitExceeded
from socks_client import browser_can_reach

# 아래 프로그램을 실행하는 명령. 표준 라이브러리만 쓰므로, 작업 폴더와 설치된 패키지를 살피지
# 않게 해서(-IS) 빨리 띄운다.
PYTHON = [sys.executable, "-IS", "-c"]

# 브라우저 역할을 하는 프로세스. 시험이 연결을 끊거나 누가 끝낼 때까지 산다.
BROWSER_PROGRAM = """
import socket, sys
socket.create_connection(("127.0.0.1", int(sys.argv[1]))).recv(1)
"""

# chrome-launcher처럼 브라우저를 별도 세션으로 띄우고, 제한 시간 안에 끝나지 않는 CLI.
ENDLESS_CLI_PROGRAM = """
import subprocess, sys, time
subprocess.Popen(
    [sys.executable, "-IS", "-c", sys.argv[1], sys.argv[2]],
    stdin=subprocess.DEVNULL,
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
    start_new_session=True,
)
time.sleep(60)
"""

# 앞에 붙이면 종료 신호에 답하지 않는 CLI가 된다.
IGNORE_INTERRUPT = """
import signal
signal.signal(signal.SIGINT, signal.SIG_IGN)
"""

# chrome-launcher처럼 임시 프로필을 만들고, SIGINT를 받으면 지우고 끝나는 CLI.
TIDY_CLI_PROGRAM = """
import pathlib, signal, sys, time
profile = pathlib.Path(sys.argv[1])
def close(*_):
    profile.unlink()
    sys.exit(130)
signal.signal(signal.SIGINT, close)
profile.touch()
time.sleep(60)
"""


def public_resolver(hostname: str, port: int | None) -> list[ResolvedAddress]:
    _ = port
    return [ResolvedAddress(host=hostname, ip="8.8.8.8")]


def get_output_path(command: Sequence[str]) -> Path:
    for item in command:
        if item.startswith("--output-path="):
            return Path(item.removeprefix("--output-path="))

    raise AssertionError("Lighthouse command did not include --output-path.")


def write_lighthouse_payload(output_path: Path) -> None:
    output_path.write_text(
        json.dumps(
            {
                "categories": {
                    "performance": {
                        "score": 0.92,
                        "auditRefs": [
                            {"id": "largest-contentful-paint", "weight": 25},
                            {"id": "render-blocking-resources", "weight": 5},
                        ],
                    },
                    "accessibility": {
                        "score": 1.0,
                        "auditRefs": [{"id": "color-contrast", "weight": 3}],
                    },
                    "seo": {
                        "score": 0.87,
                        "auditRefs": [{"id": "meta-description", "weight": 1}],
                    },
                    "best-practices": {"score": 0.75, "auditRefs": []},
                },
                "audits": {
                    "largest-contentful-paint": {"numericValue": 1234.4, "score": 0.95},
                    "cumulative-layout-shift": {"numericValue": 0.03},
                    "total-blocking-time": {"numericValue": 45.6},
                    "render-blocking-resources": {
                        "score": 0.4,
                        "scoreDisplayMode": "metricSavings",
                        "title": "렌더링 차단 리소스 제거하기",
                        "displayValue": "잠재적 절감치: 1,860ms",
                        "details": {"overallSavingsMs": 1860.4, "overallSavingsBytes": 120000},
                    },
                    "color-contrast": {
                        "score": 0,
                        "scoreDisplayMode": "binary",
                        "title": "배경색과 전경색의 대비가 충분하지 않습니다.",
                    },
                    "meta-description": {
                        "score": 0,
                        "scoreDisplayMode": "binary",
                        "title": "문서에 메타 설명이 없습니다.",
                    },
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def test_run_lighthouse_scan_parses_mobile_lighthouse_output() -> None:
    captured_command: list[str] = []

    def runner(command: Sequence[str], timeout_seconds: int) -> subprocess.CompletedProcess[str]:
        captured_command.extend(command)
        assert timeout_seconds > 0
        write_lighthouse_payload(get_output_path(command))
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    result = run_lighthouse_scan(
        "https://example.com",
        resolver=public_resolver,
        runner=runner,
    )

    assert result.is_successful is True
    assert result.performance_score == 92
    assert result.accessibility_score == 100
    assert result.seo_score == 87
    assert result.best_practices_score == 75
    assert result.largest_contentful_paint_ms == 1234
    assert result.cumulative_layout_shift == 0.03
    assert result.total_blocking_time_ms == 46
    assert result.failure_reason is None
    assert result.top_audits == [
        {
            "id": "render-blocking-resources",
            "category": "performance",
            "title": "렌더링 차단 리소스 제거하기",
            "display_value": "잠재적 절감치: 1,860ms",
            "score": 0.4,
            "savings_ms": 1860,
            "savings_bytes": 120000,
        },
        {
            "id": "color-contrast",
            "category": "accessibility",
            "title": "배경색과 전경색의 대비가 충분하지 않습니다.",
            "display_value": None,
            "score": 0.0,
            "savings_ms": None,
            "savings_bytes": None,
        },
        {
            "id": "meta-description",
            "category": "seo",
            "title": "문서에 메타 설명이 없습니다.",
            "display_value": None,
            "score": 0.0,
            "savings_ms": None,
            "savings_bytes": None,
        },
    ]
    assert "--form-factor=mobile" in captured_command
    assert "--only-categories=performance,accessibility,best-practices,seo" in captured_command
    assert "--locale=ko" in captured_command


def test_lighthouse_browser_connects_only_through_the_address_check() -> None:
    reachable: list[bool] = []

    def runner(command: Sequence[str], timeout_seconds: int) -> subprocess.CompletedProcess[str]:
        _ = timeout_seconds
        chrome_flags = next(item for item in command if item.startswith("--chrome-flags="))
        browser_arguments = chrome_flags.removeprefix("--chrome-flags=").split(" ")
        reachable.append(browser_can_reach(browser_arguments, "169.254.169.254"))
        write_lighthouse_payload(get_output_path(command))
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    result = run_lighthouse_scan("https://example.com", resolver=public_resolver, runner=runner)

    assert result.is_successful is True
    assert reachable == [False]


def test_run_lighthouse_scan_rejects_unsafe_url_before_running_cli() -> None:
    calls: list[Sequence[str]] = []

    def runner(command: Sequence[str], timeout_seconds: int) -> subprocess.CompletedProcess[str]:
        _ = timeout_seconds
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    result = run_lighthouse_scan("https://127.0.0.1", runner=runner)

    assert calls == []
    assert result.is_successful is False
    assert result.failure_reason == "Service URL is not allowed."


def test_run_lighthouse_scan_records_missing_cli() -> None:
    def runner(command: Sequence[str], timeout_seconds: int) -> subprocess.CompletedProcess[str]:
        _ = command, timeout_seconds
        raise FileNotFoundError

    result = run_lighthouse_scan(
        "https://example.com",
        resolver=public_resolver,
        runner=runner,
    )

    assert result.is_successful is False
    assert result.failure_reason == "Lighthouse CLI is not available."


def test_run_lighthouse_scan_records_cli_failure() -> None:
    def runner(command: Sequence[str], timeout_seconds: int) -> subprocess.CompletedProcess[str]:
        _ = timeout_seconds
        return subprocess.CompletedProcess(command, 1, stdout="", stderr="failed")

    result = run_lighthouse_scan(
        "https://example.com",
        resolver=public_resolver,
        runner=runner,
    )

    assert result.is_successful is False
    assert result.failure_reason == "Lighthouse CLI failed."


def test_run_lighthouse_scan_records_timeout() -> None:
    def runner(command: Sequence[str], timeout_seconds: int) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(command, timeout_seconds)

    result = run_lighthouse_scan(
        "https://example.com",
        resolver=public_resolver,
        runner=runner,
    )

    assert result.is_successful is False
    assert result.failure_reason == "Lighthouse scan timed out."


def test_run_lighthouse_scan_uses_the_configured_time_limit_unless_given_one() -> None:
    time_limits: list[int] = []

    def runner(command: Sequence[str], timeout_seconds: int) -> subprocess.CompletedProcess[str]:
        time_limits.append(timeout_seconds)
        write_lighthouse_payload(get_output_path(command))
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    run_lighthouse_scan("https://example.com", resolver=public_resolver, runner=runner)
    # 다시 재는 측정은 검사 작업에 남은 시간만큼만 준다.
    shorter = run_lighthouse_scan(
        "https://example.com",
        resolver=public_resolver,
        runner=runner,
        timeout_seconds=75,
    )

    assert time_limits == [get_settings().lighthouse_timeout_seconds, 75]
    assert shorter.is_successful is True


def test_run_lighthouse_scan_prefers_report_over_nonzero_exit_code() -> None:
    def runner(command: Sequence[str], timeout_seconds: int) -> subprocess.CompletedProcess[str]:
        _ = timeout_seconds
        write_lighthouse_payload(get_output_path(command))
        return subprocess.CompletedProcess(command, 1, stdout="", stderr="cleanup failed")

    result = run_lighthouse_scan(
        "https://example.com",
        resolver=public_resolver,
        runner=runner,
    )

    assert result.is_successful is True
    assert result.performance_score == 92
    assert result.failure_reason is None


def test_run_lighthouse_command_returns_output_and_exit_code() -> None:
    program = "import sys; print('out'); print('err', file=sys.stderr); sys.exit(3)"

    completed_process = run_lighthouse_command([*PYTHON, program], 30)

    assert completed_process.returncode == 3
    assert completed_process.stdout == "out\n"
    assert completed_process.stderr == "err\n"


@pytest.fixture()
def lifeline() -> Iterator[socket.socket]:
    """가짜 브라우저가 연결해 오는 곳. 그 연결은 브라우저가 살아 있는 동안만 이어진다."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        yield server


def endless_cli(lifeline: socket.socket, *, setup: str = "") -> list[str]:
    port = lifeline.getsockname()[1]
    return [*PYTHON, setup + ENDLESS_CLI_PROGRAM, BROWSER_PROGRAM, str(port)]


def time_out_with_browser_running(lifeline: socket.socket, *, setup: str) -> socket.socket:
    """브라우저가 떠 있는 채로 시간이 초과되게 하고, 그 브라우저와의 연결을 돌려준다.

    프로세스가 뜨는 시간은 컴퓨터와 그때의 부하에 따라 다르다. 브라우저가 뜨기 전에 시간이
    초과됐으면 확인할 것이 없으므로, 제한 시간을 늘려 다시 한다.
    """
    lifeline.settimeout(1)
    for timeout_seconds in (2, 10, 30):
        with pytest.raises(subprocess.TimeoutExpired):
            run_lighthouse_command(endless_cli(lifeline, setup=setup), timeout_seconds)
        with contextlib.suppress(TimeoutError):
            return lifeline.accept()[0]
    raise AssertionError("The fake browser never started.")


def is_gone(browser: socket.socket) -> bool:
    """브라우저가 끝났는지. 끝난 프로세스의 연결은 운영체제가 끊는다."""
    with browser:
        browser.settimeout(5)
        try:
            return browser.recv(1) == b""
        except ConnectionResetError:
            # 윈도우는 강제 종료된 프로세스의 연결을 이렇게 끊는다.
            return True
        except TimeoutError:
            return False


@pytest.mark.parametrize("setup", ["", IGNORE_INTERRUPT], ids=["cli-exits", "cli-does-not-react"])
def test_timed_out_command_leaves_no_browser_running(
    monkeypatch: pytest.MonkeyPatch,
    lifeline: socket.socket,
    setup: str,
) -> None:
    monkeypatch.setattr(lighthouse, "CLI_SHUTDOWN_SECONDS", 0.2)

    browser = time_out_with_browser_running(lifeline, setup=setup)

    assert is_gone(browser)


def test_timed_out_cli_gets_to_remove_its_browser_profile(tmp_path: Path) -> None:
    if sys.platform == "win32":
        pytest.skip("윈도우에서는 CLI를 기다리지 않고 강제 종료한다.")

    profile = tmp_path / "profile"

    with pytest.raises(subprocess.TimeoutExpired):
        run_lighthouse_command([*PYTHON, TIDY_CLI_PROGRAM, str(profile)], 1)

    assert not profile.exists()


def test_command_cut_by_celery_leaves_no_browser_running(lifeline: socket.socket) -> None:
    if sys.platform == "win32":
        pytest.skip("Celery의 시간 제한은 윈도우에 없는 신호로 온다.")

    def exceed_soft_time_limit(*_: object) -> None:
        raise SoftTimeLimitExceeded

    test_thread = threading.get_ident()
    browsers: queue.SimpleQueue[socket.socket] = queue.SimpleQueue()

    def cut_once_browser_runs() -> None:
        browsers.put(lifeline.accept()[0])
        signal.pthread_kill(test_thread, signal.SIGUSR1)

    lifeline.settimeout(30)
    previous_handler = signal.signal(signal.SIGUSR1, exceed_soft_time_limit)
    try:
        threading.Thread(target=cut_once_browser_runs).start()
        with pytest.raises(SoftTimeLimitExceeded):
            run_lighthouse_command(endless_cli(lifeline), 60)
    finally:
        signal.signal(signal.SIGUSR1, previous_handler)

    assert is_gone(browsers.get(timeout=1))


def test_extract_top_audits_ranks_savings_then_score() -> None:
    raw_json = {
        "categories": {
            "performance": {
                "auditRefs": [
                    {"id": "small-savings"},
                    {"id": "big-savings"},
                    {"id": "worst-score"},
                ]
            }
        },
        "audits": {
            "small-savings": {
                "score": 0.2,
                "title": "Small savings",
                "details": {"overallSavingsMs": 150},
            },
            "big-savings": {
                "score": 0.8,
                "title": "Big savings",
                "details": {"overallSavingsMs": 2400},
            },
            "worst-score": {"score": 0.1, "title": "Worst score"},
        },
    }

    audits = extract_top_audits(raw_json)

    assert [audit["id"] for audit in audits] == ["big-savings", "small-savings", "worst-score"]


def test_extract_top_audits_skips_passing_informative_and_untitled_audits() -> None:
    raw_json = {
        "categories": {
            "performance": {
                "auditRefs": [
                    {"id": "passing"},
                    {"id": "informative"},
                    {"id": "untitled"},
                    {"id": "failing"},
                ]
            }
        },
        "audits": {
            "passing": {"score": 0.95, "title": "Passing"},
            "informative": {"score": 0.1, "scoreDisplayMode": "informative", "title": "Info"},
            "untitled": {"score": 0.1},
            "failing": {"score": 0.5, "title": "Failing"},
        },
    }

    audits = extract_top_audits(raw_json)

    assert [audit["id"] for audit in audits] == ["failing"]


def test_extract_top_audits_limits_results_and_handles_missing_sections() -> None:
    raw_json = {
        "categories": {
            "performance": {"auditRefs": [{"id": f"audit-{index}"} for index in range(8)]}
        },
        "audits": {
            f"audit-{index}": {
                "score": 0.1,
                "title": f"Audit {index}",
                "details": {"overallSavingsMs": 100 * (8 - index)},
            }
            for index in range(8)
        },
    }

    audits = extract_top_audits(raw_json)

    assert len(audits) == 5
    assert audits[0]["id"] == "audit-0"
    assert extract_top_audits({}) == []
