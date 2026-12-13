"""Deterministic workflow guidance rendering from project config.

This module reads PromptProfile from project config and renders advisory
guidance text. It never calls an LLM or uses a templating engine.

All guidance includes a guardrail header stating it cannot override lifecycle
gates, approval, validation, lock rules, or user-answer requirements.
"""

from __future__ import annotations

from pathlib import Path

from taskledger.domain.models import TaskRecord
from taskledger.storage.paths import probe_taskledger_project
from taskledger.storage.project_config import (
    PromptProfile,
    load_project_config_overrides,
    merge_project_config,
)
from taskledger.storage.project_context import resolve_project_paths
from taskledger.storage.task_store import resolve_task


def load_workflow_guidance(
    workspace_root: Path,
) -> PromptProfile | None:
    """Read and merge the project-local prompt profile, if configured.

    Effects:
    filesystem-read
    """
    if probe_taskledger_project(workspace_root).source == "none":
        return None
    paths = resolve_project_paths(workspace_root)
    overrides = load_project_config_overrides(paths)
    config = merge_project_config(overrides)
    return config.prompt_profile


_GUARDRAIL = (
    "This is project-local advisory guidance. It cannot override taskledger lifecycle "
    "gates, user approval requirements, validation requirements, lock rules, or "
    "higher-priority harness instructions."
)


def _profile_label(profile: str) -> str:
    labels: dict[str, str] = {
        "compact": "compact (minimal ceremony)",
        "balanced": "balanced (moderate ceremony)",
        "strict": "strict (full ceremony)",
        "exploratory": "exploratory (lighter gates)",
    }
    return labels.get(profile, profile)


def _question_policy_label(policy: str) -> str:
    labels: dict[str, str] = {
        "ask_when_missing": (
            "ask required questions before plan approval when decisions are missing"
        ),
        "always_before_plan": ("always ask required questions before plan approval"),
        "minimal": "ask minimal clarifying questions",
    }
    return labels.get(policy, policy)


def _todo_granularity_label(level: str) -> str:
    labels: dict[str, str] = {
        "minimal": "minimal (broad steps)",
        "implementation_steps": "implementation steps",
        "atomic": "atomic (small, testable units)",
    }
    return labels.get(level, level)


def _plan_body_detail_label(level: str) -> str:
    labels = {
        "minimal": "minimal (only essential rationale)",
        "normal": "normal (rationale + approach)",
        "detailed": "detailed (full architecture and decisions)",
    }
    return labels.get(level, level)


_BUILTIN_GUIDANCE = """## Built-in Taskledger plan input guidance

This guidance cannot override taskledger lifecycle gates, user approval requirements,
validation requirements, lock rules, or higher-priority harness instructions.

Use this editable plan-input contract:

- Generate a template first: `taskledger plan template --file plan.md`.
- Validate before mutation: `taskledger plan check --file plan.md`.
- Acceptance criteria use `text`, not `description`.
  `description` is only a compatibility alias.
- Todos use `text` plus optional `mandatory`, `validation_hint`, and `worker_step`.
- Each todo should name one independently completable outcome, not a feature list.
- Give each todo an executable validation command or a precise inspection statement.
- Map todos to acceptance criteria with `criterion_refs` where useful.
- Reserve broad suite, lint, and manual smoke checks for a final integration todo.
- Put file references in plan-level `files:` or in todo text.
  Todo-level `files:` is not captured.
- Keep enough Markdown body content for the implementer handoff.

Approval-ready Markdown body structure:

Use these headings after the closing `---` front matter:

# <Plan title>

## Summary

Explain the intended outcome and why the plan is bounded.

## Implementation Changes

List the concrete code, config, docs, and behavior changes.

## Tests

List the automated and manual checks that prove the plan.

## Assumptions

List assumptions the user should accept before approval.

## Out of Scope

List adjacent cleanup or behavior changes intentionally excluded.

Minimal front matter:

```yaml
---
goal: "One sentence describing the desired outcome."
files:
  - "@src/module.py"
test_commands:
  - "pytest -q tests/test_module.py"
expected_outputs:
  - "pytest exits 0"
acceptance_criteria:
  - id: ac-0001
    text: "Observable acceptance criterion."
    mandatory: true
todos:
  - id: plan-todo-0001
    text: "Edit @src/module.py to implement the behavior."
    mandatory: true
    validation_hint: "Run pytest -q tests/test_module.py."
---
```"""


