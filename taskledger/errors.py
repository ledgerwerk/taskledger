from __future__ import annotations

from collections.abc import Mapping, Sequence

STORAGE_ERROR_CODES = frozenset(
    {
        "TASKLEDGER_MIGRATION_REQUIRED",
        "TASKLEDGER_TASK_DIRECTORY_MIGRATION_REQUIRED",
        "TASKLEDGER_NOT_INITIALIZED",
        "TASKLEDGER_REGISTRATION_MISSING",
        "TASKLEDGER_ORPHAN_CONFIG_INVALID",
        "TASKLEDGER_CONFIG_BINDING_INVALID",
        "TASKLEDGER_ORPHAN_CANONICAL_CONFIG",
        "TASKLEDGER_SHADOW_LEGACY_PROJECT",
        "TASKLEDGER_SPLIT_BRAIN",
        "TASKLEDGER_REGISTRATION_CONFLICT",
        "TASKLEDGER_WORKSPACE_ENV_UNSUPPORTED",
        "TASKLEDGER_WORKSPACE_ROOT_CONFLICT",
        "TASKLEDGER_WORKSPACE_PROVIDER_CONFLICT",
        "TASKLEDGER_SIBLING_PROVIDER_REQUIRED",
        "TASKLEDGER_SIBLING_ROOT_MISSING",
        "TASKLEDGER_SIBLING_ROOT_NOT_DIRECTORY",
        "TASKLEDGER_SIBLING_ROOT_UNMARKED",
        "TASKLEDGER_SIBLING_MARKER_INVALID",
        "TASKLEDGER_DIRECT_PATH_MISMATCH",
        "TASKLEDGER_UUID_PATH_MISMATCH",
        "TASKLEDGER_BINDING_MISSING",
        "TASKLEDGER_BINDING_UUID_MISMATCH",
        "TASKLEDGER_BINDING_LEDGER_MISMATCH",
        "TASKLEDGER_BINDING_MOUNT_MISMATCH",
        "TASKLEDGER_STORAGE_LAYOUT_OLD",
        "TASKLEDGER_STATE_SCHEMA_OLD",
        "TASKLEDGER_TASK_ALLOCATION_INVALID",
        "TASKLEDGER_MIGRATION_AMBIGUOUS",
        "TASKLEDGER_DESTINATION_CONFLICT",
        "TASKLEDGER_PARTIAL_MIGRATION",
        "TASKLEDGER_LEDGER_PROJECT_INVALID",
        "TASKLEDGER_LEDGER_SCHEMA_MIGRATION_REQUIRED",
        "TASKLEDGER_REGISTRATION_INVALID",
        "TASKLEDGER_STORAGE_BINDING_INVALID",
        "TASKLEDGER_CACHE_RECOVERY_FAILED",
        "TASKLEDGER_LOCAL_STATE_RECOVERY_UNSAFE",
        "TASKLEDGER_EXTERNAL_STORE_INVALID",
        "TASKLEDGER_STORAGE_MIGRATION_ACTIVE_LOCKS",
        "TASKLEDGER_STORAGE_MIGRATION_BLOCKED",
        "TASKLEDGER_STORAGE_MIGRATION_INCOMPLETE",
        "TASKLEDGER_STORAGE_MIGRATION_NOT_READY",
        "TASKLEDGER_STORAGE_MIGRATION_SOURCE_NOT_FOUND",
        "TASKLEDGER_STORAGE_MIGRATION_SOURCE_AMBIGUOUS",
        "TASKLEDGER_STORAGE_MIGRATION_TARGET_CONFLICT",
        "TASKLEDGER_STORAGE_MIGRATION_RUNTIME_MISMATCH",
        "TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED",
        "WORKSPACE_SNAPSHOT_SELF_REFERENCE",
        "WORKSPACE_SNAPSHOT_EXCLUSIONS_UNAVAILABLE",
        "TASKLEDGER_LEGACY_PROJECT_REQUIRES_MIGRATION",
        "TASKLEDGER_STORAGE_NOT_GIT_BACKED",
        "TASKLEDGER_STORAGE_TARGET_INVALID",
        "EXPLICIT_SOURCE_INVALID",
        "EXPLICIT_PROJECT_UUID_CONFLICT",
        "CANONICAL_MANIFEST_INVALID",
        "LEGACY_CONFIG_INVALID",
        "LEGACY_UUID_INVALID",
    }
)


