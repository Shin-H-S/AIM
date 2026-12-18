// 결과 화면의 "평소 대비" 줄 — 서버가 점수와 함께 저장한 회귀 판정을 읽는다.
//
// "직전보다 몇 점 낮다"는 사실이고 "평소 흔들림을 벗어났다"가 판정이다. 판정은 서버가
// 한 번 하고(score_breakdown.regression) 화면은 다시 계산하지 않는다.
// 규칙: docs/decisions/0003-noise-aware-regression-judgment.md
import type { RegressionConfirmation, RegressionJudgmentCategory, ScoreBreakdown } from "./api";
import { formatTolerance } from "./format";
import { scoreCategoryLabel } from "./scoreBreakdown";

const USUAL_RANGE_RULE = "usual-range-v1";

const JUDGMENT_STATUSES = new Set(["regressed", "within_usual_range", "improved"]);

const CONFIRMATION_OUTCOMES = new Set(["confirmed", "not_confirmed", "unavailable"]);

// 의심된 웹 성능은 최대 두 번 다시 잰다 (docs/decisions/0005-confirm-regression-by-remeasuring.md).
const MAX_REMEASUREMENTS = 2;

// AI 진단이 이 판정을 근거로 들 때 쓰는 근거 항목 id (API의 REGRESSION_JUDGMENT_EVIDENCE_ID).
export const REGRESSION_JUDGMENT_EVIDENCE_ID = "regression-judgment";

// AI 리포트의 개선/회귀 영역에서 "현재" 값과 견준 값의 이름. 판정에서 나온 변화는 평소
// 수준(최근 7회 중앙값)과 견준 것이고, 이 규칙 이전에 쓰인 리포트는 직전 검사와 견줬다.
export function reportChangeReferenceLabel(evidenceIds: string[]): "평소" | "이전" {
  return evidenceIds.includes(REGRESSION_JUDGMENT_EVIDENCE_ID) ? "평소" : "이전";
}

export type UsualRangeChip = {
  key: string;
  tone: "regressed" | "improved";
  text: string;
};

export type UsualRangeRow =
  // 판정이 없는 검사(이 규칙 이전에 채점됐거나 읽을 수 없는 판정) — 줄을 그리지 않는다.
  | { kind: "hidden" }
  // 판정은 했지만 판정한 카테고리가 없다 — 이유를 한 줄로 보여 준다.
  | { kind: "message"; text: string }
  | { kind: "judged"; chips: UsualRangeChip[]; rest: string | null };

export function buildUsualRangeRow(breakdown: ScoreBreakdown | null | undefined): UsualRangeRow {
  const categories = readJudgedCategories(breakdown);
  if (categories === null) {
    return { kind: "hidden" };
  }

  if (categories.length === 0) {
    return { kind: "message", text: emptyJudgmentMessage(breakdown) };
  }

  const chips = categories
    .filter((category) => category.status !== "within_usual_range")
    .map(buildChip);

  const rest = describeRest(categories.length - chips.length, chips.length > 0);
  const cancelledNotes = categories.flatMap(describeCancelledSuspicion);

  return {
    kind: "judged",
    chips,
    rest: [...(rest === null ? [] : [rest]), ...cancelledNotes].join(" · ") || null
  };
}

function buildChip(category: RegressionJudgmentCategory): UsualRangeChip {
  const regressed = category.status === "regressed";

  return {
    key: category.key,
    tone: regressed ? "regressed" : "improved",
    text:
      `${scoreCategoryLabel(category.key)} ${formatSigned(category.delta)} ${
        regressed ? "회귀" : "개선"
      } · 평소 ${category.baseline}, 허용 ±${formatTolerance(category.tolerance)}` +
      describeConfirmation(category)
  };
}

// 회귀로 남은 항목에 붙는 재측정 결과. 점수(current·delta)는 첫 측정 그대로다.
function describeConfirmation(category: RegressionJudgmentCategory): string {
  const confirmation = readConfirmation(category);
  if (confirmation === null || confirmation.outcome === "not_confirmed") {
    return "";
  }

  const scores = confirmation.remeasured.join(", ");
  if (confirmation.outcome === "confirmed") {
    return ` · 재측정 ${scores}`;
  }
  return scores ? ` · 재측정 ${scores} (확인 못 함)` : " · 재측정 못 함";
}

// 다시 재 보니 평소 범위였던 항목 — 평소 범위로 세되, 첫 측정이 낮았다는 사실은 적어 둔다.
function describeCancelledSuspicion(category: RegressionJudgmentCategory): string[] {
  const confirmation = readConfirmation(category);
  if (confirmation === null || confirmation.outcome !== "not_confirmed") {
    return [];
  }

  const label = scoreCategoryLabel(category.key);
  const scores = confirmation.remeasured.join(", ");
  return [`${label} 첫 측정 ${category.current} → 재측정 ${scores} (회귀 아님)`];
}

