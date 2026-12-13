"""Read and write canonical task bundles and their related records."""

from __future__ import annotations

import logging
import re
from dataclasses import replace
from pathlib import Path

from taskledger import timing as _timing
from taskledger.domain.models import (
    ActiveActorState,
    ActiveHarnessState,
    ActiveTaskState,
    CodeChangeRecord,
    CodeReviewRecord,
    DependencyRequirement,
    FileLink,
    ImplementationCheckRecord,
    IntroductionRecord,
    PlanRecord,
    QuestionRecord,
    ReleaseRecord,
    TaskHandoffRecord,
    TaskLock,
    TaskRecord,
    TaskRunRecord,
    TaskTodo,
)
from taskledger.domain.task import is_archived_task
from taskledger.errors import ActiveTaskNotFound, LaunchError, NoActiveTask
from taskledger.storage.bundle_reads import (
    TaskVisibility,
    _list_records,
    _load_question,
    _load_run,
    _load_task,
    list_code_reviews_from_paths,
    list_handoffs_from_paths,
    list_handoffs_with_errors_from_paths,
    list_introductions_from_paths,
    list_questions_from_paths,
    list_runs_from_paths,
    list_tasks_from_paths,
)
from taskledger.storage.frontmatter import read_markdown_front_matter
from taskledger.storage.layout import (
    require_mutable_taskledger_layout,
    require_taskledger_layout,
)
from taskledger.storage.lock_records import load_lock_records_from_paths
from taskledger.storage.locks import read_lock, remove_lock, update_lock, write_lock
from taskledger.storage.paths import TaskledgerStoragePaths
from taskledger.storage.physical_runs import (
    list_physical_runs_from_paths as _list_physical_runs_from_paths,
)
from taskledger.storage.task_paths import (
    change_markdown_path,
    check_markdown_path,
    code_review_markdown_path,
    handoff_markdown_path,
    plan_markdown_path,
    question_markdown_path,
    release_markdown_path,
    run_markdown_path,
    task_changes_dir,
    task_checks_dir,
    task_dir,
    task_handoffs_dir,
    task_lock_path,
    task_markdown_path,
    task_plans_dir,
)
from taskledger.storage.task_records import (
    _ensure_task_bundle,
    _load_record,
    _write_markdown_record,
)
from taskledger.storage.workspace_paths import resolve_taskledger_paths
from taskledger.storage.yaml_store import load_yaml_object, write_yaml_object


def list_tasks(workspace_root: Path) -> list[TaskRecord]:
    """List canonical tasks from a workspace.

    Effects:
    filesystem-read
    """
    return list_tasks_from_paths(resolve_taskledger_paths(workspace_root))


def list_tasks_by_visibility(
    workspace_root: Path,
    *,
    visibility: TaskVisibility = "visible",
) -> list[TaskRecord]:
    """List tasks filtered by their visibility state.

    Effects:
    filesystem-read
    """
    return list_tasks_by_visibility_from_paths(
        resolve_taskledger_paths(workspace_root), visibility=visibility
    )


def list_tasks_by_visibility_from_paths(
    paths: TaskledgerStoragePaths,
    *,
    visibility: TaskVisibility = "visible",
) -> list[TaskRecord]:
    """Filter task records already resolved from storage paths.

    Effects:
    filesystem-read
    """
    tasks = list_tasks_from_paths(paths)
    if visibility == "all":
        return tasks
    if visibility == "archived":
        return [task for task in tasks if is_archived_task(task)]
    return [task for task in tasks if not is_archived_task(task)]


def load_task_bundle_by_uuid(
    paths: TaskledgerStoragePaths, task_uuid: str
) -> TaskRecord:
    """Load one UUID bundle without resolving aliases or scanning other tasks.

    Effects:
    filesystem-read
    """
    from taskledger.ids import parse_uuid7

    try:
        canonical_uuid = str(parse_uuid7(task_uuid))
    except ValueError as exc:
        raise LaunchError(f"Invalid UUIDv7 task reference: {task_uuid!r}.") from exc
    if canonical_uuid != task_uuid:
        raise LaunchError(f"Non-canonical UUIDv7 task reference: {task_uuid!r}.")
    bundle_dir = paths.tasks_dir / canonical_uuid
    task_path = bundle_dir / "task.md"
    if bundle_dir.is_symlink() or task_path.is_symlink():
        raise LaunchError(f"Direct UUID task loading refuses symlink path: {task_path}")
    if not task_path.is_file():
        raise LaunchError(f"Task not found: {task_uuid}")
    return _load_task(task_path, task_uuid=canonical_uuid)


