"""Plan template rendering and guidance."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from taskledger.domain.models import QuestionRecord
from taskledger.domain.states import EXIT_CODE_BAD_INPUT
from taskledger.errors import make_launch_error
from taskledger.services.worker_pipeline_config import load_worker_pipeline_config
from taskledger.storage.task_store import list_questions, resolve_task
from taskledger.storage.worker_pipeline_config import WorkerPipelineConfig

_REQUIRED_PLAN_FIELDS = ("goal", "acceptance_criteria", "todos")
_RECOMMENDED_PLAN_FIELDS = ("files", "test_commands", "expected_outputs")


def plan_template(
    workspace_root: Path,
    task_ref: str,
    *,
    from_answers: bool = False,
    include_guidance: bool = False,
    with_worker_pipeline: bool = False,
) -> dict[str, object]:
    """Render editable plan input with optional answers and guidance.

    Effects:
    filesystem-read
    """
    task = resolve_task(workspace_root, task_ref)
    guidance_text = ""
    if include_guidance:
        from taskledger.services.workflow_guidance import (
            render_planning_guidance,
        )

        guidance_text = render_planning_guidance(workspace_root, task)
    answered_questions = [
        item
        for item in list_questions(workspace_root, task.id)
        if item.status == "answered" and item.required_for_plan
    ]
    worker_pipeline: WorkerPipelineConfig | None = None
    if with_worker_pipeline:
        worker_pipeline = _worker_pipeline_for_plan_template(workspace_root)
    template_text = _render_plan_template(
        answered_questions if from_answers else (),
        worker_pipeline=worker_pipeline,
    )
    if include_guidance and guidance_text:
        template_text = _insert_guidance_into_plan_template(
            template_text,
            guidance_text,
        )
    return {
        "kind": "plan_template",
        "task_id": task.id,
        "from_answers": from_answers,
        "template": template_text,
        "answered_question_ids": [item.id for item in answered_questions]
        if from_answers
        else [],
        "recommended_plan_fields": list(_RECOMMENDED_PLAN_FIELDS),
        "guidance": guidance_text,
        "with_worker_pipeline": with_worker_pipeline,
    }


def _planning_template_hints(*, from_answers: bool) -> dict[str, object]:
    return {
        "template_command": _plan_template_command(from_answers=from_answers),
        "required_plan_fields": list(_REQUIRED_PLAN_FIELDS),
        "recommended_plan_fields": list(_RECOMMENDED_PLAN_FIELDS),
    }


def _plan_template_command(*, from_answers: bool) -> str:
    command = "taskledger plan template"
    if from_answers:
        command += " --from-answers"
    return f"{command} --file plan.md"


def _render_plan_template(
    answered_questions: Sequence[QuestionRecord],
    *,
    worker_pipeline: WorkerPipelineConfig | None = None,
) -> str:
    lines = [
        "---",
        "# Taskledger editable plan input.",
        "# Keep this front matter valid YAML.",
        "# Do not invent fields. Run `taskledger plan check --file ./plan.md`",
        "# before upsert.",
        "",
        'goal: "<one sentence describing the desired outcome>"',
        "",
        "# Plan-level files only. Todo-level `files:` is not captured.",
        "files:",
        '  - "@path/to/file.py"',
        "test_commands:",
        '  - "pytest -q path/to/test_file.py"',
        "expected_outputs:",
        '  - "pytest exits 0"',
        "",
        "# Acceptance criteria MUST use `text`, not `description`.",
        "# Supported keys: id, text, mandatory.",
        "acceptance_criteria:",
        "  - id: ac-0001",
        '    text: "<observable acceptance criterion>"',
        "    mandatory: true",
        "",
        "# Todos materialize into the implementation checklist.",
        "# Supported keys: id, text, mandatory, validation_hint,",
        "# worker_step, criterion_refs.",
        "todos:",
        "  - id: plan-todo-0001",
        '    text: "Edit @path/to/file.py to implement <specific behavior>."',
        "    mandatory: true",
        (
            '    validation_hint: "Run pytest -q path/to/test_file.py '
            'and inspect the expected output."'
        ),
        "---",
        "",
        "<!-- Human-facing implementation handoff. -->",
        "",
        "# <short approval plan title>",
        "",
        "## Summary",
        "",
        "<2-5 sentences describing the outcome, rationale, and boundaries>",
        "",
        "## Implementation Changes",
        "",
        "- <specific code/config/docs change>",
        "- <specific code/config/docs change>",
        "",
        "## Tests",
        "",
        "- <test command or regression case>",
        "- <manual verification, if needed>",
        "",
        "## Assumptions",
        "",
        "- <assumption the approver should accept>",
        "",
        "## Out of Scope",
        "",
        "- <nearby cleanup or behavior change intentionally excluded>",
        "",
        "",
    ]
    if answered_questions:
        lines.extend(["", "## Notes from answered questions", ""])
        for item in answered_questions:
            lines.append(f"- {item.id}: {item.answer}")
    if worker_pipeline is not None:
        lines.extend(_worker_pipeline_template_hints(worker_pipeline))
    return "\n".join(lines) + "\n"


def _insert_guidance_into_plan_template(template_text: str, guidance_text: str) -> str:
    normalized_guidance = guidance_text.strip()
    if not normalized_guidance:
        return template_text

    lines = template_text.splitlines()
    front_matter_end_index: int | None = None
    delimiter_count = 0
    for idx, line in enumerate(lines):
        if line.strip() == "---":
            delimiter_count += 1
            if delimiter_count == 2:
                front_matter_end_index = idx
                break
    if front_matter_end_index is None:
        return template_text

    insertion = [
        "",
        "<!-- Advisory project planning guidance from taskledger plan guidance. -->",
        "",
        normalized_guidance,
        "",
    ]
    updated_lines = (
        lines[: front_matter_end_index + 1]
        + insertion
        + lines[front_matter_end_index + 1 :]
    )
    return "\n".join(updated_lines).rstrip() + "\n"


def _worker_pipeline_for_plan_template(
    workspace_root: Path,
) -> WorkerPipelineConfig:
    pipeline = load_worker_pipeline_config(workspace_root)
    if pipeline is None or not pipeline.enabled:
        raise make_launch_error(
            "taskledger plan template --with-worker-pipeline requires an enabled "
            "worker pipeline.",
            EXIT_CODE_BAD_INPUT,
        )
    if pipeline.mode not in {"template", "guided"}:
        raise make_launch_error(
            "Worker pipeline plan template hints require "
            "worker_pipeline.mode = 'template' or 'guided'.",
            EXIT_CODE_BAD_INPUT,
        )
    return pipeline


def _worker_pipeline_template_hints(pipeline: WorkerPipelineConfig) -> list[str]:
    lines = ["", "## Optional worker pipeline todo hints", ""]
    lines.append(
        "This project has a configured worker pipeline. Add `worker_step` to any "
        "plan todo that should map to a specific worker step."
    )
    lines.extend(["", "Configured worker steps:"])
    for step in pipeline.steps:
        lines.append(f"- {step.id}: {step.label} ({step.lifecycle_stage})")
    example_steps = [
        step
        for step in pipeline.steps
        if step.lifecycle_stage not in {"planning", "full"}
    ] or list(pipeline.steps)
    lines.extend(["", "Example:", "", "```yaml", "todos:"])
    if example_steps:
        for index, step in enumerate(example_steps[:2], start=1):
            lines.extend(
                [
                    f"  - id: plan-todo-{index:04d}",
                    f'    text: "<todo for {step.label}>"',
                    f'    worker_step: "{step.id}"',
                ]
            )
    else:
        lines.append("  - id: plan-todo-0001")
        lines.append('    text: "<todo text>"')
    lines.extend(["```", ""])
    return lines
