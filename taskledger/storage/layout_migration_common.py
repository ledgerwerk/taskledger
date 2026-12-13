"""Shared models and helpers for Taskledger storage migration."""

from __future__ import annotations

import hashlib
import importlib
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Literal, cast

from taskledger.errors import LaunchError
from taskledger.ledgercore_adapter.storage import (
    LedgerProjectLocator,
    ResolvedLedgerLayout,
    parse_ledger_local_config,
    parse_ledger_project_manifest,
    resolve_ledger_layout,
)
from taskledger.storage.paths import ProjectPaths, find_project_config
from taskledger.storage.project_context import (
    CANONICAL_LEDGER_NAME,
    DATA_MOUNT,
    INDEX_MOUNT,
    LOGS_MOUNT,
    RUNTIME_MOUNT,
    load_project_context,
)
from taskledger.storage.task_layout import (
    TaskDirectoryLayoutInspection,
    inspect_task_directory_layout,
)

if TYPE_CHECKING:
    from taskledger.migrations.legacy_project_context import LegacyProjectContext


try:
    tomllib = importlib.import_module("tomllib")
except ModuleNotFoundError:  # pragma: no cover
    tomllib = importlib.import_module("tomli")

MigrationSourceKind = Literal[
    "uninitialized",
    "legacy-root",
    "legacy-arbitrary-external",
    "canonical-0.3-split-checkout",
    "canonical-repository-local",
    "explicit-root-uuid",
    "ledgercore-namespaced-workspace",
    "direct-sibling-unbound",
    "direct-sibling-old-schema",
    "canonical",
    "partial",
    "invalid",
    "canonical-0.4-sibling",
    "partial-sibling-migration",
    "legacy-config-external",
    "legacy-uuid-sibling",
    "explicit-source",
]


@dataclass(frozen=True, slots=True)
class MigrationIssue:
    """One blocker, warning, or informational migration finding.

    Effects:
    pure
    """

    severity: Literal["blocker", "warning", "info"]
    code: str
    message: str
    remediation: tuple[str, ...] = ()
    details: Mapping[str, object] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        """Serialize stable migration issue fields.

        Effects:
        pure
        """
        return {
            "severity": self.severity,
            "code": self.code,
            "message": self.message,
            "remediation": list(self.remediation),
            "details": dict(self.details),
        }


@dataclass(frozen=True, slots=True)
class MigrationCopyItem:
    """One source-to-destination action in a migration plan.

    Effects:
    pure
    """

    source: Path
    destination: Path
    category: str
    action: str
    verification: str = "sha256"
    required: bool = True

    def to_dict(self) -> dict[str, object]:
        """Serialize paths, action, and verification policy.

        Effects:
        pure
        """
        return {
            "source": str(self.source),
            "destination": str(self.destination),
            "category": self.category,
            "action": self.action,
            "verification": self.verification,
            "required": self.required,
        }


