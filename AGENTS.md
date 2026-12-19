# AIM Project Instructions

## 1. Project identity

* Project name: **AIM**
* Current team size: **1 developer**
* Project type: AI-powered web service quality assessment and monitoring platform
* Current stage: MVP planning and initial implementation
* Primary language for documentation and explanations: Korean
* Code, identifiers, API paths, database fields, and commit messages should use clear English naming.

AIM stands for a platform that helps developers evaluate and monitor web services by registering a service URL and critical user flows.

AIM is not a simple uptime checker.

Its main value is:

1. Continuously checking whether a web service is available.
2. Evaluating performance, accessibility, SEO, and browser best practices.
3. Testing critical user flows in a real browser.
4. Comparing current results with previous results.
5. Detecting regressions after deployment.
6. Generating an evidence-based AI diagnosis.
7. Helping developers decide what to fix first and whether a deployment is risky.

---

## 2. Product definition

A user registers a web service URL and configures important user scenarios.

AIM then:

1. Verifies that the user owns or controls the target service.
2. Checks HTTP availability, response time, redirects, and SSL status.
3. Runs Lighthouse-based quality checks.
4. Runs Playwright-based browser scenarios.
5. Collects console errors, failed network requests, and failure screenshots.
6. Stores normalized results and raw artifacts.
7. Compares the result with a previous or baseline run.
8. Calculates a quality score and deployment risk.
9. Uses an LLM to summarize the evidence and recommend priorities.
10. Sends an alert when availability or critical functionality degrades.

The central product question is:

> “Is the newly deployed service actually more stable and better than the previous version?”

---

## 3. Primary users

AIM is initially intended for:

* Solo developers
* Side-project teams
* Early-stage startup development teams
* Teams without dedicated QA engineers
* Bootcamp and educational project teams
* Developers who need simple deployment regression checks

Do not design the MVP for large enterprises or massive traffic.

---

## 4. MVP user flow

The complete MVP flow is:

1. User signs up and logs in.
2. User creates a project.
3. User registers a service URL and environment.
4. AIM validates the URL.
5. AIM verifies domain ownership.
6. User requests the first scan.
7. The API creates a check run.
8. The scan job is placed in a queue.
9. A worker runs availability and Lighthouse checks.
10. The user creates a critical Playwright scenario.
11. A worker executes the browser scenario.
12. AIM stores results and artifacts.
13. AIM calculates category scores and overall risk.
14. AIM compares the run with the previous run.
15. AIM generates an evidence-based AI report.
16. The dashboard displays results and priorities.
17. AIM sends an alert if a critical threshold is violated.

---

## 5. MVP scope

### Required MVP capabilities

#### Authentication

* Email and password signup
* Login and logout
* JWT-based authentication
* Project ownership checks

#### Project management

* Create, read, update, and delete a project
* Register service name, URL, description, and environment
* Supported environments:

  * development
  * staging
  * production
* Configure scan interval
* Configure response-time and quality thresholds

What one account can use is capped: a scan interval of at least 30 minutes, 10 projects per account, 10 scenarios per project, and 20 manual checks and 60 manual scenario runs per account per hour. An investigation requested from the result page re-runs the check, so it counts toward the same 20. Scheduled checks, deploy hooks and investigations opened by an incident are not counted against the hourly caps. The values live in `apps/api/src/aim_api/limits.py`. See [docs/decisions/0007-per-account-usage-limits.md](docs/decisions/0007-per-account-usage-limits.md).

#### Ownership verification

The first MVP should support HTML meta-tag verification.

Example:

```html
<meta
  name="aim-verification"
  content="aim_verify_generated_token"
/>
```

A target must not receive recurring scans until ownership is verified.

#### Availability checks

* DNS and connection success
* HTTP status code
* Response time
* Redirect count
* HTTPS usage
* SSL certificate validity
* SSL expiration date
* Timeout detection
* Consecutive failure detection
* Incident start and recovery time

#### Lighthouse checks