def load_task_bundle_details_by_uuid(
    paths: TaskledgerStoragePaths, task_uuid: str
) -> tuple[
    TaskRecord,
    list[PlanRecord],
    list[QuestionRecord],
    list[TaskRunRecord],
    list[CodeChangeRecord],
]:
    """Load one bundle and its display sidecars without identity resolution.

    Effects:
    filesystem-read
    """
    task = load_task_bundle_by_uuid(paths, task_uuid)
    bundle_dir = paths.tasks_dir / task_uuid
    todos = _list_records(
        bundle_dir / "todos",
        pattern="todo-*.md",
        loader=lambda path: _load_record(path, TaskTodo.from_dict),
        sort_key=lambda item: item.id,
    )
    links = _list_records(
        bundle_dir / "links",
        pattern="link-*.md",
        loader=lambda path: _load_record(path, FileLink.from_dict),
        sort_key=lambda item: item.id or "",
    )
    requirements = _list_records(
        bundle_dir / "requirements",
        pattern="req-*.md",
        loader=lambda path: _load_record(path, DependencyRequirement.from_dict),
        sort_key=lambda item: item.id or "",
    )
    task = replace(
        task,
        todos=tuple(todos),
        file_links=tuple(links),
        requirements=tuple(item.task_id for item in requirements),
    )
    plans = _list_records(
        bundle_dir / "plans",
        pattern="plan-*.md",
        loader=_load_plan,
        sort_key=lambda item: item.plan_version,
    )
    questions = _list_records(
        bundle_dir / "questions",
        pattern="q-*.md",
        loader=_load_question,
        sort_key=lambda item: item.id,
    )
    runs = _list_records(
        bundle_dir / "runs",
        pattern="*.md",
        loader=_load_run,
        sort_key=lambda item: item.run_id,
    )
    changes = _list_records(
        bundle_dir / "changes",
        pattern="change-*.md",
        loader=_load_change,
        sort_key=lambda item: item.change_id,
    )
    return task, plans, questions, runs, changes


def resolve_task(
    workspace_root: Path,
    ref: str,
    *,
    include_archived: bool = False,
) -> TaskRecord:
    """Resolve a task reference while honoring archived-task visibility.

    Effects:
    filesystem-read
    """
    normalized_ref = ref.strip().lower()
    normalized_id = (
        normalized_ref
        if len(normalized_ref) == 36 and normalized_ref.count("-") == 4
        else _normalize_resource_ref(workspace_root, normalized_ref, "task")
    )

    # Direct-path: if the normalized ref is a task ID, try reading just that file.
    if normalized_id.startswith("task-") or (
        len(normalized_ref) == 36 and normalized_ref.count("-") == 4
    ):
        paths = resolve_taskledger_paths(workspace_root)
        from taskledger.storage.task_identity import task_identity_for_ref

        try:
            identity = task_identity_for_ref(paths, normalized_id)
        except LaunchError:
            identity = None
        if identity is not None:
            path = identity.path / "task.md"
            if path.exists():
                task = _load_task(
                    path,
                    task_id=identity.task_id,
                    task_uuid=str(identity.task_uuid),
                )
                if include_archived or not is_archived_task(task):
                    return task
    # If this input looks like a global/file ref and parsing failed, surface that error.
    if _looks_like_global_ref(normalized_ref) and not normalized_id.startswith("task-"):
        raise LaunchError(f"Task not found: {ref}")

    # Fallback: full scan for slug lookup or archived ID miss.
    tasks = list_tasks(workspace_root)
    for task in tasks:
        if task.id == ref or task.id == normalized_id:
            return task
    visible_matches = [
        task
        for task in tasks
        if not is_archived_task(task) and task.slug == normalized_ref
    ]
    if len(visible_matches) == 1:
        return visible_matches[0]
    if len(visible_matches) > 1:
        raise LaunchError(f"Duplicate visible task slug: {ref}")
    if not include_archived:
        raise LaunchError(f"Task not found: {ref}")
    archived_matches = [
        task for task in tasks if is_archived_task(task) and task.slug == normalized_ref
    ]
    if len(archived_matches) == 1:
        return archived_matches[0]
    if len(archived_matches) > 1:
        ids = ", ".join(sorted(task.id for task in archived_matches))
        raise LaunchError(f"Archived task slug is ambiguous: {ref}. Use one of: {ids}")
    raise LaunchError(f"Task not found: {ref}")


def load_active_task_state(workspace_root: Path) -> ActiveTaskState | None:
    """Load the active task snapshot from a workspace.

    Effects:
    filesystem-read
    """
    return load_active_task_state_from_paths(resolve_taskledger_paths(workspace_root))


def load_active_task_state_from_paths(
    paths: TaskledgerStoragePaths,
) -> ActiveTaskState | None:
    """Load the active task snapshot from resolved storage paths.

    Effects:
    filesystem-read
    """
    if not paths.active_task_path.exists():
        return None
    payload = load_yaml_object(
        paths.active_task_path, "active task state", missing="empty"
    )
    state = ActiveTaskState.from_dict(payload)
    from taskledger.storage.task_identity import (
        AMBIGUOUS_LEGACY_TASK_REF,
        task_identity_for_stored_ref,
    )

    try:
        identity = task_identity_for_stored_ref(
            paths, task_id=state.task_id, task_uuid=state.task_uuid
        )
    except LaunchError as exc:
        if exc.code == AMBIGUOUS_LEGACY_TASK_REF:
            raise
        identity = None
    if identity is not None:
        state = replace(
            state, task_id=identity.task_id, task_uuid=str(identity.task_uuid)
        )
    if state.previous_task_uuid or state.previous_task_id:
        try:
            previous = task_identity_for_stored_ref(
                paths,
                task_id=state.previous_task_id or "",
                task_uuid=state.previous_task_uuid,
            )
        except LaunchError as exc:
            if exc.code == AMBIGUOUS_LEGACY_TASK_REF:
                raise
            previous = None
        if previous is not None:
            state = replace(
                state,
                previous_task_id=previous.task_id,
                previous_task_uuid=str(previous.task_uuid),
            )
    return state


