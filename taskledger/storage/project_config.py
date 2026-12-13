from __future__ import annotations

import importlib
import re
from pathlib import Path
from typing import Protocol, cast

from ledgercore.refs import normalize_ref_token

from taskledger.errors import LaunchError
from taskledger.storage.artifact_policy import (
    validate_artifact_limit,
)
from taskledger.storage.project_config_schema import (
    _DEFAULT_CONFIG,
    AGENT_LOGGING_SCHEMA,
    DEFAULT_PROMPT_PROFILE,
    EVENT_LOGGING_SCHEMA,
    LEGACY_PROJECT_CONFIG_KEYS,
    PROMPT_PROFILE_SCHEMA,
    SUPPORTED_PROJECT_CONFIG_KEYS,
    SYNC_GIT_SCHEMA,
    AgentLoggingConfig,
    EventLoggingConfig,
    GitSyncProjectConfig,
    ProjectConfig,
    PromptProfile,
)
from taskledger.storage.project_identity import normalize_project_name
from taskledger.storage.worker_pipeline_config import (
    parse_worker_pipeline,
    validate_worker_pipeline,
)


class _ProjectConfigPaths(Protocol):
    @property
    def config_path(self) -> Path: ...


try:
    tomllib = importlib.import_module("tomllib")
except ModuleNotFoundError:  # pragma: no cover - exercised on Python 3.10
    tomllib = importlib.import_module("tomli")

WORKFLOW_CONFIG_KEYS = frozenset(
    {
        "prompt_profiles",
        "agent_logging",
        "event_logging",
        "worker_pipeline",
        "artifact_max_bytes",
    }
)
REMOVED_PROJECT_CONFIG_KEYS = frozenset(
    {
        "default_memory_update_mode",
        "default_file_render_mode",
        "default_save_run_reports",
        "default_source_max_chars",
        "default_total_source_max_chars",
        "default_source_head_lines",
        "default_source_tail_lines",
        "default_context_order",
        "workflow_schema",
        "project_context",
        "artifact_rules",
        "default_artifact_order",
    }
)
SYNC_CONFIG_KEYS = frozenset({"sync"})
MAX_EXTRA_GUIDANCE_CHARS = 4000


def load_project_config_overrides(paths: _ProjectConfigPaths) -> dict[str, object]:
    """Load supported workflow overrides from the project config.

    Effects:
    filesystem-read
    """
    data = load_project_config_document(paths.config_path)
    if data.get("config_version") == 3:
        _load_canonical_document(paths.config_path)
    return {key: value for key, value in data.items() if key in WORKFLOW_CONFIG_KEYS}