@dataclass(frozen=True, slots=True)
class TaskledgerMigrationInspection:
    """Read-only inspection results and plan for a storage migration.

    Effects:
    pure
    """

    project_root: Path
    project_uuid: str | None
    source_kind: MigrationSourceKind
    source_data_root: Path | None
    source_logs_root: Path | None
    source_checkout_id: str | None
    target_data_root: Path
    target_indexes_root: Path | None
    sibling_root: Path
    sibling_marker: Path
    binding_path: Path
    current_registration: Mapping[str, object] | None
    target_registration: Mapping[str, object]
    copy_items: tuple[MigrationCopyItem, ...]
    issues: tuple[MigrationIssue, ...]
    legacy_next_task_number: int | None = None
    derived_next_task_id: str | None = None
    tombstones_required: tuple[str, ...] = ()
    ready: bool = False
    migration_required: bool = True
    canonical_project_uuid: str | None = None
    legacy_project_uuid: str | None = None
    identity_transition: str = "none"
    source_selection_reason: str | None = None
    source_candidates: tuple[Mapping[str, object], ...] = ()
    target_classification: str = "ABSENT"
    would_create_sibling_store: bool = False
    request_source_data_root: Path | None = None
    request_sibling_ledger_root: Path | None = None
    request_create_sibling_store: bool = False
    request_adopt_sibling_store: bool = False
    internal_layout: TaskDirectoryLayoutInspection | None = None
    internal_layout_status: str = "not_inspected"

    @property
    def blockers(self) -> tuple[str, ...]:
        """Return blocker messages in inspection order.

        Effects:
        pure
        """
        return tuple(
            issue.message for issue in self.issues if issue.severity == "blocker"
        )

    @property
    def warnings(self) -> tuple[str, ...]:
        """Return warning messages in inspection order.

        Effects:
        pure
        """
        return tuple(
            issue.message for issue in self.issues if issue.severity == "warning"
        )

    @property
    def items(self) -> tuple[MigrationCopyItem, ...]:
        """Return migration copy items through the compatibility alias.

        This preserves access to the former migration plan item list.

        Effects:
        pure
        """
        return self.copy_items

    def _build_commands(self) -> dict[str, object]:
        """Build the apply command with all non-default options."""
        import shlex

        recovery_commands: list[dict[str, object]] = []
        if self.internal_layout is not None:
            for ledger in self.internal_layout.ledgers:
                plan = ledger.recovery_plan
                if not isinstance(plan, dict) or not isinstance(
                    plan.get("plan_id"), str
                ):
                    continue
                actions = plan.get("available_actions")
                if not isinstance(actions, list):
                    actions = ["apply"] if plan.get("apply_safe") is True else []
                for action in actions:
                    if action not in {"apply", "resume", "rollback"}:
                        continue
                    recovery_argv = [
                        "taskledger",
                        "migrate",
                        "recover",
                        "--ledger-ref",
                        cast(str, ledger.ledger_ref),
                        "--action",
                        action,
                        "--plan-id",
                        str(plan["plan_id"]),
                        "--reason",
                        "Reviewed task-directory recovery",
                    ]
                    recovery_commands.append(
                        {
                            "ledger_ref": ledger.ledger_ref,
                            "action": action,
                            "argv": recovery_argv,
                            "shell": shlex.join(recovery_argv),
                        }
                    )
        if recovery_commands:
            return {"recovery": recovery_commands}
        argv: list[str] = ["taskledger"]
        if self.project_root:
            argv.extend(["--root", str(self.project_root)])
        argv.extend(["migrate", "apply"])
        if self.request_sibling_ledger_root is not None:
            argv.extend(
                [
                    "--sibling-ledger-root",
                    str(self.request_sibling_ledger_root),
                ]
            )
        elif self.sibling_root:
            argv.extend(["--sibling-ledger-root", str(self.sibling_root)])
        if self.request_source_data_root is not None:
            argv.extend(["--source-data-root", str(self.request_source_data_root)])
        if self.project_uuid:
            argv.extend(["--project-uuid", self.project_uuid])
        if self.source_checkout_id:
            argv.extend(["--source-checkout-id", self.source_checkout_id])
        if self.request_create_sibling_store:
            argv.append("--create-sibling-store")
        if self.request_adopt_sibling_store:
            argv.append("--adopt-sibling-store")
        shell_cmd = shlex.join(argv)
        return {
            "apply": {
                "argv": argv,
                "shell": shell_cmd,
            }
        }

    def to_dict(self) -> dict[str, object]:
        """Serialize the inspection and its current source fingerprint.

        Effects:
        filesystem-read
        """
        blockers = [
            issue.to_dict() for issue in self.issues if issue.severity == "blocker"
        ]
        warnings = [
            issue.to_dict() for issue in self.issues if issue.severity == "warning"
        ]
        status = (
            "blocked"
            if blockers
            else "migration_needed"
            if self.migration_required
            else "up_to_date"
        )
        return {
            "kind": "taskledger_migration_inspection",
            "schema_version": 2,
            "status": status,
            "ready": self.ready,
            "migration_required": self.migration_required,
            "would_create_sibling_store": self.would_create_sibling_store,
            "project": {
                "root": str(self.project_root),
                "uuid": self.project_uuid,
                "canonical_uuid": self.canonical_project_uuid or self.project_uuid,
                "legacy_uuid": self.legacy_project_uuid,
                "identity_transition": self.identity_transition,
            },
            "source": {
                "kind": self.source_kind,
                "data": str(self.source_data_root) if self.source_data_root else None,
                "logs": str(self.source_logs_root) if self.source_logs_root else None,
                "checkout_id": self.source_checkout_id,
                "selected_reason": self.source_selection_reason,
                "fingerprint": _tree_fingerprint(self.source_data_root),
                "candidates": [dict(candidate) for candidate in self.source_candidates],
            },
            "target": {
                "sibling_root": str(self.sibling_root),
                "marker": str(self.sibling_marker),
                "data": str(self.target_data_root),
                "indexes": str(self.target_indexes_root)
                if self.target_indexes_root
                else None,
                "binding": str(self.binding_path),
                "registration": "present"
                if self.current_registration is not None
                else "missing; will be added",
                "classification": self.target_classification,
                "internal_layout": (
                    self.internal_layout.to_dict() if self.internal_layout else None
                ),
                "internal_layout_status": self.internal_layout_status,
                "fingerprint": _tree_fingerprint(self.target_data_root),
                "authoritative_files": len(_authoritative_files(self.target_data_root)),
            },
            "task_ids": {
                "legacy_next_task_number": self.legacy_next_task_number,
                "derived_next_task_id": self.derived_next_task_id,
                "tombstones_required": list(self.tombstones_required),
            },
            "counts": {
                "copy_items": len(self.copy_items),
                "source_files": _file_count(self.source_data_root),
                "source_tasks": _task_count(self.source_data_root),
            },
            "changes": [item.to_dict() for item in self.copy_items],
            "issues": [issue.to_dict() for issue in self.issues],
            "blockers": blockers,
            "warnings": warnings,
            "commands": self._build_commands() if self.ready else {},
        }