def save_active_task_state(
    workspace_root: Path,
    state: ActiveTaskState,
) -> ActiveTaskState:
    """Persist the active task snapshot.

    Effects:
    filesystem-write
    """
    paths = require_mutable_taskledger_layout(workspace_root)
    from taskledger.storage.task_identity import identity_mutation_lock

    with identity_mutation_lock(paths):
        return _save_active_task_state_unlocked(workspace_root, state, paths)


def _save_active_task_state_unlocked(
    workspace_root: Path, state: ActiveTaskState, paths: TaskledgerStoragePaths
) -> ActiveTaskState:
    from taskledger.storage.task_identity import (
        AMBIGUOUS_LEGACY_TASK_REF,
        task_identity_for_stored_ref,
    )

    try:
        identity = task_identity_for_stored_ref(
            paths, task_id=state.task_id, task_uuid=state.task_uuid
        )
    except LaunchError as exc:
        if exc.code == AMBIGUOUS_LEGACY_TASK_REF:
            raise
    else:
        state = replace(
            state, task_id=identity.task_id, task_uuid=str(identity.task_uuid)
        )
    if state.previous_task_uuid or state.previous_task_id:
        try:
            previous = task_identity_for_stored_ref(
                paths,
                task_id=state.previous_task_id or "",
                task_uuid=state.previous_task_uuid,
            )
        except LaunchError as exc:
            from taskledger.storage.task_identity import AMBIGUOUS_LEGACY_TASK_REF

            if exc.code == AMBIGUOUS_LEGACY_TASK_REF:
                raise
            previous = None
        if previous is not None:
            state = replace(
                state,
                previous_task_id=previous.task_id,
                previous_task_uuid=str(previous.task_uuid),
            )
    write_yaml_object(paths.active_task_path, state.to_dict())
    return state


def clear_active_task_state(workspace_root: Path) -> ActiveTaskState | None:
    """Clear the active task snapshot and return its prior value.

    Effects:
    filesystem-read
    filesystem-write
    """
    paths = require_mutable_taskledger_layout(workspace_root)
    from taskledger.storage.task_identity import identity_mutation_lock

    with identity_mutation_lock(paths):
        state = load_active_task_state(workspace_root)
        if paths.active_task_path.exists():
            paths.active_task_path.unlink()
        return state


def load_actor_state(workspace_root: Path) -> ActiveActorState | None:
    """Load the active actor snapshot from a workspace.

    Effects:
    filesystem-read
    """
    paths = resolve_taskledger_paths(workspace_root)
    if not paths.actor_path.exists():
        return None
    payload = load_yaml_object(paths.actor_path, "actor state", missing="empty")
    return ActiveActorState.from_dict(payload)


def save_actor_state(
    workspace_root: Path,
    state: ActiveActorState,
) -> ActiveActorState:
    """Persist the active actor snapshot.

    Effects:
    filesystem-write
    """
    paths = require_mutable_taskledger_layout(workspace_root)
    write_yaml_object(paths.actor_path, state.to_dict())
    return state


def clear_actor_state(workspace_root: Path) -> ActiveActorState | None:
    """Clear the active actor snapshot and return its prior value.

    Effects:
    filesystem-read
    filesystem-write
    """
    paths = require_mutable_taskledger_layout(workspace_root)
    state = load_actor_state(workspace_root)
    if paths.actor_path.exists():
        paths.actor_path.unlink()
    return state


def load_harness_state(workspace_root: Path) -> ActiveHarnessState | None:
    """Load the active harness snapshot from a workspace.

    Effects:
    filesystem-read
    """
    paths = resolve_taskledger_paths(workspace_root)
    if not paths.harness_path.exists():
        return None
    payload = load_yaml_object(paths.harness_path, "harness state", missing="empty")
    return ActiveHarnessState.from_dict(payload)


def save_harness_state(
    workspace_root: Path,
    state: ActiveHarnessState,
) -> ActiveHarnessState:
    """Persist the active harness snapshot.

    Effects:
    filesystem-write
    """
    paths = require_mutable_taskledger_layout(workspace_root)
    write_yaml_object(paths.harness_path, state.to_dict())
    return state


def clear_harness_state(workspace_root: Path) -> ActiveHarnessState | None:
    """Clear the active harness snapshot and return its prior value.

    Effects:
    filesystem-read
    filesystem-write
    """
    paths = require_mutable_taskledger_layout(workspace_root)
    state = load_harness_state(workspace_root)
    if paths.harness_path.exists():
        paths.harness_path.unlink()
    return state


def resolve_active_task(workspace_root: Path) -> TaskRecord:
    """Resolve the active task or report that none is available.

    Effects:
    filesystem-read
    """
    state = load_active_task_state(workspace_root)
    if state is None:
        raise NoActiveTask()
    try:
        return resolve_task(workspace_root, state.task_uuid or state.task_id)
    except LaunchError as exc:
        raise ActiveTaskNotFound(
            f"Active task points to missing task: {state.task_id}",
            details={"task_id": state.task_id},
            task_id=state.task_id,
        ) from exc


