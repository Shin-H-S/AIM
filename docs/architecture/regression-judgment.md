# 회귀 판정 (평소 대비)

AIM은 회귀를 "직전 검사보다 낮다"가 아니라 **"그 프로젝트의 평소 수준에서, 평소 흔들림보다 크게
벗어났다"**로 판정합니다. 측정값(특히 Lighthouse 성능 점수)은 아무것도 바뀌지 않아도 흔들리기
때문입니다.

이 문서는 지금 동작하는 규칙, 저장 형태, 판정을 읽는 곳, 코드 위치를 적습니다. 왜 이렇게
정했는지 — 실측, 검토한 대안, 상수의 근거, 규칙을 고정하는 예, 한계 — 는
[ADR 0003](../decisions/0003-noise-aware-regression-judgment.md)에 있습니다.

## 한눈에

- **판정 단위**: 카테고리 다섯 개(가용성 · 기능 안정성 · 웹 성능 · 접근성 · SEO/기본 품질)를 각각
  따로 판정합니다. 종합 점수와 응답 시간은 판정하지 않습니다.
- **판정 값**: 회귀(`regressed`) / 평소 범위(`within_usual_range`) / 개선(`improved`).
- **판정 시점**: 점수를 계산할 때 한 번 합니다. 결과는 점수와 함께 저장하고, 읽는 쪽은 저장된
  판정만 읽습니다 — 읽는 곳마다 다시 계산하면 서로 다른 답이 나옵니다.
- **성격**: 결정론적이고 LLM과 무관합니다. 검사 결과만으로 다시 계산해 확인할 수 있습니다.
- **설정**: 사용자가 정하는 값은 없습니다. 허용폭은 프로젝트·카테고리마다 이력에서 배웁니다.
- 규칙 이름은 `usual-range-v1`, 채점 버전은 `2026-12-04.usual-range-v1`입니다.

## 규칙

카테고리마다 다음 순서로 판정합니다.

1. **이력** — 같은 프로젝트에서 이 검사보다 먼저 만들어진 "비교 가능한 검사"(종결 상태이고 점수가
   있는 검사, 트리거 종류 무관)의 그 카테고리 점수 중 **유효한 값만 세어 최신 28개**.
   유효하지 않은 값은 둘입니다: 그 카테고리 점수가 없는 검사, 그리고 Lighthouse 실패로 0점
   처리된 값(측정값이 아니라 측정 실패). 이런 검사는 건너뛰고 더 과거로 거슬러 올라가 28개를
   채웁니다.
2. **판정하지 않는 경우** — 이력이 하나도 없을 때(프로젝트의 첫 검사), 이번 검사에 그 카테고리
   점수가 없을 때, 이번 값이 측정 실패로 0점 처리된 값일 때. 측정 실패는 위험 게이트가 알립니다.
3. **평소 수준 B** — 이력 중 최신 7개(모자라면 있는 만큼)의 중앙값. 개수가 짝수면 가운데 두 값
   중 높은 쪽.
4. **흔들림 S** — 이력(최대 28개)의 중앙값에서 각 값이 떨어진 거리를 크기순으로 놓고, 가장 큰
   것부터 버린 나머지의 평균. 버리는 개수는 이력이 14개 이하면 1개, 15~25개면 2개, 26~28개면
   3개. 남는 값이 없으면 가장 작은 거리 하나만 씁니다(이력이 1개면 S = 0).
5. **허용폭 T** — `min(30, max(4 × S, 바닥값))`. 바닥값은 웹 성능이고 이력이 10개 미만일 때만
   5, 그 외에는 0.
6. **판정** — `B − 현재 > T`이면 회귀(하락폭 = `B − 현재`), `현재 − B > T`이면 개선, 그 외는
   평소 범위.

