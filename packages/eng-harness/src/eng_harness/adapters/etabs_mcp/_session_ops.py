"""ETABS session lifecycle and HostPort file operations (plan 0016 T3; spec 0016 sections 4.3, 4.4).

Purpose: identify the host instance this run drives (launch record plus process-inspector
confirmation, or attach by pid), lock it, open working copies of `.EDB` models on it, save with
the results-survival flag, restore saved files, and close only launched instances by stopping
their server. The server binds one instance at startup and no call carries a `target`, so every
tool acts on the bound instance (spec 0016 section 4.3). Crash, timeout and backstop recovery is
the `ServerManager`'s (0002 section 4.5.6): after the first launch the role's arguments are
rewritten to `--host-mode attach --host-instance <pid>`, so every restart re-attaches to the
recorded pid instead of launching a second instance (AC6); the wedge rules come free with it.

`check_model` and the model-state kinds are wired by plan 0016 T4: the port delegates both to an
injected `EtabsModelReader`, whose default answers the loaded flag and identity from the status.
`_session_ops` never calls `ServerManager.bind_instance`: there is no attach tool on this server,
and binding would arm the restart re-attach to the CSI `csi_attach` tool, which the etabs-mcp
server does not serve.

Units: paths (Windows backslash-absolute on the wire, V-19), seconds for timeouts, unit-suffixed
server fields are read, never converted, here. Errors: `ContractError` mapped through
`EtabsErrorMapper` (spec 0016 section 4.8); `CONFLICT` for zero or several launch candidates, an
unusable record, or a hash mismatch on restore.
"""

import hashlib
import json
import logging
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Protocol

import anyio
from eng_contract.envelope import Envelope
from eng_contract.errors import ContractError, ErrorCode, ErrorDetail
from eng_contract.ids import Clock, IdSource, Timestamp
from pydantic import JsonValue

from eng_harness.adapters._errors import ErrorReply
from eng_harness.adapters._identity import IdentityStore
from eng_harness.adapters.csi import products
from eng_harness.adapters.etabs_mcp import etabs_mcp_allowlist
from eng_harness.adapters.etabs_mcp._errors import EtabsErrorMapper, parse_etabs_error_reply
from eng_harness.adapters.etabs_mcp._state import EtabsStateReader, HostCall
from eng_harness.errors import ToolFailed
from eng_harness.ports import HostInstance, HostLease, HostModelState, SavedModel, ServerCheck, UnitsState
from eng_harness.servers import CallEffect, ConfigError, ServerConfig, ServerManager, ServersConfig
from eng_harness.servers._buildcheck import BuildExpectation
from eng_harness.servers._hostlock import HostLocks
from eng_harness.servers._left_open import update_left_open
from eng_harness.servers._procinfo import ProcessIdentity, ProcessInspector
from eng_harness.servers._session import reply_body

__all__ = [
    "EtabsHostPort",
    "EtabsInstanceRecord",
    "EtabsModelReader",
    "EtabsSession",
    "attach_pid",
    "content_fingerprint_enabled",
    "envelope_data",
    "etabs_build_expectation",
    "etabs_read_call",
    "host_mode",
    "instance_records_path",
    "keep_host_on_exit",
    "read_instance_records",
    "route_model_file",
    "server_workspace",
]

logger = logging.getLogger(__name__)

_ROLE = "main"  # spec 0016 section 4.2: the single topology serves every class on one role
_PROGRAM = "etabs"  # the harness program key guards and locks use (the image stays ETABS.exe)
_EXE = "ETABS.exe"  # the image name that identifies an ETABS instance (spec 0016 section 4.3)
_STATUS_TOOL = "etabs_get_server_info"  # the build check reads this instead of csi_status (T3 preflight)
_MODEL_STATUS_TOOL = "etabs_get_model_status"
_STOP_WAIT_S = 10.0  # seconds to wait for a stopped server to exit; a software setting
_LAUNCH_CONFLICT = "launched instance not identified"  # zero or several candidates, or an unusable record


def _flag_value(args: Sequence[str], flag: str) -> str | None:
    """The value of `--flag value` or `--flag=value` in server `args`; `None` when absent or bare."""
    for index, arg in enumerate(args):
        if arg == flag and index + 1 < len(args) and not args[index + 1].startswith("--"):
            return args[index + 1]
        if arg.startswith(flag + "="):
            return arg.partition("=")[2]
    return None


def _flag_present(args: Sequence[str], flag: str) -> bool:
    """Whether server `args` carry the bare boolean `flag`."""
    return flag in args


def host_mode(args: Sequence[str]) -> str:
    """`launch` with `--host-mode launch`, else `attach` (the server default, spec 0016 section 4.3)."""
    return "launch" if _flag_value(args, "--host-mode") == "launch" else "attach"


def attach_pid(args: Sequence[str]) -> int | None:
    """The `--host-instance` pid, or `None` when absent, bare or not an integer."""
    value = _flag_value(args, "--host-instance")
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def keep_host_on_exit(args: Sequence[str]) -> bool:
    """Whether `--keep-host-on-exit` is set (a visible launch is reported left running, never closed)."""
    return _flag_present(args, "--keep-host-on-exit")