def resolve_task_or_active(
    workspace_root: Path,
    ref: str | None = None,
    *,
    include_archived: bool = False,
) -> TaskRecord:
    """Resolve an explicit task reference or fall back to the active task.

    Effects:
    filesystem-read
    """
    if ref is not None and ref.strip():
        return resolve_task(
            workspace_root,
            ref,
            include_archived=include_archived,
        )
    return resolve_active_task(workspace_root)


def save_task(workspace_root: Path, task: TaskRecord) -> TaskRecord:
    """Persist a task record through the workspace storage boundary.

    Effects:
    filesystem-read
    filesystem-write
    """
    return save_task_from_paths(require_mutable_taskledger_layout(workspace_root), task)


def save_task_from_paths(paths: TaskledgerStoragePaths, task: TaskRecord) -> TaskRecord:
    """Persist a task record using resolved storage paths.

    Effects:
    filesystem-read
    filesystem-write
    """
    if task.task_uuid is None:
        from taskledger.storage.task_identity import (
            allocate_task_identity,
            task_identity_for_ref,
        )

        try:
            identity = task_identity_for_ref(paths, task.id)
        except LaunchError:
            allocation = allocate_task_identity(paths)
            task = replace(
                task,
                id=allocation.task_id,
                task_uuid=str(allocation.task_uuid),
            )
        else:
            task = replace(
                task,
                id=identity.task_id,
                task_uuid=str(identity.task_uuid),
            )
    from taskledger.storage.task_identity import (
        invalidate_task_identity_inventory,
        task_path_for_uuid,
    )

    bundle_dir = (
        task_path_for_uuid(paths, task.task_uuid)
        if task.task_uuid is not None
        else task_dir(paths, task.id)
    )
    _ensure_task_bundle(paths, task.id, bundle_dir=bundle_dir)
    path = bundle_dir / "task.md"
    metadata = task.to_dict()
    metadata.pop("todos", None)
    metadata.pop("file_links", None)
    metadata.pop("requirements", None)
    _write_markdown_record(path, metadata, task.body)
    invalidate_task_identity_inventory()
    with _timing.stage("derived_index_update"):
        try:
            from taskledger.storage.task_index import update_task_index_entry

            update_task_index_entry(paths, task)
        except Exception:
            logging.getLogger(__name__).debug(
                "Failed to update task index for %s", task.id, exc_info=True
            )
    return task


def list_introductions(workspace_root: Path) -> list[IntroductionRecord]:
    """List task introductions from a workspace.

    Effects:
    filesystem-read
    """
    return list_introductions_from_paths(resolve_taskledger_paths(workspace_root))


def _normalize_release(
    paths: TaskledgerStoragePaths, release: ReleaseRecord
) -> ReleaseRecord:
    from taskledger.storage.task_identity import (
        AMBIGUOUS_LEGACY_TASK_REF,
        task_identity_for_stored_ref,
    )

    try:
        identity = task_identity_for_stored_ref(
            paths,
            task_id=release.boundary_task_id,
            task_uuid=release.boundary_task_uuid,
        )
    except LaunchError as exc:
        if exc.code == AMBIGUOUS_LEGACY_TASK_REF:
            raise
        return release
    return replace(
        release,
        boundary_task_id=identity.task_id,
        boundary_task_uuid=str(identity.task_uuid),
    )


def list_releases(workspace_root: Path) -> list[ReleaseRecord]:
    """List release records from a workspace.

    Effects:
    filesystem-read
    """
    return list_releases_from_paths(resolve_taskledger_paths(workspace_root))


def list_releases_from_paths(paths: TaskledgerStoragePaths) -> list[ReleaseRecord]:
    """List release records from resolved storage paths.

    Effects:
    filesystem-read
    """
    return sorted(
        [
            _normalize_release(paths, _load_release(path))
            for path in paths.releases_dir.glob("*.md")
        ],
        key=lambda item: (task_numeric_sort_key(item.boundary_task_id), item.version),
    )


def resolve_release(workspace_root: Path, version: str) -> ReleaseRecord:
    """Resolve a release by version.

    Effects:
    filesystem-read
    """
    paths = resolve_taskledger_paths(workspace_root)
    path = release_markdown_path(paths, version)
    if not path.exists():
        raise LaunchError(f"Release not found: {version}")
    return _normalize_release(paths, _load_release(path))


def save_release(workspace_root: Path, release: ReleaseRecord) -> ReleaseRecord:
    """Persist a release record.

    Effects:
    filesystem-read
    filesystem-write
    """
    paths = require_taskledger_layout(workspace_root)
    release = _normalize_release(paths, release)
    path = release_markdown_path(paths, release.version)
    if path.exists():
        raise LaunchError(f"Release version already exists: {release.version}")
    _write_markdown_record(path, release.to_dict(), release.note or "")
    return release


def resolve_introduction(workspace_root: Path, ref: str) -> IntroductionRecord:
    """Resolve an introduction by its canonical reference.

    Effects:
    filesystem-read
    """
    return resolve_introduction_from_paths(
        resolve_taskledger_paths(workspace_root), ref
    )


def resolve_introduction_from_paths(
    paths: TaskledgerStoragePaths, ref: str
) -> IntroductionRecord:
    """Resolve an introduction using resolved storage paths.

    Effects:
    filesystem-read
    """
    normalized_ref = ref.strip().lower()
    for intro in list_introductions_from_paths(paths):
        if intro.id == ref or intro.slug == normalized_ref:
            return intro
    raise LaunchError(f"Introduction not found: {ref}")