| 상수 | 값 | 코드의 이름 |
|---|---|---|
| 흔들림을 배우는 창 | 28회 | `HISTORY_WINDOW` |
| 평소 수준을 재는 창 | 7회 | `BASELINE_WINDOW` |
| 허용폭 배수 | 4 | `TOLERANCE_MULTIPLIER` |
| 허용폭 상한 | 30점 | `TOLERANCE_CAP` |
| 웹 성능 바닥값 | 5점 (이력 10개 미만) | `PERFORMANCE_TOLERANCE_FLOOR`, `PERFORMANCE_FLOOR_BELOW_HISTORY_COUNT` |

허용폭과의 비교는 분수로 정확히 합니다. 저장할 때는 소수 둘째 자리까지, 보여 줄 때는 첫째
자리까지만 남기고 그 아래는 **버립니다** — 반올림하면 "5점 하락, 허용 ±5점"처럼 판정과 모순돼
보이는 경우가 생깁니다.

## 점수에 반영

회귀 안정성 점수의 식은 `100 − min(100, 2 × 회귀로 판정된 카테고리의 하락폭 합)`입니다.
회귀 안정성 카테고리의 사유(`score_breakdown.categories[].reasons`)는 다음 넷 중 하나입니다.

| 상황 | 점수 | 사유 코드 |
|---|---|---|
| 이력이 전혀 없음 (첫 검사) | 평가 제외 | `no_previous_run` |
| 이력은 있으나 이번에 판정한 카테고리가 없음 | 평가 제외 | `no_comparable_categories` |
| 회귀로 판정된 카테고리가 없음 | 100 | `no_usual_range_regressions` (`compared` = 판정한 카테고리 수) |
| 회귀로 판정된 카테고리가 있음 | 100 − 감점 | `usual_range_regression`이 카테고리마다 하나 (`category`, `drop`, `baseline`, `tolerance`, `points`) |

`no_regressions`와 `category_regressions`는 이 규칙 이전(직전 1회 비교)에 채점된 검사에만 남아
있는 사유 코드입니다. 화면은 그 검사들을 당시의 문구("직전 검사 대비")로 보여 줍니다.

## 저장 형태

판정은 `score_results.score_breakdown`(자유 JSON)의 `regression` 블록에 저장합니다. 이 블록이
있는 breakdown은 `version`이 2입니다. 스키마 마이그레이션은 없습니다.

```json
"regression": {
  "rule": "usual-range-v1",
  "categories": [
    {"key": "web_performance", "status": "regressed", "current": 84, "baseline": 93,
     "delta": -9, "tolerance": 6.0, "history_count": 28},
    {"key": "accessibility", "status": "within_usual_range", "current": 100, "baseline": 100,
     "delta": 0, "tolerance": 0.0, "history_count": 28}
  ]
}
```

| 필드 | 뜻 |
|---|---|
| `key` | 카테고리 키 |
| `status` | `regressed` / `within_usual_range` / `improved` |
| `current` | 이번 검사의 카테고리 점수 |
| `baseline` | 평소 수준 B |
| `delta` | `current − baseline` (회귀면 음수) |
| `tolerance` | 허용폭 T (소수 둘째 자리까지, 그 아래는 버림) |
| `history_count` | 판정에 쓴 이력 개수 (최대 28) |

- 판정하지 않은 카테고리는 목록에 넣지 않습니다. 첫 검사는 `"categories": []`입니다.
- 이 규칙 이전에 채점된 검사(`version` 1)에는 `regression` 블록이 없습니다. 과거 검사는 다시
  계산하지 않으며, 이력으로는 과거 검사의 카테고리 점수를 그대로 씁니다.
- 한 검사의 점수는 연결된 시나리오 실행이 끝날 때마다 다시 계산되고, 판정도 그때마다 덮어씁니다.
  이력이 "이 검사보다 먼저 만들어진 검사"로 고정돼 있어 다시 채점해도 기준이 바뀌지 않습니다.

## 판정을 읽는 곳

