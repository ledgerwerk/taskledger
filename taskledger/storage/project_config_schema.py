from __future__ import annotations

from dataclasses import dataclass, fields

from taskledger.storage.artifact_policy import ABSOLUTE_MAX_ARTIFACT_BYTES
from taskledger.storage.worker_pipeline_config import (
    VALID_WORKER_ACTOR_ROLES,
    VALID_WORKER_BASE_CONTEXTS,
    VALID_WORKER_LIFECYCLE_STAGES,
    VALID_WORKER_PIPELINE_MODES,
    VALID_WORKER_STEP_KINDS,
    VALID_WORKER_TEST_COMMAND_POLICIES,
    WorkerPipelineConfig,
)


@dataclass(slots=True, frozen=True)
class PromptProfile:
    name: str = "planning"
    profile: str = "balanced"
    question_policy: str = "ask_when_missing"
    max_required_questions: int = 5
    min_acceptance_criteria: int = 1
    todo_granularity: str = "implementation_steps"
    require_files: bool = True
    require_test_commands: bool = True
    require_expected_outputs: bool = True
    require_validation_hints: bool = True
    plan_body_detail: str = "normal"
    required_question_topics: tuple[str, ...] = ()
    extra_guidance: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "profile": self.profile,
            "question_policy": self.question_policy,
            "max_required_questions": self.max_required_questions,
            "min_acceptance_criteria": self.min_acceptance_criteria,
            "todo_granularity": self.todo_granularity,
            "require_files": self.require_files,
            "require_test_commands": self.require_test_commands,
            "require_expected_outputs": self.require_expected_outputs,
            "require_validation_hints": self.require_validation_hints,
            "plan_body_detail": self.plan_body_detail,
            "required_question_topics": list(self.required_question_topics),
            "extra_guidance": self.extra_guidance,
        }


@dataclass(slots=True, frozen=True)
class AgentLoggingConfig:
    enabled: bool = False
    capture_taskledger_cli: bool = True
    capture_managed_shell: bool = True
    capture_visible_stdout: bool = True
    capture_visible_stderr: bool = True
    capture_visible_combined: bool = True
    capture_payload_metadata: bool = True
    max_inline_chars: int = 4000
    store_full_output_artifacts: bool = True
    max_artifact_bytes: int | None = 2_000_000
    fail_on_logging_error: bool = False
    redact_patterns: tuple[str, ...] = ()
    capture_safe_read_only: bool = True
    capture_human_oriented: bool = True


@dataclass(slots=True, frozen=True)
class EventLoggingConfig:
    enabled: bool = True


@dataclass(slots=True, frozen=True)
class GitSyncProjectConfig:
    repo: str | None = None
    project_path: str | None = None
    remote: str = "origin"
    branch: str = "main"
    allow_active_locks: bool = False
    hooks: bool = False


@dataclass(slots=True, frozen=True)
class ProjectConfig:
    prompt_profile: PromptProfile | None = None
    agent_logging: AgentLoggingConfig = AgentLoggingConfig()
    event_logging: EventLoggingConfig = EventLoggingConfig()
    worker_pipeline: WorkerPipelineConfig | None = None
    artifact_max_bytes: int = ABSOLUTE_MAX_ARTIFACT_BYTES
    sync_git: GitSyncProjectConfig = GitSyncProjectConfig()


_DEFAULT_CONFIG = ProjectConfig()
DEFAULT_PROMPT_PROFILE = PromptProfile()


@dataclass(frozen=True, slots=True)
class ConfigKeyHelp:
    key: str
    description: str
    value_type: str
    allowed_values: tuple[str, ...] = ()
    default_value: object = None
    mutable: bool = True

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "key": self.key,
            "description": self.description,
            "value_type": self.value_type,
            "mutable": self.mutable,
        }
        if self.allowed_values:
            payload["allowed_values"] = list(self.allowed_values)
        if self.default_value is not None:
            payload["default_value"] = self.default_value
        return payload


