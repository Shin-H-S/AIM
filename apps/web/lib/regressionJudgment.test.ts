import { describe, expect, it } from "vitest";
import type {
  RegressionConfirmation,
  RegressionJudgmentCategory,
  ScoreBreakdown,
  ScoreBreakdownReason
} from "./api";
import {
  buildFactDeltaText,
  buildUsualRangeRow,
  REGRESSION_JUDGMENT_EVIDENCE_ID,
  reportChangeReferenceLabel
} from "./regressionJudgment";

const JUDGED_KEYS = [
  "availability",
  "functional_stability",
  "web_performance",
  "accessibility",
  "seo_basic_quality"
];

function judged(
  key: string,
  overrides: Partial<RegressionJudgmentCategory> = {}
): RegressionJudgmentCategory {
  return {
    key,
    status: "within_usual_range",
    current: 100,
    baseline: 100,
    delta: 0,
    tolerance: 0,
    history_count: 28,
    ...overrides
  };
}

const webPerformanceRegressed = judged("web_performance", {
  status: "regressed",
  current: 84,
  baseline: 93,
  delta: -9,
  tolerance: 6
});

// 다섯 카테고리를 모두 판정한 breakdown. `replacements`에 준 항목이 같은 key의 자리를 대신한다.
function allJudged(...replacements: RegressionJudgmentCategory[]): RegressionJudgmentCategory[] {
  return JUDGED_KEYS.map(
    (key) => replacements.find((replacement) => replacement.key === key) ?? judged(key)
  );
}

function breakdownWith(
  regression: unknown,
  regressionReasons: ScoreBreakdownReason[] = [{ code: "no_usual_range_regressions", compared: 5 }]
): ScoreBreakdown {
  return {
    version: 2,
    categories: [
      { key: "availability", weight: 25, score: 100, reasons: [{ code: "all_checks_passed" }] },
      { key: "regression_stability", weight: 10, score: 100, reasons: regressionReasons }
    ],
    gate: null,
    overall: { score: 98, evaluated_weight: 100, grade_before_gate: "A" },
    // score_breakdown은 자유 JSON이라 서버가 보낸 모양이 타입과 다를 수 있다.
    regression: regression as ScoreBreakdown["regression"]
  };
}

function judgedBreakdown(categories: RegressionJudgmentCategory[]): ScoreBreakdown {
  return breakdownWith({ rule: "usual-range-v1", categories });
}

