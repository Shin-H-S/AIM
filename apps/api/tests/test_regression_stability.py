"""회귀 안정성 점수 — 평소 대비 판정(ADR 0003)을 점수 계산에 연결한 부분.

판정 규칙 자체는 test_regression_judgments.py, 이력 조회는 test_regression_history.py가 다룬다.
"""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from aim_api.models.check_run import CheckRun, CheckRunStatus
from aim_api.models.project import Project
from aim_api.models.scanner_result import (
    AvailabilityResult,
    LighthouseResult,
    ScoreResult,
)
from aim_api.models.user import User
from aim_api.services import scanner_results, score_results
from aim_api.services.regression_judgments import CategoryJudgment, RegressionStatus
from aim_api.services.score_results import (
    CalculatedScore,
    calculate_score,
    regression_stability_score_with_reasons,
)
from sqlalchemy.orm import Session

REGRESSED = RegressionStatus.REGRESSED
WITHIN = RegressionStatus.WITHIN_USUAL_RANGE
IMPROVED = RegressionStatus.IMPROVED

BASE_TIME = datetime(2026, 12, 1, tzinfo=UTC)


def judgment(
    key: str,
    status: RegressionStatus,
    *,
    current: int,
    baseline: int,
    tolerance: float = 0.0,
) -> CategoryJudgment:
    return CategoryJudgment(
        key=key,
        status=status,
        current=current,
        baseline=baseline,
        delta=current - baseline,
        tolerance=tolerance,
        history_count=28,
    )


def test_first_run_is_excluded_from_scoring() -> None:
    assert regression_stability_score_with_reasons(judgments=[], has_history=False) == (
        None,
        [{"code": "no_previous_run"}],
    )


def test_history_without_a_judged_category_is_excluded() -> None:
    assert regression_stability_score_with_reasons(judgments=[], has_history=True) == (
        None,
        [{"code": "no_comparable_categories"}],
    )


def test_usual_range_and_improvements_score_full_marks() -> None:
    judgments = [
        judgment("availability", WITHIN, current=100, baseline=100),
        # 평소 흔들림 안의 하락은 감점하지 않는다.
        judgment("web_performance", WITHIN, current=90, baseline=93, tolerance=6.0),
        judgment("accessibility", IMPROVED, current=95, baseline=90),
        judgment("seo_basic_quality", WITHIN, current=96, baseline=96),
    ]

    assert regression_stability_score_with_reasons(judgments=judgments, has_history=True) == (
        100,
        [{"code": "no_usual_range_regressions", "compared": 4}],
    )


def test_regressed_category_is_penalized_double_its_drop() -> None:
    judgments = [
        judgment("availability", WITHIN, current=100, baseline=100),
        judgment("web_performance", REGRESSED, current=84, baseline=93, tolerance=6.0),
    ]

    # 평소 93점에서 9점 하락 × 2배 = -18점.
    assert regression_stability_score_with_reasons(judgments=judgments, has_history=True) == (
        82,
        [
            {
                "code": "usual_range_regression",
                "category": "web_performance",
                "drop": 9,
                "baseline": 93,
                "tolerance": 6.0,
                "points": -18,
            }
        ],
    )


def test_drops_of_regressed_categories_add_up() -> None:
    judgments = [
        judgment("web_performance", REGRESSED, current=84, baseline=93, tolerance=6.0),
        judgment("accessibility", REGRESSED, current=95, baseline=100),
        judgment("seo_basic_quality", WITHIN, current=90, baseline=95, tolerance=8.0),
    ]

    score, reasons = regression_stability_score_with_reasons(judgments=judgments, has_history=True)

    # 웹 성능 9점 + 접근성 5점 하락 → 14점 × 2배 = -28점. 평소 범위인 SEO는 세지 않는다.
    assert score == 72
    assert reasons == [
        {
            "code": "usual_range_regression",
            "category": "web_performance",
            "drop": 9,
            "baseline": 93,
            "tolerance": 6.0,
            "points": -18,
        },
        {
            "code": "usual_range_regression",
            "category": "accessibility",
            "drop": 5,
            "baseline": 100,
            "tolerance": 0.0,
            "points": -10,
        },
    ]


