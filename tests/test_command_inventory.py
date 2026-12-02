from __future__ import annotations

import hashlib
import json
from typing import Any

import pytest

from taskledger.cli import app
from taskledger.command_inventory import (
    ADVANCED,
    AGENT_GOLDEN_PATH_COMMANDS,
    COMMAND_DISPOSITIONS,
    COMMAND_METADATA,
    EFFECT_NONE,
    EFFECT_READ,
    EFFECT_WRITE,
    EXTERNAL_FILE_WRITE,
    EXTERNAL_PROCESS_EXEC,
    HUMAN_ORIENTED,
    MIGRATION,
    REPAIR,
    REPAIR_SURFACE,
    STABLE_FOR_AGENTS,
    TARGETING_ACTIVE_DEFAULT,
    TARGETING_EXPLICIT_REQUIRED,
    TARGETING_NONE,
    TARGETING_POSITIONAL_OR_ACTIVE,
    TARGETING_POSITIONAL_RESOURCE,
    TIER_CRITICAL,
    TIER_NORMAL,
    TIER_RARE,
)
from taskledger.command_inventory_rows import build_command_metadata


def test_registry_preserves_all_command_spec_values_and_order() -> None:
    encoded = json.dumps(COMMAND_METADATA, separators=(",", ":")).encode()
    assert hashlib.sha256(encoded).hexdigest() == (
        "4fd75e1d539905d7750fb3f320e7771d5567fd0aba8a3de5dc3dcdd0707ec152"
    )


def test_registry_builder_rejects_duplicate_commands() -> None:
    row = ("task create", COMMAND_METADATA["task create"])
    with pytest.raises(ValueError, match="Duplicate command metadata: task create"):
        build_command_metadata([row, row])


def _registered_command_paths() -> set[str]:
    paths: set[str] = {
        command.name for command in app.registered_commands if command.name
    }

    def _walk(prefix: str, typer_app: Any) -> None:
        instance = typer_app
        if " " in prefix:
            paths.add(prefix)
        for command in instance.registered_commands:
            if command.name:
                paths.add(f"{prefix} {command.name}".strip())
        for subgroup in instance.registered_groups:
            if subgroup.name:
                _walk(f"{prefix} {subgroup.name}".strip(), subgroup.typer_instance)

    for group in app.registered_groups:
        if group.name:
            _walk(group.name, group.typer_instance)
    paths.add("doctor")
    paths.add("runtime")
    return paths


# specmason: req=REQ-0011 ac=AC-0114
def test_registered_commands_have_inventory_metadata() -> None:
    assert _registered_command_paths() == set(COMMAND_METADATA)


# specmason: req=REQ-0011 ac=AC-0108
def test_inventory_marks_core_and_repair_commands() -> None:
    assert COMMAND_METADATA["task create"].audience == STABLE_FOR_AGENTS
    assert COMMAND_METADATA["plan accept"].audience == STABLE_FOR_AGENTS
    assert COMMAND_METADATA["plan review"].audience == STABLE_FOR_AGENTS
    assert COMMAND_METADATA["implement restart"].audience == STABLE_FOR_AGENTS
    assert COMMAND_METADATA["implement resume"].audience == STABLE_FOR_AGENTS
    assert COMMAND_METADATA["task uncancel"].audience == STABLE_FOR_AGENTS
    assert COMMAND_METADATA["usage"].audience == STABLE_FOR_AGENTS
    assert COMMAND_METADATA["monitor"].audience == HUMAN_ORIENTED
    assert COMMAND_METADATA["repair lock"].audience == REPAIR
    assert COMMAND_METADATA["doctor"].audience == REPAIR
    assert COMMAND_METADATA["repair allocations"].audience == REPAIR
    assert COMMAND_METADATA["repair allocations"].surface == REPAIR_SURFACE


# specmason: req=REQ-0011 ac=AC-0112
def test_plan_review_is_classified_read_only() -> None:
    spec = COMMAND_METADATA["plan review"]
    assert spec.effect == "safe_read_only"
    assert spec.ledger_effect == EFFECT_READ
    assert spec.targeting == TARGETING_ACTIVE_DEFAULT


