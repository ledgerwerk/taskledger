from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from taskledger.api.task_runs import start_implementation
from taskledger.services.external_work_discovery import discover_external_projects
from taskledger.services.task_views import list_task_summaries
from taskledger.storage.external_work import find_external_work_run, list_external_work
from taskledger.storage.init import init_canonical_project_state
from taskledger.storage.task_repository import list_plans
from tests.support.builders import create_approved_task, init_workspace


def _git_project(path: Path) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", path.as_posix()], check=True)
    init_canonical_project_state(path, project_name=path.name, data_storage="project")
    init_workspace(path)
    return path


def _cli_json(root: Path, *args: str) -> dict[str, object]:
    repository_root = Path(__file__).resolve().parents[2]
    environment = os.environ.copy()
    python_path = environment.get("PYTHONPATH")
    environment["PYTHONPATH"] = os.pathsep.join(
        item for item in (repository_root.as_posix(), python_path) if item
    )
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "taskledger",
            "--root",
            root.as_posix(),
            "--json",
            *args,
        ],
        cwd=repository_root,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    envelope = json.loads(completed.stdout)
    assert envelope["ok"] is True
    return envelope["result"]


def test_a_b_c_d_workflow_uses_target_local_records_and_offline_history(
    tmp_path: Path,
) -> None:
    origin = _git_project(tmp_path / "A")
    target_b = _git_project(tmp_path / "B")
    target_c = _git_project(tmp_path / "C")
    target_d = _git_project(tmp_path / "D")

    task_id = create_approved_task(
        origin, title="Coordinate external work", slug="external-work"
    )
    start_implementation(origin, task_id)
    discovery = discover_external_projects(origin)
    assert {candidate.root for candidate in discovery.candidates} >= {
        target_b,
        target_c,
        target_d,
    }

    _cli_json(origin, "implement", "touch", "--path", "../B")
    _cli_json(origin, "implement", "touch", "--path", "../C")
    for target, filename in (
        (target_b, "src/b-change.py"),
        (target_c, "src/c-change.py"),
    ):
        changed_file = target / filename
        changed_file.parent.mkdir()
        changed_file.write_text("value = 1\n", encoding="utf-8")

    _cli_json(
        origin,
        "todo",
        "done",
        "todo-0001",
        "--task",
        task_id,
        "--evidence",
        "Created the explicitly touched target changes.",
    )
    _cli_json(
        origin,
        "implement",
        "finish",
        "--task",
        task_id,
        "--summary",
        "Completed the explicitly touched external work.",
    )

    _cli_json(origin, "validate", "start", "--task", task_id)
    for target, filename in (
        (target_b, "src/b-change.py"),
        (target_c, "src/c-change.py"),
    ):
        _cli_json(
            origin,
            "validate",
            "command",
            "--cwd",
            target.as_posix(),
            "--",
            sys.executable,
            "-c",
            f"from pathlib import Path; assert Path('{filename}').is_file()",
        )
    _cli_json(
        origin,
        "validate",
        "check",
        "--task",
        task_id,
        "--criterion",
        "ac-0001",
        "--status",
        "pass",
        "--evidence",
        "pytest confirms the origin and external-work contract.",
    )
    _cli_json(
        origin,
        "validate",
        "finish",
        "--task",
        task_id,
        "--result",
        "passed",
        "--summary",
        "The origin and external-work changes passed validation.",
    )
    assert len(list_task_summaries(origin)) == 1
    assert len(list_plans(origin, task_id)) == 1
    assert list_task_summaries(target_b) == []
    assert list_task_summaries(target_c) == []
    assert list_task_summaries(target_d) == []
    records_b = list_external_work(target_b)
    records_c = list_external_work(target_c)
    assert len(records_b) == len(records_c) == 1
    assert records_b[0].status == records_c[0].status == "completed"
    assert any(change.path == "src/b-change.py" for change in records_b[0].changes)
    assert any(change.path == "src/c-change.py" for change in records_c[0].changes)
    assert list_external_work(target_d) == []

    origin_offline = tmp_path / "A-offline"
    shutil.move(origin, origin_offline)
    history = _cli_json(target_b, "history")
    assert history["counts"]["tasks"] == 0
    assert history["counts"]["external_work"] == 1
    item = history["items"][0]
    assert item["title"] == "Coordinate external work"
    assert item["diff_stats"]["files_changed"] == 1
    assert len(item["evidence_refs"]["changes"]) == 1
    assert not origin.exists()
    assert origin_offline.exists()