def content_fingerprint_enabled(section: ServerConfig, *, visible: bool = False) -> bool:
    """Whether model states carry the T4 content fingerprint for this etabs-mcp section (lane 18 F1).

    The explicit `content_fingerprint` setting wins. Unset, it is on when the instance is visible or
    attached — attach mode (the server default), a visible launch (`--keep-host-on-exit`, the flag the
    launched slot's `visible` uses) or the run's visible option — and off for a hidden launch, whose
    instance nobody sees and whose model therefore cannot be edited by hand between steps.
    """
    if section.content_fingerprint is not None:
        return section.content_fingerprint
    args = section.args
    return host_mode(args) == "attach" or keep_host_on_exit(args) or visible


def server_workspace(args: Sequence[str]) -> Path | None:
    """The `--workspace` holding the server's instance record, or `None` when the section omits it."""
    value = _flag_value(args, "--workspace")
    return None if value is None else Path(value)


def _windows_path(path: Path) -> str:
    """The model path for the wire: backslash-absolute where ETABS reads it, native elsewhere.

    V-19 (a forward-slash absolute path read as relative on ETABS 22.7.0) is a behavior of the
    Windows host; off Windows only the fake reads the path, and it takes the native form.
    """
    text = str(path)
    return text.replace("/", "\\") if os.name == "nt" else text


def route_model_file(config: ServersConfig, path: str | Path) -> str | None:
    """The server section a model file routes to (AC20): `.EDB` goes to the `etabs-mcp` section.

    Returns the section name, or `None` when the suffix is not `.EDB` (the CSI adapter keeps SAFE
    and SAP2000) or no `etabs-mcp` section exists. Raises `ConfigError` when several `etabs-mcp`
    sections would bind two instances.
    """
    try:
        found = products.product_of_model(str(path))
    except ContractError:
        return None
    if found is not products.profile("ETABS"):
        return None
    names = [name for name, section in config.servers.items() if section.adapter == "etabs-mcp"]
    if not names:
        return None
    if len(names) > 1:
        raise ConfigError("servers", "several etabs-mcp server sections would bind two instances")
    return names[0]


def etabs_build_expectation() -> BuildExpectation:
    """What the build check compares a started etabs-mcp server with (AC2).

    The allowlist's expectation, with the status tool replaced: the server has no `csi_status`,
    so the check reads `etabs_get_server_info` (a JSON object) instead. The status flags and
    bridge checks do not apply to it.
    """
    return replace(etabs_mcp_allowlist().build_expectation(), status_tool=_STATUS_TOOL)


@dataclass(frozen=True)
class EtabsInstanceRecord:
    """One launched-instance record of the server's registry (`<workspace>/.eng/state/instances.json`).

    Field names mirror the server's `LaunchedInstanceRecord` (`safety/lock.py`); only what the
    harness reads is kept. `host_created_at` is the OS creation time (Windows FILETIME) the
    server captured at launch, or `None` when it did not.
    """

    host_pid: int
    server_pid: int
    launched_at: str = ""
    host_created_at: int | None = None
    exe_path: str = ""


def instance_records_path(workspace: Path) -> Path:
    """Path of the server's ownership registry (`safety/lock.py: InstanceRegistry.path`)."""
    return workspace / ".eng" / "state" / "instances.json"


