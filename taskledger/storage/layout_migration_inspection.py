"""Read-only discovery and classification for Taskledger storage migration."""

from __future__ import annotations

import os
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from taskledger.errors import LaunchError
from taskledger.storage.layout_migration_common import (
    MigrationCopyItem,
    MigrationIssue,
    MigrationSourceKind,
    TaskledgerMigrationInspection,
    _authoritative_files,
    _copy_items,
    _file_count,
    _inspect_active_target_layout,
    _is_legacy_sibling_root,
    _issue,
    _legacy_task_id_fields,
    _manifest_document,
    _old_registration,
    _target_registration,
    _target_roots,
    _task_count,
    _task_fingerprints,
    _tree_fingerprint,
)
from taskledger.storage.project_binding import read_project_binding
from taskledger.storage.task_layout import TaskDirectoryLayoutInspection


@dataclass(slots=True)
class _MigrationInspectionContext:
    root: Path
    sibling_root: Path
    marker: Path
    issues: list[MigrationIssue]
    checkout_id: str | None
    manifest_path: Path
    canonical_uuid: str | None
    legacy_uuid: str | None
    current_registration: Mapping[str, object] | None
    legacy_configs: list[tuple[Path, dict[str, object]]]
    selected_uuid: str | None
    identity_transition: str
    target_data: Path
    target_indexes: Path
    target_registration: Mapping[str, object]


@dataclass(slots=True)
class _MigrationSourceSelection:
    data_root: Path | None
    source_kind: MigrationSourceKind
    source_reason: str | None
    candidates: list[dict[str, object]]


