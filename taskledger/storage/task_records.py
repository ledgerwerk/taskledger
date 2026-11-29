from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

from taskledger.storage.frontmatter import (
    read_markdown_front_matter,
    write_markdown_front_matter,
)
from taskledger.storage.paths import TaskledgerStoragePaths
from taskledger.storage.record_reader import (
    load_markdown_record as _load_markdown_record,
)
from taskledger.storage.task_paths import task_dir

T = TypeVar("T")


def _link_id_from_path(path: str) -> str:
    """Generate a deterministic link id from the path."""
    from taskledger.storage.common import content_hash as lc_content_hash

    digest = lc_content_hash(path)
    assert digest is not None
    return f"link-{digest[:8]}"


def _requirement_id_from_task(task_id: str) -> str:
    """Generate a deterministic requirement id from the required task id."""
    import re

    match = re.match(r"task-(\d+)", task_id)
    if match:
        return f"req-{match.group(1)}"
    return f"req-{task_id}"


def _load_record(path: Path, parser: Callable[[dict[str, object]], T]) -> T:
    return _load_markdown_record(
        path, parser, front_matter_reader=read_markdown_front_matter
    )


def _write_markdown_record(path: Path, metadata: dict[str, object], body: str) -> None:
    metadata = dict(metadata)
    metadata.pop("body", None)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_markdown_front_matter(path, metadata, body.rstrip() + "\n")


def _ensure_task_bundle(
    paths: TaskledgerStoragePaths, task_id: str, *, bundle_dir: Path | None = None
) -> None:
    root = bundle_dir if bundle_dir is not None else task_dir(paths, task_id)
    for directory in (
        root,
        root / "plans",
        root / "questions",
        root / "todos",
        root / "links",
        root / "requirements",
        root / "runs",
        root / "changes",
        root / "checks",
        root / "reviews",
        root / "artifacts",
        root / "audit",
        root / "handoffs",
    ):
        directory.mkdir(parents=True, exist_ok=True)