describe("buildUsualRangeRow", () => {
  it("shows a regressed category as a chip and counts the rest", () => {
    expect(buildUsualRangeRow(judgedBreakdown(allJudged(webPerformanceRegressed)))).toEqual({
      kind: "judged",
      chips: [
        { key: "web_performance", tone: "regressed", text: "웹 성능 -9 회귀 · 평소 93, 허용 ±6" }
      ],
      rest: "그 외 4개 항목 평소 범위"
    });
  });

  it("says every category is within the usual range when nothing stands out", () => {
    expect(buildUsualRangeRow(judgedBreakdown(allJudged()))).toEqual({
      kind: "judged",
      chips: [],
      rest: "5개 항목 모두 평소 범위"
    });
  });

  it("shows an improved category as a chip with its own tone", () => {
    const improved = judged("accessibility", {
      status: "improved",
      current: 95,
      baseline: 90,
      delta: 5
    });

    expect(buildUsualRangeRow(judgedBreakdown(allJudged(improved)))).toEqual({
      kind: "judged",
      chips: [{ key: "accessibility", tone: "improved", text: "접근성 +5 개선 · 평소 90, 허용 ±0" }],
      rest: "그 외 4개 항목 평소 범위"
    });
  });

  it("keeps the judged order when several categories stand out", () => {
    const accessibilityRegressed = judged("accessibility", {
      status: "regressed",
      current: 95,
      baseline: 100,
      delta: -5
    });

    const row = buildUsualRangeRow(
      judgedBreakdown(allJudged(accessibilityRegressed, webPerformanceRegressed))
    );

    expect(row.kind === "judged" && row.chips.map((chip) => chip.key)).toEqual([
      "web_performance",
      "accessibility"
    ]);
    expect(row.kind === "judged" && row.rest).toBe("그 외 3개 항목 평소 범위");
  });

  it("has nothing to add when the only judged category regressed", () => {
    expect(buildUsualRangeRow(judgedBreakdown([webPerformanceRegressed]))).toEqual({
      kind: "judged",
      chips: [
        { key: "web_performance", tone: "regressed", text: "웹 성능 -9 회귀 · 평소 93, 허용 ±6" }
      ],
      rest: null
    });
  });

  it("does not say 'all' about a single judged category", () => {
    expect(buildUsualRangeRow(judgedBreakdown([judged("availability")]))).toEqual({
      kind: "judged",
      chips: [],
      rest: "1개 항목 평소 범위"
    });
  });

  it("never shows a tolerance at or above the drop that was flagged", () => {
    // 서버는 허용폭 4.88을 넘는 5점 하락을 회귀로 판정했다. 반올림해 "±4.9"나 "±5"로
    // 보이면 판정과 모순돼 보인다.
    const flagged = judged("web_performance", {
      status: "regressed",
      current: 88,
      baseline: 93,
      delta: -5,
      tolerance: 4.88
    });

    const row = buildUsualRangeRow(judgedBreakdown([flagged]));

    expect(row.kind === "judged" && row.chips[0].text).toBe("웹 성능 -5 회귀 · 평소 93, 허용 ±4.8");
  });

  it("explains the first run instead of showing an empty row", () => {
    const breakdown = breakdownWith({ rule: "usual-range-v1", categories: [] }, [
      { code: "no_previous_run" }
    ]);

    expect(buildUsualRangeRow(breakdown)).toEqual({
      kind: "message",
      text: "비교할 이전 검사가 없습니다 — 두 번째 검사부터 표시됩니다"
    });
  });

  it("explains a run that has history but nothing comparable this time", () => {
    const breakdown = breakdownWith({ rule: "usual-range-v1", categories: [] }, [
      { code: "no_comparable_categories" }
    ]);

    expect(buildUsualRangeRow(breakdown)).toEqual({
      kind: "message",
      text: "이번 검사에는 평소와 비교할 수 있는 항목이 없습니다"
    });
  });

  it("hides the row for runs scored before the usual-range rule", () => {
    const legacy: ScoreBreakdown = {
      version: 1,
      categories: [],
      gate: null,
      overall: { score: 98, evaluated_weight: 100, grade_before_gate: "A" }
    };

    expect(buildUsualRangeRow(legacy)).toEqual({ kind: "hidden" });
    expect(buildUsualRangeRow(null)).toEqual({ kind: "hidden" });
    expect(buildUsualRangeRow(undefined)).toEqual({ kind: "hidden" });
  });

  it.each([
    ["regression is null", null],
    ["regression is not an object", "usual-range-v1"],
    ["the rule is unknown", { rule: "some-future-rule", categories: [] }],
    ["categories is missing", { rule: "usual-range-v1" }],
    ["categories is not an array", { rule: "usual-range-v1", categories: "none" }],
    ["an entry is not an object", { rule: "usual-range-v1", categories: ["web_performance"] }],
    [
      "an entry lacks a field",
      { rule: "usual-range-v1", categories: [{ key: "web_performance", status: "regressed" }] }
    ],
    [
      "an entry has an unknown status",
      { rule: "usual-range-v1", categories: [{ ...webPerformanceRegressed, status: "exploded" }] }
    ],
    [
      "an entry has a non-numeric value",
      { rule: "usual-range-v1", categories: [{ ...webPerformanceRegressed, baseline: "93" }] }
    ],
    [
      "an entry has a non-finite tolerance",
      { rule: "usual-range-v1", categories: [{ ...webPerformanceRegressed, tolerance: null }] }
    ],
    // 점수와 하락폭, 이력 수는 정수로만 저장된다. 서버의 판독기(parse_stored_judgment)도 정수만 받는다.
    [
      "an entry has a fractional score",
      { rule: "usual-range-v1", categories: [{ ...webPerformanceRegressed, current: 84.5 }] }
    ],
    [
      "an entry has a fractional usual level",
      { rule: "usual-range-v1", categories: [{ ...webPerformanceRegressed, baseline: 93.5 }] }
    ],
    [
      "an entry has a fractional drop",
      { rule: "usual-range-v1", categories: [{ ...webPerformanceRegressed, delta: -9.5 }] }
    ],
    [
      "an entry has a fractional history count",
      { rule: "usual-range-v1", categories: [{ ...webPerformanceRegressed, history_count: 9.5 }] }
    ]
  ])("hides the row instead of crashing when %s", (_label, regression) => {
    expect(buildUsualRangeRow(breakdownWith(regression))).toEqual({ kind: "hidden" });
  });

  it("reads a fractional tolerance — the tolerance is the one value stored with decimals", () => {
    const row = buildUsualRangeRow(
      judgedBreakdown(allJudged({ ...webPerformanceRegressed, tolerance: 4.88 }))
    );

    expect(row.kind).toBe("judged");
  });
});

