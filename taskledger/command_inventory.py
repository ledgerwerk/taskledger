"""Command metadata inventory."""

from __future__ import annotations

from taskledger.command_inventory_core import COMMAND_METADATA_CORE
from taskledger.command_inventory_tail import COMMAND_METADATA_TAIL
from taskledger.command_inventory_types import (
    ADVANCED,
    AGENT_GOLDEN_PATH_COMMANDS,
    BETA_FOR_AGENTS,
    EFFECT_NONE,
    EFFECT_READ,
    EFFECT_WRITE,
    EXTERNAL_FILE_WRITE,
    EXTERNAL_NONE,
    EXTERNAL_PROCESS_EXEC,
    EXTERNAL_SERVER_SOCKET,
    HUMAN,
    HUMAN_ORIENTED,
    MIGRATION,
    PHASE_APPROVAL,
    PHASE_IMPLEMENTATION,
    PHASE_PLANNING,
    PHASE_RELEASE,
    PHASE_REPAIR,
    PHASE_REPORTING,
    PHASE_REVIEW,
    PHASE_SETUP,
    PHASE_TRANSFER,
    PHASE_VALIDATION,
    PRIMARY,
    REPAIR,
    REPAIR_SURFACE,
    STABLE_FOR_AGENTS,
    SUPPORT,
    TARGETING_ACTIVE_DEFAULT,
    TARGETING_EXPLICIT_REQUIRED,
    TARGETING_EXPLICIT_TASK_OPTION,
    TARGETING_NONE,
    TARGETING_POSITIONAL_OR_ACTIVE,
    TARGETING_POSITIONAL_RESOURCE,
    TIER_CRITICAL,
    TIER_NORMAL,
    TIER_RARE,
    CommandDisposition,
    CommandSpec,
)

COMMAND_METADATA: dict[str, CommandSpec] = {
    **COMMAND_METADATA_CORE,
    **COMMAND_METADATA_TAIL,
}


COMMAND_DISPOSITIONS: dict[str, CommandDisposition] = {
    "plan approve": CommandDisposition("MERGE", "plan accept"),
    "storage migration": CommandDisposition("MOVE", "migrate journal"),
    "storage migration status": CommandDisposition("MOVE", "migrate journal status"),
    "storage migration recover": CommandDisposition("MOVE", "migrate journal recover"),
    "storage move": CommandDisposition("MOVE", "migrate apply"),
    "search": CommandDisposition("REMOVE"),
    "grep": CommandDisposition("REMOVE"),
    "symbols": CommandDisposition("REMOVE"),
    "deps": CommandDisposition("REMOVE"),
}


def top_level_command_names() -> frozenset[str]:
    """Return top-level command names derived from the authoritative registry."""
    return frozenset(path.split(maxsplit=1)[0] for path in COMMAND_METADATA)


# ── Family schema mapping helpers ─────────────────────────────────────


def _map_audience(audience: str) -> str:
    """Map Taskledger audience to family audience."""
    return {
        STABLE_FOR_AGENTS: "agent",
        BETA_FOR_AGENTS: "agent",
        HUMAN_ORIENTED: "human",
        REPAIR: "both",
    }.get(audience, "both")


def _map_stability(audience: str, deprecated: bool) -> str:
    """Map Taskledger audience/deprecated to family stability."""
    if deprecated:
        return "deprecated"
    return {
        STABLE_FOR_AGENTS: "stable",
        BETA_FOR_AGENTS: "beta",
        HUMAN_ORIENTED: "stable",
        REPAIR: "stable",
    }.get(audience, "stable")


def _map_effect(effect: str, external_effect: str) -> str:
    """Map Taskledger effect to family effect."""
    if external_effect == EXTERNAL_PROCESS_EXEC:
        return "external-process"
    if external_effect == EXTERNAL_FILE_WRITE:
        return "external-write"
    if effect == EFFECT_WRITE:
        return "workspace-write"
    if effect == "ledger_mutation":
        return "ledger-write"
    return "read"


def _map_requires_workspace(effect: str) -> bool:
    """Determine if command requires workspace."""
    return effect not in {EFFECT_NONE}


