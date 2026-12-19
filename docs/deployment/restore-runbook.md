# 백업 복구 런북

운영 데이터(단일 VM, Docker Compose — 2026-07-17부터 오라클 클라우드 도쿄 A1)의 백업 구조와 복구 절차.
마지막 리허설: **2026-12-03 (성공, 오라클 — DB + 아티팩트 아카이브)**.

## 백업 구조

| 계층 | 내용 | 보존 | 복구 지점 |
|---|---|---|---|
| 로컬 덤프 | 매일 03:00 KST 크론 → `~/backups/aim/aim-*.sql.gz` | 14일 (`AIM_BACKUP_RETENTION_DAYS`) | 최대 24시간 전 |
| 오프박스 덤프 | 같은 크론이 OCI Object Storage `aim-db-backups` 버킷 `postgres/`로 업로드 | 수명 주기 미설정 (일 ~224KB라 무료 한도 영향 없음) | 최대 24시간 전 |
| 로컬 아티팩트 | 매주 월 03:30 KST 크론 → `~/backups/aim/aim-artifacts-*.tar.gz` | 28일 (`AIM_ARTIFACT_BACKUP_RETENTION_DAYS`) | 최대 7일 전 |
| 오프박스 아티팩트 | 같은 크론이 같은 버킷 `artifacts/`로 업로드 | 수명 주기 미설정 | 최대 7일 전 |
| (레거시) GCS 덤프 | `gs://aim-db-backups-ai-manager-501413/postgres/` — 오라클 이전 전 업로드분 | 30일 수명 주기로 자연 소멸 | 2026-07-17 이전 |

**아티팩트를 왜 따로 받나**: 실패 스크린샷·Lighthouse JSON은 AI 리포트가 참조하는 근거
본체다. DB에는 `storage_path`만 있으므로, 덤프만 복원하면 **모든 근거 링크가 깨진 리포트**가
복구된다. 덤프보다 크고 한 번 쓰이면 변하지 않으므로 주간으로 나눠 받는다.

- 크론 2줄 (VM 시계는 UTC):
  - `0 18 * * * $HOME/AIM/scripts/backup-postgres.sh >> $HOME/backups/aim/backup.log 2>&1`
  - `30 18 * * 0 $HOME/AIM/scripts/backup-artifacts.sh >> $HOME/backups/aim/backup.log 2>&1`
- 업로드는 **쓰기 전용 Pre-Authenticated Request URL**(`~/.config/aim/backup-par-url`, chmod 600)로 한다.
  서버에 자격증명이 없고 URL로는 읽기·목록·삭제가 불가능하다. 덮어쓰기 변조는 버킷 **오브젝트
  버전 관리**가 방어한다. GCS SA 키·HMAC 발급이 `iam.disableServiceAccountKeyCreation` 정책으로
  막혀 키리스 방식을 채택했다(2026-07-17).
- **PAR 만료 관리**: PAR에는 만료일이 있다(발급 시 +1년 권장). 만료되면 업로드가 조용히 실패하기
  시작한다(`backup.log`에 curl 오류, 로컬 덤프는 계속 쌓임). 갱신: OCI 콘솔 → 버킷 →
  Pre-Authenticated Requests → 새로 발급(Permit object writes) → 서버 파일 교체.
- **정규 백업에 없는 것**: `.env.production`, `~/.config/aim/deploy-token`, `~/.config/aim/scenario-secrets/`,
  `~/.config/aim/ops-webhook`, `~/.config/aim/backup-par-url` — 이 다섯은
  `scripts/backup-secrets-offbox.sh`(로컬 PC에서 실행)가 암호화 번들로 받아 둔다.
  시크릿을 바꿀 때마다 + 분기 리허설 때 함께 갱신. 암호는 비밀번호 관리자에 —
  암호를 잃으면 백업도 잃는다. 복호화:
  `openssl enc -d -aes-256-cbc -pbkdf2 -in <번들>.tar.gz.enc | tar -xzf -`
- 아티팩트 백업은 `docker compose exec api tar` 로 실행 중인 컨테이너에서 뜬다. 아카이브 직후
  `gzip -t` 로 무결성을 확인하므로, 깨진 tar가 성공으로 보고되지 않는다. 아카이브가
  `AIM_ARTIFACT_BACKUP_WARN_BYTES`(기본 2GiB)를 넘으면 로그에 경고가 남는다 —
  **보존 정리 태스크가 동작하지 않고 있다는 신호**다.
