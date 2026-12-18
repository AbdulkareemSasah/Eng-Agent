"""SAFE launch, open, save and restore on the single main role (plan 0017 T3; spec 0017 4.2, AC5 to AC8).

One server process drives one SAFE instance for its whole life: no tool takes a `target`, so the
session learns the bound pid from `safe_get_server_info`, confirms it by before/after snapshot,
locks it, and records the launch in the guard. `working_copy` copies the `.FDB` bytes (a hash-equal
copy), opens the copy, and records the present units with the server's own model id as evidence
only (ADR-0032 stays authoritative). Every write carries a fresh ledger `op_id` through to the
server; a repeated `op_id` is the server's `CONFLICT`. The error mapping below is the session-path
subset of spec 0017 section 4.7; the full adapter table lands in `_errors.py` (plan 0017 T5).
"""

import hashlib
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn

from eng_contract.errors import ContractError, ErrorCode, ErrorDetail, Precondition
from eng_contract.ids import IdSource, Timestamp
from eng_contract.mcp import extract_raw_reply
from pydantic import JsonValue

from eng_harness.adapters._errors import ErrorReply
from eng_harness.servers import CallEffect
from eng_harness.servers._guard import ProcessGuard, Sessions, StartedInstance
from eng_harness.servers._hostlock import HostLocks
from eng_harness.servers._procinfo import ProcessIdentity, ProcessInspector
from eng_harness.servers._session import reply_body

__all__ = [
    "OpenedInstance",
    "SafeErrorMapper",
    "SafeMcpSession",
    "WorkingCopy",
    "parse_safe_error_reply",
]

_ROLE = "main"  # spec 0017 section 4.1: the single topology serves every harness class on one role
_PROGRAM = "SAFE"  # the host-program name the machine lock and the guard record (spec 0017 section 4.2)
_EXE = "SAFE.exe"  # the image name that identifies a SAFE instance (spec 0017 section 4.1)

_LOG = logging.getLogger(__name__)

_ERROR_TABLE: dict[str, ErrorCode] = {
    "INVALID_ARGUMENT": ErrorCode.INVALID_ARGUMENT,
    "OUT_OF_RANGE": ErrorCode.OUT_OF_RANGE,
    "UNIT_MISMATCH": ErrorCode.UNIT_MISMATCH,
    "NOT_FOUND": ErrorCode.NOT_FOUND,
    "CONFLICT": ErrorCode.CONFLICT,
    "CONFIRMATION_REQUIRED": ErrorCode.CONFIRMATION_REQUIRED,
    "LIMIT_EXCEEDED": ErrorCode.LIMIT_EXCEEDED,
    "HOST_NOT_CONNECTED": ErrorCode.HOST_NOT_CONNECTED,
    "HOST_BUSY": ErrorCode.HOST_BUSY,
    "HOST_WEDGED": ErrorCode.HOST_WEDGED,
    "HOST_LOCKED": ErrorCode.HOST_LOCKED,
    "HOST_ERROR": ErrorCode.HOST_ERROR,
    "TIMEOUT_NO_EFFECT": ErrorCode.TIMEOUT_NO_EFFECT,
    "TIMEOUT_UNKNOWN_OUTCOME": ErrorCode.TIMEOUT_UNKNOWN_OUTCOME,
    "NOT_SUPPORTED_BY_VERSION": ErrorCode.NOT_SUPPORTED_BY_VERSION,
    "INTERNAL": ErrorCode.INTERNAL,
}
"""Server code to contract code; `PRECONDITION_FAILED` is decided on its precondition below (spec 0017 4.7)."""

_CONTRACT_PRECONDITIONS: dict[str, Precondition] = {
    "model_open": Precondition.model_open,
    "model_saved": Precondition.model_saved,
    "analysis_current": Precondition.analysis_current,
    "units_verified": Precondition.units_verified,
    "local_workspace": Precondition.local_workspace,
}
"""Preconditions the contract names: passed through on `PRECONDITION_FAILED` (spec 0017 4.7)."""

_MAX = 200  # ErrorDetail.host_code and host_method limit


