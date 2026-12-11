"""Read-only evidence collection and rendering for layout-6 migration plans."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

from taskledger.migrations.layout6_attribution import (
    ReviewedLayout6Attributions,
    load_layout6_attribution_map,
)
from taskledger.migrations.layout6_branch_layout import Layout6Namespace
from taskledger.migrations.layout6_identity_resolution import Layout6IdentityResolver
from taskledger.migrations.layout6_mount_topology import (
    PhysicalMountGroup,
    discover_physical_mount_groups,
    fingerprint_physical_mount_groups,
)
from taskledger.migrations.layout6_root_overlay import (
    ROOT_OVERLAY_REF,
    runtime_control_choices,
    summarize_root_overlay,
)
from taskledger.migrations.layout6_secondary_merge import _inspect_secondary_state
from taskledger.storage.event_identity_history import load_event_identity_attributions


@dataclass(slots=True)
class _Layout6PlanEvidence:
    source: Any
    namespaces: tuple[Layout6Namespace, ...]
    identities: tuple[Any, ...]
    task_sources: tuple[Any, ...]
    alias_to_uuid: Layout6IdentityResolver
    aliases: dict[UUID, str]
    blockers: list[dict[str, object]]
    intro_map: dict[tuple[str, str], str]
    intro_slug_map: dict[tuple[str, str], str]
    task_bundle_deduplications: list[dict[str, object]]
    tombstone_deduplications: list[dict[str, object]]
    introduction_deduplications: list[dict[str, object]]
    releases: Any
    release_deduplications: list[dict[str, object]]
    repo_registry_content: bytes | None
    repo_registry_deduplications: list[dict[str, object]]
    lock_summary: dict[str, object]
    candidates: list[dict[str, object]]
    selected_active: dict[str, object] | None
    relationship_count: int
    event_count: int
    global_event_count: int
    agent_log_count: int
    snapshot_count: int
    event_deduplications: list[dict[str, object]]
    agent_log_deduplications: list[dict[str, object]]
    snapshot_deduplications: list[dict[str, object]]
    event_assessment: Any
    snapshot_assessment: Any
    reviewable_event_attributions: tuple[dict[str, object], ...]
    reviewable_snapshot_attributions: tuple[dict[str, object], ...]
    physical_groups: tuple[PhysicalMountGroup, ...]
    source_fingerprint: str
    attribution_data: ReviewedLayout6Attributions | None


def _collect_layout6_plan_evidence(
    context: Any,
    active_task: str | None,
    attribution_map: Path | None,
) -> _Layout6PlanEvidence:
    import taskledger.migrations.layout6_to_layout7 as migration

    (
        source,
        namespaces,
        _paths_by_ref,
        identities,
        task_sources,
        alias_to_uuid,
        aliases,
    ) = migration._read_sources(context)
    blockers: list[dict[str, object]] = []
    repo_registry_content, repo_blockers, repo_registry_deduplications = (
        migration.collect_repo_registry(namespaces)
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
    ) = migration._collect_introductions(namespaces)
    (
        task_uuid_blockers,
        task_bundle_deduplications,
        tombstone_deduplications,
    ) = migration._duplicate_uuid_blockers(
        identities, task_sources, aliases, alias_to_uuid, intro_map
    )
    blockers.extend(task_uuid_blockers)
    blockers.extend(intro_blockers)
    releases, release_blockers, release_deduplications = (
        migration._collect_release_conflicts(namespaces, alias_to_uuid)
    )
    blockers.extend(release_blockers)
    lock_summary = migration._inspect_locks(
        namespaces, context.paths.runtime_root / "locks"
    )
    if lock_summary["active_count"] or lock_summary["malformed_count"]:
        blockers.append({"code": "locks_block_migration", **lock_summary})
    candidates, selected_active, active_blockers = migration._select_active_task_target(
        source, namespaces, alias_to_uuid, aliases, active_task
    )
    blockers.extend(active_blockers)
    relationship_count, relationship_blockers = migration._preflight_task_sources(
        task_sources,
        aliases,
        alias_to_uuid,
        intro_map,
    )
    blockers.extend(relationship_blockers)
    event_identity_history = load_event_identity_attributions(context.paths)
    (
        event_count,
        global_event_count,
        agent_log_count,
        snapshot_count,
        secondary_blockers,
        event_deduplications,
        agent_log_deduplications,
        snapshot_deduplications,
        event_assessment,
        snapshot_assessment,
    ) = _inspect_secondary_state(
        namespaces,
        task_sources,
        alias_to_uuid,
        aliases,
        event_identity_history,
    )
    mount_roots = (
        ("data", context.paths.data_root),
        ("logs", context.paths.logs_root),
        ("runtime", context.paths.runtime_root),
        ("indexes", context.paths.indexes_root),
    )
    physical_groups, topology_blockers = discover_physical_mount_groups(mount_roots)
    blockers.extend(topology_blockers)
    source_fingerprint = fingerprint_physical_mount_groups(physical_groups, blockers)
    reviewable_event_attributions = event_assessment.unresolved_events
    reviewable_snapshot_attributions = snapshot_assessment.blockers
    attribution_data = None
    if attribution_map is not None:
        attribution_data = load_layout6_attribution_map(
            attribution_map,
            source_fingerprint=source_fingerprint,
            unresolved_events=event_assessment.unresolved_events,
            unresolved_snapshots=snapshot_assessment.blockers,
        )
        (
            event_count,
            global_event_count,
            agent_log_count,
            snapshot_count,
            secondary_blockers,
            event_deduplications,
            agent_log_deduplications,
            snapshot_deduplications,
            event_assessment,
            snapshot_assessment,
        ) = _inspect_secondary_state(
            namespaces,
            task_sources,
            alias_to_uuid,
            aliases,
            event_identity_history,
            attribution_data,
        )
    blockers.extend(secondary_blockers)
    return _Layout6PlanEvidence(
        source=source,
        namespaces=namespaces,
        identities=identities,
        task_sources=task_sources,
        alias_to_uuid=alias_to_uuid,
        aliases=aliases,
        blockers=blockers,
        intro_map=intro_map,
        intro_slug_map=intro_slug_map,
        task_bundle_deduplications=task_bundle_deduplications,
        tombstone_deduplications=tombstone_deduplications,
        introduction_deduplications=introduction_deduplications,
        releases=releases,
        release_deduplications=release_deduplications,
        repo_registry_content=repo_registry_content,
        repo_registry_deduplications=repo_registry_deduplications,
        lock_summary=lock_summary,
        candidates=candidates,
        selected_active=selected_active,
        relationship_count=relationship_count,
        event_count=event_count,
        global_event_count=global_event_count,
        agent_log_count=agent_log_count,
        snapshot_count=snapshot_count,
        event_deduplications=event_deduplications,
        agent_log_deduplications=agent_log_deduplications,
        snapshot_deduplications=snapshot_deduplications,
        event_assessment=event_assessment,
        snapshot_assessment=snapshot_assessment,
        reviewable_event_attributions=reviewable_event_attributions,
        reviewable_snapshot_attributions=reviewable_snapshot_attributions,
        physical_groups=physical_groups,
        source_fingerprint=source_fingerprint,
        attribution_data=attribution_data,
    )


def _layout6_source_summary(
    evidence: _Layout6PlanEvidence,
) -> tuple[dict[str, object], list[dict[str, object]]]:
    source = evidence.source
    alias_mapping = [
        {
            "source_ledger_ref": claim.source_scope,
            "old_task_id": claim.alias,
            "task_uuid": str(claim.task_uuid),
            "new_task_id": evidence.aliases[claim.task_uuid],
            "claim_strength": claim.strength,
            "source_path": str(claim.source_path),
        }
        for claim in evidence.alias_to_uuid.claims
    ]
    intro_remaps = [
        {
            "source_ledger_ref": ref,
            "old_intro_ref": old,
            "new_intro_id": evidence.intro_map[(ref, old)],
            "new_intro_slug": slug,
        }
        for (ref, old), slug in sorted(evidence.intro_slug_map.items())
    ]
    root_overlay = next(
        namespace
        for namespace in evidence.namespaces
        if namespace.ref == ROOT_OVERLAY_REF
    )
    root_overlay_summary = summarize_root_overlay(
        root_overlay, evidence.task_sources, evidence.candidates
    )
    control_choices, control_warnings, control_blockers = runtime_control_choices(
        evidence.namespaces, source.selected_ref
    )
    evidence.blockers.extend(control_blockers)
    reviewable_event_rows = [
        item
        for item in evidence.event_assessment.unresolved_events
        if item.get("code") == "ambiguous_task_alias_reference"
    ]
    reviewable_snapshot_rows = [
        item
        for item in evidence.snapshot_assessment.blockers
        if item.get("code") == "ambiguous_workspace_snapshot_owner"
    ]
    attribution_remediation = None
    if reviewable_event_rows or reviewable_snapshot_rows:
        attribution_remediation = {
            "event_count": len(reviewable_event_rows),
            "workspace_snapshot_count": len(reviewable_snapshot_rows),
            "template_command": "taskledger migrate attribution-template PATH",
            "plan_command": "taskledger migrate plan --attribution-map PATH",
        }
    summary: dict[str, object] = {
        "layout_version": 6,
        "source_fingerprint": evidence.source_fingerprint,
        "reviewed_attribution": (
            evidence.attribution_data.summary()
            if evidence.attribution_data is not None
            else None
        ),
        "attribution_remediation": attribution_remediation,
        "physical_mount_groups": [
            {"root": str(group.root), "logical_roles": list(group.logical_roles)}
            for group in evidence.physical_groups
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
                for task in evidence.task_sources
                if task.namespace.ref == namespace.ref and task.state == "live"
            )
            for namespace in evidence.namespaces
        },
        "task_uuid_count": len(
            {identity.task_uuid for identity in evidence.identities}
        ),
        "tombstone_reserved_count": len(
            {
                identity.task_uuid
                for identity in evidence.identities
                if identity.state in {"tombstone", "reserved"}
            }
        ),
        "alias_mapping": alias_mapping,
        "alias_collisions": evidence.alias_to_uuid.collisions(),
        "task_bundle_deduplications": evidence.task_bundle_deduplications,
        "tombstone_deduplications": evidence.tombstone_deduplications,
        "introduction_remaps": intro_remaps,
        "introduction_deduplications": evidence.introduction_deduplications,
        "release_versions": evidence.releases,
        "release_deduplications": evidence.release_deduplications,
        "repo_registry_present": evidence.repo_registry_content is not None,
        "repo_registry_deduplications": evidence.repo_registry_deduplications,
        "active_task_candidates": [
            {key: value for key, value in item.items() if key != "state"}
            for item in evidence.candidates
        ],
        "active_task_target": evidence.selected_active,
        "displaced_active_task_candidates": [
            {key: value for key, value in item.items() if key != "state"}
            for item in evidence.candidates
            if evidence.selected_active is not None
            and item.get("task_uuid") != evidence.selected_active.get("task_uuid")
        ],
        "locks": evidence.lock_summary,
        "event_count": evidence.event_count,
        "global_event_count": evidence.global_event_count,
        "event_resolution_summary": evidence.event_assessment.resolution_summary(),
        "unresolved_event_attributions": list(
            evidence.event_assessment.unresolved_events
        ),
        "event_resolutions": [
            {
                "source_ledger_ref": item.source.source_ledger_ref,
                "relative_path": item.source.relative_path,
                "line_number": item.source.line_number,
                "event_id": item.source.event.event_id,
                "raw_sha256": item.source.raw_sha256,
                "task_uuid": (
                    str(item.task_uuid) if item.task_uuid is not None else None
                ),
                "task_id": item.normalized.task_id,
                "basis": item.basis,
                "history_basis": item.history_basis,
            }
            for item in evidence.event_assessment.resolved_events
        ],
        "event_deduplications": evidence.event_deduplications,
        "agent_log_count": evidence.agent_log_count,
        "agent_log_deduplications": evidence.agent_log_deduplications,
        "workspace_snapshot_resolution_summary": (
            evidence.snapshot_assessment.resolution_summary()
        ),
        "unresolved_workspace_snapshot_attributions": list(
            evidence.snapshot_assessment.blockers
        ),
        "reviewable_event_attributions": list(evidence.reviewable_event_attributions),
        "reviewable_workspace_snapshot_attributions": list(
            evidence.reviewable_snapshot_attributions
        ),
        "workspace_snapshot_resolutions": [
            {
                "source_ledger_ref": item.source.source_ledger_ref,
                "relative_path": item.source.relative_path,
                "source_sha256": item.source.source_sha256,
                "legacy_task_id": item.source.legacy_task_id,
                "payload_task_uuid": item.source.payload_task_uuid,
                "task_uuid": str(item.task_uuid),
                "basis": item.basis,
                "referenced_by": [
                    {
                        "owner_task_uuid": str(reference.owner_task_uuid),
                        "owner_source_ledger_ref": reference.owner_source_ledger_ref,
                        "run_path": str(reference.run_path),
                        "workspace_snapshot_ref": reference.workspace_snapshot_ref,
                    }
                    for reference in item.source.referenced_by
                ],
            }
            for item in evidence.snapshot_assessment.resolved_snapshots
        ],
        "workspace_snapshot_deduplications": evidence.snapshot_deduplications,
        "workspace_snapshot_count": evidence.snapshot_count,
        "relationship_rewrite_count": evidence.relationship_count,
    }
    return summary, control_warnings
