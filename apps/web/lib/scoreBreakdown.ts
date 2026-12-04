import type {
  ScoreBreakdown,
  ScoreBreakdownCategory,
  ScoreBreakdownGate,
  ScoreBreakdownReason
} from "./api";
import { formatMilliseconds, formatTolerance } from "./format";

const categoryLabels: Record<string, string> = {
  availability: "가용성",
  functional_stability: "기능 안정성",
  web_performance: "웹 성능",
  accessibility: "접근성",
  seo_basic_quality: "SEO/기본 품질",
  regression_stability: "회귀 안정성"
};

const riskLabels: Record<string, string> = {
  STABLE: "안정",
  WARNING: "주의",
  RISK: "위험"
};

const gateLabels: Record<string, string> = {
  availability_missing: "가용성 검사 결과 없음",
  service_unavailable: "서비스 응답 실패",
  response_time_over_double_threshold: "응답 시간이 임계값의 2배 초과",
  ssl_invalid: "SSL 인증서 무효",
  scenario_failed: "핵심 시나리오 실패",
  lighthouse_failed: "Lighthouse 검사 실패",
  performance_below_threshold: "성능 점수가 품질 임계값 미만"
};

export function scoreCategoryLabel(key: string): string {
  return categoryLabels[key] ?? key;
}

export function scoreGateLabel(gate: ScoreBreakdownGate): string {
  return gateLabels[gate.code] ?? gate.detail ?? gate.code;
}

export function scoreReasonText(reason: ScoreBreakdownReason): string {
  switch (reason.code) {
    case "all_checks_passed":
      return "응답 성공, 모든 감점 항목 통과";
    case "service_unavailable":
      return "서비스가 응답하지 않아 0점 처리";
    case "not_collected":
      return "검사 결과가 수집되지 않아 평가 제외";
    case "no_https":
      return "HTTPS 미사용 −10점";
    case "redirect_chain":
      return `리다이렉트 ${reason.value ?? "다수"}회 −5점`;
    case "response_time_over_threshold":
      return `응답 시간 ${formatMilliseconds(reason.value ?? null)}이 임계값(${formatMilliseconds(
        reason.threshold ?? null
      )})을 초과해 −20점`;
    case "response_time_over_double_threshold":
      return `응답 시간 ${formatMilliseconds(reason.value ?? null)}이 임계값(${formatMilliseconds(
        reason.threshold ?? null
      )})의 2배를 초과해 −40점`;
    case "lighthouse_failed":
      return "Lighthouse 검사 실패로 0점 처리";
    case "lighthouse_score":
      return "Lighthouse 점수를 그대로 반영";
    case "score_not_reported":
      return "Lighthouse가 이 항목의 점수를 제공하지 않아 평가 제외";
    case "average_of_seo_and_best_practices":
      return `SEO ${reason.seo ?? "-"}점과 권장사항 ${reason.best_practices ?? "-"}점의 평균`;
    case "no_scenario_runs":
      return "연결된 시나리오가 없어 평가 제외 — 시나리오를 등록하면 이 항목이 점수에 반영됩니다";
    case "no_scored_scenario_runs":
      return "완료된 시나리오 실행이 없어 평가 제외";
    case "scenario_runs_scored":
      return `시나리오 실행 결과 반영 (실패 ${reason.failed ?? 0} · step 실패 포함 ${
        reason.with_failed_steps ?? 0
      } · 성공 ${reason.clean ?? 0})`;
    case "console_errors_deducted":
      return `브라우저 콘솔 에러 ${reason.errors ?? 0}건 — 실행 점수에서 ${
        reason.points ?? 0
      }점 감점 (1건당 5점, 실행당 최대 20점)`;
    case "no_previous_run":
      return "비교할 이전 검사가 없어 평가 제외 — 두 번째 검사부터 반영됩니다";
    case "no_comparable_categories":
      return "이전 검사와 비교 가능한 카테고리가 없어 평가 제외";
    case "no_usual_range_regressions":
      return `평소 수준(최근 7회 중앙값)에서 평소 흔들림을 벗어난 하락 없음 (${
        reason.compared ?? "-"
      }개 비교)`;
    case "usual_range_regression":
      return usualRangeRegressionText(reason);
    // 아래 두 코드는 평소 대비 판정(breakdown version 2) 이전에 채점된 검사에만 남아 있다.
    case "no_regressions":
      return `직전 검사 대비 하락한 카테고리 없음 (${reason.compared ?? "-"}개 비교)`;
    case "category_regressions":
      return `직전 검사 대비 카테고리 점수가 총 ${reason.total_drop ?? "-"}점 하락해 ${
        reason.points ?? "-"
      }점`;
    case "not_implemented":
      return "준비 중인 항목이라 평가 제외";
    default:
      return reason.code;
  }
}