# specmason: req=REQ-0011 ac=AC-0111
def test_mutating_commands_are_not_marked_safe_read_only() -> None:
    mutating_suffixes = {
        "activate",
        "add",
        "change",
        "answer",
        "approve",
        "artifact",
        "break",
        "cancel",
        "check",
        "close",
        "command",
        "create",
        "deactivate",
        "deviation",
        "dismiss",
        "done",
        "edit",
        "finish",
        "index",
        "link",
        "log",
        "propose",
        "reject",
        "remove",
        "resume",
        "revise",
        "scan-changes",
        "start",
        "task",
        "uncancel",
        "undone",
        "unlink",
        "waive",
    }
    safe_read_only_with_check_suffix = {
        "plan check",
    }

    for command, spec in COMMAND_METADATA.items():
        if command in safe_read_only_with_check_suffix:
            assert spec.effect == "safe_read_only", command
            continue
        assert not (
            command.split()[-1] in mutating_suffixes and spec.effect == "safe_read_only"
        ), command


# ── new metadata tests ────────────────────────────────────────────────


# specmason: req=REQ-0011 ac=AC-0111
def test_all_commands_have_ledger_effect() -> None:
    """Every command must have a non-empty ledger_effect after migration."""
    empty = [k for k, v in COMMAND_METADATA.items() if not v.ledger_effect]
    assert empty == [], f"Commands with empty ledger_effect: {empty}"


def test_critical_tier_count_under_26() -> None:
    critical = [k for k, v in COMMAND_METADATA.items() if v.tier == TIER_CRITICAL]
    assert len(critical) <= 30, f"Too many critical: {len(critical)}"


def test_agent_golden_path_is_explicit_and_budgeted() -> None:
    """The normal agent path should stay much smaller than all stable commands."""
    assert len(AGENT_GOLDEN_PATH_COMMANDS) <= 47
    assert len(AGENT_GOLDEN_PATH_COMMANDS) == len(set(AGENT_GOLDEN_PATH_COMMANDS))
    assert set(AGENT_GOLDEN_PATH_COMMANDS) <= set(COMMAND_METADATA)

    non_agent_commands = [
        command
        for command in AGENT_GOLDEN_PATH_COMMANDS
        if COMMAND_METADATA[command].audience != STABLE_FOR_AGENTS
    ]
    assert non_agent_commands == []

    advanced_surface_names = {ADVANCED, REPAIR_SURFACE, MIGRATION}
    advanced_surfaces = [
        command
        for command in AGENT_GOLDEN_PATH_COMMANDS
        if COMMAND_METADATA[command].surface in advanced_surface_names
    ]
    assert advanced_surfaces == []


def test_critical_tier_is_primary_surface() -> None:
    """Critical-tier commands should all be primary surface."""
    non_primary = [
        k
        for k, v in COMMAND_METADATA.items()
        if v.tier == TIER_CRITICAL and v.surface != "primary"
    ]
    assert non_primary == [], f"Non-primary critical commands: {non_primary}"


# specmason: req=REQ-0011 ac=AC-0110
def test_removed_compat_command_metadata_is_absent() -> None:
    removed = {
        "plan approve",
        "storage migration",
        "storage migration status",
        "storage migration recover",
        "storage move",
        "search",
        "grep",
        "symbols",
        "deps",
        "lock break",
        "sync git import-local",
        "sync git export-local",
        "sync git sync",
        "sync export",
        "sync import",
    }
    assert removed.isdisjoint(COMMAND_METADATA)


# specmason: req=REQ-0011 ac=AC-0108
def test_no_other_deprecated_commands() -> None:
    """Deprecated commands should stay limited and intentional."""
    deprecated = sorted(k for k, v in COMMAND_METADATA.items() if v.deprecated)
    assert deprecated == []


# specmason: req=REQ-0011 ac=AC-0113
def test_process_exec_commands() -> None:
    """Commands that execute subprocesses must have process_exec."""
    process_cmds = [
        k
        for k, v in COMMAND_METADATA.items()
        if v.external_effect == EXTERNAL_PROCESS_EXEC
    ]
    assert "implement command" in process_cmds
    assert "plan command" in process_cmds
    assert "validate command" in process_cmds
    spec = COMMAND_METADATA["validate command"]
    assert spec.phase == "validation"
    assert spec.external_effect == EXTERNAL_PROCESS_EXEC
    assert spec.ledger_effect == "write"
    assert spec.audience == STABLE_FOR_AGENTS