모두 `read_regression_judgments`(백엔드) 또는 `buildUsualRangeRow`(웹)로 저장된 판정을 읽습니다.
판정이 없거나 모양이 다른 breakdown은 "판정 없음"으로 다룹니다.

| 곳 | 동작 | 코드 |
|---|---|---|
| 회귀 안정성 점수 | 회귀로 판정된 카테고리만 감점 | `score_results.regression_stability_score_with_reasons` |
| AI 진단 입력 | 판정한 카테고리가 있으면 근거 항목 `regression-judgment`를 만들고, 회귀가 있으면 경고문 `usual-range-regression` 하나를 만든다 | `ai_diagnosis_inputs` |
| AI 리포트 | 개선/회귀 영역은 판정이 개선/회귀인 카테고리만. 이상 없는 정기 검사의 LLM 서술 생략도 이 경고문 유무를 따른다 | `ai_diagnosis_reports`, `ai_reports.should_skip_llm_narrative` |
| LLM 서술 | 프롬프트가 회귀·개선은 판정(근거 항목 `regression-judgment`와 리포트의 개선/회귀 영역)만이 정한다고 지시한다. 직전 대비 차이는 숫자로 인용할 수 있지만 회귀·개선·원인으로 서술하지 않는다 | `ai_report_narratives.NARRATIVE_SYSTEM_PROMPT` |
| 배포 요약 webhook | `회귀 판정: 없음 (5개 항목 평소 범위)` 또는 `회귀 판정: 웹 성능 -9 (평소 93)` 한 줄. 판정이 없으면 줄을 넣지 않는다 | `deploy_summaries.build_regression_judgment_line` |
| 결과 페이지 | 변화 카드의 "평소 대비" 줄(색은 이 줄에만 쓴다), 점수 카드의 회귀 안정성 사유와 설명 | `apps/web/lib/regressionJudgment.ts`, `apps/web/lib/scoreBreakdown.ts` |

## 판정을 쓰지 않는 것

- **직전 대비 비교**(`run_comparisons`, 검사 상세 응답의 `comparison_result`)와 **기준점 비교**.
  판정이 아니라 사실 기록입니다. 화면에서는 색 없이 숫자만 보여 주고, AI 진단에는 근거
  항목(`run-comparison`)으로만 들어갑니다. 긴 기간의 비교는 계속 기준점이 맡습니다 — 평소 수준은
  하락이 4회 이어지면 새 수준을 따라갑니다.
- **위험 게이트, 인시던트, 경보.** 회귀 판정과 무관하게 지금 규칙대로 동작합니다.
- **조사 에이전트.** 직전 대비 값을 그대로 읽습니다
  ([ADR 0002](../decisions/0002-agent-auto-investigation-gate.md)의 게이트 측정이 그 입력을
  전제로 합니다).
- **응답 시간.** 따로 판정하지 않습니다. 프로젝트 임계값(가용성 감점과 게이트)이 맡습니다.

## 코드 위치

- 규칙 · 이력 조회 · 저장/읽기: `apps/api/src/aim_api/services/regression_judgments.py`
- 점수 반영: `apps/api/src/aim_api/services/score_results.py`
- 테스트
  - `apps/api/tests/test_regression_judgments.py` — 규칙을 고정하는 예와 경계
  - `apps/api/tests/test_regression_calibration.py` — 실제 무배포 구간 490회로 거짓 회귀율과
    감지율을 단언하는 보정 테스트. 상수를 바꾸면 이 테스트가 그 대가를 보여 줍니다
  - `apps/api/tests/test_regression_history.py` — 이력 조회(무효 검사를 건너뛰고 유효 값 28개 채우기)
  - `apps/api/tests/test_regression_stability.py` — 점수 반영과 PostgreSQL 통합(이어지는 하락,
    다시 채점할 때 자기 자신을 이력으로 쓰지 않고 판정을 덮어쓰는 것)
  - `apps/web/lib/regressionJudgment.test.ts` — 화면 줄 구성과 깨진 판정 처리
