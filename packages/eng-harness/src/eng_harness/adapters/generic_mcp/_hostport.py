"""The drawing-session host port over a profiled file-based server (spec 0022 section 4.10, AC17 to AC19).

The `HostPort` of a `generic-mcp` section whose profile carries a `[session]` table: it calls the
declared session tools through the `ServerManager`, stores no canonical model (replies are
evidence), and never supplies units. Errors: `ContractError` - the mapped server code, `HOST_ERROR`
(`UNEXPECTED_REPLY`), `CONFLICT` for a changed file, `NOT_SUPPORTED_BY_VERSION` for a bad extension.
"""

import hashlib
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn

from eng_contract.canonical import payload_sha256
from eng_contract.envelope import Envelope, LiteralInput
from eng_contract.errors import ContractError, ErrorCode, ErrorDetail, Precondition
from eng_contract.ids import Clock, IdSource, ModelId
from eng_contract.store import ResultStore
from pydantic import JsonValue

from eng_harness.adapters._args import HostTarget
from eng_harness.adapters._envelope import make_envelope, parse_reply
from eng_harness.adapters._identity import IdentityStore
from eng_harness.adapters._ledger import LedgerEntry, WriteLedger
from eng_harness.adapters.csi._revisions import Revisions
from eng_harness.adapters.generic_mcp._errors import GenericErrorMapper, parse_generic_error_reply
from eng_harness.adapters.generic_mcp._profile import GenericProfile
from eng_harness.adapters.generic_mcp._toolport import check_path_value
from eng_harness.errors import ToolFailed
from eng_harness.ports import HostInstance, HostLease, HostModelState, SavedModel, ServerCheck, UnitsState
from eng_harness.servers import CallEffect, ServerManager

__all__ = ["GenericSessionHostPort"]

_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def _unexpected(tool: str, message: str) -> NoReturn:
    """Raise `HOST_ERROR` (`UNEXPECTED_REPLY`) for a reply without the documented fields (spec 4.10)."""
    raise ContractError(
        ErrorCode.HOST_ERROR,
        f"{tool}: {message}",
        retryable=False,
        host_code="UNEXPECTED_REPLY",
        host_method=tool,
    )


def _mapped(detail: ErrorDetail) -> ContractError:
    """The contract error carrying `detail` (a lost call or a mapped server error reply)."""
    extra = {
        name: value
        for name in ("incident_id", "host_code", "host_method", "precondition", "hint", "field", "op_id")
        if (value := getattr(detail, name)) is not None
    }
    return ContractError(detail.code, detail.message, retryable=detail.retryable, **extra)


def _file_sha256(path: Path) -> str:
    """SHA-256 of `path`; `NOT_FOUND` when the file is not there."""
    if not path.is_file():
        raise ContractError(ErrorCode.NOT_FOUND, "the model file is not there", received=path.name)
    return hashlib.sha256(path.read_bytes()).hexdigest()


class _RunRevisions(Revisions):
    """`Revisions` plus recording a server-written revision file's hash in the run book."""

    def record(self, target: Path, digest: str) -> None:
        """Record `target`'s hash in the book, as `snapshot` records a harness-made copy."""
        self._write({**self._book(), target.name: digest})


@dataclass
class _Drawing:
    """One matched status row: the reported sha256 fingerprint, revision and confirmed units."""

    sha256: str
    revision: int
    confirmed_units: str | None


@dataclass
class _Binding:
    """A drawing this run opened: its file, bound `drawing_id`, expected hash and open epoch."""

    file: Path
    drawing_id: str
    sha256: str
    epoch: int
    model_id: ModelId
    instance: HostInstance


