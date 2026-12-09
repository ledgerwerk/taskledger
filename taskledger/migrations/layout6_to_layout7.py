"""Final migration from branch-scoped storage layout 6 to project layout 7."""

from __future__ import annotations

import hashlib
import importlib
import json
import re
import shutil
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from uuid import UUID

try:
    tomllib = importlib.import_module("tomllib")
except ModuleNotFoundError:  # pragma: no cover - exercised on Python 3.10
    tomllib = importlib.import_module("tomli")

from taskledger.domain.models import (
    ActiveTaskState,
    IntroductionRecord,
    ReleaseRecord,
    TaskRecord,
)
from taskledger.domain.states import TASKLEDGER_STORAGE_LAYOUT_VERSION
from taskledger.errors import LaunchError
from taskledger.ids import TASK_ID_FORMAT, parse_uuid7
from taskledger.migrations.layout6_branch_layout import (
    Layout6Namespace,
    discover_layout6_source_for_context,
    taskledger_paths_for_layout6_namespace,
)
from taskledger.migrations.layout6_identity_resolution import (
    AliasClaim,
    Layout6IdentityResolver,
)
from taskledger.migrations.layout6_identity_resolution import (
    relation_alias as _relation_alias,
)
from taskledger.migrations.layout6_identity_resolution import (
    resolve_task_uuid as _resolve_task_uuid,
)
from taskledger.migrations.layout6_identity_resolution import (
    rewrite_snapshot_ref as _rewrite_snapshot_ref,
)
from taskledger.migrations.layout6_mount_topology import (
    PhysicalMountGroup,
    backup_physical_mount_groups,
    compose_physical_mount_stages,
    discover_physical_mount_groups,
    fingerprint_physical_mount_groups,
    managed_replacement_candidates,
    path_digest,
    physical_mount_stage_paths,
)
from taskledger.migrations.layout6_mount_topology import (
    copy_tree_checked as _copy_tree_checked,
)
from taskledger.migrations.layout6_mount_topology import (
    merge_tree as _merge_tree,
)
from taskledger.migrations.layout6_root_overlay import (
    ROOT_OVERLAY_REF,
    root_overlay_namespace,
    root_overlay_paths,
    runtime_control_choices,
    summarize_root_overlay,
)
from taskledger.migrations.layout6_secondary_merge import (
    _inspect_secondary_state,
    _merge_agent_logs,
    _write_events,
    _write_snapshots,
    collect_repo_registry,
)
from taskledger.storage.atomic import atomic_write_text
from taskledger.storage.frontmatter import (
    read_markdown_front_matter,
    write_markdown_front_matter,
)
from taskledger.storage.locks import lock_is_expired, read_lock
from taskledger.storage.meta import StorageMeta, read_storage_meta, write_storage_meta
from taskledger.storage.paths import TaskledgerStoragePaths
from taskledger.storage.task_identity import TaskIdentity, scan_task_identity_inventory
from taskledger.storage.yaml_store import load_yaml_object, write_yaml_object


@dataclass(frozen=True, slots=True)
class _TaskSource:
    namespace: Layout6Namespace
    path: Path
    task_uuid: UUID
    task_id: str
    state: str


@dataclass(frozen=True, slots=True)
class _IntroductionSource:
    namespace: Layout6Namespace
    path: Path
    record: IntroductionRecord


@dataclass(frozen=True, slots=True)
class _MigrationSources:
    source: Any
    namespaces: tuple[Layout6Namespace, ...]
    identities: tuple[TaskIdentity, ...]
    task_sources: tuple[_TaskSource, ...]
    alias_to_uuid: Layout6IdentityResolver
    aliases: dict[UUID, str]
    introduction_records: list[_IntroductionSource]
    intro_map: dict[tuple[str, str], str]
    intro_slug_map: dict[tuple[str, str], str]


