from __future__ import annotations

import json
import subprocess
from dataclasses import replace
from pathlib import Path

from typer.testing import CliRunner

from taskledger.api.task_runs import start_implementation
from taskledger.api.tasks import reindex
from taskledger.api.work_history import list_work_history, release_work_history
from taskledger.cli import app
from taskledger.domain.actor import ActorRef
from taskledger.domain.external_work import (
    ExternalWorkChange,
    ExternalWorkOrigin,
    ExternalWorkRecord,
    ExternalWorkRunManifest,
    ExternalWorkTargetBaseline,
    ExternalWorkTargetResolution,
)
from taskledger.domain.release import ReleaseRecord
from taskledger.ids import uuid7
from taskledger.services.dashboard import dashboard
from taskledger.services.git_sync import git_sync_paths
from taskledger.services.handoff import render_handoff
from taskledger.services.releases import show_release
from taskledger.services.task_report_types import TaskReportOptions
from taskledger.services.task_reports import (
    build_task_report_payload,
    render_task_report_markdown,
)
from taskledger.storage.external_work import (
    external_work_root,
    list_external_work,
    list_external_work_runs,
    read_external_work_artifact,
    save_external_work,
    save_external_work_run,
    write_external_work_artifact,
)
from taskledger.storage.init import init_canonical_project_state
from taskledger.storage.project_context import load_project_context
from taskledger.storage.task_store import resolve_task, save_release
from tests.support.builders import (
    create_approved_task,
    create_done_task,
    init_workspace,
)


def _record(
    *,
    target_uuid: str,
    origin_uuid: str,
    title: str = "External change",
    finished_at: str = "2025-01-01T12:00:00Z",
    status: str = "completed",
) -> ExternalWorkRecord:
    return ExternalWorkRecord(
        external_work_id=str(uuid7()),
        origin=ExternalWorkOrigin(
            project_uuid=origin_uuid,
            task_uuid=str(uuid7()),
            implementation_run="run-origin-1",
            project_name="offline-origin",
            task_title=title,
            task_alias="task-0001",
        ),
        target_project_uuid=target_uuid,
        status=status,  # type: ignore[arg-type]
        started_at="2025-01-01T11:00:00Z",
        updated_at=finished_at,
        finished_at=finished_at,
        summary=title,
        changes=(
            ExternalWorkChange(
                evidence_id=f"change-{uuid7()}",
                timestamp=finished_at,
                kind="edit",
                path="src/example.py",
                summary="Updated the external example.",
                insertions=2,
                deletions=1,
            ),
        ),
    )


def test_history_is_offline_and_does_not_require_an_active_task(tmp_path: Path) -> None:
    root = tmp_path / "target"
    init_workspace(root)
    target_uuid = str(load_project_context(root).project_uuid)
    record = _record(target_uuid=target_uuid, origin_uuid=str(uuid7()))
    save_external_work(root, record)

    payload = list_work_history(root)
    assert payload["counts"] == {"tasks": 0, "external_work": 1, "total": 1}
    assert payload["items"][0]["id"] == record.external_work_id
    history_item = payload["items"][0]
    assert history_item["diff_stats"]["insertions"] == 2
    assert history_item["evidence_refs"]["changes"] == [record.changes[0].evidence_id]
    assert list_external_work(root) == [record]

    result = CliRunner().invoke(
        app,
        ["--root", root.as_posix(), "--json", "history"],
    )
    assert result.exit_code == 0, result.stdout
    envelope = json.loads(result.stdout)
    assert envelope["result"]["counts"]["external_work"] == 1
    assert not (tmp_path / "offline-origin").exists()


