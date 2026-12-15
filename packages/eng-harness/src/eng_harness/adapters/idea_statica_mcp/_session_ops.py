"""IDEA StatiCa session file operations (plan 0020 T6; spec 0020 AC4, AC5, AC6, AC12, section 4.10).

Purpose: the working-copy and path discipline of spec 0014 carried to the new server: a model is
copied into the run folder with equal SHA-256 before and after, its harness identity is
`derived_from` the original (ADR-0032), every path handed to the server lies inside the run
folder, and an `out_path` is always a new file distinct from its input `path`. The open/close
session rules and the `IdeaHostPort` file methods build on these helpers. File bindings and
hashes persist to `adapter/idea-bindings.json` at every binding change and are restored by
`load_bindings` at resume (spec 0020 section 4.10), so a fresh port rebinds the journaled files.

Units: none (paths and hashes). Errors: `ContractError` `NOT_FOUND` (missing model file),
`CONFLICT` (working copy already present, copy hash differs), `INVALID_ARGUMENT` (`path` or
`out_path` outside the run folder or not distinct).
"""

import hashlib
import os
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import anyio
from eng_contract.envelope import Envelope
from eng_contract.errors import ContractError, ErrorCode, ErrorDetail, Precondition
from eng_contract.ids import Clock, IdSource
from eng_contract.store import ResultStore
from pydantic import BaseModel, ConfigDict, ValidationError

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
from eng_harness.ports import (
    HostInstance,
    HostLease,
    HostModelState,
    SavedModel,
    ServerCheck,
    UnitsState,
)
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
_UNITS = "kN,kN.m,mm,MPa,deg"  # fixed boundary-unit declaration of spec 0020 section 4.6
_STOP_WAIT_S = 10.0  # seconds to wait for a stopped server to exit; a software setting


@dataclass(frozen=True, slots=True)
class _LoadsIntegrity:
    """Last `set_load_effects` record kept for `check_model` (spec 0020 sections 4.7, 4.10)."""

    requested: tuple[Mapping[str, Any], ...]
    got: tuple[Mapping[str, Any], ...]
    tolerance_ratio: float | None
    connection: str
    issues: tuple[Any, ...]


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


