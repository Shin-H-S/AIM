# API

외부에 노출되는 API 계약과 오류 응답 규칙을 기록합니다.

## Health

- `GET /health` — `HEAD`에도 본문 없이 같은 헤더로 응답합니다. 외부 업타임 모니터가 HEAD로 확인하기 때문입니다.
- `GET /health/database`

## Auth

### `POST /auth/signup`

이메일과 비밀번호로 사용자를 생성합니다.

요청 필드:

- `email`: 이메일 주소
- `password`: 8자 이상 128자 이하 비밀번호

성공 시 사용자 정보를 반환합니다. 원문 비밀번호와 비밀번호 해시는 응답에 포함하지 않습니다.

중복 이메일이면 `409`와 `{"detail": "Email is already registered."}`를 반환합니다.

### `POST /auth/login`

이메일과 비밀번호를 검증하고 JWT access token을 발급합니다.

성공 응답:

- `access_token`
- `token_type`: `bearer`

인증 실패 시 `401`과 `{"detail": "Invalid email or password."}`를 반환합니다.

### `GET /auth/me`

`Authorization: Bearer <token>` 헤더의 access token을 검증하고 현재 사용자 정보를 반환합니다.

토큰이 없거나 유효하지 않으면 `401`과 `{"detail": "Could not validate credentials."}`를 반환합니다.

### `POST /auth/logout`

`Authorization: Bearer <token>` 헤더의 access token을 검증하고 `204`를 반환합니다.

현재 로그아웃은 stateless JWT 방식에 맞춰 클라이언트가 토큰을 폐기하는 흐름입니다. 서버 측 토큰 폐기 목록은 아직 포함하지 않았습니다.

## Projects

모든 프로젝트 API는 `Authorization: Bearer <token>` 헤더를 요구합니다. 프로젝트 생성 시 현재 사용자가 소유자로 기록되며, 목록·단건 조회·수정·삭제는 현재 사용자 소유 프로젝트만 대상으로 합니다.

다른 사용자의 프로젝트 ID로 접근하면 존재 여부를 노출하지 않기 위해 `404`와 `{"detail": "Project not found."}`를 반환합니다.

서비스 URL이 허용되지 않으면 내부 네트워크 정보를 노출하지 않도록 `422`와 `{"detail": "Service URL is not allowed."}`를 반환합니다.

### `POST /projects`

프로젝트를 생성합니다.

필드:

- `name`: 프로젝트 이름
- `service_url`: HTTP/HTTPS 서비스 URL. 저장 전에 SSRF-safe 검증을 수행합니다.
- `description`: 설명, 선택
- `environment`: `development`, `staging`, `production`
- `scan_interval_minutes`: 스캔 주기, 분 단위. 30 이상 43,200 이하이며 범위를 벗어나면 `422`를 반환합니다.
- `response_time_threshold_ms`: 응답 시간 임계값
- `quality_score_threshold`: 품질 점수 임계값, 0~100

한 계정은 프로젝트를 10개까지 가질 수 있습니다. 10개가 있는 계정의 생성 요청은 `409`와 `{"detail": "Project limit reached."}`를 반환하고 프로젝트를 만들지 않습니다. 하나를 지우면 다시 만들 수 있습니다. 한도의 값과 배경은 [결정 0007](../decisions/0007-per-account-usage-limits.md)에 있습니다.

### `GET /projects`

프로젝트 목록을 조회합니다.

쿼리:

- `limit`: 기본 50, 최대 100
- `offset`: 기본 0

### `GET /projects/{project_id}`

프로젝트 단건을 조회합니다.

존재하지 않으면 `404`와 `{"detail": "Project not found."}`를 반환합니다.

### `PATCH /projects/{project_id}`

프로젝트 일부 필드를 수정합니다. 최소 하나 이상의 필드가 필요합니다.

`service_url`의 **호스트 이름**이 바뀌면 도메인 소유권 확인이 초기화됩니다(`is_verified: false`). 소유권은 호스트 단위로 확인하기 때문입니다. 경로·쿼리·스킴·포트만 바꾸면 유지되고, `www.` 유무나 서브도메인이 달라지는 것은 다른 호스트로 봅니다.

초기화된 프로젝트는 다시 확인할 때까지 정기 검사가 멈추고, check run 생성과 배포 훅은 `409`를 반환합니다. `verification_token`은 바뀌지 않으므로, 새 호스트에 같은 meta tag가 있으면 `POST /projects/{project_id}/verify`를 다시 호출하기만 하면 됩니다.

### `DELETE /projects/{project_id}`

