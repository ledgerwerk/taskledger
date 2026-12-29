from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from taskledger.domain.external_work import (
    ExternalWorkOrigin,
    ExternalWorkRecord,
    ExternalWorkRunManifest,
    ExternalWorkTargetBaseline,
)
from taskledger.ids import uuid7
from taskledger.services.doctor import inspect_project
from taskledger.services.doctor_checks.external_work import (
    external_work_integrity_diagnostics,
)
from taskledger.storage.external_work import (
    external_work_root,
    save_external_work,
    save_external_work_run,
)
from taskledger.storage.frontmatter import write_markdown_front_matter
from taskledger.storage.project_context import load_project_context
from tests.support.project import ensure_project_layout


def _workspace(root: Path) -> str:
    ensure_project_layout(root)
    project_uuid = load_project_context(root).project_uuid
    assert project_uuid is not None
    return project_uuid


def _record(target_project_uuid: str, *, baseline_ref: str | None = None):
    return ExternalWorkRecord(
        external_work_id=str(uuid7()),
        origin=ExternalWorkOrigin(
            project_uuid=str(uuid7()),
            task_uuid=str(uuid7()),
            implementation_run="run-0001",
            project_name="origin",
            task_title="External work",
            task_alias="task-0001",
        ),
        target_project_uuid=target_project_uuid,
        status="open",
        started_at="2026-12-29T12:00:00Z",
        updated_at="2026-12-29T12:00:00Z",
        baseline_ref=baseline_ref,
    )


def test_doctor_reports_duplicate_identity_and_missing_artifact(tmp_path: Path) -> None:
    project_uuid = _workspace(tmp_path)
    record = _record(
        project_uuid,
        baseline_ref=f"external-work/artifacts/{uuid7()}/missing.log",
    )
    save_external_work(tmp_path, record)
    duplicate = replace(record, external_work_id=str(uuid7()))
    records_dir = external_work_root(tmp_path) / "records"
    write_markdown_front_matter(
        records_dir / f"{duplicate.external_work_id}.md", duplicate.to_dict(), ""
    )

    diagnostics = external_work_integrity_diagnostics(tmp_path)
    codes = {item["code"] for item in diagnostics}
    assert "EXTERNAL_WORK_DUPLICATE_IDENTITY" in codes
    assert "EXTERNAL_WORK_ARTIFACT_MISSING" in codes

    result = inspect_project(tmp_path)
    assert any(
        item.get("code") == "EXTERNAL_WORK_DUPLICATE_IDENTITY"
        for item in result["diagnostics"]
    )


def test_doctor_reports_malformed_external_record(tmp_path: Path) -> None:
    _workspace(tmp_path)
    records_dir = external_work_root(tmp_path) / "records"
    records_dir.mkdir(parents=True, exist_ok=True)
    (records_dir / f"{uuid7()}.md").write_text(
        "---\nobject_type: external_work\nschema_version: [\n---\n",
        encoding="utf-8",
    )

    diagnostics = external_work_integrity_diagnostics(tmp_path)

    assert diagnostics[0]["code"] == "EXTERNAL_WORK_RECORD_INVALID"
    result = inspect_project(tmp_path)
    assert any(
        item.get("code") == "EXTERNAL_WORK_RECORD_INVALID"
        for item in result["diagnostics"]
    )


def test_doctor_reports_pending_manifest_without_probing_target(
    tmp_path: Path,
) -> None:
    project_uuid = _workspace(tmp_path)
    target = ExternalWorkTargetBaseline(
        target_project_uuid=str(uuid7()),
        target_locator="../unavailable-target",
        project_name="unavailable-target",
        source="explicit",
        snapshot={
            "format": "worktree-content:v1",
            "git_commit": None,
            "dirty": True,
            "content_hash": "sha256:test",
            "paths_hash": "sha256:test",
            "entry_count": 0,
            "captured_at": "2026-12-29T12:00:00Z",
            "entries": [],
        },
    )
    manifest = ExternalWorkRunManifest(
        origin_project_uuid=project_uuid,
        origin_task_uuid=str(uuid7()),
        implementation_run="run-0002",
        started_at="2026-12-29T12:00:00Z",
        updated_at="2026-12-29T12:00:00Z",
        targets=(target,),
    )
    save_external_work_run(tmp_path, manifest)

    diagnostics = external_work_integrity_diagnostics(tmp_path)

    assert [item["code"] for item in diagnostics] == [
        "EXTERNAL_WORK_FINALIZATION_PENDING"
    ]