# Compatibility name retained for callers during the transition release.
TaskledgerLayoutMigrationPlan = TaskledgerMigrationInspection


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


_TARGET_METADATA_NAMES = {".ledger-project.toml", "state.toml", "storage.yaml"}


def _authoritative_files(root: Path | None) -> tuple[Path, ...]:
    if root is None or not root.is_dir():
        return ()
    return tuple(
        path
        for path in sorted(root.rglob("*"))
        if path.is_file()
        and path.name not in _TARGET_METADATA_NAMES
        and "indexes" not in path.relative_to(root).parts
        and "migrations" not in path.relative_to(root).parts
    )


def _file_count(root: Path | None) -> int:
    if root is None or not root.is_dir():
        return 0
    return sum(1 for path in root.rglob("*") if path.is_file())


def _task_count(root: Path | None) -> int:
    if root is None:
        return 0
    return sum(
        1
        for path in _authoritative_files(root)
        if "tasks" in path.relative_to(root).parts
    )


def _tree_fingerprint(root: Path | None) -> str | None:
    if root is None:
        return None
    files = _authoritative_files(root)
    if not files:
        return None
    digest = hashlib.sha256()
    for path in files:
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _task_fingerprints(root: Path | None) -> dict[str, str]:
    if root is None:
        return {}
    result: dict[str, str] = {}
    for path in _authoritative_files(root):
        relative = path.relative_to(root)
        if "tasks" not in relative.parts:
            continue
        task_id = path.stem if path.suffix else path.name
        result[task_id] = _sha256(path)
    return result


def _legacy_task_id_fields(
    source_data: Path | None, project_root: Path
) -> tuple[int | None, str | None, tuple[str, ...]]:
    if source_data is None:
        return None, None, ()
    stored: int | None = None
    for config_path in (
        project_root / "taskledger.toml",
        project_root / ".taskledger.toml",
        source_data / "project.toml",
    ):
        if not config_path.is_file():
            continue
        document = _manifest_document(config_path)
        value = document.get("ledger_next_task_number")
        if value is not None:
            if not isinstance(value, int) or value < 1:
                raise LaunchError(
                    f"Malformed legacy ledger_next_task_number in {config_path}."
                )
            stored = value
            break
    highest = 0
    for ledger_root in (source_data / "ledgers").glob("*"):
        tasks = ledger_root / "tasks"
        tombstones = ledger_root / "tombstones"
        for entry in (*tasks.glob("task-*"), *tombstones.glob("task-*.toml")):
            token = entry.stem if entry.suffix == ".toml" else entry.name
            if token.startswith("task-") and token[5:].isdigit():
                highest = max(highest, int(token[5:]))
    derived_number = highest + 1
    derived = f"task-{derived_number:04d}"
    required: tuple[str, ...] = ()
    if stored is not None and stored > derived_number:
        required = tuple(
            f"task-{number:04d}" for number in range(derived_number, stored)
        )
    return stored, derived, required


