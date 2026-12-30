from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import pytest

from taskledger.domain.actor import ActorRef
from taskledger.domain.external_work import (
    ExternalWorkChange,
    ExternalWorkOrigin,
    ExternalWorkRecord,
    ExternalWorkRunManifest,
    ExternalWorkTargetBaseline,
    ExternalWorkTargetResolution,
    ExternalWorkValidation,
    external_work_target_is_finalized,
)
from taskledger.errors import LaunchError
from taskledger.ids import uuid7
from taskledger.storage.external_work import (
    external_work_root,
    find_external_work,
    find_external_work_run,
    get_or_create_external_work,
    list_external_work,
    read_external_work_artifact,
    save_external_work,
    save_external_work_run,
    write_external_work_artifact,
)
from taskledger.storage.init import init_canonical_project_state

_ORIGIN_PROJECT_UUID = "00000000-0000-4000-8000-000000000001"
_ORIGIN_TASK_UUID = str(uuid7())


def _record(target_project_uuid: str) -> ExternalWorkRecord:
    return ExternalWorkRecord(
        external_work_id=str(uuid7()),
        origin=ExternalWorkOrigin(
            project_uuid=_ORIGIN_PROJECT_UUID,
            task_uuid=_ORIGIN_TASK_UUID,
            implementation_run="run-0001",
            project_name="origin-project",
            task_title="Improve dependency API",
            task_alias="task-0001",
        ),
        target_project_uuid=target_project_uuid,
        status="open",
        started_at="2026-12-29T12:00:00+00:00",
        updated_at="2026-12-29T12:00:00+00:00",
    )


def _project(tmp_path: Path) -> tuple[Path, str]:
    root = tmp_path / "target"
    root.mkdir()
    context, _created = init_canonical_project_state(root)
    assert context.project_uuid is not None
    return root, context.project_uuid


def test_external_work_round_trip_preserves_change_and_validation() -> None:
    record = _record("00000000-0000-4000-8000-000000000002")
    changed = ExternalWorkChange(
        evidence_id="change-0001",
        timestamp="2026-12-29T12:01:00+00:00",
        kind="edit",
        path="src/module.py",
        summary="Updated the public API.",
        insertions=4,
        deletions=1,
    )
    validation = ExternalWorkValidation(
        evidence_id="check-0001",
        timestamp="2026-12-29T12:02:00+00:00",
        argv=("pytest", "-q", "tests/test_module.py"),
        cwd=".",
        result="failed",
        exit_code=1,
        duration_ms=25,
        origin_validation_run="run-0002",
        snapshot_fingerprint="sha256:abc123",
        artifact_ref="external-work/artifacts/00000000-0000-7000-8000-000000000001/check-0001.log",
    )
    record = replace(record, changes=(changed,), validations=(validation,))

    restored = ExternalWorkRecord.from_dict(record.to_dict())

    assert restored == record
    assert restored.validation_outcome == "failed"
    assert restored.identity_key == record.identity_key


def test_external_work_rejects_future_versions_and_unsafe_paths() -> None:
    record = _record("00000000-0000-4000-8000-000000000002")
    too_new = record.to_dict()
    too_new["schema_version"] = 2
    with pytest.raises(LaunchError, match="Unsupported schema version"):
        ExternalWorkRecord.from_dict(too_new)

    wrong_file_version = record.to_dict()
    wrong_file_version["file_version"] = "v3"
    with pytest.raises(LaunchError, match="Unsupported file version"):
        ExternalWorkRecord.from_dict(wrong_file_version)

    with pytest.raises(LaunchError, match="project-relative"):
        ExternalWorkChange(
            evidence_id="change-0001",
            timestamp="2026-12-29T12:01:00+00:00",
            kind="edit",
            path="../outside.py",
            summary="Unsafe path",
        )


def test_external_work_run_manifest_round_trip_and_rejects_absolute_locator() -> None:
    snapshot = {
        "format": "worktree-content:v1",
        "git_commit": "abc123",
        "dirty": False,
        "content_hash": None,
        "paths_hash": None,
        "entry_count": 0,
        "captured_at": "2026-12-29T12:00:00+00:00",
        "entries": [],
    }
    target = ExternalWorkTargetBaseline(
        target_project_uuid="00000000-0000-4000-8000-000000000002",
        target_locator="../dependency",
        project_name="dependency",
        source="explicit",
        snapshot=snapshot,
    )
    manifest = ExternalWorkRunManifest(
        origin_project_uuid=_ORIGIN_PROJECT_UUID,
        origin_task_uuid=_ORIGIN_TASK_UUID,
        implementation_run="run-0001",
        started_at="2026-12-29T12:00:00+00:00",
        updated_at="2026-12-29T12:00:00+00:00",
        targets=(target,),
    )

    restored = ExternalWorkRunManifest.from_dict(manifest.to_dict())

    assert restored == manifest
    with pytest.raises(LaunchError, match="relative POSIX text"):
        ExternalWorkTargetBaseline(
            target_project_uuid="00000000-0000-4000-8000-000000000002",
            target_locator="/outside/dependency",
            project_name=None,
            source="explicit",
            snapshot=snapshot,
        )


