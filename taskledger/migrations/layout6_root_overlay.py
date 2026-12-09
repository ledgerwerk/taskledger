"""Layout-6 project-root compatibility sources."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from taskledger.migrations.layout6_branch_layout import Layout6Namespace
from taskledger.storage.paths import TaskledgerStoragePaths

ROOT_OVERLAY_REF = "__root_overlay__"


def root_overlay_namespace(paths: Any) -> Layout6Namespace:
    return Layout6Namespace(
        ref=ROOT_OVERLAY_REF,
        data_dir=paths.data_root,
        logs_dir=paths.logs_root,
        indexes_dir=paths.indexes_root,
        runtime_dir=paths.runtime_root,
    )


def root_overlay_paths(context: Any) -> TaskledgerStoragePaths:
    from taskledger.storage.workspace_paths import taskledger_paths_from_context

    base = taskledger_paths_from_context(context)
    paths = context.paths
    root = paths.data_root
    return replace(
        base,
        taskledger_root=root,
        runtime_root=paths.runtime_root,
        ledger_dir=root,
        project_dir=root,
        introductions_dir=root / "intros",
        releases_dir=root / "releases",
        tasks_dir=root / "tasks",
        plans_dir=root / "plans",
        questions_dir=root / "questions",
        runs_dir=root / "runs",
        changes_dir=root / "changes",
        events_dir=paths.events_dir,
        indexes_dir=paths.indexes_root,
        active_task_path=paths.active_task_path,
        actor_path=paths.actor_path,
        harness_path=paths.harness_path,
        source_ledger_ref=ROOT_OVERLAY_REF,
    )


def summarize_root_overlay(
    namespace: Layout6Namespace,
    task_sources: tuple[Any, ...],
    active_candidates: list[dict[str, object]],
) -> dict[str, object]:
    managed_paths = (
        namespace.tasks_dir,
        namespace.introductions_dir,
        namespace.releases_dir,
        namespace.tombstones_dir,
        namespace.repo_registry_path,
        namespace.events_dir,
        namespace.agent_logs_dir,
        namespace.locks_dir,
        namespace.workspace_snapshots_dir,
        namespace.active_task_path,
        namespace.runtime_dir / "actor.yaml",
        namespace.runtime_dir / "harness.yaml",
    )
    return {
        "present": any(path.exists() for path in managed_paths),
        "managed_paths": [str(path) for path in managed_paths if path.exists()],
        "task_count": sum(
            task.namespace.ref == ROOT_OVERLAY_REF and task.state == "live"
            for task in task_sources
        ),
        "introduction_count": len(list(namespace.introductions_dir.glob("*.md"))),
        "release_count": len(list(namespace.releases_dir.glob("*.md"))),
        "tombstone_count": len(list(namespace.tombstones_dir.glob("*.toml"))),
        "event_file_count": len(list(namespace.events_dir.rglob("*.ndjson"))),
        "agent_log_count": sum(
            path.is_file() for path in namespace.agent_logs_dir.rglob("*")
        ),
        "workspace_snapshot_count": len(
            list(namespace.workspace_snapshots_dir.rglob("*.json"))
        ),
        "active_task_candidates": [
            {key: value for key, value in item.items() if key != "state"}
            for item in active_candidates
            if item.get("source_ledger_ref") == ROOT_OVERLAY_REF
        ],
    }


def runtime_control_choices(
    namespaces: tuple[Layout6Namespace, ...], selected_ref: str
) -> tuple[list[dict[str, object]], list[dict[str, object]], list[dict[str, object]]]:
    choices: list[dict[str, object]] = []
    warnings: list[dict[str, object]] = []
    blockers: list[dict[str, object]] = []
    for name in ("actor.yaml", "harness.yaml"):
        candidates = [
            (namespace, namespace.runtime_dir / name)
            for namespace in namespaces
            if (namespace.runtime_dir / name).exists()
        ]
        candidates.sort(
            key=lambda item: (
                0 if item[0].ref == selected_ref else 1,
                0 if item[0].ref == ROOT_OVERLAY_REF else 1,
                item[0].ref,
            )
        )
        if not candidates:
            continue
        content_by_path: dict[str, bytes] = {}
        for _namespace, path in candidates:
            if path.is_symlink():
                blockers.append({"code": "symlink_source", "path": str(path)})
                continue
            try:
                content_by_path[str(path)] = path.read_bytes()
            except OSError as exc:
                blockers.append(
                    {
                        "code": "invalid_runtime_control",
                        "path": str(path),
                        "message": str(exc),
                    }
                )
        selected_namespace, selected_path = candidates[0]
        conflicting = len(set(content_by_path.values())) > 1
        choice: dict[str, object] = {
            "name": name,
            "selection_rule": ["selected_ledger_ref", "root_overlay", "ledger_ref"],
            "selected_source_ledger_ref": selected_namespace.ref,
            "selected_path": str(selected_path),
            "candidate_paths": [str(path) for _namespace, path in candidates],
            "candidates": [
                {"source_ledger_ref": namespace.ref, "path": str(path)}
                for namespace, path in candidates
            ],
            "conflicting": conflicting,
        }
        choices.append(choice)
        if conflicting:
            warnings.append({"code": "runtime_control_precedence", **choice})
    return choices, warnings, blockers