def test_external_resolution_cli_lists_read_only_and_returns_machine_evidence(
    tmp_path: Path,
) -> None:
    origin = _git_project(tmp_path / "origin")
    target = _git_project(tmp_path / "target")
    subprocess.run(
        [
            "git",
            "-C",
            target.as_posix(),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "commit",
            "--allow-empty",
            "-m",
            "initial",
        ],
        check=True,
        capture_output=True,
    )
    task_id = create_approved_task(
        origin, title="Resolve one external target", slug="external-resolution"
    )
    run = start_implementation(origin, task_id)
    run_id = str(run["run_id"])
    manifest_before = find_external_work_run(origin, run_id)
    assert manifest_before is not None
    target_uuid = manifest_before.targets[0].target_project_uuid
    list_payload = _cli_json(origin, "implement", "external", "list")
    assert list_payload["targets"][0]["target_project_uuid"] == target_uuid
    assert find_external_work_run(origin, run_id) == manifest_before

    changed = target / "unrelated.py"
    changed.write_text("value = 1\n", encoding="utf-8")
    target_status = subprocess.check_output(
        ["git", "-C", target.as_posix(), "status", "--porcelain"], text=True
    )
    target_head = subprocess.check_output(
        ["git", "-C", target.as_posix(), "rev-parse", "HEAD"], text=True
    )
    target_registration = (target / ".ledger" / "ledger.toml").read_bytes()
    resolved = _cli_json(
        origin,
        "implement",
        "external",
        "resolve",
        "--task",
        task_id,
        "--target",
        target_uuid,
        "--disposition",
        "not-in-scope",
        "--reason",
        "This run did not perform work in the target.",
    )
    assert resolved["changed"] is True
    assert resolved["resolution"]["reason"] == (
        "This run did not perform work in the target."
    )
    listed = _cli_json(origin, "implement", "external", "list")
    assert listed["targets"][0]["finalization_state"] == "not-in-scope"
    assert (
        listed["targets"][0]["resolution"]["reason"] == resolved["resolution"]["reason"]
    )
    assert (
        subprocess.check_output(
            ["git", "-C", target.as_posix(), "rev-parse", "HEAD"], text=True
        )
        == target_head
    )
    assert (
        subprocess.check_output(
            ["git", "-C", target.as_posix(), "status", "--porcelain"], text=True
        )
        == target_status
    )
    assert (target / ".ledger" / "ledger.toml").read_bytes() == target_registration
    assert list_external_work(target) == []

    repository_root = Path(__file__).resolve().parents[2]
    environment = os.environ.copy()
    python_path = environment.get("PYTHONPATH")
    environment["PYTHONPATH"] = os.pathsep.join(
        item for item in (repository_root.as_posix(), python_path) if item
    )
    human = subprocess.run(
        [
            sys.executable,
            "-m",
            "taskledger",
            "--root",
            origin.as_posix(),
            "implement",
            "external",
            "list",
            "--task",
            task_id,
        ],
        cwd=repository_root,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert human.returncode == 0, human.stdout + human.stderr
    assert target_uuid in human.stdout
    assert "This run did not perform work in the target." in human.stdout

    invalid = subprocess.run(
        [
            sys.executable,
            "-m",
            "taskledger",
            "--root",
            origin.as_posix(),
            "--json",
            "implement",
            "external",
            "resolve",
            "--task",
            task_id,
            "--target",
            target_uuid,
            "--disposition",
            "acknowledged",
            "--reason",
            "Unsupported disposition must fail.",
        ],
        cwd=repository_root,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    error_payload = json.loads(invalid.stdout)
    assert invalid.returncode != 0
    assert error_payload["ok"] is False
    assert error_payload["error"]["code"] == "EXTERNAL_WORK_RESOLUTION_UNSAFE"


def test_external_resolution_cli_succeeds_despite_target_linked_worktrees(
    tmp_path: Path,
) -> None:
    origin = _git_project(tmp_path / "origin")
    target = _git_project(tmp_path / "target")
    subprocess.run(
        [
            "git",
            "-C",
            target.as_posix(),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "commit",
            "--allow-empty",
            "-m",
            "initial",
        ],
        check=True,
        capture_output=True,
    )
    task_id = create_approved_task(
        origin, title="Resolve external target", slug="external-resolution"
    )
    run = start_implementation(origin, task_id)
    run_id = str(run["run_id"])
    manifest = find_external_work_run(origin, run_id)
    assert manifest is not None
    target_uuid = manifest.targets[0].target_project_uuid

    (target / "unrelated.py").write_text("value = 1\n", encoding="utf-8")
    for branch, worktree_name in (
        ("docs-snapshot", "target-snapshot"),
        ("docs-snapshot-2", "target-snapshot-2"),
    ):
        subprocess.run(
            [
                "git",
                "-C",
                target.as_posix(),
                "worktree",
                "add",
                "-q",
                "-b",
                branch,
                (tmp_path / worktree_name).as_posix(),
            ],
            check=True,
            capture_output=True,
        )
    subprocess.run(
        [
            "git",
            "-C",
            target.as_posix(),
            "worktree",
            "add",
            "-q",
            "-b",
            "docs-stale",
            (tmp_path / "target-stale").as_posix(),
        ],
        check=True,
        capture_output=True,
    )
    shutil.rmtree(tmp_path / "target-stale")
    listing_before = subprocess.check_output(
        ["git", "-C", target.as_posix(), "worktree", "list", "--porcelain"], text=True
    )
    assert "prunable" in listing_before
    target_status = subprocess.check_output(
        ["git", "-C", target.as_posix(), "status", "--porcelain"], text=True
    )
    target_head = subprocess.check_output(
        ["git", "-C", target.as_posix(), "rev-parse", "HEAD"], text=True
    )
    target_registration = (target / ".ledger" / "ledger.toml").read_bytes()

    request = (
        "implement",
        "external",
        "resolve",
        "--task",
        task_id,
        "--target",
        target_uuid,
        "--disposition",
        "not-in-scope",
        "--reason",
        "Out-of-scope target work was not made as part of this run.",
    )
    resolved = _cli_json(origin, *request)
    assert resolved["changed"] is True
    assert resolved["finalization_state"] == "not-in-scope"
    repeat = _cli_json(origin, *request)
    assert repeat["changed"] is False

    listed = _cli_json(origin, "implement", "external", "list")
    assert listed["targets"][0]["finalization_state"] == "not-in-scope"
    assert listed["targets"][0]["resolution"]["reason"] == (
        "Out-of-scope target work was not made as part of this run."
    )

    _cli_json(
        origin,
        "todo",
        "done",
        "todo-0001",
        "--task",
        task_id,
        "--evidence",
        "Resolved the external target exclusion.",
    )
    _cli_json(
        origin,
        "implement",
        "finish",
        "--task",
        task_id,
        "--summary",
        "Finished with the reviewed not-in-scope decision.",
    )

    assert (
        subprocess.check_output(
            ["git", "-C", target.as_posix(), "status", "--porcelain"], text=True
        )
        == target_status
    )
    assert (
        subprocess.check_output(
            ["git", "-C", target.as_posix(), "rev-parse", "HEAD"], text=True
        )
        == target_head
    )
    assert (target / ".ledger" / "ledger.toml").read_bytes() == target_registration
    assert (
        subprocess.check_output(
            ["git", "-C", target.as_posix(), "worktree", "list", "--porcelain"],
            text=True,
        )
        == listing_before
    )
    assert list_external_work(target) == []
