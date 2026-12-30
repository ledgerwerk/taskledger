from __future__ import annotations

import hashlib
import importlib
from importlib.util import find_spec

from taskledger import api
from taskledger.command_inventory import COMMAND_DISPOSITIONS, COMMAND_METADATA


def _digest(values: list[str]) -> str:
    return hashlib.sha256("\n".join(sorted(values)).encode()).hexdigest()


def test_v0_7_8_commands_are_partitioned_by_v0_8_disposition() -> None:
    new_paths = {
        "todo start",
        "repair change-runs",
        "history",
        "implement touch",
        "implement external",
        "implement external list",
        "implement external resolve",
    }
    historical_paths = (set(COMMAND_METADATA) - new_paths) | set(COMMAND_DISPOSITIONS)

    assert len(COMMAND_METADATA) == 193
    assert len(historical_paths) == 197
    assert len({command.split()[0] for command in historical_paths}) == 46
    assert _digest(list(historical_paths)) == (
        "d560e192b038956e83c1d5e35213c539af760469fff9e8ff257cf97bfdaca5b1"
    )
    assert set(COMMAND_METADATA).isdisjoint(COMMAND_DISPOSITIONS)
    assert set(COMMAND_DISPOSITIONS) == {
        "plan approve",
        "search",
        "grep",
        "symbols",
        "ledger status",
        "ledger list",
        "ledger fork",
        "ledger switch",
        "ledger adopt",
        "ledger doctor",
        "deps",
    }
    assert all(
        decision.action in {"REMOVE", "MERGE", "MOVE"}
        and (decision.target is None or decision.target in COMMAND_METADATA)
        for decision in COMMAND_DISPOSITIONS.values()
    )


def test_v0_8_public_api_exports_are_frozen_after_removal() -> None:
    exports = [
        f"{module_name}.{export_name}"
        for module_name in api.__all__
        if module_name != "repair"
        for export_name in getattr(
            importlib.import_module(f"taskledger.api.{module_name}"), "__all__", []
        )
    ]
    assert "tasks.start_todo" in exports
    exports.remove("tasks.start_todo")

    assert len(api.__all__) == 15
    assert len(exports) == 150
    assert _digest(exports) == (
        "8f07c883c7b6846d038bf9647e1000bb7b2cb5961319b02e53d2a0fde8953643"
    )


def test_supported_api_manifest_and_service_wrapper_boundaries() -> None:
    assert api.__all__ == [
        "handoff",
        "introductions",
        "locks",
        "maintenance",
        "plans",
        "project",
        "questions",
        "releases",
        "repair",
        "reviews",
        "storage",
        "sync",
        "task_runs",
        "tasks",
        "work_history",
    ]
    repair_api = importlib.import_module("taskledger.api.repair")
    assert repair_api.__all__ == [
        "audit_allocation_repairs",
        "list_allocation_repair_transactions",
        "reconcile_allocation_tombstone",
        "recover_allocation_repair_transaction",
        "repair_active_task",
        "repair_allocation_conflicts",
        "repair_allocations",
        "repair_locks",
        "repair_non_implementation_changes",
        "repair_project_identity",
        "repair_task_relation",
    ]
    for api_name, service_name in (
        ("config", "project_config"),
        ("handoff", "handoff_workflow"),
        ("project", "project"),
        ("repair", "repair"),
        ("storage", "storage_commands"),
    ):
        api_module = importlib.import_module(f"taskledger.api.{api_name}")
        service_module = importlib.import_module(f"taskledger.services.{service_name}")
        wrapper_names = [
            name
            for name in api_module.__all__
            if not (api_name == "handoff" and name == "render_handoff")
        ]
        assert all(
            getattr(api_module, name) is getattr(service_module, name)
            for name in wrapper_names
        )
    handoff_api = importlib.import_module("taskledger.api.handoff")
    handoff_service = importlib.import_module("taskledger.services.handoff")
    assert handoff_api.render_handoff is handoff_service.render_handoff


def test_removed_source_intelligence_import_paths_are_absent() -> None:
    for module_name in (
        "taskledger.search",
        "taskledger.api.search",
        "taskledger.cli_search",
        "taskledger.services.workspace_search",
    ):
        assert find_spec(module_name) is None, module_name
