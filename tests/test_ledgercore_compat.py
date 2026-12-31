"""Tests for Taskledger's typed Ledgercore compatibility boundary."""

from __future__ import annotations

import importlib.metadata
from pathlib import Path
from unittest.mock import patch

import pytest

from taskledger.ledgercore_adapter.runtime import (
    LEDGERCORE_REQUIREMENT,
    CommonCLIState,
    ErrorEnvelope,
    RecoveryAssessment,
    StorageMigrationHooks,
    SuccessEnvelope,
    TaskledgerCLIState,
    _parse_version,
    inspect_ledgercore_version,
    inspect_storage_migration,
    ledgercore_is_compatible,
    make_cli_error_envelope,
    make_cli_state,
    make_cli_success_envelope,
    recover_storage_migration,
    require_supported_ledgercore,
)


class TestVersionCheck:
    def test_parse_version_valid(self) -> None:
        assert str(_parse_version("0.6.0")) == "0.6.0"
        assert str(_parse_version("1.2.3")) == "1.2.3"
        assert str(_parse_version("0.6.1+local")) == "0.6.1+local"

    def test_parse_version_invalid(self) -> None:
        with pytest.raises(ValueError, match="Invalid version"):
            _parse_version("invalid")

    def test_supported_version_succeeds(self) -> None:
        with (
            patch("ledgercore.__version__", "0.6.2"),
            patch(
                "taskledger.ledgercore_adapter.runtime.importlib_metadata.version",
                return_value="0.6.2",
            ),
        ):
            require_supported_ledgercore()

    @pytest.mark.parametrize("version", ["0.5.0", "0.7.0"])
    def test_unsupported_versions_fail(self, version: str) -> None:
        with (
            patch("ledgercore.__version__", version),
            patch(
                "taskledger.ledgercore_adapter.runtime.importlib_metadata.version",
                return_value=version,
            ),
            pytest.raises(RuntimeError, match=LEDGERCORE_REQUIREMENT),
        ):
            require_supported_ledgercore()

    def test_version_probe_reports_module_distribution_and_path(self) -> None:
        with (
            patch("ledgercore.__version__", "0.6.2"),
            patch(
                "taskledger.ledgercore_adapter.runtime.importlib_metadata.version",
                return_value="0.6.2",
            ),
        ):
            info = inspect_ledgercore_version()

        assert info.module_version == "0.6.2"
        assert info.distribution_version == "0.6.2"
        assert info.package_file
        assert info.version_mismatch is False
        assert ledgercore_is_compatible(info) is True

    def test_module_distribution_mismatch_fails_strict_compatibility(self) -> None:
        with (
            patch("ledgercore.__version__", "0.5.1"),
            patch(
                "taskledger.ledgercore_adapter.runtime.importlib_metadata.version",
                return_value="0.6.1",
            ),
        ):
            info = inspect_ledgercore_version()
            assert info.version_mismatch is True
            assert ledgercore_is_compatible(info) is False
            with pytest.raises(
                RuntimeError,
                match="module reports 0.5.1.*distribution reports 0.6.1",
            ):
                require_supported_ledgercore()

    @pytest.mark.parametrize(
        ("version", "compatible"),
        [
            ("0.6.0", False),
            ("0.6.1", False),
            ("0.6.1.post1", False),
            ("0.6.2.dev1", False),
            ("0.6.2rc1", False),
            ("0.6.2", True),
            ("0.6.2.post1", True),
            ("0.6.2+local", True),
            ("0.6.9", True),
            ("0.7.0.dev1", False),
            ("0.7.0", False),
        ],
    )
    def test_supported_version_boundaries(self, version: str, compatible: bool) -> None:
        with (
            patch("ledgercore.__version__", version),
            patch(
                "taskledger.ledgercore_adapter.runtime.importlib_metadata.version",
                return_value=version,
            ),
        ):
            info = inspect_ledgercore_version()
            assert ledgercore_is_compatible(info) is compatible
            if compatible:
                require_supported_ledgercore()
            else:
                with pytest.raises(RuntimeError, match=LEDGERCORE_REQUIREMENT):
                    require_supported_ledgercore()

    def test_missing_distribution_metadata_is_not_compatible(self) -> None:
        with (
            patch("ledgercore.__version__", "0.6.1"),
            patch(
                "taskledger.ledgercore_adapter.runtime.importlib_metadata.version",
                side_effect=importlib.metadata.PackageNotFoundError("ledgercore"),
            ),
        ):
            info = inspect_ledgercore_version()
            assert info.distribution_version is None
            assert ledgercore_is_compatible(info) is False
            with pytest.raises(RuntimeError, match="distribution metadata"):
                require_supported_ledgercore()


class TestPublicAPIBindings:
    def test_adapter_binds_supported_public_apis_as_typed_objects(self) -> None:
        assert SuccessEnvelope.__module__ == "ledgercore.cli.envelope"
        assert ErrorEnvelope.__module__ == "ledgercore.cli.envelope"
        assert CommonCLIState.__module__ == "ledgercore.cli.model"
        assert RecoveryAssessment.__module__ == "ledgercore.migration"
        assert StorageMigrationHooks.__module__ == "ledgercore.migration"
        assert inspect_storage_migration.__module__ == "ledgercore.migration"
        assert recover_storage_migration.__module__ == "ledgercore.migration"


class TestCLIState:
    def test_cli_state_properties(self, tmp_path: Path) -> None:
        state = make_cli_state(
            root=tmp_path,
            json_output=True,
            quiet=False,
            verbose=False,
        )
        assert isinstance(state, TaskledgerCLIState)
        assert isinstance(state.common, CommonCLIState)
        assert state.cwd == tmp_path
        assert state.json_output is True
        assert state.requested_root == tmp_path
        assert state.resolved_root is None

    def test_cli_state_resolved_root(self, tmp_path: Path) -> None:
        state = make_cli_state(root=tmp_path)
        resolved = tmp_path / "resolved"
        new_state = TaskledgerCLIState(
            common=state.common,
            requested_root=tmp_path,
            resolved_root=resolved,
            no_log=False,
        )
        assert new_state.cwd == resolved


class TestEnvelopes:
    def test_success_envelope_shape(self) -> None:
        envelope = make_cli_success_envelope(
            command="task show",
            result={"task_id": "task-0001"},
        )
        payload = envelope.as_mapping()
        assert payload["schema"] == "ledgerwerk.cli.v1"
        assert payload["ok"] is True
        assert payload["tool"] == "taskledger"
        assert payload["command"] == "task show"
        assert payload["result"]["task_id"] == "task-0001"
        assert isinstance(payload["events"], list)
        assert isinstance(payload["warnings"], list)

    def test_error_envelope_shape(self) -> None:
        envelope = make_cli_error_envelope(
            command="task show",
            error={"code": "not_found", "message": "Task not found"},
        )
        payload = envelope.as_mapping()
        assert payload["schema"] == "ledgerwerk.cli.v1"
        assert payload["ok"] is False
        assert payload["tool"] == "taskledger"
        assert payload["command"] == "task show"
        assert payload["error"]["code"] == "not_found"

    def test_envelope_coerces_string_warnings(self) -> None:
        envelope = make_cli_success_envelope(
            command="sync.git.status",
            warnings=("A compatibility warning.",),
        )
        assert envelope.as_mapping()["warnings"] == [
            {
                "code": "taskledger_warning",
                "message": "A compatibility warning.",
                "replacement": None,
            }
        ]
