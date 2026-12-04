"""회귀 판정이 쓰는 카테고리별 점수 이력 조회 (ADR 0003 판정 규칙 1번)."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from aim_api.models.check_run import CheckRun, CheckRunStatus
from aim_api.models.project import Project
from aim_api.models.scanner_result import LighthouseResult, ScoreResult
from aim_api.models.user import User
from aim_api.services.regression_judgments import JUDGED_CATEGORY_KEYS, load_category_history
from sqlalchemy.orm import Session

BASE_TIME = datetime(2026, 12, 1, tzinfo=UTC)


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


def add_run(
    session: Session,
    project: Project,
    *,
    hour: int,
    status: CheckRunStatus = CheckRunStatus.COMPLETED,
) -> CheckRun:
    check_run = CheckRun(
        project_id=project.id,
        requested_by_id=project.owner_id,
        status=status.value,
        # 진행 중인 자동(scheduled·deploy) 검사는 프로젝트당 하나만 허용된다 — 진행 중인
        # 검사를 여럿 두는 테스트가 있어 그 제약이 없는 수동 검사로 만든다.
        trigger_source="manual",
        created_at=BASE_TIME + timedelta(hours=hour),
    )
    session.add(check_run)
    session.commit()
    session.refresh(check_run)
    return check_run


def add_scored_run(
    session: Session,
    project: Project,
    *,
    hour: int,
    status: CheckRunStatus = CheckRunStatus.COMPLETED,
    lighthouse_ok: bool | None = None,
    availability: int | None = None,
    functional_stability: int | None = None,
    web_performance: int | None = None,
    accessibility: int | None = None,
    seo_basic_quality: int | None = None,
) -> CheckRun:
    check_run = add_run(session, project, hour=hour, status=status)
    session.add(
        ScoreResult(
            check_run_id=check_run.id,
            availability_score=availability,
            functional_stability_score=functional_stability,
            web_performance_score=web_performance,
            accessibility_score=accessibility,
            seo_basic_quality_score=seo_basic_quality,
            regression_stability_score=None,
            overall_score=90,
            evaluated_weight=100,
            grade="A",
            deployment_risk="STABLE",
            scoring_version="test",
        )
    )
    if lighthouse_ok is not None:
        session.add(
            LighthouseResult(
                check_run_id=check_run.id,
                service_url=project.service_url,
                is_successful=lighthouse_ok,
            )
        )
    session.commit()
    return check_run


def empty_history() -> dict[str, list[int]]:
    return {key: [] for key in JUDGED_CATEGORY_KEYS}


def test_each_category_reads_its_own_score(session: Session) -> None:
    project = create_project(session)
    add_scored_run(
        session,
        project,
        hour=0,
        lighthouse_ok=True,
        availability=11,
        functional_stability=22,
        web_performance=33,
        accessibility=44,
        seo_basic_quality=55,
    )
    current = add_run(session, project, hour=1)

    assert load_category_history(session, project_id=project.id, check_run_id=current.id) == {
        "availability": [11],
        "functional_stability": [22],
        "web_performance": [33],
        "accessibility": [44],
        "seo_basic_quality": [55],
    }


def test_returns_latest_28_valid_values_oldest_first(session: Session) -> None:
    project = create_project(session)
    for value in range(1, 31):
        add_scored_run(session, project, hour=value, lighthouse_ok=True, accessibility=value)
    current = add_run(session, project, hour=31)

    history = load_category_history(session, project_id=project.id, check_run_id=current.id)

    assert history["accessibility"] == list(range(3, 31))


def test_skips_missing_scores_and_reaches_further_back(session: Session) -> None:
    project = create_project(session)
    for value in range(1, 31):
        add_scored_run(
            session,
            project,
            hour=value,
            lighthouse_ok=True,
            availability=100,
            accessibility=value,
        )
    # 접속이 안 돼 Lighthouse를 돌리지 못한 검사 다섯 번 — 접근성 점수가 없다.
    for hour in range(31, 36):
        add_scored_run(session, project, hour=hour, availability=0)
    current = add_run(session, project, hour=36)

    history = load_category_history(session, project_id=project.id, check_run_id=current.id)

    # 검사 28건을 먼저 고르는 것이 아니라 유효한 값 28개를 채운다.
    assert history["accessibility"] == list(range(3, 31))
    assert history["availability"] == [100] * 23 + [0] * 5


def test_lighthouse_failure_is_invalid_only_for_lighthouse_categories(session: Session) -> None:
    project = create_project(session)
    add_scored_run(
        session,
        project,
        hour=0,
        lighthouse_ok=True,
        availability=100,
        web_performance=93,
        accessibility=100,
        seo_basic_quality=96,
    )
    # Lighthouse 실패로 0점 처리된 검사 — 측정값이 아니라 측정 실패다.
    add_scored_run(
        session,
        project,
        hour=1,
        lighthouse_ok=False,
        availability=90,
        web_performance=0,
        accessibility=0,
        seo_basic_quality=0,
    )
    # Lighthouse가 성공해서 나온 0점은 측정값이다.
    add_scored_run(
        session,
        project,
        hour=2,
        lighthouse_ok=True,
        availability=80,
        web_performance=0,
        accessibility=98,
        seo_basic_quality=95,
    )
    current = add_run(session, project, hour=3)

    history = load_category_history(session, project_id=project.id, check_run_id=current.id)

    assert history["web_performance"] == [93, 0]
    assert history["accessibility"] == [100, 98]
    assert history["seo_basic_quality"] == [96, 95]
    assert history["availability"] == [100, 90, 80]


def test_ignores_other_projects_unfinished_and_later_runs(session: Session) -> None:
    project = create_project(session)
    other_project = create_project(session)
    add_scored_run(session, project, hour=0, availability=100)
    add_scored_run(session, project, hour=1, status=CheckRunStatus.FAILED, availability=0)
    add_scored_run(session, project, hour=2, status=CheckRunStatus.CANCELLED, availability=60)
    add_scored_run(session, other_project, hour=3, availability=30)
    add_scored_run(session, project, hour=4, status=CheckRunStatus.RUNNING, availability=10)
    add_scored_run(session, project, hour=5, status=CheckRunStatus.ANALYZING, availability=15)
    current = add_scored_run(session, project, hour=6, availability=55)
    add_scored_run(session, project, hour=7, availability=20)

    history = load_category_history(session, project_id=project.id, check_run_id=current.id)

    assert history["availability"] == [100, 0, 60]


def test_history_with_no_valid_value_is_empty(session: Session) -> None:
    project = create_project(session)
    add_scored_run(session, project, hour=0)
    add_scored_run(
        session,
        project,
        hour=1,
        lighthouse_ok=False,
        web_performance=0,
        accessibility=0,
        seo_basic_quality=0,
    )
    current = add_run(session, project, hour=2)

    assert (
        load_category_history(session, project_id=project.id, check_run_id=current.id)
        == empty_history()
    )


def test_first_run_of_a_project_has_empty_history(session: Session) -> None:
    project = create_project(session)
    current = add_run(session, project, hour=0)

    assert (
        load_category_history(session, project_id=project.id, check_run_id=current.id)
        == empty_history()
    )


def test_unknown_check_run_has_empty_history(session: Session) -> None:
    project = create_project(session)
    add_scored_run(session, project, hour=0, availability=100)

    assert (
        load_category_history(session, project_id=project.id, check_run_id=uuid4())
        == empty_history()
    )
