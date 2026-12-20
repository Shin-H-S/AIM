"""한 계정이 쓸 수 있는 검사 용량의 상한.

워커가 한 번에 돌리는 검사는 몇 개뿐이고 모든 프로젝트가 그 큐를 함께 쓴다.
한도가 없으면 한 계정이 다른 사용자의 검사를 밀어낼 수 있다. 한도는 그 양을
유한하게 만들 뿐 공정한 분배까지 보장하지는 않는다 — 배경과 한계는
docs/decisions/0007-per-account-usage-limits.md.

환경 변수가 아니라 상수인 이유: 배포마다 조정할 값이 아니고, 값이 바뀌면 공개
API 계약(OpenAPI의 minimum)과 화면 문구가 함께 바뀌어야 한다. 웹은 같은 값을
apps/web/lib/limits.ts에 두고, 두 값이 어긋나면 웹 테스트가 실패한다.
"""

# 정기 검사 주기의 하한(분). 스키마가 이보다 짧은 값을 거절하고, 스케줄러는
# 이미 저장된 더 짧은 값을 이 값으로 본다.
MIN_SCAN_INTERVAL_MINUTES = 30

# 한 계정이 가질 수 있는 프로젝트 수.
MAX_PROJECTS_PER_USER = 10

# 한 프로젝트가 가질 수 있는 시나리오 수. 꺼 둔 시나리오도 센다.
MAX_SCENARIOS_PER_PROJECT = 10

# 한 계정이 창(MANUAL_RUN_WINDOW_SECONDS) 하나 동안 직접 시작할 수 있는 횟수. 결과 화면의 조사
# 요청은 검사를 다시 돌리므로 검사 횟수에 함께 센다. 정기 검사·배포 훅과, 장애가 열려 저절로
# 시작되는 조사는 세지 않는다.
MAX_MANUAL_CHECK_RUNS_PER_HOUR = 20
MAX_MANUAL_SCENARIO_RUNS_PER_HOUR = 60
MANUAL_RUN_WINDOW_SECONDS = 60 * 60