def _manifest_document(path: Path) -> dict[str, object]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise LaunchError(f"Invalid Ledger manifest {path}: {exc}") from exc
    value: object | None = None
    try:
        value = tomllib.loads(text)
    except ValueError as exc:
        # Older Windows config writers and hand-authored legacy configs often
        # put a native path in a TOML basic string without escaping ``\\``.
        # Recover that narrow case without making arbitrary malformed TOML
        # acceptable.
        if path.name in {".taskledger.toml", "taskledger.toml"}:
            repaired = re.sub(
                r'(?m)^(\s*taskledger_dir\s*=\s*")([^"\r\n]*)(".*)$',
                lambda match: (
                    f"{match.group(1)}{match.group(2).replace(chr(92), '/')}"
                    f"{match.group(3)}"
                ),
                text,
            )
            if repaired != text:
                try:
                    value = tomllib.loads(repaired)
                except (OSError, ValueError):
                    value = None
        if value is None:
            raise LaunchError(f"Invalid Ledger manifest {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise LaunchError(f"Invalid Ledger manifest {path}.")
    return value


def _target_registration(project_uuid: str | None = None) -> dict[str, object]:
    # Schema-3 mounts separate durable, runtime, logs, and cache state.
    return {
        "mounts": {
            DATA_MOUNT: {"storage": "external", "root": "../ledger"},
            RUNTIME_MOUNT: {"storage": "user-data"},
            LOGS_MOUNT: {"storage": "user-data"},
            INDEX_MOUNT: {"storage": "cache"},
        },
    }


def _target_roots(root: Path, sibling_ledger_root: Path | None) -> tuple[Path, Path]:
    """Return the requested migration sibling root and its marker."""
    sibling_root = (
        sibling_ledger_root.expanduser().resolve(strict=False)
        if sibling_ledger_root is not None
        else (root / ".." / "ledger").resolve(strict=False)
    )
    return sibling_root, sibling_root / ".ledger-store"


def _ensure_migration_sibling_store(
    sibling_root: Path,
    *,
    create: bool,
    adopt: bool = False,
) -> None:
    if sibling_root.is_symlink():
        raise LaunchError(
            f"TASKLEDGER_SIBLING_ROOT_UNMARKED: symlink root {sibling_root}"
        )
    if sibling_root.exists() and not sibling_root.is_dir():
        raise LaunchError(f"TASKLEDGER_SIBLING_ROOT_NOT_DIRECTORY: {sibling_root}")
    if not sibling_root.exists():
        if not create:
            raise LaunchError(
                f"TASKLEDGER_SIBLING_ROOT_MISSING: {sibling_root}. "
                "Use --create-sibling-store to initialize it."
            )
        sibling_root.mkdir(parents=True, exist_ok=False)
    marker = sibling_root / ".ledger-store"
    if marker.is_symlink() or (marker.exists() and not marker.is_file()):
        raise LaunchError(f"TASKLEDGER_SIBLING_MARKER_INVALID: {marker}")
    if not marker.exists():
        if not create and not adopt:
            raise LaunchError(
                f"TASKLEDGER_SIBLING_ROOT_UNMARKED: {sibling_root}. "
                "Use --create-sibling-store or --adopt-sibling-store to initialize it."
            )
        if adopt:
            # Adoption allows non-empty legacy roots
            if not _is_legacy_sibling_root(sibling_root):
                raise LaunchError(
                    "Refusing to adopt non-legacy unmarked sibling root "
                    f"{sibling_root}. Only roots with recognized legacy "
                    "Taskledger data can be adopted."
                )
        elif any(sibling_root.iterdir()):
            raise LaunchError(
                "Refusing to initialize non-empty unmarked sibling root "
                f"{sibling_root}."
            )
        marker.write_text("Ledgercore sibling store\n", encoding="utf-8")


def _old_registration(document: Mapping[str, object]) -> Mapping[str, object] | None:
    ledgers = document.get("ledgers")
    if not isinstance(ledgers, Mapping):
        return None
    value = ledgers.get(CANONICAL_LEDGER_NAME)
    return value if isinstance(value, Mapping) else None


def _is_old_registration(registration: Mapping[str, object] | None) -> bool:
    if registration is None:
        return False
    mounts = registration.get("mounts")
    if not isinstance(mounts, Mapping):
        return False
    expected = {
        "data": ("workspace", "checkout", "task/data"),
        "logs": ("workspace", "checkout", "task/logs"),
        "indexes": ("cache", "checkout", "task/indexes"),
    }
    if set(mounts) != set(expected):
        return False
    return all(
        isinstance(mounts[name], Mapping)
        and tuple(mounts[name].get(key) for key in ("storage", "scope", "path"))
        == value
        for name, value in expected.items()
    )


def _locator(root: Path) -> LedgerProjectLocator:
    return LedgerProjectLocator(
        root,
        root / ".ledger",
        root / ".ledger" / "ledger.toml",
        root / ".ledger" / "ledger.local.toml",
        "canonical",
    )


def _resolve_old_layout(
    root: Path,
    document: Mapping[str, object],
    *,
    environ: Mapping[str, str] | None,
) -> ResolvedLedgerLayout:
    manifest = parse_ledger_project_manifest(document)
    local_path = root / ".ledger" / "ledger.local.toml"
    local_doc = _manifest_document(local_path) if local_path.exists() else {}
    local = parse_ledger_local_config(local_doc, project_root=root)
    return resolve_ledger_layout(
        _locator(root),
        manifest,
        CANONICAL_LEDGER_NAME,
        local_config=local,
        environ=environ,
    )


def _resolve_target_layout(
    root: Path, project_uuid: str, environ: Mapping[str, str] | None
) -> ResolvedLedgerLayout:
    manifest_doc: dict[str, object] = {
        "schema_version": 3,
        "project": {"uuid": project_uuid, "name": root.name},
        "ledgers": {CANONICAL_LEDGER_NAME: _target_registration(project_uuid)},
    }
    manifest = parse_ledger_project_manifest(manifest_doc)
    effective = dict(environ or {})
    effective.pop("LEDGER_WORKSPACE_ROOT", None)
    return resolve_ledger_layout(
        _locator(root),
        manifest,
        CANONICAL_LEDGER_NAME,
        local_config=None,
        environ=effective,
    )


def _legacy_source(
    start: Path,
) -> tuple[LegacyProjectContext, ProjectPaths]:
    from taskledger.migrations.legacy_project_context import (
        load_legacy_project_context,
    )

    context = load_legacy_project_context(start)
    return context, context.project_paths


def _configured_legacy_source(
    root: Path,
) -> tuple[Path, Path, dict[str, object]] | None:
    config_path = find_project_config(root)
    if config_path is None or config_path.name not in {
        ".taskledger.toml",
        "taskledger.toml",
    }:
        return None
    config_doc = _manifest_document(config_path)
    raw_path = config_doc.get("taskledger_dir")
    if not isinstance(raw_path, str) or not raw_path.strip():
        return None
    source_data = Path(os.path.expandvars(raw_path)).expanduser()
    if not source_data.is_absolute():
        source_data = config_path.parent / source_data
    source_data = source_data.resolve()
    if not source_data.exists():
        return None
    return source_data, config_path, config_doc


def _copy_items(
    source_data: Path | None, source_logs: Path | None, target: Path
) -> list[MigrationCopyItem]:
    items: list[MigrationCopyItem] = []
    seen: set[Path] = set()
    sources_by_destination: dict[Path, Path] = {}
    for source_root, category in (
        (source_data, "authoritative-data"),
        (source_logs, "durable-log"),
    ):
        if source_root is None or not source_root.exists():
            continue
        for source in sorted(source_root.rglob("*")):
            if not source.is_file() or source in seen:
                continue
            seen.add(source)
            relative = source.relative_to(source_root)
            if relative == Path(".ledger-project.toml"):
                continue
            if (
                relative.parts[:2] == ("ledgers", "main", "indexes")
                and relative.name != "repos.json"
            ):
                continue
            destination = target / relative
            if category == "durable-log" and relative.parts[:1] == ("migrations",):
                destination = (
                    target / "migrations" / "legacy" / Path(*relative.parts[1:])
                )
            if destination in sources_by_destination:
                action = "conflict"
            elif destination.exists():
                action = (
                    "skip-identical"
                    if relative in {Path("storage.yaml"), Path("state.toml")}
                    or _sha256(source) == _sha256(destination)
                    else "conflict"
                )
            else:
                action = "copy"
            sources_by_destination[destination] = source
            items.append(MigrationCopyItem(source, destination, category, action))
    return items


def _issue(
    severity: Literal["blocker", "warning", "info"],
    code: str,
    message: str,
    *remediation: str,
    details: Mapping[str, object] | None = None,
) -> MigrationIssue:
    return MigrationIssue(severity, code, message, tuple(remediation), details or {})


def _is_repository_local_registration(
    registration: Mapping[str, object] | None,
) -> bool:
    if registration is None:
        return False
    mounts_value = registration.get("mounts")
    if not isinstance(mounts_value, Mapping):
        return False
    mounts = mounts_value
    data = mounts.get("data")
    indexes = mounts.get("indexes")
    return (
        isinstance(data, Mapping)
        and isinstance(indexes, Mapping)
        and data.get("storage") == "repository"
        and data.get("path") == "task/taskledger"
        and indexes.get("storage") == "cache"
        and indexes.get("scope") == "checkout"
        and indexes.get("path") == "task/taskledger-indexes"
    )


def _is_direct_sibling_registration(
    registration: Mapping[str, object] | None,
    *,
    project_uuid: str | None = None,
) -> bool:
    if registration is None:
        return False
    mounts_value = registration.get("mounts")
    if not isinstance(mounts_value, Mapping):
        return False
    mounts = mounts_value
    data = mounts.get("data")
    indexes = mounts.get("indexes")
    if not isinstance(data, Mapping) or not isinstance(indexes, Mapping):
        return False
    data_path = data.get("path")
    old_uuid_path = (
        f"task/taskledger/{project_uuid}" if project_uuid is not None else None
    )
    uuid_path = f"taskledger/{project_uuid}" if project_uuid is not None else None
    return (
        data.get("storage") == "workspace"
        and data.get("scope") == "project"
        and data_path in {"task/taskledger", "taskledger", old_uuid_path, uuid_path}
        and indexes.get("storage") == "cache"
        and indexes.get("scope") == "checkout"
        and indexes.get("path")
        in {
            "task/taskledger-indexes",
            "taskledger-indexes",
        }
    )


def _is_legacy_sibling_root(path: Path) -> bool:
    """Check if a directory contains recognizable legacy Taskledger data."""
    if not path.is_dir():
        return False
    # Check for common legacy patterns:
    # - task/ subdirectory with content
    # - storage.yaml files
    # - ledgers/ directory
    task_dir = path / "task"
    if task_dir.is_dir() and any(task_dir.iterdir()):
        return True
    if (path / "storage.yaml").is_file():
        return True
    ledgers_dir = path / "ledgers"
    if ledgers_dir.is_dir() and any(ledgers_dir.iterdir()):
        return True
    # Check for any directory containing storage.yaml
    for child in path.iterdir():
        if child.is_dir() and (child / "storage.yaml").is_file():
            return True
    return False


def _inspect_active_target_layout(
    project_root: Path,
    target_data_root: Path,
    current_registration: Mapping[str, object] | None,
) -> tuple[TaskDirectoryLayoutInspection | None, str, MigrationIssue | None]:
    if current_registration is None:
        return (
            None,
            "pending_activation_migration",
            _issue(
                "info",
                "INTERNAL_LAYOUT_PENDING_ACTIVATION",
                "The target is not the registered active Taskledger store; "
                "internal layout reconciliation remains pending activation.",
            ),
        )
    try:
        context = load_project_context(project_root, require_initialized=False)
        if context.paths.data_root.resolve(strict=False) != target_data_root.resolve(
            strict=False
        ):
            return (
                None,
                "pending_activation_migration",
                _issue(
                    "info",
                    "INTERNAL_LAYOUT_PENDING_ACTIVATION",
                    "The migration target is not the active canonical Taskledger "
                    "store; internal layout reconciliation remains pending activation.",
                ),
            )
        inspection = inspect_task_directory_layout(project_root)
    except LaunchError as exc:
        issue = _issue(
            "blocker",
            "TASK_DIRECTORY_LAYOUT_INSPECTION_FAILED",
            f"Cannot inspect the active Taskledger physical layout: {exc}",
            "Run `taskledger doctor schema` and resolve the storage diagnostics.",
        )
        return None, "inspection_failed", issue

    if inspection.current:
        return inspection, "current", None
    recovery_plans = [
        (ledger, ledger.recovery_plan)
        for ledger in inspection.ledgers
        if ledger.recovery_plan is not None
    ]
    if inspection.repairable:
        if recovery_plans:
            ledger, plan = recovery_plans[0]
            recovery_kind = plan.get("recovery_kind")
            if recovery_kind == "mixed_journal_synthesis":
                status = plan.get("journal_status")
                code = (
                    "TASK_DIRECTORY_MIXED_LAYOUT_RECOVERY_PENDING"
                    if status is not None
                    else "TASK_DIRECTORY_MIXED_LAYOUT_JOURNAL_MISSING"
                )
                message = (
                    "A proven mixed task-directory recovery is available for ledger "
                    f"{ledger.ledger_ref}."
                )
            elif recovery_kind == "legacy_tombstone_canonicalization":
                code = "TASK_DIRECTORY_LEGACY_TOMBSTONE_DRIFT"
                message = (
                    "Validated legacy task tombstones can be canonicalized in ledger "
                    f"{ledger.ledger_ref}."
                )
            else:
                code = "TASK_DIRECTORY_LAYOUT_DRIFT"
                message = "Taskledger physical storage layout requires reconciliation."
            remediation = ["Run `taskledger migrate plan` and review its actions."]
            plan_id = plan.get("plan_id")
            if isinstance(plan_id, str):
                actions = plan.get("available_actions")
                if not isinstance(actions, list):
                    actions = ["apply"]
                for action in actions:
                    if action in {"apply", "resume", "rollback"}:
                        remediation.append(
                            "taskledger migrate recover --ledger-ref "
                            f"{ledger.ledger_ref} "
                            f"--action {action} --plan-id {plan_id} "
                            '--reason "Reviewed task-directory recovery"'
                        )
            issue = _issue(
                "warning",
                code,
                message,
                *remediation,
                details={"internal_layout": inspection.to_dict()},
            )
        else:
            affected = ", ".join(inspection.legacy_ledgers)
            issue = _issue(
                "warning",
                "TASK_DIRECTORY_LAYOUT_DRIFT",
                f"Storage metadata declares layout {inspection.declared_version}, but "
                f"legacy task directories remain in ledger(s): {affected}.",
                "Run `taskledger migrate apply`.",
                details={"internal_layout": inspection.to_dict()},
            )
        return inspection, "reconciliation_required", issue

    blocker = None
    for _ledger, plan in recovery_plans:
        plan_blockers = plan.get("blockers")
        if not isinstance(plan_blockers, list):
            continue
        blocker = next((item for item in plan_blockers if isinstance(item, dict)), None)
        if blocker is not None:
            break
    diagnostic = next(
        (
            item
            for ledger in inspection.ledgers
            for item in ledger.diagnostics
            if item.get("severity") == "error"
        ),
        None,
    )
    if blocker is not None:
        blocker_code = blocker.get("code")
        code = (
            "TASK_DIRECTORY_RECOVERY_COLLISION"
            if blocker_code == "TASKLEDGER_TASK_IDENTITY_CONFLICT"
            else str(blocker_code or "TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED")
        )
        message = str(blocker.get("message", "Task-directory recovery is blocked."))
    elif diagnostic is not None:
        code = str(diagnostic.get("code", "TASK_DIRECTORY_LAYOUT_INVALID"))
        message = str(diagnostic.get("message", "Task-directory layout is invalid."))
    else:
        code = "TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED"
        message = (
            "Taskledger physical storage layout contains unsafe or "
            "unrecoverable entries."
        )
    issue = _issue(
        "blocker",
        code,
        message,
        "Resolve the reported blocker, then rerun `taskledger migrate plan`.",
        details={"internal_layout": inspection.to_dict()},
    )
    return inspection, "recovery_required", issue
