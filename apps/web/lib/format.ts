export function formatDateTime(value: string): string {
  return new Intl.DateTimeFormat("ko-KR", {
    dateStyle: "medium",
    timeStyle: "short"
  }).format(new Date(value));
}

export function formatNullableDateTime(value: string | null): string {
  return value ? formatDateTime(value) : "아직 없음";
}

export function formatMilliseconds(value: number | null): string {
  return value === null ? "알 수 없음" : `${value}ms`;
}

// 회귀 판정의 허용폭을 소수 첫째 자리까지 "버림"해 보여 준다. 하락폭은 정수라 버림한 값과
// 비교해도 판정이 뒤집히지 않지만, 반올림하면 "5점 하락, 허용 ±5점"처럼 판정과 모순돼 보인다.
// 서버가 소수 둘째 자리까지 저장하므로 100배한 정수에서 자른다 — 10배로 바로 자르면
// 4.6 * 10 = 45.99999999999999 같은 부동소수 오차에 걸린다.
export function formatTolerance(tolerance: number): string {
  const tenths = Math.floor(Math.round(tolerance * 100) / 10);
  const whole = Math.floor(tenths / 10);
  const fraction = tenths % 10;

  return fraction === 0 ? `${whole}` : `${whole}.${fraction}`;
}

// Detail/polling screens show seconds so consecutive refreshes are distinguishable.
export function formatDetailDateTime(value: string | null): string {
  if (!value) {
    return "없음";
  }

  return new Intl.DateTimeFormat("ko-KR", {
    dateStyle: "medium",
    timeStyle: "medium"
  }).format(new Date(value));
}

export function formatTimeOfDay(value: string): string {
  return new Intl.DateTimeFormat("ko-KR", { timeStyle: "short" }).format(new Date(value));
}

export function formatDateWithWeekday(value: string): string {
  return new Intl.DateTimeFormat("ko-KR", { dateStyle: "full" }).format(new Date(value));
}

// 시작~종료 소요 시간. 아직 끝나지 않았거나 계산할 수 없으면 "—".
export function formatDuration(startedAt: string | null, finishedAt: string | null): string {
  if (!startedAt || !finishedAt) {
    return "—";
  }

  const elapsedMs = new Date(finishedAt).getTime() - new Date(startedAt).getTime();

  if (!Number.isFinite(elapsedMs) || elapsedMs < 0) {
    return "—";
  }

  const totalSeconds = Math.round(elapsedMs / 1000);
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;

  if (minutes === 0) {
    return `${seconds}초`;
  }

  return `${minutes}분 ${seconds}초`;
}

export function formatRelativeTime(value: string, now: Date = new Date()): string {
  const elapsedMs = now.getTime() - new Date(value).getTime();

  if (!Number.isFinite(elapsedMs) || elapsedMs < 0) {
    return formatDateTime(value);
  }

  const minutes = Math.floor(elapsedMs / 60_000);

  if (minutes < 1) {
    return "방금 전";
  }

  if (minutes < 60) {
    return `${minutes}분 전`;
  }

  const hours = Math.floor(minutes / 60);

  if (hours < 24) {
    return `${hours}시간 전`;
  }

  const days = Math.floor(hours / 24);

  if (days === 1) {
    return "어제";
  }

  if (days < 7) {
    return `${days}일 전`;
  }

  return new Intl.DateTimeFormat("ko-KR", { dateStyle: "medium" }).format(new Date(value));
}
