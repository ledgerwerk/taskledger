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
from taskledger.storage.external_work import list_external_work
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
