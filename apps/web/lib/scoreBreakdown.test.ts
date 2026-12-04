import { describe, expect, it } from "vitest";
import type { ScoreBreakdown } from "./api";
import {
  buildBreakdownSummary,
  regressionStabilityHint,
  scoreCategoryLabel,
  scoreGateLabel,
  scoreReasonText
} from "./scoreBreakdown";

function breakdownFixture(overrides: Partial<ScoreBreakdown> = {}): ScoreBreakdown {
  return {
    version: 1,
    categories: [
      { key: "availability", weight: 25, score: 100, reasons: [{ code: "all_checks_passed" }] },
      {
        key: "functional_stability",
        weight: 30,
        score: null,
        reasons: [{ code: "no_scenario_runs" }]
      },
      { key: "web_performance", weight: 20, score: 0, reasons: [{ code: "lighthouse_failed" }] },
      { key: "accessibility", weight: 10, score: 0, reasons: [{ code: "lighthouse_failed" }] },
      {
        key: "seo_basic_quality",
        weight: 5,
        score: 0,
        reasons: [{ code: "lighthouse_failed" }]
      },
      {
        key: "regression_stability",
        weight: 10,
        score: null,
        reasons: [{ code: "not_implemented" }]
      }
    ],
    gate: {
      code: "lighthouse_failed",
      deployment_risk: "RISK",
      grade_cap: "D",
      detail: "Lighthouse CLI failed."
    },
    overall: { score: 42, evaluated_weight: 60, grade_before_gate: "F" },
    ...overrides
  };
}

describe("scoreReasonText", () => {
  it("describes availability deductions with values", () => {
    expect(
      scoreReasonText({
        code: "response_time_over_threshold",
        points: -20,
        value: 1500,
        threshold: 1000
      })
    ).toBe("응답 시간 1500ms이 임계값(1000ms)을 초과해 −20점");
  });

  it("describes scenario scoring counts", () => {
    expect(
      scoreReasonText({ code: "scenario_runs_scored", failed: 1, with_failed_steps: 0, clean: 2 })
    ).toBe("시나리오 실행 결과 반영 (실패 1 · step 실패 포함 0 · 성공 2)");
  });

  it("describes console error deductions", () => {
    expect(scoreReasonText({ code: "console_errors_deducted", errors: 2, points: 10 })).toBe(
      "브라우저 콘솔 에러 2건 — 실행 점수에서 10점 감점 (1건당 5점, 실행당 최대 20점)"
    );
  });

  it("falls back to the raw code for unknown reasons", () => {
    expect(scoreReasonText({ code: "mystery" })).toBe("mystery");
  });

  it("describes a run with no usual-range regression", () => {
    expect(scoreReasonText({ code: "no_usual_range_regressions", compared: 5 })).toBe(
      "평소 수준(최근 7회 중앙값)에서 평소 흔들림을 벗어난 하락 없음 (5개 비교)"
    );
  });

  it("describes a usual-range regression with its baseline, tolerance and penalty", () => {
    expect(
      scoreReasonText({
        code: "usual_range_regression",
        category: "web_performance",
        drop: 9,
        baseline: 93,
        tolerance: 6,
        points: -18
      })
    ).toBe("웹 성능이 평소 93점보다 9점 낮아(허용 ±6점) −18점");
  });

  it("does not round the tolerance up to the flagged drop", () => {
    expect(
      scoreReasonText({
        code: "usual_range_regression",
        category: "web_performance",
        drop: 5,
        baseline: 93,
        tolerance: 4.88,
        points: -10
      })
    ).toBe("웹 성능이 평소 93점보다 5점 낮아(허용 ±4.8점) −10점");
  });

  it("picks the subject particle by the label's final consonant", () => {
    expect(
      scoreReasonText({
        code: "usual_range_regression",
        category: "seo_basic_quality",
        drop: 4,
        baseline: 96,
        tolerance: 0,
        points: -8
      })
    ).toBe("SEO/기본 품질이 평소 96점보다 4점 낮아(허용 ±0점) −8점");
    // 라벨을 모르는 카테고리는 key를 그대로 쓰고 조사를 양쪽으로 적는다.
    expect(
      scoreReasonText({
        code: "usual_range_regression",
        category: "future_category",
        drop: 4,
        baseline: 96,
        tolerance: 0,
        points: -8
      })
    ).toBe("future_category이(가) 평소 96점보다 4점 낮아(허용 ±0점) −8점");
  });

  it("keeps the previous-run wording for runs scored before the usual-range rule", () => {
    expect(scoreReasonText({ code: "no_regressions", compared: 4 })).toBe(
      "직전 검사 대비 하락한 카테고리 없음 (4개 비교)"
    );
    expect(
      scoreReasonText({
        code: "category_regressions",
        points: -30,
        total_drop: 15,
        regressed: [
          { category: "web_performance", drop: 10 },
          { category: "accessibility", drop: 5 }
        ]
      })
    ).toBe("직전 검사 대비 카테고리 점수가 총 15점 하락해 -30점");
  });

  it("words the no-comparable-categories reason so it is true under both rules", () => {
    expect(scoreReasonText({ code: "no_comparable_categories" })).toBe(
      "이전 검사와 비교 가능한 카테고리가 없어 평가 제외"
    );
  });
});

describe("regressionStabilityHint", () => {
  it("explains the usual-range rule when the run carries a judgment", () => {
    expect(
      regressionStabilityHint(
        breakdownFixture({ version: 2, regression: { rule: "usual-range-v1", categories: [] } })
      )
    ).toBe(
      "평소 수준(최근 7회 중앙값)에서 평소 흔들림을 벗어난 하락 폭으로 계산한 회귀 안정성입니다. 첫 검사는 평가 제외."
    );
  });

  it("keeps the previous-run explanation for runs scored before the rule", () => {
    const legacyHint =
      "직전 검사 대비 카테고리 점수 하락 폭으로 계산한 회귀 안정성입니다. 첫 검사는 평가 제외.";

    expect(regressionStabilityHint(breakdownFixture())).toBe(legacyHint);
    expect(regressionStabilityHint(null)).toBe(legacyHint);
    expect(regressionStabilityHint(undefined)).toBe(legacyHint);
  });
});

describe("buildBreakdownSummary", () => {
  it("explains zeroed categories, exclusions, the overall score, and the gate", () => {
    const summary = buildBreakdownSummary(breakdownFixture());

    expect(summary).toContain("Lighthouse 검사가 실패해 웹 성능·접근성·SEO/기본 품질 항목이 0점 처리");
    expect(summary).toContain("기능 안정성·회귀 안정성 항목(40%)은 이번 평가에서 제외");
    expect(summary).toContain("평가된 60% 가중치 기준으로 종합 42점");
    expect(summary).toContain("등급이 최대 D로 제한");
  });

  it("omits the gate sentence when no gate fired", () => {
    const summary = buildBreakdownSummary(breakdownFixture({ gate: null }));

    expect(summary).not.toContain("등급이 최대");
  });
});

describe("labels", () => {
  it("maps category keys and gate codes to Korean labels", () => {
    expect(scoreCategoryLabel("web_performance")).toBe("웹 성능");
    expect(
      scoreGateLabel({
        code: "lighthouse_failed",
        deployment_risk: "RISK",
        grade_cap: "D",
        detail: null
      })
    ).toBe("Lighthouse 검사 실패");
  });
});
