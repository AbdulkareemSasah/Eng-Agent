"""SAP2000 launch, open, save and restore on the single main role (plan 0018 T3; spec 0018 4.2, AC6 to AC8).

One server process drives one SAP2000 instance for its whole life: no tool takes a `target`, so the
session learns the bound pid from `sap_get_server_info` (the real server launches its instance at bind,
before it serves anything, so no before/after process diff can confirm it; spec 0018 section 4.2),
locks it, and records the launch in the guard. `working_copy` copies the `.SDB` bytes (a hash-equal
copy), opens the copy, and records the present units with the server's own model id as evidence
only (ADR-0032 stays authoritative). Every write carries a fresh ledger `op_id` through to the
server; a repeated `op_id` is the server's `CONFLICT`. The error mapping is the session-path use
of spec 0018 section 4.8, owned by `_errors`.
"""

import hashlib
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn

from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import IdSource, Timestamp

from eng_harness.adapters._errors import ErrorReply
from eng_harness.adapters.sap2000_mcp._errors import SapErrorMapper, parse_sap_error_reply
from eng_harness.servers import CallEffect
from eng_harness.servers._guard import ProcessGuard, Sessions, StartedInstance
from eng_harness.servers._hostlock import HostLocks
from eng_harness.servers._procinfo import ProcessIdentity, ProcessInspector
from eng_harness.servers._session import reply_body

__all__ = [
    "OpenedInstance",
    "SapMcpSession",
    "WorkingCopy",
]

_ROLE = "main"  # spec 0018 section 4.1: the single topology serves every harness class on one role
_PROGRAM = "SAP2000"  # the host-program name the machine lock and the guard record (spec 0018 section 4.2)
_EXE = "SAP2000.exe"  # the image name that identifies a SAP2000 instance (spec 0018 section 4.1)

_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class OpenedInstance:
    """A host instance this run launched, as the guard journals it."""

    instance_id: str
    pid: int
    started_at: str
    observed_at: Timestamp
    exe_name: str
    session: int
    visible: bool


@dataclass(frozen=True)
class WorkingCopy:
    """A hash-equal `.SDB` copy open on the launched instance: its units and the server's own model id."""

    path: Path
    instance: OpenedInstance
    units: str
    server_model_id: str


