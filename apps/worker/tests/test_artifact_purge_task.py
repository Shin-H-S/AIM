import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from aim_api.config import get_settings
from aim_api.models.check_run import CheckRun, CheckRunStatus
from aim_api.models.project import Project
from aim_api.models.scanner_result import Artifact
from aim_api.models.scenario import ScenarioRun, TestScenario
from aim_api.models.user import User
from aim_api.services import projects as project_service
from aim_worker import artifacts, tasks
from aim_worker.artifacts import store_binary_artifact
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker


@pytest.fixture()
def artifact_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setenv("ARTIFACT_STORAGE_BACKEND", "local")
    monkeypatch.setenv("ARTIFACT_LOCAL_ROOT", str(tmp_path))
    monkeypatch.setenv("ARTIFACT_RETENTION_DAYS", "14")
    monkeypatch.setenv("ARTIFACT_INCIDENT_RETENTION_DAYS", "90")
    get_settings.cache_clear()
    yield tmp_path
    get_settings.cache_clear()


@pytest.fixture()
def session(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[Session]:
    monkeypatch.setattr(tasks, "SessionLocal", session_factory)
    with session_factory() as testing_session:
        yield testing_session


def create_check_run(session: Session, *, status: str = CheckRunStatus.COMPLETED.value) -> CheckRun:
    user = User(email=f"{uuid4()}@example.com", password_hash="hashed-password")
    session.add(user)
    session.flush()
    project = Project(
        owner_id=user.id,
        name="AIM Website",
        service_url="https://example.com",
        verified_at=datetime.now(UTC),
        environment="production",
    )
    session.add(project)
    session.flush()
    check_run = CheckRun(
        project_id=project.id,
        requested_by_id=user.id,
        status=status,
        trigger_source="manual",
    )
    session.add(check_run)
    session.commit()
    session.refresh(check_run)
    return check_run


def store_artifact(
    session: Session,
    *,
    check_run_id: UUID,
    age_days: int,
    payload: bytes = b"{}",
) -> Artifact:
    storage_path = f"check-runs/{check_run_id}/{uuid4()}.json"
    stored = store_binary_artifact(
        artifact_type="lighthouse_raw_json",
        storage_path=storage_path,
        content_type="application/json",
        payload=payload,
    )
    artifact = Artifact(
        check_run_id=check_run_id,
        artifact_type=stored.artifact_type,
        storage_backend=stored.storage_backend,
        storage_path=stored.storage_path,
        content_type=stored.content_type,
        size_bytes=stored.size_bytes,
        checksum_sha256=stored.checksum_sha256,
        created_at=datetime.now(UTC) - timedelta(days=age_days),
    )
    session.add(artifact)
    session.commit()
    session.refresh(artifact)
    return artifact


def test_purge_removes_expired_files_and_records(session: Session, artifact_root: Path) -> None:
    check_run = create_check_run(session)
    expired = store_artifact(session, check_run_id=check_run.id, age_days=30)

    result = tasks.purge_expired_artifacts()

    assert result["deleted_record_count"] == 1
    assert result["deleted_file_count"] == 1
    assert result["missing_file_count"] == 0
    assert not (artifact_root / expired.storage_path).exists()
    assert session.scalar(select(Artifact).where(Artifact.id == expired.id)) is None


def test_purge_keeps_artifacts_inside_the_retention_window(
    session: Session, artifact_root: Path
) -> None:
    check_run = create_check_run(session)
    kept = store_artifact(session, check_run_id=check_run.id, age_days=3)

    result = tasks.purge_expired_artifacts()

    assert result["deleted_record_count"] == 0
    assert (artifact_root / kept.storage_path).exists()
    assert session.scalar(select(Artifact).where(Artifact.id == kept.id)) is not None


def test_purge_removes_the_record_when_the_file_is_already_gone(
    session: Session, artifact_root: Path
) -> None:
    """파일만 먼저 사라진 상태에서도 레코드는 정리돼야 한다 — 재실행이 마저 끝낸다."""
    check_run = create_check_run(session)
    expired = store_artifact(session, check_run_id=check_run.id, age_days=30)
    (artifact_root / expired.storage_path).unlink()

    result = tasks.purge_expired_artifacts()

    assert result["deleted_record_count"] == 1
    assert result["deleted_file_count"] == 0
    assert result["missing_file_count"] == 1
    assert session.scalar(select(Artifact).where(Artifact.id == expired.id)) is None


def test_purge_respects_the_batch_size(
    session: Session, artifact_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ARTIFACT_PURGE_BATCH_SIZE", "1")
    get_settings.cache_clear()
    check_run = create_check_run(session)
    store_artifact(session, check_run_id=check_run.id, age_days=30)
    store_artifact(session, check_run_id=check_run.id, age_days=31)

    result = tasks.purge_expired_artifacts()

    assert result["deleted_record_count"] == 1
    assert session.scalars(select(Artifact)).all() != []


def test_purge_is_a_no_op_when_nothing_expired(session: Session, artifact_root: Path) -> None:
    result = tasks.purge_expired_artifacts()

    assert result == {
        "deleted_record_count": 0,
        "deleted_file_count": 0,
        "missing_file_count": 0,
        "deleted_orphan_directory_count": 0,
    }


# --- 기록이 없는 실행 폴더 -----------------------------------------------------------
#
# 프로젝트나 시나리오를 지우면 검사·시나리오 실행 행과 아티팩트 행은 외래 키를 따라
# 함께 지워지지만 파일은 남는다. 그 파일은 어떤 행도 가리키지 않아 화면에서 열 수도,
# 보존 기간 정리로 지울 수도 없다. 아래 테스트는 그 폴더를 지우는 단계와, 그 단계가
# 지우면 안 되는 것들을 고정한다.


def age_tree(directory: Path, *, hours: float) -> None:
    """폴더와 그 안의 모든 것을 hours시간 전에 마지막으로 고친 것처럼 만든다."""
    timestamp = (datetime.now(UTC) - timedelta(hours=hours)).timestamp()
    for parent, _, file_names in os.walk(directory):
        for file_name in file_names:
            os.utime(Path(parent) / file_name, (timestamp, timestamp))
        os.utime(parent, (timestamp, timestamp))


def write_run_file(
    artifact_root: Path,
    *,
    kind: str,
    run_id: UUID,
    relative_path: str = "lighthouse/raw.json",
    age_hours: float = 2,
) -> Path:
    file_path = artifact_root / kind / str(run_id) / relative_path
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_bytes(b"evidence")
    age_tree(artifact_root / kind / str(run_id), hours=age_hours)
    return file_path


def create_scenario_run(session: Session, *, check_run: CheckRun) -> ScenarioRun:
    scenario = TestScenario(project_id=check_run.project_id, name="Landing page")
    session.add(scenario)
    session.flush()
    scenario_run = ScenarioRun(
        project_id=check_run.project_id,
        scenario_id=scenario.id,
        requested_by_id=check_run.requested_by_id,
    )
    session.add(scenario_run)
    session.commit()
    session.refresh(scenario_run)
    return scenario_run


def test_purge_removes_the_files_of_a_deleted_project(
    session: Session, artifact_root: Path
) -> None:
    surviving_check_run = create_check_run(session)
    surviving_file = write_run_file(artifact_root, kind="check-runs", run_id=surviving_check_run.id)
    deleted_check_run = create_check_run(session)
    kept_by_retention = store_artifact(session, check_run_id=deleted_check_run.id, age_days=3)
    orphaned_file = artifact_root / kept_by_retention.storage_path
    age_tree(orphaned_file.parent, hours=2)
    project = session.get(Project, deleted_check_run.project_id)
    assert project is not None and project.owner_id is not None

    project_service.delete_project(session, owner_id=project.owner_id, project_id=project.id)
    # 행은 함께 지워졌지만 파일은 그대로다 — 이 상태가 지금까지 영영 남던 것이다.
    assert session.scalar(select(Artifact).where(Artifact.id == kept_by_retention.id)) is None
    assert orphaned_file.exists()

    result = tasks.purge_expired_artifacts()

    assert result["deleted_orphan_directory_count"] == 1
    assert not orphaned_file.parent.exists()
    assert surviving_file.exists()


def test_purge_removes_the_files_of_a_deleted_scenario_run(
    session: Session, artifact_root: Path
) -> None:
    check_run = create_check_run(session)
    surviving_run = create_scenario_run(session, check_run=check_run)
    surviving_file = write_run_file(
        artifact_root,
        kind="scenario-runs",
        run_id=surviving_run.id,
        relative_path="steps/1/failure.png",
    )
    orphaned_file = write_run_file(
        artifact_root, kind="scenario-runs", run_id=uuid4(), relative_path="steps/2/failure.png"
    )

    result = tasks.purge_expired_artifacts()

    assert result["deleted_orphan_directory_count"] == 1
    assert not orphaned_file.parents[2].exists()
    assert surviving_file.exists()


def test_purge_keeps_a_recordless_directory_that_was_written_recently(
    session: Session, artifact_root: Path
) -> None:
    """방금 지워진 실행의 작업이 아직 파일을 쓰고 있을 수 있다 — 한 시간은 기다린다."""
    create_check_run(session)
    fresh_file = write_run_file(artifact_root, kind="check-runs", run_id=uuid4(), age_hours=0.5)

    result = tasks.purge_expired_artifacts()

    assert result["deleted_orphan_directory_count"] == 0
    assert fresh_file.exists()


def test_purge_judges_a_directory_by_its_newest_file(session: Session, artifact_root: Path) -> None:
    """폴더 자체의 수정 시각은 깊은 곳에 파일이 새로 쓰여도 바뀌지 않는다."""
    create_check_run(session)
    run_id = uuid4()
    old_file = write_run_file(artifact_root, kind="scenario-runs", run_id=run_id, age_hours=5)
    create_scenario_run(session, check_run=create_check_run(session))
    fresh_file = old_file.parent / "nested" / "failure.png"
    fresh_file.parent.mkdir()
    fresh_file.write_bytes(b"still being written")
    run_directory = artifact_root / "scenario-runs" / str(run_id)
    old_timestamp = (datetime.now(UTC) - timedelta(hours=5)).timestamp()
    os.utime(run_directory, (old_timestamp, old_timestamp))

    result = tasks.purge_expired_artifacts()

    assert result["deleted_orphan_directory_count"] == 0
    assert fresh_file.exists()


def test_purge_leaves_entries_that_are_not_run_directories(
    session: Session, artifact_root: Path
) -> None:
    create_check_run(session)
    not_a_run_id = write_run_file(artifact_root, kind="check-runs", run_id=uuid4())
    renamed = not_a_run_id.parents[1].rename(artifact_root / "check-runs" / "manual-export")
    plain_file = artifact_root / "check-runs" / str(uuid4())
    plain_file.write_bytes(b"a file, not a run directory")
    old_timestamp = (datetime.now(UTC) - timedelta(hours=5)).timestamp()
    os.utime(plain_file, (old_timestamp, old_timestamp))
    other_top_level = write_run_file(artifact_root, kind="exports", run_id=uuid4())

    result = tasks.purge_expired_artifacts()

    assert result["deleted_orphan_directory_count"] == 0
    assert renamed.is_dir()
    assert plain_file.is_file()
    assert other_top_level.exists()


@pytest.mark.parametrize("kind", ["check-runs", "scenario-runs"])
def test_purge_leaves_run_directories_alone_and_fails_when_the_run_table_is_empty(
    session: Session, artifact_root: Path, kind: str
) -> None:
    """빈 표 앞에서는 지우지 않는다. 대신 조용히 넘어가지도 않는다.

    복구 도중의 빈 데이터베이스일 수도 있고, 그 표의 마지막 행까지 지워진 뒤일 수도
    있다(실행을 가진 계정이 하나뿐이었고 그 계정을 지운 경우). 뒤쪽이면 지워야 할 파일이
    남아 있는 것이므로 운영자가 알아야 한다.
    """
    recordless_file = write_run_file(artifact_root, kind=kind, run_id=uuid4())

    with pytest.raises(RuntimeError, match="run table is empty"):
        tasks.purge_expired_artifacts()

    assert recordless_file.exists()


@pytest.mark.parametrize("kind", ["check-runs", "scenario-runs"])
def test_purge_says_nothing_about_an_empty_run_table_while_its_directories_are_fresh(
    session: Session, artifact_root: Path, kind: str
) -> None:
    """유예 시간 안의 폴더는 표가 차 있어도 건드리지 않는다. 비어 있을 때도 같다."""
    fresh_file = write_run_file(artifact_root, kind=kind, run_id=uuid4(), age_hours=0.5)

    result = tasks.purge_expired_artifacts()

    assert result["deleted_orphan_directory_count"] == 0
    assert fresh_file.exists()


def test_purge_cleans_the_other_kind_before_failing_on_an_empty_run_table(
    session: Session, artifact_root: Path
) -> None:
    """한 종류를 확인하지 못했다고 다른 종류의 정리까지 멈추지 않는다."""
    check_run = create_check_run(session)
    create_scenario_run(session, check_run=check_run)
    session.delete(check_run)
    session.commit()
    assert session.scalar(select(CheckRun.id).limit(1)) is None
    unchecked_file = write_run_file(artifact_root, kind="check-runs", run_id=uuid4())
    orphaned_file = write_run_file(
        artifact_root, kind="scenario-runs", run_id=uuid4(), relative_path="steps/1/failure.png"
    )

    with pytest.raises(RuntimeError, match="1 .*run table is empty"):
        tasks.purge_expired_artifacts()

    assert unchecked_file.exists()
    assert not orphaned_file.parents[2].exists()


def test_purge_does_not_follow_a_link_out_of_the_artifact_root(
    session: Session, artifact_root: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    create_check_run(session)
    outside_directory = tmp_path_factory.mktemp("outside")
    outside_file = outside_directory / "keep.txt"
    outside_file.write_bytes(b"not ours to delete")
    age_tree(outside_directory, hours=5)
    link = artifact_root / "check-runs" / str(uuid4())
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        link.symlink_to(outside_directory, target_is_directory=True)
    except OSError:
        pytest.skip("이 환경에서는 심볼릭 링크를 만들 수 없다.")

    result = tasks.purge_expired_artifacts()

    assert result["deleted_orphan_directory_count"] == 0
    assert outside_file.exists()


def test_purge_removes_at_most_one_batch_of_recordless_directories(
    session: Session, artifact_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ARTIFACT_PURGE_BATCH_SIZE", "1")
    get_settings.cache_clear()
    create_check_run(session)
    files = [write_run_file(artifact_root, kind="check-runs", run_id=uuid4()) for _ in range(2)]

    result = tasks.purge_expired_artifacts()

    assert result["deleted_orphan_directory_count"] == 1
    assert sum(file.exists() for file in files) == 1


@pytest.mark.parametrize(
    "refusal",
    [PermissionError("locked"), ValueError("Run directory is a link.")],
    ids=["cannot-remove", "refused-by-the-path-check"],
)
def test_purge_fails_loudly_after_removing_what_it_could(
    session: Session,
    artifact_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    refusal: Exception,
) -> None:
    """지우지 못한 폴더가 있으면 작업이 실패로 남아야 운영자가 안다. 나머지는 지운다."""
    create_check_run(session)
    stuck_file = write_run_file(artifact_root, kind="check-runs", run_id=uuid4())
    removable_file = write_run_file(artifact_root, kind="check-runs", run_id=uuid4())
    real_delete = artifacts.delete_run_directory

    def delete_unless_stuck(directory: Path) -> None:
        if directory == stuck_file.parents[1]:
            raise refusal
        real_delete(directory)

    monkeypatch.setattr(tasks, "delete_run_directory", delete_unless_stuck)

    with pytest.raises(RuntimeError, match="1"):
        tasks.purge_expired_artifacts()

    assert stuck_file.exists()
    assert not removable_file.exists()


def test_delete_run_directory_refuses_a_path_outside_the_run_folders(
    artifact_root: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    outside_directory = tmp_path_factory.mktemp("outside")
    (outside_directory / "keep.txt").write_bytes(b"not ours to delete")
    not_a_run_folder = artifact_root / "exports" / str(uuid4())
    not_a_run_folder.mkdir(parents=True)

    for path in (outside_directory, not_a_run_folder, artifact_root / "check-runs"):
        with pytest.raises(ValueError):
            artifacts.delete_run_directory(path)

    assert (outside_directory / "keep.txt").exists()
    assert not_a_run_folder.is_dir()
