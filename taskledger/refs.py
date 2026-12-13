from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ledgercore.errors import IdFormatError
from ledgercore.refs import LedgerResourceRef, parse_resource_ref

from taskledger.errors import LaunchError
from taskledger.storage.ledger_identity import load_ledger_identity
from taskledger.storage.project_context import load_project_context

TASKLEDGER_RESOURCE_KINDS = frozenset(
    {
        "task",
        "todo",
        "ac",
        "q",
        "run",
        "change",
        "check",
        "review",
        "handoff",
        "cle",
        "req",
        "intro",
    }
)


@dataclass(frozen=True)
class RefContext:
    """Capture the local ledger identity and reference allowlist.

    Effects:
    pure
    """

    ledger_code: str
    allowed_ledgers: frozenset[str]


def ref_context_for_workspace(workspace_root: Path) -> RefContext:
    """Load the local ledger reference context for a workspace.

    Effects:
    filesystem-read
    """
    context = load_project_context(workspace_root)
    identity = load_ledger_identity(context.config_path)
    return RefContext(
        ledger_code=identity.code,
        allowed_ledgers=frozenset({identity.code}),
    )


def parse_taskledger_ref(
    workspace_root: Path,
    value: str,
    *,
    allowed_kinds: set[str] | None = None,
) -> LedgerResourceRef:
    """Parse a taskledger reference using the workspace's local ledger identity.

    Effects:
    filesystem-read
    """
    ctx = ref_context_for_workspace(workspace_root)
    try:
        return parse_resource_ref(
            value,
            default_ledger=ctx.ledger_code,
            allowed_ledgers=set(ctx.allowed_ledgers),
            allowed_kinds=allowed_kinds or set(TASKLEDGER_RESOURCE_KINDS),
        )
    except IdFormatError as exc:
        raise LaunchError(f"Invalid taskledger resource ref {value!r}: {exc}") from exc


def local_id_from_ref(workspace_root: Path, value: str, *, kind: str) -> str:
    """Return the local ID after validating the requested resource kind.

    Effects:
    filesystem-read
    """
    return parse_taskledger_ref(workspace_root, value, allowed_kinds={kind}).local_id


def global_ref_for_local_id(
    workspace_root: Path, local_id: str, *, context: RefContext | None = None
) -> str:
    """Format a validated local ID as its ledger-qualified reference.

    Effects:
    filesystem-read
    """
    ctx = context or ref_context_for_workspace(workspace_root)
    try:
        return parse_resource_ref(local_id, default_ledger=ctx.ledger_code).global_ref
    except IdFormatError as exc:
        raise LaunchError(f"Invalid local resource id {local_id!r}: {exc}") from exc


def file_ref_for_local_id(
    workspace_root: Path, local_id: str, *, context: RefContext | None = None
) -> str:
    """Format a validated local ID as its file reference.

    Effects:
    filesystem-read
    """
    ctx = context or ref_context_for_workspace(workspace_root)
    try:
        return parse_resource_ref(local_id, default_ledger=ctx.ledger_code).file_ref
    except IdFormatError as exc:
        raise LaunchError(f"Invalid local resource id {local_id!r}: {exc}") from exc
