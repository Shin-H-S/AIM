# 단일 VM Docker Compose 배포 가이드

이 문서는 AIM을 VM 한 대에서 Docker Compose로 운영하기 위한 최소 배포 절차입니다.
현재 운영 환경은 Oracle Cloud Ampere A1(ARM, 도쿄)이며, 절차는 클라우드에 관계없이 동일합니다
(2026-07-17 GCP e2-medium에서 이전 — 이전·복구 절차는 [복구 런북](restore-runbook.md) 참고).

운영 목표는 단순합니다.

```text
VM (Docker Compose)
  ├─ Caddy
  ├─ Next.js Web
  ├─ FastAPI API
  ├─ Celery Worker
  ├─ Celery Beat
  ├─ PostgreSQL
  ├─ Redis
  └─ local artifact volume
```

Kubernetes, Kafka, 마이크로서비스 분리는 MVP 배포 범위에 넣지 않습니다.

## 1. 권장 VM 스펙

| 항목 | 현재 운영값 (Oracle A1) |
|---|---|
| Shape | VM.Standard.A1.Flex — 2 OCPU / 12GB (Always Free 한도 내) |
| OS | Ubuntu 24.04 LTS (arm64 — 스택 전체가 멀티아치 이미지라 x86과 절차 동일) |
| Boot volume | 45GB + 스왑 4GB |
| Firewall | 80, 443 허용 — **오라클은 OS iptables와 VCN 보안 목록 양쪽을 모두 열어야 한다** |
| SSH | 키 기반, 가능하면 내 IP로 제한 |

2vCPU/4GB급이면 동작하지만 Lighthouse·Playwright·빌드가 겹치면 스왑이 필요합니다. worker concurrency는 `1`로 유지합니다.

## 2. DNS 준비

운영 배포는 Web과 API를 별도 hostname으로 둡니다.

```text
aim.example.com      → VM static external IP
api.aim.example.com  → VM static external IP
```

DNS에는 다음 레코드를 추가합니다.

```text
Type: A
Name: aim
Value: VM static external IP

Type: A
Name: api.aim
Value: VM static external IP
```

실제 도메인에 맞게 `aim`과 `api.aim` 부분은 조정할 수 있습니다.

## 3. VM 기본 패키지 설치

VM에 SSH 접속 후 실행합니다.

```bash
sudo apt update
sudo apt upgrade -y
sudo apt install -y ca-certificates curl gnupg git
```

Docker 공식 저장소를 추가합니다.

```bash
sudo install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg \
  | sudo gpg --dearmor -o /etc/apt/keyrings/docker.gpg
sudo chmod a+r /etc/apt/keyrings/docker.gpg
```

```bash
echo \
  "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/ubuntu \
  $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
  | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null
```

```bash
sudo apt update
sudo apt install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
```

현재 사용자에게 Docker 권한을 부여합니다.

```bash
sudo usermod -aG docker $USER
```

SSH를 나갔다가 다시 접속한 뒤 확인합니다.

```bash
docker ps
docker compose version
```

## 4. AIM 저장소 준비

```bash
mkdir -p ~/apps
cd ~/apps
git clone https://github.com/Shin-H-S/AIM.git
cd AIM
```

배포하려는 브랜치 또는 태그로 이동합니다.

```bash
git checkout main
```

## 5. production 환경변수 작성

예시 파일을 복사합니다.

```bash
cp infra/env.production.example .env.production
```

반드시 바꿔야 하는 값입니다.

```text
AIM_WEB_HOSTNAME
AIM_API_HOSTNAME
NEXT_PUBLIC_API_URL
CORS_ALLOWED_ORIGINS
POSTGRES_PASSWORD
DATABASE_URL
JWT_SECRET_KEY
```

예시:

```env
AIM_WEB_HOSTNAME=aim.example.com
AIM_API_HOSTNAME=api.aim.example.com
NEXT_PUBLIC_API_URL=https://api.aim.example.com
CORS_ALLOWED_ORIGINS=["https://aim.example.com"]
POSTGRES_PASSWORD=replace-with-a-strong-database-password
DATABASE_URL=postgresql+psycopg://aim:replace-with-a-strong-database-password@postgres:5432/aim
JWT_SECRET_KEY=replace-with-a-long-random-production-secret
```