def error_exit_code_for_code(code: str) -> int | None:
    """Map a stable error code to its CLI exit code when defined.

    Effects:
    pure
    """
    if code == "TASKLEDGER_CANONICAL_SYNC_PATH_FIXED":
        return 2
    if code in STORAGE_ERROR_CODES:
        return 4
    if code == "TASKLEDGER_PROJECT_NOT_FOUND":
        return 3
    return None


class TaskledgerError(Exception):
    """Base class for public Taskledger errors.

    Effects:
    pure
    """

    code = "TASKLEDGER_ERROR"
    exit_code = 1
    error_type = "TaskledgerError"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        exit_code: int | None = None,
        error_type: str | None = None,
        remediation: Sequence[str] | None = None,
        details: Mapping[str, object] | None = None,
        data: Mapping[str, object] | None = None,
        task_id: str | None = None,
        blocking_refs: Sequence[str] | None = None,
    ) -> None:
        super().__init__(message)
        prefix = message.split(":", 1)[0]
        inferred_code = prefix if prefix.startswith("TASKLEDGER_") else None
        resolved_code = code if code is not None else inferred_code or self.code
        mapped_exit_code = error_exit_code_for_code(resolved_code)
        resolved_exit_code = exit_code if exit_code is not None else self.exit_code
        if exit_code is None and self.exit_code == 1 and mapped_exit_code is not None:
            resolved_exit_code = mapped_exit_code
        resolved_error_type = error_type if error_type is not None else self.error_type
        resolved_details = dict(details or data or {})
        resolved_blocking_refs = tuple(str(item) for item in (blocking_refs or ()))

        self.code = resolved_code
        self.message = message
        self.exit_code = resolved_exit_code
        self.error_type = resolved_error_type
        self.details = resolved_details
        self.task_id = task_id
        self.blocking_refs = resolved_blocking_refs
        self.remediation = [str(item) for item in remediation or ()]

        self.taskledger_exit_code = resolved_exit_code
        self.taskledger_error_code = resolved_code
        if error_type is not None:
            self.taskledger_error_type = error_type
        else:
            self.taskledger_error_type = resolved_error_type
        self.taskledger_remediation = list(self.remediation)
        self.taskledger_data = self.to_error_payload()

    def to_error_payload(self) -> dict[str, object]:
        """Return the stable machine-readable error payload.

        Effects:
        pure
        """
        payload: dict[str, object] = {
            "code": self.code,
            "message": self.message,
        }
        if self.details:
            payload["details"] = dict(self.details)
        if self.task_id is not None:
            payload["task_id"] = self.task_id
        if self.blocking_refs:
            payload["blocking_refs"] = list(self.blocking_refs)
        return payload


class UnsupportedAgentError(TaskledgerError):
    """Raised when the requested agent is not supported.

    Effects:
    pure
    """

    code = "UNSUPPORTED_AGENT"


class AgentNotInstalledError(TaskledgerError):
    """Raised when the requested agent executable is not available.

    Effects:
    pure
    """

    code = "AGENT_NOT_INSTALLED"


class LaunchError(TaskledgerError):
    """Raised when a child process cannot be prepared or started.

    Effects:
    pure
    """

    code = "LAUNCH_ERROR"
    error_type = "LaunchError"


def make_launch_error(message: str, exit_code: int) -> LaunchError:
    """Create a launch error with a command-contract exit code.

    Effects:
    pure
    """
    return LaunchError(message, exit_code=exit_code)


class TaskledgerRegistrationMissing(LaunchError):
    """Raised when a canonical Ledger project has no Taskledger registration.

    Effects:
    pure
    """

    code = "TASKLEDGER_REGISTRATION_MISSING"
    exit_code = 3  # UNAVAILABLE (registration missing)
    error_type = "TaskledgerRegistrationMissing"

    def __init__(
        self,
        *,
        project_root: str,
        manifest_path: str,
        tool_config_path: str,
        orphan_config_present: bool,
        ledgercore_code: str | None = None,
    ) -> None:
        orphan_text = (
            f"An existing Taskledger config was found at {tool_config_path}, but it "
            "is inactive until the manifest contains a Taskledger registration.\n"
            if orphan_config_present
            else ""
        )
        details: dict[str, object] = {
            "project_root": project_root,
            "manifest_path": manifest_path,
            "tool": "taskledger",
            "registration_present": False,
            "tool_config_path": tool_config_path,
            "orphan_config_present": orphan_config_present,
        }
        if ledgercore_code is not None:
            details["ledgercore_code"] = ledgercore_code
        super().__init__(
            f"TASKLEDGER_REGISTRATION_MISSING: Canonical Ledger project found at "
            f"{project_root}, but {manifest_path} does not register `taskledger`.\n"
            f"{orphan_text}Run `taskledger init` to add the canonical registration.\n"
            "Taskledger will not create a legacy `.taskledger` fallback inside a "
            "canonical Ledger project.",
            code=self.code,
            details=details,
            remediation=["Run `taskledger init` to add the canonical registration."],
        )


