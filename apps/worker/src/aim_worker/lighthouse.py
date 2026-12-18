import contextlib
import json
import logging
import os
import shlex
import signal
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from json import JSONDecodeError
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from aim_api.config import get_settings
from aim_api.url_validation import AddressResolver, UrlValidationError, validate_service_url

from aim_worker.browser_egress import BrowserEgressProxy

logger = logging.getLogger(__name__)

CommandRunner = Callable[[Sequence[str], int], subprocess.CompletedProcess[str]]

STDERR_LOG_MAX_LENGTH = 2000

# 중단시킨 CLI가 Chrome을 닫고 스스로 끝나기를 기다리는 한도. 넘기면 강제 종료한다.
CLI_SHUTDOWN_SECONDS = 5

TOP_AUDITS_LIMIT = 5
TOP_AUDIT_SCORE_THRESHOLD = 0.9
TOP_AUDIT_TEXT_MAX_LENGTH = 300
SKIPPED_AUDIT_SCORE_DISPLAY_MODES = frozenset({"manual", "notApplicable", "informative", "error"})


@dataclass(frozen=True)
class LighthouseScanResult:
    service_url: str
    is_successful: bool
    performance_score: int | None
    accessibility_score: int | None
    seo_score: int | None
    best_practices_score: int | None
    largest_contentful_paint_ms: int | None
    cumulative_layout_shift: float | None
    total_blocking_time_ms: int | None
    raw_json: dict[str, Any] | None
    failure_reason: str | None
    top_audits: list[dict[str, Any]] | None = None


def run_lighthouse_scan(
    service_url: str,
    *,
    resolver: AddressResolver | None = None,
    runner: CommandRunner | None = None,
    timeout_seconds: int | None = None,
) -> LighthouseScanResult:
    """Lighthouse를 한 번 돌린다. `timeout_seconds`를 주지 않으면 설정된 제한 시간을 쓴다."""
    try:
        validate_service_url(service_url, resolver=resolver)
    except UrlValidationError:
        return failed_lighthouse_result(service_url, "Service URL is not allowed.")

    settings = get_settings()
    command_runner = runner or run_lighthouse_command

    with NamedTemporaryFile(suffix=".json", delete=False) as output_file:
        output_path = Path(output_file.name)

    try:
        try:
            with BrowserEgressProxy(resolver=resolver) as egress:
                command = build_lighthouse_command(
                    lighthouse_command=settings.lighthouse_command,
                    service_url=service_url,
                    output_path=output_path,
                    egress=egress,
                )
                completed_process = command_runner(
                    command,
                    settings.lighthouse_timeout_seconds
                    if timeout_seconds is None
                    else timeout_seconds,
                )
        except FileNotFoundError:
            return failed_lighthouse_result(service_url, "Lighthouse CLI is not available.")
        except subprocess.TimeoutExpired:
            return failed_lighthouse_result(service_url, "Lighthouse scan timed out.")

        # The CLI can exit non-zero after writing a complete report (for example
        # chrome-launcher's temp-profile cleanup fails on Windows), so the output
        # file is the source of truth and the exit code only matters without one.
        try:
            raw_json = parse_lighthouse_output(output_path)
        except (JSONDecodeError, OSError):
            stderr_tail = (completed_process.stderr or "")[-STDERR_LOG_MAX_LENGTH:]

            if completed_process.returncode != 0:
                logger.error(
                    "Lighthouse CLI failed for %s (exit code %d): %s",
                    service_url,
                    completed_process.returncode,
                    stderr_tail,
                )
                return failed_lighthouse_result(service_url, "Lighthouse CLI failed.")

            logger.error(
                "Lighthouse output could not be parsed for %s: %s",
                service_url,
                stderr_tail,
            )
            return failed_lighthouse_result(service_url, "Lighthouse output could not be parsed.")
    finally:
        output_path.unlink(missing_ok=True)

    return LighthouseScanResult(
        service_url=service_url,
        is_successful=True,
        performance_score=read_category_score(raw_json, "performance"),
        accessibility_score=read_category_score(raw_json, "accessibility"),
        seo_score=read_category_score(raw_json, "seo"),
        best_practices_score=read_category_score(raw_json, "best-practices"),
        largest_contentful_paint_ms=read_audit_numeric_value(
            raw_json,
            "largest-contentful-paint",
        ),
        cumulative_layout_shift=read_audit_float_value(raw_json, "cumulative-layout-shift"),
        total_blocking_time_ms=read_audit_numeric_value(raw_json, "total-blocking-time"),
        raw_json=raw_json,
        failure_reason=None,
        top_audits=extract_top_audits(raw_json),
    )


