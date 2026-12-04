#!/usr/bin/env bash
# 이미지에서 "소스만 바뀐 배포가 다시 만들어야 하는 레이어"의 크기를 재고, 한도를
# 넘으면 실패한다.
#
# 배포는 매번 이미지를 다시 빌드한다. Docker는 Dockerfile에서 입력이 바뀐 줄부터 그
# 아래를 전부 다시 만들므로, 소스 COPY 아래에 무거운 단계가 있으면 코드 한 줄 수정에도
# 그 레이어가 통째로 새로 생긴다. 새 레이어는 교체가 끝날 때까지 옛 이미지·빌드 캐시와
# 함께 디스크에 있고, 운영 VM은 그 디스크를 PostgreSQL과 나눠 쓴다.
#
# 2026-12-04 배포에서 실제로 그랬다. 워커 이미지는 소스 COPY 아래에 Chromium 설치
# (1.33GB)와 chown -R(1.29GB — 소유자만 바꿔도 파일이 통째로 새 레이어에 복제된다)이
# 있었고, 배포 중에 디스크가 60%에서 96%까지 찼다.
#
# 사용법: scripts/check-image-layers.sh <image> [한도 MB, 기본 64]
set -euo pipefail

usage="usage: check-image-layers.sh <image> [budget-mb]"
IMAGE="${1:?$usage}"
BUDGET_MB="${2:-64}"

# docker history는 최신 레이어부터 출력한다. 빌드 순서로 첫 소스 COPY는 출력에서
# 마지막으로 일치하는 줄이고, 맨 위부터 그 줄까지의 합이 소스 변경 시 재생성되는 양이다.
HISTORY="$(docker history --no-trunc --human=false --format '{{.Size}}\t{{.CreatedBy}}' "$IMAGE")"
REBUILT_BYTES="$(
  awk -F'\t' '
    { size[NR] = $1; if (index($2, "COPY") && $2 ~ "apps/[a-z]+/src") boundary = NR }
    END {
      if (!boundary) exit 1
      for (i = 1; i <= boundary; i++) total += size[i]
      printf "%d\n", total
    }' <<< "$HISTORY"
)" || {
  echo "${IMAGE}: 소스 COPY 레이어(apps/*/src)를 찾지 못했습니다 — 이 점검이 Dockerfile 구조를 따라가지 못하고 있습니다." >&2
  exit 1
}

# 소스는 1MB가 안 되므로 정수 MB로 적으면 0MB가 되어 측정이 헛돈 것처럼 보인다.
# 소수 한 자리까지 적는다(내림).
REBUILT_KB=$((REBUILT_BYTES / 1024))
REBUILT_MB="$((REBUILT_KB / 1024)).$(((REBUILT_KB % 1024) * 10 / 1024))"
MESSAGE="${IMAGE}: 소스만 바뀌어도 다시 만들어지는 레이어 ${REBUILT_MB}MB (한도 ${BUDGET_MB}MB)"

if [ "$REBUILT_KB" -gt "$((BUDGET_MB * 1024))" ]; then
  echo "FAIL - ${MESSAGE}"
  echo "       소스 COPY 아래(빌드 순서)의 레이어:"
  awk -F'\t' '
    { size[NR] = $1; step[NR] = $2; if (index($2, "COPY") && $2 ~ "apps/[a-z]+/src") boundary = NR }
    END { for (i = boundary; i >= 1; i--) printf "       %7.1f MB  %s\n", size[i] / 1024 / 1024, substr(step[i], 1, 110) }
  ' <<< "$HISTORY"
  if [ "${GITHUB_ACTIONS:-}" = "true" ]; then
    echo "::error title=Image layer budget::${MESSAGE}"
  fi
  exit 1
fi

echo "ok   - ${MESSAGE}"
if [ "${GITHUB_ACTIONS:-}" = "true" ]; then
  echo "::notice title=Image layer budget::${MESSAGE}"
fi
