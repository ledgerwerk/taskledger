"""Project-level ledger identity used by global resource references."""

from __future__ import annotations

import importlib
from dataclasses import dataclass
from pathlib import Path

from ledgercore.refs import normalize_ref_token

from taskledger.errors import LaunchError

try:
    tomllib = importlib.import_module("tomllib")
except ModuleNotFoundError:  # pragma: no cover
    tomllib = importlib.import_module("tomli")

DEFAULT_LEDGER_CODE = "tl"
DEFAULT_LEDGER_NAME = "taskledger"
_LEDGER_IDENTITY_KEYS = frozenset({"code", "name"})


@dataclass(frozen=True, slots=True)
class LedgerIdentity:
    """Stable code and display name for a ledger reference namespace.

    Effects:
    pure
    """

    code: str = DEFAULT_LEDGER_CODE
    name: str = DEFAULT_LEDGER_NAME


def load_ledger_identity(config_path: Path) -> LedgerIdentity:
    """Load validated ledger identity fields from a project TOML file.

    Effects:
    filesystem-read
    """
    if not config_path.exists():
        return LedgerIdentity()
    try:
        data = tomllib.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise LaunchError(f"Failed to read {config_path}: {exc}") from exc
    if not isinstance(data, dict):
        raise LaunchError(
            f"Invalid project config {config_path}: expected a TOML table."
        )
    raw = data.get("ledger")
    if raw is None:
        return LedgerIdentity()
    if not isinstance(raw, dict):
        raise LaunchError("[ledger] must be a TOML table.")
    unknown = set(raw) - _LEDGER_IDENTITY_KEYS
    if unknown:
        raise LaunchError(
            "Unsupported [ledger] key(s) in "
            f"{config_path}: {', '.join(sorted(unknown))}"
        )
    code_raw = raw.get("code", DEFAULT_LEDGER_CODE)
    name_raw = raw.get("name", DEFAULT_LEDGER_NAME)
    if not isinstance(code_raw, str):
        raise LaunchError("[ledger].code must be a string.")
    if not isinstance(name_raw, str):
        raise LaunchError("[ledger].name must be a string.")
    code = normalize_ref_token(code_raw, label="ledger code")
    name = _normalize_ledger_name(name_raw)
    return LedgerIdentity(code=code, name=name)


def _normalize_ledger_name(value: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise LaunchError("[ledger].name must not be blank.")
    if any(char in stripped for char in ("\n", "\r", "\t")):
        raise LaunchError("[ledger].name must not contain control whitespace.")
    return stripped