def test_task_report_and_dashboard_project_run_history_without_resolving_targets(
    tmp_path: Path,
) -> None:
    root = tmp_path / "origin"
    init_workspace(root)
    task_id = create_approved_task(
        root, title="Origin implementation", slug="origin-work"
    )
    started = start_implementation(root, task_id)
    task = resolve_task(root, task_id)
    assert task.task_uuid is not None
    project_uuid = str(load_project_context(root).project_uuid)
    manifest = ExternalWorkRunManifest(
        origin_project_uuid=project_uuid,
        origin_task_uuid=task.task_uuid,
        implementation_run=str(started["run_id"]),
        started_at="2025-01-01T11:00:00Z",
        updated_at="2025-01-01T11:00:00Z",
    )
    save_external_work_run(root, manifest)
    save_external_work_run(root, manifest)
    target_uuid = str(uuid7())
    fingerprint = "sha256:" + "b" * 64
    resolution = ExternalWorkTargetResolution(
        target_project_uuid=target_uuid,
        project_name="unavailable-target",
        origin_project_uuid=project_uuid,
        origin_task_uuid=task.task_uuid,
        origin_task_id=task.id,
        implementation_run=str(started["run_id"]),
        baseline_fingerprint=fingerprint,
        current_fingerprint=fingerprint,
        actor=ActorRef(actor_type="user", actor_name="Operator"),
        resolved_at="2025-01-01T11:00:00+00:00",
        reason="No work from this run was performed in the target.",
    )
    target = ExternalWorkTargetBaseline(
        target_project_uuid=target_uuid,
        target_locator="../unavailable-target",
        project_name="unavailable-target",
        source="discovered",
        snapshot={"format": "worktree-content:v1"},
        finalization_state="not-in-scope",
        resolution=resolution,
    )
    save_external_work_run(root, replace(manifest, targets=(target,)))

    payload = dashboard(root, ref=task_id)
    external = payload["external_work"]
    assert isinstance(external, dict)
    assert external["origin_runs"][0]["targets"][0]["target_project_uuid"] == (
        target.target_project_uuid
    )
    assert external["origin_runs"][0]["targets"][0]["resolution"] == (
        resolution.to_dict()
    )

    report = render_task_report_markdown(
        build_task_report_payload(
            root,
            task_id,
            options=TaskReportOptions(sections=("external-work",)),
        )
    )
    assert "## External Work" in report
    assert "unavailable-target: not-in-scope" in report
    assert "No work from this run was performed in the target." in report
    local_record = _record(
        target_uuid=project_uuid,
        origin_uuid=str(uuid7()),
        title="Local target history",
    )
    save_external_work(root, local_record)
    handoff = render_handoff(root, task_id, mode="implementation")
    assert isinstance(handoff, str)
    assert local_record.external_work_id in handoff
    assert "Local external work" in handoff
    assert "Operator" in handoff
    assert "No work from this run was performed in the target." in handoff
    assert not (tmp_path / "unavailable-target").exists()


def test_release_projection_windows_external_work_without_duplicate_counts(
    tmp_path: Path,
) -> None:
    root = tmp_path / "project"
    init_workspace(root)
    task_ids = [
        create_done_task(root, title=f"Task {number}", slug=f"task-{number}")
        for number in range(1, 4)
    ]
    releases = (
        ReleaseRecord(
            version="v1",
            boundary_task_id=task_ids[0],
            created_at="2025-01-01T10:00:00Z",
        ),
        ReleaseRecord(
            version="v2",
            boundary_task_id=task_ids[1],
            previous_version="v1",
            created_at="2025-01-01T13:00:00Z",
        ),
        ReleaseRecord(
            version="v3",
            boundary_task_id=task_ids[2],
            previous_version="v2",
            created_at="2025-01-01T15:00:00Z",
        ),
    )
    for release in releases:
        save_release(root, release)

    target_uuid = str(load_project_context(root).project_uuid)
    origin_uuid = str(uuid7())
    first = _record(
        target_uuid=target_uuid,
        origin_uuid=origin_uuid,
        title="Included in v2",
        finished_at="2025-01-01T12:00:00Z",
    )
    second = _record(
        target_uuid=target_uuid,
        origin_uuid=origin_uuid,
        title="Included in v3",
        finished_at="2025-01-01T14:00:00Z",
    )
    incomplete = _record(
        target_uuid=target_uuid,
        origin_uuid=origin_uuid,
        title="Incomplete target work",
        finished_at="2025-01-01T12:30:00Z",
        status="incomplete",
    )
    for record in (first, second, incomplete):
        save_external_work(root, record)

    excluded_target_uuid = str(uuid7())
    origin_task_uuid = str(uuid7())
    fingerprint = "sha256:" + "c" * 64
    resolution = ExternalWorkTargetResolution(
        target_project_uuid=excluded_target_uuid,
        project_name="excluded-target",
        origin_project_uuid=target_uuid,
        origin_task_uuid=origin_task_uuid,
        origin_task_id=task_ids[0],
        implementation_run="run-excluded-target",
        baseline_fingerprint=fingerprint,
        current_fingerprint=fingerprint,
        actor=ActorRef(actor_type="user", actor_name="Operator"),
        resolved_at="2025-01-01T12:15:00+00:00",
        reason="No work from this run was performed in the target.",
    )
    excluded_target = ExternalWorkTargetBaseline(
        target_project_uuid=excluded_target_uuid,
        target_locator="../excluded-target",
        project_name="excluded-target",
        source="discovered",
        snapshot={"format": "worktree-content:v1"},
        finalization_state="not-in-scope",
        resolution=resolution,
    )
    save_external_work_run(
        root,
        ExternalWorkRunManifest(
            origin_project_uuid=target_uuid,
            origin_task_uuid=origin_task_uuid,
            implementation_run="run-excluded-target",
            started_at="2025-01-01T12:15:00Z",
            updated_at="2025-01-01T12:15:00Z",
            targets=(excluded_target,),
        ),
    )
    v2 = release_work_history(root, "v2")
    v3 = release_work_history(root, "v3")
    assert v2["counts"] == {"tasks": 1, "external_work": 1, "total": 2}
    assert v3["counts"] == {"tasks": 1, "external_work": 1, "total": 2}
    v2_external = [item for item in v2["items"] if item["kind"] == "external_work"]
    v3_external = [item for item in v3["items"] if item["kind"] == "external_work"]
    assert [item["id"] for item in v2_external] == [first.external_work_id]
    assert [item["id"] for item in v3_external] == [second.external_work_id]
    shown = show_release(root, "v2")
    assert shown["work_projection"]["counts"] == v2["counts"]


