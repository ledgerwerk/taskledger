from __future__ import annotations

from pathlib import Path

from taskledger.errors import LaunchError
from taskledger.ledgercore_adapter.storage import (
    load_taskledger_ledger_layout,
    set_taskledger_mount_target,
)
from taskledger.services.storage_locations import (
    build_storage_location_report,
    build_sync_preflight_report,
    build_sync_status_report,
    sync_commit_storage,
)
from taskledger.storage.migration_quiescence import require_no_active_taskledger_locks
from taskledger.storage.project_context import load_project_context


def storage_where(workspace_root: Path) -> dict[str, object]:
    """Return the resolved storage location report.

    post[]: __return__["kind"] == "storage_location_report"
    post[]: __return__["schema_version"] == 2
    Effects:
        filesystem-read
        process-execution
        process-identity
        system-time
    """
    return build_storage_location_report(
        workspace_root, require_initialized=False
    ).to_dict()


def storage_path(workspace_root: Path, mount: str) -> dict[str, object]:
    """Resolve one canonical storage mount path.

    post[]: __return__["kind"] == "storage_path"
    post[]: __return__["mount"] == mount
    Effects:
        filesystem-read
    """
    if mount not in {"data", "runtime", "logs", "indexes"}:
        raise LaunchError(
            "Unknown mount. Expected one of: data, runtime, logs, indexes."
        )
    context = load_project_context(workspace_root)
    if context.layout is None:
        raise LaunchError("Mount paths are unavailable for legacy storage.")
    resolved = context.layout.mounts[mount]
    return {
        "kind": "storage_path",
        "schema_version": 2,
        "mount": mount,
        "path": resolved.path.as_posix(),
        "storage": str(resolved.storage),
        "source": str(resolved.source),
        "initialized": resolved.path.exists(),
        "mode": context.mode,
        "binding": {"status": "valid"},
    }


def storage_validate(
    workspace_root: Path,
    *,
    strict: bool = False,
) -> dict[str, object]:
    """Validate storage configuration, optionally checking mount accessibility.

    post[]: __return__["kind"] == "storage_validation"
    post[]: __return__["strict"] is strict
    Effects:
        filesystem-read
    """
    bundle = load_taskledger_ledger_layout(workspace_root)
    report = bundle.validation_report
    results = []
    if report is not None:
        for result in report.results:
            results.append(
                {
                    "path": str(result.path),
                    "valid": result.valid,
                    "reason": result.reason,
                }
            )
    if strict:
        try:
            from taskledger.storage.project_context import resolve_project_paths

            paths = resolve_project_paths(workspace_root)
            for mount_name in ("data", "runtime", "logs", "indexes"):
                mount_path = getattr(paths, f"{mount_name}_path", None)
                if mount_path and mount_path.exists():
                    results.append(
                        {
                            "path": str(mount_path),
                            "valid": True,
                            "reason": f"Mount {mount_name} accessible",
                        }
                    )
                elif mount_path:
                    results.append(
                        {
                            "path": str(mount_path),
                            "valid": False,
                            "reason": f"Mount {mount_name} not found",
                        }
                    )
        except Exception:  # noqa: BLE001, S110
            pass
    valid = bool(report is not None and report.valid)
    if strict:
        valid = valid and all(result["valid"] for result in results)
    return {
        "kind": "storage_validation",
        "schema_version": 2,
        "valid": valid,
        "strict": strict,
        "results": results,
    }


def storage_set(
    workspace_root: Path,
    *,
    mount: str,
    storage: str,
    target: str,
    external_root: str | None = None,
    mode: str = "copy",
) -> dict[str, object]:
    """Change a mutable ledger mount through Ledgercore storage operations.

    post[]: __return__["kind"] == "storage_location_report"
    post[]: __return__["schema_version"] == 2
    raises: LaunchError
    Effects:
        filesystem-read
        filesystem-write
        process-execution
        process-identity
        system-time
    """
    if mode not in {"copy", "move"}:
        raise LaunchError("mode must be copy or move")
    del mode
    if mount == "indexes":
        if storage != "cache":
            raise LaunchError(
                "TASKLEDGER_STORAGE_BINDING_INVALID: The Taskledger indexes mount "
                "is fixed to cache storage.",
                details={"mount": mount, "requested_storage": storage},
                remediation=["Run `taskledger repair index` to rebuild the cache."],
            )
        report = build_storage_location_report(
            workspace_root, require_initialized=False
        ).to_dict()
        report["unchanged"] = True
        report["message"] = "Indexes already use cache storage."
        report["remediation"] = (
            "Run `taskledger repair index` to rebuild the indexes cache."
        )
        return report
    if mount != "data":
        raise LaunchError(
            "Only the data mount can be changed through storage set; runtime and "
            "logs are fixed local mounts."
        )
    if storage == "external" and not external_root:
        raise LaunchError("external storage requires --storage-root")
    set_taskledger_mount_target(
        workspace_root,
        mount=mount,
        storage=storage,
        external_root=external_root,
        target=target,
    )
    return build_storage_location_report(
        workspace_root, require_initialized=False
    ).to_dict()


def storage_clear_override(
    workspace_root: Path, *, mount: str, mode: str = "copy"
) -> dict[str, object]:
    """Remove a local mount override using the selected copy or move policy.

    post[]: __return__["kind"] == "storage_location_report"
    post[]: __return__["schema_version"] == 2
    raises: LaunchError
    Effects:
        filesystem-read
        filesystem-write
        process-execution
        process-identity
        system-time
    """
    bundle = load_taskledger_ledger_layout(workspace_root, validate_storage=False)
    base_mount = bundle.loaded_project.manifest.ledgers["taskledger"].mounts[mount]
    if mode not in {"copy", "move"}:
        raise LaunchError("mode must be copy or move")
    if mode == "copy" and bundle.loaded_project.locator.local_config_path.exists():
        require_no_active_taskledger_locks(workspace_root)
        set_taskledger_mount_target(
            workspace_root,
            mount=mount,
            storage=str(base_mount.storage),
            external_root=getattr(base_mount, "external_root", None),
            target="project",
        )
        return build_storage_location_report(
            workspace_root, require_initialized=False
        ).to_dict()
    return storage_set(
        workspace_root,
        mount=mount,
        storage=str(base_mount.storage),
        target="project",
        external_root=getattr(base_mount, "external_root", None),
        mode=mode,
    )


def sync_preflight(workspace_root: Path) -> dict[str, object]:
    """Build a preflight report for data-mount synchronization.

    post[]: __return__["kind"] == "storage_sync_preflight"
    Effects:
        filesystem-read
        process-execution
        process-identity
        system-time
    """
    return build_sync_preflight_report(workspace_root).to_dict()


def sync_status(workspace_root: Path) -> dict[str, object]:
    """Return Git status for the canonical data mount.

    post[]: __return__["kind"] == "storage_sync_status"
    Effects:
        filesystem-read
        process-execution
        process-identity
        system-time
    """
    return build_sync_status_report(workspace_root).to_dict()


def sync_commit(workspace_root: Path, *, message: str) -> dict[str, object]:
    """Commit local data-mount changes to its configured Git repository.

    post[]: __return__["kind"] == "storage_sync_commit"
    raises: LaunchError
    Effects:
        filesystem-read
        filesystem-write
        process-execution
        process-identity
        system-time
    """
    return sync_commit_storage(workspace_root, message=message).to_dict()


__all__ = [
    "storage_clear_override",
    "storage_path",
    "storage_set",
    "storage_validate",
    "storage_where",
    "sync_commit",
    "sync_preflight",
    "sync_status",
]