def _json_hash(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _read_sources(
    context: Any,
) -> tuple[
    Any,
    tuple[Layout6Namespace, ...],
    dict[str, TaskledgerStoragePaths],
    tuple[TaskIdentity, ...],
    tuple[_TaskSource, ...],
    Layout6IdentityResolver,
    dict[UUID, str],
]:
    source = discover_layout6_source_for_context(context)
    root_overlay = root_overlay_namespace(context.paths)
    namespaces = (*source.namespaces, root_overlay)
    paths_by_ref = {
        namespace.ref: taskledger_paths_for_layout6_namespace(context, namespace)
        for namespace in source.namespaces
    }
    paths_by_ref[ROOT_OVERLAY_REF] = root_overlay_paths(context)
    identities: list[TaskIdentity] = []
    task_sources: list[_TaskSource] = []
    claims: list[AliasClaim] = []
    uuid_sources: dict[UUID, list[TaskIdentity]] = {}
    for namespace in namespaces:
        paths = paths_by_ref[namespace.ref]
        inventory = scan_task_identity_inventory(paths)
        for identity in inventory.entries:
            identities.append(identity)
            uuid_sources.setdefault(identity.task_uuid, []).append(identity)
            claims.append(
                AliasClaim(
                    namespace.ref,
                    identity.task_id,
                    identity.task_uuid,
                    "inventory_alias",
                    identity.path,
                )
            )
            if identity.legacy_task_id:
                claims.append(
                    AliasClaim(
                        namespace.ref,
                        identity.legacy_task_id,
                        identity.task_uuid,
                        "authoritative_legacy",
                        identity.path,
                    )
                )
            if identity.path.is_dir() and (identity.path / "task.md").is_file():
                task_path = identity.path / "task.md"
                try:
                    metadata, _body = read_markdown_front_matter(task_path)
                except Exception as exc:
                    raise LaunchError(
                        f"Cannot inspect layout-6 task record {task_path}.",
                        code="TASKLEDGER_LAYOUT7_SOURCE_INVALID",
                        details={"path": str(task_path), "message": str(exc)},
                    ) from exc
                stored_id = metadata.get("id")
                if isinstance(stored_id, str):
                    claims.append(
                        AliasClaim(
                            namespace.ref,
                            stored_id,
                            identity.task_uuid,
                            "authoritative_legacy"
                            if identity.legacy_task_id == stored_id
                            else "display_alias",
                            task_path,
                        )
                    )
                task_sources.append(
                    _TaskSource(
                        namespace=namespace,
                        path=identity.path,
                        task_uuid=identity.task_uuid,
                        task_id=str(stored_id or identity.task_id),
                        state=identity.state,
                    )
                )
            elif identity.state == "incomplete":
                task_sources.append(
                    _TaskSource(
                        namespace=namespace,
                        path=identity.path,
                        task_uuid=identity.task_uuid,
                        task_id=identity.task_id,
                        state=identity.state,
                    )
                )
    resolver = Layout6IdentityResolver(tuple(claims))
    authoritative_collisions = [
        item
        for item in resolver.collisions()
        if item["kind"] == "authoritative_legacy_collision"
    ]
    if authoritative_collisions:
        collision = authoritative_collisions[0]
        raise LaunchError(
            "Layout-6 namespace contains duplicate authoritative legacy "
            "task identities.",
            code="TASKLEDGER_LAYOUT7_IDENTITY_CONFLICT",
            details={
                "source_ledger_ref": collision["source_scope"],
                "task_id": collision["alias"],
                "candidate_task_uuids": collision["candidate_task_uuids"],
                "source_paths": collision["source_paths"],
            },
        )
    project_aliases = {
        task_uuid: TASK_ID_FORMAT.format(number)
        for number, task_uuid in enumerate(
            sorted(uuid_sources, key=lambda value: value.int), start=1
        )
    }
    return (
        source,
        namespaces,
        paths_by_ref,
        tuple(identities),
        tuple(task_sources),
        resolver,
        project_aliases,
    )


def _collect_introductions(
    namespaces: tuple[Layout6Namespace, ...],
) -> tuple[
    list[_IntroductionSource],
    dict[tuple[str, str], str],
    dict[tuple[str, str], str],
    list[dict[str, object]],
    list[dict[str, object]],
]:
    records: list[_IntroductionSource] = []
    blockers: list[dict[str, object]] = []
    deduplications: list[dict[str, object]] = []
    canonical_source_paths: dict[str, str] = {}
    for namespace in namespaces:
        directory = namespace.introductions_dir
        if not directory.exists():
            continue
        for path in sorted(directory.glob("*.md")):
            if path.is_symlink():
                blockers.append({"code": "symlink_source", "path": str(path)})
                continue
            try:
                metadata, body = read_markdown_front_matter(path)
                record = IntroductionRecord.from_dict(
                    {**metadata, "body": body.rstrip("\n")}
                )
            except Exception as exc:  # noqa: BLE001
                blockers.append(
                    {
                        "code": "invalid_introduction",
                        "path": str(path),
                        "message": str(exc),
                    }
                )
                continue
            records.append(_IntroductionSource(namespace, path, record))
    seen_source_refs: dict[tuple[str, str, str], tuple[str, str]] = {}
    for source in records:
        semantic = _json_hash(
            {
                "title": source.record.title,
                "body": source.record.body,
                "labels": list(source.record.labels),
                "created_at": source.record.created_at,
                "updated_at": source.record.updated_at,
            }
        )
        for kind, value in (("id", source.record.id), ("slug", source.record.slug)):
            key = (source.namespace.ref, kind, value)
            previous = seen_source_refs.get(key)
            if previous is not None and previous[0] != semantic:
                blockers.append(
                    {
                        "code": "ambiguous_introduction_identity",
                        "source_ledger_ref": source.namespace.ref,
                        "kind": kind,
                        "value": value,
                        "source_paths": sorted((previous[1], str(source.path))),
                    }
                )
            seen_source_refs[key] = (semantic, str(source.path))
    records.sort(key=lambda item: (item.namespace.ref, item.record.id, item.path.name))
    used_ids: set[str] = set()
    used_slugs: set[str] = set()
    id_map: dict[tuple[str, str], str] = {}
    slug_map: dict[tuple[str, str], str] = {}
    canonical_by_semantics: dict[str, tuple[str, str]] = {}
    next_id = 1
    for source in records:
        record = source.record
        semantic = _json_hash(
            {
                "title": record.title,
                "body": record.body,
                "labels": list(record.labels),
                "created_at": record.created_at,
                "updated_at": record.updated_at,
            }
        )
        deduplicated = canonical_by_semantics.get(semantic)
        if deduplicated is not None:
            target_id, target_slug = deduplicated
            id_map[(source.namespace.ref, record.id)] = target_id
            id_map[(source.namespace.ref, record.slug)] = target_id
            slug_map[(source.namespace.ref, record.id)] = target_slug
            deduplications.append(
                {
                    "kind": "introduction",
                    "source_scope": source.namespace.ref,
                    "source_path": str(source.path),
                    "canonical_source_path": canonical_source_paths[semantic],
                    "target_id": target_id,
                    "target_slug": target_slug,
                }
            )
            continue
        target_id = record.id
        if target_id in used_ids:
            while f"intro-{next_id:04d}" in used_ids:
                next_id += 1
            target_id = f"intro-{next_id:04d}"
            next_id += 1
        target_slug = record.slug
        if target_slug in used_slugs:
            suffix = _json_hash((source.namespace.ref, record.id, semantic))[:8]
            target_slug = f"{_slugify(record.slug)}-{suffix}"
            suffix_number = 2
            base_slug = target_slug
            while target_slug in used_slugs:
                target_slug = f"{base_slug}-{suffix_number}"
                suffix_number += 1
        used_ids.add(target_id)
        used_slugs.add(target_slug)
        id_map[(source.namespace.ref, record.id)] = target_id
        id_map[(source.namespace.ref, record.slug)] = target_id
        slug_map[(source.namespace.ref, record.id)] = target_slug
        canonical_by_semantics[semantic] = (target_id, target_slug)
        canonical_source_paths[semantic] = str(source.path)
    return records, id_map, slug_map, blockers, deduplications


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "intro"


def _collect_release_conflicts(
    namespaces: tuple[Layout6Namespace, ...],
    alias_to_uuid: Layout6IdentityResolver,
) -> tuple[
    list[dict[str, object]],
    list[dict[str, object]],
    list[dict[str, object]],
]:
    versions: dict[str, tuple[str, str, str, str]] = {}
    summaries: list[dict[str, object]] = []
    blockers: list[dict[str, object]] = []
    deduplications: list[dict[str, object]] = []
    for namespace in namespaces:
        directory = namespace.releases_dir
        if not directory.exists():
            continue
        for path in sorted(directory.glob("*.md")):
            if path.is_symlink():
                blockers.append({"code": "symlink_source", "path": str(path)})
                continue
            try:
                metadata, body = read_markdown_front_matter(path)
                record = ReleaseRecord.from_dict(
                    {**metadata, "body": body.rstrip("\n")}
                )
            except Exception as exc:  # noqa: BLE001
                blockers.append(
                    {"code": "invalid_release", "path": str(path), "message": str(exc)}
                )
                continue
            task_uuid = record.boundary_task_uuid
            resolved = _resolve_task_uuid(
                namespace.ref,
                record.boundary_task_id,
                task_uuid,
                alias_to_uuid,
                path=path,
                field="boundary_task_id",
                blockers=blockers,
            )
            if resolved is None:
                continue
            normalized = record.to_dict()
            normalized["body"] = body
            normalized["boundary_task_uuid"] = str(resolved)
            normalized.pop("boundary_task_id", None)
            semantic = _json_hash(normalized)
            previous = versions.get(record.version)
            if previous is not None and previous[0] != semantic:
                blockers.append(
                    {
                        "code": "divergent_release_version",
                        "version": record.version,
                        "sources": sorted((previous[1], str(path))),
                        "source_scopes": sorted((previous[3], namespace.ref)),
                    }
                )
            else:
                if previous is not None:
                    deduplications.append(
                        {
                            "kind": "release",
                            "version": record.version,
                            "canonical_source_path": previous[1],
                            "source_path": str(path),
                        }
                    )
                versions[record.version] = (
                    semantic,
                    previous[1] if previous else str(path),
                    str(resolved),
                    previous[3] if previous else namespace.ref,
                )
            summaries.append(
                {
                    "version": record.version,
                    "source_ledger_ref": namespace.ref,
                    "path": str(path),
                    "boundary_task_uuid": str(resolved),
                }
            )
    return summaries, blockers, deduplications


def _inspect_locks(
    namespaces: tuple[Layout6Namespace, ...], shared_locks_dir: Path
) -> dict[str, object]:
    source_by_path: dict[Path, str] = {}
    for namespace in namespaces:
        for path in namespace.locks_dir.glob("*.yaml"):
            source_by_path[path] = namespace.ref
        if namespace.tasks_dir.exists():
            for path in namespace.tasks_dir.glob("*/lock.yaml"):
                source_by_path.setdefault(path, namespace.ref)
    for path in shared_locks_dir.glob("*.yaml"):
        source_by_path[path] = ROOT_OVERLAY_REF

    active: list[str] = []
    malformed: list[str] = []
    candidates: list[dict[str, str]] = []
    expired = 0
    for path, source_ref in sorted(
        source_by_path.items(), key=lambda item: (str(item[0]), item[1])
    ):
        candidate: dict[str, str] = {
            "source_ledger_ref": source_ref,
            "path": str(path),
        }
        if path.is_symlink():
            message = f"{path}: symlink lock is unsafe"
            malformed.append(message)
            candidate["status"] = "malformed"
            candidates.append(candidate)
            continue
        try:
            lock = read_lock(path)
            if lock is None:
                candidate["status"] = "empty"
            elif lock_is_expired(lock):
                expired += 1
                candidate["status"] = "expired"
            else:
                active.append(str(path))
                candidate["status"] = "active"
        except Exception as exc:  # noqa: BLE001
            message = f"{path}: {exc}"
            malformed.append(message)
            candidate["status"] = "malformed"
            candidate["message"] = str(exc)
        candidates.append(candidate)
    return {
        "selection_rule": [
            "scan_all_namespace_and_task_locks",
            "scan_root_overlay_locks",
            "no_single_source_selected",
            "active_or_malformed_blocks_migration",
        ],
        "lock_file_count": len(source_by_path),
        "active_count": len(active),
        "expired_count": expired,
        "malformed_count": len(malformed),
        "active": active,
        "malformed": malformed,
        "candidates": candidates,
    }


def _active_task_candidates(
    source: Any,
    namespaces: tuple[Layout6Namespace, ...],
    alias_to_uuid: Layout6IdentityResolver,
    project_aliases: dict[UUID, str],
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    candidates: list[dict[str, object]] = []
    blockers: list[dict[str, object]] = []
    for namespace in namespaces:
        path = namespace.active_task_path
        if not path.exists():
            continue
        try:
            state = ActiveTaskState.from_dict(
                load_yaml_object(path, "active task state")
            )
        except Exception as exc:  # noqa: BLE001
            blockers.append(
                {
                    "code": "invalid_active_task",
                    "source_ledger_ref": namespace.ref,
                    "path": str(path),
                    "message": str(exc),
                }
            )
            continue
        task_uuid = _resolve_task_uuid(
            namespace.ref,
            state.task_id,
            state.task_uuid,
            alias_to_uuid,
            path=path,
            field="task_id",
            blockers=blockers,
        )
        if task_uuid is None or task_uuid not in project_aliases:
            continue
        candidates.append(
            {
                "source_ledger_ref": namespace.ref,
                "path": str(path),
                "task_uuid": str(task_uuid),
                "task_id": project_aliases[task_uuid],
                "selected": namespace.ref == source.selected_ref,
                "state": state,
            }
        )
    return candidates, blockers


def _target_plan_paths(context: Any) -> dict[str, str]:
    paths = context.paths
    return {
        "data": str(paths.data_root),
        "tasks": str(paths.tasks_dir),
        "introductions": str(paths.introductions_dir),
        "releases": str(paths.releases_dir),
        "tombstones": str(paths.data_root / "tombstones"),
        "runtime": str(paths.runtime_root),
        "locks": str(paths.runtime_root / "locks"),
        "workspace_snapshots": str(paths.runtime_root / "workspace-snapshots"),
        "logs": str(paths.logs_root),
        "events": str(paths.events_dir),
        "agent_logs": str(paths.agent_logs_dir),
        "indexes": str(paths.indexes_root),
    }


def _task_copy_fingerprint(
    task: _TaskSource,
    new_aliases: dict[UUID, str],
    alias_to_uuid: Layout6IdentityResolver,
    intro_map: dict[tuple[str, str], str],
) -> dict[str, str]:
    files: dict[str, str] = {}
    for path in sorted(task.path.rglob("*")):
        relative = path.relative_to(task.path).as_posix()
        if path.is_symlink():
            files[relative] = "symlink"
            continue
        if path.is_dir():
            continue
        if path.suffix.lower() == ".md":
            metadata, body = read_markdown_front_matter(path)
            normalization_blockers: list[dict[str, object]] = []
            normalized = _rewrite_mapping(
                metadata,
                task.namespace.ref,
                task,
                alias_to_uuid,
                new_aliases,
                intro_map,
                normalization_blockers,
                path,
                is_task_record=relative == "task.md",
            )
            if relative == "task.md":
                TaskRecord.from_dict({**normalized, "body": body.rstrip("\n")})
            files[relative] = _json_hash({"metadata": normalized, "body": body})
        else:
            files[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    return files


def _identity_copy_fingerprint(identity: TaskIdentity) -> str:
    payload = tomllib.loads(identity.path.read_text(encoding="utf-8"))
    payload.pop("source_legacy_task_id", None)
    payload.pop("source_ledger_ref", None)
    return _json_hash({"state": identity.state, "payload": payload})


def _duplicate_uuid_blockers(
    identities: tuple[TaskIdentity, ...],
    task_sources: tuple[_TaskSource, ...],
    new_aliases: dict[UUID, str],
    alias_to_uuid: Layout6IdentityResolver,
    intro_map: dict[tuple[str, str], str],
) -> tuple[
    list[dict[str, object]],
    list[dict[str, object]],
    list[dict[str, object]],
]:
    by_uuid: dict[UUID, list[TaskIdentity]] = {}
    for identity in identities:
        by_uuid.setdefault(identity.task_uuid, []).append(identity)
    tasks_by_uuid: dict[UUID, list[_TaskSource]] = {}
    for task in task_sources:
        if task.state == "live":
            tasks_by_uuid.setdefault(task.task_uuid, []).append(task)
    blockers: list[dict[str, object]] = []
    deduplications: list[dict[str, object]] = []
    tombstone_deduplications: list[dict[str, object]] = []
    for task_uuid, duplicate_identities in sorted(
        by_uuid.items(), key=lambda item: item[0].int
    ):
        if len(duplicate_identities) < 2:
            continue
        live = tasks_by_uuid.get(task_uuid, [])
        sources = sorted(str(identity.path) for identity in duplicate_identities)
        if len(live) != len(duplicate_identities):
            identical_tombstones = (
                not live
                and all(
                    identity.state in {"tombstone", "reserved"}
                    for identity in duplicate_identities
                )
                and len(
                    {
                        _identity_copy_fingerprint(identity)
                        for identity in duplicate_identities
                    }
                )
                == 1
            )
            if identical_tombstones:
                tombstone_deduplications.append(
                    {
                        "kind": "tombstone",
                        "task_uuid": str(task_uuid),
                        "source_paths": sources,
                        "deduplicated_count": len(duplicate_identities) - 1,
                    }
                )
                continue
            blockers.append(
                {
                    "code": "task_uuid_live_tombstone_collision"
                    if live
                    else "duplicate_tombstone_uuid",
                    "task_uuid": str(task_uuid),
                    "sources": sources,
                }
            )
            continue
        if len(live) < 2:
            continue
        fingerprints = [
            _task_copy_fingerprint(task, new_aliases, alias_to_uuid, intro_map)
            for task in live
        ]
        differing_files = sorted(
            relative
            for relative in {path for files in fingerprints for path in files}
            if len({files.get(relative) for files in fingerprints}) > 1
        )
        if differing_files:
            blockers.append(
                {
                    "code": "divergent_task_uuid",
                    "task_uuid": str(task_uuid),
                    "sources": sources,
                    "differing_files": differing_files,
                }
            )
            continue
        deduplications.append(
            {
                "kind": "task_bundle",
                "task_uuid": str(task_uuid),
                "source_paths": sources,
                "source_scopes": sorted({task.namespace.ref for task in live}),
                "deduplicated_count": len(live) - 1,
            }
        )
    return blockers, deduplications, tombstone_deduplications


def _select_active_task_target(
    source: Any,
    namespaces: tuple[Layout6Namespace, ...],
    alias_to_uuid: Layout6IdentityResolver,
    aliases: dict[UUID, str],
    override: str | None,
) -> tuple[list[dict[str, object]], dict[str, object] | None, list[dict[str, object]]]:
    candidates, blockers = _active_task_candidates(
        source, namespaces, alias_to_uuid, aliases
    )
    selected: dict[str, object] | None = None
    if override == "clear":
        return candidates, selected, blockers
    if override is not None:
        try:
            task_uuid = parse_uuid7(override)
        except ValueError:
            blockers.append({"code": "invalid_active_task_override", "value": override})
        else:
            if task_uuid not in aliases:
                blockers.append(
                    {"code": "unknown_active_task_override", "task_uuid": override}
                )
            else:
                selected = {
                    "task_uuid": str(task_uuid),
                    "task_id": aliases[task_uuid],
                    "selected_by": "explicit",
                }
        return candidates, selected, blockers
    selected_candidates = [item for item in candidates if item["selected"] is True]
    if selected_candidates:
        selected = {
            key: value
            for key, value in selected_candidates[0].items()
            if key != "state"
        }
        selected["selected_by"] = "selected_ledger_ref"
    elif len(candidates) == 1:
        selected = {
            key: value for key, value in candidates[0].items() if key != "state"
        }
        selected["selected_by"] = "sole_candidate"
    elif len(candidates) > 1:
        blockers.append(
            {
                "code": "ambiguous_active_task",
                "candidates": [
                    {key: value for key, value in item.items() if key != "state"}
                    for item in candidates
                ],
            }
        )
    return candidates, selected, blockers


def plan_layout6_to_layout7(
    workspace_root: Path,
    *,
    active_task: str | None = None,
) -> dict[str, object]:
    """Build a deterministic, side-effect-free flattening plan."""
    from taskledger.storage.project_context import load_project_context

    context = load_project_context(workspace_root, require_initialized=False)
    meta = read_storage_meta(context.project_root)
    if meta is None:
        raise LaunchError("Missing storage metadata; cannot plan layout-7 migration.")
    if meta.storage_layout_version != 6:
        raise LaunchError(
            f"Layout-6 to layout-7 migration requires source version 6, "
            f"found {meta.storage_layout_version}.",
            code="TASKLEDGER_STORAGE_LAYOUT_VERSION_UNSUPPORTED",
        )
    if context.project_uuid is None:
        raise LaunchError("Layout-7 migration requires a canonical project UUID.")
    (
        source,
        namespaces,
        _paths_by_ref,
        identities,
        task_sources,
        alias_to_uuid,
        aliases,
    ) = _read_sources(context)
    blockers: list[dict[str, object]] = []
    repo_registry_content, repo_blockers, repo_registry_deduplications = (
        collect_repo_registry(namespaces)
    )
    blockers.extend(repo_blockers)
    for task in task_sources:
        if task.state == "incomplete":
            blockers.append(
                {
                    "code": "incomplete_task_bundle",
                    "source_ledger_ref": task.namespace.ref,
                    "path": str(task.path),
                    "task_uuid": str(task.task_uuid),
                }
            )
    (
        _introductions,
        intro_map,
        intro_slug_map,
        intro_blockers,
        introduction_deduplications,
    ) = _collect_introductions(namespaces)
    (
        task_uuid_blockers,
        task_bundle_deduplications,
        tombstone_deduplications,
    ) = _duplicate_uuid_blockers(
        identities, task_sources, aliases, alias_to_uuid, intro_map
    )
    blockers.extend(task_uuid_blockers)
    blockers.extend(intro_blockers)
    releases, release_blockers, release_deduplications = _collect_release_conflicts(
        namespaces, alias_to_uuid
    )
    blockers.extend(release_blockers)
    lock_summary = _inspect_locks(namespaces, context.paths.runtime_root / "locks")
    if lock_summary["active_count"] or lock_summary["malformed_count"]:
        blockers.append({"code": "locks_block_migration", **lock_summary})
    candidates, selected_active, active_blockers = _select_active_task_target(
        source, namespaces, alias_to_uuid, aliases, active_task
    )
    blockers.extend(active_blockers)
    relationship_count, relationship_blockers = _preflight_task_sources(
        task_sources,
        aliases,
        alias_to_uuid,
        intro_map,
    )
    blockers.extend(relationship_blockers)
    (
        event_count,
        agent_log_count,
        snapshot_count,
        secondary_blockers,
        event_deduplications,
        agent_log_deduplications,
        snapshot_deduplications,
    ) = _inspect_secondary_state(namespaces, task_sources, alias_to_uuid, aliases)
    blockers.extend(secondary_blockers)
    mount_roots = (
        ("data", context.paths.data_root),
        ("logs", context.paths.logs_root),
        ("runtime", context.paths.runtime_root),
        ("indexes", context.paths.indexes_root),
    )
    physical_groups, topology_blockers = discover_physical_mount_groups(mount_roots)
    blockers.extend(topology_blockers)
    source_fingerprint = fingerprint_physical_mount_groups(physical_groups, blockers)
    managed_replacements = managed_replacement_candidates(physical_groups)
    alias_mapping = [
        {
            "source_ledger_ref": claim.source_scope,
            "old_task_id": claim.alias,
            "task_uuid": str(claim.task_uuid),
            "new_task_id": aliases[claim.task_uuid],
            "claim_strength": claim.strength,
            "source_path": str(claim.source_path),
        }
        for claim in alias_to_uuid.claims
    ]
    intro_remaps = [
        {
            "source_ledger_ref": ref,
            "old_intro_ref": old,
            "new_intro_id": intro_map[(ref, old)],
            "new_intro_slug": slug,
        }
        for (ref, old), slug in sorted(intro_slug_map.items())
    ]
    root_overlay = next(
        namespace for namespace in namespaces if namespace.ref == ROOT_OVERLAY_REF
    )
    root_overlay_summary = summarize_root_overlay(
        root_overlay, task_sources, candidates
    )
    control_choices, control_warnings, control_blockers = runtime_control_choices(
        namespaces, source.selected_ref
    )
    blockers.extend(control_blockers)
    source_summary = {
        "layout_version": 6,
        "source_fingerprint": source_fingerprint,
        "physical_mount_groups": [
            {"root": str(group.root), "logical_roles": list(group.logical_roles)}
            for group in physical_groups
        ],
        "active_task_selection_rule": [
            "explicit_override",
            "selected_ledger_ref",
            "sole_candidate",
            "ambiguous_candidates_block",
        ],
        "root_overlay": root_overlay_summary,
        "runtime_control_choices": control_choices,
        "selected_ledger_ref": source.selected_ref,
        "ledger_refs": list(source.refs),
        "task_count_by_ref": {
            namespace.ref: sum(
                1
                for task in task_sources
                if task.namespace.ref == namespace.ref and task.state == "live"
            )
            for namespace in namespaces
        },
        "task_uuid_count": len({identity.task_uuid for identity in identities}),
        "tombstone_reserved_count": len(
            {
                identity.task_uuid
                for identity in identities
                if identity.state in {"tombstone", "reserved"}
            }
        ),
        "alias_mapping": alias_mapping,
        "alias_collisions": alias_to_uuid.collisions(),
        "task_bundle_deduplications": task_bundle_deduplications,
        "tombstone_deduplications": tombstone_deduplications,
        "introduction_remaps": intro_remaps,
        "introduction_deduplications": introduction_deduplications,
        "release_versions": releases,
        "release_deduplications": release_deduplications,
        "repo_registry_present": repo_registry_content is not None,
        "repo_registry_deduplications": repo_registry_deduplications,
        "active_task_candidates": [
            {key: value for key, value in item.items() if key != "state"}
            for item in candidates
        ],
        "active_task_target": selected_active,
        "displaced_active_task_candidates": [
            {key: value for key, value in item.items() if key != "state"}
            for item in candidates
            if selected_active is not None
            and item.get("task_uuid") != selected_active.get("task_uuid")
        ],
        "locks": lock_summary,
        "event_count": event_count,
        "event_deduplications": event_deduplications,
        "agent_log_count": agent_log_count,
        "agent_log_deduplications": agent_log_deduplications,
        "workspace_snapshot_deduplications": snapshot_deduplications,
        "workspace_snapshot_count": snapshot_count,
        "relationship_rewrite_count": relationship_count,
    }
    target_paths = _target_plan_paths(context)
    backup_paths: dict[str, str] = {}
    physical_backups: list[dict[str, object]] = []
    for group in physical_groups:
        backup = group.root.with_name(
            f"{group.root.name}.layout6-backup-{source_fingerprint[:12]}"
        )
        physical_backups.append(
            {
                "root": str(group.root),
                "logical_roles": list(group.logical_roles),
                "backup": str(backup),
            }
        )
        for role in group.logical_roles:
            backup_paths[role] = str(backup)
    active_state_path = context.paths.active_task_path
    managed_deletions = (
        [str(active_state_path)]
        if selected_active is None and active_state_path.exists()
        else []
    )
    plan_data: dict[str, object] = {
        "kind": "taskledger_layout_migration_plan",
        "source": source_summary,
        "target": {
            "layout_version": TASKLEDGER_STORAGE_LAYOUT_VERSION,
            "paths": target_paths,
            "managed_replacements": managed_replacements,
            "managed_deletions": managed_deletions,
        },
        "backup_paths": backup_paths,
        "physical_backups": physical_backups,
        "blockers": blockers,
        "warnings": [
            (
                "Layout-6 namespace trees are retained as migration provenance; "
                "they are not active after layout 7 is committed."
            ),
            *control_warnings,
            *sorted(
                alias_to_uuid.reference_warnings,
                key=lambda warning: (
                    str(warning.get("source_ledger_ref", "")),
                    str(warning.get("path", "")),
                    str(warning.get("field", "")),
                    str(warning.get("task_id", "")),
                    str(warning.get("task_uuid", "")),
                ),
            ),
        ],
    }
    plan_data["status"] = "blocked" if blockers else "ready"
    plan_data["ready"] = not blockers
    plan_data["plan_id"] = _json_hash(plan_data)
    return plan_data


def _rewrite_intro_refs(
    values: list[object],
    namespace_ref: str,
    intro_map: dict[tuple[str, str], str],
    blockers: list[dict[str, object]],
    path: Path,
) -> list[object]:
    rewritten: list[object] = []
    for value in values:
        mapped = (
            intro_map.get((namespace_ref, value)) if isinstance(value, str) else None
        )
        if mapped is None:
            blockers.append(
                {
                    "code": "unresolved_introduction_ref",
                    "source_ledger_ref": namespace_ref,
                    "path": str(path),
                    "intro_ref": value,
                }
            )
            rewritten.append(value)
        else:
            rewritten.append(mapped)
    return rewritten


def _rewrite_value(
    value: object,
    *,
    key: str,
    namespace_ref: str,
    owner: _TaskSource,
    alias_to_uuid: Layout6IdentityResolver,
    new_aliases: dict[UUID, str],
    intro_map: dict[tuple[str, str], str],
    blockers: list[dict[str, object]],
    path: Path,
) -> object:
    if isinstance(value, dict):
        return _rewrite_mapping(
            value,
            namespace_ref,
            owner,
            alias_to_uuid,
            new_aliases,
            intro_map,
            blockers,
            path,
            is_task_record=False,
        )
    if isinstance(value, list):
        if key in {"intro_refs", "introduction_refs"}:
            return _rewrite_intro_refs(value, namespace_ref, intro_map, blockers, path)
        if key.endswith("_task_ids"):
            result: list[object] = []
            for item in value:
                alias, _uuid = _relation_alias(
                    namespace_ref,
                    item,
                    None,
                    alias_to_uuid,
                    new_aliases,
                    blockers,
                    owner.task_uuid,
                    path,
                    field=key,
                )
                result.append(alias if alias is not None else item)
            return result
        return [
            _rewrite_value(
                item,
                key=key,
                namespace_ref=namespace_ref,
                owner=owner,
                alias_to_uuid=alias_to_uuid,
                new_aliases=new_aliases,
                intro_map=intro_map,
                blockers=blockers,
                path=path,
            )
            for item in value
        ]
    if key in {"introduction_ref", "intro_ref"} and isinstance(value, str):
        mapped = intro_map.get((namespace_ref, value))
        if mapped is None:
            blockers.append(
                {
                    "code": "unresolved_introduction_ref",
                    "source_ledger_ref": namespace_ref,
                    "path": str(path),
                    "intro_ref": value,
                }
            )
            return value
        return mapped
    if key in {
        "task_id",
        "parent_task_id",
        "boundary_task_id",
        "required_task_id",
        "previous_task_id",
        "related_task_id",
    } and isinstance(value, str):
        alias, _uuid = _relation_alias(
            namespace_ref,
            value,
            None,
            alias_to_uuid,
            new_aliases,
            blockers,
            owner.task_uuid,
            path,
            field=key,
        )
        return alias if alias is not None else value
    return value


def _rewrite_mapping(
    metadata: dict[str, object],
    namespace_ref: str,
    owner: _TaskSource,
    alias_to_uuid: Layout6IdentityResolver,
    new_aliases: dict[UUID, str],
    intro_map: dict[tuple[str, str], str],
    blockers: list[dict[str, object]],
    path: Path,
    *,
    is_task_record: bool,
) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in metadata.items():
        if key in {"ledger_ref", "source_ledger_ref"}:
            continue
        if key in {"legacy_task_id", "source_legacy_task_id"}:
            continue
        if is_task_record and key == "id":
            result[key] = new_aliases[owner.task_uuid]
            continue
        if is_task_record and key == "task_uuid":
            result[key] = str(owner.task_uuid)
            continue
        if key in {
            "parent_task_id",
            "boundary_task_id",
            "required_task_id",
            "previous_task_id",
            "related_task_id",
        }:
            uuid_key = key.removesuffix("_id") + "_uuid"
            alias, relation_uuid = _relation_alias(
                namespace_ref,
                value,
                metadata.get(uuid_key),
                alias_to_uuid,
                new_aliases,
                blockers,
                owner.task_uuid,
                path,
                field=key,
            )
            if alias is not None:
                result[key] = alias
            if relation_uuid is not None:
                result[uuid_key] = relation_uuid
            continue
        if key == "task_id":
            uuid_value = metadata.get("task_uuid")
            task_id_value = value if isinstance(value, str) else None
            task_uuid_value = uuid_value if isinstance(uuid_value, str) else None
            own_uuid: UUID | None
            if (
                task_uuid_value is None
                and task_id_value is not None
                and owner.task_uuid
                in alias_to_uuid.candidates(namespace_ref, task_id_value)
            ):
                own_uuid = owner.task_uuid
            else:
                own_uuid = _resolve_task_uuid(
                    namespace_ref,
                    task_id_value,
                    task_uuid_value,
                    alias_to_uuid,
                    path=path,
                    field="task_id",
                    blockers=blockers,
                )
            if own_uuid is None:
                result[key] = value
            else:
                result[key] = new_aliases[own_uuid]
                result["task_uuid"] = str(own_uuid)
            continue
        if key in {"introduction_ref", "intro_ref"} and isinstance(value, str):
            mapped = intro_map.get((namespace_ref, value))
            if mapped is None:
                blockers.append(
                    {
                        "code": "unresolved_introduction_ref",
                        "source_ledger_ref": namespace_ref,
                        "path": str(path),
                        "intro_ref": value,
                    }
                )
                result[key] = value
            else:
                result[key] = mapped
            continue
        if key in {"intro_refs", "introduction_refs"} and isinstance(value, list):
            result[key] = _rewrite_intro_refs(
                value, namespace_ref, intro_map, blockers, path
            )
            continue
        if key == "workspace_snapshot_ref" and isinstance(value, str):
            result[key] = _rewrite_snapshot_ref(
                value,
                namespace_ref,
                alias_to_uuid,
                new_aliases,
                blockers,
                path,
                owner.task_uuid,
            )
            continue
        result[key] = _rewrite_value(
            value,
            key=key,
            namespace_ref=namespace_ref,
            owner=owner,
            alias_to_uuid=alias_to_uuid,
            new_aliases=new_aliases,
            intro_map=intro_map,
            blockers=blockers,
            path=path,
        )
    if is_task_record:
        result["id"] = new_aliases[owner.task_uuid]
        result["task_uuid"] = str(owner.task_uuid)

    return result


def _rewrite_bundle(
    source: _TaskSource,
    destination: Path,
    new_aliases: dict[UUID, str],
    alias_to_uuid: Layout6IdentityResolver,
    intro_map: dict[tuple[str, str], str],
    blockers: list[dict[str, object]],
) -> None:
    for path in sorted(source.path.rglob("*")):
        relative = path.relative_to(source.path)
        target = destination / relative
        if path.is_symlink():
            blockers.append({"code": "symlink_source", "path": str(path)})
            continue
        if path.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        if path.suffix.lower() == ".md":
            metadata, body = read_markdown_front_matter(path)
            rewritten = _rewrite_mapping(
                metadata,
                source.namespace.ref,
                source,
                alias_to_uuid,
                new_aliases,
                intro_map,
                blockers,
                path,
                is_task_record=relative.as_posix() == "task.md",
            )
            if relative.as_posix() == "task.md":
                TaskRecord.from_dict({**rewritten, "body": body.rstrip("\n")})
            target.parent.mkdir(parents=True, exist_ok=True)
            write_markdown_front_matter(target, rewritten, body)
        else:
            _merge_tree(path, target)


def _preflight_task_sources(
    task_sources: tuple[_TaskSource, ...],
    new_aliases: dict[UUID, str],
    alias_to_uuid: Layout6IdentityResolver,
    intro_map: dict[tuple[str, str], str],
) -> tuple[int, list[dict[str, object]]]:
    relationship_count = 0
    blockers: list[dict[str, object]] = []
    relation_fields = (
        "parent_task_id",
        "boundary_task_id",
        "required_task_id",
        "previous_task_id",
        "related_task_id",
    )
    for task in task_sources:
        if task.state != "live":
            continue
        for path in sorted(task.path.rglob("*.md")):
            if path.is_symlink():
                blockers.append({"code": "symlink_source", "path": str(path)})
                continue
            try:
                metadata, body = read_markdown_front_matter(path)
                for relation_key in relation_fields:
                    uuid_key = relation_key.removesuffix("_id") + "_uuid"
                    if (
                        metadata.get(relation_key) is not None
                        or metadata.get(uuid_key) is not None
                    ):
                        relationship_count += 1
                rewritten = _rewrite_mapping(
                    metadata,
                    task.namespace.ref,
                    task,
                    alias_to_uuid,
                    new_aliases,
                    intro_map,
                    blockers,
                    path,
                    is_task_record=path == task.path / "task.md",
                )
                if path == task.path / "task.md":
                    TaskRecord.from_dict({**rewritten, "body": body.rstrip("\n")})
            except Exception as exc:  # noqa: BLE001
                blockers.append(
                    {
                        "code": "invalid_task_bundle_record",
                        "source_ledger_ref": task.namespace.ref,
                        "task_uuid": str(task.task_uuid),
                        "path": str(path),
                        "message": str(exc),
                    }
                )
    return relationship_count, blockers


def _write_introductions(
    records: list[_IntroductionSource],
    intro_map: dict[tuple[str, str], str],
    intro_slug_map: dict[tuple[str, str], str],
    stage: Path,
) -> None:
    written: dict[str, str] = {}
    for source in records:
        target_id = intro_map[(source.namespace.ref, source.record.id)]
        target_slug = intro_slug_map[(source.namespace.ref, source.record.id)]
        # Slugs are normalized deterministically on collision during planning.
        target_path = stage / "intros" / f"{target_id}.md"
        metadata, body = read_markdown_front_matter(source.path)
        metadata = dict(metadata)
        metadata["id"] = target_id
        metadata["slug"] = target_slug

        if target_id in written:
            continue
        written[target_id] = "written"
        target_path.parent.mkdir(parents=True, exist_ok=True)
        write_markdown_front_matter(target_path, metadata, body)


def _write_releases(
    namespaces: tuple[Layout6Namespace, ...],
    stage: Path,
    alias_to_uuid: Layout6IdentityResolver,
    new_aliases: dict[UUID, str],
    blockers: list[dict[str, object]],
) -> None:
    from taskledger.storage.task_paths import release_filename

    written: dict[str, str] = {}
    for namespace in namespaces:
        if not namespace.releases_dir.exists():
            continue
        for path in sorted(namespace.releases_dir.glob("*.md")):
            metadata, body = read_markdown_front_matter(path)
            record = ReleaseRecord.from_dict({**metadata, "body": body.rstrip("\n")})
            new_id, new_uuid = _relation_alias(
                namespace.ref,
                record.boundary_task_id,
                record.boundary_task_uuid,
                alias_to_uuid,
                new_aliases,
                blockers,
                UUID(int=0),
                path,
                field="boundary_task_id",
            )
            if new_id is None or new_uuid is None:
                continue
            updated = replace(
                record, boundary_task_id=new_id, boundary_task_uuid=new_uuid
            )
            updated_dict = updated.to_dict()
            semantic = _json_hash({**updated_dict, "body": body})
            previous = written.get(record.version)
            if previous is not None:
                if previous != semantic:
                    blockers.append(
                        {
                            "code": "divergent_release_version",
                            "version": record.version,
                            "path": str(path),
                        }
                    )
                continue
            written[record.version] = semantic
            target = stage / "releases" / release_filename(record.version)
            target.parent.mkdir(parents=True, exist_ok=True)
            write_markdown_front_matter(target, updated_dict, body)


def _write_tombstones(
    identities: tuple[TaskIdentity, ...],
    namespaces_by_ref: dict[str, Layout6Namespace],
    aliases: dict[UUID, str],
    stage: Path,
    blockers: list[dict[str, object]],
) -> None:
    written: set[UUID] = set()
    for identity in identities:
        if identity.state not in {"tombstone", "reserved"}:
            continue
        if identity.task_uuid in written:
            continue
        written.add(identity.task_uuid)
        source = identity.path
        ref = next(
            (
                name
                for name, namespace in namespaces_by_ref.items()
                if source == namespace.tombstones_dir / source.name
                or source.is_relative_to(namespace.data_dir)
            ),
            "",
        )
        namespace = namespaces_by_ref.get(ref)
        original: dict[str, object] = {}
        if source.is_file() and source.suffix == ".toml":
            try:
                loaded = tomllib.loads(source.read_text(encoding="utf-8"))
                original = loaded if isinstance(loaded, dict) else {}
            except (OSError, ValueError) as exc:
                blockers.append(
                    {
                        "code": "invalid_tombstone",
                        "path": str(source),
                        "message": str(exc),
                    }
                )
                continue
        legacy_id = identity.legacy_task_id or identity.task_id
        reason = original.get(
            "reason", "Task identity reservation preserved during layout migration."
        )
        created_at = original.get("created_at", "2000-01-01T00:00:00+00:00")
        if not isinstance(reason, str) or not isinstance(created_at, str):
            blockers.append({"code": "invalid_tombstone", "path": str(source)})
            continue
        import json as json_module

        lines = [
            "schema_version = 2",
            'object_type = "task_identity_tombstone"',
            f"task_uuid = {json_module.dumps(str(identity.task_uuid))}",
            f"legacy_task_id = {json_module.dumps(aliases[identity.task_uuid])}",
            f"source_legacy_task_id = {json_module.dumps(legacy_id)}",
            f"reason = {json_module.dumps(reason)}",
            f"created_at = {json_module.dumps(created_at)}",
        ]
        source_ref = namespace.ref if namespace is not None else "unknown"
        lines.append(f"source_ledger_ref = {json_module.dumps(source_ref)}")
        for field in ("quarantined_path", "transaction_id"):
            value = original.get(field)
            if isinstance(value, str):
                lines.append(f"{field} = {json_module.dumps(value)}")
        target = stage / "tombstones" / f"{identity.task_uuid}.toml"
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(target, "\n".join((*lines, "")))


def _stage_paths(
    paths: TaskledgerStoragePaths,
    data: Path,
    runtime: Path,
    logs: Path,
    indexes: Path,
) -> TaskledgerStoragePaths:
    return replace(
        paths,
        taskledger_root=data,
        ledger_dir=data,
        project_dir=data,
        runtime_root=runtime,
        introductions_dir=data / "intros",
        releases_dir=data / "releases",
        tasks_dir=data / "tasks",
        plans_dir=data / "plans",
        questions_dir=data / "questions",
        runs_dir=data / "runs",
        changes_dir=data / "changes",
        events_dir=logs / "events",
        indexes_dir=indexes,
        active_task_path=runtime / "active-task.yaml",
        actor_path=runtime / "actor.yaml",
        harness_path=runtime / "harness.yaml",
        active_locks_index_path=indexes / "active_locks.json",
        dependencies_index_path=indexes / "dependencies.json",
        introductions_index_path=indexes / "introductions.json",
        source_ledger_ref=None,
    )


def _choose_active_state(
    plan: dict[str, object],
    namespaces: tuple[Layout6Namespace, ...],
    selected: dict[str, object] | None,
    destination: Path,
) -> None:
    if selected is None:
        return
    task_uuid = selected.get("task_uuid")
    if not isinstance(task_uuid, str):
        raise LaunchError("Migration active-task decision has no task UUID.")
    source_ref = selected.get("source_ledger_ref")
    source_path = next(
        (
            namespace.active_task_path
            for namespace in namespaces
            if namespace.ref == source_ref
        ),
        None,
    )
    if source_path is None or not source_path.exists():
        state = ActiveTaskState(task_id=str(selected["task_id"]), task_uuid=task_uuid)
    else:
        state = ActiveTaskState.from_dict(
            load_yaml_object(source_path, "active task state")
        )
        state = replace(state, task_id=str(selected["task_id"]), task_uuid=task_uuid)
    write_yaml_object(destination / "active-task.yaml", state.to_dict())


def _publish_stage(
    stage: Path,
    mount_root: Path,
    *,
    managed_replacements: dict[Path, str],
) -> None:
    mount_root.mkdir(parents=True, exist_ok=True)
    for source in sorted(stage.iterdir(), key=lambda item: item.name):
        destination = mount_root / source.name
        if destination.exists():
            expected_digest = managed_replacements.get(destination)
            if (
                expected_digest is not None
                and path_digest(destination) != expected_digest
            ):
                raise LaunchError(
                    f"Managed migration target changed after planning: {destination}",
                    code="TASKLEDGER_MIGRATION_PLAN_STALE",
                )
            if (
                source.is_file()
                and destination.is_file()
                and source.read_bytes() == destination.read_bytes()
            ):
                continue
            if (
                source.is_dir()
                and destination.is_dir()
                and _trees_equal(source, destination)
            ):
                continue
            if destination.is_dir() and not any(destination.iterdir()):
                destination.rmdir()
            elif expected_digest is not None:
                if destination.is_dir():
                    shutil.rmtree(destination)
                else:
                    destination.unlink()
            else:
                raise LaunchError(
                    f"Layout-7 migration target already exists with different "
                    f"content: {destination}",
                    code="TASKLEDGER_LAYOUT7_TARGET_CONFLICT",
                )
        _copy_tree_checked(source, destination)


def _stage_digest(stage: Path, marker: Path) -> str:
    files = []
    for path in sorted(stage.rglob("*")):
        if path == marker:
            continue
        if path.is_symlink():
            raise LaunchError(
                f"Staged layout contains a symlink: {path}",
                code="TASKLEDGER_LAYOUT7_STAGE_INVALID",
            )
        if path.is_file():
            files.append(
                {
                    "path": path.relative_to(stage).as_posix(),
                    "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                }
            )
    return _json_hash(files)


def _remove_layout6_residue(paths: Any) -> None:
    for root, name in (
        (paths.data_root, "ledgers"),
        (paths.data_root, "state.toml"),
        (paths.logs_root, "ledgers"),
        (paths.runtime_root, "checkouts"),
        (paths.indexes_root, "ledgers"),
    ):
        path = root / name
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        elif path.exists() or path.is_symlink():
            path.unlink()


def _trees_equal(left: Path, right: Path) -> bool:
    left_files = {
        path.relative_to(left).as_posix(): path
        for path in left.rglob("*")
        if path.is_file()
    }
    right_files = {
        path.relative_to(right).as_posix(): path
        for path in right.rglob("*")
        if path.is_file()
    }
    return set(left_files) == set(right_files) and all(
        left_files[name].read_bytes() == right_files[name].read_bytes()
        for name in left_files
    )


def _verify_layout7_doctor(workspace_root: Path) -> None:
    from taskledger.services.doctor import inspect_project

    report = inspect_project(workspace_root)
    if report.get("healthy") is not True:
        raise LaunchError(
            "Layout-7 project doctor verification failed.",
            code="TASKLEDGER_LAYOUT7_VERIFY_FAILED",
            details={"doctor": report},
        )


def _applied_layout7_result(
    paths: Any, requested_plan_id: str | None, active_task: str | None
) -> dict[str, object] | None:
    receipt_dir = paths.data_root / "migrations" / "layout6-to-layout7"
    receipts = sorted(receipt_dir.glob("*.json")) if receipt_dir.exists() else []
    if requested_plan_id is not None:
        receipts = [path for path in receipts if path.stem == requested_plan_id]
    if not receipts:
        if requested_plan_id is not None:
            raise LaunchError(
                "No completed layout migration matches the requested plan ID.",
                code="TASKLEDGER_MIGRATION_PLAN_STALE",
            )
        return None
    if requested_plan_id is None and len(receipts) > 1:
        raise LaunchError(
            "Multiple completed layout migration receipts require an explicit plan ID.",
            code="TASKLEDGER_MIGRATION_PLAN_STALE",
        )
    receipt_path = receipts[-1]
    try:
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise LaunchError(
            f"Layout migration receipt is unreadable: {receipt_path}",
            code="TASKLEDGER_LAYOUT7_RECEIPT_INVALID",
        ) from exc
    if not isinstance(receipt, dict) or receipt.get("plan_id") != receipt_path.stem:
        raise LaunchError(
            f"Layout migration receipt is invalid: {receipt_path}",
            code="TASKLEDGER_LAYOUT7_RECEIPT_INVALID",
        )
    target = receipt.get("active_task_target")
    target_uuid = target.get("task_uuid") if isinstance(target, dict) else None
    if active_task is not None:
        requested_uuid = None if active_task == "clear" else active_task
        if requested_uuid != target_uuid:
            raise LaunchError(
                "Active-task decision differs from the completed migration receipt.",
                code="TASKLEDGER_MIGRATION_PLAN_STALE",
            )
    _remove_layout6_residue(paths)
    _verify_layout7_doctor(paths.workspace_root)
    backup_paths = receipt.get("backup_paths")
    return {
        "kind": "taskledger_layout_migration",
        "status": "already_applied",
        "plan_id": receipt_path.stem,
        "source_layout_version": 6,
        "target_layout_version": TASKLEDGER_STORAGE_LAYOUT_VERSION,
        "ledger_refs": receipt.get("ledger_refs", []),
        "task_count": receipt.get("task_count", 0),
        "backup_paths": backup_paths if isinstance(backup_paths, dict) else {},
        "receipt_path": str(receipt_path),
        "source_retained": True,
    }


def _copy_mount_extras(
    paths: Any,
    namespaces: tuple[Layout6Namespace, ...],
    data_stage: Path,
    logs_stage: Path,
    runtime_stage: Path,
) -> None:
    data_excluded = {
        "storage.yaml",
        "state.toml",
        "ledgers",
        "checkouts",
        "tasks",
        "intros",
        "releases",
        "tombstones",
        "repos.json",
        "events",
        "agent-logs",
        "locks",
        "workspace-snapshots",
        "active-task.yaml",
        "actor.yaml",
        "harness.yaml",
    }
    runtime_excluded = {
        "checkouts",
        "locks",
        "workspace-snapshots",
        "active-task.yaml",
        "actor.yaml",
        "harness.yaml",
    }
    mount_roots = (
        (paths.data_root, data_stage, data_excluded),
        (paths.logs_root, logs_stage, {"ledgers", "events", "agent-logs"}),
        (paths.runtime_root, runtime_stage, runtime_excluded),
    )
    mount_groups: dict[Path, tuple[Path, Path, set[str]]] = {}
    for root, destination, excluded in mount_roots:
        group = mount_groups.setdefault(root.resolve(), (root, destination, set()))
        group[2].update(excluded)
    for root, destination, excluded in mount_groups.values():
        for entry in root.iterdir():
            if entry.name not in excluded:
                _merge_tree(entry, destination / entry.name)
    for namespace in namespaces:
        if namespace.ref == ROOT_OVERLAY_REF:
            continue
        namespace_roots = (
            (
                namespace.data_dir,
                data_stage,
                {
                    "tasks",
                    "intros",
                    "releases",
                    "tombstones",
                    "repos.json",
                    "active-task.yaml",
                },
            ),
            (namespace.logs_dir, logs_stage, {"events", "agent-logs"}),
            (namespace.runtime_dir, runtime_stage, runtime_excluded),
        )
        namespace_groups: dict[Path, tuple[Path, Path, set[str]]] = {}
        for source_root, destination, excluded in namespace_roots:
            group = namespace_groups.setdefault(
                source_root.resolve(), (source_root, destination, set())
            )
            group[2].update(excluded)
        for source_root, destination, excluded in namespace_groups.values():
            if not source_root.exists():
                continue
            for entry in source_root.iterdir():
                if entry.name not in excluded:
                    _merge_tree(entry, destination / entry.name)


def _write_stage_records(
    plan: dict[str, object],
    sources: _MigrationSources,
    stage_base: Path,
    data_stage: Path,
    logs_stage: Path,
    runtime_stage: Path,
) -> None:
    stage_blockers: list[dict[str, object]] = []
    seen_live: set[UUID] = set()
    for task in sources.task_sources:
        if task.state != "live":
            continue
        target = data_stage / "tasks" / str(task.task_uuid)
        if task.task_uuid in seen_live:
            temporary = (
                stage_base / "duplicate" / task.namespace.ref / str(task.task_uuid)
            )
            temporary.parent.mkdir(parents=True, exist_ok=True)
            _rewrite_bundle(
                task,
                temporary,
                sources.aliases,
                sources.alias_to_uuid,
                sources.intro_map,
                stage_blockers,
            )
            if not _trees_equal(target, temporary):
                raise LaunchError(
                    f"Task UUID {task.task_uuid} has divergent branch copies.",
                    code="TASKLEDGER_LAYOUT7_IDENTITY_CONFLICT",
                )
            shutil.rmtree(temporary.parent.parent, ignore_errors=True)
            continue
        seen_live.add(task.task_uuid)
        target.mkdir(parents=True, exist_ok=True)
        _rewrite_bundle(
            task,
            target,
            sources.aliases,
            sources.alias_to_uuid,
            sources.intro_map,
            stage_blockers,
        )
    _write_introductions(
        sources.introduction_records,
        sources.intro_map,
        sources.intro_slug_map,
        data_stage,
    )
    _write_releases(
        sources.namespaces,
        data_stage,
        sources.alias_to_uuid,
        sources.aliases,
        stage_blockers,
    )
    _write_tombstones(
        sources.identities,
        {item.ref: item for item in sources.namespaces},
        sources.aliases,
        data_stage,
        stage_blockers,
    )
    _merge_agent_logs(sources.namespaces, logs_stage)
    _write_events(
        sources.namespaces,
        logs_stage,
        sources.alias_to_uuid,
        sources.aliases,
        stage_blockers,
    )
    _write_snapshots(
        sources.namespaces,
        sources.task_sources,
        runtime_stage,
        sources.alias_to_uuid,
        sources.aliases,
        stage_blockers,
    )
    source_summary = plan.get("source")
    selected_active = (
        source_summary.get("active_task_target")
        if isinstance(source_summary, dict)
        else None
    )
    if not isinstance(selected_active, dict):
        selected_active = None
    _choose_active_state(plan, sources.namespaces, selected_active, runtime_stage)
    control_choices, _control_warnings, control_blockers = runtime_control_choices(
        sources.namespaces, sources.source.selected_ref
    )
    stage_blockers.extend(control_blockers)
    for choice in control_choices:
        candidate = Path(str(choice["selected_path"]))
        _merge_tree(candidate, runtime_stage / str(choice["name"]))
    if stage_blockers:
        raise LaunchError(
            "Layout-6 sources changed or contain unresolved data during staging.",
            code="TASKLEDGER_LAYOUT7_VERIFY_FAILED",
            details={"blockers": stage_blockers},
        )


def _prepare_layout7_stage(
    context: Any,
    plan: dict[str, object],
    sources: _MigrationSources,
    stage_base: Path,
) -> set[UUID]:
    from taskledger.storage.indexes import rebuild_taskledger_indexes
    from taskledger.storage.workspace_paths import taskledger_paths_from_context

    data_stage = stage_base / "data"
    logs_stage = stage_base / "logs"
    runtime_stage = stage_base / "runtime"
    indexes_stage = stage_base / "indexes"
    complete_marker = stage_base / "stage-complete.json"
    expected_live = {
        task.task_uuid for task in sources.task_sources if task.state == "live"
    }
    if complete_marker.exists():
        try:
            saved = json.loads(complete_marker.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            saved = None
        if (
            not isinstance(saved, dict)
            or saved.get("plan_id") != plan.get("plan_id")
            or saved.get("stage_digest") != _stage_digest(stage_base, complete_marker)
        ):
            raise LaunchError(
                "Existing layout migration stage is invalid.",
                code="TASKLEDGER_LAYOUT7_STAGE_INVALID",
            )
        return expected_live
    if stage_base.exists():
        shutil.rmtree(stage_base)
    for directory in (data_stage, logs_stage, runtime_stage, indexes_stage):
        directory.mkdir(parents=True, exist_ok=True)
    _copy_mount_extras(
        context.paths, sources.namespaces, data_stage, logs_stage, runtime_stage
    )
    repo_registry_content, repo_blockers, _repo_registry_deduplications = (
        collect_repo_registry(sources.namespaces)
    )
    if repo_blockers:
        raise LaunchError(
            "Repository registry sources changed after planning.",
            code="TASKLEDGER_MIGRATION_PLAN_STALE",
            details={"blockers": repo_blockers},
        )
    if repo_registry_content is not None:
        (data_stage / "repos.json").write_bytes(repo_registry_content)
    _write_stage_records(
        plan, sources, stage_base, data_stage, logs_stage, runtime_stage
    )
    (runtime_stage / "locks").mkdir(exist_ok=True)
    staged_paths = _stage_paths(
        taskledger_paths_from_context(context),
        data_stage,
        runtime_stage,
        logs_stage,
        indexes_stage,
    )
    rebuild_taskledger_indexes(staged_paths)
    staged_tasks = list((data_stage / "tasks").glob("*/task.md"))
    actual_live = {parse_uuid7(path.parent.name) for path in staged_tasks}
    if actual_live != expected_live:
        raise LaunchError(
            "Staged task UUID inventory does not match the migration plan.",
            code="TASKLEDGER_LAYOUT7_VERIFY_FAILED",
        )
    mount_roots = (
        ("data", context.paths.data_root),
        ("logs", context.paths.logs_root),
        ("runtime", context.paths.runtime_root),
        ("indexes", context.paths.indexes_root),
    )
    physical_groups, topology_blockers = discover_physical_mount_groups(mount_roots)
    if topology_blockers:
        raise LaunchError(
            "Layout-6 physical mounts changed after planning.",
            code="TASKLEDGER_MIGRATION_PLAN_STALE",
            details={"blockers": topology_blockers},
        )
    compose_physical_mount_stages(physical_groups, stage_base)
    atomic_write_text(
        complete_marker,
        json.dumps(
            {
                "plan_id": plan["plan_id"],
                "stage_digest": _stage_digest(stage_base, complete_marker),
            },
            sort_keys=True,
        )
        + "\n",
    )
    return expected_live


def _publish_planned_mounts(
    plan: dict[str, object],
    groups: tuple[PhysicalMountGroup, ...],
    stage_base: Path,
    source_fingerprint: str,
) -> tuple[dict[str, str], list[dict[str, object]], list[dict[str, object]], list[str]]:
    stage_marker = stage_base / "stage-complete.json"
    stage_record = json.loads(stage_marker.read_text(encoding="utf-8"))
    if not isinstance(stage_record, dict) or stage_record.get(
        "stage_digest"
    ) != _stage_digest(stage_base, stage_marker):
        raise LaunchError(
            "Layout-7 migration stage changed after verification.",
            code="TASKLEDGER_LAYOUT7_STAGE_INVALID",
        )
    target = plan.get("target")
    if not isinstance(target, dict):
        raise LaunchError(
            "Layout migration plan has no target summary.",
            code="TASKLEDGER_MIGRATION_PLAN_STALE",
        )
    replacements = target.get("managed_replacements")
    deletions = target.get("managed_deletions")
    if not isinstance(replacements, list) or not isinstance(deletions, list):
        raise LaunchError(
            "Layout migration plan lacks managed path evidence.",
            code="TASKLEDGER_MIGRATION_PLAN_STALE",
        )
    managed_replacements = {
        Path(item["managed_path"]): item["source_sha256"]
        for item in replacements
        if isinstance(item, dict)
        and isinstance(item.get("managed_path"), str)
        and isinstance(item.get("source_sha256"), str)
    }
    backup_paths, physical_backups = backup_physical_mount_groups(
        groups, source_fingerprint
    )
    for group, staged_root in physical_mount_stage_paths(groups, stage_base):
        if staged_root.is_symlink() or not staged_root.is_dir():
            raise LaunchError(
                f"Composed physical mount stage is missing or unsafe: {staged_root}",
                code="TASKLEDGER_LAYOUT7_STAGE_INVALID",
            )
        _publish_stage(
            staged_root,
            group.root,
            managed_replacements=managed_replacements,
        )
    for raw_path in deletions:
        if not isinstance(raw_path, str):
            raise LaunchError(
                "Layout migration plan has an invalid managed deletion path.",
                code="TASKLEDGER_MIGRATION_PLAN_STALE",
            )
        path = Path(raw_path)
        expected_digest = managed_replacements.get(path)
        if (
            not path.is_file()
            or expected_digest is None
            or path_digest(path) != expected_digest
        ):
            raise LaunchError(
                f"Managed migration target changed after planning: {path}",
                code="TASKLEDGER_MIGRATION_PLAN_STALE",
            )
        path.unlink()
    return backup_paths, physical_backups, replacements, deletions


def apply_layout6_to_layout7(
    workspace_root: Path,
    *,
    plan_id: str | None = None,
    active_task: str | None = None,
    backup: bool = True,
) -> dict[str, object]:
    """Stage, verify, and publish one project-wide layout-7 namespace."""
    from taskledger.storage.indexes import rebuild_taskledger_indexes
    from taskledger.storage.project_context import load_project_context

    context = load_project_context(workspace_root, require_initialized=False)
    current_meta = read_storage_meta(context.project_root)
    if (
        current_meta is not None
        and current_meta.storage_layout_version == TASKLEDGER_STORAGE_LAYOUT_VERSION
    ):
        applied = _applied_layout7_result(context.paths, plan_id, active_task)
        if applied is not None:
            return applied
    plan = plan_layout6_to_layout7(workspace_root, active_task=active_task)
    if plan_id is None:
        raise LaunchError(
            "Layout-6 to layout-7 apply requires a reviewed plan ID.",
            code="TASKLEDGER_MIGRATION_PLAN_ID_REQUIRED",
            details={"plan": plan},
        )
    if plan_id is not None and plan.get("plan_id") != plan_id:
        raise LaunchError(
            "Layout migration plan ID changed; inspect the plan again.",
            code="TASKLEDGER_MIGRATION_PLAN_STALE",
        )
    blockers = plan.get("blockers")
    if isinstance(blockers, list) and blockers:
        raise LaunchError(
            "Layout-6 to layout-7 migration is blocked.",
            code="TASKLEDGER_LAYOUT7_MIGRATION_BLOCKED",
            details={"plan": plan},
        )
    paths = context.paths
    mount_roots = (
        ("data", paths.data_root),
        ("logs", paths.logs_root),
        ("runtime", paths.runtime_root),
        ("indexes", paths.indexes_root),
    )
    physical_groups, topology_blockers = discover_physical_mount_groups(mount_roots)
    if topology_blockers:
        raise LaunchError(
            "Layout-6 physical mounts changed after planning.",
            code="TASKLEDGER_MIGRATION_PLAN_STALE",
            details={"blockers": topology_blockers},
        )
    (
        source,
        namespaces,
        _paths_by_ref,
        identities,
        task_sources,
        alias_to_uuid,
        aliases,
    ) = _read_sources(context)
    (
        intro_records,
        intro_map,
        intro_slug_map,
        intro_blockers,
        _introduction_deduplications,
    ) = _collect_introductions(namespaces)
    if intro_blockers:
        raise LaunchError(
            "Introduction sources changed after planning.",
            code="TASKLEDGER_MIGRATION_PLAN_STALE",
            details={"blockers": intro_blockers},
        )
    sources = _MigrationSources(
        source,
        namespaces,
        identities,
        task_sources,
        alias_to_uuid,
        aliases,
        intro_records,
        intro_map,
        intro_slug_map,
    )
    source_summary = plan.get("source")
    if not isinstance(source_summary, dict):
        raise LaunchError(
            "Layout migration plan has no source summary.",
            code="TASKLEDGER_MIGRATION_PLAN_STALE",
        )
    selected_active = (
        source_summary.get("active_task_target")
        if isinstance(source_summary, dict)
        else None
    )
    source_fingerprint = (
        source_summary.get("source_fingerprint")
        if isinstance(source_summary, dict)
        else None
    )
    if not isinstance(source_fingerprint, str):
        raise LaunchError(
            "Layout migration plan has no source fingerprint.",
            code="TASKLEDGER_MIGRATION_PLAN_STALE",
        )
    if not isinstance(selected_active, dict):
        selected_active = None
    plan_hash = str(plan["plan_id"])
    stage_base = paths.data_root.parent / f".taskledger-layout7-stage-{plan_hash[:12]}"
    expected_live = _prepare_layout7_stage(context, plan, sources, stage_base)
    if not backup:
        raise LaunchError(
            "Layout-6 to layout-7 migration requires a complete source backup.",
            code="TASKLEDGER_LAYOUT7_BACKUP_REQUIRED",
        )
    final_plan = plan_layout6_to_layout7(workspace_root, active_task=active_task)
    if final_plan.get("plan_id") != plan_hash:
        raise LaunchError(
            "Layout migration sources changed during staging; inspect a new plan.",
            code="TASKLEDGER_MIGRATION_PLAN_STALE",
            details={"plan": final_plan},
        )
    backup_paths, physical_backups, replacement_records, raw_deletions = (
        _publish_planned_mounts(plan, physical_groups, stage_base, source_fingerprint)
    )
    from taskledger.storage.workspace_paths import taskledger_paths_from_context

    committed_paths = taskledger_paths_from_context(
        load_project_context(workspace_root, require_initialized=False)
    )
    rebuild_taskledger_indexes(committed_paths)
    actual_tasks = [path for path in committed_paths.tasks_dir.glob("*/task.md")]
    expected_task_count = len(expected_live)
    if len(actual_tasks) != expected_task_count:
        raise LaunchError(
            "Committed task count does not match the layout migration plan.",
            code="TASKLEDGER_LAYOUT7_VERIFY_FAILED",
        )
    previous_meta = read_storage_meta(context.project_root)
    if previous_meta is None:
        raise LaunchError("Storage metadata disappeared during layout migration.")
    try:
        from taskledger._version import __version__ as version
    except ImportError:
        version = "unknown"
    updated = StorageMeta(
        storage_layout_version=TASKLEDGER_STORAGE_LAYOUT_VERSION,
        record_schema_version=previous_meta.record_schema_version,
        created_with_taskledger=previous_meta.created_with_taskledger,
        created_at=previous_meta.created_at,
        last_migrated_with_taskledger=version,
        last_migrated_at=__import__(
            "taskledger.timeutils", fromlist=["utc_now_iso"]
        ).utc_now_iso(),
    )
    receipt_dir = paths.data_root / "migrations" / "layout6-to-layout7"
    receipt_dir.mkdir(parents=True, exist_ok=True)
    receipt_path = receipt_dir / f"{plan_hash}.json"
    receipt = {
        "plan_id": plan_hash,
        "source_layout_version": 6,
        "target_layout_version": TASKLEDGER_STORAGE_LAYOUT_VERSION,
        "selected_source_ledger_ref": source.selected_ref,
        "ledger_refs": list(source.refs),
        "alias_mapping": source_summary.get("alias_mapping", [])
        if isinstance(source_summary, dict)
        else [],
        "introduction_remaps": source_summary.get("introduction_remaps", [])
        if isinstance(source_summary, dict)
        else [],
        "active_task_target": selected_active,
        "active_task_selection_rule": source_summary.get(
            "active_task_selection_rule", []
        ),
        "runtime_control_choices": source_summary.get("runtime_control_choices", []),
        "locks": source_summary.get("locks", {}),
        "task_count": expected_task_count,
        "backup_paths": backup_paths,
        "physical_mount_groups": source_summary.get("physical_mount_groups", []),
        "physical_backups": physical_backups,
        "source_fingerprint": source_fingerprint,
        "alias_collisions": source_summary.get("alias_collisions", []),
        "root_overlay": source_summary.get("root_overlay", {}),
        "active_task_candidates": source_summary.get("active_task_candidates", []),
        "displaced_active_task_candidates": source_summary.get(
            "displaced_active_task_candidates", []
        ),
        "managed_replacements": replacement_records,
        "managed_deletions": raw_deletions,
    }
    atomic_write_text(
        receipt_path, json.dumps(receipt, indent=2, sort_keys=True) + "\n"
    )
    write_storage_meta(context.project_root, updated)
    # The marker is authoritative. Rebuild once more against committed paths.
    rebuild_taskledger_indexes(committed_paths)
    _remove_layout6_residue(paths)
    _verify_layout7_doctor(workspace_root)
    shutil.rmtree(stage_base, ignore_errors=True)
    return {
        "kind": "taskledger_layout_migration",
        "status": "applied",
        "plan_id": plan_hash,
        "source_layout_version": 6,
        "target_layout_version": TASKLEDGER_STORAGE_LAYOUT_VERSION,
        "ledger_refs": list(source.refs),
        "task_count": expected_task_count,
        "backup_paths": backup_paths,
        "receipt_path": str(receipt_path),
        "source_retained": True,
    }


__all__ = ["apply_layout6_to_layout7", "plan_layout6_to_layout7"]