def save_introduction(
    workspace_root: Path, introduction: IntroductionRecord
) -> IntroductionRecord:
    """Persist an introduction record.

    Effects:
    filesystem-read
    filesystem-write
    """
    return save_introduction_from_paths(
        require_mutable_taskledger_layout(workspace_root), introduction
    )


def save_introduction_from_paths(
    paths: TaskledgerStoragePaths, introduction: IntroductionRecord
) -> IntroductionRecord:
    """Persist an introduction using resolved storage paths.

    Effects:
    filesystem-read
    filesystem-write
    """
    path = paths.introductions_dir / f"{introduction.id}.md"
    _write_markdown_record(path, introduction.to_dict(), introduction.body)
    from taskledger.storage.indexes import (
        mark_index_dirty,
        update_introduction_index_entry,
    )

    try:
        update_introduction_index_entry(paths, introduction)
    except Exception:
        mark_index_dirty(paths, "introductions")
        logging.getLogger(__name__).debug(
            "Failed to update introduction index for %s",
            introduction.id,
            exc_info=True,
        )
    return introduction


def list_plans(workspace_root: Path, task_id: str) -> list[PlanRecord]:
    """List plan versions for a task.

    Effects:
    filesystem-read
    """
    paths = resolve_taskledger_paths(workspace_root)
    return list_plans_from_paths(paths, task_id)


def list_plans_from_paths(
    paths: TaskledgerStoragePaths, task_id: str
) -> list[PlanRecord]:
    """List plan versions using resolved storage paths.

    Effects:
    filesystem-read
    """
    directory = task_plans_dir(paths, task_id)
    return _list_records(
        directory,
        pattern="plan-v*.md",
        loader=_load_plan,
        sort_key=lambda item: item.plan_version,
    )


def save_plan(workspace_root: Path, plan: PlanRecord) -> PlanRecord:
    """Persist a plan version.

    Effects:
    filesystem-read
    filesystem-write
    """
    paths = require_taskledger_layout(workspace_root)
    path = plan_markdown_path(paths, plan.task_id, plan.plan_version)
    if path.exists():
        raise LaunchError(
            f"Plan version already exists: {plan.task_id} v{plan.plan_version}"
        )
    _write_markdown_record(path, plan.to_dict(), plan.body)
    return plan


def overwrite_plan(workspace_root: Path, plan: PlanRecord) -> PlanRecord:
    """Replace a stored plan version and update its derived records.

    Effects:
    filesystem-read
    filesystem-write
    """
    paths = require_taskledger_layout(workspace_root)
    path = plan_markdown_path(paths, plan.task_id, plan.plan_version)
    _write_markdown_record(path, plan.to_dict(), plan.body)
    return plan


def resolve_plan(
    workspace_root: Path,
    task_id: str,
    *,
    version: int | None = None,
) -> PlanRecord:
    """Resolve one plan version from a task's records.

    Effects:
    filesystem-read
    """
    plans = list_plans(workspace_root, task_id)
    if not plans:
        raise LaunchError(f"No plans found for task {task_id}")
    if version is None:
        return plans[-1]
    for plan in plans:
        if plan.plan_version == version:
            return plan
    raise LaunchError(f"Plan version not found for task {task_id}: {version}")


def list_questions(workspace_root: Path, task_id: str) -> list[QuestionRecord]:
    """List questions for a task.

    Effects:
    filesystem-read
    """
    paths = resolve_taskledger_paths(workspace_root)
    return list_questions_from_paths(paths, task_id)


def resolve_question(
    workspace_root: Path, task_id: str, question_id: str
) -> QuestionRecord:
    """Resolve one question by its canonical identifier.

    Effects:
    filesystem-read
    """
    normalized_id = _normalize_resource_ref(workspace_root, question_id, "q")
    for question in list_questions(workspace_root, task_id):
        if question.id == question_id or question.id == normalized_id:
            return question
    raise LaunchError(f"Question not found: {question_id}")


def save_question(workspace_root: Path, question: QuestionRecord) -> QuestionRecord:
    """Persist a question record.

    Effects:
    filesystem-read
    filesystem-write
    """
    paths = require_taskledger_layout(workspace_root)
    path = question_markdown_path(paths, question.task_id, question.id)
    _write_markdown_record(path, question.to_dict(), _render_question_body(question))
    # Write-through sidecar index.
    try:
        from taskledger.storage.sidecar_index import update_sidecar_summary

        questions = list_questions_from_paths(paths, question.task_id)
        update_sidecar_summary(paths, question.task_id, questions=questions)
    except Exception:
        from taskledger.storage.indexes import mark_index_dirty

        mark_index_dirty(paths, "sidecar_index", task_id=question.task_id)
        logging.getLogger(__name__).debug(
            "Failed to update sidecar index for %s",
            question.task_id,
            exc_info=True,
        )
    return question


def list_runs(workspace_root: Path, task_id: str) -> list[TaskRunRecord]:
    """List runs for a task.

    Effects:
    filesystem-read
    """
    paths = resolve_taskledger_paths(workspace_root)
    return list_runs_from_paths(paths, task_id)


def list_physical_runs_from_paths(
    paths: TaskledgerStoragePaths, task_directory: Path
) -> list[TaskRunRecord]:
    """Read runs from one physical task bundle without resolving its identity.

    Effects:
    filesystem-read
    """
    return _list_physical_runs_from_paths(paths, task_directory)