* Performance
* Accessibility
* SEO
* Best Practices
* LCP
* CLS
* TBT
* Main opportunities and diagnostics
* Mobile mode is required for the MVP
* Store normalized metrics and the raw JSON result

#### Playwright scenario checks

Initially support these actions:

* navigate
* click
* fill
* wait
* assert element exists
* assert text exists
* assert URL
* take screenshot

For each scenario run, collect:

* Overall success or failure
* Result of each step
* Failed step
* Browser console errors
* Failed network requests
* Failure screenshot
* Execution duration

Scenarios run with deploy and manual checks. A scheduled check runs them only when the project opts in (off by default), and then only the scenarios whose navigate steps all stay on the verified service URL host. A check that did not run a scenario keeps that scenario's last result for as long as the scenario is turned on — in the score, and when deciding whether a scenario-failure incident has recovered. See [docs/decisions/0006-scenarios-in-scheduled-checks.md](docs/decisions/0006-scenarios-in-scheduled-checks.md).

#### Check-run management

Supported states:

* QUEUED
* RUNNING
* ANALYZING
* COMPLETED
* FAILED
* CANCELLED

Long-running scans must not execute inside the FastAPI request process.

#### Result history and comparison

* Store all scan runs
* Compare a run with the immediately previous run
* Support explicit baseline-versus-target comparison
* Calculate score and metric changes
* Highlight improvements and regressions

A regression or improvement is judged against the project's usual range (median of the last 7 runs, tolerance learned from the last 28), not against the previous run alone — measurements fluctuate on their own. The judgment is made once, when the score is calculated, and stored with it; every consumer reads the stored judgment. A web performance score below the usual range is measured again on the spot (up to twice) before it is called a regression; the score, the history and the gates always use the first measurement. Previous-run and baseline deltas are kept as facts and shown without verdict colors. See [docs/architecture/regression-judgment.md](docs/architecture/regression-judgment.md).

#### AI diagnosis

The AI report must include:

* Short summary
* Deployment risk
* Top issues in priority order
* Evidence for every issue
* Expected user impact
* Recommended next action
* Improved areas
* Regressed areas

The AI must distinguish:

* Confirmed observation
* Evidence-based inference
* Unknown cause

The AI must never invent:

* Source-code locations it has not inspected
* Internal server causes that cannot be inferred from external data
* Logs or metrics that were not collected
* Successful checks that did not run

#### Alerts

Initial alert triggers:

* Service connection failure
* Repeated 5xx response
* Critical scenario failure
* Performance score below threshold
* Response time above threshold
* Recovery from an incident

Alert emails are per-project opt-in and default to off; check-result emails must not be sent unless a project explicitly enables them. The planned primary alert channel is per-project Slack/Discord incoming webhooks. Keep the SMTP delivery pipeline — its primary role is transactional mail such as password reset. See [docs/decisions/0001-alert-channels-email-and-webhook.md](docs/decisions/0001-alert-channels-email-and-webhook.md).

---

## 6. Explicit non-goals for the first MVP

Do not implement these unless a task explicitly requests them:

* Kubernetes
* Kafka
* Microservice architecture
* Multi-region scanning
* Automatic code modification
* Automatic rollback
* Production database query analysis
* CPU or memory monitoring inside target services
* Full OpenTelemetry integration
* GitHub PR automatic scanning
* AI agent that directly deploys code
* Payment functionality
* Complex organization billing
* Custom LLM hosting
* Elasticsearch
* Multi-tenant enterprise RBAC
* Destructive browser scenarios such as actual payment, deletion, or production data modification

Prefer finishing the complete MVP flow over adding advanced infrastructure.

---

## 7. Initial technical architecture

Use a monorepo and a modular-monolith approach.

```text
aim/
├── apps/
│   ├── web/               # Next.js frontend
│   ├── api/               # FastAPI application
│   └── worker/            # Scan and analysis workers
├── packages/
│   └── contracts/         # Shared API contracts if needed
├── infra/
│   ├── compose.yaml
│   └── compose.dev.yaml
├── migrations/
├── docs/
│   ├── architecture/
│   ├── api/
│   └── decisions/
├── scripts/
├── tests/
├── .github/
│   └── workflows/
├── .env.example
├── AGENTS.md
└── README.md
```