function usualRangeRegressionText(reason: ScoreBreakdownReason): string {
  const label = scoreCategoryLabel(reason.category ?? "-");
  const tolerance = reason.tolerance === undefined ? "-" : formatTolerance(reason.tolerance);
  const penalty = reason.points === undefined ? "감점" : `−${Math.abs(reason.points)}점`;

  return `${label}${subjectParticle(label)} 평소 ${reason.baseline ?? "-"}점보다 ${
    reason.drop ?? "-"
  }점 낮아(허용 ±${tolerance}점) ${penalty}`;
}

// 마지막 글자의 받침 유무로 주격 조사(이/가)를 고른다. 한글이 아니면 둘 다 적는다.
function subjectParticle(word: string): string {
  const code = word.charCodeAt(word.length - 1);
  if (Number.isNaN(code) || code < 0xac00 || code > 0xd7a3) {
    return "이(가)";
  }

  return (code - 0xac00) % 28 > 0 ? "이" : "가";
}

const LEGACY_REGRESSION_STABILITY_HINT =
  "직전 검사 대비 카테고리 점수 하락 폭으로 계산한 회귀 안정성입니다. 첫 검사는 평가 제외.";

const USUAL_RANGE_REGRESSION_STABILITY_HINT =
  "평소 수준(최근 7회 중앙값)에서 평소 흔들림을 벗어난 하락 폭으로 계산한 회귀 안정성입니다. 첫 검사는 평가 제외.";

// 회귀 안정성 점수의 설명. 평소 대비 판정이 없는 과거 검사는 직전 대비 규칙으로 채점됐다.
export function regressionStabilityHint(breakdown: ScoreBreakdown | null | undefined): string {
  return breakdown?.regression
    ? USUAL_RANGE_REGRESSION_STABILITY_HINT
    : LEGACY_REGRESSION_STABILITY_HINT;
}

function evaluatedCategories(breakdown: ScoreBreakdown): ScoreBreakdownCategory[] {
  return breakdown.categories.filter((category) => category.score !== null);
}

function excludedCategories(breakdown: ScoreBreakdown): ScoreBreakdownCategory[] {
  return breakdown.categories.filter((category) => category.score === null);
}

export function buildBreakdownSummary(breakdown: ScoreBreakdown): string {
  const sentences: string[] = [];

  const zeroCategories = evaluatedCategories(breakdown).filter(
    (category) => category.score === 0
  );
  if (zeroCategories.length > 0) {
    const allLighthouseFailures = zeroCategories.every((category) =>
      category.reasons.some((reason) => reason.code === "lighthouse_failed")
    );
    const labels = zeroCategories.map((category) => scoreCategoryLabel(category.key)).join("·");
    sentences.push(
      allLighthouseFailures
        ? `Lighthouse 검사가 실패해 ${labels} 항목이 0점 처리되었습니다.`
        : `${labels} 항목이 0점 처리되었습니다.`
    );
  }

  const excluded = excludedCategories(breakdown);
  if (excluded.length > 0) {
    const labels = excluded.map((category) => scoreCategoryLabel(category.key)).join("·");
    const excludedWeight = excluded.reduce((total, category) => total + category.weight, 0);
    sentences.push(`${labels} 항목(${excludedWeight}%)은 이번 평가에서 제외되었습니다.`);
  }

  sentences.push(
    `평가된 ${breakdown.overall.evaluated_weight}% 가중치 기준으로 종합 ${breakdown.overall.score}점입니다.`
  );

  if (breakdown.gate) {
    sentences.push(
      `${scoreGateLabel(breakdown.gate)}로 위험도 '${
        riskLabels[breakdown.gate.deployment_risk] ?? breakdown.gate.deployment_risk
      }'가 적용되고 등급이 최대 ${breakdown.gate.grade_cap}로 제한되었습니다.`
    );
  }

  return sentences.join(" ");
}
