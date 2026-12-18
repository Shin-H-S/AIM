"use client";

import { useEffect, useState } from "react";
import {
  AIReportSummaryCard,
  AvailabilityCard,
  DeltaStripCard,
  LighthouseCard,
  ScoreCard
} from "@/app/projects/[projectId]/check-runs/[checkRunId]/ResultPageClient";
import type {
  AIReportDetail,
  AIReportDetailResult,
  AIReportSummary,
  AvailabilityResult,
  BaselineComparisonResult,
  LighthouseResult,
  LighthouseTopAudit,
  RegressionJudgmentCategory,
  RunComparison,
  ScoreBreakdown,
  ScoreBreakdownReason,
  ScoreResult
} from "@/lib/api";
import { MiniDonut, ScoreTrendPanel, type ScoreTrendSeries } from "@/components/charts";

const DEMO_TIMESTAMP = "2026-07-07T10:00:00Z";

const topAudits: LighthouseTopAudit[] = [
  {
    id: "render-blocking-resources",
    category: "performance",
    title: "렌더링 차단 리소스 제거하기",
    display_value: "잠재적 절감치: 1,860ms",
    score: 0.4,
    savings_ms: 1860,
    savings_bytes: 120000
  },
  {
    id: "uses-optimized-images",
    category: "performance",
    title: "이미지를 효율적으로 인코딩하기",
    display_value: null,
    score: 0.5,
    savings_ms: 900,
    savings_bytes: 250000
  }
];

