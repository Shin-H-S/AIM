#!/usr/bin/env bash
# AIM 운영 VM 배포 스크립트.
# git pull 후 지정한 서비스를 재빌드·기동하고 migration을 적용한 뒤,
# 배포 훅으로 AIM 자신에 대한 검사를 자동 트리거한다(dogfooding).
#
# 사용법 (VM의 저장소 루트 기준):
#   scripts/deploy.sh              # api worker beat web 전체
#   scripts/deploy.sh web          # web만
#
# 배포 훅 토큰은 ~/.config/aim/deploy-token 에서 읽는다.
# 토큰 파일이 없으면 훅 호출만 건너뛰고 배포는 정상 진행된다.
#
# 빌드 전에 디스크 여유를 확인하고, 모자라면 빌드 캐시를 비운 뒤에도 모자랄 때
# 빌드하지 않고 멈춘다. 기준은 AIM_DEPLOY_MIN_FREE_GB(기본 18, 0이면 생략).
# 검증: bash scripts/test-deploy-disk-guard.sh
set -euo pipefail

cd "$(dirname "$0")/.."

# git pull은 이 스크립트 자신도 바꾼다. 그런데 pull 이후의 나머지 줄은 이미
# 실행 중인 옛 내용이라, 스크립트를 고친 배포는 **그 변경이 적용되지 않은 채**
# 돌아간다. 2026-07-28 배포에서 실제로 이것 때문에 worker-agent가 빠진 채
# 배포됐다(서비스 목록이 pull 이전에 평가됨).
#
# 그래서 pull을 가장 먼저 하고 즉시 새 스크립트로 자신을 교체한다. 인자는 그대로
# 넘기고, 환경변수로 재진입을 표시해 무한 루프를 막는다. exec을 pull 바로 뒤에
# 두는 이유는 bash가 스크립트를 청크 단위로 읽기 때문이다 — 파일이 바뀐 뒤
# 더 읽을 일이 없어야 실행이 뒤틀리지 않는다.
if [ "${AIM_DEPLOY_REEXECED:-}" != "1" ]; then
  git pull --ff-only
  export AIM_DEPLOY_REEXECED=1
  exec "$0" "$@"
fi

# 이 저장소에서 빌드해 배포하는 애플리케이션 서비스.
DEFAULT_SERVICES=(api worker worker-agent beat web)
# 이미지를 그대로 쓰는 서비스 — 배포 때 재빌드하지 않는다.
INFRA_SERVICES=(postgres redis caddy)

SERVICES=("$@")
DEPLOY_EVERYTHING=0
if [ "${#SERVICES[@]}" -eq 0 ]; then
  SERVICES=("${DEFAULT_SERVICES[@]}")
  DEPLOY_EVERYTHING=1
fi

compose() {
  docker compose --env-file .env.production -f infra/compose.yaml "$@"
}

# compose에 새 서비스를 추가하고 이 목록에 넣는 것을 잊으면, 그 서비스는 배포되지
# 않은 채 조용히 빠진다. 큐를 소비하는 워커가 그렇게 빠지면 태스크가 실행되지
# 않고 쌓이기만 하는데, 어디에도 오류가 나지 않아 알아채기 어렵다.
UNKNOWN_SERVICES="$(
  comm -23 \
    <(compose config --services | sort) \
    <(printf '%s\n' "${DEFAULT_SERVICES[@]}" "${INFRA_SERVICES[@]}" | sort)
)"
if [ -n "$UNKNOWN_SERVICES" ]; then
  echo "배포 대상에 없는 compose 서비스가 있습니다: ${UNKNOWN_SERVICES}" >&2
  echo "scripts/deploy.sh의 DEFAULT_SERVICES 또는 INFRA_SERVICES에 추가하세요." >&2
  exit 1
fi