def load_project_config_document(path: Path) -> dict[str, object]:
    """Read and validate a project TOML document.

    Effects:
    filesystem-read
    """
    if not path.exists():
        return {}
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise LaunchError(f"Failed to read {path}: {exc}") from exc
    if not text:
        return {}
    try:
        data = tomllib.loads(text)
    except Exception as exc:  # pragma: no cover - tomllib type varies by runtime
        raise LaunchError(f"Invalid project config {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise LaunchError(f"Invalid project config {path}: expected a TOML table.")
    _validate_project_config_overrides(data, path)
    return data


def merge_project_config(
    overrides: dict[str, object], *, base: ProjectConfig | None = None
) -> ProjectConfig:
    """Merge validated overrides with the default or supplied config.

    Effects:
    pure
    """
    if base is None:
        base = _DEFAULT_CONFIG
    artifact_max_bytes = validate_artifact_limit(
        overrides.get("artifact_max_bytes", base.artifact_max_bytes),
        source="Project config artifact_max_bytes",
    )
    prompt_profile = _parse_prompt_profile(
        overrides.get("prompt_profiles"), base.prompt_profile
    )
    agent_logging = _parse_agent_logging(
        overrides.get("agent_logging"), base.agent_logging
    )
    event_logging = _parse_event_logging(
        overrides.get("event_logging"), base.event_logging
    )
    worker_pipeline = parse_worker_pipeline(
        overrides.get("worker_pipeline"), base.worker_pipeline
    )
    sync_git = _parse_sync_git_config(overrides.get("sync"), base.sync_git)
    return ProjectConfig(
        prompt_profile=prompt_profile,
        agent_logging=agent_logging,
        event_logging=event_logging,
        worker_pipeline=worker_pipeline,
        artifact_max_bytes=artifact_max_bytes,
        sync_git=sync_git,
    )


def _validate_project_config_overrides(data: dict[str, object], path: Path) -> None:
    for key in data:
        if key in {
            "ledger",
            "ledger_ref",
            "ledger_parent_ref",
            "ledger_next_task_number",
            "ledger_branch_guard",
        }:
            continue
        if key in REMOVED_PROJECT_CONFIG_KEYS:
            raise LaunchError(
                f"Project config key '{key}' was removed in Taskledger 0.8.0. "
                f"Delete it from {path}; this legacy context-composition setting "
                "is no longer configurable."
            )
        if key not in SUPPORTED_PROJECT_CONFIG_KEYS:
            raise LaunchError(f"Unsupported project config key '{key}' in {path}")
    config_version = data.get("config_version")
    if config_version is not None and config_version not in (1, 2, 3):
        raise LaunchError(
            f"Project config key 'config_version' must be 1, 2, or 3 in {path}"
        )
    taskledger_dir = data.get("taskledger_dir")
    if taskledger_dir is not None and not isinstance(taskledger_dir, str):
        raise LaunchError(
            f"Project config key 'taskledger_dir' must be a string in {path}"
        )
    project_name = data.get("project_name")
    if project_name is not None:
        try:
            normalize_project_name(project_name)
        except LaunchError as exc:
            raise LaunchError(
                f"Project config key 'project_name' is invalid in {path}: {exc}"
            ) from exc
    _validate_legacy_ledger_identity(data.get("ledger"), path)
    if "artifact_max_bytes" in data:
        validate_artifact_limit(
            data["artifact_max_bytes"],
            source=f"Project config key 'artifact_max_bytes' in {path}",
        )

    prompt_profiles = data.get("prompt_profiles")
    if prompt_profiles is not None:
        if not isinstance(prompt_profiles, dict):
            raise LaunchError(
                f"Project config key 'prompt_profiles' must be a table in {path}"
            )
        for profile_name, profile_data in prompt_profiles.items():
            if not isinstance(profile_data, dict):
                raise LaunchError(
                    f"Project config prompt_profiles.{profile_name} "
                    f"must be a table in {path}"
                )
            _validate_prompt_profile(profile_name, profile_data, path)
    _validate_agent_logging(data.get("agent_logging"), path)
    _validate_event_logging(data.get("event_logging"), path)
    validate_worker_pipeline(data.get("worker_pipeline"), path)
    _validate_sync_config(data.get("sync"), path)


def _validate_legacy_ledger_identity(raw: object, path: Path) -> None:
    if raw is None:
        return
    if not isinstance(raw, dict):
        raise LaunchError(f"Project config key 'ledger' must be a table in {path}")
    unknown = set(raw) - {"code", "name"}
    if unknown:
        raise LaunchError(
            f"Unsupported [ledger] key(s) in {path}: {', '.join(sorted(unknown))}"
        )
    code = raw.get("code", "tl")
    name = raw.get("name", "taskledger")
    if not isinstance(code, str):
        raise LaunchError(
            f"Project config key 'ledger.code' must be a string in {path}"
        )
    if not isinstance(name, str):
        raise LaunchError(
            f"Project config key 'ledger.name' must be a string in {path}"
        )
    try:
        normalize_ref_token(code, label="ledger code")
    except Exception as exc:
        raise LaunchError(
            f"Project config key 'ledger.code' is invalid in {path}: {exc}"
        ) from exc
    name_stripped = name.strip()
    if not name_stripped or any(ch in name_stripped for ch in ("\n", "\r", "\t")):
        raise LaunchError(f"Project config key 'ledger.name' is invalid in {path}")


def _validate_sync_config(raw: object, path: Path) -> None:
    if raw is None:
        return
    if not isinstance(raw, dict):
        raise LaunchError(f"Project config key 'sync' must be a table in {path}")
    sync_git = raw.get("git")
    if sync_git is None:
        return
    if not isinstance(sync_git, dict):
        raise LaunchError(f"Project config key 'sync.git' must be a table in {path}")
    for key in sync_git:
        if key not in SYNC_GIT_SCHEMA:
            raise LaunchError(f"Unknown sync.git key '{key}' in {path}")
    for key, entry in SYNC_GIT_SCHEMA.items():
        if not entry.value_type.startswith("string"):
            continue
        value = sync_git.get(key)
        if value is not None and not isinstance(value, str):
            raise LaunchError(f"sync.git.{key} must be a string in {path}")
    project_path = sync_git.get("project_path")
    if isinstance(project_path, str):
        candidate = Path(project_path)
        if (
            candidate.is_absolute()
            or project_path.startswith("/")
            or ".." in candidate.parts
        ):
            raise LaunchError(
                "sync.git.project_path must be relative and must not escape repo "
                f"in {path}"
            )
    for key, entry in SYNC_GIT_SCHEMA.items():
        if entry.value_type != "boolean":
            continue
        value = sync_git.get(key)
        if value is not None and not isinstance(value, bool):
            raise LaunchError(f"sync.git.{key} must be a boolean in {path}")


def _parse_sync_git_config(
    raw: object,
    base: GitSyncProjectConfig,
) -> GitSyncProjectConfig:
    if raw is None or not isinstance(raw, dict):
        return base
    sync_git_raw = raw.get("git")
    if not isinstance(sync_git_raw, dict):
        return base
    return GitSyncProjectConfig(
        repo=(
            sync_git_raw["repo"]
            if isinstance(sync_git_raw.get("repo"), str)
            else base.repo
        ),
        project_path=(
            sync_git_raw["project_path"]
            if isinstance(sync_git_raw.get("project_path"), str)
            else base.project_path
        ),
        remote=(
            sync_git_raw["remote"]
            if isinstance(sync_git_raw.get("remote"), str)
            else base.remote
        ),
        branch=(
            sync_git_raw["branch"]
            if isinstance(sync_git_raw.get("branch"), str)
            else base.branch
        ),
        allow_active_locks=(
            sync_git_raw["allow_active_locks"]
            if isinstance(sync_git_raw.get("allow_active_locks"), bool)
            else base.allow_active_locks
        ),
        hooks=(
            sync_git_raw["hooks"]
            if isinstance(sync_git_raw.get("hooks"), bool)
            else base.hooks
        ),
    )


def _project_config_error(message: str, path: Path | None) -> str:
    if path is None:
        return message
    return f"{message} in {path}"


def _validate_prompt_profile(name: str, data: dict[str, object], path: Path) -> None:
    unknown_keys = data.keys() - PROMPT_PROFILE_SCHEMA.keys()
    if unknown_keys:
        sorted_keys = ", ".join(sorted(unknown_keys))
        raise LaunchError(
            f"Unknown prompt profile keys in {path}: "
            f"prompt_profiles.{name}: {sorted_keys}"
        )
    for key, entry in PROMPT_PROFILE_SCHEMA.items():
        allowed = entry.allowed_values
        value = data.get(key)
        if allowed and value is not None and value not in frozenset(allowed):
            label = "profile value" if key == "profile" else key
            raise LaunchError(
                f"Invalid {label} '{value}' in prompt_profiles.{name} in {path}. "
                f"Valid: {', '.join(allowed)}"
            )
    for int_key, entry in PROMPT_PROFILE_SCHEMA.items():
        if entry.value_type != "integer":
            continue
        val = data.get(int_key)
        if val is not None and not isinstance(val, int):
            raise LaunchError(
                f"prompt_profiles.{name}.{int_key} must be an integer in {path}"
            )
        if val is not None and val < 1:
            raise LaunchError(
                f"prompt_profiles.{name}.{int_key} must be positive in {path}"
            )
    for bool_key, entry in PROMPT_PROFILE_SCHEMA.items():
        if entry.value_type != "boolean":
            continue
        val = data.get(bool_key)
        if val is not None and not isinstance(val, bool):
            raise LaunchError(
                f"prompt_profiles.{name}.{bool_key} must be a boolean in {path}"
            )
    topics = data.get("required_question_topics")
    if topics is not None and (
        not isinstance(topics, list) or not all(isinstance(t, str) for t in topics)
    ):
        raise LaunchError(
            f"prompt_profiles.{name}.required_question_topics "
            f"must be a list of strings in {path}"
        )
    extra = data.get("extra_guidance")
    if extra is not None:
        if not isinstance(extra, str):
            raise LaunchError(
                f"prompt_profiles.{name}.extra_guidance must be a string in {path}"
            )
        if len(extra) > MAX_EXTRA_GUIDANCE_CHARS:
            raise LaunchError(
                f"prompt_profiles.{name}.extra_guidance exceeds "
                f"{MAX_EXTRA_GUIDANCE_CHARS} characters in {path}"
            )


def _parse_prompt_profile(
    raw: object, base: PromptProfile | None
) -> PromptProfile | None:
    if raw is None:
        return base
    if not isinstance(raw, dict):
        return base
    planning = raw.get("planning")
    if planning is None:
        return base
    if not isinstance(planning, dict):
        return base
    topics_raw = planning.get("required_question_topics")
    defaults = DEFAULT_PROMPT_PROFILE
    topics = defaults.required_question_topics
    if isinstance(topics_raw, list | tuple):
        topics = tuple(str(t) for t in topics_raw)
    return PromptProfile(
        profile=str(planning.get("profile", defaults.profile)),
        question_policy=str(planning.get("question_policy", defaults.question_policy)),
        max_required_questions=int(
            planning.get("max_required_questions", defaults.max_required_questions)
        ),
        min_acceptance_criteria=int(
            planning.get("min_acceptance_criteria", defaults.min_acceptance_criteria)
        ),
        todo_granularity=str(
            planning.get("todo_granularity", defaults.todo_granularity)
        ),
        require_files=bool(planning.get("require_files", defaults.require_files)),
        require_test_commands=bool(
            planning.get("require_test_commands", defaults.require_test_commands)
        ),
        require_expected_outputs=bool(
            planning.get("require_expected_outputs", defaults.require_expected_outputs)
        ),
        require_validation_hints=bool(
            planning.get("require_validation_hints", defaults.require_validation_hints)
        ),
        plan_body_detail=str(
            planning.get("plan_body_detail", defaults.plan_body_detail)
        ),
        required_question_topics=topics,
        extra_guidance=(
            str(planning["extra_guidance"]) if "extra_guidance" in planning else None
        ),
    )


def _validate_agent_logging(raw: object, path: Path) -> None:
    if raw is None:
        return
    if not isinstance(raw, dict):
        raise LaunchError(
            f"Project config key 'agent_logging' must be a table in {path}"
        )
    unknown = raw.keys() - AGENT_LOGGING_SCHEMA.keys()
    if unknown:
        joined = ", ".join(sorted(unknown))
        raise LaunchError(f"Unknown agent_logging keys in {path}: {joined}")

    for key, entry in AGENT_LOGGING_SCHEMA.items():
        if entry.value_type != "boolean":
            continue
        value = raw.get(key)
        if value is not None and not isinstance(value, bool):
            raise LaunchError(f"agent_logging.{key} must be a boolean in {path}")

    max_inline = raw.get("max_inline_chars")
    if max_inline is not None and (not isinstance(max_inline, int) or max_inline <= 0):
        raise LaunchError(
            f"agent_logging.max_inline_chars must be a positive integer in {path}"
        )

    max_artifact_bytes = raw.get("max_artifact_bytes")
    if max_artifact_bytes is not None and (
        isinstance(max_artifact_bytes, bool)
        or not isinstance(max_artifact_bytes, int)
        or max_artifact_bytes <= 0
    ):
        raise LaunchError(
            f"agent_logging.max_artifact_bytes must be a positive integer in {path}"
        )

    redact_patterns = raw.get("redact_patterns")
    if redact_patterns is None:
        return
    if not isinstance(redact_patterns, list) or not all(
        isinstance(item, str) for item in redact_patterns
    ):
        raise LaunchError(
            f"agent_logging.redact_patterns must be a list of strings in {path}"
        )
    for pattern in redact_patterns:
        try:
            re.compile(pattern)
        except re.error as exc:
            raise LaunchError(
                f"Invalid regex in agent_logging.redact_patterns in {path}: {exc}"
            ) from exc


def _parse_agent_logging(
    raw: object,
    base: AgentLoggingConfig,
) -> AgentLoggingConfig:
    if raw is None or not isinstance(raw, dict):
        return base
    return AgentLoggingConfig(
        enabled=bool(raw.get("enabled", base.enabled)),
        capture_taskledger_cli=bool(
            raw.get("capture_taskledger_cli", base.capture_taskledger_cli)
        ),
        capture_managed_shell=bool(
            raw.get("capture_managed_shell", base.capture_managed_shell)
        ),
        capture_visible_stdout=bool(
            raw.get("capture_visible_stdout", base.capture_visible_stdout)
        ),
        capture_visible_stderr=bool(
            raw.get("capture_visible_stderr", base.capture_visible_stderr)
        ),
        capture_visible_combined=bool(
            raw.get("capture_visible_combined", base.capture_visible_combined)
        ),
        capture_payload_metadata=bool(
            raw.get("capture_payload_metadata", base.capture_payload_metadata)
        ),
        max_inline_chars=int(raw.get("max_inline_chars", base.max_inline_chars)),
        store_full_output_artifacts=bool(
            raw.get(
                "store_full_output_artifacts",
                base.store_full_output_artifacts,
            )
        ),
        max_artifact_bytes=cast(
            int | None,
            raw.get("max_artifact_bytes", base.max_artifact_bytes),
        ),
        fail_on_logging_error=bool(
            raw.get("fail_on_logging_error", base.fail_on_logging_error)
        ),
        redact_patterns=tuple(
            str(item) for item in raw.get("redact_patterns", base.redact_patterns)
        ),
        capture_safe_read_only=bool(
            raw.get("capture_safe_read_only", base.capture_safe_read_only)
        ),
        capture_human_oriented=bool(
            raw.get("capture_human_oriented", base.capture_human_oriented)
        ),
    )


def _validate_event_logging(raw: object, path: Path) -> None:
    if raw is None:
        return
    if not isinstance(raw, dict):
        raise LaunchError(
            f"Project config key 'event_logging' must be a table in {path}"
        )
    unknown = raw.keys() - EVENT_LOGGING_SCHEMA.keys()
    if unknown:
        joined = ", ".join(sorted(unknown))
        raise LaunchError(f"Unknown event_logging keys in {path}: {joined}")
    enabled = raw.get("enabled")
    if enabled is not None and not isinstance(enabled, bool):
        raise LaunchError(f"event_logging.enabled must be a boolean in {path}")


def _parse_event_logging(
    raw: object,
    base: EventLoggingConfig,
) -> EventLoggingConfig:
    if raw is None or not isinstance(raw, dict):
        return base
    return EventLoggingConfig(
        enabled=bool(raw.get("enabled", base.enabled)),
    )


def load_canonical_project_config(path: Path) -> ProjectConfig:
    """Load version-3 config without accepting legacy topology or state keys.

    Effects:
    filesystem-read
    """
    document = _load_canonical_document(path)
    stable = {
        key: value
        for key, value in document.items()
        if key in WORKFLOW_CONFIG_KEYS or key in SYNC_CONFIG_KEYS
    }
    return merge_project_config(stable)


def render_canonical_taskledger_config(
    config: ProjectConfig | None = None,
    *,
    config_version: int = 3,
) -> str:
    """Render the canonical minimal Taskledger TOML configuration.

    Effects:
    pure
    """
    del config
    if config_version != 3:
        raise LaunchError("Canonical Taskledger config version must be 3.")
    return (
        "# Project-local Taskledger configuration.\n"
        "# Storage topology belongs to Ledgercore.\n"
        "config_version = 3\n"
    )


def _load_canonical_document(path: Path) -> dict[str, object]:
    if not path.exists():
        raise LaunchError(f"Missing canonical Taskledger config {path}.")
    try:
        text = path.read_text(encoding="utf-8")
        data = tomllib.loads(text)
    except (OSError, ValueError) as exc:
        raise LaunchError(f"Invalid canonical Taskledger config {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise LaunchError(
            f"Invalid canonical Taskledger config {path}: expected a TOML table."
        )
    version = data.get("config_version")
    if version != 3:
        raise LaunchError(
            f"Canonical Taskledger config {path} must have config_version = 3, "
            f"got {version!r}."
        )
    forbidden = LEGACY_PROJECT_CONFIG_KEYS | {
        "workspace_root",
        "workspace_provider",
        "storage_mode",
        "sibling_ledger_root",
    }
    found = sorted(forbidden.intersection(data))
    if found:
        raise LaunchError(
            f"Canonical Taskledger config {path} contains forbidden legacy fields: "
            f"{', '.join(found)}"
        )
    sync = data.get("sync")
    if isinstance(sync, dict):
        sync_git = sync.get("git")
        if isinstance(sync_git, dict) and any(
            key in sync_git for key in ("repo", "project_path")
        ):
            raise LaunchError(
                f"Canonical Taskledger config {path} cannot select storage with "
                "sync.git.repo or sync.git.project_path."
            )
    _validate_project_config_overrides(
        {key: value for key, value in data.items() if key != "config_version"}, path
    )
    return data