PROJECT_CONFIG_KEY_SCHEMA: tuple[ConfigKeyHelp, ...] = (
    ConfigKeyHelp("config_version", "Config schema version.", "integer", mutable=False),
    ConfigKeyHelp(
        "taskledger_dir",
        "Path to the durable taskledger state directory.",
        "string",
        mutable=False,
    ),
    ConfigKeyHelp("project_uuid", "Stable project UUID.", "string", mutable=False),
    ConfigKeyHelp(
        "project_name",
        "Normalized project name used in sync contexts.",
        "string",
        mutable=False,
    ),
    ConfigKeyHelp(
        "ledger_ref",
        "Active ledger reference name.",
        "string",
        mutable=False,
    ),
    ConfigKeyHelp(
        "ledger_parent_ref", "Parent ledger reference name.", "string", mutable=False
    ),
    ConfigKeyHelp(
        "ledger_next_task_number",
        "Next task number for this ledger.",
        "integer",
        mutable=False,
    ),
    ConfigKeyHelp(
        "ledger_branch_guard",
        "Ledger branch guard policy.",
        "string",
        allowed_values=("off", "warn", "error"),
        mutable=False,
    ),
    ConfigKeyHelp(
        "ledger.code",
        "Stable code for this ledger.",
        "string",
        mutable=False,
    ),
    ConfigKeyHelp(
        "ledger.name",
        "Display name for this ledger.",
        "string",
        mutable=False,
    ),
    ConfigKeyHelp(
        "artifact_max_bytes",
        "Maximum stored size of a Taskledger-owned artifact file; may only lower "
        "the hard ceiling.",
        "integer",
        default_value=_DEFAULT_CONFIG.artifact_max_bytes,
    ),
    ConfigKeyHelp(
        "prompt_profiles.<profile>.profile",
        "Planning strictness profile.",
        "string",
        allowed_values=("balanced", "compact", "exploratory", "strict"),
        default_value=DEFAULT_PROMPT_PROFILE.profile,
    ),
    ConfigKeyHelp(
        "prompt_profiles.<profile>.question_policy",
        "How required planning questions are asked.",
        "string",
        allowed_values=("always_before_plan", "ask_when_missing", "minimal"),
        default_value=DEFAULT_PROMPT_PROFILE.question_policy,
    ),
    ConfigKeyHelp(
        "prompt_profiles.<profile>.max_required_questions",
        "Maximum required planning questions before proposing a plan.",
        "integer",
        default_value=DEFAULT_PROMPT_PROFILE.max_required_questions,
    ),
    ConfigKeyHelp(
        "prompt_profiles.<profile>.min_acceptance_criteria",
        "Minimum required acceptance criteria in plans.",
        "integer",
        default_value=DEFAULT_PROMPT_PROFILE.min_acceptance_criteria,
    ),
    ConfigKeyHelp(
        "prompt_profiles.<profile>.todo_granularity",
        "Expected planning todo granularity.",
        "string",
        allowed_values=("atomic", "implementation_steps", "minimal"),
        default_value=DEFAULT_PROMPT_PROFILE.todo_granularity,
    ),
    ConfigKeyHelp(
        "prompt_profiles.<profile>.require_files",
        "Require file links in plans.",
        "boolean",
        default_value=DEFAULT_PROMPT_PROFILE.require_files,
    ),
    ConfigKeyHelp(
        "prompt_profiles.<profile>.require_test_commands",
        "Require test commands in plans.",
        "boolean",
        default_value=DEFAULT_PROMPT_PROFILE.require_test_commands,
    ),
    ConfigKeyHelp(
        "prompt_profiles.<profile>.require_expected_outputs",
        "Require expected command outputs in plans.",
        "boolean",
        default_value=DEFAULT_PROMPT_PROFILE.require_expected_outputs,
    ),
    ConfigKeyHelp(
        "prompt_profiles.<profile>.require_validation_hints",
        "Require validation hints in plans.",
        "boolean",
        default_value=DEFAULT_PROMPT_PROFILE.require_validation_hints,
    ),
    ConfigKeyHelp(
        "prompt_profiles.<profile>.plan_body_detail",
        "Expected depth of the plan body narrative.",
        "string",
        allowed_values=("detailed", "normal", "terse"),
        default_value=DEFAULT_PROMPT_PROFILE.plan_body_detail,
    ),
    ConfigKeyHelp(
        "prompt_profiles.<profile>.required_question_topics",
        "Topics that must appear in required planning questions.",
        "array[string]",
        default_value=list(DEFAULT_PROMPT_PROFILE.required_question_topics),
    ),
    ConfigKeyHelp(
        "prompt_profiles.<profile>.extra_guidance",
        "Additional project guidance appended during planning.",
        "string|null",
    ),
    ConfigKeyHelp(
        "event_logging.enabled",
        "Enable task lifecycle event logging.",
        "boolean",
        default_value=False,
    ),
    ConfigKeyHelp(
        "sync.git.repo",
        "External Git repository path for sync state.",
        "string|null",
    ),
    ConfigKeyHelp(
        "sync.git.project_path",
        "Relative path inside sync.git.repo for this project state.",
        "string|null",
    ),
    ConfigKeyHelp(
        "sync.git.remote",
        "Git remote used for sync operations.",
        "string",
        default_value=_DEFAULT_CONFIG.sync_git.remote,
    ),
    ConfigKeyHelp(
        "sync.git.branch",
        "Git branch used for sync operations.",
        "string",
        default_value=_DEFAULT_CONFIG.sync_git.branch,
    ),
    ConfigKeyHelp(
        "sync.git.allow_active_locks",
        "Allow sync operations while active locks exist.",
        "boolean",
        default_value=_DEFAULT_CONFIG.sync_git.allow_active_locks,
    ),
    ConfigKeyHelp(
        "sync.git.hooks",
        "Enable Git hook integration for sync.",
        "boolean",
        default_value=_DEFAULT_CONFIG.sync_git.hooks,
    ),
    ConfigKeyHelp(
        "worker_pipeline.enabled",
        "Enable worker pipeline overlays.",
        "boolean",
        default_value=False,
    ),
    ConfigKeyHelp(
        "worker_pipeline.name",
        "Worker pipeline display name.",
        "string",
        default_value="worker-pipeline",
    ),
    ConfigKeyHelp(
        "worker_pipeline.mode",
        "Worker pipeline behavior mode.",
        "string",
        allowed_values=tuple(sorted(VALID_WORKER_PIPELINE_MODES)),
        default_value="available",
    ),
    ConfigKeyHelp(
        "worker_pipeline.steps",
        "Ordered worker pipeline step definitions.",
        "array[table]",
        default_value=[],
    ),
    ConfigKeyHelp(
        "worker_pipeline.steps[].id",
        "Worker step identifier.",
        "string",
    ),
    ConfigKeyHelp(
        "worker_pipeline.steps[].label",
        "Worker step display label.",
        "string",
    ),
    ConfigKeyHelp(
        "worker_pipeline.steps[].lifecycle_stage",
        "Lifecycle stage where the worker step applies.",
        "string",
        allowed_values=tuple(sorted(VALID_WORKER_LIFECYCLE_STAGES)),
    ),
    ConfigKeyHelp(
        "worker_pipeline.steps[].base_context",
        "Base context renderer used for this step.",
        "string",
        allowed_values=tuple(sorted(VALID_WORKER_BASE_CONTEXTS)),
    ),
    ConfigKeyHelp(
        "worker_pipeline.steps[].actor_role",
        "Actor role expected for this step.",
        "string|null",
        allowed_values=tuple(sorted(VALID_WORKER_ACTOR_ROLES)),
    ),
    ConfigKeyHelp(
        "worker_pipeline.steps[].kind",
        "Worker step semantic kind.",
        "string",
        allowed_values=tuple(sorted(VALID_WORKER_STEP_KINDS)),
        default_value="custom",
    ),
    ConfigKeyHelp(
        "worker_pipeline.steps[].description",
        "Worker step description text.",
        "string|null",
    ),
    ConfigKeyHelp(
        "worker_pipeline.steps[].required_output",
        "Required output checklist for the step.",
        "array[string]",
        default_value=[],
    ),
    ConfigKeyHelp(
        "worker_pipeline.steps[].must_not",
        "Disallowed behavior checklist for the step.",
        "array[string]",
        default_value=[],
    ),
    ConfigKeyHelp(
        "worker_pipeline.steps[].todo_tag",
        "Todo tag associated with this step.",
        "string|null",
    ),
    ConfigKeyHelp(
        "worker_pipeline.steps[].test_command_policy",
        "How test command failures are handled for this step.",
        "string",
        allowed_values=tuple(sorted(VALID_WORKER_TEST_COMMAND_POLICIES)),
        default_value="none",
    ),
)


