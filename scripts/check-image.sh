#!/usr/bin/env bash
# 빌드한 이미지가 운영에서 맡을 일을 할 수 있는지, 컨테이너를 실제로 띄워 확인한다.
#
# pytest와 E2E는 소스를 직접 실행하므로 이미지 자체 — 실행 계정, 파일 소유권, 시스템
# 라이브러리, 브라우저 — 는 다른 어디에서도 검증되지 않는다. Dockerfile이나 베이스
# 이미지를 바꾸면 빌드는 성공하고 운영에서 처음 깨진다. 그 간극을 막는다.
#
# 사용법: scripts/check-image.sh <api|worker> <image>
set -uo pipefail

usage="usage: check-image.sh <api|worker> <image>"
KIND="${1:?$usage}"
IMAGE="${2:?$usage}"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
FAILED=0
PASSED=()

# GitHub Actions에서는 결과를 주석으로도 남긴다 — 로그를 열지 않아도 무엇이 깨졌는지,
# 무엇을 확인하고 통과했는지 보인다.
#   annotate <error|notice> <내용>
annotate() {
  [ "${GITHUB_ACTIONS:-}" = "true" ] || return 0
  local level="$1" message="$2"
  message="${message//'%'/%25}"
  message="${message//$'\r'/%0D}"
  message="${message//$'\n'/%0A}"
  echo "::${level} title=${KIND} image::${message}"
}

# check <이름> <명령...>: 명령이 성공하면 ok, 실패하면 출력 끝부분과 함께 FAIL.
check() {
  local name="$1" output
  shift
  if output="$("$@" 2>&1)"; then
    echo "ok   - ${name}"
    PASSED+=("$name")
    return
  fi
  FAILED=1
  echo "FAIL - ${name}"
  output="$(tail -n 25 <<< "$output")"
  sed 's/^/       /' <<< "$output"
  annotate error "${name}"$'\n'"${output}"
}

in_image() { docker run --rm "$IMAGE" "$@"; }

# API와 워커는 artifacts 볼륨을 함께 쓰고, 운영 볼륨의 파일은 uid 999 소유다. 시나리오
# 시크릿 디렉토리는 호스트에서 gid 999에게만 읽기를 열어 두었다. 그런데 이 번호는
# 이미지 빌드가 정한다(useradd --system이 비어 있는 번호를 고른다). Dockerfile의 순서나
# 베이스 이미지가 바뀌어 번호가 달라지면, 빌드는 성공한 채 운영에서 권한 오류가 난다.
runs_as_volume_owner() {
  local actual
  actual="$(in_image sh -c 'echo "$(id -un) $(id -u):$(id -g)"')" || return 1
  echo "실행 계정: ${actual} (기대: aim 999:999)"
  [ "$actual" = "aim 999:999" ]
}

can_write() {
  in_image sh -c 'for path in "$@"; do test -w "$path" || { echo "쓸 수 없음: $path"; exit 1; }; done' sh "$@"
}

# 컨테이너의 실행 명령은 `uvicorn aim_api.main:app`이다. 서버를 실제로 띄우려면 DB가
# 필요하므로, 명령이 있고 앱 모듈을 불러올 수 있는지까지만 본다.
api_starts() {
  in_image uvicorn --version && in_image python -c 'import aim_api.main'
}

# 워커·beat의 실행 명령은 `celery -A aim_worker.celery_app.celery_app ...`이다. 브로커
# 없이 확인할 수 있는 데까지 — 명령이 있고, 앱이 태스크 모듈을 불러와 등록하는지 — 본다.
worker_loads_tasks() {
  in_image celery --version && in_image python -c '
from aim_worker.celery_app import celery_app

celery_app.loader.import_default_modules()
names = sorted(name for name in celery_app.tasks if name.startswith("aim_worker."))
print(len(names), "tasks:", ", ".join(names))
if not names:
    raise SystemExit("no aim_worker tasks registered")
'
}

# migrate 서비스가 실행하는 것과 같은 설정 경로로 마이그레이션 스크립트를 읽는다.
api_finds_migration_head() {
  local heads
  heads="$(in_image alembic -c migrations/alembic.ini heads 2>&1)" || {
    echo "$heads"
    return 1
  }
  echo "$heads"
  grep -q '(head)' <<< "$heads"
}

# 운영 코드가 브라우저를 띄우는 경로를 이미지 안에서 그대로 실행한다.
worker_runs_browsers() {
  docker run --rm -i "$IMAGE" python - < "$SCRIPT_DIR/smoke_worker_image.py"
}

check "실행 계정이 볼륨 소유자(aim 999:999)와 같다" runs_as_volume_owner

case "$KIND" in
  api)
    check "아티팩트 디렉토리에 쓸 수 있다" can_write /data/aim/artifacts
    check "uvicorn이 있고 앱 모듈을 불러온다" api_starts
    check "마이그레이션 head를 찾는다" api_finds_migration_head
    ;;
  worker)
    # /app: beat가 작업 디렉토리에 celerybeat-schedule 파일을 쓴다.
    check "아티팩트 디렉토리와 작업 디렉토리에 쓸 수 있다" can_write /data/aim/artifacts /app
    check "celery가 있고 태스크를 불러온다" worker_loads_tasks
    check "시나리오 브라우저와 Lighthouse가 실제로 돈다" worker_runs_browsers
    ;;
  *)
    echo "$usage" >&2
    exit 2
    ;;
esac

if [ "$FAILED" -eq 0 ]; then
  annotate notice "통과 ${#PASSED[@]}개: $(printf '%s / ' "${PASSED[@]}" | sed 's| / $||')"
fi

exit "$FAILED"
