"""Shared command inventory constants and record types."""

from __future__ import annotations

from typing import Literal, NamedTuple

STABLE_FOR_AGENTS = "stable_for_agents"
BETA_FOR_AGENTS = "beta_for_agents"
HUMAN_ORIENTED = "human_oriented"
REPAIR = "repair"

# ── surface constants ─────────────────────────────────────────────────
PRIMARY = "primary"
SUPPORT = "support"
ADVANCED = "advanced"
HUMAN = "human"
REPAIR_SURFACE = "repair"
MIGRATION = "migration"

# ── phase constants ───────────────────────────────────────────────────
PHASE_SETUP = "setup"
PHASE_PLANNING = "planning"
PHASE_APPROVAL = "approval"
PHASE_IMPLEMENTATION = "implementation"
PHASE_REVIEW = "review"
PHASE_VALIDATION = "validation"
PHASE_REPORTING = "reporting"
PHASE_TRANSFER = "transfer"
PHASE_RELEASE = "release"
PHASE_REPAIR = "repair"

# ── tier constants ────────────────────────────────────────────────────
TIER_CRITICAL = "critical"
TIER_NORMAL = "normal"
TIER_RARE = "rare"

# ── effect constants ─────────────────────────────────────────────────
EFFECT_NONE = "none"
EFFECT_READ = "read"
EFFECT_WRITE = "write"
EXTERNAL_NONE = "none"
EXTERNAL_FILE_WRITE = "file_write"
EXTERNAL_PROCESS_EXEC = "process_exec"
EXTERNAL_SERVER_SOCKET = "server_socket"
TARGETING_NONE = "none"
TARGETING_ACTIVE_DEFAULT = "active_default"
TARGETING_EXPLICIT_TASK_OPTION = "explicit_task_option"
TARGETING_POSITIONAL_RESOURCE = "positional_resource"
TARGETING_POSITIONAL_OR_ACTIVE = "positional_resource_or_active"
TARGETING_EXPLICIT_REQUIRED = "explicit_target_required"

AGENT_GOLDEN_PATH_COMMANDS: tuple[str, ...] = (
    "actor whoami",
    "usage",
    "task active",
    "task show",
    "task create",
    "task activate",
    "task follow-up",
    "next-action",
    "context",
    "trace",
    "can",
    "plan start",
    "plan template",
    "plan upsert",
    "plan lint",
    "plan accept",
    "question add",
    "question add-many",
    "question answer",
    "question answer-many",
    "question status",
    "question answers",
    "todo next",
    "todo show",
    "todo start",
    "todo done",
    "todo status",
    "implement start",
    "implement resume",
    "implement change",
    "implement scan-changes",
    "implement finish",
    "implement snapshot refresh",
    "validate start",
    "validate resume",
    "validate status",
    "validate command",
    "validate check",
    "validate finish",
    "review record",
    "handoff create",
    "handoff review",
    "handoff show",
    "handoff claim",
    "handoff release",
    "handoff retarget",
    "handoff close",
)


class CommandSpec(NamedTuple):
    """Describe one registered command's agent-facing metadata.

    Effects:
    pure
    """

    audience: str
    effect: str
    surface: str
    phase: str
    tier: str = TIER_NORMAL
    deprecated: bool = False
    replaced_by: str = ""
    ledger_effect: str = ""
    workspace_effect: str = ""
    external_effect: str = ""
    agent_safe: bool = True
    targeting: str = TARGETING_NONE
    deprecated_since: str | None = None
    remove_in: str | None = None


class CommandDisposition(NamedTuple):
    """Describe how a legacy command name is handled.

    Effects:
    pure
    """

    action: Literal["REMOVE", "MERGE", "MOVE"]
    target: str | None = None
