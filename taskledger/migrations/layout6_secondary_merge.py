"""Shared source accounting for layout-6 secondary records."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import UUID

from taskledger.domain.models import TaskEvent
from taskledger.migrations.layout6_branch_layout import Layout6Namespace
from taskledger.migrations.layout6_identity_resolution import (
    Layout6IdentityResolver,
)
from taskledger.migrations.layout6_identity_resolution import (
    resolve_task_uuid as _resolve_task_uuid,
)
from taskledger.migrations.layout6_mount_topology import merge_tree as _merge_tree
from taskledger.storage.atomic import atomic_write_text
from taskledger.storage.frontmatter import read_markdown_front_matter


def snapshot_reference_owners(
    task_sources: tuple[Any, ...],
) -> dict[tuple[str, str], set[UUID]]:
    owners: dict[tuple[str, str], set[UUID]] = {}
    for task in task_sources:
        runs_dir = task.path / "runs"
        if not runs_dir.is_dir():
            continue
        for run_path in sorted(runs_dir.glob("*.md")):
            if run_path.is_symlink():
                continue
            try:
                metadata, _body = read_markdown_front_matter(run_path)
            except Exception:  # noqa: BLE001, S112
                continue
            reference = metadata.get("workspace_snapshot_ref")
            if not isinstance(reference, str):
                continue
            parts = Path(reference).parts
            if "workspace-snapshots" not in parts:
                continue
            relative_parts = parts[parts.index("workspace-snapshots") + 1 :]
            if not relative_parts or any(
                part in {".", ".."} for part in relative_parts
            ):
                continue
            relative = Path(*relative_parts).as_posix()
            owners.setdefault((task.namespace.ref, relative), set()).add(task.task_uuid)
    return owners


def collect_repo_registry(
    namespaces: tuple[Any, ...],
) -> tuple[bytes | None, list[dict[str, object]], list[dict[str, object]]]:
    sources: list[tuple[str, Path, bytes]] = []
    blockers: list[dict[str, object]] = []
    for namespace in namespaces:
        path = namespace.repo_registry_path
        if path.is_symlink():
            blockers.append({"code": "symlink_source", "path": str(path)})
        elif path.exists() and not path.is_file():
            blockers.append({"code": "invalid_repo_registry", "path": str(path)})
        elif path.is_file():
            sources.append((namespace.ref, path, path.read_bytes()))
    if not sources:
        return None, blockers, []
    sources.sort(key=lambda source: (source[0], str(source[1])))
    content = sources[0][2]
    if any(candidate != content for _scope, _path, candidate in sources[1:]):
        blockers.append(
            {
                "code": "conflicting_repo_registry",
                "source_paths": sorted(str(path) for _scope, path, _content in sources),
                "source_scopes": sorted(scope for scope, _path, _content in sources),
            }
        )
        return None, blockers, []
    deduplications = (
        [
            {
                "kind": "repo_registry",
                "canonical_source_path": str(sources[0][1]),
                "duplicate_source_paths": [
                    str(path) for _scope, path, _candidate in sources[1:]
                ],
                "deduplicated_count": len(sources) - 1,
            }
        ]
        if len(sources) > 1
        else []
    )
    return content, blockers, deduplications


def _inspect_agent_logs(
    namespace: Layout6Namespace,
    agent_logs: dict[str, bytes],
    agent_log_sources: dict[str, tuple[str, str]],
) -> tuple[int, list[dict[str, object]], list[dict[str, object]]]:
    count = 0
    blockers: list[dict[str, object]] = []
    deduplications: list[dict[str, object]] = []
    for path in sorted(namespace.agent_logs_dir.rglob("*")):
        if path.is_symlink():
            blockers.append(
                {
                    "code": "symlink_source",
                    "source_ledger_ref": namespace.ref,
                    "path": str(path),
                }
            )
            continue
        if not path.is_file():
            continue
        count += 1
        relative = path.relative_to(namespace.agent_logs_dir).as_posix()
        content = path.read_bytes()
        previous_log = agent_logs.get(relative)
        if previous_log is not None:
            previous_scope, previous_path = agent_log_sources[relative]
            if previous_log != content:
                blockers.append(
                    {
                        "code": "conflicting_agent_log",
                        "source_ledger_ref": namespace.ref,
                        "relative_path": relative,
                        "source_scopes": sorted((previous_scope, namespace.ref)),
                        "source_paths": sorted((previous_path, str(path))),
                    }
                )
            else:
                deduplications.append(
                    {
                        "kind": "agent_log",
                        "relative_path": relative,
                        "canonical_source_scope": previous_scope,
                        "canonical_source_path": previous_path,
                        "source_scope": namespace.ref,
                        "source_path": str(path),
                    }
                )
        else:
            agent_logs[relative] = content
            agent_log_sources[relative] = (namespace.ref, str(path))
    return count, blockers, deduplications


def _inspect_secondary_state(
    namespaces: tuple[Layout6Namespace, ...],
    task_sources: tuple[Any, ...],
    alias_to_uuid: Layout6IdentityResolver,
    aliases: dict[UUID, str],
) -> tuple[
    int,
    int,
    int,
    list[dict[str, object]],
    list[dict[str, object]],
    list[dict[str, object]],
    list[dict[str, object]],
]:
    from taskledger.storage.events import load_events

    snapshot_owners = snapshot_reference_owners(task_sources)

    event_count = 0
    agent_log_count = 0
    snapshot_count = 0
    blockers: list[dict[str, object]] = []
    events_by_id: dict[str, TaskEvent] = {}
    event_sources: dict[str, tuple[str, str]] = {}
    event_deduplications: list[dict[str, object]] = []
    agent_logs: dict[str, bytes] = {}
    agent_log_sources: dict[str, tuple[str, str]] = {}
    agent_log_deduplications: list[dict[str, object]] = []
    snapshots: dict[tuple[UUID, str], bytes] = {}
    snapshot_sources: dict[tuple[UUID, str], tuple[str, str]] = {}
    snapshot_deduplications: list[dict[str, object]] = []
    for namespace in namespaces:
        try:
            events = load_events(namespace.events_dir)
        except Exception as exc:  # noqa: BLE001
            blockers.append(
                {
                    "code": "invalid_events",
                    "source_ledger_ref": namespace.ref,
                    "path": str(namespace.events_dir),
                    "message": str(exc),
                }
            )
            events = []
        event_count += len(events)
        for event in events:
            source_path = namespace.events_dir / f"{event.ts[:10]}.ndjson"
            task_uuid = _resolve_task_uuid(
                namespace.ref,
                event.task_id,
                event.task_uuid,
                alias_to_uuid,
                path=source_path,
                field="task_id",
                blockers=blockers,
            )
            if task_uuid is None or task_uuid not in aliases:
                continue
            normalized = replace(
                event, task_id=aliases[task_uuid], task_uuid=str(task_uuid)
            )
            previous = events_by_id.get(normalized.event_id)
            if previous is not None:
                previous_payload = previous.to_dict()
                incoming_payload = normalized.to_dict()
                previous_scope, previous_path = event_sources[normalized.event_id]
                if previous_payload != incoming_payload:
                    blockers.append(
                        {
                            "code": "duplicate_event_id",
                            "event_id": normalized.event_id,
                            "source_ledger_ref": namespace.ref,
                            "source_scopes": sorted((previous_scope, namespace.ref)),
                            "source_paths": sorted((previous_path, str(source_path))),
                            "differing_fields": sorted(
                                key
                                for key in previous_payload
                                if previous_payload[key] != incoming_payload[key]
                            ),
                        }
                    )
                else:
                    event_deduplications.append(
                        {
                            "kind": "event",
                            "event_id": normalized.event_id,
                            "task_uuid": str(task_uuid),
                            "canonical_source_scope": previous_scope,
                            "canonical_source_path": previous_path,
                            "source_scope": namespace.ref,
                            "source_path": str(source_path),
                        }
                    )
            else:
                events_by_id[normalized.event_id] = normalized
                event_sources[normalized.event_id] = (namespace.ref, str(source_path))
        (
            namespace_agent_log_count,
            agent_log_blockers,
            namespace_agent_log_deduplications,
        ) = _inspect_agent_logs(namespace, agent_logs, agent_log_sources)
        agent_log_count += namespace_agent_log_count
        blockers.extend(agent_log_blockers)
        agent_log_deduplications.extend(namespace_agent_log_deduplications)
        root = namespace.workspace_snapshots_dir
        if not root.exists():
            continue
        for path in sorted(root.rglob("*.json")):
            snapshot_count += 1
            if path.is_symlink():
                blockers.append({"code": "symlink_source", "path": str(path)})
                continue
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(payload, dict):
                    raise TypeError("snapshot must contain a JSON object")
                relative = path.relative_to(root).as_posix()
                referenced_owners = snapshot_owners.get(
                    (namespace.ref, relative), set()
                )
                payload_ref = payload.get("task_uuid")
                if len(referenced_owners) > 1 and not isinstance(payload_ref, str):
                    blockers.append(
                        {
                            "code": "ambiguous_workspace_snapshot_owner",
                            "source_ledger_ref": namespace.ref,
                            "path": str(path),
                            "field": "workspace_snapshot_ref",
                            "candidate_task_uuids": sorted(
                                str(owner_uuid) for owner_uuid in referenced_owners
                            ),
                        }
                    )
                owner_ref = (
                    str(next(iter(referenced_owners)))
                    if len(referenced_owners) == 1 and not isinstance(payload_ref, str)
                    else payload_ref
                )
                task_uuid = _resolve_task_uuid(
                    namespace.ref,
                    path.parent.name,
                    owner_ref if isinstance(owner_ref, str) else None,
                    alias_to_uuid,
                    path=path,
                    field="task_uuid",
                    blockers=blockers,
                )
                if task_uuid is None:
                    continue
                key = (task_uuid, path.name)
                content = path.read_bytes()
                previous_snapshot = snapshots.get(key)
                target = (
                    Path("runtime") / "workspace-snapshots" / str(task_uuid) / path.name
                ).as_posix()
                if previous_snapshot is not None:
                    previous_scope, previous_path = snapshot_sources[key]
                    if previous_snapshot != content:
                        blockers.append(
                            {
                                "code": "conflicting_workspace_snapshot",
                                "source_ledger_ref": namespace.ref,
                                "task_uuid": str(task_uuid),
                                "target": target,
                                "source_scopes": sorted(
                                    (previous_scope, namespace.ref)
                                ),
                                "source_paths": sorted((previous_path, str(path))),
                            }
                        )
                    else:
                        snapshot_deduplications.append(
                            {
                                "kind": "workspace_snapshot",
                                "task_uuid": str(task_uuid),
                                "target": target,
                                "canonical_source_scope": previous_scope,
                                "canonical_source_path": previous_path,
                                "source_scope": namespace.ref,
                                "source_path": str(path),
                            }
                        )
                else:
                    snapshots[key] = content
                    snapshot_sources[key] = (namespace.ref, str(path))
            except Exception as exc:  # noqa: BLE001
                blockers.append(
                    {
                        "code": "invalid_workspace_snapshot",
                        "source_ledger_ref": namespace.ref,
                        "path": str(path),
                        "message": str(exc),
                    }
                )
    return (
        event_count,
        agent_log_count,
        snapshot_count,
        blockers,
        event_deduplications,
        agent_log_deduplications,
        snapshot_deduplications,
    )


def _write_events(
    namespaces: tuple[Layout6Namespace, ...],
    stage: Path,
    alias_to_uuid: Layout6IdentityResolver,
    aliases: dict[UUID, str],
    blockers: list[dict[str, object]],
) -> None:
    from taskledger.storage.events import load_events

    events_by_id: dict[str, TaskEvent] = {}
    event_sources: dict[str, tuple[str, str]] = {}
    for namespace in namespaces:
        try:
            source_events = load_events(namespace.events_dir)
        except Exception as exc:  # noqa: BLE001
            blockers.append(
                {
                    "code": "invalid_events",
                    "source_ledger_ref": namespace.ref,
                    "message": str(exc),
                }
            )
            continue
        for event in source_events:
            source_path = namespace.events_dir / f"{event.ts[:10]}.ndjson"
            resolved = _resolve_task_uuid(
                namespace.ref,
                event.task_id,
                event.task_uuid,
                alias_to_uuid,
                path=source_path,
                field="task_id",
                blockers=blockers,
            )
            if resolved is None or resolved not in aliases:
                continue
            normalized = replace(
                event, task_id=aliases[resolved], task_uuid=str(resolved)
            )
            previous = events_by_id.get(normalized.event_id)
            if previous is not None:
                previous_payload = previous.to_dict()
                incoming_payload = normalized.to_dict()
                previous_scope, previous_path = event_sources[normalized.event_id]
                if previous_payload != incoming_payload:
                    blockers.append(
                        {
                            "code": "duplicate_event_id",
                            "event_id": normalized.event_id,
                            "source_ledger_ref": namespace.ref,
                            "source_scopes": sorted((previous_scope, namespace.ref)),
                            "source_paths": sorted((previous_path, str(source_path))),
                            "differing_fields": sorted(
                                key
                                for key in previous_payload
                                if previous_payload[key] != incoming_payload[key]
                            ),
                        }
                    )
            else:
                events_by_id[normalized.event_id] = normalized
                event_sources[normalized.event_id] = (namespace.ref, str(source_path))
    by_date: dict[str, list[TaskEvent]] = {}
    for event in events_by_id.values():
        by_date.setdefault(event.ts[:10], []).append(event)
    for date in sorted(by_date):
        events = by_date[date]
        target = stage / "events" / f"{date}.ndjson"
        target.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            json.dumps(event.to_dict(), sort_keys=True)
            for event in sorted(events, key=lambda item: (item.ts, item.event_id))
        ]
        atomic_write_text(target, "\n".join((*lines, "")))


def _write_snapshots(
    namespaces: tuple[Layout6Namespace, ...],
    task_sources: tuple[Any, ...],
    stage: Path,
    alias_to_uuid: Layout6IdentityResolver,
    aliases: dict[UUID, str],
    blockers: list[dict[str, object]],
) -> None:
    snapshot_owners = snapshot_reference_owners(task_sources)
    for namespace in namespaces:
        root = namespace.workspace_snapshots_dir
        if not root.exists():
            continue
        for path in sorted(root.rglob("*.json")):
            if path.is_symlink():
                blockers.append(
                    {
                        "code": "symlink_source",
                        "source_ledger_ref": namespace.ref,
                        "path": str(path),
                    }
                )
                continue
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                raw_uuid = (
                    payload.get("task_uuid") if isinstance(payload, dict) else None
                )
                relative = path.relative_to(root).as_posix()
                referenced_owners = snapshot_owners.get(
                    (namespace.ref, relative), set()
                )
                if len(referenced_owners) > 1 and not isinstance(raw_uuid, str):
                    blockers.append(
                        {
                            "code": "ambiguous_workspace_snapshot_owner",
                            "source_ledger_ref": namespace.ref,
                            "path": str(path),
                            "field": "workspace_snapshot_ref",
                            "candidate_task_uuids": sorted(
                                str(owner_uuid) for owner_uuid in referenced_owners
                            ),
                        }
                    )
                owner_ref = (
                    str(next(iter(referenced_owners)))
                    if len(referenced_owners) == 1 and not isinstance(raw_uuid, str)
                    else raw_uuid
                )
                task_uuid = _resolve_task_uuid(
                    namespace.ref,
                    path.parent.name,
                    owner_ref if isinstance(owner_ref, str) else None,
                    alias_to_uuid,
                    path=path,
                    field="task_uuid",
                    blockers=blockers,
                )
                if task_uuid is None or task_uuid not in aliases:
                    continue
                content = path.read_bytes()
                target = stage / "workspace-snapshots" / str(task_uuid) / path.name
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists() and target.read_bytes() != content:
                    blockers.append(
                        {
                            "code": "conflicting_workspace_snapshot",
                            "path": str(path),
                            "target": str(target),
                        }
                    )
                elif not target.exists():
                    target.write_bytes(content)
            except Exception as exc:  # noqa: BLE001
                blockers.append(
                    {
                        "code": "invalid_workspace_snapshot",
                        "source_ledger_ref": namespace.ref,
                        "path": str(path),
                        "message": str(exc),
                    }
                )


def _merge_agent_logs(namespaces: tuple[Layout6Namespace, ...], stage: Path) -> None:
    for namespace in namespaces:
        _merge_tree(namespace.agent_logs_dir, stage / "agent-logs")