def parse_safe_error_reply(result: Mapping[str, Any]) -> ErrorReply | None:
    """The error of a safe-mcp tool result, or `None` when it is not an `isError` result.

    The server serializes the failure envelope (`{"ok": false, "error": {...}}`) as the text block, so
    the shared parser (which reads the top level) cannot see it: the `error` object is unwrapped here
    and its `precondition`, `hint`, `field`, `op_id`, `host_code`, `host_method`, `retryable`,
    `expected` and `received` are kept in `data` (lane 12; `expected` is wrapped as an object, the
    shape the contract requires).
    """
    raw = extract_raw_reply(result)
    if not raw.is_error:
        return None
    body = raw.json_texts[0] if len(raw.json_texts) == 1 else None
    error = body.get("error") if isinstance(body, dict) else None
    if not isinstance(error, dict):
        return ErrorReply(code=None, message="\n".join(raw.texts), data={})
    data: dict[str, JsonValue] = {}
    for name in ("precondition", "hint", "field", "op_id"):
        value = error.get(name)
        if isinstance(value, str) and value:
            data[name] = value
    host_code = error.get("host_code")
    if isinstance(host_code, str) and host_code:
        data["host_code"] = host_code
    elif isinstance(host_code, int) and not isinstance(host_code, bool):
        data["host_code"] = str(host_code)
    host_method = error.get("host_method")
    if isinstance(host_method, str) and host_method:
        data["host_method"] = host_method
    retryable = error.get("retryable")
    if isinstance(retryable, bool):
        data["retryable"] = retryable
    expected = error.get("expected")
    if isinstance(expected, dict):
        data["expected"] = expected  # a JSON object from the wire
    elif expected is not None and isinstance(expected, str | int | float | bool | list):
        data["expected"] = {"value": expected}
    received = error.get("received")
    if received is not None and isinstance(received, str | int | float | bool | list | dict):
        data["received"] = received
    code = error.get("code")
    message = error.get("message")
    return ErrorReply(
        code=code if isinstance(code, str) and code else None,
        message=message if isinstance(message, str) else "",
        data=data,
    )


class SafeErrorMapper:
    """Maps safe-mcp error replies by the session-path subset of spec 0017 section 4.7."""

    def __init__(self, ids: IdSource) -> None:
        """`ids` gives the incident id of an `INTERNAL` error."""
        self._ids = ids

    def map(self, reply: ErrorReply, *, effect: CallEffect, tool: str, op_id: str) -> ErrorDetail:
        """The contract error for `reply`; the original code and message stay in the message (2000 characters)."""
        del effect  # the server pre-splits timeouts and outcomes; the effect does not change the mapping
        shown = f"{reply.code or 'no code'}: {reply.message}"[:1990]
        data = reply.data
        extra: dict[str, Any] = {}
        code: ErrorCode
        precondition = data.get("precondition")
        precondition = precondition if isinstance(precondition, str) and precondition else None
        if reply.code == "PRECONDITION_FAILED" and precondition == "model_unlocked":
            code = ErrorCode.HOST_LOCKED  # interim; PRECONDITION_FAILED after the eng-contract minor
        elif reply.code == "PRECONDITION_FAILED" and precondition == "host_owned":
            code = ErrorCode.CONFLICT  # interim; PRECONDITION_FAILED after the eng-contract minor
        elif reply.code == "PRECONDITION_FAILED" and precondition == "model_path_ascii":
            code = ErrorCode.INVALID_ARGUMENT  # interim; PRECONDITION_FAILED after the eng-contract minor
            extra["field"] = "model"
        elif reply.code == "PRECONDITION_FAILED" and precondition == "host_visible":
            # Spec 0017 section 4.7: unreachable with the v1 allowlist; an incident id follows.
            code = ErrorCode.INTERNAL
        elif reply.code == "PRECONDITION_FAILED" and precondition in _CONTRACT_PRECONDITIONS:
            code = ErrorCode.PRECONDITION_FAILED
            if precondition is not None:
                extra["precondition"] = _CONTRACT_PRECONDITIONS[precondition]
        elif (row := _ERROR_TABLE.get(reply.code or "")) is not None:
            code = row
        else:
            code = ErrorCode.INTERNAL
        if code is ErrorCode.TIMEOUT_UNKNOWN_OUTCOME:
            extra["op_id"] = op_id
        if code is ErrorCode.INTERNAL:
            extra["incident_id"] = self._ids.new_ulid()
            _LOG.error("unmapped host error", extra={"incident_id": extra["incident_id"], "tool": tool})
        hint = data.get("hint")
        if isinstance(hint, str) and hint:
            extra["hint"] = hint
        if "field" not in extra:
            field = data.get("field")
            if isinstance(field, str) and field:
                extra["field"] = field
        if code is ErrorCode.HOST_ERROR and "host_code" not in extra:
            host_code = data.get("host_code")
            if isinstance(host_code, str) and host_code:
                extra["host_code"] = host_code[:_MAX]
            host_method = data.get("host_method")
            if isinstance(host_method, str) and host_method:
                extra["host_method"] = host_method[:_MAX]
        expected = data.get("expected")
        if isinstance(expected, dict):
            extra["expected"] = expected
        if "received" in data:
            extra["received"] = data["received"]
        # HOST_ERROR is the contract's `depends` code: the server decides (transient COM codes can be
        # retryable), so its flag passes through when present; every other code takes the contract rule.
        server_retryable = data.get("retryable")
        if code is ErrorCode.HOST_ERROR and isinstance(server_retryable, bool):
            retryable: bool | None = server_retryable
        elif code is ErrorCode.HOST_ERROR:
            retryable = False
        else:
            retryable = None
        return ContractError(code, shown, retryable=retryable, **extra).detail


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
    """A hash-equal `.FDB` copy open on the launched instance: its units and the server's own model id."""

    path: Path
    instance: OpenedInstance
    units: str
    server_model_id: str


