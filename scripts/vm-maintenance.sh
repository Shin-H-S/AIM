#!/usr/bin/env bash
# AIM 운영 VM OS 유지보수 — 자동으로 되지 않는 패치와 재부팅을 한 번에 처리한다.
#
# 보안 패치는 unattended-upgrades가 매일 넣는다. 자동으로 되지 않는 것은 둘이다.
#   1) 재부팅 — 새 커널·libc는 재부팅해야 실제로 적용된다.
#   2) 보안 저장소 밖의 갱신 — Docker 엔진·containerd(Docker 저장소), noble-updates.
# 2026-12 점검에서 139일 무재부팅, 그 사이 커널이 8번 갱신됐는데 한 번도 적용되지
# 않은 상태로 발견된 것이 계기다. 무중단처럼 보이는 가동 일수는 사실 "적용되지 않은
# 패치의 나이"이기도 하다.
#
# 사용법 (VM의 저장소 루트 기준):
#   scripts/vm-maintenance.sh            # check — 읽기 전용 현황
#   scripts/vm-maintenance.sh apply      # DB 백업 → 패키지 갱신 → journal 상한
#   scripts/vm-maintenance.sh reboot     # 사전 점검 후 재부팅
#
# 중단 시간: apply는 Docker 엔진이 갱신되면 데몬이 재시작돼 컨테이너가 전부 잠깐
# 내려간다(restart: unless-stopped라 자동 복귀). reboot은 1~2분이다. 진행 중인
# 검사가 있으면 둘 다 거부한다 — 검사가 중간에 끊기면 실패로 기록되고, 그 실패는
# 인시던트와 경보로 이어진다.
#
# apply는 수 분 걸린다. SSH가 끊겨 dpkg가 중간에 멈추면 패키지 상태가 깨지므로
# 세션과 분리해 실행한다:
#   nohup scripts/vm-maintenance.sh apply > ~/backups/aim/vm-maintenance.log 2>&1 &
#   tail -f ~/backups/aim/vm-maintenance.log
set -euo pipefail

export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

cd "$(dirname "$0")/.."

JOURNAL_MAX_USE="${AIM_JOURNAL_MAX_USE:-300M}"
JOURNAL_DROPIN="/etc/systemd/journald.conf.d/aim.conf"

compose() {
  docker compose --env-file .env.production -f infra/compose.yaml "$@"
}

# 대기·실행·분석 중인 검사 수. DB에 닿지 못하면 "모름"이지 "없음"이 아니므로
# 0으로 뭉개지 않고 실패시킨다.
active_check_runs() {
  compose exec -T postgres sh -c \
    'psql -tA -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "select count(*) from check_runs where status in ('"'"'QUEUED'"'"','"'"'RUNNING'"'"','"'"'ANALYZING'"'"')"' \
    </dev/null
}

refuse_if_checks_running() {
  local active
  if ! active="$(active_check_runs)"; then
    echo "진행 중인 검사 수를 확인하지 못했습니다(DB 미응답) — 중단합니다." >&2
    exit 1
  fi
  # 숫자가 아닌 응답도 "모름"이다 — 비교가 실패하며 조용히 통과하지 않게 먼저 거른다.
  case "$active" in
    '' | *[!0-9]*)
      echo "진행 중인 검사 수를 해석하지 못했습니다(응답: ${active:-빈 값}) — 중단합니다." >&2
      exit 1
      ;;
  esac
  if [ "$active" -gt 0 ]; then
    echo "진행 중인 검사가 ${active}건 있습니다 — 끝난 뒤 다시 실행하세요." >&2
    exit 1
  fi
}

newest_installed_kernel() {
  # shellcheck disable=SC2012
  ls /boot/vmlinuz-* 2>/dev/null | sed 's#/boot/vmlinuz-##' | sort -V | tail -1
}

# 재부팅 뒤 사람 손 없이 서비스가 돌아오는 조건. 하나라도 어긋나면 reboot을 막는다.
boot_persistence_problems() {
  local problems="" unit policy name
  for unit in docker containerd; do
    [ "$(systemctl is-enabled "$unit" 2>/dev/null)" = "enabled" ] \
      || problems+="  - ${unit} 서비스가 부팅 시 자동 기동이 아님"$'\n'
  done
  # 오라클은 OS iptables로 80/443을 여는데, 규칙이 영속화돼 있지 않으면 재부팅 뒤
  # 서비스는 떠 있어도 밖에서 닿지 않는다.
  if [ -d /etc/iptables ] && [ "$(systemctl is-enabled netfilter-persistent 2>/dev/null)" != "enabled" ]; then
    problems+="  - netfilter-persistent가 꺼져 있음(방화벽 규칙이 재부팅 뒤 사라짐)"$'\n'
  fi
  # 영속화가 켜져 있어도, 포트를 iptables 명령으로만 열고 저장하지 않았다면 그 규칙은
  # 파일에 없다. 지금 살아 있는 INPUT 규칙이 전부 저장 파일에 있는지 대조한다.
  if [ -f /etc/iptables/rules.v4 ]; then
    local live saved unsaved
    if live="$(sudo -n iptables-save -t filter 2>/dev/null)" \
      && saved="$(sudo -n cat /etc/iptables/rules.v4 2>/dev/null)"; then
      unsaved="$(comm -23 \
        <(grep '^-A INPUT' <<<"$live" | sort -u) \
        <(grep '^-A INPUT' <<<"$saved" | sort -u) | wc -l)"
      [ "$unsaved" -eq 0 ] \
        || problems+="  - 저장되지 않은 방화벽 INPUT 규칙 ${unsaved}개(재부팅 뒤 사라짐 — sudo netfilter-persistent save)"$'\n'
    else
      problems+="  - 방화벽 규칙이 저장돼 있는지 확인하지 못함(sudo 불가)"$'\n'
    fi
  fi
  while read -r name policy; do
    case "$policy" in
      unless-stopped | always) ;;
      *) problems+="  - 컨테이너 ${name}의 재시작 정책이 ${policy:-없음}"$'\n' ;;
    esac
  done < <(docker ps -q | xargs -r docker inspect -f '{{.Name}} {{.HostConfig.RestartPolicy.Name}}')
  printf '%s' "$problems"
}