class SapMcpSession:
    """Launch, open, save and restore on the single main role (spec 0018 4.2, AC6 to AC8)."""

    def __init__(
        self, *, sessions: Sessions, guard: ProcessGuard, inspector: ProcessInspector, locks: HostLocks,
        ids: IdSource, server: str = "sap2000", visible: bool = False,
    ) -> None:  # fmt: skip
        self._sessions, self._guard, self._inspector, self._locks, self._ids = sessions, guard, inspector, locks, ids
        self._server, self._visible = server, visible  # every launch of the run is shown or hidden alike

    def owns(self, instance: OpenedInstance) -> bool:
        """Whether the role still holds the launch the instance was recorded with."""
        return self._sessions.role_session(self._server, _ROLE) == instance.session

    def alive(self, instance: OpenedInstance) -> bool:
        """Whether pid and start time still match a running host process."""
        return self._inspector.alive(ProcessIdentity(instance.pid, instance.started_at, instance.exe_name))

    async def launch(self, observed_at: Timestamp) -> OpenedInstance:
        """Bind the server's instance: read its pid, confirm it through the inspector, lock and record it.

        Lane 9b: the real server launches its host at bind, before serving (the preflight has usually
        started it already), so the pid is already running when this reads it; confirming the named
        pid itself, not a before/after diff, is what spec 0018 section 4.2 prescribes.
        """
        pid = _bound_pid(await self._call("sap_get_server_info", {}, CallEffect.READ))
        found = self._inspector.identity(pid)
        if found is None or found.exe_name.casefold() != _EXE.casefold():
            raise ContractError(
                ErrorCode.CONFLICT, f"launched instance not identified: pid {pid} is not a running SAP2000"
            )
        self._locks.acquire(_PROGRAM, found)
        self._guard.record_launch(self._sessions, found, visible=self._visible, server=self._server, role=_ROLE)
        return OpenedInstance(
            self._ids.new_ulid(), found.pid, found.started_at, observed_at, found.exe_name,
            self._sessions.role_session(self._server, _ROLE), self._visible,
        )  # fmt: skip

    async def open_model(self, path: Path, instance: OpenedInstance | None, observed_at: Timestamp) -> OpenedInstance:
        """Open `path` on the owned live instance, else launch and open there (an attached instance is refused)."""
        if instance is None or not (self.owns(instance) and self.alive(instance)):
            instance = await self.launch(observed_at)
        await self._call(
            "sap_open_model",
            {"op_id": self._ids.new_ulid(), "path": str(path), "confirm": True},
            CallEffect.WRITE,
        )
        return instance

    async def working_copy(self, source: Path, folder: Path, observed_at: Timestamp) -> WorkingCopy:
        """Copy the `.SDB` bytes, open the copy on the launched instance, and record its units (AC6)."""
        dest = _copied(source, folder, self._ids)
        opened = await self.open_model(dest, None, observed_at)
        status = await self._call("sap_get_model_status", {}, CallEffect.READ)
        units = _required_str(status, "current_units", self._ids)
        model_id = _required_str(status, "model_id", self._ids)
        return WorkingCopy(dest, opened, units, model_id)

    async def restore(
        self, copy_path: Path, saved_sha256: str, instance: OpenedInstance | None, observed_at: Timestamp
    ) -> OpenedInstance:
        """Reopen the working-copy path on the launched instance (AC7); a changed file is refused first."""
        if hashlib.sha256(copy_path.read_bytes()).hexdigest() != saved_sha256:
            raise ContractError(ErrorCode.CONFLICT, "the saved file's hash differs from the record")
        return await self.open_model(copy_path, instance, observed_at)

    async def save(self) -> dict[str, Any]:
        """Save the bound model with a fresh ledger `op_id` passed through (AC8)."""
        op_id = self._ids.new_ulid()
        body = await self._envelope("sap_save_model", {"op_id": op_id, "confirm": True}, CallEffect.WRITE, op_id=op_id)
        return _section(body, tool="sap_save_model", name="data", ids=self._ids)

    async def close(self, instances: list[StartedInstance]) -> None:
        """End only started instances: hidden ones are ended, visible ones are left open and listed (AC7)."""
        await self._guard.close_started(self._sessions, instances)

    async def _call(
        self, tool: str, arguments: Mapping[str, Any], effect: CallEffect, *, op_id: str = ""
    ) -> dict[str, Any]:
        """The `data` section of a tool reply; the error mapping raises first (spec 0018 section 4.8)."""
        return _section(
            await self._envelope(tool, arguments, effect, op_id=op_id), tool=tool, name="data", ids=self._ids
        )

    async def _envelope(
        self, tool: str, arguments: Mapping[str, Any], effect: CallEffect, *, op_id: str = ""
    ) -> dict[str, Any]:
        """The whole reply envelope of `tool`; an error reply raises the mapped `ContractError`."""
        result = await self._sessions.call(self._server, _ROLE, tool, arguments, effect)
        if (reply := parse_sap_error_reply(result.model_dump(by_alias=True, mode="json"))) is not None:
            self._fail(tool, effect, reply, op_id)
        body = reply_body(result)
        if not isinstance(body, dict):
            raise ContractError(
                ErrorCode.INTERNAL, f"{tool} gave no usable reply",
                incident_id=self._ids.new_ulid(),
            )  # fmt: skip
        return body

    def _fail(self, tool: str, effect: CallEffect, reply: ErrorReply, op_id: str) -> NoReturn:
        detail = SapErrorMapper(self._ids).map(reply, effect=effect, tool=tool, op_id=op_id)
        names = ("incident_id", "host_code", "host_method", "precondition", "hint", "field", "op_id")
        extra = {name: getattr(detail, name) for name in names if getattr(detail, name) is not None}
        raise ContractError(detail.code, detail.message, retryable=detail.retryable, **extra)


def _section(body: Mapping[str, Any], *, tool: str, name: str, ids: IdSource) -> dict[str, Any]:
    """The `name` section of a reply envelope; `INTERNAL` when the reply carries none."""
    section = body.get(name)
    if not isinstance(section, dict):
        raise ContractError(
            ErrorCode.INTERNAL, f"{tool} gave no usable {name}",
            incident_id=ids.new_ulid(),
        )  # fmt: skip
    return section


def _bound_pid(info: Mapping[str, Any]) -> int:
    """The one bound pid of `sap_get_server_info`; `CONFLICT` unless exactly one integer pid is bound."""
    running = info.get("running_instances")
    if not isinstance(running, list) or len(running) != 1:
        raise ContractError(ErrorCode.CONFLICT, "launched instance not identified: no single bound instance")
    pid = running[0].get("pid") if isinstance(running[0], dict) else None
    if not isinstance(pid, int) or isinstance(pid, bool):
        raise ContractError(ErrorCode.CONFLICT, "launched instance not identified: the bound pid is unusable")
    return pid


def _required_str(data: Mapping[str, Any], field: str, ids: IdSource) -> str:
    """The non-empty string `field` of a status reply; `INTERNAL` when the reply carries none."""
    value = data.get(field)
    if not isinstance(value, str) or not value:
        raise ContractError(
            ErrorCode.INTERNAL, f"sap_get_model_status gave no usable {field}", incident_id=ids.new_ulid()
        )
    return value


def _copied(source: Path, folder: Path, ids: IdSource) -> Path:
    """Copy the model bytes to `folder`; the copy is hash-equal or the copy is removed (`CONFLICT` if it exists)."""
    data = source.read_bytes()
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / source.name
    if dest.exists():
        raise ContractError(ErrorCode.CONFLICT, "the working copy already exists")
    dest.write_bytes(data)
    if hashlib.sha256(dest.read_bytes()).hexdigest() != hashlib.sha256(data).hexdigest():
        dest.unlink()
        raise ContractError(ErrorCode.INTERNAL, "the working copy differs from the source", incident_id=ids.new_ulid())
    return dest