- **부트 볼륨 주간 백업(GCP 주간 스냅샷의 대체물)** — 콘솔 1회 작업:
  OCI 콘솔 → Storage → Block Storage → **Boot Volumes** → VM의 부트 볼륨 선택 →
  왼쪽 *Backup Policy* → **사용자 지정 정책 할당**(주 1회 증분, 보존 4개).
  미리 정의된 Silver/Gold는 보존 개수가 많아 Always Free 볼륨 백업 한도(5개)를
  넘을 수 있으므로 쓰지 않는다 — 주 1회·보존 4개면 한도 안에서 수동 백업 1개
  여유가 남는다(한도 수치는 콘솔의 Limits 페이지에서 확인). 정책 적용 후 첫
  백업이 생겼는지 다음 주에 *Boot Volume Backups* 목록으로 확인할 것.
  이 백업은 절차 B(VM 전체 유실)에서 "새 VM 생성 + 수동 재구성"을 "백업에서
  볼륨 복원"으로 줄여 준다 — 단 DB는 볼륨 백업 시점이 아니라 항상 최신 덤프로
  덮어 복원한다(절차 A).

## 절차 A — 데이터만 복구 (VM은 정상, 잘못된 데이터/삭제 복구)

**`worker`·`worker-agent`·`beat`를 멈춘 채로 복원한다.** 정리 작업은 데이터베이스에 기록이 없는
실행 폴더를 지우는데([결정 0007](../decisions/0007-per-account-usage-limits.md)), 복원 도중에는 아직
들어오지 않은 기록의 폴더가 그렇게 보일 수 있다. `worker-agent`는 정리 작업을 돌리지 않지만
데이터베이스 연결을 잡고 있을 수 있어 3단계의 `DROP DATABASE`가 "being accessed by other users"로
실패할 수 있고, 복원 도중에 조사 결과를 쓸 수 있다. 아래 1단계가 셋을 멈추고 4단계가 다시 올린다.

```bash
cd ~/AIM
# 1) 쓰기 경로 정지 (postgres·caddy는 유지)
docker compose --env-file .env.production -f infra/compose.yaml stop api worker worker-agent beat web

# 2) 복원할 덤프 선택 — 로컬 또는 오프박스에서
ls -t ~/backups/aim/aim-*.sql.gz | head -5
# 오프박스에서 받을 때: 업로드 PAR은 쓰기 전용이라 다운로드가 안 된다.
# OCI 콘솔(버킷 → 객체 → Download)로 받거나, 사용자 인증된 OCI CLI로:
#   oci os object get -bn aim-db-backups --name postgres/aim-YYYYMMDD-HHMMSS.sql.gz --file /tmp/aim-restore.sql.gz

# 3) DB 재생성 후 복원 (파괴적 — 대상 확인 후 실행)
source <(grep -E '^POSTGRES_(USER|DB)=' .env.production)
docker compose --env-file .env.production -f infra/compose.yaml exec -T postgres \
  psql -U "$POSTGRES_USER" -d postgres -c "DROP DATABASE \"$POSTGRES_DB\";" -c "CREATE DATABASE \"$POSTGRES_DB\";"
gunzip -c <덤프파일> | docker compose --env-file .env.production -f infra/compose.yaml exec -T postgres \
  psql -q -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1

# 4) 마이그레이션 헤드 확인 후 재기동
docker compose --env-file .env.production -f infra/compose.yaml exec -T postgres \
  psql -tA -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "select version_num from alembic_version;"
docker compose --env-file .env.production -f infra/compose.yaml run --rm migrate   # 덤프가 옛 스키마면 헤드까지 적용
docker compose --env-file .env.production -f infra/compose.yaml up -d
```

### A-2. 아티팩트도 함께 되돌려야 할 때

DB만 과거 시점으로 되돌리면 그 시점 이후 생성된 아티팩트 파일은 참조하는 레코드가 없어
고아가 되고, 반대로 되돌린 리포트가 참조하는 파일은 이미 정리됐을 수 있다.
근거 링크까지 복구해야 하면 아티팩트도 같은 시점 사본으로 맞춘다.

고아가 된 실행 폴더는 재기동한 뒤 정리 작업이 지운다. 언제인지는 정해져 있지 않다 — 재기동
직후일 수도 있고 몇 시간 뒤일 수도 있다(정리는 6시간 간격으로 돌지만, 배포로 `beat` 컨테이너가 새로
만들어지면 그 간격을 처음부터 다시 센다). 한 번에 지우는 폴더 수에는 상한이 있다
(`ARTIFACT_PURGE_BATCH_SIZE`, 기본 500). 남겨서 살펴봐야 하면 재기동 전에 볼륨 밖으로 복사해 둔다.

