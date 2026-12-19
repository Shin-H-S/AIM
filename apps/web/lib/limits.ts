// 한 계정이 쓸 수 있는 검사 용량의 한도.
//
// 실제로 막는 쪽은 서버다(apps/api/src/aim_api/limits.py). 여기 값은 화면이 입력을
// 미리 거르고 안내 문구에 숫자를 적는 데만 쓴다. 서버 값과 어긋나면 문구가 거짓이
// 되므로 limits.test.ts가 서버의 한도 파일·OpenAPI 스냅샷과 같은지 확인한다.
// 배경은 docs/decisions/0007-per-account-usage-limits.md.

/** 정기 검사 주기의 범위(분). */
export const MIN_SCAN_INTERVAL_MINUTES = 30;
export const MAX_SCAN_INTERVAL_MINUTES = 43_200;

/** 한 계정이 가질 수 있는 프로젝트 수. */
export const MAX_PROJECTS_PER_ACCOUNT = 10;

/** 한 프로젝트가 가질 수 있는 시나리오 수. 꺼 둔 시나리오도 센다. */
export const MAX_SCENARIOS_PER_PROJECT = 10;

/**
 * 한 계정이 1시간 동안 직접 시작할 수 있는 횟수. 정기 검사와 배포 검사는 세지 않는다.
 * 결과 화면에서 요청하는 조사는 검사를 다시 돌리므로 검사 횟수에 함께 센다.
 */
export const MAX_MANUAL_CHECK_RUNS_PER_HOUR = 20;
export const MAX_MANUAL_SCENARIO_RUNS_PER_HOUR = 60;

/** 입력란의 글자를 검사 주기(분)로 읽는다. 범위 안의 정수가 아니면 null. */
export function parseScanIntervalMinutes(value: string): number | null {
  if (value.trim() === "") {
    return null;
  }

  const minutes = Number(value);

  if (
    !Number.isInteger(minutes) ||
    minutes < MIN_SCAN_INTERVAL_MINUTES ||
    minutes > MAX_SCAN_INTERVAL_MINUTES
  ) {
    return null;
  }

  return minutes;
}
