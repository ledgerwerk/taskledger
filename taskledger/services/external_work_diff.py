from __future__ import annotations

import hashlib
import json
from pathlib import Path

from taskledger.domain.external_work import (
    ExternalWorkChange,
    ExternalWorkTargetBaseline,
)
from taskledger.errors import LaunchError
from taskledger.services.git_utils import run_git
from taskledger.services.workspace_snapshot import WorkspaceContentSnapshot
from taskledger.timeutils import utc_now_iso


def _name_status_changes(
    root: Path, baseline_commit: str | None
) -> dict[str, tuple[str, str | None]]:
    if baseline_commit is None:
        return {}
    result = run_git(
        root,
        "diff",
        "--name-status",
        "-z",
        "--find-renames",
        baseline_commit,
        "--",
        check=False,
    )
    if result.returncode != 0:
        raise LaunchError(
            f"Could not compare target against its baseline commit: "
            f"{result.stderr.strip()}."
        )
    tokens = [token for token in result.stdout.split("\0") if token]
    changes: dict[str, tuple[str, str | None]] = {}
    index = 0
    while index < len(tokens):
        status = tokens[index]
        index += 1
        if status.startswith(("R", "C")):
            if index + 1 >= len(tokens):
                break
            previous, path = tokens[index], tokens[index + 1]
            index += 2
            changes[path] = (status, previous)
        elif index < len(tokens):
            path = tokens[index]
            index += 1
            changes[path] = (status, None)
    return changes


def _safe_snapshot_path(path: str) -> bool:
    item = Path(path)
    return (
        bool(path) and not item.is_absolute() and ".." not in item.parts and path != "."
    )


def _line_stats(
    root: Path, path: str, baseline_commit: str | None
) -> tuple[int | None, int | None, bool]:
    if baseline_commit is not None:
        result = run_git(
            root,
            "diff",
            "--numstat",
            "--find-renames",
            baseline_commit,
            "--",
            path,
            check=False,
        )
        if result.returncode == 0 and result.stdout.strip():
            fields = result.stdout.splitlines()[0].split("\t", 2)
            if len(fields) >= 2:
                if fields[0] == "-" or fields[1] == "-":
                    return None, None, True
                try:
                    return int(fields[0]), int(fields[1]), False
                except ValueError:
                    return None, None, False
    target = root / Path(path)
    if not target.is_file():
        return None, None, False
    try:
        if target.stat().st_size > 1_000_000:
            return None, None, False
        content = target.read_bytes()
    except OSError:
        return None, None, False
    if b"\0" in content:
        return None, None, True
    return len(content.splitlines()), 0, False


def _git_status_for_entry(status: str) -> str:
    return {
        "untracked": "?",
        "added": "A",
        "deleted": "D",
        "renamed": "R",
        "typechange": "T",
        "modified": "M",
    }.get(status, "M")


def _observed_changes(
    target_root: Path,
    baseline: ExternalWorkTargetBaseline,
    current: WorkspaceContentSnapshot,
    run_id: str,
) -> tuple[ExternalWorkChange, ...]:
    before = WorkspaceContentSnapshot.from_dict(baseline.snapshot)
    base_entries = {entry.path: entry for entry in before.entries}
    current_entries = {entry.path: entry for entry in current.entries}
    path_status = _name_status_changes(target_root, before.git_commit)
    for entry in current.entries:
        if entry.status == "untracked":
            path_status.setdefault(entry.path, ("?", None))
    if before.dirty:
        for path, entry in current_entries.items():
            previous = base_entries.get(path)
            if previous is None:
                path_status.setdefault(
                    path, (_git_status_for_entry(entry.status), None)
                )
            elif previous != entry or before.git_commit != current.git_commit:
                path_status[path] = ("AMBIGUOUS", None)
        for path, previous in base_entries.items():
            if path not in current_entries and path in path_status:
                path_status[path] = ("AMBIGUOUS", path_status[path][1])
            elif (
                path in current_entries
                and previous == current_entries[path]
                and before.git_commit == current.git_commit
            ):
                path_status.pop(path, None)
    changes: list[ExternalWorkChange] = []
    for path, (status, renamed_from) in sorted(path_status.items()):
        if not _safe_snapshot_path(path):
            continue
        if status == "AMBIGUOUS":
            kind = "ambiguous"
            insertions = deletions = None
            binary = False
            summary = (
                "Changed path overlaps a dirty baseline; attribution "
                "and line counts are unknown."
            )
        else:
            status_code = status[:1]
            kind = {
                "A": "add",
                "?": "add",
                "D": "delete",
                "R": "rename",
                "C": "copy",
            }.get(status_code, "edit")
            insertions, deletions, binary = _line_stats(
                target_root, path, before.git_commit
            )
            summary = f"Git reconciliation observed status {status}."
        evidence_source = f"{run_id}\0{renamed_from or ''}\0{path}"
        evidence_id = (
            "scan-" + hashlib.sha256(evidence_source.encode()).hexdigest()[:20]
        )
        previous = base_entries.get(renamed_from or path)
        after = current_entries.get(path)
        changes.append(
            ExternalWorkChange(
                evidence_id=evidence_id,
                timestamp=utc_now_iso(),
                kind=kind,
                path=path,
                summary=summary,
                git_commit=current.git_commit,
                before_hash=previous.content_hash if previous is not None else None,
                after_hash=after.content_hash if after is not None else None,
                insertions=insertions,
                deletions=deletions,
                renamed_from=renamed_from,
                binary=binary,
            )
        )
    return tuple(changes)


def _snapshot_summary(snapshot: WorkspaceContentSnapshot) -> str:
    return json.dumps(
        {
            "format": "worktree-content:v1",
            "git_commit": snapshot.git_commit,
            "dirty": snapshot.dirty,
            "content_hash": snapshot.content_hash,
            "paths_hash": snapshot.paths_hash,
            "entry_count": snapshot.entry_count,
            "captured_at": snapshot.captured_at,
        },
        ensure_ascii=False,
        sort_keys=True,
    )