`JWT_SECRET_KEY`, `POSTGRES_PASSWORD`, SMTP password, `ANTHROPIC_API_KEY`는 Git에 커밋하지 않습니다.

## 6. 이미지 빌드

```bash
docker compose --env-file .env.production -f infra/compose.yaml build
```

`NEXT_PUBLIC_API_URL`은 Next.js build 시점에 반영됩니다. API hostname을 바꿨다면 web 이미지를 다시 빌드합니다.

## 7. DB migration 실행

서비스를 올리기 전에 migration을 한 번 실행합니다.

```bash
docker compose --env-file .env.production -f infra/compose.yaml run --rm migrate
```

## 8. 서비스 실행

```bash
docker compose --env-file .env.production -f infra/compose.yaml up -d
```

상태 확인:

```bash
docker compose --env-file .env.production -f infra/compose.yaml ps
```

로그 확인:

```bash
docker compose --env-file .env.production -f infra/compose.yaml logs -f caddy
docker compose --env-file .env.production -f infra/compose.yaml logs -f api
docker compose --env-file .env.production -f infra/compose.yaml logs -f worker
```

## 9. 배포 확인

브라우저에서 확인합니다.

```text
https://aim.example.com
https://api.aim.example.com/health
https://api.aim.example.com/health/database
```

확인할 것:

- Web 화면이 열린다.
- API health가 `ok`를 반환한다.
- DB health가 `ok`를 반환한다.
- Worker 로그에 Redis 연결 오류가 없다.
- Caddy 로그에 인증서 발급 오류가 없다.

## 10. 운영 명령

### 배포 스크립트 (권장)

코드 반영 배포는 스크립트 하나로 실행합니다. `git pull → 재빌드 → migration → 기동` 후,
배포 훅으로 AIM 자신에 대한 검사를 자동 트리거합니다(`deploy_ref` = 커밋 SHA).

```bash
cd ~/AIM
scripts/deploy.sh          # api worker beat web 전체
scripts/deploy.sh web      # 웹만 반영할 때
```

#### 빌드 전 디스크 점검

빌드는 새 레이어를 옛 이미지와 빌드 캐시 옆에 쌓고, 옛것은 교체가 끝난 뒤에야
지워집니다. 여유 없이 시작하면 배포 도중에 디스크가 차고, 같은 디스크를 쓰는
PostgreSQL이 멈춥니다(2026-12-04 전체 배포에서 60% → 96%). 그래서 스크립트는 빌드
전에 Docker가 쓰는 파일시스템의 여유를 확인합니다.

- 여유가 기준보다 적으면 빌드 캐시를 전부 비우고 다시 잽니다. 그 배포는 캐시 없이
  처음부터 빌드합니다.
- 그래도 모자라면 빌드하지 않고 멈춥니다. 실행 중인 서비스는 그대로입니다.
  `df -h /`와 `docker system df`로 무엇이 디스크를 쓰는지 확인합니다.
- 매 배포 로그에 `디스크 여유:` 줄이 세 번 남습니다 — 빌드 전, 빌드 후, 정리 후.
  빌드 직후가 디스크를 가장 많이 쓰는 순간이고, 빌드 전과의 차이가 그 빌드가 실제로
  쓴 양입니다. 정리 후 값은 다음 배포의 출발점이며, 이것이 기준 아래면 다음 배포가
  캐시 없이 돈다는 경고가 함께 찍힙니다.

| 환경변수 | 기본값 | 뜻 |
| --- | --- | --- |
| `AIM_DEPLOY_MIN_FREE_GB` | `18` | 빌드 전에 필요한 여유(GB 단위 정수). `0`이면 점검을 건너뜁니다 |
| `AIM_DEPLOY_BUILD_CACHE_KEEP` | `8GB` | 배포가 끝난 뒤 남겨 둘 빌드 캐시 상한 |