def _inspect_migration_context(  # noqa: C901
    start: Path,
    *,
    source_checkout: str | None,
    source_checkout_id: str | None,
    source_data_root: Path | None,
    environ: Mapping[str, str] | None,
    project_uuid: str | None,
    sibling_ledger_root: Path | None,
    create_sibling_store: bool,
    adopt_sibling_store: bool,
) -> _MigrationInspectionContext:
    root = start.expanduser().resolve()
    sibling_root, marker = _target_roots(root, sibling_ledger_root)
    issues: list[MigrationIssue] = []
    if environ is None:
        environ = os.environ
    if environ.get("LEDGER_WORKSPACE_ROOT"):
        issues.append(
            _issue(
                "blocker",
                "WORKSPACE_ENV_OVERRIDE",
                "LEDGER_WORKSPACE_ROOT overrides sibling-ledger resolution.",
                "Unset LEDGER_WORKSPACE_ROOT before applying.",
            )
        )
    checkout_id = source_checkout_id or source_checkout
    if checkout_id is not None and ("/" in checkout_id or "\\\\" in checkout_id):
        raise LaunchError(
            "--source-checkout-id accepts a checkout identifier, not a path.",
            code="EXPLICIT_SOURCE_INVALID",
        )
    manifest_path = root / ".ledger" / "ledger.toml"
    canonical_uuid: str | None = None
    legacy_uuid: str | None = None
    current_registration: Mapping[str, object] | None = None
    manifest_doc: dict[str, object] = {}
    if manifest_path.is_file():
        try:
            manifest_doc = _manifest_document(manifest_path)
            project = manifest_doc.get("project")
            if isinstance(project, Mapping) and isinstance(project.get("uuid"), str):
                canonical_uuid = str(uuid.UUID(project["uuid"]))
            current_registration = _old_registration(manifest_doc)
        except (LaunchError, ValueError) as exc:
            issues.append(
                _issue(
                    "blocker",
                    "CANONICAL_MANIFEST_INVALID",
                    f"Cannot read canonical Ledger manifest {manifest_path}: {exc}",
                    "Repair the canonical manifest before migrating.",
                    details={"path": str(manifest_path)},
                )
            )
    legacy_configs: list[tuple[Path, dict[str, object]]] = []
    for config_path in (root / ".taskledger.toml", root / "taskledger.toml"):
        if not config_path.is_file():
            continue
        try:
            config_doc = _manifest_document(config_path)
        except LaunchError as exc:
            issues.append(_issue("blocker", "LEGACY_CONFIG_INVALID", str(exc)))
            continue
        legacy_configs.append((config_path, config_doc))
        raw_uuid = config_doc.get("project_uuid")
        if legacy_uuid is None and isinstance(raw_uuid, str):
            try:
                legacy_uuid = str(uuid.UUID(raw_uuid))
            except ValueError:
                issues.append(
                    _issue(
                        "blocker",
                        "LEGACY_UUID_INVALID",
                        f"Legacy Taskledger config has an invalid UUID: {config_path}",
                        details={"path": str(config_path)},
                    )
                )
    selected_uuid = canonical_uuid or legacy_uuid
    identity_transition = "none"
    if (
        canonical_uuid is not None
        and legacy_uuid is not None
        and canonical_uuid != legacy_uuid
    ):
        identity_transition = "adopt-canonical"
    elif canonical_uuid is None and legacy_uuid is not None:
        identity_transition = "legacy-only"
    if project_uuid is not None:
        try:
            requested_uuid = str(uuid.UUID(project_uuid))
        except ValueError as exc:
            raise LaunchError(
                f"Invalid migration project UUID {project_uuid!r}.",
                code="EXPLICIT_PROJECT_UUID_CONFLICT",
            ) from exc
        if canonical_uuid is not None and requested_uuid != canonical_uuid:
            issues.append(
                _issue(
                    "blocker",
                    "EXPLICIT_PROJECT_UUID_CONFLICT",
                    "Requested migration UUID differs from the canonical project UUID.",
                    "Use the canonical UUID or repair the manifest explicitly.",
                    details={
                        "canonical_uuid": canonical_uuid,
                        "requested_uuid": requested_uuid,
                    },
                )
            )
        selected_uuid = requested_uuid
        identity_transition = "explicit"
    if selected_uuid is None:
        issues.append(
            _issue(
                "blocker",
                "PROJECT_UUID_MISSING",
                "Legacy Taskledger config has no stable project UUID.",
                "Run `taskledger repair project-identity --apply`.",
                details={
                    "config_paths": [str(path) for path, _ in legacy_configs],
                },
            )
        )
        target_data = sibling_root / "taskledger" / "unresolved" / "data"
        target_indexes = sibling_root / "taskledger" / "unresolved" / "indexes"
        target_registration = _target_registration(None)
    else:
        target_data = sibling_root / "taskledger" / selected_uuid / "data"
        target_indexes = sibling_root / "taskledger" / selected_uuid / "indexes"
        target_registration = _target_registration(selected_uuid)
    if not sibling_root.exists() and create_sibling_store:
        issues.append(
            _issue(
                "info",
                "SIBLING_ROOT_WILL_BE_CREATED",
                f"Sibling root will be created during apply: {sibling_root}",
                "Use --dry-run to inspect without creating it.",
                details={"path": str(sibling_root)},
            )
        )
    elif not sibling_root.exists():
        issues.append(
            _issue(
                "blocker",
                "SIBLING_ROOT_MISSING",
                f"Sibling root is missing: {sibling_root}",
                "Use --create-sibling-store when applying.",
                details={"path": str(sibling_root)},
            )
        )
    elif sibling_root.is_symlink() or not sibling_root.is_dir():
        issues.append(
            _issue(
                "blocker",
                "SIBLING_ROOT_INVALID",
                f"Sibling root is not a regular directory: {sibling_root}",
                details={"path": str(sibling_root)},
            )
        )
    elif not marker.is_file():
        # Check if this is a recognizable legacy sibling root
        is_legacy_adoptable = _is_legacy_sibling_root(sibling_root)
        if is_legacy_adoptable and adopt_sibling_store:
            issues.append(
                _issue(
                    "info",
                    "SIBLING_ROOT_LEGACY_ADOPTABLE",
                    f"Sibling root has legacy data: {sibling_root}",
                    "Marker will be created during apply.",
                    details={"path": str(sibling_root)},
                )
            )
        elif is_legacy_adoptable:
            issues.append(
                _issue(
                    "blocker",
                    "SIBLING_ROOT_LEGACY_ADOPTABLE",
                    f"Sibling root contains legacy data without marker: {sibling_root}",
                    "Use --adopt-sibling-store when applying.",
                    details={"path": str(sibling_root)},
                )
            )
        else:
            issues.append(
                _issue(
                    "blocker",
                    "SIBLING_ROOT_UNMARKED",
                    f"Sibling root exists without required marker {marker}.",
                    "Use --create-sibling-store when applying.",
                    details={"path": str(marker)},
                )
            )
    return _MigrationInspectionContext(
        root=root,
        sibling_root=sibling_root,
        marker=marker,
        issues=issues,
        checkout_id=checkout_id,
        manifest_path=manifest_path,
        canonical_uuid=canonical_uuid,
        legacy_uuid=legacy_uuid,
        current_registration=current_registration,
        legacy_configs=legacy_configs,
        selected_uuid=selected_uuid,
        identity_transition=identity_transition,
        target_data=target_data,
        target_indexes=target_indexes,
        target_registration=target_registration,
    )