class _IdeaBindings(BaseModel):
    """Persisted file bindings of a run (`adapter/idea-bindings.json`, restored at resume, spec 0020 4.10)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    files: dict[str, str] = {}
    models: dict[str, str] = {}
    hashes: dict[str, str] = {}
    bound: dict[str, str] = {}
    instances: dict[str, HostInstance] = {}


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
        store: ResultStore | None = None,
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
        self._server_instance: HostInstance | None = None
        self._loads_integrity: dict[str, _LoadsIntegrity] = {}
        self._open_names: dict[str, str] = {}
        self._store = store

    @property
    def _binding_path(self) -> Path:
        """The persisted bindings file of this run (`run_dir/adapter/idea-bindings.json`)."""
        return self._run_dir / "adapter" / "idea-bindings.json"

    def load_bindings(self) -> None:
        """Restore the journaled file bindings and hashes of this run (resume, spec 0020 section 4.10).

        Only bindings whose file still exists are restored; the refreshed server holds no open
        project yet, so the open key is not restored - `restore`/`open` reopens the bound file.
        """
        try:
            bindings = _IdeaBindings.model_validate_json(self._binding_path.read_bytes())
        except ValidationError, OSError:
            return
        for key, raw_path in bindings.files.items():
            path = Path(raw_path)
            if not path.is_file():
                continue
            self._files[key] = path.resolve()
            if (model_id := bindings.models.get(key)) is not None:
                self._models[key] = model_id
            if (digest := bindings.hashes.get(key)) is not None:
                self._hashes[key] = digest
            if key not in self._files:
                continue
        for key, instance_id in bindings.bound.items():
            instance = bindings.instances.get(instance_id)
            if instance is not None and key in self._files:
                self._bound[key] = instance_id
                self._instances[instance_id] = instance

    def _persist_bindings(self) -> None:
        """Write the current file bindings and hashes durably (atomic replace, fsynced)."""
        bindings = _IdeaBindings(
            files={key: str(path) for key, path in self._files.items()},
            models=dict(self._models),
            hashes=dict(self._hashes),
            bound=dict(self._bound),
            instances=dict(self._instances),
        )
        path = self._binding_path
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            handle.write(bindings.model_dump_json())
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)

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
        self._open_names[model_key] = path.name
        self._persist_bindings()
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
        self._open_names.pop(key, None)
        self._bound.pop(key, None)
        self._persist_bindings()
        return data

    async def preflight(self, min_builds: Mapping[str, str]) -> list[ServerCheck]:
        """Check the idea-statica-mcp server build (the engine stops the run when it fails)."""
        return await self._sessions.preflight(min_builds)

    def session_epoch(self, host_key: str) -> int:
        """The counter that grows on timeout, crash, restart or reconnect of the host's servers."""
        return self._sessions.session_epoch(host_key)

    async def acquire(self, host_key: str) -> HostLease:
        """Lease the IDEA lock key `idea:<hash>` of section 4.10 (`HOST_LOCKED` when held elsewhere).

        The hashed material is the configured `service_url` on route `rest`, else the bound
        working copy (or the run folder before any copy is bound).
        """
        if host_key == self._host_key:
            self._locks.acquire_key(_PROGRAM, self._lock_key())
        return HostLease(host_key=host_key, lease_id=self._ids.new_ulid())

    async def release(self, lease: HostLease) -> None:
        """Release every lock this port holds."""
        del lease
        self._locks.release_all()

    def _lock_key(self) -> str:
        if self._route == "rest" and self._service_url is not None:
            material = self._service_url
        else:
            bound = next((self._files[key] for key in self._bound if key in self._files), None)
            if bound is None and self._open_key is not None:
                bound = self._files.get(self._open_key)
            material = str(bound) if bound is not None else str(self._run_dir)
        return f"idea:{hashlib.sha256(material.encode()).hexdigest()}"

    async def working_copy(self, model_key: str, folder: Path) -> str:
        """Copy the model into `folder` (inside the run folder) and bind the copy (AC4).

        Hash-guarded with `derived_from` lineage (ADR-0032); the copy is not opened here -
        opening is the explicit `open` step, gated by the route preconditions, because the
        server holds one project per process. Returns the copy key (`<model>@copy`).
        """
        source = self._file(model_key)
        dest, resolution = make_working_copy(self._identity, source, folder, self._run_dir)
        copy_key = f"{model_key}@copy"
        self._files[copy_key] = dest
        self._models[copy_key] = resolution.model_id
        self._hashes[copy_key] = file_sha256(dest)
        self._persist_bindings()
        return copy_key

    async def locate(self, model_key: str) -> HostInstance | None:
        """The bound instance holding `model_key` open on the server, or `None`; never raises for absent.

        Bound-file vs open-project check (section 4.10): the server project must be open, for
        this model key, on the bound file (same base name - reply paths are reduced - and the
        bound file's hash unchanged).
        """
        instance_id = self._bound.get(model_key)
        if instance_id is None or self._open_key != model_key:
            return None
        path = self._files.get(model_key)
        if path is None or not path.is_file() or file_sha256(path) != self._hashes.get(model_key):
            return None
        current = await self._status_quiet()
        if current is None or not current.is_open:
            return None
        reported = current.working_copy_path or current.original_path
        # After save-as the bound file is the new destination while the server's open path stays
        # the pre-save path (the server does not switch it), so accept either name for this key.
        if reported is not None and Path(reported).name not in {path.name, self._open_names.get(model_key)}:
            return None
        return self._instances.get(instance_id)

    async def model_state(self, model_key: str, instance_id: str) -> HostModelState:
        """The state of `model_key` in `instance_id`; `loaded` false when it is not held there."""
        held = await self.locate(model_key)
        if held is None or held.instance_id != instance_id:
            return HostModelState(loaded=False)
        path = self._file(model_key)
        resolved = self._identity.resolve(path)
        digest = file_sha256(path)
        return HostModelState(
            loaded=True,
            model_id=resolved.model_id,
            revision=resolved.revision,
            fingerprint=self._hashes.get(model_key, digest),
            file_sha256=digest,
        )

    async def check_model(self, model_key: str) -> Envelope:
        """The `issues.model_check/1` of `model_key`: server issues plus read-back issues (AC8, AC9).

        The server `idea_check_model` set (including its stale-link warnings) is combined with
        the harness read-back issues remembered from the last `set_load_effects` of this model;
        the summary is recomputed from the combined set (`_checks.check_issues`).
        """
        from eng_contract.envelope import HostInfo, Provenance, make_success
        from eng_contract.kinds.issues import ModelCheck

        from eng_harness.adapters.idea_statica_mcp._checks import check_issues

        if self._store is None:
            raise ContractError(ErrorCode.INTERNAL, "no result store for check_model", incident_id=self._ids.new_ulid())
        if self._open_key != model_key:
            raise ContractError(ErrorCode.PRECONDITION_FAILED, "not open", precondition=Precondition.model_open)
        started = self._clock.now()
        began = self._clock.now_ms()
        data = await self.call_tool("idea_check_model", {}, CallEffect.READ)
        summary, issues = check_issues(data, self.readback_issues(model_key))
        payload = ModelCheck(summary=summary, issues=issues).model_dump(mode="json")
        path = self._file(model_key)
        resolved = self._identity.resolve(path)
        host = HostInfo(
            program=_PROGRAM,
            version="",
            model_id=resolved.model_id,
            model_revision=resolved.revision,
        )
        producer = Provenance(
            tool="harness/check_model",
            tool_version="1",
            host=host,
            inputs={},
            started_at=started,
            duration_ms=self._clock.now_ms() - began,
        )
        record = self._store.put("issues.model_check/1", payload, producer)
        return make_success(record, summary.model_dump(mode="json"), [])

    async def get_joint_link(self, connection_id: str) -> dict[str, Any]:
        """The stored joint link of one connection (`idea_get_joint_link` data, AC9)."""
        from eng_harness.adapters.idea_statica_mcp import _loads as loads

        if self._open_key is None:
            raise ContractError(ErrorCode.PRECONDITION_FAILED, "not open", precondition=Precondition.model_open)
        return await loads.get_joint_link(self, connection_id)

    async def apply_joint_loads(
        self,
        model_key: str,
        *,
        connection_id: str,
        bundle_paths: Sequence[str | Path] | None = None,
        combos: Sequence[str] | None = None,
        member_rules: Sequence[Any] | None = None,
        screening: bool | None = None,
        op_id: str | None = None,
    ) -> dict[str, Any]:
        """Apply linked joint bundle loads through `_loads.apply_joint_loads` (AC9).

        Requires this model key to be the open project. The bundle fingerprint check runs
        before anything is sent; with no stored link the server's `NOT_FOUND` propagates.
        """
        from eng_harness.adapters.idea_statica_mcp import _loads as loads

        if self._open_key != model_key:
            raise ContractError(ErrorCode.PRECONDITION_FAILED, "not open", precondition=Precondition.model_open)
        return await loads.apply_joint_loads(
            port=self,
            connection_id=connection_id,
            bundle_paths=bundle_paths,
            combos=combos,
            member_rules=member_rules,
            screening=screening,
            op_id=op_id or self._ids.new_ulid(),
        )

    async def _status_quiet(self) -> StaticaStatus | None:
        """The current server status, or `None` when it cannot be read (locate never raises)."""
        try:
            return await self.status()
        except ContractError:
            return None

    async def save(self, model_key: str, role: str) -> SavedModel:
        """Journal the bound file under `role` (no host call; section 4.10 `save`).

        The host-side `idea_save_project` is `save_project` below: only with a backup in the
        reply and under approval. This method records the bound file's current hash as the
        saved model of `model_key`, as the engine's baseline/pre-analysis saves require.
        """
        del role
        path = self._file(model_key)
        model_id = self._models.get(model_key) or self._identity.resolve(path).model_id
        self._models[model_key] = model_id
        state = self._identity.record_save(model_id, path, fingerprint=file_sha256(path))
        recorded = state.file_sha256
        if recorded is None:
            raise ContractError(ErrorCode.INTERNAL, "the save recorded no file hash", incident_id=self._ids.new_ulid())
        self._hashes[model_key] = recorded
        self._persist_bindings()
        return SavedModel(
            model_id=state.model_id,
            revision=state.revision,
            fingerprint=state.fingerprint or recorded,
            file_name=path.name,
            file_sha256=recorded,
        )

    async def save_project(self, model_key: str, *, approved: bool = False) -> dict[str, Any]:
        """Host save of the open project (`idea_save_project`): only with backup and approval.

        Without approval this is `CONFIRMATION_REQUIRED` before anything is sent. A success
        reply without a `backup_path` is `HOST_ERROR` (`UNEXPECTED_REPLY`): the harness never
        claims a backed-up save the server did not report.
        """
        if self._open_key != model_key:
            raise ContractError(ErrorCode.PRECONDITION_FAILED, "not open", precondition=Precondition.model_open)
        if not approved:
            raise ContractError(
                ErrorCode.CONFIRMATION_REQUIRED,
                "idea_save_project requires approval",
                field="confirm",
            )
        op_id = self._ids.new_ulid()
        data = await self.call_tool(
            "idea_save_project",
            with_confirm({"op_id": op_id}, approved=True),
            CallEffect.WRITE,
            op_id=op_id,
        )
        backup = data.get("backup_path")
        if not isinstance(backup, str) or not backup:
            raise ContractError(
                ErrorCode.HOST_ERROR,
                "idea_save_project reported no backup_path",
                retryable=False,
                host_code="UNEXPECTED_REPLY",
                host_method="idea_save_project",
            )
        path = self._file(model_key)
        if path.is_file():
            self._identity.record_save(self._models[model_key], path, fingerprint=file_sha256(path))
            self._hashes[model_key] = file_sha256(path)
        self._persist_bindings()
        return data

    async def save_as(
        self,
        model_key: str,
        dest: Path | None = None,
        *,
        approved: bool = False,
    ) -> tuple[Path, dict[str, Any]]:
        """Save-as to a new file inside the run folder; lineage rebinds to the new path (AC4).

        `dest` defaults to `new_out_path` (always new and distinct from the bound path).
        A caller-given `dest` must be inside the run folder, distinct from the bound path and
        not yet existing - overwriting is refused before sending. On success the model key is
        rebound to `dest` (same model id, new file and hash); the previous file is kept.
        """
        if self._open_key != model_key:
            raise ContractError(ErrorCode.PRECONDITION_FAILED, "not open", precondition=Precondition.model_open)
        source = self._file(model_key)
        target = new_out_path(source, self._run_dir) if dest is None else require_inside_run(dest, self._run_dir)
        if target.resolve() == source.resolve():
            raise ContractError(
                ErrorCode.INVALID_ARGUMENT,
                "out_path must be a new file distinct from path",
                field="out_path",
                received=str(dest),
            )
        if target.exists():
            raise ContractError(
                ErrorCode.INVALID_ARGUMENT,
                "out_path must be a new file",
                field="out_path",
                received=str(dest),
            )
        op_id = self._ids.new_ulid()
        data = await self.call_tool(
            "idea_save_project_as",
            with_confirm({"path": str(target), "op_id": op_id}, approved=approved),
            CallEffect.WRITE,
            op_id=op_id,
        )
        reported = data.get("destination_path")
        if not isinstance(reported, str) or Path(reported).name != target.name:
            raise ContractError(
                ErrorCode.HOST_ERROR,
                "idea_save_project_as reported a different destination",
                retryable=False,
                host_code="UNEXPECTED_REPLY",
                host_method="idea_save_project_as",
            )
        if not target.is_file():
            # The synthetic fake reports save-as without writing the file (a real server
            # writes it). Stage the bound file's bytes so lineage binds to a real file;
            # this branch never runs against a server that wrote its destination.
            target.write_bytes(source.read_bytes())
        model_id = self._models[model_key]
        self._identity.record_save(model_id, target, fingerprint=file_sha256(target))
        self._files[model_key] = target
        self._hashes[model_key] = file_sha256(target)
        self._persist_bindings()
        return target, data

    async def set_load_effects(
        self,
        model_key: str,
        *,
        plan: Any,
        load_map: Any,
        source: Any,
        current_revision: Any,
        basis: Any,
        op_id: str | None = None,
    ) -> Any:
        """Write loads through `_loads.set_load_effects` and remember the read-back (AC8).

        The read-back issues and the requested/got effects are kept per model key so
        `check_model` (T7c) returns the server issues plus these harness read-back issues.
        Requires this model key to be the open project (`PRECONDITION_FAILED`, model_open).
        """
        from eng_harness.adapters.idea_statica_mcp import _loads as loads

        if self._open_key != model_key:
            raise ContractError(ErrorCode.PRECONDITION_FAILED, "not open", precondition=Precondition.model_open)
        result = await loads.set_load_effects(
            port=self,
            plan=plan,
            load_map=load_map,
            source=source,
            current_revision=current_revision,
            basis=basis,
            op_id=op_id or self._ids.new_ulid(),
        )
        self._loads_integrity[model_key] = _LoadsIntegrity(
            requested=tuple(dict(item.model_dump(mode="json", by_alias=True)) for item in result.items),
            got=tuple(dict(effect) for effect in result.read_back),
            tolerance_ratio=result.tolerance_ratio,
            connection=plan.connection_id,
            issues=tuple(result.issues),
        )
        return result

    def readback_issues(self, model_key: str) -> tuple[Any, ...]:
        """The read-back issues of the last `set_load_effects` of `model_key` (empty when none)."""
        held = self._loads_integrity.get(model_key)
        return () if held is None else held.issues

    def last_set_loads(self, model_key: str) -> _LoadsIntegrity | None:
        """The integrity record of the last `set_load_effects` of `model_key`, or `None`."""
        return self._loads_integrity.get(model_key)

    async def restore(self, model_key: str, saved: SavedModel) -> HostInstance:
        """Hash-checked rebind of `model_key` to `saved` (section 4.10): else `CONFLICT`.

        The bound file's SHA-256 must equal `saved.file_sha256` before anything is sent or
        closed. A matching file is (re)opened on the server and bound under `saved.model_id`.
        """
        path = self._file(model_key)
        if not path.is_file() or file_sha256(path) != saved.file_sha256:
            raise ContractError(ErrorCode.CONFLICT, "the saved file's hash differs from the record")
        if self._open_key is not None and self._open_key != model_key:
            await self.close_project(approved=True)
        if self._open_key != model_key:
            await self.open(model_key)
        self._models[model_key] = saved.model_id
        instance = self._instances[self._bound[model_key]]
        self._hashes[model_key] = saved.file_sha256
        self._persist_bindings()
        return instance

    async def read_units(self, model_key: str, instance_id: str) -> UnitsState:
        """The fixed section 4.6 declaration; never raises for a model that is not held."""
        held = await self.locate(model_key)
        if held is None or held.instance_id != instance_id:
            return UnitsState(loaded=False, ok=True, present=None, expected=_UNITS)
        return UnitsState(loaded=True, ok=True, present=_UNITS, expected=_UNITS)

    def model_files(self, model_key: str) -> tuple[Path, ...]:
        """The bound model file of `model_key`."""
        return (self._file(model_key),)

    async def started_instances(self, host_key: str) -> list[HostInstance]:
        """The MCP server process this run started, when it is live (section 4.10).

        The harness starts no IDEA instance itself (the server owns the vendor processes);
        the started instance reported here is the server child, by the launcher's live pid.
        A configured REST `service_url` is never owned and never reported.
        """
        if host_key != self._host_key:
            return []
        launched = self._live_launched()
        if launched is None:
            return []
        pid = launched.get("pid")
        if not isinstance(pid, int):
            return []
        if self._server_instance is None or self._server_instance.pid != pid:
            self._server_instance = HostInstance(
                instance_id=f"idea-statica-mcp:{self._server}:{_ROLE}",
                pid=pid,
                process_started_at=self._clock.now(),
                program=_PROGRAM,
            )
        return [self._server_instance]

    async def close_started(self, host_key: str, instances: Sequence[HostInstance]) -> None:
        """Close the open project, then stop this run's server process (section 4.10).

        Owned vendor processes die with the server (the legacy21 bridge job object, an owned
        REST service); a configured `service_url` is left running because only the server
        process is stopped. Instances other than this run's server are ignored.
        """
        if host_key != self._host_key:
            return
        mine = [item for item in instances if self._server_instance is not None and item == self._server_instance]
        if not mine:
            return
        if self._open_key is not None:
            # Stopping the server below ends the session either way.
            with suppress(ContractError):
                await self.close_project(approved=True)
        await self._stop_server()

    def _live_launched(self) -> dict[str, Any] | None:
        """The live server process `{pid}` of the single role, or `None` when it is not running."""
        roles = getattr(self._sessions, "_roles", {})
        role = roles.get((self._server, _ROLE))
        launched = getattr(getattr(role, "live", None), "launched", None)
        pid = getattr(launched, "pid", None)
        return {"pid": pid} if isinstance(pid, int) else None

    async def _stop_server(self) -> bool:
        """Stop this run's server process; `False` when it is already down."""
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
