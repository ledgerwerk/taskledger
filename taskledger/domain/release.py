from __future__ import annotations

from dataclasses import dataclass, field

from taskledger.domain._model_utils import (
    _int_value,
    _optional_int,
    _optional_string,
    _require_contract,
    _string_value,
)
from taskledger.domain.actor import ActorRef
from taskledger.domain.states import (
    TASKLEDGER_SCHEMA_VERSION,
    TASKLEDGER_V2_FILE_VERSION,
)
from taskledger.timeutils import utc_now_iso


@dataclass(slots=True, frozen=True)
class ReleaseRecord:
    """Immutable project release boundary metadata.

    Effects:
    system-time
    """

    version: str
    boundary_task_id: str
    created_at: str = field(default_factory=utc_now_iso)
    created_by: ActorRef = field(default_factory=ActorRef)
    note: str | None = None
    task_count: int | None = None
    previous_version: str | None = None
    file_version: str = TASKLEDGER_V2_FILE_VERSION
    schema_version: int = TASKLEDGER_SCHEMA_VERSION
    object_type: str = "release"

    boundary_task_uuid: str | None = None

    def to_dict(self) -> dict[str, object]:
        """Serialize release metadata with its version boundary.

        Effects:
        pure

        post[]: __return__["version"] == self.version
        post[]: __return__["boundary_task_id"] == self.boundary_task_id
        """
        payload: dict[str, object] = {
            "schema_version": self.schema_version,
            "object_type": self.object_type,
            "file_version": self.file_version,
            "version": self.version,
            "boundary_task_id": self.boundary_task_id,
            "created_at": self.created_at,
            "created_by": self.created_by.to_dict(),
            "note": self.note,
            "task_count": self.task_count,
            "previous_version": self.previous_version,
        }
        if self.boundary_task_uuid is not None:
            payload["boundary_task_uuid"] = self.boundary_task_uuid
        return payload

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> ReleaseRecord:
        """Parse release metadata and preserve its version boundary.

        Effects:
        system-time

        post[]: __return__.version == data["version"]
        post[]: __return__.boundary_task_id == data["boundary_task_id"]
        """
        _require_contract(data, expected_object_type="release")
        return cls(
            version=_string_value(data, "version"),
            boundary_task_id=_string_value(data, "boundary_task_id"),
            created_at=_optional_string(data.get("created_at")) or utc_now_iso(),
            created_by=ActorRef.from_dict(data.get("created_by")),
            note=_optional_string(data.get("note")),
            task_count=_optional_int(data.get("task_count")),
            previous_version=_optional_string(data.get("previous_version")),
            file_version=_optional_string(data.get("file_version"))
            or TASKLEDGER_V2_FILE_VERSION,
            schema_version=_int_value(data, "schema_version"),
            object_type=_string_value(data, "object_type"),
            boundary_task_uuid=_optional_string(data.get("boundary_task_uuid")),
        )