describe("buildUsualRangeRow with a re-measurement confirmation", () => {
  const suspected = judged("web_performance", {
    status: "regressed",
    current: 87,
    baseline: 93,
    delta: -6,
    tolerance: 4.88
  });

  const cancelled = judged("web_performance", {
    status: "within_usual_range",
    current: 87,
    baseline: 93,
    delta: -6,
    tolerance: 4.88,
    confirmation: { outcome: "not_confirmed", remeasured: [92, 89] }
  });

  function chipText(category: RegressionJudgmentCategory): string | false {
    const row = buildUsualRangeRow(judgedBreakdown([category]));
    return row.kind === "judged" && row.chips[0].text;
  }

  it.each<[string, RegressionConfirmation, string]>([
    ["confirmed by one re-measurement", { outcome: "confirmed", remeasured: [86] }, " · 재측정 86"],
    [
      "confirmed by two re-measurements",
      { outcome: "confirmed", remeasured: [92, 88] },
      " · 재측정 92, 88"
    ],
    ["not re-measured at all", { outcome: "unavailable", remeasured: [] }, " · 재측정 못 함"],
    [
      "re-measured once but not confirmed",
      { outcome: "unavailable", remeasured: [92] },
      " · 재측정 92 (확인 못 함)"
    ],
    // 아래는 규칙이 낼 수 없는 조합이다 — 서버의 판독기처럼 재측정 결과만 없는 것으로 본다.
    ["confirmed without scores", { outcome: "confirmed", remeasured: [] }, ""],
    [
      "confirmed by more re-measurements than the rule takes",
      { outcome: "confirmed", remeasured: [86, 85, 84] },
      ""
    ],
    ["the outcome says the suspicion was cancelled", { outcome: "not_confirmed", remeasured: [92] }, ""]
  ])("adds the re-measurement to a regressed chip when %s", (_label, confirmation, suffix) => {
    expect(chipText({ ...suspected, confirmation })).toBe(
      `웹 성능 -6 회귀 · 평소 93, 허용 ±4.8${suffix}`
    );
  });

  it("adds nothing to an improved chip — only a suspected regression is measured again", () => {
    const improved = judged("web_performance", {
      status: "improved",
      current: 99,
      baseline: 93,
      delta: 6,
      tolerance: 4.88,
      confirmation: { outcome: "confirmed", remeasured: [86] }
    });

    expect(chipText(improved)).toBe("웹 성능 +6 개선 · 평소 93, 허용 ±4.8");
  });

  it("leaves a regressed chip without a confirmation unchanged", () => {
    expect(chipText(suspected)).toBe("웹 성능 -6 회귀 · 평소 93, 허용 ±4.8");
  });

  it("notes a cancelled suspicion when everything is within the usual range", () => {
    expect(buildUsualRangeRow(judgedBreakdown(allJudged(cancelled)))).toEqual({
      kind: "judged",
      chips: [],
      rest: "5개 항목 모두 평소 범위 · 웹 성능 첫 측정 87 → 재측정 92, 89 (회귀 아님)"
    });
  });

  it("notes a cancelled suspicion after the rest when another category stands out", () => {
    const accessibilityRegressed = judged("accessibility", {
      status: "regressed",
      current: 95,
      baseline: 100,
      delta: -5
    });

    expect(
      buildUsualRangeRow(judgedBreakdown(allJudged(accessibilityRegressed, cancelled)))
    ).toEqual({
      kind: "judged",
      chips: [
        { key: "accessibility", tone: "regressed", text: "접근성 -5 회귀 · 평소 100, 허용 ±0" }
      ],
      rest: "그 외 4개 항목 평소 범위 · 웹 성능 첫 측정 87 → 재측정 92, 89 (회귀 아님)"
    });
  });

  it.each<[string, RegressionConfirmation]>([
    ["confirmed", { outcome: "confirmed", remeasured: [86] }],
    ["unavailable", { outcome: "unavailable", remeasured: [] }]
  ])("adds no note when a within-range category claims the regression was %s", (_label, confirmation) => {
    const row = buildUsualRangeRow(judgedBreakdown(allJudged({ ...cancelled, confirmation })));

    expect(row.kind === "judged" && row.rest).toBe("5개 항목 모두 평소 범위");
  });

  it("adds no note for a within-range category without a confirmation", () => {
    const row = buildUsualRangeRow(
      judgedBreakdown(allJudged({ ...cancelled, confirmation: undefined }))
    );

    expect(row.kind === "judged" && row.rest).toBe("5개 항목 모두 평소 범위");
  });

  it.each([
    ["the outcome is unknown", { outcome: "maybe", remeasured: [92] }],
    ["remeasured is not an array", { outcome: "not_confirmed", remeasured: "92" }],
    ["a score is not an integer", { outcome: "not_confirmed", remeasured: [92.5] }],
    ["a score is not a number", { outcome: "not_confirmed", remeasured: [true] }],
    ["a score is out of range", { outcome: "not_confirmed", remeasured: [101] }],
    ["there are more scores than the rule takes", { outcome: "not_confirmed", remeasured: [92, 89, 90] }],
    ["a cancellation has no re-measured score", { outcome: "not_confirmed", remeasured: [] }],
    ["the confirmation is not an object", "not_confirmed"]
  ])("ignores a confirmation but still shows the row when %s", (_label, confirmation) => {
    const malformedCancelled = {
      ...cancelled,
      confirmation
    } as unknown as RegressionJudgmentCategory;
    const malformedRegressed = {
      ...suspected,
      confirmation
    } as unknown as RegressionJudgmentCategory;

    expect(buildUsualRangeRow(judgedBreakdown(allJudged(malformedCancelled)))).toEqual({
      kind: "judged",
      chips: [],
      rest: "5개 항목 모두 평소 범위"
    });
    expect(chipText(malformedRegressed)).toBe("웹 성능 -6 회귀 · 평소 93, 허용 ±4.8");
  });
});