def test_origin_run_manifest_is_persisted_in_local_data_mount(tmp_path: Path) -> None:
    root, origin_uuid = _project(tmp_path)
    manifest = ExternalWorkRunManifest(
        origin_project_uuid=origin_uuid,
        origin_task_uuid=_ORIGIN_TASK_UUID,
        implementation_run="run-0001",
        started_at="2026-12-29T12:00:00+00:00",
        updated_at="2026-12-29T12:00:00+00:00",
    )

    saved = save_external_work_run(root, manifest)

    assert saved == manifest
    assert find_external_work_run(root, "run-0001") == manifest
    assert (external_work_root(root) / "runs" / "run-0001.md").is_file()


def test_external_work_lookup_is_idempotent_by_identity(tmp_path: Path) -> None:
    root, target_uuid = _project(tmp_path)
    proposed = _record(target_uuid)

    created, was_created = get_or_create_external_work(root, proposed)
    retry, retry_created = get_or_create_external_work(root, _record(target_uuid))

    assert was_created is True
    assert retry_created is False
    assert retry.external_work_id == created.external_work_id
    assert list_external_work(root) == [created]
    assert find_external_work(root, created.identity_key) == created


def test_external_work_concurrent_creation_keeps_one_mapping(tmp_path: Path) -> None:
    root, target_uuid = _project(tmp_path)
    proposals = [_record(target_uuid) for _ in range(8)]

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(
            pool.map(lambda item: get_or_create_external_work(root, item), proposals)
        )

    assert len({record.external_work_id for record, _created in results}) == 1
    assert sum(1 for _record, created in results if created) == 1
    assert len(list_external_work(root)) == 1


def test_concurrent_distinct_origins_keep_both_external_records(
    tmp_path: Path,
) -> None:
    root, target_uuid = _project(tmp_path)
    first = _record(target_uuid)
    second = replace(
        _record(target_uuid),
        origin=replace(
            first.origin,
            project_uuid=str(uuid7()),
            task_uuid=str(uuid7()),
            implementation_run="run-0002",
        ),
    )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(
                lambda proposed: get_or_create_external_work(root, proposed),
                (first, second),
            )
        )

    records = [record for record, _created in results]
    assert len({record.identity_key for record in records}) == 2
    assert {created for _record, created in results} == {True}
    assert {record.external_work_id for record in list_external_work(root)} == {
        first.external_work_id,
        second.external_work_id,
    }


def test_external_work_artifact_is_local_and_portable(tmp_path: Path) -> None:
    root, target_uuid = _project(tmp_path)
    record, _created = get_or_create_external_work(root, _record(target_uuid))

    result = write_external_work_artifact(
        root, record.external_work_id, "check-0001", "pytest output\npassed\n"
    )
    retry = write_external_work_artifact(
        root, record.external_work_id, "check-0001", "pytest output\npassed\n"
    )
    assert retry == result
    with pytest.raises(LaunchError, match="conflicting content"):
        write_external_work_artifact(
            root, record.external_work_id, "check-0001", "different attempt output\n"
        )

    assert result.ref.startswith("external-work/artifacts/")
    assert not Path(result.ref).is_absolute()
    assert read_external_work_artifact(root, result.ref) == "pytest output\npassed\n"
    assert (
        external_work_root(root) / "records" / f"{record.external_work_id}.md"
    ).is_file()
    assert save_external_work(root, record) == record


def test_external_work_read_does_not_create_collection(tmp_path: Path) -> None:
    root, _target_uuid = _project(tmp_path)
    collection = external_work_root(root)

    assert list_external_work(root) == []
    assert not collection.exists()


def test_external_work_rejects_second_record_for_same_identity(tmp_path: Path) -> None:
    root, target_uuid = _project(tmp_path)
    original, _created = get_or_create_external_work(root, _record(target_uuid))

    with pytest.raises(LaunchError, match="already owns"):
        save_external_work(root, _record(target_uuid))

    assert list_external_work(root) == [original]


