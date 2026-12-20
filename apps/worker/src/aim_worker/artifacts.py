import hashlib
import json
import os
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from aim_api.config import get_settings

# 아티팩트 루트 바로 아래의 두 폴더. 그 아래에 실행 id 이름의 폴더가 하나씩 생긴다.
# 쓰는 쪽과 정리하는 쪽이 같은 이름을 보도록 한곳에 둔다.
CHECK_RUN_DIRECTORY = "check-runs"
SCENARIO_RUN_DIRECTORY = "scenario-runs"
RUN_DIRECTORIES = (CHECK_RUN_DIRECTORY, SCENARIO_RUN_DIRECTORY)


@dataclass(frozen=True)
class StoredArtifact:
    artifact_type: str
    storage_backend: str
    storage_path: str
    content_type: str
    size_bytes: int
    checksum_sha256: str


def store_json_artifact(
    *,
    check_run_id: UUID,
    artifact_type: str,
    payload: dict[str, Any],
    relative_path: str,
) -> StoredArtifact:
    encoded_payload = json.dumps(
        payload,
        ensure_ascii=False,
        indent=2,
        sort_keys=True,
    ).encode("utf-8")
    storage_path = f"{CHECK_RUN_DIRECTORY}/{check_run_id}/{relative_path}"
    return store_binary_artifact(
        artifact_type=artifact_type,
        storage_path=storage_path,
        content_type="application/json",
        payload=encoded_payload,
    )


def store_binary_artifact(
    *,
    artifact_type: str,
    storage_path: str,
    content_type: str,
    payload: bytes,
) -> StoredArtifact:
    settings = get_settings()
    if settings.artifact_storage_backend != "local":
        raise ValueError("Only local artifact storage is implemented.")

    destination_path = Path(settings.artifact_local_root) / storage_path
    destination_path.parent.mkdir(parents=True, exist_ok=True)
    destination_path.write_bytes(payload)

    return StoredArtifact(
        artifact_type=artifact_type,
        storage_backend=settings.artifact_storage_backend,
        storage_path=storage_path,
        content_type=content_type,
        size_bytes=len(payload),
        checksum_sha256=hashlib.sha256(payload).hexdigest(),
    )


def delete_local_artifact(storage_path: str) -> bool:
    """보존 기간이 지난 아티팩트 파일을 지운다. 이미 없으면 False.

    storage_path는 DB에 저장된 값이라 신뢰 대상이 아니다. 정규화 후 루트 밖을
    가리키면 삭제하지 않는다 — 조회 경로(routers/artifacts.py)와 같은 방어다.
    삭제 자체는 멱등해야 한다: 파일이 이미 없어도 예외를 던지지 않고 레코드
    정리가 이어지게 한다.
    """
    settings = get_settings()
    artifact_root = Path(settings.artifact_local_root).resolve()
    artifact_path = (artifact_root / storage_path).resolve()

    if not artifact_path.is_relative_to(artifact_root):
        raise ValueError("Artifact path escapes the artifact root.")

    if not artifact_path.is_file():
        return False

    artifact_path.unlink()
    prune_empty_parents(artifact_path.parent, artifact_root)
    return True


def prune_empty_parents(directory: Path, root: Path) -> None:
    """비워진 검사별 디렉토리를 루트까지 거슬러 정리한다.

    파일만 지우면 check-runs/<uuid>/ 빈 디렉토리가 영구히 남아 inode를 먹는다.
    """
    current = directory
    while current != root and current.is_relative_to(root):
        try:
            current.rmdir()
        except OSError:
            # 비어 있지 않거나 이미 사라졌다 — 더 올라갈 이유가 없다.
            return
        current = current.parent


@dataclass(frozen=True)
class RunDirectory:
    """아티팩트 루트 아래에서 실행 하나의 파일이 모이는 폴더."""

    run_id: UUID
    path: Path


def parse_run_id(name: str) -> UUID | None:
    """폴더 이름이 우리가 쓰는 실행 id 표기일 때만 그 id를 돌려준다.

    쓰는 쪽은 str(uuid) 한 가지 표기만 쓴다. 같은 값의 다른 표기(대문자, 중괄호,
    하이픈 없음)는 우리가 만든 폴더가 아니다.
    """
    try:
        run_id = UUID(name)
    except ValueError:
        return None

    return run_id if str(run_id) == name else None


def list_run_directories(kind: str) -> list[RunDirectory]:
    """`{루트}/{kind}` 바로 아래에서 이름이 실행 id인 실제 폴더를 돌려준다.

    파일, 다른 이름의 폴더, 링크는 건너뛴다. 링크를 폴더로 치면 정리 단계가 루트 밖의
    폴더를 지울 대상으로 보게 된다.
    """
    if kind not in RUN_DIRECTORIES:
        raise ValueError("Unknown run directory.")

    kind_root = Path(get_settings().artifact_local_root) / kind
    if not kind_root.is_dir():
        return []

    directories: list[RunDirectory] = []
    with os.scandir(kind_root) as entries:
        for entry in entries:
            if entry.is_symlink() or entry.is_junction():
                continue
            if not entry.is_dir(follow_symlinks=False):
                continue
            run_id = parse_run_id(entry.name)
            if run_id is None:
                continue
            directories.append(RunDirectory(run_id=run_id, path=Path(entry.path)))

    return sorted(directories, key=lambda directory: directory.path.name)


def newest_modification(directory: Path) -> datetime:
    """폴더와 그 안의 모든 항목 가운데 가장 최근의 수정 시각.

    폴더 자체의 수정 시각만 보면 안 된다 — 깊은 곳에 파일이 새로 쓰여도 맨 위 폴더의
    시각은 바뀌지 않는다.
    """
    newest = os.lstat(directory).st_mtime
    for parent, directory_names, file_names in os.walk(directory, followlinks=False):
        for name in (*directory_names, *file_names):
            newest = max(newest, os.lstat(os.path.join(parent, name)).st_mtime)

    return datetime.fromtimestamp(newest, UTC)


def delete_run_directory(directory: Path) -> None:
    """실행 폴더를 통째로 지운다. `{루트}/{실행 폴더}/{이름}` 꼴이 아니면 지우지 않는다.

    되돌릴 수 없는 삭제라 부르는 쪽의 목록을 믿지 않고 여기서 한 번 더 확인한다.
    """
    artifact_root = Path(get_settings().artifact_local_root).resolve()
    if directory.is_symlink():
        raise ValueError("Run directory is a link.")

    resolved = directory.resolve()
    if resolved.parent.parent != artifact_root or resolved.parent.name not in RUN_DIRECTORIES:
        raise ValueError("Run directory is outside the artifact run folders.")

    shutil.rmtree(resolved)