def _optional_int(value: Any) -> int | None:
    """`value` as an int, or `None` when it is not one (booleans are never pids or timestamps)."""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _required_int(value: Any) -> int:
    """`value` as an int; `ValueError` for anything else (booleans are never pids)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"not an integer: {value!r}")
    return value


def read_instance_records(workspace: Path) -> list[EtabsInstanceRecord]:
    """The server's launched-instance records; `[]` when the file is missing or unreadable.

    Malformed entries are skipped, mirroring the server's `list_launched` leniency: the harness
    never adopts a record it cannot fully attribute.
    """
    path = instance_records_path(workspace)
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return []
    if not isinstance(raw, dict):
        return []
    items = raw.get("instances")
    if not isinstance(items, list):
        return []
    records: list[EtabsInstanceRecord] = []
    for entry in items:
        if not isinstance(entry, dict):
            continue
        try:
            records.append(
                EtabsInstanceRecord(
                    host_pid=_required_int(entry["host_pid"]),
                    server_pid=_required_int(entry["server_pid"]),
                    launched_at=str(entry.get("launched_at", "")),
                    host_created_at=_optional_int(entry.get("host_created_at")),
                    exe_path=str(entry.get("exe_path", "")),
                )
            )
        except KeyError, TypeError, ValueError:
            continue
    return records


def envelope_data(body: Mapping[str, Any], tool: str) -> dict[str, Any]:
    """The `data` object of a success envelope; `HOST_ERROR` (`UNEXPECTED_REPLY`) without one."""
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, dict):
        raise ContractError(ErrorCode.HOST_ERROR, f"{tool} gave no usable reply", host_method=tool, retryable=False)
    return data


def _required_str(data: Mapping[str, Any], tool: str, key: str) -> str:
    """The string field `key` of a reply `data` object; `HOST_ERROR` (`UNEXPECTED_REPLY`) without it."""
    value = data.get(key)
    if not isinstance(value, str):
        raise ContractError(
            ErrorCode.HOST_ERROR,
            f"{tool} reply misses {key!r}",
            host_method=tool,
            retryable=False,
        )
    return value


def _merge_left_open(
    path: Path, mine: list[dict[str, JsonValue]], *, drop: set[tuple[Any, Any, str]] | None = None
) -> list[dict[str, JsonValue]] | None:
    """Update the shared left-open listing on disk with `mine` replacing this run's entries.

    Delegates to the common `servers._left_open.update_left_open` (the same logic
    `ProcessGuard.close_started` uses): other programs' valid rows stay, rows whose key
    is in `drop` are removed, a malformed/non-list/mixed listing is quarantined to a
    unique sibling backup with its exact bytes before an atomic replacement, and
    unreadable input or a failed backup never overwrites the listing (returns `None`,
    records retained separately when possible). Returns the written rows.
    """
    merged = update_left_open(path, mine, drop=drop or (), log=logger)
    return None if merged is None else [dict(row) for row in merged]


def _contract_error(detail: ErrorDetail) -> ContractError:
    """The `ContractError` for a mapped error detail, carrying every optional field it sets."""
    extra: dict[str, Any] = {}
    for name in ("incident_id", "host_code", "host_method", "precondition", "hint", "op_id"):
        value = getattr(detail, name)
        if value is not None:
            extra[name] = value
    return ContractError(detail.code, detail.message, retryable=detail.retryable, **extra)


def etabs_read_call(sessions: ServerManager, server: str, ids: IdSource) -> HostCall:
    """The dumped-result call `EtabsStateReader` reads through on the single role.

    Errors map as `EtabsSession.call_tool` maps them (spec 0016 section 4.8), so a fingerprint read
    fails the way the session's own reads fail.
    """

    async def call(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
        try:
            result = await sessions.call(server, _ROLE, tool, arguments, effect)
        except ToolFailed as error:
            raise _contract_error(error.detail) from error
        if result.is_error:
            dumped = result.model_dump(by_alias=True, mode="json")
            failure = parse_etabs_error_reply(dumped) or ErrorReply(
                code=None, message=f"{tool} failed", data={"host_method": tool}
            )
            raise _contract_error(EtabsErrorMapper(ids).map(failure, effect=effect, tool=tool, op_id=""))
        return result.model_dump(by_alias=True, mode="json")

    return call


def _sha_file(path: Path) -> str:
    """The SHA-256 of `path`; `NOT_FOUND` when the file is gone."""
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        raise ContractError(ErrorCode.NOT_FOUND, "the model file is not there", received=path.name) from None


@dataclass(frozen=True)
class _Slot:
    """One host instance this run drives: launched by it (`launched`), or attached to it.

    `session` is the role session counter at launch (launch ownership: a crash or reconnect ends
    it); `-1` for an attached instance, which is never owned. `observed_at` journals the instance;
    `started_at` guards against pid reuse.
    """

    instance_id: str
    pid: int
    started_at: str
    exe: str
    observed_at: Timestamp
    launched: bool
    session: int
    visible: bool

    @property
    def identity(self) -> ProcessIdentity:
        """The process identity the inspector compares."""
        return ProcessIdentity(self.pid, self.started_at, self.exe)

    @property
    def left_open_key(self) -> tuple[int, str, str]:
        """The shared left-open row key: `_left_entry` writes `_PROGRAM`, so the key carries it."""
        return (self.pid, self.started_at, _PROGRAM.casefold())


def _attach_args(args: Sequence[str], host_pid: int) -> tuple[str, ...]:
    """`args` with the instance flags replaced by an attach to `host_pid` (AC6).

    The rewritten server re-attaches on every restart instead of launching a second instance.
    Both `--flag value` and `--flag=value` spellings are replaced; every other flag is kept.
    """
    dropped = {"--host-mode", "--host-instance"}
    kept: list[str] = []
    skip_next = False
    for index, arg in enumerate(args):
        if skip_next:
            skip_next = False
            continue
        name, equals, _ = arg.partition("=")
        if name in dropped:
            if not equals and index + 1 < len(args) and not args[index + 1].startswith("--"):
                skip_next = True
            continue
        kept.append(arg)
    return (*kept, "--host-mode", "attach", "--host-instance", str(host_pid))


class EtabsSession:
    """Launch, attach and close of the etabs-mcp host instance (spec 0016 sections 4.3, 4.4).

    Launch identification reads the launched pid from the server's instance record for this
    server process and confirms pid, image and start time with the process inspector; zero or
    several candidates give `CONFLICT` and the instance is not adopted. The host lock is acquired
    before any host-instance call. Closing stops the server of a launched, still-owned instance;
    an attached instance is never closed, and a visible launch is reported left running.
    """

    def __init__(
        self,
        *,
        sessions: ServerManager,
        inspector: ProcessInspector,
        locks: HostLocks,
        ids: IdSource,
        clock: Clock,
        server: str,
        args: Sequence[str],
        workspace: Path | None,
        run_dir: Path,
        host_key: str,
    ) -> None:
        self._sessions = sessions
        self._inspector = inspector
        self._locks = locks
        self._ids = ids
        self._clock = clock
        self._server = server
        self._args = tuple(args)
        self._launch_args = tuple(args)
        self._workspace = workspace
        self._run_dir = run_dir
        self._host_key = host_key
        self._slots: dict[str, _Slot] = {}
        self._stopped: set[str] = set()
        self._left_open: dict[tuple[int, str, str], _Slot] = {}

    def session_epoch(self, host_key: str) -> int:
        """The counter that grows on timeout, crash, restart or reconnect of the host's servers."""
        return self._sessions.session_epoch(host_key)

    def slot(self, instance_id: str | None) -> _Slot | None:
        """The slot with `instance_id`, or `None`."""
        return self._slots.get(instance_id) if instance_id is not None else None

    def live_slot(self) -> _Slot | None:
        """The sole existing slot whose process still runs, or `None` when none or several run.

        Never launches or attaches.
        """
        live = [slot for slot in self._slots.values() if self.alive(slot)]
        return live[0] if len(live) == 1 else None

    def has_slots(self) -> bool:
        """Whether this session holds any slot, live or dead."""
        return bool(self._slots)

    def launched(self) -> list[_Slot]:
        """The instances this run launched, oldest first."""
        return [slot for slot in self._slots.values() if slot.launched]

    def alive(self, slot: _Slot) -> bool:
        """Whether the slot's pid and start time still match a running process."""
        return self._inspector.alive(slot.identity)

    async def call_tool(self, tool: str, arguments: Mapping[str, Any], effect: CallEffect) -> dict[str, Any]:
        """Call `tool` on the single role and return the success envelope's `data`.

        Raises:
            ContractError: The mapped server error (spec 0016 section 4.8); `ToolFailed` when the
                session itself was lost (the epoch grew, 0002 section 4.5.6).
        """
        result = await self._sessions.call(self._server, _ROLE, tool, dict(arguments), effect)
        if result.is_error:
            dumped = result.model_dump(by_alias=True, mode="json")
            failure = parse_etabs_error_reply(dumped) or ErrorReply(
                code=None, message=f"{tool} failed", data={"host_method": tool}
            )
            op_id = arguments.get("op_id")
            raise _contract_error(
                EtabsErrorMapper(self._ids).map(
                    failure, effect=effect, tool=tool, op_id=op_id if isinstance(op_id, str) else ""
                )
            )
        return envelope_data(reply_body(result) or {}, tool)

    async def status_data(self) -> dict[str, Any]:
        """The `data` of `etabs_get_model_status` (starting the server when it is down)."""
        return await self.call_tool(_MODEL_STATUS_TOOL, {}, CallEffect.READ)

    async def ensure(self) -> _Slot:
        """The bound slot: a live launched or attached instance, or a fresh launch/attach (AC4, AC6).

        Live slots win whatever the flags now say: after a launch the role args are rewritten to
        attach (AC6), so the mode alone cannot tell a re-entry from a first attach.
        """
        for slot in self._slots.values():
            if self.alive(slot):
                return slot
        if host_mode(self._args) == "attach":
            return await self._ensure_attached()
        await self.status_data()  # the server is up, so its instance record names this server process
        return await self._identify(self._live_pid())

    def _live_pid(self) -> int | None:
        """The pid of the running etabs-mcp server process, or `None` before its first start."""
        roles = getattr(self._sessions, "_roles", {})
        role = roles.get((self._server, _ROLE))
        pid = getattr(getattr(role, "live", None), "launched", None)
        pid = getattr(pid, "pid", None)
        return pid if isinstance(pid, int) else None

    def _role(self) -> Any:
        """The ServerManager role (its config is rewritten after launch and relaunch)."""
        roles = getattr(self._sessions, "_roles", {})
        role = roles.get((self._server, _ROLE))
        if role is None:
            raise ContractError(
                ErrorCode.INTERNAL,
                f"server {self._server!r} has no {_ROLE!r} role",
                incident_id=self._ids.new_ulid(),
            )
        return role

    async def preflight(self, min_builds: Mapping[str, str]) -> list[ServerCheck]:
        """Check the etabs-mcp server build (the engine stops the run when it fails)."""
        return await self._sessions.preflight(min_builds)

    def release_all(self) -> None:
        """Release every lock this session holds."""
        self._locks.release_all()

    async def _ensure_attached(self) -> _Slot:
        """Lock the configured pid and bind it; never recorded as started, never closed (AC4).

        `ensure` returns a live slot first, so this runs only when no live slot exists.
        """
        pid = attach_pid(self._args)
        if pid is None:
            raise ContractError(
                ErrorCode.HOST_NOT_CONNECTED, "attach mode needs --host-instance <pid> naming the instance"
            )
        identity = self._inspector.identity(pid)
        if identity is None:
            raise ContractError(ErrorCode.HOST_NOT_CONNECTED, f"no running process with pid {pid}")
        self._locks.acquire(_PROGRAM, identity)
        slot = _Slot(
            instance_id=self._ids.new_ulid(),
            pid=identity.pid,
            started_at=identity.started_at,
            exe=identity.exe_name,
            observed_at=self._clock.now(),
            launched=False,
            session=-1,
            visible=False,
        )
        self._slots[slot.instance_id] = slot
        return slot

    async def _identify(self, server_pid: int | None) -> _Slot:
        """Identify the launch from the server's instance record and confirm it (AC4).

        Raises:
            ContractError: `CONFLICT` for zero or several records of this server process, or a
                record whose pid is unknown, runs another program, or has a stale start time.
        """
        records = read_instance_records(self._workspace) if self._workspace is not None else []
        mine = [record for record in records if record.server_pid == server_pid]
        if len(mine) != 1:
            raise ContractError(
                ErrorCode.CONFLICT,
                f"{_LAUNCH_CONFLICT}: {len(mine)} candidates for server pid {server_pid}",
            )
        record = mine[0]
        identity = self._inspector.identity(record.host_pid)
        if identity is None or identity.exe_name.casefold() != _EXE.casefold():
            raise ContractError(ErrorCode.CONFLICT, f"{_LAUNCH_CONFLICT}: pid {record.host_pid}")
        if record.host_created_at is not None and str(record.host_created_at) != identity.started_at:
            raise ContractError(ErrorCode.CONFLICT, f"{_LAUNCH_CONFLICT}: pid {record.host_pid}")
        confirmed = ProcessIdentity(record.host_pid, identity.started_at, identity.exe_name)
        self._locks.acquire(_PROGRAM, confirmed)  # before any other call on the instance (spec 4.4.1)
        slot = _Slot(
            instance_id=self._ids.new_ulid(),
            pid=confirmed.pid,
            started_at=confirmed.started_at,
            exe=confirmed.exe_name,
            observed_at=self._clock.now(),
            launched=True,
            session=self._sessions.role_session(self._server, _ROLE),
            visible=keep_host_on_exit(self._args),
        )
        self._slots[slot.instance_id] = slot
        self._rewrite_attach_args(confirmed.pid)
        logger.info("etabs launch identified: pid %d started %s", confirmed.pid, confirmed.started_at)
        return slot

    def _rewrite_attach_args(self, host_pid: int) -> None:
        """Replace the instance flags so the next server start attaches instead of launching (AC6)."""
        self._args = _attach_args(self._args, host_pid)
        self._role().config = self._role().config.model_copy(update={"args": self._args})

    def launch_mode(self) -> bool:
        """Whether this session launches (the original flags; the AC6 re-attach rewrite is not one)."""
        return host_mode(self._launch_args) == "launch"

    def reset_launch_args(self) -> None:
        """Restore the launch flags so the next server start launches anew (restore of a dead instance)."""
        self._args = self._launch_args
        self._role().config = self._role().config.model_copy(update={"args": self._args})

    def lock_live(self) -> None:
        """Lock every alive slot of this run (`HOST_LOCKED` when another live engine holds it)."""
        for slot in self._slots.values():
            if self.alive(slot):
                self._locks.acquire(_PROGRAM, slot.identity)

    async def close_started(self, instances: Sequence[HostInstance]) -> None:
        """Close launched instances by stopping their server; attached ones are never closed (AC5)."""
        handled: set[tuple[Any, Any, str]] = set()
        for item in instances:
            slot = self._slots.get(item.instance_id)
            if slot is None or not slot.launched or item.instance_id in self._stopped:
                continue
            handled.add(slot.left_open_key)
            if not self.alive(slot):
                self._left_open.pop(slot.left_open_key, None)  # gone: its stale row leaves the listing
                continue
            if self._sessions.role_session(self._server, _ROLE) != slot.session:
                self._fall_back(slot)  # a crash or reconnect ended the launch ownership
                continue
            if slot.visible:
                logger.warning("visible etabs pid %d left open", slot.pid)
                self._list_left_open(slot)
            elif await self._stop_server():
                self._stopped.add(slot.instance_id)
                self._left_open.pop(slot.left_open_key, None)
            else:
                self._fall_back(slot)  # the server is already down: end the hidden host itself
        listing = self._run_dir / "hosts" / "left_open.json"
        if self._left_open or (handled and listing.exists()):
            _merge_left_open(listing, [self._left_entry(slot) for slot in self._left_open.values()], drop=handled)

    async def _stop_server(self) -> bool:
        """Stop this run's server process (whose close exits the host it launched); `False` when down."""
        roles = getattr(self._sessions, "_roles", {})
        role = roles.get((self._server, _ROLE))
        launched = getattr(getattr(role, "live", None), "launched", None)
        if launched is None:
            return False
        if await anyio.to_thread.run_sync(launched.wait, 0) is not None:
            return False
        launched.terminate_job()
        await anyio.to_thread.run_sync(launched.wait, _STOP_WAIT_S)
        return True

    def _fall_back(self, slot: _Slot) -> None:
        """Close without launch ownership: end a hidden instance, list a visible one (guard pattern)."""
        try:
            if slot.visible:
                logger.warning("visible etabs pid %d left open", slot.pid)
                self._list_left_open(slot)
            else:
                self._inspector.terminate(slot.identity)
                self._left_open.pop(slot.left_open_key, None)  # ended: no stale row stays listed
        except OSError as error:
            logger.warning("etabs pid %d could not be ended: %s", slot.pid, error)
            self._list_left_open(slot)

    def _list_left_open(self, slot: _Slot) -> None:
        """Remember a visible instance for the left-open listing."""
        self._left_open[slot.left_open_key] = slot

    @staticmethod
    def _left_entry(slot: _Slot) -> dict[str, JsonValue]:
        """One left-open listing row."""
        return {"pid": slot.pid, "started_at": slot.started_at, "program": _PROGRAM}