def _select_migration_source(  # noqa: C901
    context: _MigrationInspectionContext,
    source_data_root: Path | None,
) -> _MigrationSourceSelection:
    root = context.root
    sibling_root = context.sibling_root
    issues = context.issues
    manifest_path = context.manifest_path
    legacy_configs = context.legacy_configs
    legacy_uuid = context.legacy_uuid
    current_registration = context.current_registration
    canonical_uuid = context.canonical_uuid
    target_data = context.target_data
    target_registration = context.target_registration
    candidates: list[dict[str, object]] = []
    candidate_paths: set[Path] = set()
    candidate_priority: dict[Path, int] = {}

    def add_candidate(
        kind: str,
        path: Path,
        reason: str,
        candidate_uuid: str | None = None,
        priority: int = 50,
    ) -> None:
        resolved = path.expanduser().resolve(strict=False)
        if (
            resolved == target_data
            or target_data.is_relative_to(resolved)
            or resolved in candidate_paths
        ):
            return
        candidate_paths.add(resolved)
        candidate_priority[resolved] = priority
        exists = resolved.is_dir()
        candidates.append(
            {
                "kind": kind,
                "path": str(resolved),
                "exists": exists,
                "project_uuid": candidate_uuid,
                "binding_status": "unknown",
                "storage_status": "present" if exists else "missing",
                "task_count": _task_count(resolved) if exists else 0,
                "file_count": _file_count(resolved) if exists else 0,
                "fingerprint": _tree_fingerprint(resolved) if exists else None,
                "reason": reason,
                "selected_reason": None,
            }
        )

    if source_data_root is not None:
        add_candidate(
            "explicit-source",
            source_data_root,
            "explicit source-data-root",
            legacy_uuid,
            0,
        )
        if not source_data_root.expanduser().resolve(strict=False).is_dir():
            issues.append(
                _issue(
                    "blocker",
                    "EXPLICIT_SOURCE_INVALID",
                    "Explicit source data root is missing or invalid: "
                    f"{source_data_root}",
                    "Pass an existing Taskledger data root to --source-data-root.",
                    details={"path": str(source_data_root)},
                )
            )
    for config_path, config_doc in legacy_configs:
        raw_path = config_doc.get("taskledger_dir")
        if not isinstance(raw_path, str) or not raw_path.strip():
            continue
        configured = Path(os.path.expandvars(raw_path)).expanduser()
        if not configured.is_absolute():
            configured = config_path.parent / configured
        configured = configured.resolve(strict=False)
        add_candidate(
            "legacy-arbitrary-external"
            if not configured.is_relative_to(root)
            else "legacy-config-external",
            configured,
            "configured legacy source",
            legacy_uuid,
            10,
        )
        if not configured.is_dir():
            issues.append(
                _issue(
                    "warning",
                    "LEGACY_CONFIG_PATH_STALE",
                    f"{config_path} points to missing legacy data: {configured}",
                    "The migration will use a unique UUID-bound source if one exists.",
                    details={"config_path": str(config_path), "path": str(configured)},
                )
            )
    add_candidate(
        "legacy-local", root / ".taskledger", "legacy local storage", legacy_uuid, 30
    )
    if legacy_uuid is not None:
        uuid_data = sibling_root / "taskledger" / legacy_uuid / "data"
        add_candidate(
            "legacy-uuid-sibling",
            uuid_data,
            "legacy UUID sibling store",
            legacy_uuid,
            20,
        )
        if not uuid_data.is_dir():
            add_candidate(
                "legacy-uuid-sibling",
                sibling_root / "taskledger" / legacy_uuid,
                "legacy UUID sibling store",
                legacy_uuid,
                21,
            )
    add_candidate(
        "direct-sibling-old-schema",
        sibling_root / "task" / "taskledger",
        "direct sibling old-schema path",
        legacy_uuid,
        40,
    )
    viable = [
        candidate
        for candidate in candidates
        if candidate["exists"] is True
        and isinstance(candidate["file_count"], int)
        and candidate["file_count"] > 0
    ]
    viable.sort(
        key=lambda candidate: (
            int(candidate_priority[Path(str(candidate["path"]))]),
            str(candidate["path"]),
        )
    )
    selected: dict[str, object] | None = viable[0] if viable else None
    if len(viable) > 1:
        fingerprints = {candidate["fingerprint"] for candidate in viable}
        if len(fingerprints) > 1:
            if source_data_root is not None:
                # Explicit source overrides ambiguity
                issues.append(
                    _issue(
                        "info",
                        "EXPLICIT_SOURCE_OVERRIDES_OTHER_CANDIDATES",
                        "Explicit source-data-root overrides other candidates.",
                        "Other candidates remain visible but are not selected.",
                        details={
                            "selected": str(source_data_root),
                            "candidate_count": len(viable),
                        },
                    )
                )
            else:
                issues.append(
                    _issue(
                        "blocker",
                        "MIGRATION_SOURCE_AMBIGUOUS",
                        "Multiple non-identical source candidates found.",
                        "Use --source-data-root to select one source after ",
                        "inspecting all candidates.",
                        details={"candidates": viable},
                    )
                )
    if selected is not None:
        selected["selected_reason"] = selected["reason"]
    source_data = Path(str(selected["path"])) if selected is not None else None
    source_kind = cast(
        MigrationSourceKind,
        str(selected["kind"]) if selected is not None else "uninitialized",
    )
    source_reason = str(selected["reason"]) if selected is not None else None
    if selected is None and current_registration is None:
        issues.append(
            _issue(
                "blocker",
                "MIGRATION_SOURCE_NOT_FOUND",
                "No legacy Taskledger source data was found.",
                "Pass --source-data-root or restore the legacy source "
                "before migrating.",
                details={"candidates": candidates},
            )
        )
    elif selected is not None and selected["kind"] == "legacy-uuid-sibling":
        for candidate in candidates:
            if (
                candidate["kind"] == "legacy-config-external"
                and not candidate["exists"]
            ):
                break
        else:
            issues.append(
                _issue(
                    "info",
                    "LEGACY_UUID_ADOPTED",
                    "The canonical project UUID will replace the legacy storage UUID.",
                    details={
                        "canonical_uuid": canonical_uuid,
                        "legacy_uuid": legacy_uuid,
                    },
                )
            )
    if (
        canonical_uuid is not None
        and legacy_uuid is not None
        and canonical_uuid != legacy_uuid
    ):
        issues.append(
            _issue(
                "info",
                "LEGACY_UUID_ADOPTED",
                f"Legacy UUID {legacy_uuid} identifies the source; canonical "
                f"UUID {canonical_uuid} remains authoritative.",
                details={"canonical_uuid": canonical_uuid, "legacy_uuid": legacy_uuid},
            )
        )
    if current_registration is None and source_data is not None:
        issues.append(
            _issue(
                "info",
                "TASKLEDGER_REGISTRATION_MISSING",
                "Taskledger is not registered in the canonical manifest; "
                "apply will add it.",
                "Do not add the registration manually; let migration apply it "
                "after verification.",
                details={"manifest": str(manifest_path)},
            )
        )
    if current_registration is not None and current_registration != target_registration:
        issues.append(
            _issue(
                "warning",
                "TASKLEDGER_REGISTRATION_WILL_BE_REPLACED",
                "The existing Taskledger registration will be replaced with "
                "the canonical registration.",
                details={"manifest": str(manifest_path)},
            )
        )
    return _MigrationSourceSelection(
        data_root=source_data,
        source_kind=source_kind,
        source_reason=source_reason,
        candidates=candidates,
    )