기준은 "캐시 없는 빌드가 쓰는 양 + 여유분"보다 크고 "평소(정리 후) 여유"보다 작아야
합니다. 18GB는 위 사고 때의 증가분(약 17GB)에 맞춰 정했고, Dockerfile의 레이어 순서를
고친 뒤(아래) 첫 배포에서 다시 쟀습니다(2026-12-04, 빌드 캐시가 빈 상태에서 이미지
전체를 새로 빌드).

| 시점 | 디스크 여유 |
| --- | --- |
| 빌드 전 | 24.2GB |
| 빌드 직후(가장 찼을 때) | 15.8GB |
| 정리 후 | 23.5GB |

캐시 없는 빌드가 쓰는 양이 약 17GB에서 8.4GB로 줄었습니다. 기준 18GB에서 출발해도
가장 찼을 때 약 9.6GB가 남고, 평소 여유는 기준보다 5.5GB 위에 있으므로 기준은 그대로
둡니다. 배포마다 "빌드 캐시를 전부 비웁니다"가 찍히기 시작하면 평소 여유가 기준
아래로 내려왔다는 뜻입니다 — 그대로 두면 모든 배포가 캐시 없는 빌드가 되므로,
디스크를 정리하거나 기준·캐시 상한을 조정합니다(위 실측으로는 기준을 14GB로 낮춰도
가장 찼을 때 5GB 넘게 남습니다).

점검 로직은 `bash scripts/test-deploy-disk-guard.sh`로 검증합니다(가짜 `docker`·`df`
위에서 실제 `deploy.sh`를 실행).

#### 이미지 레이어 순서

API·워커 Dockerfile은 "덜 바뀌는 것이 위" 순서를 지킵니다: 실행 계정 → 의존성(잠금
파일만) → (워커) Chromium → 소스. Docker는 입력이 바뀐 줄부터 그 아래를 전부 다시
만들므로, 소스 COPY 아래에 무거운 단계를 두면 코드 한 줄 수정에도 그 레이어가 통째로
새로 생깁니다. 마지막에 `chown -R`을 두는 것도 같은 문제입니다 — 소유자만 바꿔도 파일이
새 레이어에 복제됩니다.

실행 계정은 `aim`(999:999)으로 고정되어 있습니다. artifacts 볼륨의 파일이 uid 999
소유이고, 시나리오 시크릿 디렉토리는 gid 999에게만 읽기를 열어 두기 때문입니다.

GitHub Actions의 `Deploy tooling` 워크플로가 운영과 같은 arm64에서 두 이미지를 빌드해
이 순서(소스 변경 시 다시 만들어지는 레이어 64MB 이하), 실행 계정과 쓰기 권한, 앱
import와 마이그레이션 head, 워커의 Chromium·Lighthouse 실행과 두 브라우저가 주소 검사를
거쳐서만 연결하는지([ADR 0004](../decisions/0004-browser-egress-address-check.md))를
확인합니다. Dockerfile, 잠금 파일, 배포 스크립트, 브라우저를 띄우는 코드가 바뀐 push에서만
돕니다. 빌드나 점검이 실패하면 그 이유(빌드
출력의 끝부분, 실패한 점검의 출력)가 실행 요약에 주석으로 남으므로, 작업 로그를 열지
않아도 원인을 볼 수 있습니다.

배포 훅 토큰 준비(최초 1회): 웹의 프로젝트 설정 화면에서 Aim 프로젝트 토큰을 발급해
아래 파일에 저장합니다. 파일이 없으면 훅 호출만 건너뛰고 배포는 정상 진행됩니다.

```bash
mkdir -p ~/.config/aim && chmod 700 ~/.config/aim
printf '%s' '<발급한 aim_ 토큰>' > ~/.config/aim/deploy-token
chmod 600 ~/.config/aim/deploy-token
```

### 시나리오 시크릿 (선택)

시나리오 fill 값에 `{{secret:NAME}}` 참조를 쓰면 DB에는 참조만 저장되고, 워커가
실행 시점에 실제 값을 주입합니다. 시크릿은 프로젝트마다 따로 등록합니다. 시나리오는 자기
프로젝트에 등록된 값만 쓰고, 같은 이름이라도 프로젝트가 다르면 다른 값입니다. 실제 값은
두 곳에서 찾습니다(환경변수 우선):