def resolve_run(workspace_root: Path, task_id: str, run_id: str) -> TaskRunRecord:
    """Resolve a run by task and run identifiers.

    Effects:
    filesystem-read
    """
    normalized_id = _normalize_resource_ref(workspace_root, run_id, "run")
    for run in list_runs(workspace_root, task_id):
        if run.run_id == run_id or run.run_id == normalized_id:
            return run
    raise LaunchError(f"Run not found: {run_id}")


def save_run(workspace_root: Path, run: TaskRunRecord) -> TaskRunRecord:
    """Persist a task run record.

    Effects:
    filesystem-read
    filesystem-write
    """
    paths = require_taskledger_layout(workspace_root)
    path = run_markdown_path(paths, run.task_id, run.run_id)
    _write_markdown_record(path, run.to_dict(), _render_run_body(run))
    # Write-through sidecar index.
    try:
        from taskledger.storage.sidecar_index import update_sidecar_summary

        runs = list_runs_from_paths(paths, run.task_id)
        update_sidecar_summary(paths, run.task_id, runs=runs)
    except Exception:
        from taskledger.storage.indexes import mark_index_dirty

        mark_index_dirty(paths, "sidecar_index", task_id=run.task_id)
        logging.getLogger(__name__).debug(
            "Failed to update sidecar index for %s",
            run.task_id,
            exc_info=True,
        )
    return run


def list_changes(workspace_root: Path, task_id: str) -> list[CodeChangeRecord]:
    """List implementation changes for a task.

    Effects:
    filesystem-read
    """
    paths = resolve_taskledger_paths(workspace_root)
    return list_changes_from_paths(paths, task_id)


def list_changes_from_paths(
    paths: TaskledgerStoragePaths, task_id: str
) -> list[CodeChangeRecord]:
    """List change records using resolved storage paths.

    Effects:
    filesystem-read
    """
    directory = task_changes_dir(paths, task_id)
    return _list_records(
        directory,
        pattern="change-*.md",
        loader=_load_change,
        sort_key=lambda item: item.change_id,
    )


def save_change(workspace_root: Path, change: CodeChangeRecord) -> CodeChangeRecord:
    """Persist one implementation change record.

    Effects:
    filesystem-read
    filesystem-write
    """
    paths = require_taskledger_layout(workspace_root)
    path = change_markdown_path(paths, change.task_id, change.change_id)
    _write_markdown_record(path, change.to_dict(), change.summary)
    return change


def list_checks(workspace_root: Path, task_id: str) -> list[ImplementationCheckRecord]:
    """List implementation checks for a task.

    Effects:
    filesystem-read
    """
    return list_checks_from_paths(resolve_taskledger_paths(workspace_root), task_id)


def list_checks_from_paths(
    paths: TaskledgerStoragePaths, task_id: str
) -> list[ImplementationCheckRecord]:
    """List check records using resolved storage paths.

    Effects:
    filesystem-read
    """
    directory = task_checks_dir(paths, task_id)
    return sorted(
        [_load_check(path) for path in directory.glob("check-*.md")],
        key=lambda check: check.check_id,
    )


def save_check(
    workspace_root: Path,
    check: ImplementationCheckRecord,
) -> ImplementationCheckRecord:
    """Persist an implementation check record.

    Effects:
    filesystem-read
    filesystem-write
    """
    paths = require_taskledger_layout(workspace_root)
    path = check_markdown_path(paths, check.task_id, check.check_id)
    _write_markdown_record(path, check.to_dict(), "")
    return check


def resolve_check(
    workspace_root: Path, task_id: str, check_id: str
) -> ImplementationCheckRecord:
    """Resolve a check record by its canonical reference.

    Effects:
    filesystem-read
    """
    normalized_id = _normalize_resource_ref(workspace_root, check_id, "check")
    for check in list_checks(workspace_root, task_id):
        if check.check_id == check_id or check.check_id == normalized_id:
            return check
    raise LaunchError(f"Check not found: {check_id}")


def list_code_reviews(workspace_root: Path, task_id: str) -> list[CodeReviewRecord]:
    """List code reviews for a task.

    Effects:
    filesystem-read
    """
    return list_code_reviews_from_paths(
        resolve_taskledger_paths(workspace_root), task_id
    )


def save_code_review(
    workspace_root: Path,
    review: CodeReviewRecord,
) -> CodeReviewRecord:
    """Persist a code review record.

    Effects:
    filesystem-read
    filesystem-write
    """
    paths = require_taskledger_layout(workspace_root)
    path = code_review_markdown_path(paths, review.task_id, review.review_id)
    _write_markdown_record(path, review.to_dict(), review.body)
    # Write-through sidecar index.
    try:
        from taskledger.storage.sidecar_index import update_sidecar_summary

        reviews = list_code_reviews_from_paths(paths, review.task_id)
        latest_impl_run = _task_latest_impl_run_from_paths(paths, review.task_id)
        update_sidecar_summary(
            paths,
            review.task_id,
            reviews=reviews,
            latest_implementation_run=latest_impl_run,
        )
    except Exception:
        from taskledger.storage.indexes import mark_index_dirty

        mark_index_dirty(paths, "sidecar_index", task_id=review.task_id)
        logging.getLogger(__name__).debug(
            "Failed to update sidecar index for %s",
            review.task_id,
            exc_info=True,
        )
    return review