def test_penalty_is_floored_at_zero() -> None:
    judgments = [
        judgment("functional_stability", REGRESSED, current=0, baseline=100, tolerance=30.0),
    ]

    score, reasons = regression_stability_score_with_reasons(judgments=judgments, has_history=True)

    assert score == 0
    assert reasons[0]["points"] == -100


def build_project() -> Project:
    return Project(
        id=uuid4(),
        owner_id=uuid4(),
        name="AIM Website",
        service_url="https://example.com",
        environment="production",
        scoring_preset="service",
        response_time_threshold_ms=1_000,
        quality_score_threshold=80,
    )


def build_availability(project: Project) -> AvailabilityResult:
    return AvailabilityResult(
        check_run_id=uuid4(),
        service_url=project.service_url,
        final_url=project.service_url,
        is_available=True,
        status_code=200,
        response_time_ms=200,
        redirect_count=0,
        uses_https=True,
        timed_out=False,
    )


def build_lighthouse(
    project: Project,
    *,
    is_successful: bool = True,
    performance_score: int | None = 93,
) -> LighthouseResult:
    return LighthouseResult(
        check_run_id=uuid4(),
        service_url=project.service_url,
        is_successful=is_successful,
        performance_score=performance_score if is_successful else None,
        accessibility_score=100 if is_successful else None,
        seo_score=96 if is_successful else None,
        best_practices_score=96 if is_successful else None,
    )


def category_breakdown(calculated: CalculatedScore, key: str) -> dict[str, Any]:
    return next(
        category for category in calculated.score_breakdown["categories"] if category["key"] == key
    )


def test_breakdown_stores_the_judgment_that_produced_the_score() -> None:
    project = build_project()

    calculated = calculate_score(
        project=project,
        availability_result=build_availability(project),
        ssl_result=None,
        lighthouse_result=build_lighthouse(project, performance_score=84),
        category_history={
            "availability": [100] * 28,
            "web_performance": [93] * 28,
        },
    )

    assert calculated.scoring_version == "2026-12-04.usual-range-v1"
    assert calculated.score_breakdown["version"] == 2
    assert calculated.score_breakdown["regression"] == {
        "rule": "usual-range-v1",
        "categories": [
            {
                "key": "availability",
                "status": "within_usual_range",
                "current": 100,
                "baseline": 100,
                "delta": 0,
                "tolerance": 0.0,
                "history_count": 28,
            },
            {
                "key": "web_performance",
                "status": "regressed",
                "current": 84,
                "baseline": 93,
                "delta": -9,
                "tolerance": 0.0,
                "history_count": 28,
            },
        ],
    }
    assert calculated.regression_stability_score == 82
    assert category_breakdown(calculated, "regression_stability")["reasons"] == [
        {
            "code": "usual_range_regression",
            "category": "web_performance",
            "drop": 9,
            "baseline": 93,
            "tolerance": 0.0,
            "points": -18,
        }
    ]


def test_first_run_breakdown_has_an_empty_judgment() -> None:
    project = build_project()

    calculated = calculate_score(
        project=project,
        availability_result=build_availability(project),
        ssl_result=None,
        lighthouse_result=build_lighthouse(project),
    )

    assert calculated.score_breakdown["version"] == 2
    assert calculated.score_breakdown["regression"] == {"rule": "usual-range-v1", "categories": []}
    assert calculated.regression_stability_score is None
    assert category_breakdown(calculated, "regression_stability")["reasons"] == [
        {"code": "no_previous_run"}
    ]