def _classify_migration_target(
    *,
    target_data: Path,
    source_data: Path | None,
    selected_uuid: str | None,
    source_kind: MigrationSourceKind,
    issues: list[MigrationIssue],
) -> tuple[str, MigrationSourceKind]:
    target_classification = "ABSENT"
    target_binding = None
    if target_data.exists() and not target_data.is_dir():
        target_classification = "INVALID"
        issues.append(
            _issue(
                "blocker",
                "TARGET_DATA_INVALID",
                f"Target data root is not a directory: {target_data}",
                details={"path": str(target_data)},
            )
        )
    elif target_data.is_dir():
        try:
            target_binding = read_project_binding(target_data)
        except LaunchError as exc:
            target_classification = "INVALID"
            issues.append(
                _issue(
                    "blocker",
                    "TARGET_DATA_BINDING_INVALID",
                    str(exc),
                    "Back up the target before repairing its binding.",
                    details={"path": str(target_data)},
                )
            )
        authoritative = _authoritative_files(target_data)
        if target_binding is not None and (
            target_binding.project_uuid != selected_uuid
            or target_binding.ledger != "taskledger"
            or target_binding.mount != "data"
        ):
            target_classification = "FOREIGN_BOUND"
            details = {
                "path": str(target_data),
                "actual_uuid": target_binding.project_uuid,
                "expected_uuid": selected_uuid,
            }
            issues.append(
                _issue(
                    "blocker",
                    "BINDING_UUID_MISMATCH",
                    f"Target binding belongs to {target_binding.project_uuid}; "
                    f"expected {selected_uuid}.",
                    "Use a separate destination or resolve the foreign binding "
                    "explicitly.",
                    details=details,
                )
            )
            issues.append(
                _issue(
                    "blocker",
                    "FOREIGN_TARGET",
                    "The target is bound to a different project or mount.",
                    "Use a separate destination or resolve the foreign binding "
                    "explicitly.",
                    details=details,
                )
            )
        elif (
            source_data is not None
            and target_binding is not None
            and _task_count(source_data) == 0
            and _task_count(target_data) == 0
        ):
            target_classification = "IDENTICAL_SOURCE"
        elif (
            source_data is None
            and target_binding is not None
            and target_binding.project_uuid == selected_uuid
            and target_binding.ledger == "taskledger"
            and target_binding.mount == "data"
            and (target_data / "state.toml").is_file()
            and (target_data / "storage.yaml").is_file()
        ):
            source_kind = "canonical-0.4-sibling"
            target_classification = "COMPLETE_CANONICAL"
        elif authoritative:
            source_tasks = _task_fingerprints(source_data)
            target_tasks = _task_fingerprints(target_data)
            conflicts = sorted(
                task_id
                for task_id in set(source_tasks) & set(target_tasks)
                if source_tasks[task_id] != target_tasks[task_id]
            )
            if conflicts:
                target_classification = "AUTHORITATIVE_DATA_CONFLICT"
                issues.append(
                    _issue(
                        "blocker",
                        "SOURCE_TARGET_SPLIT_BRAIN",
                        "Source and target contain different authoritative "
                        "Taskledger records.",
                        "Back up both datasets and reconcile the conflicting "
                        "records before applying.",
                        details={
                            "conflicting_task_ids": conflicts,
                            "source": str(source_data) if source_data else None,
                            "target": str(target_data),
                        },
                    )
                )
            elif source_data is not None and _tree_fingerprint(
                source_data
            ) == _tree_fingerprint(target_data):
                target_classification = "IDENTICAL_SOURCE"
            else:
                target_classification = "AUTHORITATIVE_DATA_CONFLICT"
                issues.append(
                    _issue(
                        "blocker",
                        "TARGET_AUTHORITATIVE_DATA_PRESENT",
                        "The target contains authoritative Taskledger data that "
                        "is not identical to the source.",
                        "Reconcile the datasets explicitly; migration does not "
                        "merge task trees.",
                        details={
                            "path": str(target_data),
                            "authoritative_files": len(authoritative),
                        },
                    )
                )
        elif any(target_data.iterdir()):
            target_classification = "METADATA_ONLY_REPAIRABLE"
            issues.append(
                _issue(
                    "info",
                    "TARGET_METADATA_ONLY",
                    "The target contains only replaceable migration metadata.",
                    "The target will be backed up and replaced atomically "
                    "during apply.",
                    details={"path": str(target_data)},
                )
            )
        else:
            target_classification = "EMPTY"
        if target_classification in {
            "AUTHORITATIVE_DATA_CONFLICT",
            "FOREIGN_BOUND",
            "INVALID",
        }:
            pass
        elif target_data.exists() and (
            target_binding is not None
            or target_classification == "METADATA_ONLY_REPAIRABLE"
        ):
            for name, code in (
                ("state.toml", "TARGET_STATE_MISSING"),
                ("storage.yaml", "TARGET_STORAGE_META_MISSING"),
            ):
                if not (target_data / name).exists():
                    issues.append(
                        _issue(
                            "warning",
                            code,
                            f"Target data root has no {name}: {target_data}",
                            "The migration will recreate canonical metadata after "
                            "the mount is installed.",
                            details={
                                "target_data_root": str(target_data),
                                "missing_path": str(target_data / name),
                            },
                        )
                    )
    return target_classification, source_kind


