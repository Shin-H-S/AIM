#!/usr/bin/env bash
# 이미지를 빌드하고, 실패하면 빌드 출력의 끝부분을 GitHub Actions 주석으로 남긴다.
#
# 빌드 실패는 의존성이나 베이스 이미지를 올릴 때 가장 먼저 나는 실패다. 그런데 주석이
# 없으면 실행 요약에는 "exit code 1"만 보이고, 원인은 로그인해야 열리는 작업 로그 안에
# 있다. 점검 스크립트(check-image.sh)가 결과를 주석으로 남기는 것과 같은 이유다.
#
# 사용법: scripts/build-image.sh <dockerfile> <tag>   (컨텍스트는 저장소 루트)
set -uo pipefail

usage="usage: build-image.sh <dockerfile> <tag>"
DOCKERFILE="${1:?$usage}"
TAG="${2:?$usage}"
TAIL_LINES=60

LOG="$(mktemp)"
trap 'rm -f "$LOG"' EXIT

# --progress=plain: 단계별 출력이 그대로 남아야 실패한 명령의 오류를 읽을 수 있다.
if docker build --progress=plain --file "$DOCKERFILE" --tag "$TAG" . 2>&1 | tee "$LOG"; then
  exit 0
fi

if [ "${GITHUB_ACTIONS:-}" = "true" ]; then
  message="$(tail -n "$TAIL_LINES" "$LOG")"
  message="${message//'%'/%25}"
  message="${message//$'\r'/%0D}"
  message="${message//$'\n'/%0A}"
  # 주석 제목에는 ':'을 쓸 수 없어 태그의 이름 부분만 쓴다.
  echo "::error title=${TAG%%:*} build::${message}"
fi

exit 1