def test_failed_lighthouse_scores_are_not_judged() -> None:
    project = build_project()

    calculated = calculate_score(
        project=project,
        availability_result=build_availability(project),
        ssl_result=None,
        lighthouse_result=build_lighthouse(project, is_successful=False),
        category_history={
            "availability": [100] * 5,
            "web_performance": [93] * 5,
            "accessibility": [100] * 5,
            "seo_basic_quality": [96] * 5,
        },
    )

    # 측정 실패로 0점 처리된 값은 측정값이 아니다 — 회귀로 세지 않는다(게이트가 따로 잡는다).
    assert calculated.web_performance_score == 0
    assert calculated.deployment_risk == "RISK"
    assert [
        category["key"] for category in calculated.score_breakdown["regression"]["categories"]
    ] == ["availability"]
    assert calculated.regression_stability_score == 100


def test_history_only_for_categories_missing_this_time_is_not_comparable() -> None:
    project = build_project()

    calculated = calculate_score(
        project=project,
        availability_result=build_availability(project),
        ssl_result=None,
        lighthouse_result=None,
        category_history={"web_performance": [93, 93]},
    )

    assert calculated.score_breakdown["regression"]["categories"] == []
    assert calculated.regression_stability_score is None
    assert category_breakdown(calculated, "regression_stability")["reasons"] == [
        {"code": "no_comparable_categories"}
    ]


def create_project(session: Session) -> Project:
    user = User(email=f"{uuid4()}@example.com", password_hash="hashed-password")
    session.add(user)
    session.flush()
    project = Project(
        owner_id=user.id,
        name="AIM Website",
        service_url="https://example.com",
        verified_at=datetime.now(UTC),
        environment="production",
        response_time_threshold_ms=1_000,
        quality_score_threshold=80,
    )
    session.add(project)
    session.commit()
    session.refresh(project)
    return project


def create_check_run(session: Session, *, project: Project, hour: int) -> CheckRun:
    check_run = CheckRun(
        project_id=project.id,
        requested_by_id=project.owner_id,
        status=CheckRunStatus.COMPLETED.value,
        trigger_source="manual",
        created_at=BASE_TIME + timedelta(hours=hour),
    )
    session.add(check_run)
    session.commit()
    session.refresh(check_run)
    return check_run


def record_availability(
    session: Session,
    *,
    project: Project,
    check_run: CheckRun,
    response_time_ms: int,
) -> AvailabilityResult:
    return scanner_results.record_availability_result(
        session,
        check_run_id=check_run.id,
        service_url=project.service_url,
        final_url=project.service_url,
        is_available=True,
        status_code=200,
        response_time_ms=response_time_ms,
        redirect_count=0,
        uses_https=True,
        timed_out=False,
        failure_reason=None,
    )


def record_lighthouse(
    session: Session,
    *,
    project: Project,
    check_run: CheckRun,
    performance_score: int | None,
) -> LighthouseResult:
    """`performance_score`가 None이면 Lighthouse 실행 자체가 실패한 검사를 만든다."""
    is_successful = performance_score is not None
    return scanner_results.record_lighthouse_result(
        session,
        check_run_id=check_run.id,
        service_url=project.service_url,
        is_successful=is_successful,
        performance_score=performance_score,
        accessibility_score=100 if is_successful else None,
        seo_score=96 if is_successful else None,
        best_practices_score=96 if is_successful else None,
        largest_contentful_paint_ms=None,
        cumulative_layout_shift=None,
        total_blocking_time_ms=None,
        raw_json_artifact_id=None,
        failure_reason=None if is_successful else "Lighthouse CLI failed.",
    )


def record_run_with_score(
    session: Session,
    *,
    project: Project,
    hour: int,
    response_time_ms: int = 200,
) -> ScoreResult:
    """가용성만 수집한 검사. 응답 200ms → 가용성 100, 1500ms(임계 1000ms 초과) → 80."""
    check_run = create_check_run(session, project=project, hour=hour)
    return score_results.record_score_result(
        session,
        check_run_id=check_run.id,
        project=project,
        availability_result=record_availability(
            session,
            project=project,
            check_run=check_run,
            response_time_ms=response_time_ms,
        ),
        ssl_result=None,
        lighthouse_result=None,
    )