# Docker가 이미지와 빌드 캐시를 두는 파일시스템의 여유 공간(KB). 둘이 서로 다른
# 파일시스템이면 더 적은 쪽을 돌려준다 — 어느 쪽이 차도 빌드는 실패한다.
docker_free_kb() {
  local dir free_kb
  local dirs=()
  for dir in /var/lib/docker /var/lib/containerd; do
    if [ -d "$dir" ]; then
      dirs+=("$dir")
    fi
  done
  if [ "${#dirs[@]}" -eq 0 ]; then
    dirs=(/)
  fi
  free_kb="$(df -k --output=avail "${dirs[@]}" | tail -n +2 | tr -dc '0-9\n' | sort -n | head -n 1)" || true
  if [ -z "$free_kb" ]; then
    return 1
  fi
  echo "$free_kb"
}

# KB를 소수 한 자리 GB로 적는다(내림).
format_gb() {
  echo "$(($1 / 1048576)).$((($1 % 1048576) * 10 / 1048576))"
}

# 여유 공간을 FREE_KB에 읽어 온다. 읽지 못하면 빌드 전에 멈춘다 — 모르는 채로
# 빌드하면 이 점검이 막으려던 일을 그대로 겪는다.
read_free_kb_or_abort() {
  FREE_KB="$(docker_free_kb)" || {
    echo "디스크 여유 공간을 읽지 못해 빌드하지 않고 중단합니다." >&2
    echo "원인을 바로 고칠 수 없다면 AIM_DEPLOY_MIN_FREE_GB=0으로 점검을 건너뛸 수 있습니다." >&2
    exit 1
  }
}

# 빌드 전에 디스크 여유를 확인한다. 빌드는 새 레이어를 옛 이미지와 빌드 캐시 옆에
# 쌓고, 옛것은 교체가 끝난 뒤에야 지워진다. 그 사이에 디스크가 차면 빌드만 실패하는
# 것이 아니다 — 같은 디스크를 쓰는 PostgreSQL이 쓰지 못해 서비스가 멈춘다.
# 2026-12-04 전체 배포에서 디스크가 60%에서 96%까지 찼다(약 17GB 증가).
#
# 모자라면 빌드 캐시를 전부 비우고 다시 잰다. 캐시는 지워도 다시 만들 수 있는 유일한
# 큰 덩어리다(이미지는 지금 돌고 있는 컨테이너가 쓰고 있다). 그래도 모자라면 빌드를
# 시작하지 않는다 — 여기서 멈추면 실행 중인 서비스는 그대로다.
#
# 기준 18GB는 위 실측 증가분보다 조금 크게 잡은 값이다. 이 스크립트는 빌드 전,
# 빌드 후, 정리 후의 여유를 남기므로(빌드 전후의 차이가 실제로 쓴 양), 그 기록을 보고
# 조정한다. 0이면 점검을 건너뛴다.
MIN_FREE_GB="${AIM_DEPLOY_MIN_FREE_GB:-18}"
case "$MIN_FREE_GB" in
  *[!0-9]*)
    echo "AIM_DEPLOY_MIN_FREE_GB는 GB 단위의 0 이상 정수여야 합니다(단위를 붙이지 않습니다): ${MIN_FREE_GB}" >&2
    exit 1
    ;;