Do not split the project into independent microservices unless actual scaling requirements justify it.

---

## 8. Preferred technology stack

### Frontend

* Next.js
* TypeScript
* Tailwind CSS
* TanStack Query
* React Hook Form
* Zod

### Backend

* Python 3.12 or the repository’s pinned Python version
* FastAPI
* Pydantic
* Pydantic Settings
* SQLAlchemy 2
* Alembic
* HTTPX
* PostgreSQL

### Worker and scheduling

* Redis
* Celery or the queue system already selected in the repository
* Celery Beat or an equivalent scheduler
* Playwright
* Lighthouse CLI

Do not introduce a second queue framework without a clear reason.

### Artifact storage

* Local filesystem is the only implemented backend today (`ARTIFACT_LOCAL_ROOT`),
  with retention (`purge_expired_artifacts`) and weekly off-box backups.
* Object storage (e.g., Oracle Cloud Object Storage) is a possible later move;
  do not pre-wire its settings before implementing the backend — dead
  configuration misleads operators about what the system can do.
* Store only artifact metadata and paths in PostgreSQL

Artifacts include:

* Failure screenshots
* Playwright traces
* Lighthouse JSON
* Lighthouse HTML reports
* Network logs
* Generated diagnosis reports

### Development and deployment

* Docker Compose for local development
* GitHub Actions for CI
* Deployment target: Oracle Cloud Ampere A1 (arm64) single VM with Docker Compose
  (migrated from GCP on 2026-07-17 — see docs/deployment/vm-compose.md)
* Future migration may use managed containers or a managed database if scale demands

Do not introduce Kubernetes during the MVP.

---

## 9. Core domain entities

Expected core entities include:

* User
* Project
* ServiceTarget
* VerificationToken
* CheckSchedule
* CheckRun
* AvailabilityResult
* LighthouseResult
* TestScenario
* TestStep
* ScenarioRun
* StepResult
* ConsoleError
* NetworkFailure
* Artifact
* ScoreResult
* AIReport
* Alert
* Incident

Keep business concepts explicit. Avoid generic names such as `Data`, `Item`, `Manager`, or `Handler` when a domain-specific name exists.

---

## 10. Scoring principles

Initial scoring categories:

* Availability: 25%
* Functional stability: 30%
* Web performance: 20%
* Accessibility: 10%
* SEO and basic quality: 5%
* Regression stability: 10%

The final score must not hide critical failures.

Apply gate rules before assigning the final grade.

Examples:

* Service unavailable → deployment risk
* Critical login scenario failure → deployment risk
* Repeated 5xx responses → deployment risk
* Response time over twice the configured threshold → deployment warning
* Performance score drop of 20 or more → deployment warning
* SEO-only regression → improvement recommendation, not automatic deployment failure

Suggested grades:

* A: Stable
* B: Minor improvements needed
* C: Verification needed before deployment
* D: Deployment risk
* F: Service unavailable or critical failure

Scoring rules must be deterministic and tested separately from LLM output.

The LLM does not calculate the authoritative score. It explains structured results produced by application logic.

---

## 11. Security requirements

AIM accepts user-provided URLs, so SSRF prevention is a core requirement.

Before requesting any user-provided URL:

* Allow only HTTP and HTTPS.
* Reject localhost.
* Reject loopback addresses.
* Reject private IP ranges.
* Reject link-local addresses.
* Reject multicast and reserved ranges.
* Reject cloud metadata endpoints.
* Resolve DNS and validate all resolved IP addresses.
* Revalidate every redirect destination.
* Set strict connection and response timeouts.
* Limit redirect count.
* Limit response size.
* Limit concurrent scans.
* Do not expose internal network information in user-facing errors.

Ownership verification is required before recurring scans.

Test credentials and browser storage state are secrets:

* Never commit them.
* Never log raw passwords, cookies, tokens, or API keys.
* Store secrets encrypted or through a secret-management abstraction.
* Mask secret values in logs and reports.