show_status() {
  local running newest upgradable
  running="$(uname -r)"
  newest="$(newest_installed_kernel)"
  upgradable="$(apt list --upgradable 2>/dev/null | grep -c 'upgradable from' || true)"

  echo "가동: $(uptime -s) 부터"
  echo "커널: 실행 중 ${running} / 설치된 최신 ${newest:-확인 불가}"
  if [ -f /var/run/reboot-required ]; then
    echo "재부팅: 필요 ($(sort -u /var/run/reboot-required.pkgs 2>/dev/null | wc -l)개 패키지가 대기)"
  else
    echo "재부팅: 불필요"
  fi
  echo "갱신 대기 패키지: ${upgradable}개 (apt 목록 기준 — 최신 여부는 apply가 apt update로 갱신)"
  echo "journal: $(journalctl --disk-usage 2>/dev/null | sed 's/.*take up //; s/ in the file system.//')" \
    "/ 상한 $([ -f "$JOURNAL_DROPIN" ] && echo "설정됨" || echo "없음")"
  echo "디스크: $(df -h / | awk 'NR==2 {print $5 " 사용 (" $4 " 남음)"}')"

  local problems
  problems="$(boot_persistence_problems)"
  if [ -n "$problems" ]; then
    echo "부팅 후 자동 복귀: 문제 있음"
    printf '%s' "$problems"
  else
    echo "부팅 후 자동 복귀: 준비됨 (docker 자동 기동·방화벽 규칙 저장·컨테이너 재시작 정책)"
  fi

  local active
  if active="$(active_check_runs 2>/dev/null)"; then
    echo "진행 중인 검사: ${active}건"
  else
    echo "진행 중인 검사: 확인하지 못함"
  fi
}

apply_updates() {
  refuse_if_checks_running

  # 패키지 갱신이 데이터를 건드리지는 않지만, 직후에 재부팅이 이어진다. 되돌릴 수
  # 없는 일이 생겼을 때 돌아갈 지점을 지금 시각으로 당겨 둔다.
  echo "== 1) DB 백업 (로컬 + 오프박스)"
  scripts/backup-postgres.sh

  echo "== 2) 패키지 갱신"
  # Lock::Timeout: unattended-upgrades가 마침 돌고 있으면 실패하지 않고 기다린다.
  sudo apt-get -o DPkg::Lock::Timeout=300 update -q
  # --with-new-pkgs: 새 커널처럼 의존성으로 새 패키지가 필요한 갱신까지 받되, 무엇도
  # 제거하지는 않는다(dist-upgrade와의 차이). confold: 설정 파일 충돌 시 기존 것 유지.
  sudo DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a apt-get -y -q \
    -o DPkg::Lock::Timeout=300 \
    -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold \
    --with-new-pkgs upgrade

  echo "== 3) journal 상한 (${JOURNAL_MAX_USE})"
  if [ ! -f "$JOURNAL_DROPIN" ]; then
    sudo mkdir -p "$(dirname "$JOURNAL_DROPIN")"
    printf '[Journal]\nSystemMaxUse=%s\n' "$JOURNAL_MAX_USE" | sudo tee "$JOURNAL_DROPIN" >/dev/null
    sudo systemctl restart systemd-journald
  fi
  sudo journalctl --vacuum-size="$JOURNAL_MAX_USE" >/dev/null 2>&1 || true

  # Docker 엔진이 갱신됐다면 컨테이너가 방금 재시작됐다. 다 돌아왔는지 확인한다.
  echo "== 4) 컨테이너 복귀 확인"
  local expected running
  expected="$(compose config --services | grep -vx migrate | wc -l)"
  for _ in $(seq 1 30); do
    running="$(compose ps --status running --services 2>/dev/null | wc -l)"
    [ "$running" -ge "$expected" ] && break
    sleep 5
  done
  compose ps
  if [ "${running:-0}" -lt "$expected" ]; then
    echo "실행 중인 서비스가 ${running}/${expected}개입니다 — 재부팅 전에 원인을 확인하세요." >&2
    exit 1
  fi

  echo
  show_status
}

reboot_now() {
  refuse_if_checks_running

  local problems
  problems="$(boot_persistence_problems)"
  if [ -n "$problems" ]; then
    echo "재부팅 뒤 서비스가 스스로 돌아오지 못할 조건이 있습니다 — 중단합니다." >&2
    printf '%s' "$problems" >&2
    exit 1
  fi

  echo "재부팅합니다: 실행 중 $(uname -r) → 설치된 최신 $(newest_installed_kernel)"
  echo "복귀 후 scripts/vm-maintenance.sh 로 상태를 확인하세요."
  sudo systemctl reboot
}

case "${1:-check}" in
  check) show_status ;;
  apply) apply_updates ;;
  reboot) reboot_now ;;
  *)
    echo "사용법: $0 [check|apply|reboot]" >&2
    exit 2
    ;;
esac