describe("buildFactDeltaText", () => {
  const noChange = {
    overall_score_delta: 0,
    availability_score_delta: 0,
    performance_score_delta: null,
    web_performance_score_delta: 0,
    accessibility_score_delta: 0,
    seo_basic_quality_score_delta: 0,
    response_time_delta_ms: 0
  };

  it("lists changed metrics as plain signed numbers", () => {
    expect(
      buildFactDeltaText({
        ...noChange,
        overall_score_delta: -2,
        performance_score_delta: -5,
        web_performance_score_delta: -5,
        response_time_delta_ms: 12
      })
    ).toBe("종합 -2 · 성능 -5 · 웹 성능 -5 · 응답 +12ms");
  });

  it("labels every score metric in a fixed order", () => {
    expect(
      buildFactDeltaText({
        ...noChange,
        overall_score_delta: 3,
        availability_score_delta: -20,
        accessibility_score_delta: 1,
        seo_basic_quality_score_delta: -1,
        response_time_delta_ms: -139
      })
    ).toBe("종합 +3 · 가용성 -20 · 접근성 +1 · SEO/품질 -1 · 응답 -139ms");
  });

  it("returns null when nothing changed", () => {
    expect(buildFactDeltaText(noChange)).toBeNull();
    expect(
      buildFactDeltaText({
        overall_score_delta: null,
        availability_score_delta: null,
        performance_score_delta: null,
        web_performance_score_delta: null,
        accessibility_score_delta: null,
        seo_basic_quality_score_delta: null,
        response_time_delta_ms: null
      })
    ).toBeNull();
  });
});

describe("reportChangeReferenceLabel", () => {
  it("matches the evidence id the API gives the stored judgment", () => {
    expect(REGRESSION_JUDGMENT_EVIDENCE_ID).toBe("regression-judgment");
  });

  it("calls the compared value the usual level for a change that came from the judgment", () => {
    expect(reportChangeReferenceLabel(["regression-judgment"])).toBe("평소");
    expect(reportChangeReferenceLabel(["score-result", "regression-judgment"])).toBe("평소");
  });

  it("keeps calling it the previous value for reports written before the rule", () => {
    expect(reportChangeReferenceLabel(["run-comparison"])).toBe("이전");
    expect(reportChangeReferenceLabel([])).toBe("이전");
  });
});