프로젝트를 삭제합니다. 성공 시 `204`를 반환합니다.

### `GET /projects/{project_id}/verification`

현재 사용자 소유 프로젝트의 도메인 소유권 확인 정보를 반환합니다.

응답 필드:

- `project_id`
- `verification_token`
- `meta_tag`
- `is_verified`
- `verified_at`

### `POST /projects/{project_id}/verify`

프로젝트의 `service_url` HTML에서 다음 meta tag를 확인합니다.

```html
<meta name="aim-verification" content="aim_verify_generated_token" />
```

검증 성공 시 `status: "verified"`와 검증 상태를 반환합니다. 검증 실패 시 원격 응답 본문이나 내부 네트워크 정보를 노출하지 않고 `400`과 `{"detail": "Domain verification failed."}`를 반환합니다.

meta tag를 가져오는 동안 `service_url`이 바뀌면 검증은 실패합니다. 확인한 주소가 저장된 주소와 같을 때만 검증 시각을 기록합니다.

## CheckRuns

모든 CheckRun API는 `Authorization: Bearer <token>` 헤더를 요구합니다. 현재 사용자 소유 프로젝트의 check run만 생성·조회·취소할 수 있습니다.

CheckRun 생성은 프로젝트가 도메인 검증된 경우에만 허용됩니다. 검증되지 않은 프로젝트는 `409`와 `{"detail": "Project must be verified before creating a check run."}`를 반환합니다.

worker도 실행 직전에 검증 상태를 다시 확인합니다. 큐에서 기다리는 사이 검증이 초기화된 check run은 대상에 요청을 보내지 않고 `CANCELLED`로 끝납니다.

### `POST /projects/{project_id}/check-runs`

수동 check run을 생성합니다. API는 `QUEUED` 상태 레코드를 저장한 뒤 Redis/Celery scan queue에 worker task를 등록합니다.

큐 등록에 실패하면 check run을 `FAILED`로 기록하고 `503`과 `{"detail": "Scan queue is unavailable."}`를 반환합니다.

한 계정이 이 API로 시작할 수 있는 검사는 1시간에 20회입니다. 넘으면 `429`와 `{"detail": "Too many requests. Try again later."}`, `Retry-After: 3600` 헤더를 반환합니다. 그 계정의 모든 프로젝트를 합쳐서 세고, 만들어진 검사가 아니라 로그인한 요청을 셉니다(검증되지 않은 프로젝트로 보낸 요청도 셉니다). 조사 요청(`POST /projects/{project_id}/check-runs/{check_run_id}/investigation`)은 검사를 다시 돌리므로 같은 20회에서 세고, 넘으면 같은 `429`를 반환합니다. 정기 검사와 배포 훅, 장애가 열려 저절로 시작되는 조사는 세지 않습니다. `RATE_LIMIT_ENABLED`가 꺼져 있으면 이 한도도 꺼집니다.

현재 worker는 task를 소비하면 check run을 `RUNNING`으로 전환한 뒤 HTTP availability scanner, SSL inspection, Lighthouse mobile scan을 실행합니다. 최종 HTTP 상태가 2xx 또는 3xx이고 HTTPS 인증서가 유효하며 Lighthouse 실행이 성공하면 `COMPLETED`, timeout·connection failure·차단된 redirect·4xx·5xx·인증서 검증 실패·인증서 만료·Lighthouse 실행 실패는 `FAILED`로 기록합니다. CheckRun 생성 시 active scenario별 linked ScenarioRun도 함께 생성됩니다. scanner 결과와 해당 CheckRun에 연결된 terminal ScenarioRun 결과를 기준으로 결정론적 score와 deployment risk를 계산하고, 같은 프로젝트의 직전 terminal check run이 있으면 주요 지표 delta를 저장합니다. 회귀 여부는 직전 run과의 차이가 아니라 [평소 대비 회귀 판정](../architecture/regression-judgment.md)으로 정하며, 그 판정은 score와 함께 저장합니다.

### `GET /projects/{project_id}/check-runs`

프로젝트 check run 목록을 조회합니다.

쿼리:

- `limit`: 기본 50, 최대 100
- `offset`: 기본 0

### `GET /projects/{project_id}/check-runs/{check_run_id}`

check run 단건을 조회합니다. Polling 클라이언트는 이 API를 반복 호출해 scan 상태와 저장된 결과를 확인할 수 있습니다.

응답에는 기본 CheckRun 필드와 함께 다음 nullable result 필드가 포함됩니다.