const scoreResult: ScoreResult = {
  availability_score: 100,
  functional_stability_score: null,
  web_performance_score: 0,
  accessibility_score: 0,
  seo_basic_quality_score: 0,
  regression_stability_score: null,
  overall_score: 42,
  evaluated_weight: 60,
  grade: "F",
  deployment_risk: "RISK",
  gate_reason: "Lighthouse CLI failed.",
  score_breakdown: {
    version: 1,
    categories: [
      {
        key: "availability",
        weight: 25,
        score: 100,
        reasons: [{ code: "all_checks_passed" }]
      },
      {
        key: "functional_stability",
        weight: 30,
        score: null,
        reasons: [{ code: "no_scenario_runs" }]
      },
      {
        key: "web_performance",
        weight: 20,
        score: 0,
        reasons: [{ code: "lighthouse_failed" }]
      },
      {
        key: "accessibility",
        weight: 10,
        score: 0,
        reasons: [{ code: "lighthouse_failed" }]
      },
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
    overall: { score: 42, evaluated_weight: 60, grade_before_gate: "F" }
  },
  scoring_version: "2026-06-28.scenario-v1",
  created_at: DEMO_TIMESTAMP,
  updated_at: DEMO_TIMESTAMP
};

// 평소 대비 판정(breakdown version 2)이 있는 검사. 판정 줄의 세 모습을 보려고 판정과
// 회귀 안정성 사유만 바꿔 쓴다.
const JUDGED_CATEGORY_KEYS = [
  "availability",
  "functional_stability",
  "web_performance",
  "accessibility",
  "seo_basic_quality"
];

function withinUsualRange(key: string, score: number): RegressionJudgmentCategory {
  return {
    key,
    status: "within_usual_range",
    current: score,
    baseline: score,
    delta: 0,
    tolerance: 0,
    history_count: 28
  };
}

function judgedScoreResult({
  judgments,
  regressionReasons,
  regressionStabilityScore,
  webPerformanceScore
}: {
  judgments: RegressionJudgmentCategory[];
  regressionReasons: ScoreBreakdownReason[];
  regressionStabilityScore: number | null;
  webPerformanceScore: number;
}): ScoreResult {
  const breakdown: ScoreBreakdown = {
    version: 2,
    categories: [
      { key: "availability", weight: 25, score: 100, reasons: [{ code: "all_checks_passed" }] },
      {
        key: "functional_stability",
        weight: 30,
        score: 100,
        reasons: [{ code: "scenario_runs_scored", failed: 0, with_failed_steps: 0, clean: 2 }]
      },
      {
        key: "web_performance",
        weight: 20,
        score: webPerformanceScore,
        reasons: [{ code: "lighthouse_score" }]
      },
      { key: "accessibility", weight: 10, score: 100, reasons: [{ code: "lighthouse_score" }] },
      {
        key: "seo_basic_quality",
        weight: 5,
        score: 96,
        reasons: [{ code: "average_of_seo_and_best_practices", seo: 100, best_practices: 92 }]
      },
      {
        key: "regression_stability",
        weight: 10,
        score: regressionStabilityScore,
        reasons: regressionReasons
      }
    ],
    gate: null,
    overall: { score: 95, evaluated_weight: 100, grade_before_gate: "A" },
    regression: { rule: "usual-range-v1", categories: judgments }
  };

  return {
    availability_score: 100,
    functional_stability_score: 100,
    web_performance_score: webPerformanceScore,
    accessibility_score: 100,
    seo_basic_quality_score: 96,
    regression_stability_score: regressionStabilityScore,
    overall_score: 95,
    evaluated_weight: regressionStabilityScore === null ? 90 : 100,
    grade: "A",
    deployment_risk: "STABLE",
    gate_reason: null,
    score_breakdown: breakdown,
    scoring_version: "2026-12-04.usual-range-v1",
    created_at: DEMO_TIMESTAMP,
    updated_at: DEMO_TIMESTAMP
  };
}

const usualScores: Record<string, number> = {
  availability: 100,
  functional_stability: 100,
  web_performance: 93,
  accessibility: 100,
  seo_basic_quality: 96
};

const allWithinUsualRange = JUDGED_CATEGORY_KEYS.map((key) =>
  withinUsualRange(key, usualScores[key])
);

const regressedScoreResult = judgedScoreResult({
  judgments: allWithinUsualRange.map((judgment) =>
    judgment.key === "web_performance"
      ? { ...judgment, status: "regressed", current: 84, baseline: 93, delta: -9, tolerance: 6 }
      : judgment
  ),
  regressionReasons: [
    {
      code: "usual_range_regression",
      category: "web_performance",
      drop: 9,
      baseline: 93,
      tolerance: 6,
      points: -18
    }
  ],
  regressionStabilityScore: 82,
  webPerformanceScore: 84
});

// 웹 성능이 평소 범위 아래로 나와 다시 잰 검사 — 점수는 첫 측정 값이다.
const remeasureConfirmedScoreResult = judgedScoreResult({
  judgments: allWithinUsualRange.map((judgment) =>
    judgment.key === "web_performance"
      ? {
          ...judgment,
          status: "regressed",
          current: 84,
          baseline: 93,
          delta: -9,
          tolerance: 6,
          confirmation: { outcome: "confirmed", remeasured: [86] }
        }
      : judgment
  ),
  regressionReasons: [
    {
      code: "usual_range_regression",
      category: "web_performance",
      drop: 9,
      baseline: 93,
      tolerance: 6,
      points: -18
    }
  ],
  regressionStabilityScore: 82,
  webPerformanceScore: 84
});

const remeasureCancelledScoreResult = judgedScoreResult({
  judgments: allWithinUsualRange.map((judgment) =>
    judgment.key === "web_performance"
      ? {
          ...judgment,
          current: 87,
          baseline: 93,
          delta: -6,
          tolerance: 4.88,
          confirmation: { outcome: "not_confirmed", remeasured: [92, 89] }
        }
      : judgment
  ),
  regressionReasons: [{ code: "no_usual_range_regressions", compared: 5 }],
  regressionStabilityScore: 100,
  webPerformanceScore: 87
});

const improvedScoreResult = judgedScoreResult({
  judgments: allWithinUsualRange.map((judgment) =>
    judgment.key === "web_performance"
      ? { ...judgment, status: "improved", current: 93, baseline: 80, delta: 13, tolerance: 5.6 }
      : judgment
  ),
  regressionReasons: [{ code: "no_usual_range_regressions", compared: 5 }],
  regressionStabilityScore: 100,
  webPerformanceScore: 93
});

const withinUsualRangeScoreResult = judgedScoreResult({
  judgments: allWithinUsualRange.map((judgment) =>
    judgment.key === "web_performance"
      ? { ...judgment, current: 89, baseline: 93, delta: -4, tolerance: 6 }
      : judgment
  ),
  regressionReasons: [{ code: "no_usual_range_regressions", compared: 5 }],
  regressionStabilityScore: 100,
  webPerformanceScore: 89
});

const firstRunScoreResult = judgedScoreResult({
  judgments: [],
  regressionReasons: [{ code: "no_previous_run" }],
  regressionStabilityScore: null,
  webPerformanceScore: 93
});

function previousRunComparison(overrides: Partial<RunComparison> = {}): RunComparison {
  return {
    comparison_type: "previous_run",
    baseline_check_run_id: "demo-previous-run",
    overall_score_delta: 0,
    availability_score_delta: 0,
    performance_score_delta: 0,
    web_performance_score_delta: 0,
    accessibility_score_delta: 0,
    seo_basic_quality_score_delta: 0,
    response_time_delta_ms: 0,
    deployment_risk_changed: false,
    summary: "",
    created_at: DEMO_TIMESTAMP,
    updated_at: DEMO_TIMESTAMP,
    ...overrides
  };
}

const pinnedBaselineComparison: BaselineComparisonResult = {
  state: "success",
  comparison: {
    comparison_type: "pinned_baseline",
    check_run_id: "demo-check-run",
    baseline_check_run_id: "demo-baseline-run",
    baseline_deployment_risk: "WARNING",
    current_deployment_risk: "STABLE",
    deployment_risk_changed: true,
    overall_score_delta: -1,
    availability_score_delta: 0,
    performance_score_delta: -4,
    web_performance_score_delta: -4,
    accessibility_score_delta: 0,
    seo_basic_quality_score_delta: 0,
    response_time_delta_ms: null,
    summary: ""
  }
};

// 변화 카드의 상태별 예시. 색은 "평소 대비" 줄에만 나와야 한다.
const deltaStripExamples: {
  title: string;
  scoreResult: ScoreResult;
  comparison: RunComparison | null;
  baselineCheckRunId: string | null;
}[] = [
  {
    title: "회귀 판정 — 평소 흔들림을 벗어난 하락",
    scoreResult: regressedScoreResult,
    comparison: previousRunComparison({
      overall_score_delta: -2,
      performance_score_delta: -5,
      web_performance_score_delta: -5,
      response_time_delta_ms: 12
    }),
    baselineCheckRunId: "demo-baseline-run"
  },
  {
    title: "재측정으로 회귀 확정 — 다시 재도 평소 아래",
    scoreResult: remeasureConfirmedScoreResult,
    comparison: previousRunComparison({
      overall_score_delta: -2,
      performance_score_delta: -9,
      web_performance_score_delta: -9
    }),
    baselineCheckRunId: null
  },
  {
    title: "재측정으로 취소 — 첫 측정만 낮았다",
    scoreResult: remeasureCancelledScoreResult,
    comparison: previousRunComparison({
      overall_score_delta: -1,
      performance_score_delta: -6,
      web_performance_score_delta: -6
    }),
    baselineCheckRunId: null
  },
  {
    title: "전부 평소 범위 — 무배포 정기 검사의 흔한 모습",
    scoreResult: withinUsualRangeScoreResult,
    comparison: previousRunComparison({
      overall_score_delta: -1,
      performance_score_delta: -4,
      web_performance_score_delta: -4,
      response_time_delta_ms: -8
    }),
    baselineCheckRunId: null
  },
  {
    title: "개선 판정 + 위험 단계 변화",
    scoreResult: improvedScoreResult,
    comparison: previousRunComparison({
      overall_score_delta: 3,
      performance_score_delta: 13,
      web_performance_score_delta: 13,
      deployment_risk_changed: true
    }),
    baselineCheckRunId: null
  },
  {
    title: "첫 검사 — 비교할 이력 없음",
    scoreResult: firstRunScoreResult,
    comparison: null,
    baselineCheckRunId: null
  },
  {
    title: "과거 검사(판정 없음) — 평소 대비 줄 없이 사실만",
    scoreResult,
    comparison: previousRunComparison({
      overall_score_delta: -52,
      performance_score_delta: -90,
      web_performance_score_delta: -90,
      accessibility_score_delta: -100,
      seo_basic_quality_score_delta: -96,
      response_time_delta_ms: 365,
      deployment_risk_changed: true
    }),
    baselineCheckRunId: null
  }
];

const availabilityResult: AvailabilityResult = {
  service_url: "https://example.com/",
  final_url: "https://example.com/",
  is_available: true,
  status_code: 200,
  response_time_ms: 1365,
  redirect_count: 1,
  uses_https: true,
  timed_out: false,
  failure_reason: null,
  created_at: DEMO_TIMESTAMP,
  updated_at: DEMO_TIMESTAMP
};

const lighthouseResult: LighthouseResult = {
  service_url: "https://example.com/",
  is_successful: true,
  performance_score: 45,
  accessibility_score: 90,
  seo_score: 88,
  best_practices_score: 92,
  largest_contentful_paint_ms: 4200,
  cumulative_layout_shift: 0.2,
  total_blocking_time_ms: 600,
  top_audits: topAudits,
  raw_json_artifact_id: null,
  failure_reason: null,
  created_at: DEMO_TIMESTAMP,
  updated_at: DEMO_TIMESTAMP
};

const aiReportSummary: AIReportSummary = {
  id: "demo-report",
  check_run_id: "demo-check-run",
  summary:
    "이 검사는 위험 등급 F(42/100)입니다. Lighthouse 검사 실패가 점수 하락의 가장 큰 원인이며, 성능 개선 기회 2건과 응답 시간 회귀가 함께 확인되었습니다.",
  overall_score: 42,
  grade: "F",
  deployment_risk: "RISK",
  gate_reason: "Lighthouse CLI failed.",
  generated_at: DEMO_TIMESTAMP,
  created_at: DEMO_TIMESTAMP,
  updated_at: DEMO_TIMESTAMP
};

const aiReportDetail: AIReportDetail = {
  ...aiReportSummary,
  schema_version: "2026-06-30.ai-diagnosis-report.v1",
  input_schema_version: "2026-06-29.ai-diagnosis-input.v1",
  report_json: {
    schema_version: "2026-06-30.ai-diagnosis-report.v1",
    input_schema_version: "2026-06-29.ai-diagnosis-input.v1",
    project_id: "demo-project",
    check_run_id: "demo-check-run",
    generated_at: DEMO_TIMESTAMP,
    summary: aiReportSummary.summary,
    score: {
      overall_score: 42,
      grade: "F",
      deployment_risk: "RISK",
      gate_reason: "Lighthouse CLI failed.",
      evidence_ids: ["score-result"]
    },
    top_issues: [
      {
        id: "lighthouse-improvement-opportunities",
        priority: 1,
        title: "Lighthouse 개선 기회: 렌더링 차단 리소스 제거하기, 이미지를 효율적으로 인코딩하기",
        statement_type: "confirmed_observation",
        severity: "warning",
        category: "web_quality",
        summary:
          "Lighthouse 개선 기회: 렌더링 차단 리소스 제거하기, 이미지를 효율적으로 인코딩하기.",
        evidence_ids: [
          "lighthouse-result",
          "lighthouse-audit-render-blocking-resources",
          "lighthouse-audit-uses-optimized-images"
        ],
        expected_user_impact:
          "메인 페이지 로딩이 느려 방문자가 콘텐츠를 보기까지 오래 기다립니다. 특히 모바일 환경에서 이탈 가능성이 높습니다.",
        recommended_next_action:
          "render-blocking-resources 항목부터 처리하세요. 차단 스크립트에 defer를 적용하면 약 1.9초 단축이 예상되고, 이미지 인코딩을 최적화하면 0.9초를 더 줄일 수 있습니다.",
        unknown_reason: null
      },
      {
        id: "availability-response-time-threshold",
        priority: 2,
        title: "응답 시간이 프로젝트에 설정한 임계값을 초과했습니다",
        statement_type: "confirmed_observation",
        severity: "warning",
        category: "availability",
        summary: "응답 시간이 프로젝트에 설정한 임계값을 초과했습니다.",
        evidence_ids: ["availability-result"],
        expected_user_impact: "첫 응답이 느려 페이지 진입 체감 속도가 떨어집니다.",
        recommended_next_action:
          "서버 처리 시간(TTFB)과 DB 쿼리를 먼저 점검하고, CDN·응답 캐시 적용을 검토하세요.",
        unknown_reason: null
      },
      {
        id: "usual-range-regression",
        priority: 3,
        title: "웹 성능 점수가 평소 수준보다 낮습니다",
        statement_type: "confirmed_observation",
        severity: "warning",
        category: "regression",
        summary: "웹 성능 점수가 평소 수준(93점)보다 9점 낮습니다 — 평소 흔들림(±6점) 밖입니다.",
        evidence_ids: ["regression-judgment"],
        expected_user_impact: "최신 검사가 평소 수준보다 나빠져 검토가 필요합니다.",
        recommended_next_action: "이번 검사를 평소 수준과 비교해 회귀를 수용할지 판단하세요.",
        unknown_reason: null
      }
    ],
    improved_areas: [],
    regressed_areas: [
      // 평소 대비 판정에서 나온 변화 — 견준 값은 "평소"(최근 7회 중앙값)다.
      {
        id: "web_performance_score-regressed",
        category: "regression",
        summary: "웹 성능 점수가 평소 수준(93점)보다 9점 낮습니다 — 평소 흔들림(±6점) 밖입니다.",
        evidence_ids: ["regression-judgment"],
        metric_name: "web_performance_score",
        previous_value: 93,
        current_value: 84,
        delta: -9
      },
      // 이 규칙 이전에 쓰인 리포트의 변화 — 견준 값은 "이전"(직전 검사)이다.
      {
        id: "response_time_ms-regressed",
        category: "regression",
        summary: "응답 시간이 기준 대비 365ms 느려졌습니다.",
        evidence_ids: ["run-comparison"],
        metric_name: "response_time_ms",
        previous_value: 1000,
        current_value: 1365,
        delta: 365
      }
    ],
    generation_warnings: []
  }
};

const aiReportDetailResult: AIReportDetailResult = {
  state: "success",
  report: aiReportDetail
};

const trendSeries: ScoreTrendSeries[] = [
  {
    key: "overall",
    label: "종합",
    points: [
      { label: "6/30 09:00", score: 46 },
      { label: "7/1 09:00", score: 52 },
      { label: "7/2 09:00", score: 61 },
      { label: "7/3 09:00", score: 58 },
      { label: "7/4 09:00", score: 72 },
      { label: "7/5 09:00", score: 84 },
      { label: "7/6 09:00", score: 91 },
      { label: "7/7 09:00", score: 94 }
    ]
  },
  {
    key: "availability",
    label: "가용성",
    points: [
      { label: "6/30 09:00", score: 80 },
      { label: "7/1 09:00", score: 100 },
      { label: "7/2 09:00", score: 100 },
      { label: "7/3 09:00", score: 90 },
      { label: "7/4 09:00", score: 100 },
      { label: "7/5 09:00", score: 100 },
      { label: "7/6 09:00", score: 100 },
      { label: "7/7 09:00", score: 100 }
    ]
  },
  {
    key: "web_performance",
    label: "웹 성능",
    points: [
      { label: "6/30 09:00", score: 12 },
      { label: "7/1 09:00", score: 25 },
      { label: "7/2 09:00", score: 34 },
      { label: "7/3 09:00", score: 30 },
      { label: "7/4 09:00", score: 55 },
      { label: "7/5 09:00", score: 68 },
      { label: "7/6 09:00", score: 82 },
      { label: "7/7 09:00", score: 88 }
    ]
  },
  {
    key: "functional_stability",
    label: "기능 안정성",
    // 점이 2개 미만인 시리즈는 토글에서 숨겨지는 동작 확인용.
    points: [{ label: "7/7 09:00", score: 100 }]
  }
];

// 배포 전 UI 검수용 갤러리: 결과 페이지의 실제 컴포넌트를 예시 데이터로 렌더링한다.
// 타임스탬프 포맷이 서버/브라우저 ICU 버전에 따라 달라 hydration mismatch가 나므로
// 마운트 후에만 렌더링한다(클라이언트 전용 dev 페이지).
export function ResultPreviewGallery() {
  const [isMounted, setIsMounted] = useState(false);

  useEffect(() => {
    queueMicrotask(() => setIsMounted(true));
  }, []);

  if (!isMounted) {
    return null;
  }

  return (
    <main>
      <section className="mx-auto flex w-full max-w-6xl flex-col gap-8 px-6 py-12">
        <p className="rounded-2xl border border-dashed border-slate-300 bg-white/60 dark:bg-slate-900/60 p-4 text-sm text-slate-500">
          개발용 미리보기 — 결과 페이지의 실제 컴포넌트를 예시 데이터로 렌더링합니다. 실제
          검사 데이터와 무관합니다.
        </p>

        <section className="rounded-3xl border border-slate-200 bg-white p-6 dark:border-slate-800 dark:bg-slate-900">
          <p className="text-sm font-semibold uppercase tracking-[0.24em] text-cyan-700">
            점수 추이
          </p>
          <h2 className="mt-3 text-2xl font-bold text-slate-900">
            최근 8회 검사 추이
          </h2>
          <div className="mt-5">
            <ScoreTrendPanel series={trendSeries} />
          </div>
          <div className="mt-6 flex flex-wrap items-center gap-4 border-t border-slate-200 pt-5">
            <MiniDonut grade="A" risk="STABLE" score={94} />
            <MiniDonut grade="C" risk="WARNING" score={72} />
            <MiniDonut grade="F" risk="RISK" score={42} />
            <p className="text-sm text-slate-500">대시보드 최신 검사 카드에 쓰는 미니 도넛</p>
          </div>
        </section>

        <ScoreCard result={scoreResult} />

        <section className="flex flex-col gap-3">
          <p className="text-sm font-semibold uppercase tracking-[0.24em] text-cyan-700">
            변화 카드 — 평소 대비 판정
          </p>
          {deltaStripExamples.map((example) => (
            <div className="flex flex-col gap-1.5" key={example.title}>
              <p className="text-xs font-semibold text-slate-500">{example.title}</p>
              <DeltaStripCard
                actionError={null}
                baselineComparisonResult={
                  example.baselineCheckRunId ? pinnedBaselineComparison : null
                }
                checkRun={{
                  id: "demo-check-run",
                  status: "COMPLETED",
                  score_result: example.scoreResult
                }}
                comparison={example.comparison}
                project={{
                  id: "demo-project",
                  baseline_check_run_id: example.baselineCheckRunId
                }}
              />
            </div>
          ))}
        </section>

        <ScoreCard result={regressedScoreResult} />

        <LighthouseCard result={lighthouseResult} />

        <AvailabilityCard responseTimeThresholdMs={1000} result={availabilityResult} />

        <AIReportSummaryCard
          detailResult={aiReportDetailResult}
          isLoadingDetail={false}
          onLoadDetail={() => undefined}
          report={aiReportSummary}
          topAudits={topAudits}
        />
      </section>
    </main>
  );
}
