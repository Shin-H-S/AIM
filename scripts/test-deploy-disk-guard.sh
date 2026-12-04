#!/usr/bin/env bash
# scripts/deploy.sh의 빌드 전 디스크 점검을 검증한다.
#
# deploy.sh를 고쳐 쓰지 않고 **그대로** 실행한다. docker·df·git·curl·sleep만 PATH 앞에
# 둔 가짜 명령으로 바꾸고, 가짜 docker가 남긴 호출 기록으로 무엇을 했는지 확인한다.
# 점검 로직만 떼어 테스트하면 정작 중요한 것 — 점검이 빌드보다 먼저 실행되고, 모자라면
# 아무것도 바꾸지 않은 채 멈추는가 — 를 확인할 수 없다.
#
# 실행: bash scripts/test-deploy-disk-guard.sh
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WORK_DIR="$(mktemp -d)"
trap 'rm -rf "$WORK_DIR"' EXIT

STUB_DIR="$WORK_DIR/bin"
mkdir -p "$STUB_DIR"

# 가짜 docker: 받은 인자를 기록하고, deploy.sh가 출력을 읽는 호출에만 답한다.
cat > "$STUB_DIR/docker" <<'STUB'
#!/usr/bin/env bash
echo "$*" >> "$AIM_TEST_CALLS"
case "$*" in
  *"config --services"*)
    for service in api worker worker-agent beat web postgres redis caddy; do
      echo "$service"
    done
    ;;
  "builder prune --all"*)
    touch "$AIM_TEST_STATE_DIR/build-cache-pruned"
    ;;
  "builder prune "*)
    # 배포 끝의 캐시 상한 정리. 실패하는 상황을 흉내 낼 수 있다.
    if [ -n "${AIM_TEST_FAIL_CACHE_TRIM:-}" ]; then
      echo "simulated prune failure" >&2
      exit 1
    fi
    touch "$AIM_TEST_STATE_DIR/build-cache-trimmed"
    ;;
esac
STUB

# 가짜 df: 빌드 캐시를 비우기 전과 후에 서로 다른 여유 공간(KB)을 돌려준다. 값에 줄이
# 여럿이면 파일시스템이 여럿인 것처럼 한 줄씩 출력된다. AIM_TEST_FREE_KB_AFTER_TRIM을
# 주면 배포 끝의 정리가 지난 뒤에는 그 값을 돌려준다.
cat > "$STUB_DIR/df" <<'STUB'
#!/usr/bin/env bash
if [ -n "${AIM_TEST_FREE_KB_AFTER_TRIM:-}" ] && [ -e "$AIM_TEST_STATE_DIR/build-cache-trimmed" ]; then
  free_kb="$AIM_TEST_FREE_KB_AFTER_TRIM"
elif [ -e "$AIM_TEST_STATE_DIR/build-cache-pruned" ]; then
  free_kb="$AIM_TEST_FREE_KB_AFTER_PRUNE"
else
  free_kb="$AIM_TEST_FREE_KB"
fi
echo "    Avail"
echo "$free_kb"
STUB

# 이 테스트에서 불릴 일이 없는 명령들. 실수로 불려도 실제 동작(pull, 훅 호출, 대기)이
# 일어나지 않게 막아 둔다.
for name in git curl sleep; do
  cat > "$STUB_DIR/$name" <<'STUB'
