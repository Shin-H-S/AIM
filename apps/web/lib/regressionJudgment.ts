// 결과 화면의 "평소 대비" 줄 — 서버가 점수와 함께 저장한 회귀 판정을 읽는다.
//
// "직전보다 몇 점 낮다"는 사실이고 "평소 흔들림을 벗어났다"가 판정이다. 판정은 서버가
// 한 번 하고(score_breakdown.regression) 화면은 다시 계산하지 않는다.
// 규칙: docs/decisions/0003-noise-aware-regression-judgment.md
import type { RegressionJudgmentCategory, ScoreBreakdown } from "./api";
import { formatTolerance } from "./format";
import { scoreCategoryLabel } from "./scoreBreakdown";

const USUAL_RANGE_RULE = "usual-range-v1";

const JUDGMENT_STATUSES = new Set(["regressed", "within_usual_range", "improved"]);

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

  return {
    kind: "judged",
    chips,
    rest: describeRest(categories.length - chips.length, chips.length > 0)
  };
}

function buildChip(category: RegressionJudgmentCategory): UsualRangeChip {
  const regressed = category.status === "regressed";

  return {
    key: category.key,
    tone: regressed ? "regressed" : "improved",
    text: `${scoreCategoryLabel(category.key)} ${formatSigned(category.delta)} ${
      regressed ? "회귀" : "개선"
    } · 평소 ${category.baseline}, 허용 ±${formatTolerance(category.tolerance)}`
  };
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

function isJudgedCategory(value: unknown): value is RegressionJudgmentCategory {
  return (
    isRecord(value) &&
    typeof value.key === "string" &&
    typeof value.status === "string" &&
    JUDGMENT_STATUSES.has(value.status) &&
    isFiniteNumber(value.current) &&
    isFiniteNumber(value.baseline) &&
    isFiniteNumber(value.delta) &&
    isFiniteNumber(value.tolerance) &&
    isFiniteNumber(value.history_count)
  );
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