Browser workers must run with constrained permissions.

Never disable security checks merely to make a test pass.

---

## 12. Engineering rules

### General

* Prefer the smallest maintainable solution.
* Do not overengineer for hypothetical scale.
* Keep the MVP flow working end to end.
* Preserve existing behavior unless the task explicitly requests a change.
* Do not silently change public API contracts.
* Do not add a production dependency without explaining why it is needed.
* Reuse existing project patterns before introducing a new abstraction.
* Do not create empty architecture layers with no real responsibility.
* Avoid files that grow without clear boundaries.
* Use explicit types and schemas at system boundaries.
* Validate all external input.

### Backend

* Keep routers thin.
* Put business rules in application or service modules.
* Keep database access out of route handlers where practical.
* Use SQLAlchemy 2 style.
* Use Alembic for schema changes.
* Do not mutate the database schema manually without a migration.
* Use timezone-aware UTC timestamps in storage.
* Return consistent error responses.
* Make scan-task creation idempotent where appropriate.
* Use structured logs with identifiers such as:

  * project_id
  * check_run_id
  * scenario_id
  * task_id

### Worker

* A worker task must have a timeout.
* A worker task must record failure state.
* Retried tasks must not create duplicate authoritative results.
* Separate raw scanner output from normalized domain results.
* Treat browser crashes, scan timeouts, and target failures as different conditions.
* Clean up temporary files and browser processes.
* Do not let a failed AI report change a successful scan into a failed scan.
* AI report generation should be separately retryable.

### Frontend

* Use TypeScript strict mode.
* Handle loading, empty, error, and partial-result states.
* Do not present AI inference as a confirmed fact.
* Visually distinguish:

  * observation
  * inference
  * recommendation
* Critical failures must be visible without opening a detailed page.
* Do not block the entire page while a scan runs.
* Polling is acceptable for the MVP; do not add WebSockets unless required.

---

## 13. Testing and verification

When modifying code, run the checks relevant to the changed area.

Expected checks may include:

### Python

테스트는 **운영과 같은 PostgreSQL**에서 돌고, 스키마는 `create_all`이 아니라
`alembic upgrade head`로 만든다. 그래서 실행 전에 PostgreSQL이 떠 있어야 한다.

```bash
docker compose -f infra/compose.dev.yaml up -d postgres
uv run ruff check .
uv run ruff format --check .
uv run mypy .
uv run pytest
```

`conftest.py`가 `aim_test` 데이터베이스를 없으면 만들고, 마이그레이션은 세션당
한 번 적용한 뒤 테스트 사이에는 TRUNCATE로만 비운다. 접속 주소는
`TEST_DATABASE_URL`로 바꿀 수 있다(기본 `postgresql+psycopg://aim:aim@localhost:5432/aim_test`).

SQLite로 되돌리지 말 것. 그 조합은 마이그레이션이 모델과 어긋나도, PostgreSQL
고유 동작(제약 위반 시 트랜잭션 abort, timezone-aware timestamp, 행 잠금)이
달라도 전부 통과시킨다.

실제 Chromium이 필요한 테스트(`@pytest.mark.browser`)는 기본 실행에서 빠진다. CI에서는
Browser tests 작업이 돌린다. 로컬에서는 브라우저를 한 번 받아 둔 뒤 따로 돌린다.

```bash
uv run playwright install --only-shell chromium
uv run pytest -m browser
```

시나리오 초안의 평가셋(`apps/worker/evals/scenario_drafting_eval`)에서 사이트나 변형을
바꿨다면 그 유형의 자체 검사를 돌린다. LLM을 부르지 않고 브라우저만 쓴다. 전체는 약 25분
걸린다.

```bash
uv run python -m scenario_drafting_eval.check_sites --types landing,tabs
```

커버리지를 보려면 `--cov`를 붙인다.

```bash
uv run pytest --cov --cov-report=term
```