def _map_targeting(targeting: str) -> str:
    """Map Taskledger targeting to family targeting."""
    return {
        TARGETING_NONE: "none",
        TARGETING_ACTIVE_DEFAULT: "positional_resource_or_active",
        TARGETING_EXPLICIT_TASK_OPTION: "positional_resource_or_active",
        TARGETING_POSITIONAL_RESOURCE: "positional_resource",
        TARGETING_POSITIONAL_OR_ACTIVE: "positional_resource_or_active",
        TARGETING_EXPLICIT_REQUIRED: "positional_resource",
    }.get(targeting, "none")


def get_command_family_metadata(path: str) -> dict[str, object]:
    """Get family-schema metadata for a command path."""
    spec = COMMAND_METADATA.get(path)
    if spec is None:
        return {}
    return {
        "path": path,
        "summary": "",  # summaries come from command help text
        "audience": _map_audience(spec.audience),
        "stability": _map_stability(spec.audience, spec.deprecated),
        "effect": _map_effect(spec.effect, spec.external_effect),
        "requires_workspace": _map_requires_workspace(spec.effect),
        "requires_active_record": spec.targeting
        in {
            TARGETING_ACTIVE_DEFAULT,
            TARGETING_EXPLICIT_TASK_OPTION,
            TARGETING_POSITIONAL_OR_ACTIVE,
        },
        "targeting": _map_targeting(spec.targeting),
        "supports_json": True,
        "aliases": (),
        "deprecated": spec.deprecated,
        "replacement": spec.replaced_by or None,
        "deprecated_since": spec.deprecated_since,
        "remove_in": spec.remove_in,
        "extensions": {
            "taskledger": {
                "surface": spec.surface,
                "phase": spec.phase,
                "tier": spec.tier,
                "ledger_effect": spec.ledger_effect,
                "workspace_effect": spec.workspace_effect,
                "external_effect": spec.external_effect,
                "agent_safe": spec.agent_safe,
            }
        },
    }


def get_all_command_family_metadata() -> dict[str, dict[str, object]]:
    """Get family-schema metadata for all registered commands."""
    return {path: get_command_family_metadata(path) for path in COMMAND_METADATA}


# ── Command summaries (from CLI help text) ──────────────────────────────

COMMAND_SUMMARIES: dict[str, str] = {}


def register_command_summary(path: str, summary: str) -> None:
    """Register a command summary from CLI help text."""
    COMMAND_SUMMARIES[path] = summary


def get_command_summary(path: str) -> str:
    """Get a command summary, falling back to empty string."""
    return COMMAND_SUMMARIES.get(path, "")


__all__ = [
    "ADVANCED",
    "AGENT_GOLDEN_PATH_COMMANDS",
    "BETA_FOR_AGENTS",
    "COMMAND_DISPOSITIONS",
    "COMMAND_METADATA",
    "COMMAND_SUMMARIES",
    "EFFECT_NONE",
    "EFFECT_READ",
    "EFFECT_WRITE",
    "EXTERNAL_FILE_WRITE",
    "EXTERNAL_NONE",
    "EXTERNAL_PROCESS_EXEC",
    "EXTERNAL_SERVER_SOCKET",
    "HUMAN",
    "HUMAN_ORIENTED",
    "MIGRATION",
    "PHASE_APPROVAL",
    "PHASE_IMPLEMENTATION",
    "PHASE_PLANNING",
    "PHASE_RELEASE",
    "PHASE_REPAIR",
    "PHASE_REPORTING",
    "PHASE_REVIEW",
    "PHASE_SETUP",
    "PHASE_TRANSFER",
    "PHASE_VALIDATION",
    "PRIMARY",
    "REPAIR",
    "REPAIR_SURFACE",
    "STABLE_FOR_AGENTS",
    "SUPPORT",
    "TARGETING_ACTIVE_DEFAULT",
    "TARGETING_EXPLICIT_REQUIRED",
    "TARGETING_EXPLICIT_TASK_OPTION",
    "TARGETING_NONE",
    "TARGETING_POSITIONAL_OR_ACTIVE",
    "TARGETING_POSITIONAL_RESOURCE",
    "TIER_CRITICAL",
    "TIER_NORMAL",
    "TIER_RARE",
    "CommandDisposition",
    "CommandSpec",
    "get_all_command_family_metadata",
    "get_command_family_metadata",
    "get_command_summary",
    "register_command_summary",
    "top_level_command_names",
]