```bash
# 쓰기 경로가 멈춘 상태(위 1단계)에서 실행한다.
# api가 멈춰 있으면 exec는 "service is not running"으로 실패하므로, 같은 볼륨을 붙인
# 일회용 컨테이너(run --rm --no-deps)로 실행한다.
# 아티팩트는 주간 백업이라 덤프보다 오래된 시점일 수 있다 — 어느 쪽이 기준인지 먼저 정할 것.
ls -t ~/backups/aim/aim-artifacts-*.tar.gz | head -5

# 기존 내용을 비우고 아카이브를 푼다 (파괴적 — 대상 확인 후 실행)
docker compose --env-file .env.production -f infra/compose.yaml run --rm --no-deps -T api \
  sh -c 'rm -rf /data/aim/artifacts/* /data/aim/artifacts/.[!.]*' || true
docker compose --env-file .env.production -f infra/compose.yaml run --rm --no-deps -T api \
  tar -xzf - -C /data/aim/artifacts < <최신아티팩트아카이브>

# 검증: 아티팩트 레코드 수와 실제 파일 수가 근사한지
docker compose --env-file .env.production -f infra/compose.yaml run --rm --no-deps -T api \
  sh -c 'find /data/aim/artifacts -type f | wc -l'
source <(grep -E '^POSTGRES_(USER|DB)=' .env.production)
docker compose --env-file .env.production -f infra/compose.yaml exec -T postgres \
  psql -tA -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "select count(*) from artifacts;"
```

### A-3. 실수로 지운 프로젝트를 되살릴 때

프로젝트를 지우면 기록은 바로 사라지고, 결과 파일은 정리 작업이 다음에 돌 때 지운다. 그것이
언제인지는 정해져 있지 않다 — 지운 지 몇 분 뒤일 수도, 몇 시간 뒤일 수도 있다. 유예 1시간은 지운
시각이 아니라 그 폴더에 파일이 마지막으로 쓰인 시각부터 세므로, 어제 마지막으로 검사한 프로젝트의
파일은 정리가 도는 즉시 지워진다. 그래서 순서가 중요하다.

1. **먼저 정리 작업을 멈춘다.** 파일이 아직 남아 있을 때 멈춰야 한다.
   `docker compose --env-file .env.production -f infra/compose.yaml stop worker beat`
2. **절차 A의 1~3단계**로 지우기 전 시점의 덤프를 복원한다. 아직 재기동하지 않는다. 복원은 그 시점
   이후의 모든 변경을 되돌린다 — 다른 사용자의 것도 포함된다.
3. 지워진 결과 파일을 주간 아티팩트 아카이브에서 꺼낸다(아래 명령). **절차 A-2를 쓰지 않는다.**
   A-2는 볼륨을 비우고 아카이브 전체를 푸는 절차라, 프로젝트 하나를 되살리려다 다른 프로젝트가
   마지막 아카이브 뒤에 만든 파일을 모두 잃는다.
4. **절차 A의 4단계**로 재기동한다.

```bash
# 3단계. 복원한 DB가 가리키는 그 프로젝트의 파일만 꺼낸다. 아무것도 지우지 않고, 이미 있는
# 파일은 건드리지 않는다(--skip-old-files). 파일이 다 남아 있었다면 아무 일도 일어나지 않는다.
ARCHIVE=<지우기 전 시점의 아티팩트 아카이브>
PROJECT_ID=<되살린 프로젝트 id — 복원한 DB의 projects 표에서 찾는다>
source <(grep -E '^POSTGRES_(USER|DB)=' .env.production)

# 복원한 DB의 아티팩트 기록에서, 아카이브 안의 이름 형식으로 파일 목록을 뽑는다.
docker compose --env-file .env.production -f infra/compose.yaml exec -T postgres \
  psql -tA -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 -v project_id="$PROJECT_ID" \
  > /tmp/aim-wanted.txt <<'SQL'
select './' || a.storage_path
from artifacts a
left join check_runs c on c.id = a.check_run_id
left join scenario_runs s on s.id = a.scenario_run_id
where c.project_id = :'project_id' or s.project_id = :'project_id';
SQL

# 그중 아카이브에 실제로 들어 있는 것만 남긴다. 마지막 아카이브 뒤에 만들어진 파일은 여기서 빠진다.
tar -tzf "$ARCHIVE" | grep -xFf /tmp/aim-wanted.txt > /tmp/aim-members.txt
wc -l /tmp/aim-wanted.txt /tmp/aim-members.txt   # 기록이 가리키는 파일 수, 되찾을 수 있는 파일 수

# 목록이 비어 있으면 실행하지 않는다 — 빈 목록을 받으면 tar는 아카이브 전체를 푼다.
[ -s /tmp/aim-members.txt ] && docker compose --env-file .env.production -f infra/compose.yaml \
  run --rm --no-deps -T -v /tmp/aim-members.txt:/tmp/aim-members.txt:ro api \
  tar -xzf - -C /data/aim/artifacts --skip-old-files -T /tmp/aim-members.txt < "$ARCHIVE"
```