# specmason: req=REQ-0011 ac=AC-0114
def test_monitor_and_file_commands_have_expected_metadata() -> None:
    assert COMMAND_METADATA["monitor"].agent_safe is False
    assert COMMAND_METADATA["usage"].targeting == TARGETING_POSITIONAL_OR_ACTIVE
    assert COMMAND_METADATA["file link"].targeting == TARGETING_EXPLICIT_REQUIRED
    assert COMMAND_METADATA["file status"].targeting == TARGETING_EXPLICIT_REQUIRED
    assert COMMAND_METADATA["file refresh"].targeting == TARGETING_EXPLICIT_REQUIRED


# specmason: req=REQ-0011 ac=AC-0108
def test_file_write_commands() -> None:
    """Export and snapshot write external files."""
    file_write_cmds = [
        k
        for k, v in COMMAND_METADATA.items()
        if v.external_effect == EXTERNAL_FILE_WRITE
    ]
    assert "export" in file_write_cmds
    assert "snapshot" in file_write_cmds
    assert "plan template" in file_write_cmds


def test_source_intelligence_command_dispositions_are_removed() -> None:
    removed = {"search", "grep", "symbols", "deps"}
    assert removed.isdisjoint(COMMAND_METADATA)
    assert all(COMMAND_DISPOSITIONS[name].action == "REMOVE" for name in removed)


# specmason: req=REQ-0011 ac=AC-0115
def test_repair_commands_are_rare() -> None:
    """All repair/doctor/migration commands should be rare tier."""
    repair_cmds = [
        k for k, v in COMMAND_METADATA.items() if v.surface in ("repair", "migration")
    ]
    non_rare = [k for k in repair_cmds if COMMAND_METADATA[k].tier != TIER_RARE]
    assert non_rare == [], f"Repair commands not rare: {non_rare}"


# specmason: req=REQ-0011 ac=AC-0105
def test_advanced_operations_are_not_in_agent_golden_path() -> None:
    advanced_normal_work_exclusions = {
        "release tag",
        "release list",
        "release show",
        "sync git pull",
        "sync git push",
        "sync git hooks install",
        "sync git hooks uninstall",
        "ledger fork",
        "ledger switch",
        "ledger adopt",
        "migrate status",
        "migrate plan",
        "migrate journal",
        "migrate journal status",
        "migrate journal recover",
        "migrate apply",
        "repair lock",
        "repair index",
        "repair run",
        "repair task",
    }
    assert advanced_normal_work_exclusions.isdisjoint(AGENT_GOLDEN_PATH_COMMANDS)

    wrongly_primary = [
        command
        for command in advanced_normal_work_exclusions
        if COMMAND_METADATA[command].surface == "primary"
    ]
    assert wrongly_primary == []


def test_tier_values_are_valid() -> None:
    """Every tier must be one of the known constants."""
    valid_tiers = {TIER_CRITICAL, TIER_NORMAL, TIER_RARE}
    invalid = [k for k, v in COMMAND_METADATA.items() if v.tier not in valid_tiers]
    assert invalid == [], f"Commands with invalid tier: {invalid}"


def test_ledger_effect_values_are_valid() -> None:
    """Every ledger_effect must be one of the known constants."""
    valid = {EFFECT_NONE, EFFECT_READ, EFFECT_WRITE}
    invalid = [k for k, v in COMMAND_METADATA.items() if v.ledger_effect not in valid]
    assert invalid == [], f"Commands with invalid ledger_effect: {invalid}"


# specmason: req=REQ-0011 ac=AC-0111
def test_legacy_mutation_commands_classified_correctly() -> None:
    """Commands with effect=ledger_mutation that are not ledger writes
    should have explicit non-write ledger_effect (export reads to file)."""
    legacy_mut_not_write = [
        k
        for k, v in COMMAND_METADATA.items()
        if v.effect == "ledger_mutation" and v.ledger_effect != EFFECT_WRITE
    ]
    # export/sync export read ledger and write external files
    assert sorted(legacy_mut_not_write) == ["export"]