esac
MIN_FREE_KB=$((10#$MIN_FREE_GB * 1024 * 1024))

if [ "$MIN_FREE_KB" -gt 0 ]; then
  read_free_kb_or_abort
  if [ "$FREE_KB" -lt "$MIN_FREE_KB" ]; then
    echo "디스크 여유 $(format_gb "$FREE_KB")GB — 기준 ${MIN_FREE_GB}GB에 못 미쳐 빌드 캐시를 전부 비웁니다. 이번 빌드는 캐시 없이 처음부터 돕니다."
    docker builder prune --all --force >/dev/null
    read_free_kb_or_abort
    if [ "$FREE_KB" -lt "$MIN_FREE_KB" ]; then
      echo "빌드 캐시를 비워도 디스크 여유가 $(format_gb "$FREE_KB")GB입니다(기준 ${MIN_FREE_GB}GB). 빌드하지 않고 중단합니다 — 실행 중인 서비스는 그대로입니다." >&2
      echo "무엇이 디스크를 쓰는지 확인하세요: df -h / 와 docker system df" >&2
      echo "기준은 AIM_DEPLOY_MIN_FREE_GB로 바꿀 수 있습니다(GB 단위 정수, 0이면 점검 생략)." >&2
      exit 1
    fi
  fi
  FREE_KB_BEFORE_BUILD="$FREE_KB"
  # 빌드가 도중에 실패해도 출발점은 남도록, 빌드 전에 적는다.
  echo "디스크 여유: 빌드 전 $(format_gb "$FREE_KB")GB (기준 ${MIN_FREE_GB}GB)."
fi

compose build "${SERVICES[@]}"

# 빌드 직후가 디스크를 가장 많이 쓰는 순간이다 — 새 이미지와 옛 이미지, 캐시가 함께
# 있다. 빌드 전과의 차이가 이번 빌드가 실제로 쓴 양이고, 위 기준을 조정할 근거다.
if [ "$MIN_FREE_KB" -gt 0 ]; then
  if FREE_KB="$(docker_free_kb)"; then
    echo "디스크 여유: 빌드 후 $(format_gb "$FREE_KB")GB (빌드 전 $(format_gb "$FREE_KB_BEFORE_BUILD")GB)."
  else
    echo "디스크 여유: 빌드 후 값을 읽지 못했습니다." >&2
  fi
fi

compose run --rm migrate

# 전체 배포에서는 인프라 서비스까지 compose 정의에 수렴시킨다. 빌드는 하지 않지만
# `up -d`는 정의가 바뀐 컨테이너만 재생성하고 나머지는 건드리지 않는다.
#
# 이게 없으면 compose.yaml에서 인프라 서비스의 정의를 바꿔도 배포에 반영되지
# 않는다. Caddyfile을 디렉토리 마운트로 바꿨을 때 실제로 그랬다 — 배포는
# 성공했는데 caddy는 옛 마운트를 그대로 들고 있었고, 그 경로는 이미 사라진
# 뒤라 컨테이너가 재시작되면 뜨지 못하는 상태였다(2026-07-28).
#
# 서비스를 명시해 부른 경우(`deploy.sh web`)는 그 서비스만 건드린다.
if [ "$DEPLOY_EVERYTHING" -eq 1 ]; then
  compose up -d "${SERVICES[@]}" "${INFRA_SERVICES[@]}"
else
  compose up -d "${SERVICES[@]}"
fi

# Caddy는 설정 디렉토리를 마운트하므로 pull한 Caddyfile이 컨테이너에 그대로 보인다.
# reload는 무중단이고 인증서를 다시 받지도 않으므로 매번 해도 안전하다.
# 실패해도 배포 자체는 이미 끝났으므로 중단하지 않되, 조용히 넘어가면 보안 헤더가
# 적용되지 않은 사실을 모르게 되므로 크게 알린다.
if compose ps --status running --services 2>/dev/null | grep -qx caddy; then
  if compose exec -T caddy caddy reload --config /etc/caddy/Caddyfile >/dev/null 2>&1; then
    echo "caddy: 설정 reload 완료."
  else
    echo "caddy: reload 실패 — Caddyfile 변경이 적용되지 않았을 수 있습니다." >&2
  fi
fi

compose ps

# 매 배포마다 buildkit 캐시가 쌓여 디스크를 채우지 않도록 상한을 두고 정리하고,
# 재빌드로 dangling이 된 옛 이미지도 제거한다. 정리 실패가 배포를 실패시키지는 않는다.
#
# 다만 실패를 숨기지도 않는다. 조용히 실패하면 캐시가 상한 없이 쌓이고, 그 사실은
# 디스크가 찬 뒤에야 드러난다. 전에는 출력과 종료 코드를 모두 버렸는데, 그래서 운영
# VM의 Docker(29.10.1)가 --keep-storage를 deprecated로 경고하는 것도 보이지 않았다
# (같은 뜻의 새 이름이 --reserved-space다). 그 옵션이 제거되면 정리는 아무 흔적 없이
# 멈췄을 것이다.
BUILD_CACHE_KEEP="${AIM_DEPLOY_BUILD_CACHE_KEEP:-8GB}"
CLEANUP_OK=1
docker builder prune --reserved-space "$BUILD_CACHE_KEEP" --force >/dev/null || CLEANUP_OK=0
docker image prune --force >/dev/null || CLEANUP_OK=0
if [ "$CLEANUP_OK" -eq 1 ]; then
  echo "docker 정리: 빌드 캐시 상한 ${BUILD_CACHE_KEEP} 유지, dangling 이미지 제거 완료."
else
  echo "docker 정리 실패 — 빌드 캐시나 옛 이미지가 남았을 수 있습니다. 위 오류와 docker system df를 확인하세요." >&2
fi

# 정리까지 끝난 지금의 여유가 다음 배포의 출발점이다. 이것이 기준 아래면 다음 배포는
# 빌드 캐시를 전부 비우고 시작한다 — 안전하지만 느리고, 그 상태가 이어지면 모든 배포가
# 캐시 없는 빌드가 된다. 다음 배포 때가 아니라 지금 알린다.
if [ "$MIN_FREE_KB" -gt 0 ] && FREE_KB="$(docker_free_kb)"; then
  if [ "$FREE_KB" -lt "$MIN_FREE_KB" ]; then
    echo "디스크 여유: 정리 후 $(format_gb "$FREE_KB")GB — 기준 ${MIN_FREE_GB}GB보다 적습니다. 다음 배포는 빌드 캐시를 전부 비우고 시작합니다." >&2
    echo "디스크를 정리하거나 AIM_DEPLOY_MIN_FREE_GB, AIM_DEPLOY_BUILD_CACHE_KEEP를 조정하세요." >&2
  else
    echo "디스크 여유: 정리 후 $(format_gb "$FREE_KB")GB (기준 ${MIN_FREE_GB}GB)."
  fi
fi

TOKEN_FILE="${AIM_DEPLOY_TOKEN_FILE:-$HOME/.config/aim/deploy-token}"
AIM_PROJECT_ID="${AIM_DEPLOY_PROJECT_ID:-51de8dd3-0b84-4cda-8b71-3795e7e92a53}"
HOOK_URL="${AIM_DEPLOY_HOOK_URL:-https://api.qaaimsync.com/hooks/projects/${AIM_PROJECT_ID}/check-runs}"

if [ ! -f "$TOKEN_FILE" ]; then
  echo "deploy hook: 토큰 파일(${TOKEN_FILE})이 없어 검사 트리거를 건너뜁니다."
  exit 0
fi

# 재기동 직후에는 컨테이너 워밍업(Next.js 첫 렌더 등) 때문에 Lighthouse 성능 점수에
# 노이즈가 생긴다. 잠시 대기해 배포 검사가 안정된 상태를 측정하게 한다. 0이면 생략.
WARMUP_SECONDS="${AIM_DEPLOY_WARMUP_SECONDS:-90}"
if [ "$WARMUP_SECONDS" -gt 0 ]; then
  echo "deploy hook: 워밍업 ${WARMUP_SECONDS}초 대기 후 검사를 트리거합니다."
  sleep "$WARMUP_SECONDS"
fi

DEPLOY_REF="$(git rev-parse --short HEAD)"
RESPONSE_FILE="$(mktemp)"
STATUS="$(curl -s -o "$RESPONSE_FILE" -w '%{http_code}' -X POST "$HOOK_URL" \
  -H "Authorization: Bearer $(cat "$TOKEN_FILE")" \
  -H "Content-Type: application/json" \
  -d "{\"deploy_ref\": \"${DEPLOY_REF}\"}")" || STATUS="000"

case "$STATUS" in
  201)
    echo "deploy hook: 배포 검사 시작됨 (deploy_ref=${DEPLOY_REF})"
    ;;
  409)
    echo "deploy hook: 이미 진행 중인 검사가 있어 건너뜁니다 (409)."
    ;;
  *)
    echo "deploy hook: 트리거 실패 (HTTP ${STATUS}) — $(cat "$RESPONSE_FILE" 2>/dev/null || true)"
    ;;
esac
rm -f "$RESPONSE_FILE"