def _agent_logging_key(name: str) -> ConfigKeyHelp:
    default = getattr(_DEFAULT_CONFIG.agent_logging, name)
    if isinstance(default, bool):
        value_type = "boolean"
    elif isinstance(default, int):
        value_type = "integer"
    else:
        value_type = "array[string]"
    return ConfigKeyHelp(
        f"agent_logging.{name}",
        "Agent command logging setting.",
        value_type,
        default_value=default,
    )


AGENT_LOGGING_SCHEMA = {
    item.name: _agent_logging_key(item.name) for item in fields(AgentLoggingConfig)
}
PROJECT_CONFIG_KEY_SCHEMA += tuple(
    AGENT_LOGGING_SCHEMA[key] for key in sorted(AGENT_LOGGING_SCHEMA)
)


def _section_schema(prefix: str) -> dict[str, ConfigKeyHelp]:
    return {
        entry.key.removeprefix(prefix): entry
        for entry in PROJECT_CONFIG_KEY_SCHEMA
        if entry.key.startswith(prefix)
    }


PROMPT_PROFILE_SCHEMA = _section_schema("prompt_profiles.<profile>.")
SYNC_GIT_SCHEMA = _section_schema("sync.git.")
EVENT_LOGGING_SCHEMA = _section_schema("event_logging.")
SUPPORTED_PROJECT_CONFIG_KEYS = frozenset(
    entry.key.split(".", 1)[0] for entry in PROJECT_CONFIG_KEY_SCHEMA
)
LEGACY_PROJECT_CONFIG_KEYS = frozenset(
    entry.key
    for entry in PROJECT_CONFIG_KEY_SCHEMA
    if not entry.mutable and "." not in entry.key and entry.key != "config_version"
)