def _inspect_migration_phases(
    start: Path,
    *,
    source_checkout: str | None = None,
    source_checkout_id: str | None = None,
    source_data_root: Path | None = None,
    environ: Mapping[str, str] | None = None,
    project_uuid: str | None = None,
    sibling_ledger_root: Path | None = None,
    create_sibling_store: bool = False,
    adopt_sibling_store: bool = False,
) -> TaskledgerMigrationInspection:
    context = _inspect_migration_context(
        start,
        source_checkout=source_checkout,
        source_checkout_id=source_checkout_id,
        source_data_root=source_data_root,
        environ=environ,
        project_uuid=project_uuid,
        sibling_ledger_root=sibling_ledger_root,
        create_sibling_store=create_sibling_store,
        adopt_sibling_store=adopt_sibling_store,
    )
    root = context.root
    sibling_root = context.sibling_root
    marker = context.marker
    issues = context.issues
    checkout_id = context.checkout_id
    canonical_uuid = context.canonical_uuid
    legacy_uuid = context.legacy_uuid
    current_registration = context.current_registration
    selected_uuid = context.selected_uuid
    identity_transition = context.identity_transition
    target_data = context.target_data
    target_indexes = context.target_indexes
    target_registration = context.target_registration
    source_selection = _select_migration_source(context, source_data_root)
    source_data = source_selection.data_root
    source_kind = source_selection.source_kind
    source_reason = source_selection.source_reason
    candidates = source_selection.candidates
    target_classification, source_kind = _classify_migration_target(
        target_data=target_data,
        source_data=source_data,
        selected_uuid=selected_uuid,
        source_kind=source_kind,
        issues=issues,
    )
    source_logs = source_data
    legacy_next_task_number: int | None = None
    derived_next_task_id: str | None = None
    tombstones_required: tuple[str, ...] = ()
    try:
        legacy_next_task_number, derived_next_task_id, tombstones_required = (
            _legacy_task_id_fields(source_data, root)
        )
    except LaunchError as exc:
        issues.append(_issue("blocker", "MALFORMED_LEGACY_COUNTER", str(exc)))
    items: list[MigrationCopyItem] = []
    if source_data is not None and target_classification not in {
        "AUTHORITATIVE_DATA_CONFLICT",
        "FOREIGN_BOUND",
        "INVALID",
        "IDENTICAL_SOURCE",
    }:
        items = _copy_items(source_data, source_logs, target_data)
    # Check for valid completion receipt
    internal_layout: TaskDirectoryLayoutInspection | None = None
    internal_layout_status = "not_inspected"
    if target_classification in {"IDENTICAL_SOURCE", "COMPLETE_CANONICAL"}:
        (
            internal_layout,
            internal_layout_status,
            internal_layout_issue,
        ) = _inspect_active_target_layout(root, target_data, current_registration)
        if internal_layout_issue is not None:
            issues.append(internal_layout_issue)
    topology_current = (
        target_classification in {"IDENTICAL_SOURCE", "COMPLETE_CANONICAL"}
        and current_registration is not None
    )
    internal_current = internal_layout_status == "current"
    migration_required = not (topology_current and internal_current)
    ready = not any(issue.severity == "blocker" for issue in issues) and (
        source_data is not None or target_classification == "COMPLETE_CANONICAL"
    )
    return TaskledgerMigrationInspection(
        project_root=root,
        project_uuid=selected_uuid,
        source_kind=source_kind,
        source_data_root=source_data,
        source_logs_root=source_logs,
        source_checkout_id=checkout_id,
        target_data_root=target_data,
        target_indexes_root=target_indexes,
        sibling_root=sibling_root,
        sibling_marker=marker,
        binding_path=target_data / ".ledger-project.toml",
        current_registration=current_registration,
        target_registration=target_registration,
        copy_items=tuple(items),
        issues=tuple(issues),
        legacy_next_task_number=legacy_next_task_number,
        derived_next_task_id=derived_next_task_id,
        tombstones_required=tombstones_required,
        ready=ready,
        migration_required=migration_required,
        canonical_project_uuid=canonical_uuid,
        legacy_project_uuid=legacy_uuid,
        identity_transition=identity_transition,
        source_selection_reason=source_reason,
        source_candidates=tuple(candidates),
        target_classification=target_classification,
        internal_layout=internal_layout,
        internal_layout_status=internal_layout_status,
        would_create_sibling_store=create_sibling_store and not sibling_root.exists(),
        request_source_data_root=source_data_root,
        request_sibling_ledger_root=sibling_ledger_root,
        request_create_sibling_store=create_sibling_store,
        request_adopt_sibling_store=adopt_sibling_store,
    )


def inspect_migration(
    start: Path,
    *,
    source_checkout: str | None = None,
    source_checkout_id: str | None = None,
    source_data_root: Path | None = None,
    environ: Mapping[str, str] | None = None,
    project_uuid: str | None = None,
    sibling_ledger_root: Path | None = None,
    create_sibling_store: bool = False,
    adopt_sibling_store: bool = False,
) -> TaskledgerMigrationInspection:
    """Inspect migration state through the phase-based implementation."""
    return _inspect_migration_phases(
        start,
        source_checkout=source_checkout,
        source_checkout_id=source_checkout_id,
        source_data_root=source_data_root,
        environ=environ,
        project_uuid=project_uuid,
        sibling_ledger_root=sibling_ledger_root,
        create_sibling_store=create_sibling_store,
        adopt_sibling_store=adopt_sibling_store,
    )