1. 워커 환경변수 `SCENARIO_SECRET_<프로젝트 id>_<NAME>`. id는 하이픈을 빼고 대문자로
   적습니다. compose는 이 변수를 컨테이너에 넘기지 않으므로 운영에서는 2번을 씁니다.
2. VM의 시크릿 파일 `~/.config/aim/scenario-secrets/secrets.env`
   (`<프로젝트 id>.<NAME>=<VALUE>` 형식)

프로젝트 id는 프로젝트 화면 주소(`/projects/<id>`)에 보이는 값을 그대로(소문자, 하이픈
포함) 적습니다. 프로젝트 id가 없는 줄은 어느 프로젝트에서도 쓰이지 않습니다. 등록한 값은
그 프로젝트의 시나리오가 입력란에 넣을 수 있으므로, 그 프로젝트의 것인 값만 등록합니다.

compose는 **디렉토리**(`~/.config/aim/scenario-secrets`)를 워커에 읽기 전용으로
마운트합니다 — 파일 단독 마운트는 `sed -i`처럼 inode가 바뀌는 편집이 컨테이너에
반영되지 않는 함정이 있어 디렉토리 기준입니다. 최초 1회 만들어 둡니다:

```bash
mkdir -p ~/.config/aim/scenario-secrets && chmod 700 ~/.config/aim/scenario-secrets
touch ~/.config/aim/scenario-secrets/secrets.env
chmod 600 ~/.config/aim/scenario-secrets/secrets.env
# 예: printf '<프로젝트 id>.MONITOR_PASSWORD=<모니터 계정 비밀번호>\n' >> ~/.config/aim/scenario-secrets/secrets.env
```

파일은 매 시나리오 실행 시점에 읽으므로 값을 추가·수정해도 재시작이 필요 없습니다.
그 프로젝트에 등록되지 않은 이름을 참조한 스텝은 값을 넣지 않고 실패합니다. 실패 사유는
그 이름이 다른 프로젝트에 등록돼 있는지와 관계없이 같습니다.

주입한 값이 실행 결과의 글(스텝 오류, 콘솔 오류, 실패한 요청, 페이지 링크)에 그대로 또는
URL 인코딩된 꼴로 나타나면 `[masked]`로 가려서 저장합니다. 실패 스크린샷과, 페이지가 다른
꼴로 바꿔 내보낸 값은 가리지 못합니다. 그래서 시나리오에는 전용 모니터 계정을 씁니다.

### 수동 명령

서비스 재시작:

```bash
docker compose --env-file .env.production -f infra/compose.yaml restart
```

이미지 재빌드 후 반영:

```bash
docker compose --env-file .env.production -f infra/compose.yaml build
docker compose --env-file .env.production -f infra/compose.yaml up -d
```

서비스 중지:

```bash
docker compose --env-file .env.production -f infra/compose.yaml down
```

데이터까지 삭제하는 명령은 운영에서 사용하지 않습니다.

```bash
docker compose --env-file .env.production -f infra/compose.yaml down -v
```

### OS 유지보수 (분기 1회, 또는 `check`가 재부팅 필요를 알릴 때)

보안 패치는 `unattended-upgrades`가 매일 자동으로 넣습니다. 자동으로 되지 않는 것은
둘입니다: **재부팅**(새 커널·libc는 재부팅해야 실제로 적용됨)과 **보안 저장소 밖의
갱신**(Docker 엔진·containerd 등). 자동 재부팅은 꺼져 있습니다(Ubuntu 기본값). 그래서
무중단 일수는 "적용되지 않은 커널 패치의 나이"이기도 합니다 — 2026-12 점검에서 139일
무재부팅, 그 사이 커널 갱신 8회가 전부 미적용인 상태로 발견됐습니다.

```bash
cd ~/AIM
scripts/vm-maintenance.sh           # check — 읽기 전용 현황
scripts/vm-maintenance.sh apply     # DB 백업 → 패키지 갱신 → journal 상한 → 컨테이너 복귀 확인
scripts/vm-maintenance.sh reboot    # 사전 점검을 통과할 때만 재부팅
```

