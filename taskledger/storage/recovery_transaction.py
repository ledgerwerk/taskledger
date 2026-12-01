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
    text = (
        json.dumps(document, sort_keys=True, separators=(",", ":"))
        if compact
        else json.dumps(document, indent=2, sort_keys=True)
    )
    atomic_write_text(path, text + "\n")


def read_journal(path: Path, *, error_prefix: str) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise LaunchError(f"{error_prefix} {path}: {exc}") from exc


def safe_relative_path(value: object) -> Path | None:
    if not isinstance(value, str):
        return None
    path = Path(value)
    if path.is_absolute() or not path.parts or ".." in path.parts or "." in path.parts:
        return None
    return path


def file_fingerprint(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def restore_text_if_unchanged(
    path: Path, *, original: bytes, written: bytes | None
) -> bool:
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
