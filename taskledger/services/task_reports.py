"""Human-readable task report service.

Generates structured Markdown (or JSON) reports for a single task.
Read-only: does not mutate storage or append events.
"""

from __future__ import annotations

from pathlib import Path

from taskledger.errors import LaunchError
from taskledger.services.task_report_rendering import (
    _append_acceptance_criteria,
    _append_accepted_plan,
    _append_changes,
    _append_checks,
    _append_code_reviews,
    _append_command_log,
    _append_description,
    _append_events,
    _append_external_work,
    _append_files,
    _append_implementation,
    _append_locks,
    _append_next_action,
    _append_plans,
    _append_questions,
    _append_relationships,
    _append_requirements,
    _append_summary,
    _append_title,
    _append_todos,
    _append_validation,
    _heading_for,
)
from taskledger.services.task_report_types import (
    ReportFormat as ReportFormat,  # noqa: PLC0414
)
from taskledger.services.task_report_types import (
    ReportPreset as ReportPreset,  # noqa: PLC0414
)
from taskledger.services.task_report_types import (
    TaskReportOptions,
)

VALID_SECTIONS = (
    "summary",
    "description",
    "relationships",
    "requirements",
    "files",
    "questions",
    "plans",
    "accepted-plan",
    "acceptance-criteria",
    "todos",
    "implementation",
    "checks",
    "code-reviews",
    "changes",
    "command-log",
    "validation",
    "locks",
    "events",
    "external-work",
    "next-action",
)

SUMMARY_SECTIONS = (
    "summary",
    "description",
    "relationships",
    "requirements",
    "files",
    "next-action",
)

PLANNING_SECTIONS = (
    "summary",
    "description",
    "relationships",
    "requirements",
    "files",
    "questions",
    "plans",
    "accepted-plan",
    "acceptance-criteria",
    "todos",
    "next-action",
)

IMPLEMENTATION_SECTIONS = (
    "summary",
    "description",
    "accepted-plan",
    "acceptance-criteria",
    "todos",
    "implementation",
    "checks",
    "code-reviews",
    "changes",
    "locks",
    "next-action",
)

VALIDATION_SECTIONS = (
    "summary",
    "description",
    "accepted-plan",
    "acceptance-criteria",
    "todos",
    "implementation",
    "checks",
    "code-reviews",
    "changes",
    "validation",
    "next-action",
)

FULL_SECTIONS = (
    "summary",
    "description",
    "relationships",
    "requirements",
    "files",
    "questions",
    "plans",
    "accepted-plan",
    "acceptance-criteria",
    "todos",
    "implementation",
    "checks",
    "code-reviews",
    "changes",
    "command-log",
    "validation",
    "locks",
    "external-work",
    "next-action",
)

ARCHIVE_SECTIONS = FULL_SECTIONS + ("events",)

PRESET_SECTIONS: dict[str, tuple[str, ...]] = {
    "summary": SUMMARY_SECTIONS,
    "planning": PLANNING_SECTIONS,
    "implementation": IMPLEMENTATION_SECTIONS,
    "validation": VALIDATION_SECTIONS,
    "full": FULL_SECTIONS,
    "archive": ARCHIVE_SECTIONS,
}


def normalize_report_section(name: str) -> str:
    """Normalize a report-section name for option matching.

    Effects:
    pure
    """
    return name.strip().lower()


def resolve_report_sections(
    *,
    preset: str,
    sections: tuple[str, ...],
    include_sections: tuple[str, ...],
    exclude_sections: tuple[str, ...],
) -> tuple[str, ...]:
    """Resolve report sections from a preset and include/exclude options.

    Effects:
    pure
    """
    if preset not in PRESET_SECTIONS:
        raise LaunchError(f"Unsupported task report preset: {preset}")
    for raw in sections + include_sections + exclude_sections:
        normalized = normalize_report_section(raw)
        if normalized not in VALID_SECTIONS:
            raise LaunchError(f"Unsupported task report section: {raw}")

    if sections:
        base = tuple(normalize_report_section(s) for s in sections)
    else:
        base = PRESET_SECTIONS[preset]

    result: list[str] = []
    for section in [
        *base,
        *(normalize_report_section(s) for s in include_sections),
    ]:
        if section not in result:
            result.append(section)

    excluded = {normalize_report_section(s) for s in exclude_sections}
    return tuple(s for s in result if s not in excluded)


def _prime_external_work(
    data: dict[str, object],
    sections: tuple[str, ...],
    workspace_root: Path,
    task: object,
) -> None:
    if "external-work" not in sections:
        return
    from taskledger.domain.models import TaskRecord
    from taskledger.services.work_history import task_external_work_runs

    assert isinstance(task, TaskRecord)
    data["external_work"] = task_external_work_runs(workspace_root, task)