def test_project_archive_preserves_external_records_and_artifact_bytes(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source"
    project_uuid = str(uuid7())
    init_canonical_project_state(
        source,
        project_name="portable-target",
        project_uuid=project_uuid,
        data_storage="project",
    )
    subprocess.run(["git", "init", "-q", source.as_posix()], check=True)
    record = _record(target_uuid=project_uuid, origin_uuid=str(uuid7()))
    save_external_work(source, record)
    artifact = write_external_work_artifact(
        source, record.external_work_id, "baseline-0001", "exact baseline evidence\n"
    )
    save_external_work(source, replace(record, baseline_ref=artifact.ref))
    origin_task_uuid = str(uuid7())
    resolved_target_uuid = str(uuid7())
    fingerprint = "sha256:" + "a" * 64
    resolution = ExternalWorkTargetResolution(
        target_project_uuid=resolved_target_uuid,
        project_name="unavailable-target",
        origin_project_uuid=project_uuid,
        origin_task_uuid=origin_task_uuid,
        origin_task_id="task-0001",
        implementation_run="run-portable-1",
        baseline_fingerprint=fingerprint,
        current_fingerprint=fingerprint,
        actor=ActorRef(actor_type="user", actor_name="Operator"),
        resolved_at="2025-01-01T11:00:00+00:00",
        reason="No work from this run was performed in the target.",
    )
    resolved_target = ExternalWorkTargetBaseline(
        target_project_uuid=resolved_target_uuid,
        target_locator="../unavailable-target",
        project_name="unavailable-target",
        source="discovered",
        snapshot={"format": "worktree-content:v1"},
        finalization_state="not-in-scope",
        resolution=resolution,
    )
    run_manifest = ExternalWorkRunManifest(
        origin_project_uuid=project_uuid,
        origin_task_uuid=origin_task_uuid,
        implementation_run="run-portable-1",
        started_at="2025-01-01T11:00:00Z",
        updated_at="2025-01-01T11:00:00Z",
        targets=(resolved_target,),
    )
    save_external_work_run(source, run_manifest)
    reindex_result = reindex(source)
    assert reindex_result["kind"] == "taskledger_reindex"
    assert list_external_work(source)[0].external_work_id == record.external_work_id
    sync_paths = git_sync_paths(source)
    data_mount = Path(str(sync_paths["storage_path"]))
    assert external_work_root(source).is_relative_to(data_mount)

    archive = tmp_path / "project.tar.gz"
    from taskledger.exchange import import_project_archive, write_project_archive

    write_project_archive(source, output_path=archive)
    destination = tmp_path / "destination"
    init_canonical_project_state(
        destination,
        project_name="portable-target-copy",
        project_uuid=project_uuid,
        data_storage="project",
    )
    import_project_archive(destination, source_path=archive)

    imported = list_external_work(destination)
    assert len(imported) == 1
    assert imported[0].baseline_ref == artifact.ref
    assert (
        read_external_work_artifact(destination, artifact.ref)
        == "exact baseline evidence\n"
    )
    imported_runs = list_external_work_runs(destination)
    assert len(imported_runs) == 1
    assert imported_runs[0].implementation_run == "run-portable-1"
    assert imported_runs[0].targets[0].resolution == resolution
    assert imported_runs[0].targets[0].finalization_state == "not-in-scope"
