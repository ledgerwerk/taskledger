from __future__ import annotations

from pathlib import Path

import pytest

from taskledger.errors import LaunchError
from taskledger.storage.recovery_transaction import (
    read_journal,
    restore_text_if_unchanged,
    rollback_actions,
    safe_relative_path,
    write_journal,
)


@pytest.mark.parametrize(
    ("compact", "expected"),
    [(True, b'{"a":1,"b":2}\n'), (False, b'{\n  "a": 1,\n  "b": 2\n}\n')],
)
def test_journal_preserves_existing_byte_formats(
    tmp_path: Path, compact: bool, expected: bytes
) -> None:
    path = tmp_path / "journal.json"
    write_journal(path, {"b": 2, "a": 1}, compact=compact)
    assert path.read_bytes() == expected
    assert read_journal(path, error_prefix="Journal unreadable") == {"a": 1, "b": 2}


def test_journal_read_keeps_domain_diagnostic(tmp_path: Path) -> None:
    path = tmp_path / "journal.json"
    path.write_text("{", encoding="utf-8")
    with pytest.raises(LaunchError, match="Journal unreadable .*journal.json"):
        read_journal(path, error_prefix="Journal unreadable")


@pytest.mark.parametrize("value", [None, "", ".", "../outside", "source/../outside"])
def test_recovery_rejects_unsafe_relative_paths(value: object) -> None:
    assert safe_relative_path(value) is None


@pytest.mark.parametrize("current", [b"written", b"original", b"newer"])
def test_rollback_restores_only_owned_contents(tmp_path: Path, current: bytes) -> None:
    path = tmp_path / "record.md"
    path.write_bytes(current)
    result = restore_text_if_unchanged(path, original=b"original", written=b"written")
    assert result is (current != b"newer")
    assert path.read_bytes() == (b"original" if result else b"newer")


def test_rollback_actions_restores_in_reverse_and_persists_progress() -> None:
    actions: list[dict[str, object]] = [{"id": "first"}, {"id": "second"}]
    restored: list[str] = []
    snapshots: list[list[str]] = []

    errors = rollback_actions(
        actions,
        lambda action: restored.append(str(action["id"])),
        lambda: snapshots.append([str(action.get("status")) for action in actions]),
        identity_key="id",
        progress_error="Unable to persist rollback progress",
    )

    assert errors == []
    assert restored == ["second", "first"]
    assert snapshots == [["None", "rolled_back"], ["rolled_back", "rolled_back"]]


def test_rollback_actions_keeps_going_after_action_restore_failure() -> None:
    actions: list[dict[str, object]] = [{"id": "first"}, {"id": "second"}]
    restored: list[str] = []
    persisted: list[bool] = []

    def restore(action: dict[str, object]) -> None:
        if action["id"] == "second":
            raise OSError("restore denied")
        restored.append(str(action["id"]))

    errors = rollback_actions(
        actions,
        restore,
        lambda: persisted.append(True),
        identity_key="id",
        progress_error="Unable to persist rollback progress",
    )

    assert errors == ["second: restore denied"]
    assert restored == ["first"]
    assert [action["status"] for action in actions] == [
        "rolled_back",
        "rollback_incomplete",
    ]
    assert persisted == [True, True]


def test_rollback_actions_stops_when_progress_cannot_be_persisted() -> None:
    actions: list[dict[str, object]] = [{"id": "first"}, {"id": "second"}]
    restored: list[str] = []
    persisted = False

    def persist() -> None:
        nonlocal persisted
        if not persisted:
            persisted = True
            raise OSError("journal is read-only")

    errors = rollback_actions(
        actions,
        lambda action: restored.append(str(action["id"])),
        persist,
        identity_key="id",
        progress_error="Unable to persist rollback progress",
    )

    assert errors == ["Unable to persist rollback progress: journal is read-only"]
    assert restored == ["second"]