class EtabsModelReader(Protocol):
    """The model-state and check readers plan 0016 T4 plugs into this port.

    The default answers identity from the status; T4's `_state.py`/`_checks.py` implement the
    kinds reader and the check mapping behind this protocol, so no task edits another's files.
    """

    async def model_state(self, model_key: str, path: Path, status: Mapping[str, Any]) -> HostModelState:
        """The state of `model_key` at `path` with the status `data`."""
        ...

    async def check_model(self, model_key: str, path: Path, status: Mapping[str, Any]) -> Envelope:
        """The `issues.model_check/1` of `model_key`."""
        ...


class _StatusModelReader:
    """The T3 reader: loaded flag and harness identity from the status (kinds arrive with T4)."""

    def __init__(self, identity: IdentityStore, ids: IdSource) -> None:
        self._identity = identity
        self._ids = ids

    async def model_state(self, model_key: str, path: Path, status: Mapping[str, Any]) -> HostModelState:
        """Identity from the harness store, file hash from disk; the fingerprint is T4's."""
        resolved = self._identity.resolve(path)
        return HostModelState(
            loaded=True,
            model_id=resolved.model_id,
            revision=resolved.revision,
            fingerprint="",
            file_sha256=_sha_file(path),
        )

    async def check_model(self, model_key: str, path: Path, status: Mapping[str, Any]) -> Envelope:
        """Refused: the check mapping is owned by plan 0016 T4."""
        raise ContractError(
            ErrorCode.INTERNAL, "check_model is wired by plan 0016 T4", incident_id=self._ids.new_ulid()
        )


