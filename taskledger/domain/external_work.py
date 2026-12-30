from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import PurePosixPath, PureWindowsPath
from typing import Literal, cast
from uuid import UUID

from taskledger.domain._model_utils import (
    _int_value,
    _optional_int,
    _optional_string,
    _require_contract,
    _string_value,
)
from taskledger.domain.actor import ActorRef, HarnessRef
from taskledger.domain.states import (
    TASKLEDGER_SCHEMA_VERSION,
    TASKLEDGER_V2_FILE_VERSION,
)
from taskledger.errors import LaunchError
from taskledger.ids import parse_uuid7

ExternalWorkStatus = Literal["open", "completed", "incomplete"]
ExternalWorkCommandStatus = Literal["pending", "recorded", "unknown"]
ExternalWorkValidationResult = Literal["passed", "failed", "skipped", "unknown"]


def _canonical_uuid(value: str, field: str) -> str:
    try:
        canonical = str(UUID(value))
    except (ValueError, AttributeError) as exc:
        raise LaunchError(f"Invalid {field} UUID: {value!r}.") from exc
    if canonical != value:
        raise LaunchError(f"Invalid {field} UUID: expected canonical lowercase UUID.")
    return canonical


def _relative_path(value: str, field: str, *, allow_dot: bool = False) -> str:
    path = PurePosixPath(value)
    if (
        not value
        or "\\" in value
        or path.is_absolute()
        or bool(PureWindowsPath(value).drive)
        or ".." in path.parts
        or (path == PurePosixPath(".") and not allow_dot)
    ):
        raise LaunchError(f"{field} must be a safe project-relative POSIX path.")
    return value