def record_lighthouse_run_with_score(
    session: Session,
    *,
    project: Project,
    hour: int,
    performance_score: int | None,
) -> ScoreResult:
    check_run = create_check_run(session, project=project, hour=hour)
    return score_results.record_score_result(
        session,
        check_run_id=check_run.id,
        project=project,
        availability_result=record_availability(
            session,
            project=project,
            check_run=check_run,
            response_time_ms=200,
        ),
        ssl_result=None,
        lighthouse_result=record_lighthouse(
            session,
            project=project,
            check_run=check_run,
            performance_score=performance_score,
        ),
    )


def judged_categories(result: ScoreResult) -> dict[str, dict[str, Any]]:
    assert result.score_breakdown is not None
    return {
        category["key"]: category for category in result.score_breakdown["regression"]["categories"]
    }


def regression_reasons(result: ScoreResult) -> list[dict[str, Any]]:
    assert result.score_breakdown is not None
    regression_stability = next(
        category
        for category in result.score_breakdown["categories"]
        if category["key"] == "regression_stability"
    )
    reasons: list[dict[str, Any]] = regression_stability["reasons"]
    return reasons


def test_first_run_is_excluded(session: Session) -> None:
    project = create_project(session)

    first = record_run_with_score(session, project=project, hour=0)

    assert first.regression_stability_score is None
    assert first.evaluated_weight == 25
    assert first.scoring_version == "2026-12-04.usual-range-v1"
    assert judged_categories(first) == {}
    assert regression_reasons(first) == [{"code": "no_previous_run"}]


def test_second_run_is_judged_against_the_first(session: Session) -> None:
    project = create_project(session)
    record_run_with_score(session, project=project, hour=0)

    # 두 번째 검사는 응답 시간 임계값 초과로 가용성이 100 → 80으로 하락한다.
    second = record_run_with_score(session, project=project, hour=1, response_time_ms=1_500)

    assert second.availability_score == 80
    # 이력이 한 번뿐이라 평소 흔들림이 0이다 — 가용성 20점 하락 × 2배 = 60점.
    assert second.regression_stability_score == 60
    # 회귀 안정성(10%)이 이제 평가에 포함된다.
    assert second.evaluated_weight == 35
    assert regression_reasons(second) == [
        {
            "code": "usual_range_regression",
            "category": "availability",
            "drop": 20,
            "baseline": 100,
            "tolerance": 0.0,
            "points": -40,
        }
    ]


def test_sustained_drop_keeps_being_penalized_for_four_runs(session: Session) -> None:
    project = create_project(session)
    for hour in range(7):
        record_run_with_score(session, project=project, hour=hour)

    scores = [
        record_run_with_score(
            session,
            project=project,
            hour=hour,
            response_time_ms=1_500,
        ).regression_stability_score
        for hour in range(7, 12)
    ]

    # 직전 대비 규칙은 떨어진 첫 검사만 감점했다. 평소 수준(최근 7회 중앙값)은 떨어진 값이
    # 과반이 될 때까지 100에 머무르므로 네 번 연속 감점하고, 다섯 번째부터 80이 새 평소가 된다.
    assert scores == [60, 60, 60, 60, 100]


def test_drop_within_usual_range_is_not_penalized(session: Session) -> None:
    project = create_project(session)
    for hour, response_time_ms in enumerate([200, 1_500, 200, 1_500, 200, 1_500, 200]):
        record_run_with_score(
            session,
            project=project,
            hour=hour,
            response_time_ms=response_time_ms,
        )

    # 가용성이 평소에도 100과 80을 오가는 프로젝트 — 80은 평소 범위다.
    result = record_run_with_score(session, project=project, hour=7, response_time_ms=1_500)

    assert result.availability_score == 80
    assert result.regression_stability_score == 100
    assert regression_reasons(result) == [{"code": "no_usual_range_regressions", "compared": 1}]
    assert judged_categories(result)["availability"]["status"] == "within_usual_range"