class _FingerprintModelReader:
    """The lane 18 F1 reader: the status reader's identity, revision and file hash, plus the T4 fingerprint.

    The passed `status` is unused: the T4 read fetches the status itself among its paged lists, so an
    unsaved edit in the open ETABS window — which changes no file and no harness revision — changes
    this fingerprint. `check_model` stays the status reader's refusal.
    """

    def __init__(self, identity: IdentityStore, ids: IdSource, call: HostCall) -> None:
        self._identity, self._ids, self._call = identity, ids, call

    async def model_state(self, model_key: str, path: Path, status: Mapping[str, Any]) -> HostModelState:
        """Identity from the harness store, file hash from disk, fingerprint from the full T4 state read."""
        resolved = self._identity.resolve(path)
        read = await EtabsStateReader(call=self._call).read()
        return HostModelState(
            loaded=True,
            model_id=resolved.model_id,
            revision=resolved.revision,
            fingerprint=read.fingerprint,
            file_sha256=_sha_file(path),
        )

    async def check_model(self, model_key: str, path: Path, status: Mapping[str, Any]) -> Envelope:
        """Refused, as the status reader's: the check mapping is owned by plan 0016 T4."""
        raise ContractError(
            ErrorCode.INTERNAL, "check_model is wired by plan 0016 T4", incident_id=self._ids.new_ulid()
        )


