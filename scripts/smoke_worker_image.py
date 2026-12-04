"""워커 이미지 안에서 실행하는 스모크 테스트.

`scripts/check-image.sh`가 빌드한 이미지에 표준 입력으로 넣어, 이미지의 실행 계정으로
돌린다. 운영 코드가 브라우저를 띄우는 경로를 그대로 부르므로 Chromium·시스템
라이브러리·Lighthouse·파일 권한이 한꺼번에 맞아야 통과한다.

플래그를 여기에 베껴 쓰지 않고 운영 함수를 부르는 이유: 베낀 값은 운영 코드가 바뀌어도
옛 값으로 통과한다. 함수 이름이 바뀌면 mypy가 CI에서 먼저 잡는다.
"""

import functools
import http.server
import tempfile
import threading
from pathlib import Path

from aim_worker.lighthouse import (
    build_lighthouse_command,
    parse_lighthouse_output,
    read_category_score,
    run_lighthouse_command,
)
from aim_worker.playwright_runner import run_playwright_scenario

LIGHTHOUSE_TIMEOUT_SECONDS = 120

PAGE = """<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>AIM worker image smoke test</title>
  </head>
  <body>
    <main><h1>AIM worker image smoke test</h1></main>
  </body>
</html>
"""


def check_scenario_browser() -> None:
    # 단계가 없어도 운영과 같은 인자로 Chromium을 띄우고 페이지를 연 뒤 닫는다.
    result = run_playwright_scenario([])
    if not result.is_successful:
        raise SystemExit(f"Scenario browser failed: {result.failure_reason}")
    print("ok: Playwright launched Chromium with the production launch options")


def check_lighthouse() -> None:
    with tempfile.TemporaryDirectory() as directory:
        site = Path(directory)
        (site / "index.html").write_text(PAGE, encoding="utf-8")
        output_path = site / "lighthouse.json"

        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=directory)
        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                completed = run_lighthouse_command(
                    build_lighthouse_command(
                        lighthouse_command="lighthouse",
                        service_url=f"http://127.0.0.1:{server.server_port}/",
                        output_path=output_path,
                    ),
                    LIGHTHOUSE_TIMEOUT_SECONDS,
                )
            finally:
                server.shutdown()

        if completed.returncode != 0:
            raise SystemExit(
                f"Lighthouse exited with {completed.returncode}:\n{completed.stderr[-2000:]}"
            )

        score = read_category_score(parse_lighthouse_output(output_path), "performance")
        if score is None:
            raise SystemExit("Lighthouse finished without a performance score.")
        print(f"ok: Lighthouse audited a local page (performance {score})")


if __name__ == "__main__":
    check_scenario_browser()
    check_lighthouse()