class SafeMcpSession:
    """Launch, open, save and restore on the single main role (spec 0017 4.2, AC6 to AC8)."""

    def __init__(
        self, *, sessions: Sessions, guard: ProcessGuard, inspector: ProcessInspector, locks: HostLocks,
        ids: IdSource, server: str = "safe", visible: bool = False,
    ) -> None:  # fmt: skip
        self._sessions, self._guard, self._inspector, self._locks, self._ids = sessions, guard, inspector, locks, ids
        self._server, self._visible = server, visible  # every launch of the run is shown or hidden alike

    def owns(self, instance: OpenedInstance) -> bool:
        """Whether the role still holds the launch the instance was recorded with."""
        return self._sessions.role_session(self._server, _ROLE) == instance.session

    def alive(self, instance: OpenedInstance) -> bool:
        """Whether pid and start time still match a running host process."""
        return self._inspector.alive(ProcessIdentity(instance.pid, instance.started_at, instance.exe_name))

    def _role_started_at(self) -> str | None:
        """The start time of this run's server role process, or None when the sessions cannot name it."""
        started_at = getattr(self._sessions, "role_started_at", None)
        return started_at(self._server, _ROLE) if callable(started_at) else None

    async def launch(self, observed_at: Timestamp) -> OpenedInstance:
        """Bind the server's instance: snapshot, read its pid, confirm it, lock it, record the launch.

        The instance the server names is normally the one new process of the snapshot diff; when the
        server check has already started the server (and with it the instance) before the first launch,
        no process is new and the named instance still running at the second snapshot is bound instead --
        but only when it started at or after this run's server role process, so an instance the engineer
        opened by hand before the run is refused, never adopted.
        """
        before = self._guard.snapshot()
        pid = _bound_pid(await self._call("safe_get_server_info", {}, CallEffect.READ))
        after = self._guard.snapshot()
        fresh = [entry for entry in after if entry not in before]
        if len(fresh) == 1 and fresh[0].pid == pid:
            found = fresh[0]
        elif (
            not fresh
            and (since := self._role_started_at()) is not None
            and (held := [entry for entry in after if entry.pid == pid and _at_or_after(entry.started_at, since)])
        ):
            found = held[0]
        else:
            raise ContractError(ErrorCode.CONFLICT, f"launched instance not identified: {len(fresh)} new, pid {pid}")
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
        await self._call("safe_open_model", {"op_id": self._ids.new_ulid(), "path": str(path)}, CallEffect.WRITE)
        return instance

    async def working_copy(
        self, source: Path, folder: Path, observed_at: Timestamp, instance: OpenedInstance | None = None
    ) -> WorkingCopy:
        """Copy the `.FDB` bytes, open the copy on the launched instance, and record its units (AC6)."""
        dest = _copied(source, folder, self._ids)
        opened = await self.open_model(dest, instance, observed_at)
        status = await self._call("safe_get_model_status", {}, CallEffect.READ)
        units = _required_str(status, "present_units", self._ids)
        model_id = _required_str(status, "model_id", self._ids)
        return WorkingCopy(dest, opened, units, model_id)

    async def restore(
        self, copy_path: Path, saved_sha256: str, instance: OpenedInstance | None, observed_at: Timestamp
    ) -> OpenedInstance:
        """Reopen the working-copy path on the launched instance (AC7); a changed file is refused first."""
        if hashlib.sha256(copy_path.read_bytes()).hexdigest() != saved_sha256:
            raise ContractError(ErrorCode.CONFLICT, "the saved file's hash differs from the record")
        return await self.open_model(copy_path, instance, observed_at)

    async def reopen(self, instance: OpenedInstance, copy_path: Path, saved_sha256: str) -> OpenedInstance:
        """Reopen the working-copy path on an already-bound instance this session does not own (lane 17).

        A fresh port on a resume reloads the instance record its predecessor persisted; when that
        host still lives, the restore reopens the copy on it directly instead of launching anew
        (the launch identification would refuse the not-new pid). A changed file is refused first.
        """
        if hashlib.sha256(copy_path.read_bytes()).hexdigest() != saved_sha256:
            raise ContractError(ErrorCode.CONFLICT, "the saved file's hash differs from the record")
        await self._call("safe_open_model", {"op_id": self._ids.new_ulid(), "path": str(copy_path)}, CallEffect.WRITE)
        return instance

    async def save(self) -> dict[str, Any]:
        """Save the bound model with a fresh ledger `op_id` passed through (AC8)."""
        op_id = self._ids.new_ulid()
        body = await self._envelope("safe_save_model", {"op_id": op_id, "confirm": True}, CallEffect.WRITE, op_id=op_id)
        return _section(body, tool="safe_save_model", name="summary", ids=self._ids)

    async def close(self, instances: list[StartedInstance]) -> None:
        """End only started instances: hidden ones are ended, visible ones are left open and listed (AC7)."""
        await self._guard.close_started(self._sessions, instances)

    async def _call(
        self, tool: str, arguments: Mapping[str, Any], effect: CallEffect, *, op_id: str = ""
    ) -> dict[str, Any]:
        """The `data` section of a tool reply; the error mapping raises first (spec 0017 section 4.7)."""
        return _section(
            await self._envelope(tool, arguments, effect, op_id=op_id), tool=tool, name="data", ids=self._ids
        )

    async def _envelope(
        self, tool: str, arguments: Mapping[str, Any], effect: CallEffect, *, op_id: str = ""
    ) -> dict[str, Any]:
        """The whole reply envelope of `tool`; an error reply raises the mapped `ContractError`."""
        result = await self._sessions.call(self._server, _ROLE, tool, arguments, effect)
        if (reply := parse_safe_error_reply(result.model_dump(by_alias=True, mode="json"))) is not None:
            self._fail(tool, effect, reply, op_id)
        body = reply_body(result)
        if not isinstance(body, dict):
            raise ContractError(
                ErrorCode.INTERNAL, f"{tool} gave no usable reply",
                incident_id=self._ids.new_ulid(),
            )  # fmt: skip
        return body

    def _fail(self, tool: str, effect: CallEffect, reply: ErrorReply, op_id: str) -> NoReturn:
        detail = SafeErrorMapper(self._ids).map(reply, effect=effect, tool=tool, op_id=op_id)
        names = (
            "incident_id",
            "host_code",
            "host_method",
            "precondition",
            "hint",
            "field",
            "op_id",
            "expected",
            "received",
        )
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
    """The one bound pid of `safe_get_server_info`; `CONFLICT` unless exactly one positive pid is bound.

    The real server reports `pid: 0` when no pid is known (lane 12, review section 8); 0 is not a
    process id, so it is unusable like any other non-integer.
    """
    running = info.get("running_instances")
    if not isinstance(running, list) or len(running) != 1:
        raise ContractError(ErrorCode.CONFLICT, "launched instance not identified: no single bound instance")
    pid = running[0].get("pid") if isinstance(running[0], dict) else None
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        raise ContractError(ErrorCode.CONFLICT, "launched instance not identified: the bound pid is unusable")
    return pid


def _at_or_after(started_at: str, since: str) -> bool:
    """Whether a process start time is at or after `since` (the server role process's start).

    Start times are opaque strings, but both sides come from a platform inspector in production --
    a Windows FILETIME decimal or a POSIX `<boot>:<ticks>` -- so known shapes compare numerically.
    Any other stamp (a fake inspector's) falls back to string order.
    """
    stamp, boundary = _start_key(started_at), _start_key(since)
    if stamp is not None and boundary is not None:
        return stamp >= boundary
    return started_at >= since


def _start_key(value: str) -> tuple[str, int] | None:
    """The comparable key of a known start-time shape, or None for any other opaque stamp."""
    text = value.strip()
    if text.isdigit():
        return "", int(text)
    prefix, separator, tail = text.rpartition(":")
    if separator and tail.isdigit():
        return prefix, int(tail)
    return None


def _required_str(data: Mapping[str, Any], field: str, ids: IdSource) -> str:
    """The non-empty string `field` of a status reply; `INTERNAL` when the reply carries none."""
    value = data.get(field)
    if not isinstance(value, str) or not value:
        raise ContractError(
            ErrorCode.INTERNAL, f"safe_get_model_status gave no usable {field}", incident_id=ids.new_ulid()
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