class EtabsHostPort:
    """HostPort file operations for ETABS on etabs-mcp (spec 0016 section 4.4, AC8).

    One bound instance, no `target` on any call, backslash-absolute model paths. `open_original`
    opens in place; `working_copy` copies with hash equality, opens the copy and mints server
    lineage with `etabs_save_model_as`, so the harness identity derives from the original;
    `save` confirms and journals the results-survival flag; `restore` reopens the saved file,
    relaunching and attaching anew on refusal or a dead instance.
    """

    def __init__(
        self,
        *,
        identity: IdentityStore,
        sessions: ServerManager,
        inspector: ProcessInspector,
        locks: HostLocks,
        clock: Clock,
        ids: IdSource,
        run_dir: Path,
        files: Mapping[str, Path],
        server: str = "etabs_mcp",
        config: ServerConfig,
        reader: EtabsModelReader | None = None,
    ) -> None:
        self._identity = identity
        self._clock, self._ids = clock, ids
        self._run_dir = run_dir.resolve()
        self._server = server
        self._host_key: str = config.host_key
        self._session = EtabsSession(
            sessions=sessions,
            inspector=inspector,
            locks=locks,
            ids=ids,
            clock=clock,
            server=server,
            args=tuple(config.args),
            workspace=server_workspace(config.args),
            run_dir=self._run_dir,
            host_key=self._host_key,
        )
        self._files = {key: path.resolve() for key, path in files.items()}
        self._models: dict[str, str] = {}
        self._bound: dict[str, str] = {}
        self._units: dict[str, str] = {}
        self._results_survived: dict[str, bool] = {}
        self._reader = reader if reader is not None else _StatusModelReader(identity, ids)
        self._load()

    async def preflight(self, min_builds: Mapping[str, str]) -> list[ServerCheck]:
        """Check the etabs-mcp server build (AC2); the engine stops the run when it fails."""
        return await self._session.preflight(min_builds)

    def session_epoch(self, host_key: str) -> int:
        """The counter that grows on timeout, crash, restart or reconnect of the host's servers."""
        return self._session.session_epoch(host_key)

    async def acquire(self, host_key: str) -> HostLease:
        """Lease the host: lock again each live instance of this run (`HOST_LOCKED` when held elsewhere)."""
        if host_key == self._host_key:
            self._session.lock_live()
        return HostLease(host_key=host_key, lease_id=self._ids.new_ulid())

    async def release(self, lease: HostLease) -> None:
        """Release a lease."""
        self._session.release_all()

    async def ensure_launched(self) -> HostInstance:
        """The bound host instance, launching, attaching or reusing it (AC4, AC6)."""
        return self._instance_of(await self._session.ensure())

    async def locate(self, model_key: str) -> HostInstance | None:
        """The bound instance holding the model, or `None`; never raises for an absent model.

        A model with no instance binding in this port (a fresh port at a resume) is rebound when
        this port's own live session instance holds exactly its file: see `_rebind`.
        """
        iid = self._bound.get(model_key)
        if iid is None:
            return await self._rebind(model_key)
        slot = self._session.slot(iid)
        if slot is None or not self._session.alive(slot):
            return None
        status = await self._status_quiet()
        if status is None:
            return None
        reported = status.get("model_path")
        if not isinstance(reported, str) or self._norm(reported) != self._norm(self._file(model_key)):
            return None
        return self._instance_of(slot)

    async def _rebind(self, model_key: str) -> HostInstance | None:
        """Bind an unbound model to this port's own session instance when it holds its file, else `None`.

        Only this session's instance is ever considered: its sole live slot (several live slots
        are ambiguous, so `None`), else, in attach mode only and only when the session holds no
        slot at all, the configured instance `ensure` attaches to (never a scan for any other
        instance, and never a launch identification: a launch-mode port rebinds only through a
        slot it already has). The open path must equal the model's full normalised path, and
        exactly one model key of this port may map to that path. Working copies (`<key>@copy`, the
        suffix `working_copy` mints) are not rebound here: they carry a saved baseline that
        `restore` reopens, so this path covers originals only.
        """
        if model_key.endswith("@copy"):
            return None
        path = self._files.get(model_key)
        if path is None:
            return None
        if sum(1 for item in self._files.values() if self._norm(item) == self._norm(path)) != 1:
            return None
        slot = self._session.live_slot()
        if slot is None and not self._session.has_slots() and not self._session.launch_mode():
            try:
                slot = await self._session.ensure()
            except ContractError:
                return None
        if slot is None:
            return None
        status = await self._status_quiet()
        if status is None:
            return None
        reported = status.get("model_path")
        if not isinstance(reported, str) or self._norm(reported) != self._norm(path):
            return None
        self._bind(model_key, path, self._identity.resolve(path).model_id, slot.instance_id)
        self._persist()
        return self._instance_of(slot)

    async def model_state(self, model_key: str, instance_id: str) -> HostModelState:
        """The state of the model in `instance_id`; `loaded` is false when it holds another file."""
        held = await self.locate(model_key)
        if held is None or held.instance_id != instance_id:
            return HostModelState(loaded=False)
        path = self._file(model_key)
        return await self._reader.model_state(model_key, path, await self._session.status_data())

    async def check_model(self, model_key: str) -> Envelope:
        """The `issues.model_check/1` of `model_key` (wired by plan 0016 T4)."""
        held = await self.locate(model_key)
        if held is None:
            raise ContractError(ErrorCode.PRECONDITION_FAILED, "not open", precondition="model_open")
        path = self._file(model_key)
        return await self._reader.check_model(model_key, path, await self._session.status_data())

    async def open_original(self, model_key: str) -> Path:
        """Open the file of `model_key` on the run's own instance (launching and locking one)."""
        path = self._file(model_key)
        slot = await self._session.ensure()
        await self._open_model(path)
        self._bind(model_key, path, self._identity.resolve(path).model_id, slot.instance_id)
        self._units[model_key] = await self._units_of()
        self._persist()
        return path

    async def working_copy(self, model_key: str, folder: Path) -> str:
        """Copy the model with hash equality, open the copy and mint server lineage (AC8)."""
        source = self._file(model_key)
        self._identity.resolve(source)
        folder.mkdir(parents=True, exist_ok=True)
        dest = folder / source.name
        if dest.exists():
            raise ContractError(ErrorCode.CONFLICT, "the working copy already exists")
        dest.write_bytes(source.read_bytes())
        if _sha_file(dest) != _sha_file(source):
            dest.unlink()
            raise ContractError(ErrorCode.CONFLICT, "the copy's hash differs from the original")
        slot = await self._session.ensure()
        win = _windows_path(dest)
        op_id = self._ids.new_ulid()
        await self._session.call_tool("etabs_open_model", {"path": win, "op_id": op_id}, CallEffect.WRITE)
        await self._session.call_tool(
            "etabs_save_model_as", {"path": win, "confirm": True, "op_id": self._ids.new_ulid()}, CallEffect.WRITE
        )
        copy_key = f"{model_key}@copy"
        self._bind(copy_key, dest, self._identity.resolve(dest).model_id, slot.instance_id)
        self._units[copy_key] = await self._units_of()
        self._persist()
        return copy_key

    async def save(self, model_key: str, role: str) -> SavedModel:
        """Save with `confirm` set; `CONFLICT` on an externally changed file (AC8)."""
        path, _ = self._held(model_key)
        body = await self._session.call_tool(
            "etabs_save_model", {"op_id": self._ids.new_ulid(), "confirm": True}, CallEffect.WRITE
        )
        survived = bool(body.get("results_survived", False))
        fingerprint = ""
        if isinstance(self._reader, _FingerprintModelReader):
            # One live read after the save: the fingerprint of what was just written (lane 18 F1). The
            # reader fetches its own status in that read, so no status is passed here.
            fingerprint = (await self._reader.model_state(model_key, path, {})).fingerprint or ""
        state = self._identity.record_save(self._models[model_key], path, fingerprint or None)
        digest = _sha_file(path)
        self._results_survived[model_key] = survived
        self._persist()
        return SavedModel(
            model_id=state.model_id,
            revision=state.revision,
            fingerprint=state.fingerprint or "",
            file_sha256=digest,
            file_name=path.name,
        )

    async def restore(self, model_key: str, saved: SavedModel) -> HostInstance:
        """Open `saved` on the bound instance; on refusal or a dead instance, relaunch and attach anew."""
        path = self._file(model_key)
        if _sha_file(path) != saved.file_sha256:
            raise ContractError(ErrorCode.CONFLICT, "the saved file's hash differs from the record")
        slot = self._live_bound_slot(model_key)
        if slot is not None:
            try:
                await self._open_model(path)
            except ContractError:
                slot = None
        if slot is None:
            self._bound.pop(model_key, None)
            if self._session.launch_mode():
                self._session.reset_launch_args()
            slot = await self._session.ensure()
            await self._open_model(path)
        self._bind(model_key, path, saved.model_id, slot.instance_id)
        self._units[model_key] = await self._units_of()
        self._persist()
        return self._instance_of(slot)

    async def read_units(self, model_key: str, instance_id: str) -> UnitsState:
        """The present units against those recorded at open; never raises for an absent model."""
        expected = self._units.get(model_key, "")
        held = await self.locate(model_key)
        if held is None or held.instance_id != instance_id:
            return UnitsState(loaded=False, ok=True, present=None, expected=expected)
        present = await self._units_of()
        return UnitsState(
            loaded=True, ok=present == (expected or present), present=present, expected=expected or present
        )

    def model_files(self, model_key: str) -> tuple[Path, ...]:
        """The model file (`.EDB`); text imports stay untitled until `save_as` writes the `.EDB`."""
        return (self._file(model_key),)

    async def started_instances(self, host_key: str) -> list[HostInstance]:
        """The instances this run launched on the host (attached ones are never listed)."""
        if host_key != self._host_key:
            return []
        return [self._instance_of(slot) for slot in self._session.launched()]

    async def close_started(self, host_key: str, instances: Sequence[HostInstance]) -> None:
        """Close the given launched instances by stopping their server (attached ones never close)."""
        if host_key != self._host_key:
            return
        await self._session.close_started(instances)

    def _instance_of(self, slot: _Slot) -> HostInstance:
        """The journaled instance of a slot."""
        return HostInstance(
            instance_id=slot.instance_id, pid=slot.pid, process_started_at=slot.observed_at, program=_PROGRAM
        )

    def _live_bound_slot(self, model_key: str) -> _Slot | None:
        """The alive slot bound to `model_key`, or `None`."""
        slot = self._session.slot(self._bound.get(model_key))
        return slot if slot is not None and self._session.alive(slot) else None

    def _file(self, model_key: str) -> Path:
        """The file bound to `model_key`; `NOT_FOUND` when the run never bound one."""
        try:
            return self._files[model_key]
        except KeyError:
            raise ContractError(ErrorCode.NOT_FOUND, f"no file is bound for {model_key}", received=model_key) from None

    def _held(self, model_key: str) -> tuple[Path, _Slot]:
        """The bound file and slot; `PRECONDITION_FAILED` (`model_open`) when the model is not open."""
        slot = self._session.slot(self._bound.get(model_key))
        if slot is None:
            raise ContractError(ErrorCode.PRECONDITION_FAILED, "not open", precondition="model_open")
        return self._file(model_key), slot

    def _bind(self, model_key: str, path: Path, model_id: str, instance_id: str) -> None:
        """Bind `model_key` to `path` with `model_id` on `instance_id`."""
        # Never `ServerManager.bind_instance`: there is no attach tool on this server, and binding
        # would arm the restart re-attach to the CSI `csi_attach` tool, which etabs-mcp never serves.
        self._files[model_key], self._models[model_key] = path, model_id
        self._bound[model_key] = instance_id

    async def _open_model(self, path: Path) -> None:
        """Open `path` on the bound instance (no `target`: the server binds one instance at startup)."""
        await self._session.call_tool(
            "etabs_open_model", {"path": _windows_path(path), "op_id": self._ids.new_ulid()}, CallEffect.WRITE
        )

    async def _units_of(self) -> str:
        """The units the bound instance reports."""
        return _required_str(await self._session.status_data(), _MODEL_STATUS_TOOL, "units")

    async def _status_quiet(self) -> dict[str, Any] | None:
        """The status `data`, or `None` when the instance holds no model (mapped errors never raise here)."""
        try:
            data = await self._session.status_data()
        except ContractError:
            return None
        reported = data.get("model_path")
        return data if isinstance(reported, str) else None

    @staticmethod
    def _norm(path: str | Path) -> str:
        """The comparable form of a model path (separators and case do not distinguish files)."""
        return os.path.normcase(os.path.normpath(os.fspath(path)))

    def _load(self) -> None:
        """Take the file bindings of an earlier port as a cache (cf. CSI `AdapterHostPort._load`; the journal wins).

        Restores the file bindings (the constructor's files win), model ids, expected units and
        results-survival flags, so a fresh port on a resume knows the working copy its predecessor
        saved: without its file the copy is unknown here although the journal holds its save, and
        the engine's host-state screen could not restore it (lane 17). Instance bindings are not
        restored: the journal owns them, and a fresh port rebinds through the resume's own
        locate/restore, never by impersonating the crashed session's instance. A missing or
        unreadable state file leaves the port as constructed.
        """
        path = self._run_dir / "adapter" / "etabs_state.json"
        if not path.is_file():
            return
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
        except OSError, ValueError:
            return
        if not isinstance(saved, dict):
            return
        files = saved.get("files")
        if isinstance(files, dict):
            for key, item in files.items():
                if isinstance(item, str):
                    self._files.setdefault(key, Path(item).resolve())
        for field, target in (
            ("models", self._models),
            ("expected_units", self._units),
            ("results_survived", self._results_survived),
        ):
            rows = saved.get(field)
            if isinstance(rows, dict):
                target.update(rows)

    def _persist(self) -> None:
        """Journal the bindings, expected units and results-survival flags for this run."""
        path = self._run_dir / "adapter" / "etabs_state.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "files": {key: str(item) for key, item in self._files.items()},
                    "models": self._models,
                    "bound": self._bound,
                    "expected_units": self._units,
                    "results_survived": self._results_survived,
                }
            ),
            encoding="utf-8",
        )