def resolve_code_review(
    workspace_root: Path,
    task_id: str,
    review_ref: str,
) -> CodeReviewRecord:
    """Resolve a code review by its canonical reference.

    Effects:
    filesystem-read
    """
    normalized_id = _normalize_resource_ref(workspace_root, review_ref, "review")
    for review in list_code_reviews(workspace_root, task_id):
        if review.review_id == review_ref or review.review_id == normalized_id:
            return review
    raise LaunchError(f"Code review not found: {review_ref}")


def load_lock_records(workspace_root: Path) -> list[TaskLock]:
    """Load all readable lock files without filtering expired records.

    Effects:
    filesystem-read
    """
    paths = resolve_taskledger_paths(workspace_root)
    return load_lock_records_from_paths(paths)


def load_active_locks(workspace_root: Path) -> list[TaskLock]:
    """Load non-expired locks through the compatibility wrapper.

    Effects:
    filesystem-read
    system-time
    """
    from taskledger.storage.locks import lock_is_expired

    return [
        lock for lock in load_lock_records(workspace_root) if not lock_is_expired(lock)
    ]


def _load_release(path: Path) -> ReleaseRecord:
    return _load_record(path, ReleaseRecord.from_dict)


def _load_plan(path: Path) -> PlanRecord:
    return _load_record(path, PlanRecord.from_dict)


def _load_change(path: Path) -> CodeChangeRecord:
    return _load_record(path, CodeChangeRecord.from_dict)


def _load_check(path: Path) -> ImplementationCheckRecord:
    return _load_record(path, ImplementationCheckRecord.from_dict)


def _task_latest_impl_run(workspace_root: Path, task_id: str) -> str | None:
    """Get latest_implementation_run from a task record."""
    return _task_latest_impl_run_from_paths(
        resolve_taskledger_paths(workspace_root), task_id
    )


def _task_latest_impl_run_from_paths(
    paths: TaskledgerStoragePaths, task_id: str
) -> str | None:
    try:
        task = _load_task(task_markdown_path(paths, task_id), paths=paths)
        return task.latest_implementation_run
    except Exception:  # noqa: BLE001
        return None


def _normalize_numeric_ref(ref: str, prefix: str) -> str:
    from taskledger.ids import normalize_numeric_ref

    return normalize_numeric_ref(ref, prefix)


def task_numeric_sort_key(task_id: str) -> tuple[int, str]:
    """Return a deterministic sort key for a numeric task identifier.

    Effects:
    pure
    """
    from taskledger.ids import numeric_id_sort_key

    return numeric_id_sort_key(task_id, prefix="task")


def _looks_like_global_ref(value: str) -> bool:
    if ":" in value:
        return True
    if value.upper().startswith("TL-"):
        return True
    return (
        re.fullmatch(r"[a-zA-Z][a-zA-Z0-9]{0,2}[-_][a-zA-Z]+[-_]\d+", value) is not None
    )


def _normalize_resource_ref(workspace_root: Path, ref: str, kind: str) -> str:
    from taskledger.refs import local_id_from_ref

    normalized = ref.strip().lower()
    try:
        return local_id_from_ref(workspace_root, normalized, kind=kind)
    except LaunchError:
        if _looks_like_global_ref(normalized):
            raise
        return _normalize_numeric_ref(normalized, kind)


def _render_question_body(question: QuestionRecord) -> str:
    lines = ["## Question", "", question.question.strip()]
    lines.extend(["", "## Answer", "", (question.answer or "").strip()])
    return "\n".join(lines).rstrip() + "\n"


def _render_run_body(run: TaskRunRecord) -> str:
    lines: list[str] = ["## Summary", "", (run.summary or "").strip()]
    if run.run_type == "validation":
        lines.extend(["", "## Checks", ""])
        for check in run.checks:
            mark = "x" if check.status == "pass" else " "
            lines.append(f"- [{mark}] {check.name}")
        lines.extend(["", "## Evidence", ""])
        for entry in run.evidence:
            lines.append(f"- {entry}")
        lines.extend(["", "## Recommendation", "", (run.recommendation or "").strip()])
    return "\n".join(lines).rstrip() + "\n"


def list_handoffs(workspace_root: Path, task_id: str) -> list[TaskHandoffRecord]:
    """List handoffs for a task.

    Effects:
    filesystem-read
    """
    handoffs, errors = list_handoffs_with_errors(workspace_root, task_id)
    if errors:
        raise LaunchError(errors[0])
    return handoffs


def list_handoffs_with_errors(
    workspace_root: Path,
    task_id: str,
) -> tuple[list[TaskHandoffRecord], list[str]]:
    """List readable handoffs and report malformed record errors.

    Effects:
    filesystem-read
    """
    return list_handoffs_with_errors_from_paths(
        resolve_taskledger_paths(workspace_root), task_id
    )


def resolve_handoff(
    workspace_root: Path, task_id: str, handoff_ref: str
) -> TaskHandoffRecord:
    """Resolve a handoff by its canonical identifier.

    Effects:
    filesystem-read
    """
    paths = resolve_taskledger_paths(workspace_root)
    normalized_id = _normalize_resource_ref(workspace_root, handoff_ref, "handoff")
    path = handoff_markdown_path(paths, task_id, normalized_id)
    if not path.exists():
        raise LaunchError(f"Handoff not found: {handoff_ref}")
    metadata, body = read_markdown_front_matter(path)
    metadata = dict(metadata)
    metadata["context_body"] = body or str(metadata.get("context_body") or "")
    return TaskHandoffRecord.from_dict(metadata)


