"""IDEA StatiCa session file operations (plan 0020 T6; spec 0020 AC4, AC5, AC6, AC12, section 4.10).

Purpose: the working-copy and path discipline of spec 0014 carried to the new server: a model is
copied into the run folder with equal SHA-256 before and after, its harness identity is
`derived_from` the original (ADR-0032), every path handed to the server lies inside the run
folder, and an `out_path` is always a new file distinct from its input `path`. The open/close
session rules and the `IdeaHostPort` file methods build on these helpers.

Units: none (paths and hashes). Errors: `ContractError` `NOT_FOUND` (missing model file),
`CONFLICT` (working copy already present, copy hash differs), `INVALID_ARGUMENT` (`path` or
`out_path` outside the run folder or not distinct).
"""

import hashlib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from eng_contract.errors import ContractError, ErrorCode, ErrorDetail, Precondition
from eng_contract.ids import Clock, IdSource

from eng_harness.adapters._errors import ErrorReply
from eng_harness.adapters._identity import IdentityStore, Resolution
from eng_harness.adapters.idea_statica_mcp._errors import IdeaStaticaErrorMapper, parse_idea_statica_error_reply
from eng_harness.adapters.idea_statica_mcp._replies import (
    StaticaStatus,
    data_of,
    parse_idea_reply,
    parse_project,
    parse_status,
)
from eng_harness.adapters.idea_statica_mcp._server_info import ServerInfo, parse_server_info
from eng_harness.adapters.idea_statica_mcp._tools import with_confirm
from eng_harness.ports import HostInstance
from eng_harness.servers import CallEffect, ServerManager
from eng_harness.servers._hostlock import HostLocks

__all__ = [
    "IdeaHostPort",
    "file_sha256",
    "make_working_copy",
    "new_out_path",
    "require_inside_run",
    "server_path",
]

_ROLE = "main"  # spec 0020 section 4.2: the single topology serves every class on one role
_PROGRAM = "idea"
_ROUTES = ("legacy21", "rest")

_IDEA_CON = ".ideaCon"


def require_inside_run(path: Path, run_dir: Path) -> Path:
    """Return `path` resolved when it lies under `run_dir`; else `INVALID_ARGUMENT` (`path`)."""
    resolved = path.resolve()
    root = run_dir.resolve()
    if resolved != root and not resolved.is_relative_to(root):
        raise ContractError(
            ErrorCode.INVALID_ARGUMENT,
            "path must lie inside the run folder",
            field="path",
            received=str(path),
        )
    return resolved


def new_out_path(path: Path, run_dir: Path) -> Path:
    """A new `.ideaCon` path under `run_dir`, distinct from `path` and not yet existing (AC4)."""
    source = require_inside_run(path, run_dir)
    root = run_dir.resolve()
    stem = source.stem or "model"
    candidate = root / f"{stem}.out{_IDEA_CON}"
    counter = 0
    while candidate.resolve() == source or candidate.exists():
        counter += 1
        digest = hashlib.sha256(f"{source}:{counter}".encode()).hexdigest()[:12]
        candidate = root / f"{stem}.{digest}.out{_IDEA_CON}"
    return candidate


def file_sha256(path: Path) -> str:
    """The SHA-256 of `path`, read in chunks; `NOT_FOUND` when the file is gone."""
    try:
        with path.open("rb") as handle:
            return hashlib.file_digest(handle, "sha256").hexdigest()
    except OSError:
        raise ContractError(ErrorCode.NOT_FOUND, "the model file is not there", received=path.name) from None


def server_path(path: Path, run_dir: Path) -> str:
    """The path handed to the server: `path` resolved, required inside the run folder (AC4)."""
    return str(require_inside_run(path, run_dir))


def make_working_copy(
    identity: IdentityStore,
    source: Path,
    folder: Path,
    run_dir: Path,
) -> tuple[Path, Resolution]:
    """Copy `source` into `folder` (inside `run_dir`) with hash equality; identity derives (AC4).

    Returns the copy path and its resolution, whose `derived_from` is the original's model id
    (ADR-0032: same content at a new path derives a new identity from the known content owner).
    Raises `CONFLICT` when the destination already exists or the copy's hash differs.
    """
    source = source.resolve()
    if not source.is_file():
        raise ContractError(ErrorCode.NOT_FOUND, "the model file is not there", received=source.name)
    original = identity.resolve(source)
    require_inside_run(folder, run_dir)
    dest = folder.resolve() / source.name
    require_inside_run(dest, run_dir)
    if dest.exists():
        raise ContractError(ErrorCode.CONFLICT, "the working copy already exists", received=dest.name)
    folder.mkdir(parents=True, exist_ok=True)
    data = source.read_bytes()
    dest.write_bytes(data)
    if file_sha256(dest) != hashlib.sha256(data).hexdigest() or file_sha256(dest) != file_sha256(source):
        dest.unlink(missing_ok=True)
        raise ContractError(ErrorCode.CONFLICT, "the copy's hash differs from the original")
    resolution = identity.resolve(dest)
    if resolution.derived_from is not None and resolution.derived_from != original.model_id:
        raise ContractError(ErrorCode.CONFLICT, "the copy does not derive from the original")
    return dest.resolve(), resolution


