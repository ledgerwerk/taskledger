"""Public facade for read-only doctor inspections."""

from taskledger.services.doctor_checks.index_inspection import inspect_indexes
from taskledger.services.doctor_checks.lock_inspection import inspect_locks
from taskledger.services.doctor_checks.project_inspection import inspect_project
from taskledger.services.doctor_checks.schema_inspection import inspect_schema
from taskledger.services.doctor_checks.slug_cleanup import cleanup_orphan_slug_dirs

__all__ = [
    "cleanup_orphan_slug_dirs",
    "inspect_indexes",
    "inspect_locks",
    "inspect_project",
    "inspect_schema",
]
