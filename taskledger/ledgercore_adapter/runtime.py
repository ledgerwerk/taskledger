"""Typed boundary for the supported Ledgercore public APIs."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from importlib import metadata as importlib_metadata
from pathlib import Path
from typing import TypeAlias

from packaging.specifiers import SpecifierSet
from packaging.version import InvalidVersion, Version

LEDGERCORE_REQUIREMENT = ">=0.6.1,<0.7.0"
_LEDGERCORE_SPECIFIER = SpecifierSet(LEDGERCORE_REQUIREMENT)


class LedgercoreCapabilityError(RuntimeError):
    """The installed Ledgercore lacks a required supported public API.

    Effects:
    pure
    """


try:
    import ledgercore
    from ledgercore.cli import (
        CLIWarning,
        CommonCLIState,
        ErrorEnvelope,
        SuccessEnvelope,
    )
    from ledgercore.migration import (
        RecoveryAssessment,
        StorageMigrationHooks,
        inspect_storage_migration,
        recover_storage_migration,
    )
except ImportError as exc:
    raise LedgercoreCapabilityError(
        f"Taskledger requires ledgercore{LEDGERCORE_REQUIREMENT} with its public CLI "
        f"and migration APIs: {exc}"
    ) from exc

__all__ = [
    "LEDGERCORE_REQUIREMENT",
    "CLIWarning",
    "CommonCLIState",
    "ErrorEnvelope",
    "LedgercoreCapabilityError",
    "LedgercoreVersionInfo",
    "RecoveryAssessment",
    "StorageMigrationHooks",
    "SuccessEnvelope",
    "TaskledgerCLIState",
    "inspect_ledgercore_version",
    "inspect_storage_migration",
    "ledgercore_is_compatible",
    "make_cli_error_envelope",
    "make_cli_state",
    "make_cli_success_envelope",
    "recover_storage_migration",
    "require_supported_ledgercore",
]


@dataclass(frozen=True, slots=True)
class LedgercoreVersionInfo:
    """Version and provenance information for imported Ledgercore.

    Effects:
    pure
    """

    module_version: str | None
    distribution_version: str | None
    package_file: str | None
    version_mismatch: bool


def _parse_version(version_str: str) -> Version:
    try:
        return Version(version_str.strip())
    except InvalidVersion:
        raise ValueError(f"Invalid version string: {version_str!r}") from None


def inspect_ledgercore_version() -> LedgercoreVersionInfo:
    """Read module and distribution version provenance.

    Effects:
    filesystem-read

    """
    module_version = ledgercore.__version__
    module_file = ledgercore.__file__
    try:
        distribution_version = importlib_metadata.version("ledgercore")
    except importlib_metadata.PackageNotFoundError:
        distribution_version = None
    return LedgercoreVersionInfo(
        module_version=module_version,
        distribution_version=distribution_version,
        package_file=str(Path(module_file).resolve()) if module_file else None,
        version_mismatch=(
            module_version is not None
            and distribution_version is not None
            and module_version != distribution_version
        ),
    )


def ledgercore_is_compatible(info: LedgercoreVersionInfo | None = None) -> bool:
    """Check version metadata against Taskledger's supported range.

    Effects:
    filesystem-read
    """
    inspected = info or inspect_ledgercore_version()
    if (
        inspected.module_version is None
        or inspected.distribution_version is None
        or inspected.version_mismatch
    ):
        return False
    try:
        version = _parse_version(inspected.module_version)
    except ValueError:
        return False
    return version in _LEDGERCORE_SPECIFIER


def require_supported_ledgercore() -> None:
    """Require a consistent supported Ledgercore installation.

    Effects:
    filesystem-read
    """
    info = inspect_ledgercore_version()
    if info.distribution_version is None:
        raise RuntimeError(
            "Ledgercore distribution metadata is missing for the imported "
            f"module ({info.package_file or 'unknown path'}). "
            f"Taskledger requires ledgercore{LEDGERCORE_REQUIREMENT}."
        )
    if info.version_mismatch:
        raise RuntimeError(
            "Ledgercore runtime metadata mismatch: imported module reports "
            f"{info.module_version}, installed distribution reports "
            f"{info.distribution_version}. "
            f"Imported package: {info.package_file or 'unknown path'}. "
            f"Taskledger requires ledgercore{LEDGERCORE_REQUIREMENT}. "
            "Ensure Taskledger and Ledgercore are installed in the same "
            "environment and remove stale source/editable paths."
        )
    if info.module_version is None:
        raise RuntimeError(
            f"Taskledger requires ledgercore{LEDGERCORE_REQUIREMENT}, "
            "but the imported module does not declare __version__."
        )
    try:
        version = _parse_version(info.module_version)
    except ValueError as exc:
        raise RuntimeError(
            f"Invalid Ledgercore version {info.module_version!r}. "
            f"Taskledger requires ledgercore{LEDGERCORE_REQUIREMENT}."
        ) from exc
    if version not in _LEDGERCORE_SPECIFIER:
        raise RuntimeError(
            f"Taskledger requires ledgercore{LEDGERCORE_REQUIREMENT}, "
            f"but found {info.module_version}."
        )


CLIWarningInput: TypeAlias = CLIWarning | str


def _coerce_cli_warnings(
    warnings: tuple[CLIWarningInput, ...],
) -> tuple[CLIWarning, ...]:
    return tuple(
        warning
        if isinstance(warning, CLIWarning)
        else CLIWarning(code="taskledger_warning", message=str(warning))
        for warning in warnings
    )


def make_cli_success_envelope(
    *,
    command: str = "",
    result: Mapping[str, object] | None = None,
    events: tuple[Mapping[str, object], ...] = (),
    warnings: tuple[CLIWarningInput, ...] = (),
) -> SuccessEnvelope:
    """Build the stable success envelope for Taskledger commands.

    Effects:
    pure

    post[]: __return__.ok
    """
    return SuccessEnvelope(
        schema="ledgerwerk.cli.v1",
        ok=True,
        tool="taskledger",
        command=command,
        result=result or {},
        events=events,
        warnings=_coerce_cli_warnings(warnings),
    )


def make_cli_error_envelope(
    *,
    command: str = "",
    error: Mapping[str, object] | None = None,
    events: tuple[Mapping[str, object], ...] = (),
    warnings: tuple[CLIWarningInput, ...] = (),
) -> ErrorEnvelope:
    """Build the stable error envelope for Taskledger commands.

    Effects:
    pure

    post[]: not __return__.ok
    """
    return ErrorEnvelope(
        schema="ledgerwerk.cli.v1",
        ok=False,
        tool="taskledger",
        command=command,
        error=error or {},
        events=events,
        warnings=_coerce_cli_warnings(warnings),
    )


@dataclass(frozen=True, slots=True)
class TaskledgerCLIState:
    """Taskledger metadata around Ledgercore's immutable common state.

    Effects:
    pure
    """

    common: CommonCLIState
    requested_root: Path
    resolved_root: Path | None
    no_log: bool

    @property
    def cwd(self) -> Path:
        """Return the resolved working directory when available.

        Effects:
        pure

        post[]: __return__ == (self.resolved_root or self.requested_root)
        """
        return self.resolved_root or self.requested_root

    @property
    def json_output(self) -> bool:
        """Expose the JSON output setting from common CLI state.

        Effects:
        pure

        post[]: __return__ == self.common.json_output
        """
        return self.common.json_output


def make_cli_state(
    *,
    root: Path,
    json_output: bool = False,
    quiet: bool = False,
    verbose: bool = False,
) -> TaskledgerCLIState:
    """Create common CLI state after checking Ledgercore compatibility.

    Effects:
    filesystem-read
    """
    require_supported_ledgercore()
    common = CommonCLIState(
        tool="taskledger",
        root=root,
        json_output=json_output,
        quiet=quiet,
        verbose=verbose,
    )
    return TaskledgerCLIState(
        common=common,
        requested_root=root,
        resolved_root=None,
        no_log=False,
    )
