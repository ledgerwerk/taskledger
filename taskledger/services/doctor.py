"""Public facade for read-only doctor inspections."""

from pathlib import Path

from taskledger.services.doctor_checks.index_inspection import inspect_indexes
from taskledger.services.doctor_checks.lock_inspection import inspect_locks
from taskledger.services.doctor_checks.project_inspection import inspect_project
from taskledger.services.doctor_checks.schema_inspection import (
    inspect_schema as _inspect_schema,
)
from taskledger.services.doctor_checks.slug_cleanup import cleanup_orphan_slug_dirs


def inspect_schema(
    workspace_root: Path, *, include_project_diagnostics: bool = True
) -> dict[str, object]:
    """Inspect schema and storage health for the selected project.

    Effects:
    filesystem-read
    """
    return _inspect_schema(
        workspace_root,
        inspect_project=inspect_project if include_project_diagnostics else None,
    )


__all__ = [
    "cleanup_orphan_slug_dirs",
    "inspect_indexes",
    "inspect_locks",
    "inspect_project",
    "inspect_schema",
]