def test_external_work_rejects_artifact_path_traversal(tmp_path: Path) -> None:
    root, _target_uuid = _project(tmp_path)

    with pytest.raises(LaunchError, match="Invalid external work artifact reference"):
        read_external_work_artifact(root, "external-work/artifacts/../secrets.log")


def test_target_resolution_round_trip_and_legacy_default() -> None:
    snapshot = {
        "format": "worktree-content:v1",
        "git_commit": "abc123",
        "dirty": False,
        "content_hash": None,
        "paths_hash": None,
        "entry_count": 0,
        "captured_at": "2026-12-29T12:00:00+00:00",
        "entries": [],
    }
    target_uuid = "00000000-0000-4000-8000-000000000002"
    target = ExternalWorkTargetBaseline(
        target_project_uuid=target_uuid,
        target_locator="../dependency",
        project_name="dependency",
        source="discovered",
        snapshot=snapshot,
    )
    legacy_data = target.to_dict()
    legacy_data.pop("finalization_state")
    legacy_data.pop("resolution")
    assert ExternalWorkTargetBaseline.from_dict(legacy_data).finalization_state == (
        "acknowledged"
    )
    assert external_work_target_is_finalized(
        ExternalWorkTargetBaseline.from_dict(legacy_data)
    )

    resolution = ExternalWorkTargetResolution(
        target_project_uuid=target_uuid,
        project_name="dependency",
        origin_project_uuid=_ORIGIN_PROJECT_UUID,
        origin_task_uuid=_ORIGIN_TASK_UUID,
        origin_task_id="task-0001",
        implementation_run="run-0001",
        baseline_fingerprint="sha256:" + "a" * 64,
        current_fingerprint="sha256:" + "b" * 64,
        actor=ActorRef(actor_type="agent", actor_name="pi", role="implementer"),
        resolved_at="2026-12-29T12:00:00+00:00",
        reason="No work from this run was performed in the target.",
    )
    prior_resolution = replace(resolution, reason="Prior resolution reason.")
    excluded = replace(
        target,
        finalization_state="not-in-scope",
        resolution=resolution,
        resolution_history=(prior_resolution,),
    )
    manifest = ExternalWorkRunManifest(
        origin_project_uuid=_ORIGIN_PROJECT_UUID,
        origin_task_uuid=_ORIGIN_TASK_UUID,
        implementation_run="run-0001",
        started_at="2026-12-29T12:00:00+00:00",
        updated_at="2026-12-29T12:00:00+00:00",
        targets=(excluded,),
    )

    restored = ExternalWorkRunManifest.from_dict(manifest.to_dict())

    assert restored == manifest
    assert restored.targets[0].resolution == resolution
    assert restored.targets[0].resolution_history == (prior_resolution,)
    assert external_work_target_is_finalized(restored.targets[0])
    with pytest.raises(LaunchError, match="must be paired"):
        replace(target, finalization_state="not-in-scope")


def test_target_resolution_rejects_malformed_and_mismatched_identity() -> None:
    resolution = ExternalWorkTargetResolution(
        target_project_uuid="00000000-0000-4000-8000-000000000002",
        project_name="dependency",
        origin_project_uuid=_ORIGIN_PROJECT_UUID,
        origin_task_uuid=_ORIGIN_TASK_UUID,
        origin_task_id="task-0001",
        implementation_run="run-0001",
        baseline_fingerprint="sha256:" + "a" * 64,
        current_fingerprint="sha256:" + "b" * 64,
        actor=ActorRef(actor_type="agent", actor_name="pi", role="implementer"),
        resolved_at="2026-12-29T12:00:00+00:00",
        reason="No work from this run was performed in the target.",
    )
    invalid = resolution.to_dict()
    invalid["reason"] = "  "
    with pytest.raises(LaunchError, match="reason"):
        ExternalWorkTargetResolution.from_dict(invalid)

    target = ExternalWorkTargetBaseline(
        target_project_uuid=resolution.target_project_uuid,
        target_locator="../dependency",
        project_name="dependency",
        source="discovered",
        snapshot={"format": "worktree-content:v1"},
        finalization_state="not-in-scope",
        resolution=resolution,
    )
    with pytest.raises(LaunchError, match="origin manifest"):
        ExternalWorkRunManifest(
            origin_project_uuid=_ORIGIN_PROJECT_UUID,
            origin_task_uuid=_ORIGIN_TASK_UUID,
            implementation_run="run-0002",
            started_at="2026-12-29T12:00:00+00:00",
            updated_at="2026-12-29T12:00:00+00:00",
            targets=(target,),
        )