def build_lighthouse_command(
    *,
    lighthouse_command: str,
    service_url: str,
    output_path: Path,
    egress: BrowserEgressProxy,
) -> list[str]:
    base_command = shlex.split(lighthouse_command)
    chrome_flags = [
        "--headless=new",
        "--disable-gpu",
        # Chromium cannot create its sandbox under Docker's default seccomp
        # profile (no unprivileged user namespaces) and the default 64MB
        # /dev/shm is too small for rendering; the worker container itself is
        # the isolation boundary.
        "--no-sandbox",
        "--disable-dev-shm-usage",
        *egress.browser_arguments,
    ]
    return [
        *base_command,
        service_url,
        "--output=json",
        f"--output-path={output_path}",
        "--quiet",
        "--only-categories=performance,accessibility,best-practices,seo",
        "--form-factor=mobile",
        "--screenEmulation.mobile=true",
        # Korean audit titles/display values so stored improvement guidance
        # matches the Korean UI without a translation step.
        "--locale=ko",
        f"--chrome-flags={' '.join(chrome_flags)}",
    ]


def run_lighthouse_command(
    command: Sequence[str],
    timeout_seconds: int,
) -> subprocess.CompletedProcess[str]:
    with subprocess.Popen(
        list(command),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        # CLI에 보내는 종료 신호가 워커에는 가지 않게 한다.
        start_new_session=True,
    ) as process:
        try:
            stdout, stderr = process.communicate(timeout=timeout_seconds)
        except BaseException:
            # 제한 시간을 넘겼을 때뿐 아니라 Celery가 작업을 끊을 때도 여기서 예외가 난다.
            stop_lighthouse(process)
            raise
    return subprocess.CompletedProcess(process.args, process.returncode, stdout, stderr)


def stop_lighthouse(process: subprocess.Popen[str]) -> None:
    """CLI를 끝내면서 CLI가 띄운 Chrome도 함께 끝낸다.

    chrome-launcher는 리눅스에서 Chrome을 별도 프로세스 그룹으로 띄운다. 그래서 CLI나 CLI의
    그룹만 강제 종료하면 Chrome은 계속 돈다.
    """
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            check=False,
            capture_output=True,
        )
        return

    # CLI가 끝나면 Chrome과의 부모 관계가 사라지므로 먼저 찾아 둔다.
    process_groups = {process.pid, *find_descendant_groups(process.pid)}
    try:
        # SIGINT를 받은 CLI는 Chrome을 닫고 임시 프로필까지 지운 뒤 끝난다.
        with contextlib.suppress(ProcessLookupError, subprocess.TimeoutExpired):
            os.killpg(process.pid, signal.SIGINT)
            process.wait(timeout=CLI_SHUTDOWN_SECONDS)
    finally:
        # 답하지 않는 CLI와, CLI가 닫지 않고 남긴 Chrome은 강제 종료한다.
        for process_group in process_groups:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process_group, signal.SIGKILL)


def find_descendant_groups(root_pid: int) -> set[int]:
    """이 프로세스가 띄운 모든 자손의 프로세스 그룹."""
    parents: dict[int, int] = {}
    groups: dict[int, int] = {}
    for stat_path in Path("/proc").glob("[0-9]*/stat"):
        # 읽기 전에 끝난 프로세스는 건너뛴다.
        with contextlib.suppress(OSError):
            # 앞쪽의 프로세스 이름에는 공백도 괄호도 들어갈 수 있어 마지막 괄호 뒤부터 나눈다.
            _, parent, group = stat_path.read_bytes().rpartition(b")")[2].split()[:3]
            pid = int(stat_path.parent.name)
            parents[pid] = int(parent)
            groups[pid] = int(group)

    family = {root_pid}
    while children := {pid for pid, parent in parents.items() if parent in family} - family:
        family |= children
    return {groups[pid] for pid in family - {root_pid}}


def parse_lighthouse_output(output_path: Path) -> dict[str, Any]:
    with output_path.open(encoding="utf-8") as output_file:
        payload = json.load(output_file)

    if not isinstance(payload, dict):
        raise JSONDecodeError("Lighthouse output must be a JSON object.", "", 0)

    return payload