def _contract_error(detail: ErrorDetail) -> ContractError:
    """The `ContractError` for a mapped error detail, carrying every optional field it sets."""
    extra: dict[str, Any] = {}
    for name in (
        "incident_id",
        "host_code",
        "host_method",
        "precondition",
        "hint",
        "op_id",
        "field",
        "expected",
        "received",
    ):
        value = getattr(detail, name, None)
        if value is not None:
            extra[name] = value
    return ContractError(detail.code, detail.message, retryable=detail.retryable, **extra)


class IdeaHostPort:
    """Session rules and file bindings for one idea-statica-mcp server (spec 0020 AC5, AC6, AC12).

    One project is open per server process: a second `open` is `CONFLICT` before anything is
    sent, and closing a dirty project without approval is `CONFIRMATION_REQUIRED` before
    anything is sent. Route preconditions run before any calculation: `legacy21` needs a live
    open session on the selected IDEA version, `rest` needs a ready service; both failures are
    `HOST_NOT_CONNECTED` and leave the project closed. `status` records the last server status
    (model id stable, revision bump per write, dirty cleared only by `idea_check_model`,
    analysis currency cleared by every write - AC12, driven by the server).
    """

    def __init__(
        self,
        *,
        identity: IdentityStore,
        sessions: ServerManager,
        locks: HostLocks,
        clock: Clock,
        ids: IdSource,
        run_dir: Path,
        files: Mapping[str, Path],
        route: str,
        service_url: str | None = None,
        server: str = "idea",
        host_key: str = "idea",
    ) -> None:
        if route not in _ROUTES:
            raise ContractError(
                ErrorCode.INVALID_ARGUMENT,
                "route must be legacy21 or rest",
                field="route",
                received=route,
            )
        self._identity = identity
        self._sessions = sessions
        self._locks = locks
        self._clock = clock
        self._ids = ids
        self._run_dir = run_dir.resolve()
        self._server = server
        self._host_key = host_key
        self._route = route
        self._service_url = service_url
        self._files = {key: path.resolve() for key, path in files.items()}
        self._models: dict[str, str] = {}
        self._bound: dict[str, str] = {}
        self._instances: dict[str, HostInstance] = {}
        self._hashes: dict[str, str] = {}
        self._open_key: str | None = None
        self._last_status: StaticaStatus | None = None

    @property
    def identity_store(self) -> IdentityStore:
        """The identity store used for `derived_from` lineage (ADR-0032)."""
        return self._identity

    @property
    def route(self) -> str:
        """The configured route (`legacy21` or `rest`)."""
        return self._route

    @property
    def open_model_key(self) -> str | None:
        """The model key currently open on the server, or `None`."""
        return self._open_key

    @property
    def last_status(self) -> StaticaStatus | None:
        """The last status this port read from the server (AC12 lifecycle observations)."""
        return self._last_status

    async def call_tool(
        self,
        tool: str,
        arguments: Mapping[str, Any],
        effect: CallEffect,
        *,
        op_id: str = "",
    ) -> dict[str, Any]:
        """Call `tool` on the single role and return the success envelope's `data`.

        Raises the mapped contract error (spec 0020 section 4.8) on a server failure reply;
        a lost call raises from the session layer (`ToolFailed`) unchanged.
        """
        result = await self._sessions.call(self._server, _ROLE, tool, dict(arguments), effect)
        dumped = result.model_dump(by_alias=True, mode="json")
        if result.is_error:
            failure = parse_idea_statica_error_reply(dumped) or ErrorReply(
                code=None, message=f"{tool} failed", data={"host_method": tool}
            )
            raise _contract_error(IdeaStaticaErrorMapper(self._ids).map(failure, effect=effect, tool=tool, op_id=op_id))
        return data_of(parse_idea_reply(dumped))

    async def status(self) -> StaticaStatus:
        """The `idea_get_model_status` data as `StaticaStatus`, recorded as the last status."""
        parsed = parse_status(await self.call_tool("idea_get_model_status", {}, CallEffect.READ))
        self._last_status = parsed
        return parsed

    async def server_info(self) -> ServerInfo:
        """The validated `idea_get_server_info` data (backend, selected version, discovery)."""
        return parse_server_info(await self.call_tool("idea_get_server_info", {}, CallEffect.READ))

    async def ensure_route_ready(self, model_key: str | None = None) -> ServerInfo:
        """Raise `HOST_NOT_CONNECTED` when the route's precondition of AC5 is missing.

        `legacy21`: the selected IDEA version must exist on the legacy21 backend before any
        calculation. `rest`: the service must report the rest backend with a selected version
        (a configured `service_url` that is unreachable surfaces here or at open as the same
        code, from the server's own refusal).
        """
        del model_key  # readiness is a property of the route, not of one bound file
        info = await self.server_info()
        if self._route == "legacy21":
            if info.backend != "legacy21" or info.selected_version is None:
                raise ContractError(
                    ErrorCode.HOST_NOT_CONNECTED,
                    "route legacy21 requires an installed IDEA StatiCa version with a live session",
                    hint="Install the selected IDEA StatiCa version or set --host-instance.",
                )
        elif info.backend != "rest" or info.selected_version is None:
            raise ContractError(
                ErrorCode.HOST_NOT_CONNECTED,
                "route rest requires a ready IDEA Connection service",
                hint="Start the service or check the configured service_url.",
            )
        return info

    async def open(self, model_key: str) -> HostInstance:
        """Open the bound working copy of `model_key`; second open is `CONFLICT`, nothing sent (AC6).

        Route readiness is checked first (AC5). An open that does not leave a live session on
        this route (status open, this backend, this model) closes the project again and raises
        `HOST_NOT_CONNECTED` before any calculation.
        """
        path = self._file(model_key)
        wire_path = server_path(path, self._run_dir)
        if self._open_key is not None:
            raise ContractError(
                ErrorCode.CONFLICT,
                "a project is already open in this server process; close it before opening another",
                received=self._open_key,
            )
        await self.ensure_route_ready(model_key)
        project = parse_project(await self.call_tool("idea_open_project", {"path": wire_path}, CallEffect.WRITE))
        current = await self.status()
        live = (
            current.is_open
            and current.backend == self._route
            and current.model_id == project.model_id
            and project.model_id is not None
        )
        if not live:
            await self._close_quietly()
            raise ContractError(
                ErrorCode.HOST_NOT_CONNECTED,
                f"route {self._route} open did not leave a live session",
                hint="Check the host connection and that the selected IDEA version is installed.",
            )
        instance = HostInstance(
            instance_id=self._ids.new_ulid(),
            pid=None,
            process_started_at=self._clock.now(),
            program=_PROGRAM,
        )
        self._models[model_key] = self._identity.resolve(path).model_id
        self._hashes[model_key] = file_sha256(path)
        self._bound[model_key] = instance.instance_id
        self._instances[instance.instance_id] = instance
        self._open_key = model_key
        return instance

    async def close_project(self, model_key: str | None = None, *, approved: bool = False) -> dict[str, Any]:
        """Close the open project; a dirty close without approval is refused before sending (AC6).

        `confirm: true` is sent only under approval (`with_confirm`, spec 0020 section 4.11).
        """
        key = self._open_key if model_key is None else model_key
        if key is None or self._open_key != key:
            raise ContractError(
                ErrorCode.PRECONDITION_FAILED,
                "no project is open",
                precondition=Precondition.model_open,
            )
        current = await self.status()
        if current.dirty and not approved:
            raise ContractError(
                ErrorCode.CONFIRMATION_REQUIRED,
                "closing a dirty project requires confirmation",
                field="confirm",
                hint="Save or run idea_check_model first, or close with approval.",
            )
        data = await self.call_tool("idea_close_project", with_confirm({}, approved=approved), CallEffect.WRITE)
        self._open_key = None
        self._bound.pop(key, None)
        return data

    def _file(self, model_key: str) -> Path:
        try:
            return self._files[model_key]
        except KeyError:
            raise ContractError(ErrorCode.NOT_FOUND, f"no file is bound for {model_key}", received=model_key) from None

    async def _close_quietly(self) -> None:
        """Best-effort close after a failed open (AC5: the project is left closed)."""
        try:
            await self._sessions.call(self._server, _ROLE, "idea_close_project", {}, CallEffect.WRITE)
        except Exception:
            return