def save_handoff(workspace_root: Path, handoff: TaskHandoffRecord) -> Path:
    """Persist a task handoff record.

    Effects:
    filesystem-read
    filesystem-write
    """
    paths = resolve_taskledger_paths(workspace_root)
    handoffs_dir = task_handoffs_dir(paths, handoff.task_id)
    handoffs_dir.mkdir(parents=True, exist_ok=True)
    path = handoff_markdown_path(paths, handoff.task_id, handoff.handoff_id)
    metadata = handoff.to_dict()
    metadata.pop("context_body", None)
    content = handoff.context_body or ""
    _write_markdown_record(path, metadata, content)
    # Write-through sidecar index.
    try:
        from taskledger.storage.sidecar_index import update_sidecar_summary

        handoffs = list_handoffs_from_paths(paths, handoff.task_id)
        update_sidecar_summary(paths, handoff.task_id, handoffs=handoffs)
    except Exception:
        from taskledger.storage.indexes import mark_index_dirty

        mark_index_dirty(paths, "sidecar_index", task_id=handoff.task_id)
        logging.getLogger(__name__).debug(
            "Failed to update sidecar index for %s",
            handoff.task_id,
            exc_info=True,
        )
    return path


def resolve_lock(workspace_root: Path, task_id: str) -> TaskLock | None:
    """Resolve a lock by task ID.

    Effects:
    filesystem-read
    """
    paths = resolve_taskledger_paths(workspace_root)
    lock_path = task_lock_path(paths, task_id)
    lock = read_lock(lock_path)
    if lock is None:
        return None
    try:
        from taskledger.storage.task_identity import (
            AMBIGUOUS_LEGACY_TASK_REF,
            task_identity_for_stored_ref,
        )

        identity = task_identity_for_stored_ref(
            paths, task_id=lock.task_id, task_uuid=lock.task_uuid
        )
    except LaunchError as exc:
        if exc.code == AMBIGUOUS_LEGACY_TASK_REF:
            raise
        return lock
    return replace(lock, task_id=identity.task_id, task_uuid=str(identity.task_uuid))


def save_lock(workspace_root: Path, task_id: str, lock: TaskLock) -> Path:
    """Save a lock record and update its derived index entries.

    Effects:
    filesystem-read
    filesystem-write
    """
    return save_lock_from_paths(resolve_taskledger_paths(workspace_root), task_id, lock)


def save_lock_from_paths(
    paths: TaskledgerStoragePaths,
    task_id: str,
    lock: TaskLock,
    *,
    create_only: bool = False,
) -> Path:
    """Persist a lock using resolved storage paths.

    Effects:
    filesystem-read
    filesystem-write
    """
    try:
        from taskledger.storage.task_identity import task_identity_for_ref

        identity = task_identity_for_ref(paths, lock.task_uuid or task_id)
    except LaunchError:
        pass
    else:
        task_id = identity.task_id
        lock = replace(
            lock, task_id=identity.task_id, task_uuid=str(identity.task_uuid)
        )
    lock_path = task_lock_path(paths, task_id)
    if create_only:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        write_lock(lock_path, lock)
    elif lock_path.exists():
        update_lock(lock_path, lock)
    else:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        write_lock(lock_path, lock)

    from taskledger.storage.indexes import (
        mark_index_dirty,
        update_active_lock_index_entry,
    )
    from taskledger.storage.sidecar_index import update_sidecar_summary

    try:
        update_active_lock_index_entry(paths, lock)
    except Exception:
        mark_index_dirty(paths, "active_locks", task_id=task_id)
        logging.getLogger(__name__).debug(
            "Failed to update active-lock index for %s", task_id, exc_info=True
        )
    try:
        update_sidecar_summary(paths, task_id, lock=lock)
    except Exception:
        mark_index_dirty(paths, "sidecar_index", task_id=task_id)
        logging.getLogger(__name__).debug(
            "Failed to update sidecar index for %s", task_id, exc_info=True
        )
    return lock_path


def remove_lock_from_paths(paths: TaskledgerStoragePaths, task_id: str) -> None:
    """Remove a task lock and update its derived index entry.

    Effects:
    filesystem-read
    filesystem-write
    """
    lock_path = task_lock_path(paths, task_id)
    remove_lock(lock_path)

    from taskledger.storage.indexes import (
        mark_index_dirty,
        remove_active_lock_index_entry,
    )
    from taskledger.storage.sidecar_index import update_sidecar_summary

    try:
        remove_active_lock_index_entry(paths, task_id)
    except Exception:
        mark_index_dirty(paths, "active_locks", task_id=task_id)
        logging.getLogger(__name__).debug(
            "Failed to update active-lock index for %s", task_id, exc_info=True
        )
    try:
        update_sidecar_summary(paths, task_id, lock=None)
    except Exception:
        mark_index_dirty(paths, "sidecar_index", task_id=task_id)
        logging.getLogger(__name__).debug(
            "Failed to update sidecar index for %s", task_id, exc_info=True
        )