def read_category_score(raw_json: dict[str, Any], category_id: str) -> int | None:
    categories = raw_json.get("categories")
    if not isinstance(categories, dict):
        return None

    category = categories.get(category_id)
    if not isinstance(category, dict):
        return None

    score = category.get("score")
    if not isinstance(score, int | float):
        return None

    return round(float(score) * 100)


def read_audit_numeric_value(raw_json: dict[str, Any], audit_id: str) -> int | None:
    value = read_audit_value(raw_json, audit_id)
    return round(value) if value is not None else None


def read_audit_float_value(raw_json: dict[str, Any], audit_id: str) -> float | None:
    return read_audit_value(raw_json, audit_id)


def read_audit_value(raw_json: dict[str, Any], audit_id: str) -> float | None:
    audits = raw_json.get("audits")
    if not isinstance(audits, dict):
        return None

    audit = audits.get(audit_id)
    if not isinstance(audit, dict):
        return None

    value = audit.get("numericValue")
    if not isinstance(value, int | float):
        return None

    return float(value)


def extract_top_audits(
    raw_json: dict[str, Any],
    *,
    limit: int = TOP_AUDITS_LIMIT,
) -> list[dict[str, Any]]:
    """Pick the failed audits most worth fixing from a Lighthouse report.

    Audits scoring below the pass threshold are ranked by estimated savings
    first and worst score second, so performance opportunities with concrete
    time savings come before generic failed checks.
    """
    audits = raw_json.get("audits")
    categories = raw_json.get("categories")
    if not isinstance(audits, dict) or not isinstance(categories, dict):
        return []

    candidates: list[tuple[float, float, int, dict[str, Any]]] = []
    seen_audit_ids: set[str] = set()

    for category_id, category in categories.items():
        if not isinstance(category, dict):
            continue

        audit_refs = category.get("auditRefs")
        if not isinstance(audit_refs, list):
            continue

        for audit_ref in audit_refs:
            if not isinstance(audit_ref, dict):
                continue

            audit_id = audit_ref.get("id")
            if not isinstance(audit_id, str) or audit_id in seen_audit_ids:
                continue

            audit = audits.get(audit_id)
            if not isinstance(audit, dict):
                continue

            score = audit.get("score")
            if not isinstance(score, int | float) or float(score) >= TOP_AUDIT_SCORE_THRESHOLD:
                continue

            if audit.get("scoreDisplayMode") in SKIPPED_AUDIT_SCORE_DISPLAY_MODES:
                continue

            title = audit.get("title")
            if not isinstance(title, str) or not title.strip():
                continue

            seen_audit_ids.add(audit_id)
            savings_ms = read_audit_savings(audit, "overallSavingsMs")
            savings_bytes = read_audit_savings(audit, "overallSavingsBytes")
            top_audit: dict[str, Any] = {
                "id": audit_id,
                "category": str(category_id),
                "title": title.strip()[:TOP_AUDIT_TEXT_MAX_LENGTH],
                "display_value": read_audit_display_value(audit),
                "score": round(float(score), 2),
                "savings_ms": round(savings_ms) if savings_ms is not None else None,
                "savings_bytes": round(savings_bytes) if savings_bytes is not None else None,
            }
            candidates.append((-(savings_ms or 0.0), float(score), len(candidates), top_audit))

    candidates.sort(key=lambda candidate: candidate[:3])
    return [audit for *_, audit in candidates[:limit]]


def read_audit_display_value(audit: dict[str, Any]) -> str | None:
    display_value = audit.get("displayValue")
    if not isinstance(display_value, str) or not display_value.strip():
        return None

    return display_value.strip()[:TOP_AUDIT_TEXT_MAX_LENGTH]


def read_audit_savings(audit: dict[str, Any], key: str) -> float | None:
    details = audit.get("details")
    if not isinstance(details, dict):
        return None

    value = details.get(key)
    if not isinstance(value, int | float) or value <= 0:
        return None

    return float(value)


def failed_lighthouse_result(service_url: str, failure_reason: str) -> LighthouseScanResult:
    return LighthouseScanResult(
        service_url=service_url,
        is_successful=False,
        performance_score=None,
        accessibility_score=None,
        seo_score=None,
        best_practices_score=None,
        largest_contentful_paint_ms=None,
        cumulative_layout_shift=None,
        total_blocking_time_ms=None,
        raw_json=None,
        failure_reason=failure_reason,
    )
