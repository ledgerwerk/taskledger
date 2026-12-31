from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from taskledger.domain._model_utils import (
    _int_value,
    _optional_list_string,
    _optional_string,
    _require_contract,
    _string_value,
)
from taskledger.domain.states import (
    TASKLEDGER_SCHEMA_VERSION,
    normalize_actor_role,
    normalize_actor_type,
    normalize_harness_kind,
)
from taskledger.errors import LaunchError
from taskledger.timeutils import utc_now_iso


@dataclass(slots=True, frozen=True)
class ActorRef:
    """Immutable actor identity and role metadata.

    Effects:
    pure
    """

    actor_type: Literal["agent", "user", "system"] = "agent"
    actor_name: str = "taskledger"
    tool: str | None = None
    session_id: str | None = None
    host: str | None = None
    pid: int | None = None
    actor_id: str | None = None
    role: (
        Literal["planner", "implementer", "validator", "reviewer", "operator"] | None
    ) = None
    harness_id: str | None = None
    command_pid: int | None = None
    pid_scope: Literal["owner", "command", "unverifiable_harness"] | None = None

    def to_dict(self) -> dict[str, object]:
        """Serialize actor metadata without changing its identity.

        Effects:
        pure

        post[]: __return__["actor_type"] == self.actor_type
        post[]: __return__["actor_name"] == self.actor_name
        """
        return {
            "actor_type": self.actor_type,
            "actor_name": self.actor_name,
            "tool": self.tool,
            "session_id": self.session_id,
            "host": self.host,
            "pid": self.pid,
            "actor_id": self.actor_id,
            "role": self.role,
            "harness_id": self.harness_id,
            "command_pid": self.command_pid,
            "pid_scope": self.pid_scope,
        }

    @classmethod
    def from_dict(cls, data: object) -> ActorRef:
        """Parse actor metadata and normalize its canonical role fields.

        Effects:
        pure

        post[]: __return__.actor_type in {"agent", "user", "system"}
        """
        if not isinstance(data, dict):
            return cls()
        raw_actor_type = _optional_string(data.get("actor_type")) or "agent"
        actor_type = normalize_actor_type(raw_actor_type)
        pid = data.get("pid")
        raw_role = _optional_string(data.get("role"))
        role = normalize_actor_role(raw_role) if raw_role else None
        command_pid = data.get("command_pid")
        raw_pid_scope = _optional_string(data.get("pid_scope"))
        pid_scope: Literal["owner", "command", "unverifiable_harness"] | None = None
        if raw_pid_scope in ("owner", "command", "unverifiable_harness"):
            pid_scope = raw_pid_scope  # type: ignore[assignment]
        return cls(
            actor_type=actor_type,
            actor_name=_optional_string(data.get("actor_name")) or "taskledger",
            tool=_optional_string(data.get("tool")),
            session_id=_optional_string(data.get("session_id")),
            host=_optional_string(data.get("host")),
            pid=pid if isinstance(pid, int) else None,
            actor_id=_optional_string(data.get("actor_id")),
            role=role,
            harness_id=_optional_string(data.get("harness_id")),
            command_pid=command_pid if isinstance(command_pid, int) else None,
            pid_scope=pid_scope,
        )

    def identity_equals(self, other: ActorRef) -> bool:
        """Compare actor identity while ignoring process-scoped pid metadata.

        Effects:
        pure

        post[]: not __return__ or self.actor_type == other.actor_type
        post[]: not __return__ or self.actor_name == other.actor_name
        """
        return (
            self.actor_type == other.actor_type
            and self.actor_name == other.actor_name
            and self.tool == other.tool
            and self.session_id == other.session_id
            and self.host == other.host
            and self.actor_id == other.actor_id
            and self.role == other.role
            and self.harness_id == other.harness_id
        )


@dataclass(slots=True, frozen=True)
class HarnessRef:
    """Immutable harness identity and capability metadata.

    Effects:
    system-time
    """

    harness_id: str
    name: str
    kind: Literal["agent_harness", "manual", "ci", "unknown"] = "unknown"
    session_id: str | None = None
    working_directory: str | None = None
    command: str | None = None
    version: str | None = None
    capabilities: tuple[str, ...] = ()
    created_at: str = field(default_factory=utc_now_iso)
    schema_version: int = TASKLEDGER_SCHEMA_VERSION
    object_type: str = "harness"

    def to_dict(self) -> dict[str, object]:
        """Serialize the harness identity.

        Effects:
        pure

        post[]: __return__["harness_id"] == self.harness_id
        """
        return {
            "harness_id": self.harness_id,
            "name": self.name,
            "kind": self.kind,
            "session_id": self.session_id,
            "working_directory": self.working_directory,
            "command": self.command,
            "version": self.version,
            "capabilities": self.capabilities,
            "created_at": self.created_at,
            "schema_version": self.schema_version,
            "object_type": self.object_type,
        }

    @classmethod
    def from_dict(cls, data: object) -> HarnessRef:
        """Parse a harness record, defaulting its creation time when absent.

        Effects:
        system-time

        post[]: __return__.harness_id == data["harness_id"]
        """
        if not isinstance(data, dict):
            raise LaunchError("Invalid harness data: expected mapping")
        _require_contract(data, expected_object_type="harness")
        return cls(
            harness_id=_string_value(data, "harness_id"),
            name=_string_value(data, "name"),
            kind=normalize_harness_kind(
                _optional_string(data.get("kind")) or "unknown"
            ),
            session_id=_optional_string(data.get("session_id")),
            working_directory=_optional_string(data.get("working_directory")),
            command=_optional_string(data.get("command")),
            version=_optional_string(data.get("version")),
            capabilities=tuple(_optional_list_string(data.get("capabilities")) or []),
            created_at=_optional_string(data.get("created_at")) or utc_now_iso(),
            schema_version=_int_value(data, "schema_version"),
        )
