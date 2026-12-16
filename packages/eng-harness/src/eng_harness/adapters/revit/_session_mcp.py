"""Revit-MCP HostPort session operations (plan 0019 T7; spec 0019 sections 4.9, 4.12; AC10, AC21 to AC24).

Purpose: working-copy open with reply checks, save and save-as with lineage, document checkpoints as
restore, the stamped-identity rules, and the host lock keyed by program, pid and process start time
(spec 0002 section 4.4.1; the Sasaah pipe-keyed lock of `_session_ops` is untouched). The adapter
never starts, exits or closes Revit or a document: `started_instances` is empty and `close_started`
a no-op, because the standalone server binds one engineer-owned instance for its lifetime.

Identity (spec 0019 section 4.9, ADR-0032): the stamped `model_id` of the bound document is its live
identity and no path is stored with it (the binding maps a model key to the stamp). The harness-side
store still registers lineage: a working copy is a new harness identity `derived_from` the original,
and a save-as records the new file `derived_from` the identity it was saved from. An engineer save
keeps the stamp and moves only the revision (`register_engineer_save`). The adapter's own save,
save-as and checkpoint save are recorded as adapter writes (`take_adapter_writes`), so the revision
move the server makes for them is expected and never `MODEL_CHANGED_OUTSIDE` (spec 0019 section 4.9);
the identity is kept, only the revision moves. Reply checks observed at the pinned commit (fake
mode, persistent session): open mints a new `model_id` and increments the revision, save, save-as
and checkpoint save/apply each increment the revision by one (the real server commits every write
with one bump, so AC22's "revision kept" does not hold; deviation listed in the T7 fix report),
save-as keeps the stamp, and every write reply carries the document object in data and provenance.
Units: none here (paths and revisions).
Errors: `ContractError` mapped through `RevitMcpErrorMapper`; a workshared model is refused
`PRECONDITION_FAILED` (`model_open`) before any write is sent.
"""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn, cast

from eng_contract.envelope import Envelope, HostInfo
from eng_contract.errors import ContractError, ErrorCode, ErrorDetail, Precondition
from eng_contract.ids import Clock, IdSource, ModelId, Timestamp, new_model_id
from eng_contract.store import ResultStore
from pydantic import JsonValue

from eng_harness.adapters._envelope import make_envelope
from eng_harness.adapters._errors import ErrorReply
from eng_harness.adapters._identity import IdentityStore
from eng_harness.adapters.revit._errors_mcp import RevitMcpErrorMapper
from eng_harness.adapters.revit._replies_mcp import ParsedRevitMcpReply, parse_revit_mcp_reply
from eng_harness.adapters.revit._state_mcp import check_active_document
from eng_harness.errors import NotImplementedGap
from eng_harness.ports import HostInstance, HostLease, HostModelState, SavedModel, ServerCheck, UnitsState
from eng_harness.servers import CallEffect, ServerManager
from eng_harness.servers._hostlock import HostLocks
from eng_harness.servers._procinfo import ProcessIdentity, ProcessInspector

__all__ = [
    "Checkpoint",
    "CheckpointRestore",
    "RevitMcpHostPort",
]

HostCall = Callable[[str, dict[str, Any], CallEffect], Awaitable[Mapping[str, Any]]]
"""One tool call returning the raw MCP result mapping (`model_dump(by_alias=True)`)."""

_PROGRAM = "revit"  # the harness program key guards and locks use (spec 0019 section 4.2 host_key)
_UNITS = "revit_schema/1"  # fixed declaration of spec 0011 section 4.6, as the Sasaah port reports


@dataclass(frozen=True, slots=True)
class Checkpoint:
    """One named document checkpoint; `revision` is the model revision it was taken at (list replies)."""

    id: str
    name: str
    revision: int | None = None


@dataclass(frozen=True, slots=True)
class CheckpointRestore:
    """The outcome of applying a checkpoint: later state than the checkpoint was reported lost."""

    checkpoint_id: str
    checkpoint_name: str
    revision_before: int | None
    revision_after: int | None
    later_state_lost: bool