- 중단 시간: `apply`는 Docker 엔진이 갱신되면 컨테이너가 전부 잠깐 재시작되고,
  `reboot`은 1~2분입니다.
- `apply`는 수 분 걸립니다. SSH가 끊겨 dpkg가 중간에 멈추면 패키지 상태가 깨지므로
  세션과 분리해 실행합니다:
  `nohup scripts/vm-maintenance.sh apply > ~/backups/aim/vm-maintenance.log 2>&1 &`
- 진행 중인 검사가 있으면 `apply`·`reboot` 모두 거부합니다. 검사가 중간에 끊기면
  실패로 기록되고 그 실패가 인시던트·경보로 이어지기 때문입니다. 정기 검사 시각을
  피해 실행합니다.
- `reboot`은 재부팅 뒤 사람 손 없이 서비스가 돌아올 조건(docker·containerd 자동 기동,
  방화벽 규칙이 저장 파일에 있는지, 컨테이너 재시작 정책)을 먼저 확인하고, 하나라도
  어긋나면 중단합니다.
- 복귀 후 `check`로 커널이 올라갔는지, `docker compose ... ps`로 컨테이너가 전부
  떴는지, VM 밖에서 `https://api.qaaimsync.com/health`가 응답하는지 확인합니다.
- 새 커널로 부팅하지 못하면 OCI 콘솔의 시리얼 콘솔에서 GRUB 메뉴로 이전 커널을
  고릅니다 — `apply`는 아무것도 제거하지 않으므로 이전 커널이 남아 있습니다.

## 11. 백업

하루 1회 DB 백업(로컬 + 오프박스)을 사용합니다. 계층 구조·복구 절차·리허설 기준은
[복구 런북](restore-runbook.md)이 기준 문서입니다.

### PostgreSQL 자동 백업 (매일)

`scripts/backup-postgres.sh`가 pg_dump 결과를 gzip으로 `~/backups/aim/`에 저장하고(14일 보존,
`AIM_BACKUP_RETENTION_DAYS`로 조정), 이어서 오브젝트 스토리지로 오프박스 업로드합니다.
업로드는 쓰기 전용 Pre-Authenticated Request URL(`~/.config/aim/backup-par-url`, chmod 600)을
사용하므로 서버에 클라우드 자격증명이 없습니다.

VM에서 먼저 한 번 실행해 동작을 확인합니다.

```bash
chmod +x ~/AIM/scripts/backup-postgres.sh
~/AIM/scripts/backup-postgres.sh
```

crontab에 등록합니다. VM 시계는 UTC이므로 `0 18 * * *`이 매일 03:00 KST입니다. `crontab: command not found`가 나오면 이미지에 cron이 없는 것이므로 먼저 설치합니다(`sudo apt-get install -y cron && sudo systemctl enable --now cron`).

```bash
mkdir -p ~/backups/aim
( crontab -l 2>/dev/null | grep -v backup-postgres.sh; echo '0 18 * * * $HOME/AIM/scripts/backup-postgres.sh >> $HOME/backups/aim/backup.log 2>&1' ) | crontab -
```

### VM 자체 경보 (15분 크론)

`scripts/monitor-vm-health.sh`가 디스크 80%·스왑 50% 초과를 Discord webhook
(`~/.config/aim/ops-webhook`, chmod 600)으로 알립니다. 에지 트리거라 반복 발송하지 않습니다.

```bash
( crontab -l 2>/dev/null | grep -vF 'monitor-vm-health.sh'; \
  echo '*/15 * * * * $HOME/AIM/scripts/monitor-vm-health.sh >> $HOME/backups/aim/health.log 2>&1' ) | crontab -
scripts/monitor-vm-health.sh test   # 발송 경로 확인
```

### 서비스 메트릭 경보 (15분 크론)

`scripts/monitor-metrics.sh`가 `/metrics`를 읽어 검사 큐 정체(기본 3건 이상)와
조치 필요 인시던트를 같은 webhook으로 알립니다. VM 헬스와 마찬가지로 에지 트리거.
스크레이프 실패 자체도 경보합니다 — 감시가 눈을 감은 상태를 조용히 두지 않기 위해서입니다.

