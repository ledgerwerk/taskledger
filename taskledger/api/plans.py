from pathlib import Path

from taskledger.services.change_tracking import run_planning_command
from taskledger.services.plan_input import (
    check_plan_input,
    plan_input_schema_text,
)
from taskledger.services.plan_lint import lint_plan
from taskledger.services.plan_materialization import (
    materialize_plan_todos,
    regenerate_plan_from_answers,
)
from taskledger.services.plan_review import (
    PlanReviewOptions,
    build_plan_review_payload,
    diff_plan,
    list_plan_versions,
    render_plan_review,
    show_plan,
)
from taskledger.services.plan_template import plan_template
from taskledger.services.planning_flow import (
    amend_plan,
    approve_plan,
    export_plan,
    propose_plan,
    reject_plan,
    revise_plan,
    start_planning,
    upsert_plan,
)

__all__ = [
    "PlanReviewOptions",
    "amend_plan",
    "approve_plan",
    "build_plan_review_payload",
    "check_plan_input",
    "diff_plan",
    "export_plan",
    "lint_plan",
    "list_plan_versions",
    "materialize_plan_todos",
    "plan_guidance",
    "plan_input_schema_text",
    "plan_template",
    "propose_plan",
    "regenerate_plan_from_answers",
    "reject_plan",
    "render_plan_review",
    "revise_plan",
    "run_planning_command",
    "show_plan",
    "start_planning",
    "upsert_plan",
]


from taskledger.services.workflow_guidance import (
    planning_guidance_payload as _planning_guidance_payload,
)


def plan_guidance(
    workspace_root: Path,
    task_ref: str,
) -> dict[str, object]:
    """Return current planning guidance for a task.

    Effects:
    filesystem-read
    """
    return _planning_guidance_payload(workspace_root, task_ref)