def _file_sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _copied(source: Path, folder: Path) -> Path:
    """Copy `source` into `folder` and require equal hashes (AC21); a stale copy there is `CONFLICT`."""
    data = source.read_bytes()
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / source.name
    if dest.exists():
        raise ContractError(ErrorCode.CONFLICT, "the working copy already exists", received=dest.name)
    dest.write_bytes(data)
    if _file_sha256(dest) != hashlib.sha256(data).hexdigest():
        dest.unlink()
        raise ContractError(ErrorCode.CONFLICT, "the copy's hash differs from the original")
    return dest.resolve()


def _contract_error(detail: ErrorDetail) -> ContractError:
    """The `ContractError` for a mapped detail, carrying every optional field it sets."""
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
        value = getattr(detail, name)
        if value is not None:
            extra[name] = value
    return ContractError(detail.code, detail.message, retryable=detail.retryable, **extra)


def _bad_reply(tool: str, message: str, *, field: str) -> NoReturn:
    raise ContractError(
        ErrorCode.HOST_ERROR, f"{tool}: {message}", retryable=False, host_code="UNEXPECTED_REPLY", field=field
    )


class RevitMcpHostPort:
    """HostPort for `revit-mcp`: working copy, save/save-as, checkpoints, stamped identity, pid lock."""

    def __init__(
        self,
        *,
        call: HostCall,
        identity: IdentityStore,
        locks: HostLocks,
        inspector: ProcessInspector,
        clock: Clock,
        ids: IdSource,
        files: Mapping[str, Path],
        host_key: str = "revit",
        host_instance: int | None = None,
        sessions: ServerManager | None = None,
        store: ResultStore | None = None,
        check: ServerCheck | None = None,
    ) -> None:
        self._call = call
        self._identity = identity
        self._locks = locks
        self._inspector = inspector
        self._clock = clock
        self._ids = ids
        self._host_key = host_key
        self._host_instance = host_instance
        self._sessions = sessions
        self._store, self._check = store, check
        self._files: dict[str, Path] = {key: path.resolve() for key, path in files.items()}
        self._models: dict[str, str] = {}
        self._stamped: dict[str, str] = {}
        self._bound: dict[str, str] = {}
        self._instances: dict[str, HostInstance] = {}
        self._revisions: dict[str, int] = {}
        self._adapter_writes: dict[str, int] = {}
        self._fingerprints: dict[str, str] = {}
        self._instance_identity: ProcessIdentity | None = None
        self._epoch = 0

    @property
    def identity_store(self) -> IdentityStore:
        """The identity store used for `derived_from` lineage (ADR-0032)."""
        return self._identity

    def stamped_model_id(self, model_key: str) -> str | None:
        """The stamped live identity of the bound document of `model_key`, or `None` when unbound."""
        return self._stamped.get(model_key)

    def harness_model_id(self, model_key: str) -> str | None:
        """The harness-side identity registered for `model_key`, or `None` when unbound."""
        return self._models.get(model_key)

    async def preflight(self, min_builds: Mapping[str, str]) -> list[ServerCheck]:
        if self._sessions is None:
            return []
        return await self._sessions.preflight(min_builds)

    def session_epoch(self, host_key: str) -> int:
        if self._sessions is not None:
            return self._sessions.session_epoch(host_key)
        del host_key
        return self._epoch

    async def acquire(self, host_key: str) -> HostLease:
        """Lease the pid-keyed lock of spec 0002 section 4.4.1 (`HOST_LOCKED` when held elsewhere).

        The pid is the bound instance pid `revit_get_server_info` reports in provenance; its start
        time comes from the process inspector, so a reused pid never compares equal.
        """
        if host_key == self._host_key:
            parsed = await self._call_tool("revit_get_server_info", {}, CallEffect.READ, op_id="")
            pid = self._bound_pid(parsed)
            if pid is None:
                raise ContractError(ErrorCode.HOST_NOT_CONNECTED, "revit_get_server_info reports no bound instance pid")
            if self._host_instance is not None and pid != self._host_instance:
                raise ContractError(
                    ErrorCode.CONFLICT,
                    f"the bound instance pid {pid} is not the configured host instance {self._host_instance}",
                    received=str(pid),
                )
            identity = self._inspector.identity(pid)
            if identity is None:
                raise ContractError(ErrorCode.HOST_NOT_CONNECTED, f"no running process with pid {pid}")
            self._locks.acquire(_PROGRAM, identity)
            self._instance_identity = identity
        return HostLease(host_key=host_key, lease_id=self._ids.new_ulid())

    async def release(self, lease: HostLease) -> None:
        del lease
        self._locks.release_all()

    async def working_copy(self, model_key: str, folder: Path) -> str:
        """Copy the model, open the copy, check the reply (AC21); record `derived_from` identity.

        A workshared active model is refused `PRECONDITION_FAILED` (`model_open`) before the copy
        or any write. The open reply's `model_id` must differ from every other bound document.
        """
        source = self._file(model_key)
        status = await self._model_status()
        if status.get("workshared") is True:
            raise ContractError(
                ErrorCode.PRECONDITION_FAILED,
                "the active model is workshared; a working copy is refused before any write",
                precondition=Precondition.model_open,
            )
        self._identity.resolve(source)
        dest = _copied(source, folder)
        parsed = await self._call_tool(
            "revit_open_document", {"path": str(dest)}, CallEffect.WRITE, op_id=self._ids.new_ulid()
        )
        data = parsed.data or {}
        raw_document = data.get("document")
        document: Mapping[str, Any] = raw_document if isinstance(raw_document, Mapping) else {}
        reported_path = document.get("path")
        if not isinstance(reported_path, str) or Path(reported_path).resolve() != dest:
            raise ContractError(
                ErrorCode.PRECONDITION_FAILED,
                f"revit_open_document path {reported_path!r} is not the working copy",
                precondition=Precondition.model_open,
                received=reported_path if isinstance(reported_path, str) else None,
            )
        stamped = data.get("model_id")
        if not isinstance(stamped, str) or not stamped:
            _bad_reply("revit_open_document", "the reply carries no model_id", field="model_id")
        if stamped in self._stamped.values():
            raise ContractError(
                ErrorCode.PRECONDITION_FAILED,
                f"revit_open_document model_id {stamped!r} is already bound to another document",
                precondition=Precondition.model_open,
                received=stamped,
            )
        readback = await self._model_status()
        if readback.get("workshared") is True:
            raise ContractError(
                ErrorCode.PRECONDITION_FAILED,
                "revit_open_document opened a workshared model",
                precondition=Precondition.model_open,
            )
        if readback.get("model_id") != stamped:
            raise ContractError(
                ErrorCode.CONFLICT,
                f"the active document model_id {readback.get('model_id')!r} is not the opened {stamped!r}",
                retryable=False,
                field="model_open",
                received=stamped,
            )
        resolution = self._identity.resolve(dest)
        revision = data.get("model_revision")
        if not isinstance(revision, int) or isinstance(revision, bool):
            fallback = readback.get("model_revision")
            revision = fallback if isinstance(fallback, int) and not isinstance(fallback, bool) else 0
        self._bind(f"{model_key}@copy", dest, resolution.model_id, stamped, revision, parsed)
        return f"{model_key}@copy"

    async def locate(self, model_key: str) -> HostInstance | None:
        """Bound document when `model_status` reports its stamped id, else `None` (spec 0019 section 4.12)."""
        instance_id = self._bound.get(model_key)
        if instance_id is None:
            return None
        try:
            status = await self._model_status()
        except ContractError:
            return None
        if status.get("model_id") != self._stamped.get(model_key):
            return None
        return self._instances.get(instance_id)

    async def model_state(self, model_key: str, instance_id: str) -> HostModelState:
        held = await self.locate(model_key)
        if held is None or held.instance_id != instance_id:
            return HostModelState(loaded=False)
        path = self._file(model_key)
        status = await self._model_status()
        reported = status.get("model_revision")
        revision = (
            reported
            if isinstance(reported, int) and not isinstance(reported, bool)
            else self._revisions.get(model_key, 0)
        )
        self._revisions[model_key] = revision
        return HostModelState(
            loaded=True,
            model_id=self._models[model_key],
            revision=revision,
            fingerprint=self._fingerprints.get(model_key, ""),
            file_sha256=_file_sha256(path),
        )

    async def save(self, model_key: str, role: str) -> SavedModel:
        """`revit_save_document` on the bound document; identity kept, revision moves by this save."""
        del role  # the single `main` role serves every class; there is no per-role save target
        stamped = self._require_bound(model_key)
        await check_active_document(self._call, stamped, self._ids)
        parsed = await self._call_tool("revit_save_document", {}, CallEffect.WRITE, op_id=self._ids.new_ulid())
        self._check_stamp("revit_save_document", parsed.data or {}, stamped)
        revision = self._reply_revision(parsed, model_key)
        self._note_adapter_write(model_key)
        path = self._file(model_key)
        return SavedModel(
            model_id=self._models[model_key],
            revision=revision,
            fingerprint=self._fingerprints.get(model_key, ""),
            file_sha256=_file_sha256(path),
            file_name=path.name,
        )

    async def save_as(self, model_key: str, dest: Path) -> SavedModel:
        """`revit_save_document_as` under `dest`; the stamp is kept and the lineage is recorded (AC22)."""
        stamped = self._require_bound(model_key)
        await check_active_document(self._call, stamped, self._ids)
        target = dest.resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        parsed = await self._call_tool(
            "revit_save_document_as", {"path": str(target)}, CallEffect.WRITE, op_id=self._ids.new_ulid()
        )
        self._check_stamp("revit_save_document_as", parsed.data or {}, stamped)
        revision = self._reply_revision(parsed, model_key)
        self._note_adapter_write(model_key)
        if target.is_file():
            previous = self._models[model_key]
            created = self._identity._states.create(new_model_id(self._ids), derived_from=previous)
            digest = _file_sha256(target)
            self._identity._write_location(target, created.model_id, digest)
            self._identity._write_content(digest, created.model_id, created.revision, keep_older=True)
            self._models[model_key] = created.model_id
        self._files[model_key] = target
        return SavedModel(
            model_id=self._models[model_key],
            revision=revision,
            fingerprint=self._fingerprints.get(model_key, ""),
            file_sha256=_file_sha256(target),
            file_name=target.name,
        )

    async def save_checkpoint(self, model_key: str, name: str | None = None) -> Checkpoint:
        """`revit_save_document_checkpoint` on the bound document; `name` is optional on the server."""
        stamped = self._require_bound(model_key)
        await check_active_document(self._call, stamped, self._ids)
        arguments: dict[str, Any] = {}
        if name is not None:
            arguments["name"] = name
        parsed = await self._call_tool(
            "revit_save_document_checkpoint", arguments, CallEffect.WRITE, op_id=self._ids.new_ulid()
        )
        self._check_stamp("revit_save_document_checkpoint", parsed.data or {}, stamped)
        self._reply_revision(parsed, model_key)
        self._note_adapter_write(model_key)
        checkpoint = self._checkpoint_of("revit_save_document_checkpoint", parsed.data or {})
        return Checkpoint(id=checkpoint["id"], name=checkpoint["name"])

    async def list_checkpoints(self, model_key: str) -> tuple[Checkpoint, ...]:
        """`revit_list_document_checkpoints` on the bound document, oldest first as served."""
        stamped = self._require_bound(model_key)
        await check_active_document(self._call, stamped, self._ids)
        parsed = await self._call_tool("revit_list_document_checkpoints", {}, CallEffect.READ, op_id="")
        items = (parsed.data or {}).get("items")
        result: list[Checkpoint] = []
        if isinstance(items, list):
            for item in items:
                if not isinstance(item, Mapping):
                    continue
                cid, cname = item.get("id"), item.get("name")
                if isinstance(cid, str) and isinstance(cname, str):
                    rev = item.get("revision")
                    result.append(
                        Checkpoint(cid, cname, rev if isinstance(rev, int) and not isinstance(rev, bool) else None)
                    )
        return tuple(result)

    async def restore_checkpoint(
        self, model_key: str, checkpoint: str | Checkpoint | Mapping[str, Any]
    ) -> CheckpointRestore:
        """Apply a checkpoint with `confirm: true` as restore; later state is reported lost (AC22)."""
        stamped = self._require_bound(model_key)
        status = await check_active_document(self._call, stamped, self._ids)
        before = status.get("model_revision")
        before = before if isinstance(before, int) and not isinstance(before, bool) else self._revisions.get(model_key)
        ref: dict[str, Any]
        if isinstance(checkpoint, str):
            ref = {"name": checkpoint}
        elif isinstance(checkpoint, Checkpoint):
            ref = {"id": checkpoint.id}
        elif isinstance(checkpoint, Mapping) and (
            isinstance(checkpoint.get("id"), str) or isinstance(checkpoint.get("name"), str)
        ):
            ref = dict(checkpoint)
        else:
            raise ContractError(
                ErrorCode.INVALID_ARGUMENT,
                "checkpoint must be a name, a Checkpoint or {'id': ...} / {'name': ...}",
                field="checkpoint",
            )
        parsed = await self._call_tool(
            "revit_apply_document_checkpoint",
            {"checkpoint": ref, "confirm": True},
            CallEffect.WRITE,
            op_id=self._ids.new_ulid(),
        )
        self._check_stamp("revit_apply_document_checkpoint", parsed.data or {}, stamped)
        after = self._reply_revision(parsed, model_key)
        self._note_adapter_write(model_key)
        applied = self._checkpoint_of("revit_apply_document_checkpoint", parsed.data or {})
        applied_revision = applied.get("revision")
        lost = applied_revision is None or before is None or before > applied_revision
        return CheckpointRestore(
            checkpoint_id=applied["id"],
            checkpoint_name=applied["name"],
            revision_before=before,
            revision_after=after,
            later_state_lost=lost,
        )

    async def restore(self, model_key: str, saved: SavedModel) -> HostInstance:
        """Apply the checkpoint named `saved.file_name` (the checkpoint restore of spec 0019 section 4.12)."""
        checkpoints = await self.list_checkpoints(model_key)
        match = next((row for row in checkpoints if row.name == saved.file_name), None)
        if match is None:
            raise ContractError(
                ErrorCode.PRECONDITION_FAILED,
                f"no checkpoint named {saved.file_name!r} to restore {model_key}",
                precondition=Precondition.model_open,
                received=saved.file_name,
            )
        await self.restore_checkpoint(model_key, match)
        held = await self.locate(model_key)
        if held is None:
            raise ContractError(
                ErrorCode.PRECONDITION_FAILED,
                "the restored document is not bound",
                precondition=Precondition.model_open,
            )
        return held

    async def check_model(self, model_key: str) -> Envelope:
        """`revit_check_model` plus the warning increase, stored as `issues.model_check/1` (AC19).

        No write expectations at this level (the tool port read-backs its own writes); without a
        wired result store the check cannot be stored and stays `NotImplementedGap`.
        """
        if self._store is None or self._check is None:
            raise NotImplementedGap(
                "check_model for revit-mcp needs a wired result store; nothing was sent",
                evidence=("plan-0019-T9",),
            )
        from eng_harness.adapters.revit._checks_mcp import check_model as run_checks

        stamped = self._require_bound(model_key)
        await check_active_document(self._call, stamped, self._ids)
        summary, issues = await run_checks(self._call, (), tolerance_ratio=None)
        status = await self._model_status()
        revision = status.get("model_revision")
        revision = revision if isinstance(revision, int) and not isinstance(revision, bool) else 0
        self._revisions[model_key] = revision
        payload: dict[str, JsonValue] = {
            "summary": cast("dict[str, JsonValue]", summary.model_dump(mode="json")),
            "issues": cast("list[JsonValue]", [issue.model_dump(mode="json") for issue in issues]),
        }
        store, check = self._store, self._check
        return make_envelope(
            store,
            tool="revit-mcp/revit_check_model",
            kind="issues.model_check/1",
            payload=payload,
            summary=summary.model_dump(mode="json"),
            reply={"ok": True},
            check=check,
            host=HostInfo(program=_PROGRAM, version="", model_id=self._models[model_key], model_revision=revision),
            inputs={},
            started_at=self._clock.now(),
            duration_ms=0,
        )

    def note_adapter_write(self, model_key: str) -> None:
        """Record one successful adapter write/save at its current revision (expected revision moves)."""
        self._note_adapter_write(model_key)

    async def read_units(self, model_key: str, instance_id: str) -> UnitsState:
        held = await self.locate(model_key)
        if held is None or held.instance_id != instance_id:
            return UnitsState(loaded=False, ok=True, present=None, expected=_UNITS)
        return UnitsState(loaded=True, ok=True, present=_UNITS, expected=_UNITS)

    def model_files(self, model_key: str) -> tuple[Path, ...]:
        return (self._file(model_key),)

    async def started_instances(self, host_key: str) -> list[HostInstance]:
        """Empty: the adapter never starts Revit (AC23)."""
        del host_key
        return []

    async def close_started(self, host_key: str, instances: Sequence[HostInstance]) -> None:
        """No-op: the adapter never exits or closes Revit or a document (AC23)."""
        del host_key, instances
        return None

    def register_engineer_save(self, model_key: str, *, fingerprint: str, revision: int) -> None:
        """Record an engineer save: the stamped identity is kept and only the revision moves (AC10)."""
        self._require_bound(model_key)
        path = self._file(model_key)
        previous = self._fingerprints.get(model_key, fingerprint)
        resolution = self._identity.register_hash(
            self._models[model_key], path, fingerprint=fingerprint, previous_fingerprint=previous
        )
        self._models[model_key] = resolution.model_id
        self._fingerprints[model_key] = fingerprint
        self._revisions[model_key] = revision

    def note_fingerprint(self, model_key: str, fingerprint: str) -> None:
        """Record the adapter's last known state fingerprint for a later engineer-save check."""
        self._fingerprints[model_key] = fingerprint

    def take_adapter_writes(self) -> dict[str, int]:
        """Drain the adapter writes since the last call, as model key to post-write revision.

        The state reader (plan 0019 T11 wiring) calls `note_adapter_write` for each drained
        entry, so the revision move its next read sees is expected, never `MODEL_CHANGED_OUTSIDE`.
        """
        drained = dict(self._adapter_writes)
        self._adapter_writes.clear()
        return drained

    def _note_adapter_write(self, model_key: str) -> None:
        """Record one successful adapter save/save-as/checkpoint write at its post-write revision."""
        self._adapter_writes[model_key] = self._revisions.get(model_key, 0)

    async def _call_tool(
        self, tool: str, arguments: dict[str, Any], effect: CallEffect, *, op_id: str
    ) -> ParsedRevitMcpReply:
        """Call `tool` (with `op_id` on writes) and map a failure reply through the T4 mapper."""
        sent = {**arguments, "op_id": op_id} if op_id else dict(arguments)
        raw = await self._call(tool, sent, effect)
        parsed = parse_revit_mcp_reply(dict(raw))
        if parsed.raw_error is not None:
            error = parsed.raw_error
            code = error.get("code")
            message = error.get("message")
            reply = ErrorReply(
                code=code if isinstance(code, str) else None,
                message=message if isinstance(message, str) and message else f"{tool} failed",
                data={key: value for key, value in error.items() if key not in ("code", "message")},
            )
            detail = RevitMcpErrorMapper(self._ids).map(reply, effect=effect, tool=tool, op_id=op_id)
            if detail.code.value in ("TIMEOUT_NO_EFFECT", "TIMEOUT_UNKNOWN_OUTCOME"):
                self._epoch += 1
            raise _contract_error(detail)
        return parsed

    async def _model_status(self) -> dict[str, Any]:
        parsed = await self._call_tool("revit_get_model_status", {}, CallEffect.READ, op_id="")
        return dict(parsed.data or {})

    @staticmethod
    def _bound_pid(parsed: ParsedRevitMcpReply) -> int | None:
        """The bound instance pid: provenance first, else the first served instance (AC4)."""
        if parsed.provenance is not None and parsed.provenance.host.pid is not None:
            return parsed.provenance.host.pid
        instances = (parsed.data or {}).get("instances")
        if isinstance(instances, list):
            for item in instances:
                if isinstance(item, Mapping):
                    pid = item.get("pid")
                    if isinstance(pid, int) and not isinstance(pid, bool):
                        return pid
        return None

    def _file(self, model_key: str) -> Path:
        try:
            return self._files[model_key]
        except KeyError:
            raise ContractError(ErrorCode.NOT_FOUND, f"no file is bound for {model_key}", received=model_key) from None

    def _require_bound(self, model_key: str) -> str:
        stamped = self._stamped.get(model_key)
        if stamped is None:
            raise ContractError(
                ErrorCode.PRECONDITION_FAILED,
                f"no document is bound for {model_key}",
                precondition=Precondition.model_open,
                received=model_key,
            )
        return stamped

    def _bind(
        self,
        model_key: str,
        path: Path,
        harness_id: ModelId | str,
        stamped: str,
        revision: int,
        parsed: ParsedRevitMcpReply,
    ) -> HostInstance:
        instance_id = self._ids.new_ulid()
        # `process_started_at` is the observed-at Timestamp; the OS start time keys the lock instead.
        started: Timestamp = self._clock.now()
        pid = self._bound_pid(parsed)
        instance = HostInstance(instance_id=instance_id, pid=pid, process_started_at=started, program=_PROGRAM)
        self._files[model_key] = path.resolve()
        self._models[model_key] = str(harness_id)
        self._stamped[model_key] = stamped
        self._bound[model_key] = instance_id
        self._instances[instance_id] = instance
        self._revisions[model_key] = revision
        self._fingerprints.setdefault(model_key, "")
        return instance

    @staticmethod
    def _check_stamp(tool: str, data: Mapping[str, Any], stamped: str) -> None:
        """The reply stamp must still be the bound document's; a move is `CONFLICT` (`model_open`)."""
        reported = data.get("model_id")
        if reported != stamped:
            raise ContractError(
                ErrorCode.CONFLICT,
                f"{tool} model_id {reported!r} is not the bound document {stamped!r}",
                retryable=False,
                field="model_open",
                received=reported if isinstance(reported, str) else None,
            )

    def _reply_revision(self, parsed: ParsedRevitMcpReply, model_key: str) -> int:
        data = parsed.data or {}
        revision = data.get("model_revision")
        if isinstance(revision, int) and not isinstance(revision, bool):
            self._revisions[model_key] = revision
            return revision
        return self._revisions.get(model_key, 0)

    @staticmethod
    def _checkpoint_of(tool: str, data: Mapping[str, Any]) -> dict[str, Any]:
        checkpoint = data.get("checkpoint")
        if not isinstance(checkpoint, Mapping):
            _bad_reply(tool, "the reply carries no checkpoint object", field="checkpoint")
        cid, name = checkpoint.get("id"), checkpoint.get("name")
        if not isinstance(cid, str) or not isinstance(name, str):
            _bad_reply(tool, "the checkpoint object carries no id and name", field="checkpoint")
        result: dict[str, Any] = {"id": cid, "name": name}
        revision = checkpoint.get("revision")
        if isinstance(revision, int) and not isinstance(revision, bool):
            result["revision"] = revision
        return result