def test_failed_lighthouse_is_neither_judged_nor_remembered(session: Session) -> None:
    project = create_project(session)
    for hour in range(3):
        record_lighthouse_run_with_score(session, project=project, hour=hour, performance_score=93)

    failed = record_lighthouse_run_with_score(
        session,
        project=project,
        hour=3,
        performance_score=None,
    )

    # 0점 처리된 Lighthouse 카테고리는 판정하지 않는다 — 회귀 감점도 없다.
    assert failed.web_performance_score == 0
    assert list(judged_categories(failed)) == ["availability"]
    assert failed.regression_stability_score == 100

    recovered = record_lighthouse_run_with_score(
        session,
        project=project,
        hour=4,
        performance_score=93,
    )

    # 실패한 검사의 0점은 이력에도 남지 않는다 — 복구 검사가 "개선"으로 보이지 않는다.
    web_performance = judged_categories(recovered)["web_performance"]
    assert web_performance["history_count"] == 3
    assert web_performance["baseline"] == 93
    assert web_performance["status"] == "within_usual_range"
    assert recovered.regression_stability_score == 100


def test_rescoring_a_run_does_not_use_itself_as_history(session: Session) -> None:
    project = create_project(session)
    for hour in range(3):
        record_run_with_score(session, project=project, hour=hour)
    check_run = create_check_run(session, project=project, hour=3)
    availability_result = record_availability(
        session,
        project=project,
        check_run=check_run,
        response_time_ms=1_500,
    )

    def score() -> ScoreResult:
        return score_results.record_score_result(
            session,
            check_run_id=check_run.id,
            project=project,
            availability_result=availability_result,
            ssl_result=None,
            lighthouse_result=None,
        )

    first_pass = score()
    first_regression = dict(first_pass.score_breakdown or {})["regression"]
    second_pass = score()

    assert judged_categories(first_pass)["availability"]["history_count"] == 3
    assert dict(second_pass.score_breakdown or {})["regression"] == first_regression
    assert second_pass.regression_stability_score == 60


def test_rescoring_replaces_the_stored_judgment(session: Session) -> None:
    project = create_project(session)
    for hour in range(3):
        record_run_with_score(session, project=project, hour=hour)
    check_run = create_check_run(session, project=project, hour=3)
    availability_result = record_availability(
        session,
        project=project,
        check_run=check_run,
        response_time_ms=1_500,
    )

    def score() -> ScoreResult:
        return score_results.record_score_result(
            session,
            check_run_id=check_run.id,
            project=project,
            availability_result=availability_result,
            ssl_result=None,
            lighthouse_result=None,
        )

    first_pass = score()
    # 두 번의 채점은 같은 ORM 객체를 돌려준다 — 첫 판정은 다시 채점하기 전에 꺼내 둔다.
    first_status = judged_categories(first_pass)["availability"]["status"]
    first_stability = first_pass.regression_stability_score

    # 같은 검사의 입력이 바뀐 뒤 다시 채점한다. 운영에서는 연결된 시나리오가 끝날 때마다
    # 일어나는 일이다 — 처음 판정이 남지 않고 마지막 채점의 판정으로 바뀌어야 한다.
    availability_result.response_time_ms = 200
    session.commit()
    second_pass = score()

    assert (first_status, first_stability) == ("regressed", 60)
    availability = judged_categories(second_pass)["availability"]
    assert availability["status"] == "within_usual_range"
    assert availability["current"] == 100
    assert availability["history_count"] == 3
    assert second_pass.regression_stability_score == 100
    assert regression_reasons(second_pass) == [
        {"code": "no_usual_range_regressions", "compared": 1}
    ]
