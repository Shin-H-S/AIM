# Worker

가용성, Lighthouse, Playwright 및 AI 진단 작업을 실행하는 백그라운드 Worker가 위치합니다.

작업별 타임아웃과 실패 상태를 기록하고, 재시도가 중복 결과를 만들지 않도록 구현합니다. 원시 스캐너 출력과 정규화된 결과를 분리합니다.

## 로컬 실행

저장소 루트에서 PostgreSQL과 Redis를 실행한 뒤 Celery worker를 시작합니다.

```powershell
docker compose -f infra/compose.dev.yaml up -d postgres redis
uv run playwright install chromium
uv run celery -A aim_worker.celery_app.celery_app worker --loglevel=INFO
```

Windows에서는 두 가지를 조정해야 합니다. Celery prefork pool이 동작하지 않으므로 `--pool=solo`를 사용하고, 기본 Lighthouse 명령의 `corepack`은 `.cmd` 스크립트라 worker subprocess가 직접 실행할 수 없으므로 `LIGHTHOUSE_COMMAND`로 node 직접 실행을 지정합니다.

```powershell
$env:LIGHTHOUSE_COMMAND = "node node_modules/lighthouse/cli/index.js"
uv run celery -A aim_worker.celery_app.celery_app worker --loglevel=INFO --pool=solo
```

정기 스캔 스케줄링을 사용하려면 별도 프로세스로 Celery Beat를 함께 실행합니다.

```powershell
uv run celery -A aim_worker.celery_app.celery_app beat --loglevel=INFO
```

Beat는 `SCAN_SCHEDULER_INTERVAL_SECONDS`(기본 60초) 주기로 `schedule_due_check_runs` task를 실행합니다. 이 task는 정기 스캔을 활성화(`scheduled_scans_enabled`, 기본 비활성)하고 소유권이 검증된 프로젝트 중 마지막 CheckRun 이후 `scan_interval_minutes`(30분보다 짧게 저장된 값은 30분으로 읽습니다)가 경과한 프로젝트를 찾아 `trigger_source="scheduled"`인 CheckRun을 생성하고 scan queue에 등록합니다. 검증되지 않은 프로젝트는 정기 스캔 대상에서 제외되며, `QUEUED`/`RUNNING`/`ANALYZING` 상태의 CheckRun이 남아 있는 프로젝트는 중복 실행과 큐 적체를 막기 위해 건너뜁니다. queue 등록에 실패한 scheduled CheckRun은 `FAILED`로 기록됩니다. 프로젝트가 정기 검사에 시나리오 포함(`scheduled_scenarios_enabled`, 기본 비활성)을 켰다면 같은 트랜잭션에서 시나리오 실행을 함께 만들어 같은 queue에 등록합니다 — 어떤 시나리오가 들어가는지는 [docs/decisions/0006-scenarios-in-scheduled-checks.md](../../docs/decisions/0006-scenarios-in-scheduled-checks.md)에 있습니다.

워커는 큐 두 개로 나뉘어 돕니다. `worker`가 `scans`(검사·시나리오)와 기본 큐(AI 리포트·알림·스케줄러·아티팩트 정리)를, `worker-agent`가 `agent`(조사)를 맡습니다.

분리 이유는 두 가지입니다. 첫째, 조사는 슬롯을 최대 7분 잡는데 인시던트는 몰려서 터지므로, 합쳐 두면 가장 바쁠 때 검사와 알림이 통째로 밀립니다. 둘째, 조사는 재검사 태스크를 큐에 넣고 그 결과를 기다리는데, 같은 워커가 양쪽을 처리하면 자기가 기다리는 작업을 자기가 실행해야 하는 교착이 됩니다. 이전에는 "동시성 2 이상"이라는 배포 설정으로 막고 있었지만 값 하나로 무너지는 방어였고, 큐를 나누면 그 전제 자체가 사라집니다.

라우팅 정의는 `aim_api.services.scan_queue`에 있습니다. 태스크를 큐에 넣는 쪽은 대부분 API 프로세스이고 API는 워커와 별개인 Celery 클라이언트를 쓰기 때문에, 워커에만 라우팅을 걸면 API가 보낸 태스크가 전부 기본 큐로 가서 분리가 무의미해집니다. 기본 큐 이름은 Celery 기본값(`celery`)을 유지합니다 — 바꾸면 배포 시점에 큐에 남아 있던 메시지를 아무도 소비하지 않게 됩니다.

스케줄링은 PostgreSQL advisory lock(`pg_try_advisory_lock`) 안에서 돕니다. "만료된 프로젝트를 읽고 → 검사를 만든다"는 read-then-write라, Beat가 둘이면 같은 프로젝트에 검사가 두 개 생깁니다. 잠금을 얻지 못하면 기다리지 않고 이번 회차를 건너뜁니다 — 어차피 주기적으로 다시 옵니다. 마지막 방어선으로 `check_runs`에 부분 유니크 인덱스가 있어, 자동 트리거(`scheduled`·`deploy`) 검사는 프로젝트당 하나만 활성일 수 있습니다. 수동 검사와 에이전트 재검사는 의도적으로 제외됩니다 — 검사 중 수동 실행과 정기 검사 중 조사 재검사는 정상 동작입니다.