class GenericSessionHostPort:
    """The run host port of a generic-mcp section with a `[session]` table (spec 4.10).

    No host program and no machine lock: `preflight` delegates to the gap port's profile build
    check, `started_instances` stays empty, and `close_started` closes only drawings this run
    opened. Calls go to the section's single role. `ValueError` without a `[session]` table.
    """

    def __init__(
        self, *, profile: GenericProfile, server: str, role: str, servers: ServerManager,
        preflight: Callable[[Mapping[str, str]], Awaitable[list[ServerCheck]]],
        ids: IdSource, identity: IdentityStore, clock: Clock, store: ResultStore,
        check: ServerCheck, run_dir: Path, files: Mapping[str, Path], host_key: str,
        ledger: WriteLedger, target: HostTarget,
    ) -> None:  # fmt: skip
        if profile.session is None:
            raise ValueError("a drawing-session host port needs a [session] table in the profile")
        self._profile, self._session = profile, profile.session
        self._server, self._role, self._servers = server, role, servers
        self._preflight_impl, self._ids = preflight, ids
        self._identity, self._clock, self._store, self._check = identity, clock, store, check
        self._run_dir, self._host_key = run_dir, host_key
        self._ledger, self._target = ledger, target
        self._errors = GenericErrorMapper(ids)
        self._files = {key: path.resolve() for key, path in files.items()}
        self._bound: dict[str, _Binding] = {}
        self._revisions = _RunRevisions(run_dir / "copies", run_dir / "adapter" / "revisions.json")

    async def preflight(self, min_builds: Mapping[str, str]) -> list[ServerCheck]:
        """The gap port's profile build check (spec 4.9), shared unchanged."""
        return await self._preflight_impl(min_builds)

    def session_epoch(self, host_key: str) -> int:
        return self._servers.session_epoch(host_key)

    async def acquire(self, host_key: str) -> HostLease:
        """A lease only: a profiled file-based server takes no machine lock (spec 4.10)."""
        return HostLease(host_key=host_key, lease_id=self._ids.new_ulid())

    async def release(self, lease: HostLease) -> None:
        del lease

    async def _call(self, tool: str, args: Mapping[str, Any], op_id: str = "") -> dict[str, JsonValue]:
        """Call the profiled session `tool` on the section's role and return its reply body.

        Raises:
            ContractError: the server's mapped code for an error reply or a lost call, and
                `HOST_ERROR` (`UNEXPECTED_REPLY`) for a reply outside the envelope shape.
        """
        entry = self._profile.descriptor(tool)
        effect = CallEffect.WRITE if entry.effect == "write" else CallEffect.READ
        try:
            result = await self._servers.call(self._server, self._role, tool, dict(args), effect)
        except ToolFailed as error:
            raise _mapped(error.detail) from error
        dumped = result.model_dump(by_alias=True, mode="json")
        if (reply := parse_generic_error_reply(dumped)) is not None:
            detail = self._errors.map(reply, effect=effect, tool=tool, op_id=op_id)
            raise _mapped(detail)
        return parse_reply(dumped)

    async def _write(self, tool: str, args: dict[str, Any]) -> dict[str, JsonValue]:
        """Call a write session tool: journal the `op_id` before the send, and send no `confirm`.

        The host port serves engine lifecycle steps (working copy, save), so it never holds an
        approval. Its own writes never need to overwrite: the import targets a fresh `.dxf` in the
        working folder and the save-as a fresh revision path, both checked absent before the send.
        Sending `confirm: true` here would let the server overwrite a file without approval, so no
        `confirm` is sent at all, whatever the profile entry declares. The ledger hash covers the
        arguments with the `op_id`.
        """
        entry = self._profile.descriptor(tool)
        sent = dict(args)
        op_id = ""
        if entry.op_id_param is not None:
            op_id = self._ids.new_ulid()
            sent[entry.op_id_param] = op_id
            try:
                self._ledger.append(
                    LedgerEntry(
                        op_id=op_id,
                        tool=tool,
                        args_sha256=payload_sha256(sent),
                        target=self._target,
                        pre_image_ref=None,
                        sent_at=self._clock.now(),
                    )
                )
            except OSError as error:
                raise ContractError(
                    ErrorCode.INTERNAL, f"{tool} not sent, ledger: {error}", incident_id=self._ids.new_ulid()
                ) from error
        return await self._call(tool, sent, op_id)

    @staticmethod
    def _provenance_drawing(body: Mapping[str, Any], tool: str) -> tuple[str, int]:
        """The `(drawing_id, revision)` of `provenance.drawing`; `UNEXPECTED_REPLY` without them."""
        provenance = body.get("provenance")
        drawing = provenance.get("drawing") if isinstance(provenance, dict) else None
        if not isinstance(drawing, dict):
            _unexpected(tool, "the reply carries no provenance drawing")
        drawing_id, revision = drawing.get("drawing_id"), drawing.get("revision")
        if not isinstance(drawing_id, str) or not drawing_id:
            _unexpected(tool, "the provenance drawing has no drawing_id")
        if not isinstance(revision, int) or isinstance(revision, bool) or revision < 0:
            _unexpected(tool, "the provenance drawing has no revision")
        return drawing_id, revision

    async def _open(self, path: Path) -> tuple[str, int]:
        """Open `path` absolute with no units argument; the harness never supplies units (spec 4.10)."""
        body = await self._call(self._session.open_tool, {"path": str(path.resolve())})
        return self._provenance_drawing(body, self._session.open_tool)

    def _instance(self, drawing_id: str) -> HostInstance:
        return HostInstance(
            instance_id=drawing_id,
            pid=None,
            process_started_at=self._clock.now(),
            program=self._profile.server,
        )

    def _bind(self, key: str, path: Path, drawing_id: str, sha256: str, *, model_id: ModelId | None = None) -> _Binding:
        """Bind `key` to the opened drawing; the identity resolves from the file unless one is given."""
        resolved = path.resolve()
        binding = _Binding(
            file=resolved,
            drawing_id=drawing_id,
            sha256=sha256,
            epoch=self._servers.session_epoch(self._host_key),
            model_id=model_id or self._identity.resolve(resolved).model_id,
            instance=self._instance(drawing_id),
        )
        self._bound[key] = binding
        return binding

    async def _ensure_open(self, key: str) -> _Binding | None:
        """The binding of `key`, reopened by absolute path when the session epoch changed.

        A reopen first checks the file's hash against the one recorded at open: a changed (or
        vanished) file is `CONFLICT`, never adopted (spec 4.10, from 0021 AC6).
        """
        binding = self._bound.get(key)
        if binding is None:
            return None
        if binding.epoch == self._servers.session_epoch(self._host_key):
            return binding
        if not binding.file.is_file() or _file_sha256(binding.file) != binding.sha256:
            raise ContractError(
                ErrorCode.CONFLICT,
                "the drawing file changed while the server was down",
                received=binding.file.name,
            )
        binding.drawing_id, _ = await self._open(binding.file)
        binding.epoch = self._servers.session_epoch(self._host_key)
        binding.instance = self._instance(binding.drawing_id)
        return binding

    async def _status_entry(self, drawing_id: str) -> _Drawing | None:
        """The status row of `drawing_id`, from `status_tool` called without arguments (Q9).

        Raises:
            ContractError: `HOST_ERROR` (`UNEXPECTED_REPLY`) when the reply carries no
                `data.drawings` rows, or the matched row lacks a documented field.
        """
        tool = self._session.status_tool
        body = await self._call(tool, {})
        data = body.get("data")
        if not isinstance(data, dict):
            _unexpected(tool, "the status reply carries no data object")
        rows = data.get("drawings")
        if not isinstance(rows, list):
            _unexpected(tool, "the status reply carries no drawings rows")
        for row in rows:
            if not isinstance(row, dict):
                _unexpected(tool, "a status row is not an object")
            if row.get("drawing_id") != drawing_id:
                continue
            sha256, revision = row.get("sha256"), row.get("revision")
            confirmed = row.get("confirmed_units")
            if not isinstance(sha256, str) or not _SHA256.fullmatch(sha256):
                _unexpected(tool, "the matched drawing has no sha256")
            if not isinstance(revision, int) or isinstance(revision, bool) or revision < 0:
                _unexpected(tool, "the matched drawing has no revision")
            if confirmed is not None and not isinstance(confirmed, str):
                _unexpected(tool, "the matched drawing's confirmed_units is not a string")
            return _Drawing(sha256=sha256, revision=revision, confirmed_units=confirmed)
        return None

    def _source(self, model_key: str) -> Path:
        source = self._files.get(model_key)
        if source is None:
            raise ContractError(ErrorCode.NOT_FOUND, f"no file is bound for {model_key}", received=model_key)
        return source

    async def working_copy(self, model_key: str, folder: Path) -> str:
        """Copy or convert the run's file into `folder`, open it with no units argument, bind it.

        A native extension is copied with SHA-256 equality before and after; an import extension
        runs `import_tool` on the source to a `.dxf` in `folder` (its reported output hash checked
        against the file), then that file opens. Another extension, or an import extension with no
        `import_tool`, is `NOT_SUPPORTED_BY_VERSION`. The copy's identity derives from the original
        (`IdentityStore.resolve`). Returns the copy key, `<model_key>@copy`.
        """
        session = self._session
        source = self._source(model_key)
        self._identity.resolve(source)
        folder = folder.resolve()
        folder.mkdir(parents=True, exist_ok=True)
        suffix = source.suffix.lower()
        copy_key = f"{model_key}@copy"
        if suffix in session.native_extensions:
            data = source.read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            destination = folder / source.name
            try:
                with destination.open("xb") as handle:
                    handle.write(data)
            except FileExistsError:
                raise ContractError(
                    ErrorCode.CONFLICT, "the working copy already exists", received=destination.name
                ) from None
            if _file_sha256(destination) != digest:
                destination.unlink()
                raise ContractError(
                    ErrorCode.CONFLICT, "the copy's hash differs from the original", received=destination.name
                )
        elif suffix in session.import_extensions and session.import_tool is not None:
            destination = folder / source.with_suffix(".dxf").name
            # B-990: `source` is the engine-bound input file and `folder` the engine-supplied
            # working-copy folder (under the run folder in a real run), never caller arguments:
            # both reach the server read through its own `--allow-dir` confinement. The revision
            # target `save` generates under the run folder is gated below.
            if destination.exists():
                raise ContractError(
                    ErrorCode.CONFLICT, "the converted working copy already exists", received=destination.name
                )
            body = await self._write(session.import_tool, {"path": str(source), "output_path": str(destination)})
            digest = self._import_digest(body, destination)
            if not destination.is_file() or _file_sha256(destination) != digest:
                raise ContractError(
                    ErrorCode.CONFLICT,
                    "the converted file's hash differs from the import reply",
                    received=destination.name,
                )
        else:
            raise ContractError(
                ErrorCode.NOT_SUPPORTED_BY_VERSION,
                f"working_copy: extension {suffix or '(none)'} is not supported by this profile",
            )
        drawing_id, _ = await self._open(destination)
        self._bind(copy_key, destination, drawing_id, digest)
        return copy_key

    def _import_digest(self, body: Mapping[str, Any], destination: Path) -> str:
        """The output SHA-256 of an import reply's `provenance.files`; `UNEXPECTED_REPLY` without it."""
        tool = self._session.import_tool or "import_tool"
        data = body.get("data")
        if not isinstance(data, dict) or not isinstance(data.get("path"), str):
            _unexpected(tool, "the import reply carries no data.path")
        provenance = body.get("provenance")
        files = provenance.get("files") if isinstance(provenance, dict) else None
        if not isinstance(files, list) or not files:
            _unexpected(tool, "the import reply carries no provenance files")
        chosen: dict[str, Any] | None = None
        for entry in files:
            if isinstance(entry, dict) and entry.get("name") == destination.name:
                chosen = entry
                break
            if chosen is None and isinstance(entry, dict):
                chosen = entry
        if chosen is None:
            _unexpected(tool, "the import reply's files hold no object")
        digest = chosen.get("sha256") if chosen is not None else None
        if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
            _unexpected(tool, "the import reply's output has no sha256")
        return digest

    async def locate(self, model_key: str) -> HostInstance | None:
        """The bound instance holding `model_key`, or `None` when it is not listed as open."""
        binding = await self._ensure_open(model_key)
        if binding is None or await self._status_entry(binding.drawing_id) is None:
            return None
        return binding.instance

    async def model_state(self, model_key: str, instance_id: str) -> HostModelState:
        """The status state of the bound drawing; loaded false when it is no longer listed."""
        binding = await self._ensure_open(model_key)
        if binding is None or binding.drawing_id != instance_id:
            return HostModelState(loaded=False)
        entry = await self._status_entry(binding.drawing_id)
        if entry is None:
            return HostModelState(loaded=False)
        return HostModelState(
            loaded=True,
            model_id=binding.model_id,
            revision=entry.revision,
            fingerprint=entry.sha256,
            file_sha256=_file_sha256(binding.file),
        )

    async def read_units(self, model_key: str, instance_id: str) -> UnitsState:
        """The status `confirmed_units` of the bound drawing; never raises for an absent model.

        A loaded drawing whose units the engineer has not confirmed is `present` `None` with
        `ok` false and `expected` empty: no unit is invented for it (the `UnitsState` validator
        allows exactly this shape; only a not-loaded state must be `ok` with `present` `None`).
        """
        binding = await self._ensure_open(model_key)
        if binding is None or binding.drawing_id != instance_id:
            return UnitsState(loaded=False, ok=True, present=None, expected="")
        entry = await self._status_entry(binding.drawing_id)
        if entry is None:
            return UnitsState(loaded=False, ok=True, present=None, expected="")
        present = entry.confirmed_units
        return UnitsState(loaded=True, ok=present is not None, present=present, expected=present or "")

    async def check_model(self, model_key: str) -> Envelope:
        """Run `check_tool` on the bound drawing and store its reply as the evidence envelope.

        No tolerance is sent: the frozen basis gives a relative ratio, and this port has no
        absolute basis length to turn it into the tool's millimetre tolerance, so the server's
        own default applies and the reply travels unchanged.
        """
        binding = await self._ensure_open(model_key)
        if binding is None:
            raise ContractError(ErrorCode.PRECONDITION_FAILED, "not open", precondition=Precondition.model_open)
        tool = self._session.check_tool
        started, began = self._clock.now(), self._clock.now_ms()
        body = await self._call(tool, {"drawing_id": binding.drawing_id})
        return make_envelope(
            self._store,
            tool=f"{self._profile.adapter}/{tool}",
            kind="harness.run_output/1",
            payload={"value": body},
            summary={},
            reply=body,
            check=self._check,
            host=None,
            inputs={"drawing_id": LiteralInput(literal=binding.drawing_id)},
            started_at=started,
            duration_ms=self._clock.now_ms() - began,
        )

    async def save(self, model_key: str, role: str) -> SavedModel:
        """Save the bound drawing to the run's next revision path, never the source path.

        `role` is accepted for the `HostPort` shape and not otherwise used (the revision path
        names the snapshot). The write is journaled in the ledger before the send and the saved
        file's hash recorded in the revisions book, as the CSI revisions journal theirs; the
        server's `CONFLICT` for a source-path target passes through the error mapping.
        """
        del role
        binding = await self._ensure_open(model_key)
        if binding is None:
            raise ContractError(ErrorCode.PRECONDITION_FAILED, "not open", precondition=Precondition.model_open)
        tool = self._session.save_as_tool
        copies = self._run_dir / "copies"
        copies.mkdir(parents=True, exist_ok=True)
        target = self._revisions.target(binding.file)
        # B-990: the revision target this port generates must resolve inside the run folder.
        check_path_value(tool, "path", str(target.resolve(strict=False)), (self._run_dir.resolve(strict=False),))
        body = await self._write(tool, {"drawing_id": binding.drawing_id, "path": str(target)})
        drawing_id, revision = self._provenance_drawing(body, tool)
        if drawing_id != binding.drawing_id:
            _unexpected(tool, "the save reply names a different drawing")
        if not target.is_file():
            _unexpected(tool, "the saved revision file is not there")
        digest = _file_sha256(target)
        self._revisions.record(target, digest)
        entry = await self._status_entry(binding.drawing_id)
        fingerprint = entry.sha256 if entry is not None else digest
        self._identity.record_save(binding.model_id, target, fingerprint)
        return SavedModel(
            model_id=binding.model_id,
            revision=revision,
            fingerprint=fingerprint,
            file_sha256=digest,
            file_name=target.name,
        )

    async def restore(self, model_key: str, saved: SavedModel) -> HostInstance:
        """Reopen a saved revision for `model_key` with a hash check; a changed file is `CONFLICT`.

        The snapshot is copied to a fresh working file by `Revisions.reopen` (which checks the
        recorded book hash), the copy's hash must equal `saved.file_sha256`, and it opens with
        no units argument under `saved.model_id`.
        """
        path, reopened = self._revisions.reopen(saved.file_name)
        if reopened.sha256 != saved.file_sha256:
            raise ContractError(
                ErrorCode.CONFLICT, "the saved file's hash differs from the record", received=saved.file_name
            )
        drawing_id, _ = await self._open(path)
        binding = self._bind(model_key, path, drawing_id, saved.file_sha256, model_id=saved.model_id)
        return binding.instance

    def model_files(self, model_key: str) -> tuple[Path, ...]:
        """The bound drawing's file only (a `.dwg` reads through its converted DXF working copy)."""
        binding = self._bound.get(model_key)
        if binding is not None:
            return (binding.file,)
        return (self._source(model_key),)

    async def started_instances(self, host_key: str) -> list[HostInstance]:
        del host_key
        return []

    async def close_started(self, host_key: str, instances: Sequence[HostInstance]) -> None:
        """Close, with `close_tool`, only drawings this run opened and the caller named.

        A drawing the server no longer holds (closed elsewhere, or lost with a restart) is
        dropped without a call; a close the server refuses as not open is likewise dropped.
        """
        if host_key != self._host_key:
            return
        requested = {instance.instance_id for instance in instances}
        for key, binding in list(self._bound.items()):
            if binding.drawing_id not in requested:
                continue
            del self._bound[key]
            if binding.epoch != self._servers.session_epoch(host_key):
                continue
            try:
                await self._call(self._session.close_tool, {"drawing_id": binding.drawing_id})
            except ContractError as error:
                if error.detail.code not in (ErrorCode.NOT_FOUND, ErrorCode.CONFLICT, ErrorCode.PRECONDITION_FAILED):
                    raise
