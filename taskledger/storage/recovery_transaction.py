"""Filesystem and journal primitives shared by recovery flows."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from taskledger.errors import LaunchError
from taskledger.storage.atomic import atomic_write_text


def write_journal(
    path: Path, document: Mapping[str, object], *, compact: bool = False
) -> None:
    """Atomically persist one recovery journal document.

    Effects:
    filesystem-write
    """
    text = (
        json.dumps(document, sort_keys=True, separators=(",", ":"))
        if compact
        else json.dumps(document, indent=2, sort_keys=True)
    )
    atomic_write_text(path, text + "\n")


def read_journal(path: Path, *, error_prefix: str) -> object:
    """Read and decode a recovery journal document.

    Effects:
    filesystem-read
    """
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise LaunchError(f"{error_prefix} {path}: {exc}") from exc


def safe_relative_path(value: object) -> Path | None:
    """Accept only normalized relative paths without traversal components.

    Effects:
    pure
    """
    if not isinstance(value, str):
        return None
    path = Path(value)
    if path.is_absolute() or not path.parts or ".." in path.parts or "." in path.parts:
        return None
    return path


def file_fingerprint(path: Path) -> str:
    """Return the SHA-256 digest of a file's current bytes.

    Effects:
    filesystem-read
    """
    return hashlib.sha256(path.read_bytes()).hexdigest()


def restore_text_if_unchanged(
    path: Path, *, original: bytes, written: bytes | None
) -> bool:
    """Restore original bytes only if the file still matches the expected write.

    Effects:
    filesystem-read
    filesystem-write
    """
    current = path.read_bytes() if path.exists() else None
    if current == written:
        atomic_write_text(path, original.decode("utf-8"))
        return True
    return current == original


def apply_with_rollback(
    apply: Callable[[], None],
    rollback: Callable[[], None],
    *,
    failure_message: str,
    rollback_failed: Callable[[Exception], LaunchError],
) -> None:
    """Run an operation and invoke rollback when it raises.

    Effects:
    callback-execution
    """
    try:
        apply()
    except Exception as exc:
        try:
            rollback()
        except Exception as rollback_exc:  # noqa: BLE001
            raise rollback_failed(rollback_exc) from exc
        if isinstance(exc, LaunchError):
            raise
        raise LaunchError(f"{failure_message}: {exc}") from exc


def rollback_actions(
    actions: Sequence[object],
    restore: Callable[[dict[str, object]], None],
    persist: Callable[[], None],
    *,
    identity_key: str,
    progress_error: str,
) -> list[str]:
    """Restore actions in reverse order and persist rollback progress.

    Effects:
    in-memory-mutation
    callback-execution
    """
    errors: list[str] = []
    for action in reversed(actions):
        if not isinstance(action, dict):
            continue
        try:
            restore(action)
        except Exception as exc:  # noqa: BLE001
            action["status"] = "rollback_incomplete"
            errors.append(f"{action.get(identity_key)}: {exc}")
        else:
            action["status"] = "rolled_back"
        try:
            persist()
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{progress_error}: {exc}")
            break
    return errors