알림 발송(`deliver_pending_email_alerts`)은 `SELECT ... FOR UPDATE SKIP LOCKED`로 알림을 집습니다. 잠금이 없으면 워커 두 개가 같은 PENDING 알림을 함께 읽어 같은 장애를 두 번 발송합니다.

Beat는 6시간마다 `purge_expired_artifacts` task도 실행합니다. 아티팩트는 단일 VM 디스크에 쌓이기만 하고 지워지는 경로가 없어 언젠가 디스크를 채우기 때문입니다. 보존 등급은 세 단계입니다.

| 등급 | 대상 | 보존 |
|---|---|---|
| 보존 | 프로젝트 베이스라인 검사의 근거 | 무기한 — 비교의 기준점 |
| 장기 | 실패한 검사, 인시던트를 열거나 해소한 검사, 조사 에이전트가 참조한 검사, 실패한 시나리오 실행 | `ARTIFACT_INCIDENT_RETENTION_DAYS`(기본 90일) |
| 일반 | 그 외 | `ARTIFACT_RETENTION_DAYS`(기본 14일) |

조사가 참조한 검사를 장기 등급에 넣는 이유는, 그 근거가 사라지면 조사 결론을 나중에 다시 검증할 수 없기 때문입니다. 삭제는 **파일 → 레코드** 순서로 하며 레코드마다 커밋합니다. 반대 순서면 레코드가 사라진 뒤 파일 삭제가 실패했을 때 그 파일을 다시 찾아낼 방법이 없어 영구 고아가 됩니다. 이 순서면 중간에 실패해도 다음 실행이 같은 레코드를 다시 집어 마저 지웁니다. 한 번에 최대 `ARTIFACT_PURGE_BATCH_SIZE`(기본 500)개를 처리합니다.

같은 task가 마지막에 **기록이 없는 실행 폴더**도 지웁니다. 프로젝트·시나리오·계정을 지우면 레코드는 외래 키를 따라 바로 사라지는데, 파일을 가리키던 레코드도 함께 사라져 위 단계로는 그 파일을 찾을 수 없기 때문입니다. `check-runs/<id>`와 `scenario-runs/<id>` 가운데 이름이 UUID이고, 해당 표에 그 id의 행이 없고, 폴더 안의 파일이 마지막으로 바뀐 지 1시간이 넘은 폴더가 대상입니다(실행 도중에 프로젝트나 시나리오가 지워지면 워커가 아직 그 폴더에 쓰고 있을 수 있습니다). 링크는 따라가지 않고, 그 종류의 표에 행이 하나도 없으면 그 종류의 폴더는 지우지 않습니다(빈 데이터베이스에 아티팩트 볼륨이 붙은 상황을 지우지 않기 위해서입니다). 한 번에 최대 `ARTIFACT_PURGE_BATCH_SIZE`개를 지웁니다. 지우지 못한 폴더가 있거나, 표가 비어 건너뛴 종류에 유예가 지난 폴더가 남아 있으면 나머지를 지운 뒤 task를 실패로 끝냅니다 — 뒤쪽은 그 종류의 실행을 가진 마지막 계정을 지운 뒤일 수 있어 조용히 넘어가지 않습니다. 데이터베이스를 복원할 때는 이 task가 돌지 않도록 `worker`와 `beat`를 멈춥니다 — 전체 순서는 [복구 런북](../../docs/deployment/restore-runbook.md).

현재 구현된 worker task는 CheckRun을 `RUNNING`으로 전환하고 HTTP availability scanner, SSL inspection, Lighthouse mobile scan을 실행합니다. ScenarioRun task는 저장된 Playwright step을 브라우저에서 순서대로 실행하고 StepResult를 기록합니다.

scanner는 다음 항목을 측정하거나 판단합니다.

- HTTP status code
- response time
- redirect count
- HTTPS 사용 여부
- timeout 여부
- connection/request failure
- redirect destination SSRF-safe 재검증
- SSL certificate validity
- SSL expiration date
- SSL expiration remaining days
- Lighthouse performance score
- Lighthouse accessibility score
- Lighthouse SEO score
- Lighthouse best practices score
- Lighthouse LCP, CLS, TBT
- Lighthouse Top 개선 기회(top audits, 절감 효과 순 상위 5개)
- deterministic score and deployment risk
- previous-run comparison
- Playwright step action execution
- step-level pass/fail/skip result
- browser console error capture
- failed network request capture
- failure screenshot artifact storage
- AIReport generation and update
- AIReport retryable task scheduling
- incident open/recovery sync and pending alert records
- SMTP email and Slack/Discord webhook alert delivery