- `availability_result`: HTTP availability scan 결과. 아직 worker가 결과를 저장하지 않았다면 `null`입니다.
- `ssl_result`: SSL inspection 결과. HTTP scan이 실패했거나 아직 SSL 검사가 실행되지 않았다면 `null`입니다.
- `lighthouse_result`: Lighthouse mobile scan 결과. HTTP/SSL 단계가 실패했거나 아직 Lighthouse가 실행되지 않았다면 `null`입니다.
- `score_result`: scanner 결과와 해당 CheckRun에 연결된 terminal ScenarioRun 결과 기준의 결정론적 score와 deployment risk입니다. 아직 계산 전이면 `null`입니다. linked ScenarioRun이 없거나 아직 terminal 상태가 아니면 `functional_stability_score`는 `null`입니다. `score_breakdown.regression`에는 점수를 계산할 때 내린 [평소 대비 회귀 판정](../architecture/regression-judgment.md)이 들어 있습니다(판정한 카테고리마다 `status`, `current`, `baseline`, `delta`, `tolerance`, `history_count`). 이 규칙 이전에 채점된 검사에는 이 블록이 없습니다.
- `comparison_result`: 같은 프로젝트의 직전 terminal run 대비 score, response time, Lighthouse performance delta입니다. 비교 가능한 이전 run이 없으면 `null`입니다. 사실 기록이며 회귀 여부의 판정이 아닙니다 — 판정은 `score_result.score_breakdown.regression`에 있습니다.
- `artifacts`: CheckRun에서 생성된 artifact metadata 목록입니다. 현재는 Lighthouse raw JSON의 `storage_backend`, `storage_path`, `content_type`, `size_bytes`, `checksum_sha256`을 포함합니다.
- `linked_scenario_runs`: CheckRun 생성 시 함께 만들어진 ScenarioRun 목록입니다. 각 항목은 ScenarioRun id, scenario id, 상태, 실행 시간, 실패 사유를 포함합니다.

### `POST /projects/{project_id}/check-runs/{check_run_id}/cancel`

아직 완료되지 않은 check run을 `CANCELLED` 상태로 변경합니다.

## TestScenarios

모든 TestScenario API는 `Authorization: Bearer <token>` 헤더를 요구합니다. 현재 사용자 소유 프로젝트의 scenario만 생성·조회·수정·삭제할 수 있습니다.

다른 사용자의 프로젝트 ID로 접근하면 프로젝트 존재 여부를 노출하지 않기 위해 `404`와 `{"detail": "Project not found."}`를 반환합니다.

웹 Scenario 목록 페이지는 `/projects/{projectId}/scenarios`에서 이 API를 사용해 scenario와 step 정의를 표시합니다.

### `POST /projects/{project_id}/scenarios`

Playwright로 실행할 핵심 사용자 흐름을 정의합니다. 요청에는 scenario 정보와 1개 이상 50개 이하의 step이 필요합니다.

한 프로젝트는 scenario를 10개까지 가질 수 있습니다(비활성 scenario 포함). 10개가 있는 프로젝트의 생성 요청은 `409`와 `{"detail": "Scenario limit reached."}`를 반환합니다.

지원 action:

- `navigate`: `target` 필수
- `click`: `target` 필수
- `fill`: `target`, `value` 필수
- `wait`: `timeout_ms` 필수
- `assert_element_exists`: `target` 필수
- `assert_text_exists`: `value` 필수
- `assert_url`: `value` 필수
- `take_screenshot`: 추가 필드 선택

API는 저장 순서대로 `step_order`를 부여합니다.

### `GET /projects/{project_id}/scenarios`

프로젝트 scenario 목록을 조회합니다.

쿼리:

- `limit`: 기본 50, 최대 100
- `offset`: 기본 0

### `GET /projects/{project_id}/scenarios/{scenario_id}`

scenario 단건과 step 목록을 조회합니다. 존재하지 않으면 `404`와 `{"detail": "Scenario not found."}`를 반환합니다.

### `PATCH /projects/{project_id}/scenarios/{scenario_id}`

scenario 일부 필드를 수정합니다. 최소 하나 이상의 필드가 필요합니다. `steps`를 전달하면 기존 step 목록을 새 목록으로 교체하고 `step_order`를 다시 부여합니다.

### `DELETE /projects/{project_id}/scenarios/{scenario_id}`

scenario를 삭제합니다. 성공 시 `204`를 반환합니다.

### `POST /projects/{project_id}/scenarios/{scenario_id}/runs`

시나리오 실행 요청을 생성합니다. API는 `QUEUED` 상태의 `scenario_runs` 레코드를 저장한 뒤 Redis/Celery queue에 worker task를 등록합니다.