class OptionalCommandGroupUnavailable(LaunchError):
    """Report that an optional command group is not installed.

    Effects:
    pure
    """

    code = "OPTIONAL_COMMAND_GROUP_UNAVAILABLE"
    error_type = "OptionalCommandGroupUnavailable"


class NoActiveTask(LaunchError):
    """Report that no active task is available for a scoped command.

    Effects:
    pure
    """

    code = "NO_ACTIVE_TASK"
    exit_code = 3  # UNAVAILABLE (no active task)
    error_type = "NoActiveTask"

    def __init__(self) -> None:
        super().__init__(
            "No active task is set. Run `taskledger task activate <task-ref>` "
            "or pass `--task <task-ref>`.",
            remediation=[
                "Run `taskledger task list` to find a task.",
                "Run `taskledger task activate <task-ref>` to set the active task.",
                "Or pass `--task <task-ref>` to this command.",
            ],
        )


class InvalidPromptError(TaskledgerError):
    """Raised when prompt input is empty or invalid.

    Effects:
    pure
    """

    code = "INVALID_INPUT"
    exit_code = 2
    error_type = "ValidationError"


class NotFound(TaskledgerError):
    """Report that a requested Taskledger resource does not exist.

    Effects:
    pure
    """

    code = "NOT_FOUND"
    exit_code = 3  # UNAVAILABLE (not found)
    error_type = "NotFound"


class ValidationError(TaskledgerError):
    """Report invalid user input or domain values.

    Effects:
    pure
    """

    code = "VALIDATION_FAILED"
    exit_code = 1  # DOMAIN_FAILURE (validation failed)
    error_type = "ValidationError"


class InvalidStageTransition(TaskledgerError):
    """Report an operation that is invalid for the current lifecycle stage.

    Effects:
    pure
    """

    code = "INVALID_STAGE_TRANSITION"
    exit_code = 3
    error_type = "InvalidStageTransition"


class ApprovalRequired(TaskledgerError):
    """Report that a user decision or approval is required.

    Effects:
    pure
    """

    code = "APPROVAL_REQUIRED"
    exit_code = 3
    error_type = "ApprovalRequired"


class DependencyIncomplete(TaskledgerError):
    """Report an incomplete task dependency.

    Effects:
    pure
    """

    code = "DEPENDENCY_INCOMPLETE"
    exit_code = 3
    error_type = "DependencyIncomplete"


class LockConflict(LaunchError):
    """Report a conflict with an active Taskledger lock.

    Effects:
    pure
    """

    code = "LOCK_CONFLICT"
    exit_code = 4
    error_type = "LockConflict"


class StaleLockRequiresBreak(TaskledgerError):
    """Require explicit repair of a stale Taskledger lock.

    Effects:
    pure
    """

    code = "STALE_LOCK_REQUIRES_BREAK"
    exit_code = 4
    error_type = "StaleLockRequiresBreak"


class StorageCorruption(LaunchError):
    """Report corrupt canonical Taskledger storage.

    Effects:
    pure
    """

    code = "STORAGE_CORRUPTION"
    exit_code = 4  # CONFLICT (storage corruption)
    error_type = "StorageCorruption"


class CacheRecoveryFailed(LaunchError):
    """Report failure while rebuilding disposable indexes.

    Effects:
    pure
    """

    code = "TASKLEDGER_CACHE_RECOVERY_FAILED"
    exit_code = 4
    error_type = "CacheRecoveryFailed"


class ActiveTaskNotFound(StorageCorruption):
    """Report an invalid active-task pointer in persisted state.

    Effects:
    pure
    """

    code = "ACTIVE_TASK_NOT_FOUND"
    error_type = "StorageCorruption"


class IndexRebuildFailed(TaskledgerError):
    """Report failure while rebuilding disposable index state.

    Effects:
    pure
    """

    code = "INDEX_REBUILD_FAILED"
    exit_code = 4  # CONFLICT (index rebuild failed)
    error_type = "IndexRebuildFailed"