#!/usr/bin/env bash
echo "$(basename "$0") $*" >> "$AIM_TEST_CALLS"
STUB
done
chmod +x "$STUB_DIR"/*

# 가짜 docker가 실제 docker보다 먼저 잡히지 않으면 이 테스트는 진짜 배포 명령을 실행한다.
if [ "$(PATH="$STUB_DIR:$PATH" command -v docker)" != "$STUB_DIR/docker" ]; then
  echo "가짜 docker가 PATH 맨 앞에 오지 않습니다 — 실제 docker를 건드리지 않도록 중단합니다." >&2
  exit 2
fi

GB_KB=$((1024 * 1024))
FAILURES=0

# deploy.sh를 가짜 명령 위에서 실행한다.
#   $1: 빌드 캐시를 비우기 전 여유 공간(KB)   $2: 비운 뒤 여유 공간(KB)
#   나머지: deploy.sh에 넘길 환경변수(NAME=VALUE)
run_deploy() {
  local free_kb="$1" free_kb_after_prune="$2"
  shift 2
  STATE_DIR="$(mktemp -d "$WORK_DIR/run.XXXXXX")"
  CALLS="$STATE_DIR/calls"
  : > "$CALLS"
  STATUS=0
  OUTPUT="$(
    env -u AIM_DEPLOY_MIN_FREE_GB "$@" \
      PATH="$STUB_DIR:$PATH" \
      AIM_TEST_CALLS="$CALLS" \
      AIM_TEST_STATE_DIR="$STATE_DIR" \
      AIM_TEST_FREE_KB="$free_kb" \
      AIM_TEST_FREE_KB_AFTER_PRUNE="$free_kb_after_prune" \
      AIM_DEPLOY_REEXECED=1 \
      AIM_DEPLOY_TOKEN_FILE="$STATE_DIR/no-deploy-token" \
      bash "$REPO_ROOT/scripts/deploy.sh" 2>&1
  )" || STATUS=$?
}

called() { grep -qE -- "$1" "$CALLS"; }
call_line() { grep -nE -- "$1" "$CALLS" | head -n 1 | cut -d: -f1; }

# $1: 시나리오 이름, $2: 0이면 통과
report() {
  if [ "$2" -eq 0 ]; then
    echo "ok   - $1"
    return
  fi
  FAILURES=$((FAILURES + 1))
  echo "FAIL - $1"
  echo "       exit status: ${STATUS}"
  echo "       output:"
  sed 's/^/         /' <<< "$OUTPUT"
  echo "       docker calls:"
  sed 's/^/         /' "$CALLS"
}

# 가짜 docker의 호출 기록에서 찾을 패턴.
BUILD=' build '
PRUNE_ALL='^builder prune --all'
MIGRATE=' run --rm migrate'
UP=' up -d '

run_deploy $((40 * GB_KB)) $((40 * GB_KB))
result=1
[ "$STATUS" -eq 0 ] && called "$BUILD" && called "$UP" && ! called "$PRUNE_ALL" && result=0
report "여유가 충분하면 빌드 캐시를 건드리지 않고 배포한다" "$result"

run_deploy $((5 * GB_KB)) $((40 * GB_KB))
result=1
[ "$STATUS" -eq 0 ] && called "$PRUNE_ALL" && called "$BUILD" && called "$UP" &&
  [ "$(call_line "$PRUNE_ALL")" -lt "$(call_line "$BUILD")" ] && result=0
report "여유가 모자라면 빌드 캐시를 먼저 비운 뒤 배포한다" "$result"

run_deploy $((5 * GB_KB)) $((6 * GB_KB))
result=1
[ "$STATUS" -ne 0 ] && called "$PRUNE_ALL" && ! called "$BUILD" && ! called "$MIGRATE" &&
  ! called "$UP" && grep -q 'AIM_DEPLOY_MIN_FREE_GB' <<< "$OUTPUT" && result=0
report "캐시를 비워도 모자라면 빌드·마이그레이션·재기동 없이 중단하며, 기준을 바꾸는 방법을 알려 준다" "$result"

run_deploy $((18 * GB_KB)) $((40 * GB_KB)) AIM_DEPLOY_MIN_FREE_GB=18
result=1
[ "$STATUS" -eq 0 ] && called "$BUILD" && ! called "$PRUNE_ALL" && result=0
report "여유가 기준과 정확히 같으면 충분한 것으로 본다" "$result"

run_deploy $((18 * GB_KB - 1)) $((40 * GB_KB)) AIM_DEPLOY_MIN_FREE_GB=18
result=1
[ "$STATUS" -eq 0 ] && called "$PRUNE_ALL" && called "$BUILD" && result=0
report "기준에 1KB라도 모자라면 모자란 것으로 본다(반올림으로 넘기지 않는다)" "$result"

run_deploy "$((40 * GB_KB))"$'\n'"$((5 * GB_KB))" $((40 * GB_KB))
result=1
[ "$STATUS" -eq 0 ] && called "$PRUNE_ALL" && called "$BUILD" && result=0
report "Docker가 쓰는 파일시스템이 여럿이면 가장 적은 여유를 기준으로 삼는다" "$result"

run_deploy $((40 * GB_KB + GB_KB / 2)) $((40 * GB_KB)) AIM_TEST_FREE_KB_AFTER_TRIM=$((38 * GB_KB))
result=1
[ "$STATUS" -eq 0 ] && grep -q '빌드 전 40.5GB' <<< "$OUTPUT" &&
  grep -q '빌드 후 40.5GB' <<< "$OUTPUT" && grep -q '정리 후 38.0GB' <<< "$OUTPUT" &&
  ! grep -q '다음 배포' <<< "$OUTPUT" && result=0
report "기준을 조정할 근거로 빌드 전, 빌드 후, 정리 후의 여유 공간을 남긴다" "$result"

run_deploy $((40 * GB_KB)) $((40 * GB_KB)) AIM_TEST_FREE_KB_AFTER_TRIM=$((17 * GB_KB))
result=1
[ "$STATUS" -eq 0 ] && called "$UP" && grep -q '정리 후 17.0GB' <<< "$OUTPUT" &&
  grep -q '다음 배포' <<< "$OUTPUT" && result=0
report "정리 후에도 여유가 기준 아래면, 다음 배포가 캐시 없이 돈다는 것을 미리 알린다" "$result"

run_deploy $((40 * GB_KB)) $((40 * GB_KB)) AIM_DEPLOY_MIN_FREE_GB=50
result=1
[ "$STATUS" -ne 0 ] && ! called "$BUILD" && result=0
report "기준은 AIM_DEPLOY_MIN_FREE_GB로 올릴 수 있다" "$result"

run_deploy $((1 * GB_KB)) $((1 * GB_KB)) AIM_DEPLOY_MIN_FREE_GB=0
result=1
[ "$STATUS" -eq 0 ] && called "$BUILD" && called "$UP" && ! called "$PRUNE_ALL" && result=0
report "AIM_DEPLOY_MIN_FREE_GB=0이면 점검을 건너뛴다" "$result"

run_deploy "" ""
result=1
[ "$STATUS" -ne 0 ] && ! called "$BUILD" && ! called "$UP" && result=0
report "여유 공간을 읽지 못하면 빌드하지 않는다" "$result"

run_deploy $((40 * GB_KB)) $((40 * GB_KB)) AIM_DEPLOY_MIN_FREE_GB=18GB
result=1
[ "$STATUS" -ne 0 ] && ! called "$BUILD" && result=0
report "기준이 정수가 아니면(예: 18GB) 점검을 조용히 건너뛰지 않고 중단한다" "$result"

run_deploy $((40 * GB_KB)) $((40 * GB_KB)) AIM_TEST_FAIL_CACHE_TRIM=1
result=1
[ "$STATUS" -eq 0 ] && called "$UP" && grep -q 'docker 정리 실패' <<< "$OUTPUT" && result=0
report "배포 뒤 캐시 정리가 실패해도 배포는 끝나고, 실패를 숨기지 않는다" "$result"

if [ "$FAILURES" -gt 0 ]; then
  echo "${FAILURES}개 실패"
  exit 1
fi
echo "전부 통과"