function describeRest(withinCount: number, hasChips: boolean): string | null {
  if (withinCount === 0) {
    return null;
  }

  if (hasChips) {
    return `그 외 ${withinCount}개 항목 평소 범위`;
  }

  return withinCount === 1 ? "1개 항목 평소 범위" : `${withinCount}개 항목 모두 평소 범위`;
}

function emptyJudgmentMessage(breakdown: ScoreBreakdown | null | undefined): string {
  const regressionStability = breakdown?.categories?.find(
    (category) => category.key === "regression_stability"
  );
  const hasHistory = regressionStability?.reasons?.some(
    (reason) => reason.code === "no_comparable_categories"
  );

  return hasHistory
    ? "이번 검사에는 평소와 비교할 수 있는 항목이 없습니다"
    : "비교할 이전 검사가 없습니다 — 두 번째 검사부터 표시됩니다";
}

// score_breakdown은 서버의 자유 JSON이다. 타입은 수기로 적은 기대일 뿐이므로, 모양이
// 다르면 화면을 깨뜨리지 않고 "판정 없음"으로 본다.
function readJudgedCategories(
  breakdown: ScoreBreakdown | null | undefined
): RegressionJudgmentCategory[] | null {
  const regression: unknown = breakdown?.regression;
  if (!isRecord(regression) || regression.rule !== USUAL_RANGE_RULE) {
    return null;
  }

  const categories: unknown = regression.categories;
  if (!Array.isArray(categories) || !categories.every(isJudgedCategory)) {
    return null;
  }

  return categories;
}

// 서버의 판독기(parse_stored_judgment)와 같은 기준이다. 점수·평소 수준·하락폭·이력 수는 정수로만
// 저장되고, 소수로 저장되는 값은 허용폭 하나다.
function isJudgedCategory(value: unknown): value is RegressionJudgmentCategory {
  return (
    isRecord(value) &&
    typeof value.key === "string" &&
    typeof value.status === "string" &&
    JUDGMENT_STATUSES.has(value.status) &&
    isInteger(value.current) &&
    isInteger(value.baseline) &&
    isInteger(value.delta) &&
    isFiniteNumber(value.tolerance) &&
    isInteger(value.history_count)
  );
}

// 재측정 결과를 서버의 판독기(parse_stored_confirmation)와 같은 기준으로 읽는다. 덧붙는
// 정보라, 모양이 틀리거나 판정과 어긋나면 그 항목이나 판정 전체를 버리지 않고 없는 것으로 본다.
function readConfirmation(category: RegressionJudgmentCategory): RegressionConfirmation | null {
  const confirmation: unknown = category.confirmation;
  if (!isConfirmation(confirmation)) {
    return null;
  }

  // 확정도 취소도 다시 잰 값이 있어야 나온다. 값이 없어도 되는 것은 "확인 못 함"뿐이다.
  if (confirmation.outcome !== "unavailable" && confirmation.remeasured.length === 0) {
    return null;
  }

  // 취소된 의심은 평소 범위로, 확정과 확인 못 함은 회귀로 저장된다.
  const expectedStatus =
    confirmation.outcome === "not_confirmed" ? "within_usual_range" : "regressed";
  return category.status === expectedStatus ? confirmation : null;
}

function isConfirmation(value: unknown): value is RegressionConfirmation {
  return (
    isRecord(value) &&
    typeof value.outcome === "string" &&
    CONFIRMATION_OUTCOMES.has(value.outcome) &&
    Array.isArray(value.remeasured) &&
    value.remeasured.length <= MAX_REMEASUREMENTS &&
    value.remeasured.every(isScore)
  );
}

function isScore(value: unknown): value is number {
  return isInteger(value) && value >= 0 && value <= 100;
}

function isInteger(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value);
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

function isFiniteNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function formatSigned(value: number): string {
  return value > 0 ? `+${value}` : `${value}`;
}

// 직전 검사·기준점 검사와의 차이. 판정이 아니라 사실이므로 색 없이 숫자만 적는다.
export type FactDeltas = {
  overall_score_delta: number | null;
  availability_score_delta: number | null;
  performance_score_delta: number | null;
  web_performance_score_delta: number | null;
  accessibility_score_delta: number | null;
  seo_basic_quality_score_delta: number | null;
  response_time_delta_ms: number | null;
};

export function buildFactDeltaText(deltas: FactDeltas): string | null {
  const scoreParts = [
    { label: "종합", value: deltas.overall_score_delta },
    { label: "가용성", value: deltas.availability_score_delta },
    { label: "성능", value: deltas.performance_score_delta },
    { label: "웹 성능", value: deltas.web_performance_score_delta },
    { label: "접근성", value: deltas.accessibility_score_delta },
    { label: "SEO/품질", value: deltas.seo_basic_quality_score_delta }
  ].flatMap(({ label, value }) => (value ? [`${label} ${formatSigned(value)}`] : []));

  const parts = deltas.response_time_delta_ms
    ? [...scoreParts, `응답 ${formatSigned(deltas.response_time_delta_ms)}ms`]
    : scoreParts;

  return parts.length > 0 ? parts.join(" · ") : null;
}