비활성 scenario는 `409`와 `{"detail": "Scenario must be active before creating a scenario run."}`를 반환합니다. 큐 등록에 실패하면 scenario run을 `FAILED`로 기록하고 `503`과 `{"detail": "Scan queue is unavailable."}`를 반환합니다.

한 계정이 이 API로 실행할 수 있는 scenario는 1시간에 60회입니다. 넘으면 check run 생성과 같은 `429` 응답을 반환합니다. 검사가 함께 돌리는 scenario 실행은 이 횟수에 세지 않습니다.

### `GET /projects/{project_id}/scenarios/{scenario_id}/runs`

scenario run 목록을 조회합니다.

쿼리:

- `limit`: 기본 50, 최대 100
- `offset`: 기본 0

### `GET /projects/{project_id}/scenarios/{scenario_id}/runs/{scenario_run_id}`

scenario run 단건과 step result, console error, failed network request 목록을 조회합니다. Polling 클라이언트는 이 API를 반복 호출해 scenario 실행 상태와 step-level 결과 및 실패 근거를 확인할 수 있습니다. 웹 결과 페이지는 `/projects/{projectId}/scenarios/{scenarioId}/runs/{scenarioRunId}`에서 이 API를 사용합니다.

현재 worker는 저장된 step을 Playwright 브라우저에서 순서대로 실행합니다. `navigate`, `click`, `fill`, `wait`, `assert_element_exists`, `assert_text_exists`, `assert_url`, `take_screenshot` action을 지원합니다. `navigate` 대상과 브라우저의 HTTP/HTTPS 요청 URL은 실행 전에 SSRF-safe 검증을 거치고, 브라우저가 여는 모든 연결은 연결하는 순간에 목적지 주소를 다시 검사합니다([ADR 0004](../decisions/0004-browser-egress-address-check.md)). 이동한 곳이 허용되지 않는 주소면 step은 `Navigation URL is not allowed.`로 실패합니다.

`assert_element_exists`, `assert_text_exists`, `assert_url`은 한 번만 확인하지 않고, 조건이 충족될 때까지 step의 `timeout_ms`(없으면 10초) 동안 다시 확인합니다. `navigate`는 load 이벤트까지만 기다리므로, 그 뒤 클라이언트에서 그려지는 화면(하이드레이션 뒤 렌더)을 단언이 놓치지 않게 하기 위해서입니다. 조건이 이미 충족돼 있으면 즉시 통과하고, 끝내 충족되지 않으면 `timeout_ms`가 지난 뒤 실패합니다.

critical step이 실패하면 해당 step은 `FAILED`, 이후 step은 `SKIPPED`로 기록하고 scenario run은 `FAILED`가 됩니다. non-critical step 실패는 step result에는 `FAILED`로 남기지만 전체 scenario run은 계속 진행합니다. CheckRun에서 생성된 ScenarioRun은 `check_run_id`를 포함합니다. 실패한 step은 screenshot artifact가 저장된 경우 `failure_screenshot_artifact_id`를 포함합니다.

브라우저의 `console.error`는 `console_errors`에 저장됩니다. failed network request는 `network_failures`에 저장됩니다. 실패 screenshot 파일은 local artifact로 저장하고 DB에는 metadata와 path만 기록합니다. evidence message와 URL에 포함될 수 있는 token/password/API key 형태의 값은 저장 전에 마스킹하며, SSRF-safe 검증을 통과하지 못한 URL은 `[blocked-url]`로 저장합니다.

## Artifacts

### `GET /artifacts/{artifact_id}/download`

저장된 local artifact 파일을 다운로드합니다. 모든 Artifact API는 `Authorization: Bearer <token>` 헤더를 요구합니다.

현재 사용자가 생성한 CheckRun 또는 ScenarioRun에 속한 artifact만 다운로드할 수 있습니다. 권한이 없거나 artifact 파일이 없거나 저장 경로가 `ARTIFACT_LOCAL_ROOT` 밖으로 벗어나면 `404`와 `{"detail": "Artifact not found."}`를 반환합니다.

현재는 `ARTIFACT_STORAGE_BACKEND=local`만 다운로드를 지원합니다. 다른 storage backend는 `409`와 `{"detail": "Artifact storage backend is not downloadable."}`를 반환합니다.

## 아직 포함하지 않은 범위

- recurring scan 차단 규칙과 스케줄러 연결
- verification token 재발급 API
- 아티팩트 객체 스토리지 백엔드 (현재는 로컬 파일시스템만)
- 로그인 UI와 연결된 frontend result page