기록이 없는 파일은 꺼내지 않으므로, 보존 기간이 지나 이미 지워진 파일이 되살아나지 않는다. 되찾지
못하는 것은 마지막 주간 아카이브 뒤에 만들어진 결과 파일이다(기록과 점수는 돌아오고 근거 링크만
깨진다). 아카이브는 주 1회라 최대 7일치가 그렇게 된다.

그 사이 처리한 [계정 삭제 요청](account-deletion.md)이 있으면 복원한 뒤 다시 실행한다.

## 절차 B — VM 전체 유실

실제 수행 기록: 2026-07-17 GCP e2-medium → 오라클 A1 이전이 사실상 이 절차였다(성공).

1. 새 VM 생성(오라클 A1 등) 후 docker 설치, 저장소 clone. 스왑 4GB.
   오라클이면 OS iptables **와** VCN 보안 목록 양쪽에서 80/443을 열어야 한다.
2. 시크릿 복원: 로컬 PC의 암호화 번들(`backup-secrets-offbox.sh`가 만든 최신본)을
   복호화해 다섯 파일을 제자리에 놓는다(scenario-secrets는 디렉토리 2750·파일 640·그룹 999).
   번들이 낡았거나 없으면 수동 재구성: `.env.production`(시크릿 포함),
   `deploy-token`(웹에서 재발급), `backup-par-url`(PAR 재발급), `ops-webhook`.
   크론 4줄(DB 백업·아티팩트 백업·VM 헬스·서비스 메트릭)은 vm-compose.md대로 재등록.
3. `docker compose ... up -d` 로 기동 후 **절차 A의 1~3단계**로 오프박스 덤프 복원,
   이어서 **절차 A-2**로 오프박스 아티팩트 아카이브 복원, 마지막에 **절차 A의 4단계**로
   재기동. 1단계(`worker`·`worker-agent`·`beat` 정지)를 건너뛰지 않는다 — 덤프와 아카이브가 모두
   들어온 뒤에 워커를 올려야 정리 작업이 방금 푼 파일을 기록 없는 폴더로 보지 않는다.
   아티팩트를 건너뛰면 서비스는 뜨지만 과거 리포트의 근거 링크가 전부 깨진다.
4. DNS A 레코드(`qaaimsync.com`, `api`)를 새 VM IP로 변경(Cloudflare, 프록시 OFF 유지).
   Caddy가 인증서를 자동 재발급한다.
5. 검증: 로그인 → 수동 검사 1회 완주 → Discord 알림 수신 확인.
   측정 위치(리전)가 바뀌었다면 정기 검사 몇 회 후 베이스라인을 재지정한다.

## 복원 리허설 (분기 1회 권장)

운영에 영향 없이 스크래치 컨테이너로 복원을 검증한다. 판정까지 자동이다:

```bash
cd ~/AIM
scripts/restore-rehearsal.sh          # 최신 로컬 덤프·아카이브
scripts/restore-rehearsal.sh <덤프.sql.gz>
```

합격 기준(스크립트가 판정): SQL 오류 0건, `alembic_version` = `migrations/versions/` 헤드,
주요 테이블 조회 성공(행 수는 운영과 시점 차 내 일치 — 출력으로 눈 확인), 아티팩트
아카이브 gzip/tar 무결성. 실패 시 종료 코드 1과 사유 목록.

### 리허설 기록

| 일자 | 덤프 | 결과 |
|---|---|---|
| 2026-07-14 | aim-20260713-180001.sql.gz (208K) | 성공 — 오류 0, alembic `20260713_0031`, 테이블 21, projects/users 운영 일치, check_runs 159(운영 164, 시점 차 5건) |
| 2026-07-29 | aim-20260729-180001.sql.gz (408K) | 성공(scripts/restore-rehearsal.sh, 5초) — 오류 0, alembic `20260728_0038`=헤드, users 6·projects 5·check_runs 287·artifacts 141 전부 운영 일치, 아티팩트 아카이브 26M/296파일 무결 |
| 2026-12-03 | aim-20261202-180001.sql.gz (832K) | 성공(scripts/restore-rehearsal.sh, 4초) — 오류 0, alembic `20260728_0038`=헤드, users 6·projects 6·artifacts 61 운영 일치, check_runs 814(운영 817, 시점 차 3건), 아티팩트 아카이브 8.4M/63파일 무결. 넉 달 무인 운영 뒤 첫 리허설 |
