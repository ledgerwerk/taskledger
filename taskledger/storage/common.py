from __future__ import annotations

from pathlib import Path

from ledgercore.errors import JsonStoreError
from ledgercore.io import (
    content_hash as _content_hash,
)
from ledgercore.io import (
    merge_text as _merge_text,
)
from ledgercore.io import (
    read_text as _read_text,
)
from ledgercore.io import (
    write_text as _write_text,
)
from ledgercore.jsonio import (
    load_json_array as _load_json_array,
)
from ledgercore.jsonio import (
    load_json_object as _load_json_object,
)
from ledgercore.jsonio import (
    write_json as _write_json,
)

from taskledger.errors import LaunchError
from taskledger.storage.paths import ProjectPaths


def load_json_array(path: Path, label: str) -> list[dict[str, object]]:
    """Load a JSON array from disk, retaining mapping entries only.

    Effects:
    filesystem-read
    """
    try:
        data = _load_json_array(path, label=label, missing="empty", empty="empty")
    except JsonStoreError as exc:
        message = str(exc)
        if "must contain a JSON array" in message:
            message = "expected a JSON array."
        raise LaunchError(f"Invalid {label} {path}: {message}") from exc
    return [item for item in data if isinstance(item, dict)]


def load_json_object(path: Path, label: str) -> dict[str, object]:
    """Load one JSON object from disk.

    Effects:
    filesystem-read

    post[]: isinstance(__return__, dict)
    """
    try:
        return _load_json_object(path, label=label, missing="error", empty="empty")
    except JsonStoreError as exc:
        message = str(exc)
        if "must contain a JSON object" in message:
            message = "expected a JSON object."
        raise LaunchError(f"Invalid {label} {path}: {message}") from exc


def write_json(path: Path, payload: object) -> None:
    """Atomically write JSON data to disk.

    Effects:
    filesystem-write
    """
    try:
        _write_json(path, payload, atomic=True)
    except JsonStoreError as exc:
        raise LaunchError(f"Failed to write {path}: {exc}") from exc


def write_text(path: Path, contents: str) -> None:
    """Write text to disk without newline normalization.

    Effects:
    filesystem-write
    """
    try:
        _write_text(path, contents, normalize=False)
    except OSError as exc:
        raise LaunchError(f"Failed to write {path}: {exc}") from exc


def read_text(path: Path) -> str:
    """Read text from disk without newline normalization.

    Effects:
    filesystem-read
    """
    try:
        return _read_text(path, normalize=False)
    except OSError as exc:
        raise LaunchError(f"Failed to read {path}: {exc}") from exc


def relative_to_project(paths: ProjectPaths, target: Path) -> str:
    """Render a target relative to the project root.

    Effects:
    pure
    """
    return target.relative_to(paths.project_dir).as_posix()


def relative_to_workspace(paths: ProjectPaths, target: Path) -> str:
    """Render a target relative to the workspace when possible.

    Effects:
    pure
    """
    try:
        return target.relative_to(paths.workspace_root).as_posix()
    except ValueError:
        return target.as_posix()


def summarize_text(text: str) -> str | None:
    """Collapse whitespace and bound a text summary to 80 characters.

    Effects:
    pure

    post[]: __return__ is None or len(__return__) <= 80
    """
    stripped = " ".join(text.split())
    if not stripped:
        return None
    if len(stripped) <= 80:
        return stripped
    return stripped[:77] + "..."


def is_sha256(value: object) -> bool:
    """Check whether a value is a lowercase SHA-256 hex digest.

    Effects:
    pure

    post[]: not __return__ or (isinstance(value, str) and len(value) == 64)
    """
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )


def relative_path_label(root: Path, path: Path) -> str:
    """Render a path relative to a root when they share a tree.

    Effects:
    pure
    """
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)


def content_hash(text: str) -> str | None:
    """Hash nonempty text using the shared content-hash format.

    Effects:
    pure

    post[]: __return__ is None or len(__return__) == 64
    """
    if not text:
        return None
    return _content_hash(text)


def merge_text(current: str, incoming: str, *, prepend: bool) -> str:
    """Merge two text values using the requested order.

    Effects:
    pure
    """
    return _merge_text(current, incoming, prepend=prepend)


def try_load_json_object(path: Path, label: str) -> dict[str, object] | None:
    """Load a JSON object file, returning None if missing or malformed.

    Effects:
    filesystem-read
    """
    if not path.exists():
        return None
    try:
        return _load_json_object(path, label=label, missing="error", empty="empty")
    except JsonStoreError:
        return None