```bash
( crontab -l 2>/dev/null | grep -vF 'monitor-metrics.sh'; \
  echo '*/15 * * * * $HOME/AIM/scripts/monitor-metrics.sh >> $HOME/backups/aim/health.log 2>&1' ) | crontab -
```

### VM 밖 감시

위의 두 크론은 VM 안에서 돕니다. VM이 통째로 죽으면 경보도 같이 죽으므로, VM 유실은
반드시 VM 밖에서 봐야 합니다. 두 줄로 둡니다.

1. **1차 — 외부 업타임 모니터**(UptimeRobot 무료, 5분 간격). 저장소 활동과 무관하게
   돕니다. 모니터는 두 개가 필요합니다: `https://qaaimsync.com`(웹)과
   `https://api.qaaimsync.com/health`(API). 웹만 등록하면 API만 죽은 경우를 놓칩니다.
   유형은 둘 다 HTTP(s)입니다. 이 유형은 기본으로 HEAD 요청을 보내므로 `/health`는
   HEAD에도 GET과 같은 헤더로 200을 돌려줍니다. 이 처리가 빠지면 API가 정상이어도
   모니터에는 405로 Down이 찍힙니다(2026-12-07에 실제로 겪었습니다).
2. **2차 — GitHub Actions `uptime` 워크플로.** 같은 두 주소를 프로브하고, 저장소 시크릿
   `OPS_WEBHOOK_URL`에 webhook URL이 있으면 Discord로도 알립니다(없으면 GitHub 실패
   메일만).

2차를 1차로 믿으면 안 됩니다. GitHub은 스케줄 실행을 보장하지 않습니다 — cron은
15분(하루 96회)인데 2026-12-03 실측으로는 8월 하루 22회에서 12월 초 하루 1회까지
줄어 있었습니다. 저장소에 커밋이 없던 넉 달과 겹칩니다(인과는 확인하지 못했습니다).
공개 저장소는 무활동 60일이면 예약 워크플로가 비활성화되기도 합니다. 저장소를 비워
둘수록 감시가 느슨해지는 구조입니다.

두 줄 모두 방치하면 조용히 멈출 수 있는 외부 계정에 걸려 있으므로, 분기 점검 때 함께
확인합니다: 업타임 모니터가 켜져 있고 최근 응답이 기록되는지, GitHub Actions 탭에서
`uptime`의 마지막 실행이 언제인지.

### 수동 백업

```bash
mkdir -p ~/backups/aim
docker compose --env-file .env.production -f infra/compose.yaml exec -T postgres \
  pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB" > ~/backups/aim/aim-$(date +%Y%m%d-%H%M%S).sql
```

## 12. 운영 주의사항

- 외부에는 80/443만 공개합니다.
- PostgreSQL `5432`, Redis `6379`, API `8000`, Web `3000` 포트는 외부에 열지 않습니다.
- `CELERY_WORKER_CONCURRENCY=1`로 시작합니다.
- Lighthouse와 Playwright는 CPU/RAM 사용량이 크므로 동시 scan 수를 작게 유지합니다.
- local artifact volume은 디스크를 사용하므로 주기적으로 용량을 확인합니다.
- 컨테이너 로그는 compose의 logging 설정으로 서비스당 최대 100MB(20MB x 5개 파일)로 회전합니다. 설정을 바꾼 뒤에는 `up -d`로 컨테이너가 재생성되어야 적용됩니다.
- 클라우드 예산·비용 알림을 설정합니다. `deploy.sh`가 빌드 전에 디스크 여유를 확인하고, 배포마다 빌드 캐시를 상한(기본 8GB) 내로 정리합니다(위 "빌드 전 디스크 점검").

## 13. 현재 제한

- artifact storage는 현재 local backend만 구현되어 있습니다.
- Cloud Storage, Secret Manager, Cloud SQL 분리는 이후 단계입니다.
- 이메일 발송은 SMTP 설정이 있어야 실제 전송됩니다.
- `ANTHROPIC_API_KEY`가 비어 있으면 deterministic AI report generator를 사용합니다.