def _object(value: object, field: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise LaunchError(f"Invalid {field}: expected a mapping.")
    return value


def _object_list(value: object, field: str) -> tuple[dict[str, object], ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise LaunchError(f"Invalid {field}: expected a list of mappings.")
    return tuple(cast(dict[str, object], item) for item in value)


def _string_list(value: object, field: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise LaunchError(f"Invalid {field}: expected a list of strings.")
    return tuple(cast(str, item) for item in value)


@dataclass(frozen=True, slots=True)
class ExternalWorkOrigin:
    """Origin project and task identity associated with one implementation run.

    Effects:
    pure
    """

    project_uuid: str
    task_uuid: str
    implementation_run: str
    project_name: str
    task_title: str
    task_alias: str | None = None

    def __post_init__(self) -> None:
        _canonical_uuid(self.project_uuid, "origin project")
        try:
            task_uuid = parse_uuid7(self.task_uuid)
        except ValueError as exc:
            raise LaunchError(
                f"Invalid origin task UUIDv7: {self.task_uuid!r}."
            ) from exc
        if str(task_uuid) != self.task_uuid:
            raise LaunchError("Origin task UUIDv7 must use canonical lowercase form.")
        if not self.implementation_run.strip():
            raise LaunchError("Origin implementation run must not be empty.")

    def to_dict(self) -> dict[str, object]:
        """Serialize the origin identity.

        Effects:
        pure
        """
        return {
            "project_uuid": self.project_uuid,
            "task_uuid": self.task_uuid,
            "implementation_run": self.implementation_run,
            "project_name": self.project_name,
            "task_title": self.task_title,
            "task_alias": self.task_alias,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> ExternalWorkOrigin:
        """Parse the origin identity from a record mapping.

        Effects:
        pure
        """
        return cls(
            project_uuid=_string_value(data, "project_uuid"),
            task_uuid=_string_value(data, "task_uuid"),
            implementation_run=_string_value(data, "implementation_run"),
            project_name=_string_value(data, "project_name"),
            task_title=_string_value(data, "task_title"),
            task_alias=_optional_string(data.get("task_alias")),
        )


@dataclass(frozen=True, slots=True)
class ExternalWorkChange:
    """One portable target-local change observation.

    Effects:
    pure
    """

    evidence_id: str
    timestamp: str
    kind: str
    path: str
    summary: str
    git_commit: str | None = None
    git_diff_stat: str | None = None
    before_hash: str | None = None
    after_hash: str | None = None
    insertions: int | None = None
    deletions: int | None = None
    renamed_from: str | None = None
    binary: bool = False

    def __post_init__(self) -> None:
        if (
            not self.evidence_id.strip()
            or not self.timestamp.strip()
            or not self.kind.strip()
        ):
            raise LaunchError(
                "External work changes require evidence ID, timestamp, and kind."
            )
        _relative_path(self.path, "External work change path")
        if self.renamed_from is not None:
            _relative_path(self.renamed_from, "External work rename source")
        for field, value in (
            ("insertions", self.insertions),
            ("deletions", self.deletions),
        ):
            if value is not None and value < 0:
                raise LaunchError(f"External work {field} must not be negative.")

    def to_dict(self) -> dict[str, object]:
        """Serialize the change observation.

        Effects:
        pure
        """
        return {
            "evidence_id": self.evidence_id,
            "timestamp": self.timestamp,
            "kind": self.kind,
            "path": self.path,
            "summary": self.summary,
            "git_commit": self.git_commit,
            "git_diff_stat": self.git_diff_stat,
            "before_hash": self.before_hash,
            "after_hash": self.after_hash,
            "insertions": self.insertions,
            "deletions": self.deletions,
            "renamed_from": self.renamed_from,
            "binary": self.binary,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> ExternalWorkChange:
        """Parse a change observation from a record mapping.

        Effects:
        pure
        """
        binary = data.get("binary", False)
        if not isinstance(binary, bool):
            raise LaunchError("Invalid external work change binary flag.")
        return cls(
            evidence_id=_string_value(data, "evidence_id"),
            timestamp=_string_value(data, "timestamp"),
            kind=_string_value(data, "kind"),
            path=_string_value(data, "path"),
            summary=_string_value(data, "summary"),
            git_commit=_optional_string(data.get("git_commit")),
            git_diff_stat=_optional_string(data.get("git_diff_stat")),
            before_hash=_optional_string(data.get("before_hash")),
            after_hash=_optional_string(data.get("after_hash")),
            insertions=_optional_int(data.get("insertions")),
            deletions=_optional_int(data.get("deletions")),
            renamed_from=_optional_string(data.get("renamed_from")),
            binary=binary,
        )


@dataclass(frozen=True, slots=True)
class ExternalWorkCommand:
    """One origin implementation command recorded in target-local history.

    Effects:
    pure
    """

    evidence_id: str
    timestamp: str
    argv: tuple[str, ...]
    cwd: str
    exit_code: int | None
    duration_ms: int
    snapshot_fingerprint: str
    artifact_ref: str | None = None
    actor: ActorRef | None = None
    harness: HarnessRef | None = None
    status: ExternalWorkCommandStatus = "recorded"

    def __post_init__(self) -> None:
        if not self.evidence_id.strip() or not self.timestamp.strip() or not self.argv:
            raise LaunchError(
                "External work commands require an ID, timestamp, and argv."
            )
        _relative_path(self.cwd, "External work command cwd", allow_dot=True)
        if self.duration_ms < 0:
            raise LaunchError("External work command duration must not be negative.")
        if self.status not in {"pending", "recorded", "unknown"}:
            raise LaunchError(
                f"Unsupported external work command status: {self.status!r}."
            )
        if self.artifact_ref is not None:
            _relative_path(
                self.artifact_ref, "External work command artifact reference"
            )

    def to_dict(self) -> dict[str, object]:
        """Serialize one target-local implementation command.

        Effects:
        pure
        """
        return {
            "evidence_id": self.evidence_id,
            "timestamp": self.timestamp,
            "argv": list(self.argv),
            "cwd": self.cwd,
            "exit_code": self.exit_code,
            "duration_ms": self.duration_ms,
            "snapshot_fingerprint": self.snapshot_fingerprint,
            "artifact_ref": self.artifact_ref,
            "actor": self.actor.to_dict() if self.actor is not None else None,
            "harness": self.harness.to_dict() if self.harness is not None else None,
            "status": self.status,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> ExternalWorkCommand:
        """Parse one target-local implementation command.

        Effects:
        pure
        """
        actor_data = data.get("actor")
        harness_data = data.get("harness")
        status = data.get("status", "recorded")
        if not isinstance(status, str) or status not in {
            "pending",
            "recorded",
            "unknown",
        }:
            raise LaunchError("Invalid external work command status.")
        return cls(
            evidence_id=_string_value(data, "evidence_id"),
            timestamp=_string_value(data, "timestamp"),
            argv=_string_list(data.get("argv"), "external work command argv"),
            cwd=_string_value(data, "cwd"),
            exit_code=_optional_int(data.get("exit_code")),
            duration_ms=_int_value(data, "duration_ms"),
            snapshot_fingerprint=_string_value(data, "snapshot_fingerprint"),
            artifact_ref=_optional_string(data.get("artifact_ref")),
            actor=ActorRef.from_dict(actor_data) if actor_data is not None else None,
            harness=HarnessRef.from_dict(harness_data)
            if harness_data is not None
            else None,
            status=cast(ExternalWorkCommandStatus, status),
        )


@dataclass(frozen=True, slots=True)
class ExternalWorkValidation:
    """One target-local validation attempt and its origin provenance.

    Effects:
    pure
    """

    evidence_id: str
    timestamp: str
    argv: tuple[str, ...]
    cwd: str
    result: ExternalWorkValidationResult
    exit_code: int | None = None
    duration_ms: int | None = None
    origin_validation_run: str | None = None
    actor: ActorRef | None = None
    harness: HarnessRef | None = None
    snapshot_fingerprint: str | None = None
    artifact_ref: str | None = None

    def __post_init__(self) -> None:
        if not self.evidence_id.strip() or not self.timestamp.strip():
            raise LaunchError(
                "External work validations require evidence ID and timestamp."
            )
        _relative_path(self.cwd, "External work validation cwd", allow_dot=True)
        if self.artifact_ref is not None:
            _relative_path(self.artifact_ref, "External work artifact reference")
        if self.duration_ms is not None and self.duration_ms < 0:
            raise LaunchError("External work validation duration must not be negative.")
        if self.result not in {"passed", "failed", "skipped", "unknown"}:
            raise LaunchError(
                f"Unsupported external work validation result: {self.result!r}."
            )

    def to_dict(self) -> dict[str, object]:
        """Serialize the validation attempt.

        Effects:
        pure
        """
        return {
            "evidence_id": self.evidence_id,
            "timestamp": self.timestamp,
            "argv": list(self.argv),
            "cwd": self.cwd,
            "result": self.result,
            "exit_code": self.exit_code,
            "duration_ms": self.duration_ms,
            "origin_validation_run": self.origin_validation_run,
            "actor": self.actor.to_dict() if self.actor is not None else None,
            "harness": self.harness.to_dict() if self.harness is not None else None,
            "snapshot_fingerprint": self.snapshot_fingerprint,
            "artifact_ref": self.artifact_ref,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> ExternalWorkValidation:
        """Parse one validation attempt from a record mapping.

        Effects:
        pure
        """
        result = _string_value(data, "result")
        if result not in {"passed", "failed", "skipped", "unknown"}:
            raise LaunchError(
                f"Unsupported external work validation result: {result!r}."
            )
        actor_data = data.get("actor")
        harness_data = data.get("harness")
        return cls(
            evidence_id=_string_value(data, "evidence_id"),
            timestamp=_string_value(data, "timestamp"),
            argv=_string_list(data.get("argv"), "external work validation argv"),
            cwd=_string_value(data, "cwd"),
            result=cast(ExternalWorkValidationResult, result),
            exit_code=_optional_int(data.get("exit_code")),
            duration_ms=_optional_int(data.get("duration_ms")),
            origin_validation_run=_optional_string(data.get("origin_validation_run")),
            actor=ActorRef.from_dict(actor_data) if actor_data is not None else None,
            harness=HarnessRef.from_dict(harness_data)
            if harness_data is not None
            else None,
            snapshot_fingerprint=_optional_string(data.get("snapshot_fingerprint")),
            artifact_ref=_optional_string(data.get("artifact_ref")),
        )


@dataclass(frozen=True, slots=True)
class ExternalWorkRecord:
    """Independent local record of work attributed to an origin run.

    Effects:
    pure
    """

    external_work_id: str
    origin: ExternalWorkOrigin
    target_project_uuid: str
    status: ExternalWorkStatus
    started_at: str
    updated_at: str
    finished_at: str | None = None
    summary: str = ""
    changes: tuple[ExternalWorkChange, ...] = ()
    commands: tuple[ExternalWorkCommand, ...] = ()
    validations: tuple[ExternalWorkValidation, ...] = ()
    baseline_ref: str | None = None
    final_snapshot_ref: str | None = None
    previous_attempt_id: str | None = None
    file_version: str = TASKLEDGER_V2_FILE_VERSION
    schema_version: int = TASKLEDGER_SCHEMA_VERSION
    object_type: str = "external_work"

    def __post_init__(self) -> None:
        try:
            work_uuid = parse_uuid7(self.external_work_id)
        except ValueError as exc:
            raise LaunchError(
                f"Invalid external work UUIDv7: {self.external_work_id!r}."
            ) from exc
        if str(work_uuid) != self.external_work_id:
            raise LaunchError("External work UUIDv7 must use canonical lowercase form.")
        _canonical_uuid(self.target_project_uuid, "target project")
        if self.status not in {"open", "completed", "incomplete"}:
            raise LaunchError(f"Unsupported external work status: {self.status!r}.")
        if not self.started_at.strip() or not self.updated_at.strip():
            raise LaunchError(
                "External work records require start and update timestamps."
            )
        change_ids = [change.evidence_id for change in self.changes]
        command_ids = [command.evidence_id for command in self.commands]
        validation_ids = [item.evidence_id for item in self.validations]
        evidence_ids = (*change_ids, *command_ids, *validation_ids)
        if len(evidence_ids) != len(set(evidence_ids)):
            raise LaunchError("External work evidence IDs must be unique.")
        if self.status != "open" and self.finished_at is None:
            raise LaunchError("Finished external work records require finished_at.")
        if self.baseline_ref is not None:
            _relative_path(self.baseline_ref, "External work baseline reference")
        if self.final_snapshot_ref is not None:
            _relative_path(
                self.final_snapshot_ref, "External work final snapshot reference"
            )
        if self.previous_attempt_id is not None:
            try:
                previous_uuid = parse_uuid7(self.previous_attempt_id)
            except ValueError as exc:
                raise LaunchError(
                    "Invalid previous external work attempt UUIDv7."
                ) from exc
            if str(previous_uuid) != self.previous_attempt_id:
                raise LaunchError(
                    "Previous external work UUIDv7 must use canonical form."
                )

    @property
    def identity_key(self) -> tuple[str, str, str, str]:
        """Return the immutable origin-run target identity key.

        Effects:
        pure
        """
        return (
            self.origin.project_uuid,
            self.origin.task_uuid,
            self.origin.implementation_run,
            self.target_project_uuid,
        )

    @property
    def validation_outcome(self) -> ExternalWorkValidationResult:
        """Return the latest recorded validation result, or unknown.

        Effects:
        pure
        """
        if not self.validations:
            return "unknown"
        latest = max(
            self.validations, key=lambda item: (item.timestamp, item.evidence_id)
        )
        return latest.result

    def to_dict(self) -> dict[str, object]:
        """Serialize all portable external work evidence.

        Effects:
        pure
        """
        return {
            "schema_version": self.schema_version,
            "object_type": self.object_type,
            "file_version": self.file_version,
            "external_work_id": self.external_work_id,
            "origin": self.origin.to_dict(),
            "target_project_uuid": self.target_project_uuid,
            "status": self.status,
            "started_at": self.started_at,
            "updated_at": self.updated_at,
            "finished_at": self.finished_at,
            "summary": self.summary,
            "changes": [change.to_dict() for change in self.changes],
            "commands": [command.to_dict() for command in self.commands],
            "validations": [validation.to_dict() for validation in self.validations],
            "baseline_ref": self.baseline_ref,
            "final_snapshot_ref": self.final_snapshot_ref,
            "previous_attempt_id": self.previous_attempt_id,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> ExternalWorkRecord:
        """Parse a versioned external work record.

        Effects:
        pure
        """
        _require_contract(data, expected_object_type="external_work")
        status = _string_value(data, "status")
        if status not in {"open", "completed", "incomplete"}:
            raise LaunchError(f"Unsupported external work status: {status!r}.")
        origin_data = _object(data.get("origin"), "external work origin")
        return cls(
            external_work_id=_string_value(data, "external_work_id"),
            origin=ExternalWorkOrigin.from_dict(origin_data),
            target_project_uuid=_string_value(data, "target_project_uuid"),
            status=cast(ExternalWorkStatus, status),
            started_at=_string_value(data, "started_at"),
            updated_at=_string_value(data, "updated_at"),
            finished_at=_optional_string(data.get("finished_at")),
            summary=_optional_string(data.get("summary")) or "",
            changes=tuple(
                ExternalWorkChange.from_dict(item)
                for item in _object_list(data.get("changes"), "external work changes")
            ),
            commands=tuple(
                ExternalWorkCommand.from_dict(item)
                for item in _object_list(data.get("commands"), "external work commands")
            ),
            validations=tuple(
                ExternalWorkValidation.from_dict(item)
                for item in _object_list(
                    data.get("validations"), "external work validations"
                )
            ),
            baseline_ref=_optional_string(data.get("baseline_ref")),
            final_snapshot_ref=_optional_string(data.get("final_snapshot_ref")),
            previous_attempt_id=_optional_string(data.get("previous_attempt_id")),
            file_version=_optional_string(data.get("file_version"))
            or TASKLEDGER_V2_FILE_VERSION,
            schema_version=_int_value(data, "schema_version"),
            object_type=_string_value(data, "object_type"),
        )


ExternalWorkBaselineSource = Literal["discovered", "explicit"]
ExternalWorkFinalizationState = Literal["pending", "acknowledged", "not-in-scope"]


@dataclass(frozen=True, slots=True)
class ExternalWorkTargetResolution:
    """Audited origin-only disposition for one external target snapshot.

    Effects:
    pure
    """

    target_project_uuid: str
    project_name: str | None
    origin_project_uuid: str
    origin_task_uuid: str
    origin_task_id: str
    implementation_run: str
    baseline_fingerprint: str
    current_fingerprint: str
    actor: ActorRef
    resolved_at: str
    reason: str
    disposition: Literal["not-in-scope"] = "not-in-scope"
    schema_version: int = 1

    def __post_init__(self) -> None:

        if self.schema_version != 1:
            raise LaunchError("Unsupported external work resolution schema version.")
        if self.disposition != "not-in-scope":
            raise LaunchError(
                f"Unsupported external work resolution disposition: "
                f"{self.disposition!r}."
            )
        _canonical_uuid(self.target_project_uuid, "resolution target project")
        _canonical_uuid(self.origin_project_uuid, "resolution origin project")
        try:
            parsed_task_uuid = parse_uuid7(self.origin_task_uuid)
        except ValueError as exc:
            raise LaunchError(
                "Invalid origin task UUIDv7 in external work resolution."
            ) from exc
        if str(parsed_task_uuid) != self.origin_task_uuid:
            raise LaunchError("Origin task UUIDv7 in resolution must be canonical.")
        required = (
            self.origin_task_id,
            self.implementation_run,
            self.baseline_fingerprint,
            self.current_fingerprint,
            self.resolved_at,
        )
        if any(not value or value != value.strip() for value in required):
            raise LaunchError("External work resolution identity fields are required.")
        if self.project_name is not None and (
            not self.project_name.strip() or len(self.project_name) > 256
        ):
            raise LaunchError("External work resolution project name is invalid.")
        if len(self.reason.strip()) == 0 or len(self.reason) > 2000:
            raise LaunchError(
                "External work resolution reason must contain 1 to 2000 characters."
            )
        if self.reason != self.reason.strip():
            raise LaunchError("External work resolution reason must be trimmed.")
        for fingerprint in (self.baseline_fingerprint, self.current_fingerprint):
            if re.fullmatch(r"sha256:[0-9a-f]{64}", fingerprint) is None:
                raise LaunchError(
                    "Invalid workspace snapshot fingerprint in resolution."
                )
        try:
            timestamp = datetime.fromisoformat(self.resolved_at)
        except ValueError as exc:
            raise LaunchError("Invalid external work resolution timestamp.") from exc
        if timestamp.tzinfo is None or timestamp.utcoffset() != UTC.utcoffset(
            timestamp
        ):
            raise LaunchError("External work resolution timestamp must be UTC.")
        if not isinstance(self.actor, ActorRef) or not self.actor.actor_name.strip():
            raise LaunchError("External work resolution actor identity is required.")

    def to_dict(self) -> dict[str, object]:
        """Serialize the reviewed resolution without changing its identity.

        Effects:
        pure

        post[]: __return__["schema_version"] == self.schema_version
        post[]: __return__["disposition"] == self.disposition
        """
        return {
            "schema_version": self.schema_version,
            "disposition": self.disposition,
            "target_project_uuid": self.target_project_uuid,
            "project_name": self.project_name,
            "origin_project_uuid": self.origin_project_uuid,
            "origin_task_uuid": self.origin_task_uuid,
            "origin_task_id": self.origin_task_id,
            "implementation_run": self.implementation_run,
            "baseline_fingerprint": self.baseline_fingerprint,
            "current_fingerprint": self.current_fingerprint,
            "actor": self.actor.to_dict(),
            "resolved_at": self.resolved_at,
            "reason": self.reason,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> ExternalWorkTargetResolution:
        """Parse a persisted resolution and enforce its canonical disposition.

        Effects:
        pure

        post[]: __return__.disposition == "not-in-scope"
        post[]: __return__.target_project_uuid == data["target_project_uuid"]
        """
        disposition = _string_value(data, "disposition")
        if disposition != "not-in-scope":
            raise LaunchError(
                f"Unsupported external work resolution disposition: {disposition!r}."
            )
        actor_data = _object(data.get("actor"), "external work resolution actor")
        return cls(
            schema_version=_int_value(data, "schema_version"),
            disposition="not-in-scope",
            target_project_uuid=_string_value(data, "target_project_uuid"),
            project_name=_optional_string(data.get("project_name")),
            origin_project_uuid=_string_value(data, "origin_project_uuid"),
            origin_task_uuid=_string_value(data, "origin_task_uuid"),
            origin_task_id=_string_value(data, "origin_task_id"),
            implementation_run=_string_value(data, "implementation_run"),
            baseline_fingerprint=_string_value(data, "baseline_fingerprint"),
            current_fingerprint=_string_value(data, "current_fingerprint"),
            actor=ActorRef.from_dict(actor_data),
            resolved_at=_string_value(data, "resolved_at"),
            reason=_string_value(data, "reason"),
        )


@dataclass(frozen=True, slots=True)
class ExternalWorkTargetBaseline:
    """One origin-run baseline and portable target locator.

    Effects:
    pure
    """

    target_project_uuid: str
    target_locator: str
    project_name: str | None
    source: ExternalWorkBaselineSource
    snapshot: dict[str, object]
    external_work_id: str | None = None
    finalization_state: ExternalWorkFinalizationState = "pending"
    finalization_error: str | None = None

    resolution: ExternalWorkTargetResolution | None = None
    resolution_history: tuple[ExternalWorkTargetResolution, ...] = ()

    def __post_init__(self) -> None:
        _canonical_uuid(self.target_project_uuid, "target project")
        locator = self.target_locator
        locator_path = PurePosixPath(locator)
        if (
            not locator
            or "\\" in locator
            or locator_path.is_absolute()
            or bool(PureWindowsPath(locator).drive)
        ):
            raise LaunchError(
                "External work target locator must be relative POSIX text."
            )
        if self.source not in {"discovered", "explicit"}:
            raise LaunchError(
                f"Unsupported external work baseline source: {self.source!r}."
            )
        if self.finalization_state not in {"pending", "acknowledged", "not-in-scope"}:
            raise LaunchError(
                f"Unsupported external work finalization state: "
                f"{self.finalization_state!r}."
            )
        if (self.finalization_state == "not-in-scope") != (self.resolution is not None):
            raise LaunchError(
                "External work exclusion state and resolution evidence must be paired."
            )
        if self.resolution is not None and (
            self.resolution.target_project_uuid != self.target_project_uuid
            or self.resolution.project_name != self.project_name
        ):
            raise LaunchError(
                "External work resolution target identity does not match baseline."
            )
        if any(
            resolution.target_project_uuid != self.target_project_uuid
            or resolution.project_name != self.project_name
            for resolution in self.resolution_history
        ):
            raise LaunchError(
                "External work resolution history target identity mismatch."
            )
        if self.snapshot.get("format") != "worktree-content:v1":
            raise LaunchError(
                "External work baseline has an unsupported snapshot format."
            )
        if self.external_work_id is not None:
            try:
                parsed = parse_uuid7(self.external_work_id)
            except ValueError as exc:
                raise LaunchError("Invalid external work record UUIDv7.") from exc
            if str(parsed) != self.external_work_id:
                raise LaunchError("External work record UUIDv7 must be canonical.")

    def to_dict(self) -> dict[str, object]:
        """Serialize the target baseline and local lookup metadata.

        Effects:
        pure
        """
        return {
            "target_project_uuid": self.target_project_uuid,
            "target_locator": self.target_locator,
            "project_name": self.project_name,
            "source": self.source,
            "snapshot": dict(self.snapshot),
            "external_work_id": self.external_work_id,
            "finalization_state": self.finalization_state,
            "finalization_error": self.finalization_error,
            "resolution": self.resolution.to_dict() if self.resolution else None,
            "resolution_history": [
                resolution.to_dict() for resolution in self.resolution_history
            ],
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> ExternalWorkTargetBaseline:
        """Parse one versioned target baseline.

        Effects:
        pure
        """
        source = _string_value(data, "source")
        if source not in {"discovered", "explicit"}:
            raise LaunchError(f"Unsupported external work baseline source: {source!r}.")
        return cls(
            target_project_uuid=_string_value(data, "target_project_uuid"),
            target_locator=_string_value(data, "target_locator"),
            project_name=_optional_string(data.get("project_name")),
            source=cast(ExternalWorkBaselineSource, source),
            snapshot=_object(data.get("snapshot"), "external work baseline snapshot"),
            external_work_id=_optional_string(data.get("external_work_id")),
            finalization_state=cast(
                ExternalWorkFinalizationState,
                _optional_string(data.get("finalization_state")) or "acknowledged",
            ),
            finalization_error=_optional_string(data.get("finalization_error")),
            resolution=(
                ExternalWorkTargetResolution.from_dict(
                    _object(data.get("resolution"), "external work target resolution")
                )
                if data.get("resolution") is not None
                else None
            ),
            resolution_history=tuple(
                ExternalWorkTargetResolution.from_dict(item)
                for item in _object_list(
                    data.get("resolution_history"),
                    "external work target resolution history",
                )
            ),
        )


def external_work_target_is_finalized(target: ExternalWorkTargetBaseline) -> bool:
    """Return whether the target has a validated terminal disposition.

    Effects:
    pure
    """
    return (
        target.finalization_state == "acknowledged"
        and target.finalization_error is None
    ) or (
        target.finalization_state == "not-in-scope"
        and target.resolution is not None
        and target.resolution.disposition == "not-in-scope"
        and target.finalization_error is None
    )


@dataclass(frozen=True, slots=True)
class ExternalWorkRunManifest:
    """Origin-local journal of one implementation run's target baselines.

    Effects:
    pure
    """

    origin_project_uuid: str
    origin_task_uuid: str
    implementation_run: str
    started_at: str
    updated_at: str
    targets: tuple[ExternalWorkTargetBaseline, ...] = ()
    cancellation_reason: str | None = None
    cancelled_at: str | None = None
    file_version: str = TASKLEDGER_V2_FILE_VERSION
    schema_version: int = TASKLEDGER_SCHEMA_VERSION
    object_type: str = "external_work_run"

    def __post_init__(self) -> None:
        _canonical_uuid(self.origin_project_uuid, "origin project")
        try:
            parsed = parse_uuid7(self.origin_task_uuid)
        except ValueError as exc:
            raise LaunchError(
                "Invalid origin task UUIDv7 in external work run."
            ) from exc
        if str(parsed) != self.origin_task_uuid:
            raise LaunchError("Origin task UUIDv7 must be canonical.")
        if (
            not self.implementation_run.strip()
            or not self.started_at
            or not self.updated_at
        ):
            raise LaunchError("External work run identity and timestamps are required.")
        if bool(self.cancellation_reason) != bool(self.cancelled_at):
            raise LaunchError(
                "External work cancellation reason and timestamp must be paired."
            )
        project_ids = [item.target_project_uuid for item in self.targets]
        if len(project_ids) != len(set(project_ids)):
            raise LaunchError(
                "External work run targets must have unique project UUIDs."
            )
        for target in self.targets:
            resolutions = list(target.resolution_history)
            if target.resolution is not None:
                resolutions.append(target.resolution)
            for resolution in resolutions:
                if (
                    resolution.origin_project_uuid != self.origin_project_uuid
                    or resolution.origin_task_uuid != self.origin_task_uuid
                    or resolution.implementation_run != self.implementation_run
                ):
                    raise LaunchError(
                        "External work resolution identity does not match its origin "
                        "manifest."
                    )

    def to_dict(self) -> dict[str, object]:
        """Serialize run-scoped external work metadata.

        Effects:
        pure
        """
        return {
            "schema_version": self.schema_version,
            "object_type": self.object_type,
            "file_version": self.file_version,
            "origin_project_uuid": self.origin_project_uuid,
            "origin_task_uuid": self.origin_task_uuid,
            "implementation_run": self.implementation_run,
            "started_at": self.started_at,
            "updated_at": self.updated_at,
            "targets": [item.to_dict() for item in self.targets],
            "cancellation_reason": self.cancellation_reason,
            "cancelled_at": self.cancelled_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> ExternalWorkRunManifest:
        """Parse one origin-local external work run manifest.

        Effects:
        pure
        """
        _require_contract(data, expected_object_type="external_work_run")
        return cls(
            origin_project_uuid=_string_value(data, "origin_project_uuid"),
            origin_task_uuid=_string_value(data, "origin_task_uuid"),
            implementation_run=_string_value(data, "implementation_run"),
            started_at=_string_value(data, "started_at"),
            updated_at=_string_value(data, "updated_at"),
            targets=tuple(
                ExternalWorkTargetBaseline.from_dict(item)
                for item in _object_list(
                    data.get("targets"), "external work run targets"
                )
            ),
            cancellation_reason=_optional_string(data.get("cancellation_reason")),
            cancelled_at=_optional_string(data.get("cancelled_at")),
            file_version=_optional_string(data.get("file_version"))
            or TASKLEDGER_V2_FILE_VERSION,
            schema_version=_int_value(data, "schema_version"),
            object_type=_string_value(data, "object_type"),
        )
