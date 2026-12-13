"""Shared error and task metadata helpers."""

from __future__ import annotations

from taskledger.errors import TaskledgerError, error_exit_code_for_code


def exit_code_from_message(message: str, default: int) -> int:
    """Map legacy error messages to the CLI exit-code contract.

    Effects:
    pure
    """
    lowered = message.lower()
    if "not found" in lowered or lowered.startswith("no plans found"):
        return 3
    if "lock already exists" in lowered:
        return 4
    if "invalid yaml" in lowered or "invalid lock file" in lowered:
        return 4
    return default


def launch_error_exit_code(exc: Exception, default: int = 1) -> int:
    """Resolve an exception's stable CLI exit code.

    Effects:
    pure
    """
    code = getattr(exc, "taskledger_exit_code", None)
    if not isinstance(code, int):
        code = getattr(exc, "exit_code", None)
    if not isinstance(code, int):
        prefix = str(exc).split(":", 1)[0]
        code = (
            error_exit_code_for_code(prefix)
            if prefix.startswith("TASKLEDGER_")
            else None
        )
    if not isinstance(code, int):
        code = exit_code_from_message(str(exc), default)
    return code if isinstance(code, int) else default


def error_exit_code(error: Exception | str) -> int:
    """Map an exception or legacy message to its CLI exit code.

    Effects:
    pure
    """
    if isinstance(error, Exception):
        return launch_error_exit_code(error)
    return exit_code_from_message(str(error), 1)


def _error_code_from_error_type(error_type: str) -> str | None:
    return {
        "ApprovalRequired": "APPROVAL_REQUIRED",
        "DependencyIncomplete": "DEPENDENCY_INCOMPLETE",
        "InvalidStageTransition": "INVALID_STAGE_TRANSITION",
        "LockConflict": "LOCK_CONFLICT",
        "NotFound": "NOT_FOUND",
        "StaleLockRequiresBreak": "STALE_LOCK_REQUIRES_BREAK",
        "StorageCorruption": "STORAGE_CORRUPTION",
        "ValidationError": "VALIDATION_FAILED",
    }.get(error_type)


def _error_code_from_exit_code(exit_code: int) -> str | None:
    return {
        2: "INVALID_INPUT",
        3: "UNAVAILABLE",
        4: "LOCK_CONFLICT",
        5: "EXTERNAL_FAILURE",
    }.get(exit_code)


def error_code(
    error: Exception | str,
    *,
    explicit_error_type: str | None = None,
    explicit_exit_code: int | None = None,
) -> str:
    """Return a stable machine-readable error code for an exception or message.

    Effects:
    pure
    """
    if isinstance(error, TaskledgerError):
        explicit = getattr(error, "__dict__", {}).get("taskledger_error_code")
        if isinstance(explicit, str) and explicit not in {
            "TASKLEDGER_ERROR",
            "LAUNCH_ERROR",
        }:
            return explicit
        legacy_type = explicit_error_type or getattr(error, "__dict__", {}).get(
            "taskledger_error_type"
        )
        if isinstance(legacy_type, str):
            mapped = _error_code_from_error_type(legacy_type)
            if mapped is not None and error.code in {
                "TASKLEDGER_ERROR",
                "LAUNCH_ERROR",
            }:
                return mapped
        by_exit_code = _error_code_from_exit_code(
            explicit_exit_code
            if explicit_exit_code is not None
            else error_exit_code(error)
        )
        if by_exit_code is not None and error.code in {
            "TASKLEDGER_ERROR",
            "LAUNCH_ERROR",
        }:
            return by_exit_code
        return error.code
    if isinstance(error, Exception):
        explicit = getattr(error, "__dict__", {}).get("taskledger_error_code")
        if isinstance(explicit, str):
            return explicit
        legacy_type = explicit_error_type or getattr(error, "__dict__", {}).get(
            "taskledger_error_type"
        )
        if isinstance(legacy_type, str):
            mapped = _error_code_from_error_type(legacy_type)
            if mapped is not None:
                return mapped
        prefix = str(error).split(":", 1)[0]
        if prefix.startswith("TASKLEDGER_"):
            return prefix
    by_exit_code = _error_code_from_exit_code(
        explicit_exit_code if explicit_exit_code is not None else error_exit_code(error)
    )
    if by_exit_code is not None:
        return by_exit_code
    return "TASKLEDGER_ERROR"


def task_id_from_value(value: object) -> str | None:
    """Extract a task identifier from a supported result mapping.

    Effects:
    pure
    """
    if isinstance(value, dict):
        direct = value.get("task_id")
        if isinstance(direct, str):
            return direct
        candidate = value.get("id")
        if isinstance(candidate, str) and candidate.startswith("task-"):
            return candidate
        nested_task = value.get("task")
        if isinstance(nested_task, dict):
            nested_id = nested_task.get("id")
            if isinstance(nested_id, str):
                return nested_id
    return None