최종 HTTP 상태가 2xx 또는 3xx이고 HTTPS 인증서가 유효하며 Lighthouse 실행이 성공하면 CheckRun을 `COMPLETED`, timeout·connection failure·차단된 redirect·4xx·5xx·인증서 검증 실패·인증서 만료·Lighthouse 실행 실패는 `FAILED`로 기록합니다. HTTP availability, SSL inspection, Lighthouse metric 결과는 각각 `availability_results`, `ssl_results`, `lighthouse_results`에 정규화해 저장합니다. Lighthouse raw JSON은 `ARTIFACT_LOCAL_ROOT` 아래 로컬 파일로 저장하고 `artifacts` 테이블에는 metadata와 storage path만 기록합니다. scanner 결과와 해당 CheckRun에 연결된 terminal ScenarioRun 결과 기준의 score와 risk gate 결과는 `score_results`에 저장하고, 같은 프로젝트의 직전 terminal check run이 있으면 `run_comparisons`에 score, performance, response time delta를 저장합니다. CheckRun이 `COMPLETED` 또는 `FAILED` 상태가 되면 worker는 incident open/recovery 상태와 pending email alert를 동기화한 뒤 별도 `deliver_pending_email_alerts` task와 `generate_ai_report` task를 queue에 등록합니다. AIReport task는 저장된 결과와 evidence를 기준으로 report를 생성하며 실패 시 Celery retry 대상이 됩니다. AIReport enqueue 실패나 generation 실패는 CheckRun 상태를 바꾸지 않습니다.

ScenarioRun은 critical step 실패 시 해당 step을 `FAILED`, 이후 step을 `SKIPPED`로 기록하고 전체 run을 `FAILED`로 종료합니다. non-critical step 실패는 기록하되 이후 step을 계속 실행합니다. `assert_url` step은 현재 URL에 기대 값이 포함되는지 부분 일치로 검사합니다. CheckRun에 연결된 ScenarioRun이 끝나면 worker는 scanner 결과가 이미 저장된 CheckRun의 score와 comparison을 다시 계산합니다. 원본 CheckRun이 이미 terminal 상태이면 incident 상태와 AIReport task를 다시 갱신해 ScenarioRun evidence가 반영되도록 합니다. worker는 실행 중 발생한 `console.error`, failed network request, 실패 step screenshot을 failure evidence로 저장합니다. evidence message와 URL에 포함될 수 있는 token/password/API key 형태의 값은 저장 전에 마스킹하며, SSRF-safe 검증을 통과하지 못한 URL은 `[blocked-url]`로 저장합니다. 실패 screenshot 파일은 `ARTIFACT_LOCAL_ROOT` 아래 `scenario-runs/{scenario_run_id}/steps/{step_order}/failure.png` 경로에 저장하고, DB에는 artifact metadata와 `StepResult.failure_screenshot_artifact_id`만 기록합니다.

AIReport의 서술 텍스트(요약, 이슈별 사용자 영향/권장 조치)는 `ANTHROPIC_API_KEY`가 설정된 경우 Claude API 구조화 출력으로 생성됩니다. LLM은 결정적 리포트의 점수, 등급, deployment risk, 이슈 목록, evidence 참조를 변경할 수 없으며 서술 텍스트만 다시 작성합니다. LLM이 반환한 이슈 id가 결정적 리포트에 없으면 무시됩니다. API 키가 없거나 호출·검증에 실패하면 기존 결정적 서술로 폴백하며, 어떤 경우에도 리포트 생성 자체는 실패하지 않습니다. 사용된 생성기는 `ai_reports.generator` 컬럼에 기록됩니다(`deterministic` 또는 모델 id).

```powershell
ANTHROPIC_API_KEY=          # 미설정 시 결정적 서술만 사용
AI_REPORT_MODEL=claude-opus-4-8
AI_REPORT_LLM_TIMEOUT_SECONDS=30.0
AI_REPORT_LLM_MAX_RETRIES=1
AI_REPORT_LLM_MAX_TOKENS=16000
```

Alert delivery task(`deliver_pending_email_alerts` — 이름은 큐 호환을 위해 유지)는 pending alert를 채널별로 발송합니다. Email alert는 `SMTP_HOST`와 `SMTP_FROM_EMAIL`이 설정된 경우 SMTP로 발송하고 `SENT`로 기록하며, SMTP 설정이 없으면 pending 상태를 유지하고 건너뜁니다. 수신자 email이 없거나 SMTP 발송 오류가 발생한 alert는 `FAILED`로 기록합니다. Webhook alert는 발송 시점에 프로젝트의 webhook URL을 읽어 SSRF-safe 검증을 통과한 경우에만 HTTP POST하고, URL 호스트가 Discord면 `{"content": ...}`, 그 외에는 Slack 호환 `{"text": ...}` payload를 사용합니다. URL 미설정·검증 실패·2xx 외 응답은 `FAILED`로 기록합니다. 전송 timeout은 `ALERT_WEBHOOK_TIMEOUT_SECONDS`(기본 10초)로 조정합니다.

Lighthouse CLI는 루트 Node 의존성으로 설치되며, 기본 실행 명령은 `corepack pnpm exec lighthouse`입니다. 필요한 경우 `LIGHTHOUSE_COMMAND`로 실행 명령을 바꿀 수 있습니다.

로컬 artifact 저장 기본값은 다음과 같습니다.

```powershell
ARTIFACT_STORAGE_BACKEND=local
ARTIFACT_LOCAL_ROOT=artifacts
```