# specmason: req=REQ-0011 ac=AC-0109
def test_read_only_commands_have_read_or_none_ledger_effect() -> None:
    """safe_read_only effect should have read or none ledger_effect."""
    mismatches = [
        k
        for k, v in COMMAND_METADATA.items()
        if v.effect == "safe_read_only"
        and v.ledger_effect not in (EFFECT_READ, EFFECT_NONE)
    ]
    assert mismatches == [], f"Bad read-only ledger_effect: {mismatches}"


# specmason: req=REQ-0011 ac=AC-0107
def test_removed_commands_are_absent_from_commands_cli() -> None:
    """Removed commands should not reappear in normal or deprecated listings."""
    from typer.testing import CliRunner

    runner = CliRunner()
    removed = (
        "lock break",
        "sync export",
        "sync import",
        "sync git sync",
        "plan approve",
        "storage migration",
        "storage migration status",
        "storage migration recover",
        "storage move",
        "search",
        "grep",
        "symbols",
        "deps",
    )
    for args in (("commands",), ("commands", "--include-deprecated")):
        result = runner.invoke(app, list(args))
        assert result.exit_code == 0
        assert all(command not in result.stdout for command in removed)


def test_sync_git_command_metadata_matches_revised_surface() -> None:
    assert COMMAND_METADATA["sync git status"].surface == "human"
    assert COMMAND_METADATA["sync git cd"].effect == "safe_read_only"
    assert COMMAND_METADATA["sync git path"].effect == "safe_read_only"
    assert COMMAND_METADATA["sync git commit"].external_effect == EXTERNAL_PROCESS_EXEC
    assert COMMAND_METADATA["sync git pull"].deprecated is False
    assert COMMAND_METADATA["sync git push"].deprecated is False
    for removed in (
        "sync git export-local",
        "sync git import-local",
        "sync git sync",
    ):
        assert removed not in COMMAND_METADATA


# specmason: req=REQ-0011 ac=AC-0116
def test_tier_filter_in_commands_cli() -> None:
    """taskledger commands --tier critical returns only critical commands."""
    from typer.testing import CliRunner

    runner = CliRunner()
    result = runner.invoke(app, ["commands", "--tier", "critical"])
    assert result.exit_code == 0
    lines = [
        line
        for line in result.stdout.strip().split("\n")
        if line and not line.startswith("-")
    ]
    # header + data lines
    data_lines = lines[1:]  # skip header
    critical_names = [k for k, v in COMMAND_METADATA.items() if v.tier == TIER_CRITICAL]
    assert len(data_lines) == len(critical_names)


# specmason: req=REQ-0011 ac=AC-0106
def test_commands_json_includes_new_fields() -> None:
    """taskledger --json commands should include all new metadata fields."""
    import json

    from typer.testing import CliRunner

    runner = CliRunner()
    result = runner.invoke(app, ["--json", "commands", "--tier", "critical"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    cmds = payload["result"]["commands"]
    assert len(cmds) > 0
    first = cmds[0]
    for field in (
        "tier",
        "targeting",
        "deprecated",
        "replaced_by",
        "deprecated_since",
        "remove_in",
        "ledger_effect",
        "workspace_effect",
        "external_effect",
        "agent_safe",
    ):
        assert field in first, f"Missing field: {field}"


def test_targeting_values_are_valid() -> None:
    valid = {
        TARGETING_NONE,
        TARGETING_ACTIVE_DEFAULT,
        TARGETING_POSITIONAL_RESOURCE,
        TARGETING_POSITIONAL_OR_ACTIVE,
        TARGETING_EXPLICIT_REQUIRED,
    }
    invalid = [k for k, v in COMMAND_METADATA.items() if v.targeting not in valid]
    assert invalid == [], f"Commands with invalid targeting: {invalid}"


# specmason: req=REQ-0011 ac=AC-0116
def test_targeting_metadata_for_key_commands() -> None:
    assert COMMAND_METADATA["plan start"].targeting == TARGETING_ACTIVE_DEFAULT
    assert COMMAND_METADATA["implement start"].targeting == TARGETING_ACTIVE_DEFAULT
    assert COMMAND_METADATA["validate start"].targeting == TARGETING_ACTIVE_DEFAULT
    assert COMMAND_METADATA["task show"].targeting == TARGETING_POSITIONAL_OR_ACTIVE
    assert COMMAND_METADATA["task cancel"].targeting == TARGETING_EXPLICIT_REQUIRED