CI는 `--cov-fail-under=89`로 **하강만** 막는다(실측 90.2%). 이건 목표치가 아니라
래칫이다 — 커버리지를 목표로 삼으면 라인만 훑는 무의미한 테스트를 쓰게 되므로,
덮여 있던 코드가 벗겨지는 경우만 잡는다. 실측보다 1pp 낮게 잡은 이유는 기능이
붙을 때마다 전체 비율이 소수점 단위로 흔들리기 때문이다 — 여유가 없으면 정상적인
기능 추가마다 CI가 터진다. 기본 옵션에 넣지 않은 이유는 파일 하나만 돌릴 때도
게이트가 걸려 개발 중에 계속 실패하기 때문이다.

### Frontend

```bash
pnpm lint
pnpm typecheck
pnpm test
pnpm build
```

### API schema and generated types

프런트의 서버 응답 타입은 손으로 쓰지 않는다 — `docs/api/openapi.json` 스냅샷에서
생성된 `apps/web/lib/api-schema.d.ts`를 재수출한다. **API 라우터·스키마를 바꿨다면
두 파일을 재생성해 커밋해야 한다** (CI가 각각 diff로 강제한다):

```bash
uv run python scripts/export_openapi.py
pnpm --filter @aim/web generate:api
```

자유 JSON 필드(`report_json`, `score_breakdown`)의 내부 구조만 수기 타입으로
유지한다 — OpenAPI는 그것들을 dict로만 안다. 응답 스키마에는 의미 없는
default(`= None`)를 두지 말 것: ORM 속성은 항상 존재하므로 default는 생성된
프런트 타입만 optional로 넓혀 놓는다.

### End-to-end

핵심 사용자 여정(가입 → 프로젝트 생성 → 도메인 인증 → 검사 시작)을 실제
API·웹 서버 위에서 검증한다. PostgreSQL과 Redis가 떠 있어야 하며, 서버 기동과
전용 DB(`aim_e2e`) 초기화는 Playwright가 알아서 한다.

```bash
docker compose -f infra/compose.dev.yaml up -d postgres redis
pnpm --filter @aim/web e2e
```

테스트 더블은 도메인 소유권 인증 하나뿐이다(대상 사이트에 meta 태그를 심을 수
없으므로 DB에서 마킹) — 그 단계의 실검증은 lab 실험대 도그푸딩이 담당한다.
인증 흐름을 바꾸는 작업(쿠키 전환 등)은 이 스위트가 통과해야 한다.

### Deploy script and images

`scripts/deploy.sh`를 바꿨다면 빌드 전 디스크 점검 테스트를 돌린다. 가짜
`docker`·`df` 위에서 실제 스크립트를 실행하므로 Docker 없이도 돈다.

```bash
bash scripts/test-deploy-disk-guard.sh
```

Dockerfile이나 잠금 파일을 바꿨다면 push 뒤 GitHub Actions의 `Deploy tooling` 결과를
확인한다. pytest와 E2E는 소스를 직접 실행할 뿐 이미지를 만들지 않으므로, 이미지가
깨져도 거기서는 전부 통과한다. 이 워크플로가 운영과 같은 arm64에서 API·워커 이미지를
빌드해 실행 계정(aim 999:999), 쓰기 권한, Chromium·Lighthouse 실행, 레이어 순서
(소스만 바뀌었을 때 다시 만들어지는 레이어 64MB 이하)를 확인한다. 배경은
[docs/deployment/vm-compose.md](docs/deployment/vm-compose.md)의 "배포 스크립트" 절.

Use the repository’s actual scripts if they differ.

Important test targets:

* URL parsing and validation
* SSRF protection
* Redirect revalidation
* Project ownership
* Verification tokens
* Check-run state transitions
* Worker timeout and retry behavior
* Score calculation
* Risk gate rules
* Comparison calculations
* AI report schema validation
* Permission checks
* Secret masking

For changes affecting a user flow, add or update an end-to-end test when practical.

Never weaken or delete a test just to make the suite pass unless the product requirement has genuinely changed and the reason is documented.

---

## 14. Documentation rules

Keep these documents current as the project evolves:

* `README.md`: setup and project overview
* `docs/architecture/`: architecture and important flows
* `docs/api/`: API contracts
* `docs/decisions/`: meaningful architectural decisions
* `.env.example`: required environment variables without real secrets
* `apps/web/app/privacy/page.tsx`: the public privacy notice. It restates what the service stores, where it sends it, how long it keeps it and how to delete it. Change it in the same change that alters any of those; account deletion requests follow [docs/deployment/account-deletion.md](docs/deployment/account-deletion.md)

When making an architectural decision, record:

* Context
* Decision
* Alternatives considered
* Consequences

Do not duplicate large blocks of documentation across files. Link to the canonical document.

---

## 15. How to work in this repository

Before making changes:

1. Read this `AGENTS.md`.
2. Inspect the current repository structure.
3. Read relevant README and documentation files.
4. Inspect existing code and tests.
5. Check the current Git diff.
6. Identify whether the requested feature already partially exists.
7. State assumptions when repository evidence is insufficient.

For a complex task:

1. Summarize the current state.
2. Propose a short implementation plan.
3. Identify files likely to change.
4. Identify risks and security implications.
5. Implement in small, reviewable steps.
6. Run relevant tests and checks.
7. Review the final diff for regressions.

Do not rebuild working parts of the project from scratch without a demonstrated need.

Do not make unrelated cleanup changes during a focused task.

---

## 16. Response format after completing a coding task

Report:

1. What changed
2. Why it changed
3. Main files changed
4. Tests and checks executed
5. Test results
6. Remaining limitations or risks
7. Recommended next step, only when directly relevant

Clearly state when a test could not be run and why.

Never claim that a test passed unless it was actually executed successfully.

---

## 17. Current development priority

Because AIM is currently a one-person project, prioritize implementation in this order:

### Phase 1: Foundation

1. Monorepo structure
2. Local Docker Compose
3. FastAPI skeleton
4. PostgreSQL connection
5. Alembic setup
6. Next.js skeleton
7. Project CRUD
8. Basic authentication
9. URL validation
10. Domain verification

### Phase 2: First scan

1. CheckRun domain model
2. Redis task queue
3. HTTP availability scanner
4. SSL inspection
5. Scanner result normalization
6. Scan status polling
7. Basic result page

### Phase 3: Quality assessment

1. Lighthouse worker integration
2. Metric normalization
3. Artifact storage
4. Score calculation
5. Run history
6. Previous-run comparison

### Phase 4: Functional testing

1. Test scenario model
2. Supported test-step actions
3. Playwright worker
4. Step-level results
5. Console and network failure capture
6. Failure screenshots

### Phase 5: Diagnosis and alerts

1. Deterministic deployment-risk rules
2. Structured AI report input
3. Structured AI report output
4. Evidence display
5. Email alerts
6. Recovery detection

Do not skip directly to advanced AI features before the deterministic scan and comparison pipeline works.

---

## 18. Definition of MVP done

The MVP is complete when the following works end to end:

1. A user creates an account.
2. The user creates a project.
3. The user registers and verifies a service URL.
4. The user starts a scan.
5. The API queues the scan without blocking.
6. A worker runs availability and Lighthouse checks.
7. The user creates and runs at least one Playwright scenario.
8. AIM stores normalized results and artifacts.
9. AIM calculates scores and applies risk gates.
10. AIM compares the current result with a prior result.
11. AIM generates an evidence-based AI report.
12. The dashboard shows status, results, regressions, and priorities.
13. A critical failure triggers an alert.
14. Relevant automated tests pass.
15. No private or internal URL can be scanned through a known SSRF bypass in the test suite.

---

## 19. Instruction for ambiguous requests

When a request is ambiguous:

* First inspect the repository for established patterns and current progress.
* Prefer the interpretation that preserves existing architecture and MVP scope.
* Ask a question only when different interpretations would cause materially different or destructive implementations.
* Otherwise, state the assumption and proceed with the smallest reversible implementation.

The project owner will explicitly notify the repository when the team grows beyond one person. Until then, optimize for clear code, low operational burden, and solo-developer maintainability.