def build_task_report_payload(
    workspace_root: Path,
    task_ref: str,
    *,
    options: TaskReportOptions | None = None,
) -> dict[str, object]:
    """Load selected task data into a structured report payload.

    Effects:
    filesystem-read
    """
    if options is None:
        options = TaskReportOptions()
    if options.events_limit < 0:
        raise LaunchError("--events-limit must be >= 0.")
    if options.command_log_limit < 0:
        raise LaunchError("--command-log-limit must be >= 0.")

    from taskledger.services.change_tracking import list_events as _list_events
    from taskledger.services.navigation import next_action as _next_action
    from taskledger.services.task_views import build_task_relationship_payload
    from taskledger.services.validation import build_validation_gate_report
    from taskledger.storage.task_store import (
        list_changes,
        list_checks,
        list_code_reviews,
        list_plans,
        list_questions,
        list_runs,
        load_links,
        load_requirements,
        load_todos,
        resolve_lock,
        resolve_plan,
        resolve_task,
    )

    task = resolve_task(workspace_root, task_ref)
    resolved_sections = resolve_report_sections(
        preset=options.preset,
        sections=options.sections,
        include_sections=options.include_sections,
        exclude_sections=options.exclude_sections,
    )

    _data: dict[str, object] = {}
    _prime_external_work(_data, resolved_sections, workspace_root, task)

    def _load(key: str) -> object:
        if key in _data:
            return _data[key]
        if key == "plans":
            val: object = list_plans(workspace_root, task.id)
        elif key == "questions":
            val = list_questions(workspace_root, task.id)
        elif key in ("runs", "changes", "checks", "code_reviews"):
            val = (
                list_runs(workspace_root, task.id)
                if key == "runs"
                else (
                    list_changes(workspace_root, task.id)
                    if key == "changes"
                    else (
                        list_checks(workspace_root, task.id)
                        if key == "checks"
                        else (
                            list_code_reviews(workspace_root, task.id)
                            if key == "code_reviews"
                            else []
                        )
                    )
                )
            )
        elif key == "todos":
            val = load_todos(workspace_root, task.id).todos
        elif key == "links":
            val = load_links(workspace_root, task.id).links

        elif key == "requirements":
            val = load_requirements(workspace_root, task.id).requirements
        elif key == "lock":
            val = resolve_lock(workspace_root, task.id)
        elif key == "events":
            all_events = _list_events(workspace_root)
            val = [e for e in all_events if e.get("task_id") == task.id]
        elif key == "command_logs":
            from taskledger.storage.agent_logs import load_agent_command_logs

            val = load_agent_command_logs(
                workspace_root,
                task_id=task.id,
                limit=options.command_log_limit or None,
            )
        elif key == "duplicate_log_ids":
            from taskledger.storage.agent_logs import detect_duplicate_log_ids

            val = detect_duplicate_log_ids(workspace_root, task_id=task.id)
        elif key == "relationships":
            val = build_task_relationship_payload(workspace_root, task)
        elif key == "validation_report":
            val = build_validation_gate_report(workspace_root, task)
        elif key == "next_action":
            val = _next_action(workspace_root, task.id)
        else:
            val = None
        _data[key] = val
        return val

    accepted_plan = None
    if task.accepted_plan_version is not None:
        accepted_plan = resolve_plan(
            workspace_root,
            task.id,
            version=task.accepted_plan_version,
        )

    return {
        "task": task,
        "sections": resolved_sections,
        "options": options,
        "_load": _load,
        "accepted_plan": accepted_plan,
    }


def render_task_report_markdown(payload: dict[str, object]) -> str:
    """Render a structured task report payload as Markdown.

    Effects:
    pure
    """
    from taskledger.domain.models import TaskRecord

    task = payload["task"]
    assert isinstance(task, TaskRecord)
    sections = payload["sections"]
    assert isinstance(sections, tuple)
    options = payload["options"]
    assert isinstance(options, TaskReportOptions)
    _load = payload["_load"]
    accepted_plan = payload["accepted_plan"]

    lines: list[str] = []
    _append_title(lines, task)

    section_renderers: dict[str, object] = {
        "summary": _append_summary,
        "description": _append_description,
        "relationships": _append_relationships,
        "requirements": _append_requirements,
        "files": _append_files,
        "questions": _append_questions,
        "plans": _append_plans,
        "accepted-plan": _append_accepted_plan,
        "acceptance-criteria": _append_acceptance_criteria,
        "todos": _append_todos,
        "implementation": _append_implementation,
        "changes": _append_changes,
        "external-work": _append_external_work,
        "checks": _append_checks,
        "code-reviews": _append_code_reviews,
        "command-log": _append_command_log,
        "validation": _append_validation,
        "locks": _append_locks,
        "events": _append_events,
        "next-action": _append_next_action,
    }

    for section in sections:
        renderer = section_renderers.get(section)
        if renderer is not None:
            renderer(  # type: ignore[operator]
                lines,
                task,
                _load,
                accepted_plan,
                options,
            )
        elif options.include_empty:
            lines.append(f"## {_heading_for(section)}")
            lines.append("")

    result = "\n".join(lines)
    if result and not result.endswith("\n"):
        result += "\n"
    return result


def render_task_report(
    workspace_root: Path,
    task_ref: str,
    *,
    options: TaskReportOptions | None = None,
    format_name: str = "markdown",
) -> dict[str, object]:
    """Build a task report in the requested human or JSON-compatible format.

    Effects:
    filesystem-read
    """
    if options is None:
        options = TaskReportOptions()
    if format_name not in ("markdown", "json"):
        raise LaunchError(f"Unsupported task report format: {format_name}")

    from taskledger.domain.models import TaskRecord

    payload = build_task_report_payload(
        workspace_root,
        task_ref,
        options=options,
    )
    task = payload["task"]
    assert isinstance(task, TaskRecord)

    content = render_task_report_markdown(payload)

    result: dict[str, object] = {
        "kind": "task_report",
        "task_id": task.id,
        "title": task.title,
        "format": format_name,
        "preset": options.preset,
        "sections": (
            list(payload["sections"])
            if isinstance(payload["sections"], list | tuple)
            else []
        ),
        "content": content,
    }
    return result