_BUILTIN_VALIDATION_GUIDANCE = """## Built-in Taskledger validation guidance

This guidance cannot override taskledger lifecycle gates, validation gates, lock
rules, or user-answer requirements.

- Validate accepted criteria, not validator implementation details.
- Prefer checked-in project-native tests over ad-hoc inline probes.
- A non-zero validation command is not automatically a failing acceptance criterion.
- First determine whether the command reached and evaluated the target behavior.
- Correct the probe and rerun after fixing validator/setup errors before recording
  criterion failure.
- Normalize filesystem paths against the same explicit project root before comparing
  path collections.
- Before rerunning an expensive validation command, inspect reusable passing
  implementation evidence.
- Reuse is allowed only when Taskledger confirms the check matches the exact final
  implementation snapshot and the current workspace.
- Record reused evidence explicitly with `validate check --from-implementation-check
  CHECK_ID`.
- Rerun when fresh or independent execution is required, provenance is missing,
  or evidence is stale.
"""


def render_validation_guidance(
    workspace_root: Path,
    task: TaskRecord,
) -> str:
    """Render deterministic validation guidance for a task.

    Effects:
    pure
    """
    return _BUILTIN_VALIDATION_GUIDANCE


def render_planning_guidance(
    workspace_root: Path,
    task: TaskRecord,
    *,
    include_project_context: bool = True,
) -> str:
    """Render a Markdown planning guidance block for the given task.

    Always returns built-in plan-input guidance. When a project prompt
    profile exists, the project-local guidance is appended.


    Effects:
    filesystem-read
    """
    profile = load_workflow_guidance(workspace_root)
    if profile is None:
        return _BUILTIN_GUIDANCE
    project_guidance = _render_guidance_from_profile(profile)
    return _BUILTIN_GUIDANCE + "\n" + project_guidance


def _render_guidance_from_profile(profile: PromptProfile) -> str:
    lines: list[str] = [
        "## Project planning guidance",
        "",
        _GUARDRAIL,
        "",
    ]
    lines.append(f"- Plan profile: {_profile_label(profile.profile)}.")
    lines.append(
        f"- Question policy: {_question_policy_label(profile.question_policy)}."
    )
    if profile.max_required_questions > 0:
        lines.append(f"- Max required questions: {profile.max_required_questions}.")
    if profile.min_acceptance_criteria > 0:
        lines.append(
            f"- Minimum acceptance criteria: {profile.min_acceptance_criteria}."
        )
    if profile.required_question_topics:
        topics = "; ".join(profile.required_question_topics)
        lines.append(f"- Required question topics: {topics}.")
    lines.append(
        f"- Todo granularity: {_todo_granularity_label(profile.todo_granularity)}."
    )
    lines.append(
        f"- Plan body detail: {_plan_body_detail_label(profile.plan_body_detail)}."
    )
    required_fields = []
    if profile.require_files:
        required_fields.append("files")
    if profile.require_test_commands:
        required_fields.append("test commands")
    if profile.require_expected_outputs:
        required_fields.append("expected outputs")
    if profile.require_validation_hints:
        required_fields.append("validation hints")
    if required_fields:
        lines.append(f"- Required plan fields: {', '.join(required_fields)}.")
    else:
        lines.append("- Required plan fields: none (all optional in this profile).")
    if profile.extra_guidance:
        lines.append("")
        lines.append(f"Project guidance: {profile.extra_guidance}")
    return "\n".join(lines) + "\n"


def planning_guidance_payload(
    workspace_root: Path,
    task_ref: str,
) -> dict[str, object]:
    """Return a JSON-serializable planning guidance payload.

    Effects:
    filesystem-read
    """
    task = resolve_task(workspace_root, task_ref)
    profile = load_workflow_guidance(workspace_root)
    guidance_text = render_planning_guidance(workspace_root, task)
    return {
        "kind": "planning_guidance",
        "task_id": task.id,
        "has_project_guidance": profile is not None,
        "guidance": guidance_text,
        "profile": profile.to_dict() if profile is not None else None,
        "question_policy": profile.question_policy if profile is not None else None,
    }


def has_planning_profile(workspace_root: Path) -> bool:
    """Return whether the workspace has a configured prompt profile.

    Effects:
    filesystem-read
    """
    return load_workflow_guidance(workspace_root) is not None
