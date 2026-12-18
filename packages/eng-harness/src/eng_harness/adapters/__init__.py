"""Adapters from the engine's ports to host tools: descriptors and allowlists (spec 0002 section 4.5)."""

import contextlib
import hashlib
import importlib
import importlib.resources
import json
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Self

from eng_contract.envelope import Envelope, HostInfo, LiteralInput, RefInput, SuccessEnvelope
from eng_contract.errors import ContractError, ErrorCode, Precondition
from eng_contract.ids import Clock, IdSource, ModelId, Timestamp
from eng_contract.issues import CheckModelSummary, ModelIssue, Severity
from eng_contract.kinds.issues import ModelCheck
from eng_contract.kinds.issues import ModelCheck as ContractModelCheck
from eng_contract.refs import parse_ref
from eng_contract.store import ModelStateStore, ResultStore, Workspace
from eng_contract.verdicts import Subject, SubjectKind
from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

from eng_harness._kinds import HARNESS_KINDS
from eng_harness.adapters._allowlist import Allowlist, AllowlistError, load_allowlist
from eng_harness.adapters._args import HostTarget
from eng_harness.adapters._descriptors import ToolDescriptor
from eng_harness.adapters._envelope import make_envelope
from eng_harness.adapters._hostport import AdapterHostPort
from eng_harness.adapters._identity import IdentityStore
from eng_harness.adapters._ledger import WriteLedger
from eng_harness.adapters._routing import RoutedHostPort, RoutedToolPort, route_models
from eng_harness.adapters._toolport import Binding
from eng_harness.adapters.cli import CLI_KINDS, CliToolPort
from eng_harness.adapters.csi import csi_allowlist
from eng_harness.adapters.csi._checks import ReadBack, WrittenItems
from eng_harness.adapters.csi._errors import CsiErrorMapper
from eng_harness.adapters.csi._reconcile import CsiReconciler
from eng_harness.adapters.csi._revisions import Revisions
from eng_harness.adapters.csi._tools import CsiToolPort
from eng_harness.adapters.etabs_mcp import etabs_mcp_allowlist
from eng_harness.adapters.etabs_mcp._errors import EtabsErrorMapper
from eng_harness.adapters.etabs_mcp._reconcile import EtabsReconciler
from eng_harness.adapters.etabs_mcp._session_ops import EtabsHostPort, etabs_build_expectation
from eng_harness.adapters.etabs_mcp._tools import EtabsToolPort
from eng_harness.adapters.generic_mcp._hostport import GenericSessionHostPort
from eng_harness.adapters.generic_mcp._profile import (
    GenericProfile,
    GenericProfileError,
    check_profile_schemas,
    load_profile,
    merge_declared_tools,
)
from eng_harness.adapters.generic_mcp._toolport import GenericToolPort
from eng_harness.adapters.idea_statica_mcp import idea_statica_mcp_allowlist
from eng_harness.adapters.idea_statica_mcp._errors import IdeaStaticaErrorMapper
from eng_harness.adapters.idea_statica_mcp._session_ops import IdeaHostPort
from eng_harness.adapters.idea_statica_mcp._toolport import IdeaStaticaBinder, IdeaStaticaToolPort
from eng_harness.adapters.revit import revit_mcp_allowlist
from eng_harness.adapters.revit._session_ops import RevitHostPort
from eng_harness.adapters.revit._toolport import _WRITE_RESULT, RevitToolPort
from eng_harness.adapters.safe_mcp import safe_mcp_allowlist
from eng_harness.adapters.safe_mcp._checks import invoke_tool as _safe_invoke_tool
from eng_harness.adapters.safe_mcp._checks import map_check_issues as _safe_map_check_issues
from eng_harness.adapters.safe_mcp._checks import read_area_details as _safe_read_area_details
from eng_harness.adapters.safe_mcp._checks import soil_issues as _safe_soil_issues
from eng_harness.adapters.safe_mcp._errors import SafeErrorMapper
from eng_harness.adapters.safe_mcp._session_ops import OpenedInstance as _SafeOpenedInstance
from eng_harness.adapters.safe_mcp._session_ops import SafeMcpSession
from eng_harness.adapters.safe_mcp._session_ops import WorkingCopy as _SafeWorkingCopy
from eng_harness.adapters.safe_mcp._state import SafeStateReader
from eng_harness.adapters.safe_mcp._tools import SafeToolPort
from eng_harness.adapters.sap2000_mcp import sap2000_mcp_allowlist
from eng_harness.adapters.sap2000_mcp._edits import SapToolPort
from eng_harness.adapters.sap2000_mcp._errors import SapErrorMapper
from eng_harness.adapters.sap2000_mcp._reconcile import SapReconciler
from eng_harness.adapters.sap2000_mcp._session_ops import OpenedInstance, SapMcpSession, WorkingCopy, server_workspace
from eng_harness.adapters.sap2000_mcp._state import ModelCheck as SapMcpModelCheck
from eng_harness.adapters.sap2000_mcp._state import SapMcpStateReader
from eng_harness.basis import BasisInvalid, StoreBasisPort
from eng_harness.ctx import Preview, PreviewItem
from eng_harness.errors import JournalIntegrityError, NotImplementedGap, ToolFailed
from eng_harness.journal import JournalReader
from eng_harness.ports import (
    HostInstance,
    HostLease,
    HostModelState,
    HostPort,
    Reconciliation,
    SavedModel,
    ServerCheck,
    ToolInfo,
    ToolPort,
    UnitsState,
)
from eng_harness.servers import (
    BuildPin,
    CallEffect,
    ConfigError,
    ServerConfig,
    ServerManager,
    ServersConfig,
    platform_inspector,
    platform_launcher,
)
from eng_harness.servers._buildcheck import (
    Observed,
    check_generic_build,
    observe_checkout,
    requires_standalone_checkout,
    standalone_checkout,
)
from eng_harness.servers._guard import ProcessGuard, StartedInstance
from eng_harness.servers._hostlock import HostLocks, default_lock_dir
from eng_harness.servers._launcher import ProcessLauncher
from eng_harness.servers._procinfo import ProcessIdentity, ProcessInspector
from eng_harness.servers._session import _min_build_for


@dataclass(frozen=True)
class AdapterPorts:
    """The ports of a run; `async with` enters and leaves its `ServerManager` (spec 0002 AC48).

    A multi-section run (lane 18) carries `_children`, one `AdapterPorts` per server section: entering enters
    each child in section order, and leaving leaves them all in reverse order (their lifetimes nest) even when
    one leaver fails. The composite's own `servers` is never entered; each child's manager is.
    """

    tool_port: ToolPort
    host_port: HostPort
    servers: ServerManager
    _children: tuple[AdapterPorts, ...] = field(default=())

    async def __aenter__(self) -> Self:
        if self._children:
            entered: list[AdapterPorts] = []
            try:
                for child in self._children:
                    await child.__aenter__()
                    entered.append(child)
            except BaseException as error:
                for done in reversed(entered):
                    with contextlib.suppress(BaseException):
                        await done.__aexit__(type(error), error, error.__traceback__)
                raise
            return self
        await self.servers.__aenter__()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        if self._children:
            failure: BaseException | None = None
            for child in reversed(self._children):
                try:
                    await child.__aexit__(*exc)
                except BaseException as error:
                    if failure is None:
                        failure = error
            if failure is not None:
                raise failure
            return None
        await self.servers.__aexit__(*exc)


class _RoutedTools:
    """The tool port of a run with `[cli_tools.*]` entries: each tool goes to the adapter that serves it (AC43)."""

    def __init__(self, csi: CsiToolPort, cli: CliToolPort, cli_tools: frozenset[str]) -> None:
        self._csi, self._cli, self._cli_tools = csi, cli, cli_tools

    def _serving(self, tool: str) -> CsiToolPort | CliToolPort:
        return self._cli if tool in self._cli_tools else self._csi

    async def describe(self, tool: str) -> ToolInfo:
        return await self._serving(tool).describe(tool)

    def unreleased_tools(self) -> dict[str, str]:
        return self._csi.unreleased_tools() | self._cli.unreleased_tools()

    async def call(self, tool: str, args: Mapping[str, JsonValue], *, op_id: str, model: str | None) -> Envelope:
        return await self._serving(tool).call(tool, args, op_id=op_id, model=model)

    def supports_reconcile(self, tool: str) -> bool:
        return self._serving(tool).supports_reconcile(tool)

    async def reconcile(self, tool: str, args: Mapping[str, JsonValue], op_id: str) -> Reconciliation:
        return await self._serving(tool).reconcile(tool, args, op_id)

    async def read_back(self, tool: str, args: Mapping[str, JsonValue]) -> Envelope | None:
        return await self._serving(tool).read_back(tool, args)

    async def preview(self, tool: str, args: Mapping[str, JsonValue]) -> Preview:
        """A CSI tool's preview as the CSI port gives it. A command-line tool changes no model of the run (the build
        tool writes only into its attempt folder and its own hidden host, spec 4.7) and its adapter stores no
        canonical arguments: its preview is one item that names the tool, with no reference, model or diff."""
        if tool not in self._cli_tools:
            return await self._csi.preview(tool, args)
        await self._cli.describe(tool)
        return Preview(
            items=(PreviewItem(id=tool, label=f"{tool}: command-line tool", refs=()),), diff_ref=None, models=()
        )


class _RunRevisions(Revisions):
    """Create the copies folder only at its first snapshot; construction precedes Engine.start's run-id check."""

    def target(self, working: Path) -> Path:
        target = super().target(working)
        target.parent.mkdir(parents=True, exist_ok=True)
        return target


class _FrozenTolerance:
    """Read the run's frozen basis, including at resume; missing evidence supplies no engineering value (AC44)."""

    def __init__(self, run_dir: Path, store: ResultStore) -> None:
        self._run_dir, self._basis = run_dir, StoreBasisPort(store)
        self._value: float | None = None

    def __call__(self) -> float | None:
        if self._value is not None:
            return self._value
        try:
            reader = JournalReader(self._run_dir)
            try:
                basis_ref = reader.header().basis_ref
            finally:
                reader.close()
            basis = self._basis.load(basis_ref).basis
        except JournalIntegrityError, BasisInvalid:
            return None
        field = basis.fields.get("checks.readback_relative_tolerance_ratio")
        if field is not None and isinstance(field.value, int | float) and not isinstance(field.value, bool):
            self._value = float(field.value)
        return self._value


class _RevitBinding(BaseModel):
    """Identity of a working document independently of the MCP role processes."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    document: Path
    model_id: ModelId
    instance: HostInstance


class _RevitBindings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    pipe_name: str
    models: dict[str, _RevitBinding]


class _RevitRunHostPort(RevitHostPort):
    """Retain the run's Revit bindings across engine processes (spec 0011 AC22)."""

    @property
    def _binding_path(self) -> Path:
        return self._run_dir / "adapter" / "revit-bindings.json"

    def load_bindings(self) -> None:
        try:
            bindings = _RevitBindings.model_validate_json(self._binding_path.read_bytes())
        except ValidationError, OSError:
            return
        if bindings.pipe_name != self._pipe_name:
            return
        for key, binding in bindings.models.items():
            if not binding.document.is_file():
                continue
            instance = binding.instance
            self._files[key], self._models[key] = binding.document, binding.model_id
            self._bound[key] = instance.instance_id
            self._instances[instance.instance_id] = instance

    async def working_copy(self, model_key: str, folder: Path) -> str:
        key = await super().working_copy(model_key, folder)
        self._persist()
        return key

    def register_engineer_save(self, model_key: str, *, fingerprint: str) -> None:
        super().register_engineer_save(model_key, fingerprint=fingerprint)
        self._persist()

    def _persist(self) -> None:
        bindings = _RevitBindings(
            pipe_name=self._pipe_name,
            models={
                name: _RevitBinding(
                    document=self._files[name], model_id=self._models[name], instance=self._instances[i]
                )
                for name, i in self._bound.items()
            },
        )
        path = self._binding_path
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            handle.write(bindings.model_dump_json())
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        if os.name == "posix":
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)


class _RevitRunToolPort(RevitToolPort):
    """Advance the model revision after a live or reconciled edit (spec 0011 AC22, AC29)."""

    def _record_edit(self, before: HostInfo) -> HostInfo:
        states = self._host.identity_store._states
        current = states.get(before.model_id)
        if current is None:
            return before
        if current.revision == before.model_revision:
            try:
                current = states.increment(before.model_id, before.model_revision, fingerprint=current.fingerprint)
            except ContractError as error:
                if error.detail.code is not ErrorCode.CONFLICT:
                    raise
                current = states.get(before.model_id)
                if current is None:
                    return before
        return before.model_copy(update={"model_revision": current.revision})

    def _store_result(
        self,
        tool: str,
        kind: str,
        payload: dict[str, JsonValue],
        host: HostInfo | None,
        inputs: Mapping[str, RefInput | LiteralInput],
        timing: tuple[Timestamp, int],
        reply: Mapping[str, JsonValue] | None = None,
        summary: dict[str, JsonValue] | None = None,
    ) -> SuccessEnvelope:
        if kind == _WRITE_RESULT and host is not None:
            host = self._record_edit(host)
        return super()._store_result(tool, kind, payload, host, inputs, timing, reply, summary)

    async def reconcile(self, tool: str, args: Mapping[str, JsonValue], op_id: str) -> Reconciliation:
        outcome = await super().reconcile(tool, args, op_id)
        if outcome.outcome != "applied":
            return outcome
        try:
            entry = self._revit_ledger.find(op_id)
            if entry is not None and entry.pre_image_ref is not None:
                result_id, _ = parse_ref(entry.pre_image_ref)
                before = self._store.get(result_id).producer.host
                if before is not None:
                    # A crash after advancing the revision can replay the same durable pre-image.
                    self._record_edit(before)
        except ContractError, KeyError, ValueError, OSError:
            # Revision bookkeeping cannot overturn an observed write outcome.
            return outcome
        return outcome


def _not_open() -> ContractError:
    return ContractError(ErrorCode.PRECONDITION_FAILED, "no unique open model", precondition=Precondition.model_open)


class _EtabsBinder:
    """The `ModelBinder` of the etabs-mcp tool port: the instance and identity a model key is bound to (spec 0016 4.4).

    It reads only the public surface of `EtabsHostPort` (`locate`, `model_state`, `read_units`, `started_instances`).
    `owned` is the launch ownership of spec 0002 4.4.2: true for an instance this run started, never for an
    attached one.
    """

    def __init__(self, *, host: EtabsHostPort, states: ModelStateStore, host_key: str, product: str) -> None:
        self._host, self._states, self._host_key, self._product = host, states, host_key, product

    async def binding(self, host_key: str, model: str | None, descriptor: ToolDescriptor) -> Binding:
        """The binding of `model` on its live instance; `PRECONDITION_FAILED` (`model_open`) when it is not open."""
        if model is None or host_key != self._host_key or (held := await self._host.locate(model)) is None:
            raise _not_open()
        state = await self._host.model_state(model, held.instance_id)
        if state.model_id is None or state.revision is None or held.pid is None:
            raise _not_open()
        units = await self._host.read_units(model, held.instance_id)
        launched = await self._host.started_instances(host_key)
        return Binding(
            target=HostTarget(product=self._product, pid=held.pid),
            units_system=units.expected or None,
            host=HostInfo(
                program=self._product.lower(), version="", model_id=state.model_id, model_revision=state.revision
            ),
            owned=any(instance.instance_id == held.instance_id for instance in launched),
        )

    def revision(self, model_id: str) -> int | None:
        """The model state's current revision; an identity the store does not track is untracked (spec 0002 4.5.9)."""
        state = self._states.get(model_id)
        return None if state is None else state.revision


def _opened_row(instance: Any) -> dict[str, Any]:
    """One opened-instance record of a run host port's persisted state (lane 17)."""
    return {
        "instance_id": instance.instance_id,
        "pid": instance.pid,
        "started_at": instance.started_at,
        "observed_at": str(instance.observed_at),
        "exe_name": instance.exe_name,
        "session": instance.session,
        "visible": instance.visible,
    }


def _opened_from_row(row: Any, factory: Any) -> Any | None:
    """Rebuild an opened instance from its persisted row, unowned (session `-1`); `None` when unusable."""
    if not isinstance(row, dict):
        return None
    try:
        return factory(
            instance_id=str(row["instance_id"]),
            pid=int(row["pid"]),
            started_at=str(row["started_at"]),
            observed_at=Timestamp(str(row["observed_at"])),
            exe_name=str(row["exe_name"]),
            session=-1,
            visible=bool(row.get("visible", False)),
        )
    except KeyError, TypeError, ValueError:
        return None


class SapRunHostPort:
    """Run HostPort glue over the SAP session and state reader (spec 0018 AC24)."""

    def __init__(
        self,
        *,
        identity: IdentityStore,
        states: ModelStateStore,
        sessions: ServerManager,
        inspector: ProcessInspector,
        locks: HostLocks,
        clock: Clock,
        ids: IdSource,
        run_dir: Path,
        files: Mapping[str, Path],
        server: str,
        config: ServerConfig,
        visible: bool,
        store: ResultStore,
        check: ServerCheck,
    ) -> None:
        self._identity, self._states, self._sessions, self._ids = identity, states, sessions, ids
        self._clock, self._server, self._host_key, self._locks = clock, server, config.host_key, locks
        self._store, self._check, self._run_dir = store, check, run_dir
        self._files = {key: path.resolve() for key, path in files.items()}
        self._opened: dict[str, WorkingCopy] = {}
        self._bound: dict[str, OpenedInstance] = {}
        self._session = SapMcpSession(
            sessions=sessions,
            guard=ProcessGuard(inspector, run_dir, host_exes=["SAP2000.exe"]),
            inspector=inspector,
            locks=locks,
            ids=ids,
            server=server,
            visible=visible,
            workspace=server_workspace(config.args),
        )

        async def call(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
            result = await sessions.call(server, "main", tool, arguments, effect)
            return result.model_dump(by_alias=True, mode="json")

        self._reader = SapMcpStateReader(call=call, ids=ids)
        self._load_run_state()

    def _persist_state(self) -> None:
        """Journal the copy bindings for a fresh port on a resume (cf. CSI `AdapterHostPort._persist`)."""
        path = self._run_dir / "adapter" / "sap_state.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "files": {key: str(item) for key, item in self._files.items()},
                    "bound": {key: _opened_row(item) for key, item in self._bound.items()},
                    "opened": {
                        key: {
                            "path": str(item.path),
                            "units": item.units,
                            "server_model_id": item.server_model_id,
                            "instance": _opened_row(item.instance),
                        }
                        for key, item in self._opened.items()
                    },
                }
            ),
            encoding="utf-8",
        )

    def _load_run_state(self) -> None:
        """Reload the bindings an earlier port persisted (constructor files win; instances rebuilt unowned)."""
        path = self._run_dir / "adapter" / "sap_state.json"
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
        bound = saved.get("bound")
        if isinstance(bound, dict):
            for key, row in bound.items():
                if (instance := _opened_from_row(row, OpenedInstance)) is not None:
                    self._bound[key] = instance
        opened = saved.get("opened")
        if isinstance(opened, dict):
            for key, row in opened.items():
                if not isinstance(row, dict):
                    continue
                instance = _opened_from_row(row.get("instance"), OpenedInstance)
                if instance is None:
                    continue
                self._opened[key] = WorkingCopy(
                    path=Path(str(row["path"])), instance=instance,
                    units=str(row["units"]), server_model_id=str(row["server_model_id"]),
                )  # fmt: skip

    async def preflight(self, min_builds: Mapping[str, str]) -> list[ServerCheck]:
        return await self._sessions.preflight(min_builds)

    def session_epoch(self, host_key: str) -> int:
        return self._sessions.session_epoch(host_key)

    async def acquire(self, host_key: str) -> HostLease:
        if host_key == self._host_key:
            instances = {item.instance_id: item for item in self._bound.values()}
            for instance in instances.values():
                if self._session.alive(instance):
                    self._locks.acquire(
                        "SAP2000", ProcessIdentity(instance.pid, instance.started_at, instance.exe_name)
                    )
        return HostLease(host_key=host_key, lease_id=self._ids.new_ulid())

    async def release(self, lease: HostLease) -> None:
        self._locks.release_all()

    async def working_copy(self, model_key: str, folder: Path) -> str:
        source = self._files[model_key]
        self._identity.resolve(source)
        opened = await self._session.working_copy(source, folder, self._clock.now())
        copy_key = f"{model_key}@copy"
        self._bound[copy_key] = opened.instance
        self._bound["__host__"] = opened.instance
        self._opened[copy_key] = opened
        self._files[copy_key] = opened.path
        self._persist_state()
        return f"{model_key}@copy"

    async def ensure_launched(self) -> OpenedInstance:
        instance = self._bound.get("__host__")
        if instance is not None and self._session.owns(instance) and self._session.alive(instance):
            return instance
        instance = await self._session.launch(self._clock.now())
        self._bound["__host__"] = instance
        return instance

    def owns(self, instance_id: str) -> bool:
        return any(
            item.instance_id == instance_id and self._session.owns(item) and self._session.alive(item)
            for item in self._bound.values()
        )

    async def locate(self, model_key: str) -> HostInstance | None:
        instance = self._bound.get(model_key)
        return (
            None
            if instance is None or not self._session.alive(instance)
            else HostInstance(
                instance_id=instance.instance_id,
                pid=instance.pid,
                # Lane 9b: process_started_at is the observed-at Timestamp (as on every sibling
                # adapter); the inspector's OS start string (FILETIME digits, "<boot>:<start>")
                # is not a Timestamp and never validated here.
                process_started_at=instance.observed_at,
                program="SAP2000",
            )
        )

    async def model_state(self, model_key: str, instance_id: str) -> HostModelState:
        instance = self._bound.get(model_key)
        if instance is None or instance.instance_id != instance_id:
            return HostModelState(loaded=False)
        read = await self._reader.read()
        resolution = self._identity.resolve(self._files[model_key])
        return HostModelState(
            loaded=True,
            model_id=resolution.model_id,
            revision=resolution.revision,
            fingerprint=read.fingerprint,
            file_sha256=hashlib.sha256(self._files[model_key].read_bytes()).hexdigest(),
        )

    async def check_model(self, model_key: str) -> Envelope:
        if model_key not in self._bound:
            raise ContractError(ErrorCode.PRECONDITION_FAILED, "not open", precondition=Precondition.model_open)
        started = self._clock.now()
        read = await self._reader.read()
        # Lane 9b: the HostPort check envelope is the registered issues.model_check/1 (ports.py);
        # the sap finding list (harness.model_check/1) is not in any harness registry, so storing
        # it raised KindNotRegistered on every live run. The issues already are contract
        # ModelIssues; the summary recounts them (clean means no errors, as the contract defines).
        sap_check = read.payloads["harness.model_check/1"]
        if not isinstance(sap_check, SapMcpModelCheck):
            raise ContractError(ErrorCode.HOST_ERROR, "the sap check payload is not a sap ModelCheck")
        errors = sum(issue.severity is Severity.ERROR for issue in sap_check.issues)
        warnings = sum(issue.severity is Severity.WARNING for issue in sap_check.issues)
        infos = sum(issue.severity is Severity.INFO for issue in sap_check.issues)
        summary = CheckModelSummary(errors=errors, warnings=warnings, infos=infos, clean=errors == 0)
        payload = ContractModelCheck(summary=summary, issues=sap_check.issues).model_dump(mode="json")
        return make_envelope(
            self._store,
            tool="sap2000-mcp/sap_check_model",
            kind="issues.model_check/1",
            payload=payload,
            summary=summary.model_dump(mode="json"),
            reply={"ok": True},
            check=self._check,
            host=None,
            inputs={},
            started_at=started,
            duration_ms=0,
        )

    async def save(self, model_key: str, role: str) -> SavedModel:
        await self._session.save()
        path = self._files[model_key]
        read = await self._reader.read()
        state = self._identity.record_save(self._identity.resolve(path).model_id, path, read.fingerprint)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        return SavedModel(
            model_id=state.model_id,
            revision=state.revision,
            fingerprint=read.fingerprint,
            file_sha256=digest,
            file_name=path.name,
        )

    async def read_units(self, model_key: str, instance_id: str) -> UnitsState:
        instance = self._bound.get(model_key)
        loaded = instance is not None and instance.instance_id == instance_id
        if not loaded:
            return UnitsState(loaded=False, ok=True, present=None, expected="")
        present = (await self._reader.read()).status.units
        expected = self._opened[model_key].units
        return UnitsState(loaded=True, ok=present == expected, present=present, expected=expected)

    async def restore(self, model_key: str, saved: SavedModel) -> HostInstance:
        instance = await self._session.restore(
            self._files[model_key], saved.file_sha256, self._bound.get(model_key), self._clock.now()
        )
        self._bound[model_key] = instance
        self._bound["__host__"] = instance
        self._persist_state()
        return HostInstance(
            instance_id=instance.instance_id,
            pid=instance.pid,
            process_started_at=instance.observed_at,  # lane 9b: see locate() above
            program="SAP2000",
        )

    def model_files(self, model_key: str) -> tuple[Path, ...]:
        return (self._files[model_key],)

    async def started_instances(self, host_key: str) -> list[HostInstance]:
        if host_key != self._host_key:
            return []
        instances: dict[str, HostInstance] = {}
        for key, opened in self._bound.items():
            if self._session.owns(opened) and (instance := await self.locate(key)) is not None:
                instances[instance.instance_id] = instance
        return list(instances.values())

    async def close_started(self, host_key: str, instances: Sequence[HostInstance]) -> None:

        if host_key != self._host_key:
            return
        requested = {instance.instance_id for instance in instances}
        opened = [item for item in self._bound.values() if item.instance_id in requested]
        await self._session.close(
            [
                StartedInstance(pid=item.pid, started_at=item.started_at, program=item.exe_name, visible=item.visible)
                for item in opened
            ]
        )


class _SapBinder:
    """Tool model binding over the run's SAP HostPort."""

    def __init__(self, host: SapRunHostPort, states: ModelStateStore, host_key: str, product: str) -> None:
        self._host, self._states, self._host_key, self._product = host, states, host_key, product

    async def binding(self, host_key: str, model: str | None, descriptor: ToolDescriptor) -> Binding:
        del descriptor
        if host_key != self._host_key:
            raise _not_open()
        if model is not None:
            held = await self._host.locate(model)
            if held is None or held.pid is None:
                raise _not_open()
            state = await self._host.model_state(model, held.instance_id)
            if state.model_id is None or state.revision is None:
                raise _not_open()
            return Binding(
                target=HostTarget(product=self._product, pid=held.pid),
                host=HostInfo(
                    program=self._product.lower(), version="", model_id=state.model_id, model_revision=state.revision
                ),
                owned=self._host.owns(held.instance_id),
            )
        instance = await self._host.ensure_launched()
        return Binding(
            target=HostTarget(product=self._product, pid=instance.pid), owned=self._host.owns(instance.instance_id)
        )

    def revision(self, model_id: str) -> int | None:
        state = self._states.get(model_id)
        return None if state is None else state.revision


class SafeRunHostPort:
    """Run HostPort glue over the SAFE session and state reader (spec 0017 AC28)."""

    def __init__(
        self,
        *,
        identity: IdentityStore,
        states: ModelStateStore,
        sessions: ServerManager,
        inspector: ProcessInspector,
        locks: HostLocks,
        clock: Clock,
        ids: IdSource,
        run_dir: Path,
        files: Mapping[str, Path],
        server: str,
        config: ServerConfig,
        visible: bool,
        store: ResultStore,
        check: ServerCheck,
    ) -> None:
        self._identity, self._states, self._sessions, self._ids = identity, states, sessions, ids
        self._clock, self._server, self._host_key, self._locks = clock, server, config.host_key, locks
        self._store, self._check, self._run_dir = store, check, run_dir
        self._files = {key: path.resolve() for key, path in files.items()}
        self._opened: dict[str, _SafeWorkingCopy] = {}
        self._bound: dict[str, _SafeOpenedInstance] = {}
        self._session = SafeMcpSession(
            sessions=sessions,
            guard=ProcessGuard(inspector, run_dir, host_exes=["SAFE.exe"]),
            inspector=inspector,
            locks=locks,
            ids=ids,
            server=server,
            visible=visible,
        )

        async def call(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
            result = await sessions.call(server, "main", tool, arguments, effect)
            return result.model_dump(by_alias=True, mode="json")

        self._call = call
        self._reader = SafeStateReader(call=call, ids=ids)
        self._load_run_state()

    def _persist_state(self) -> None:
        """Journal the copy bindings for a fresh port on a resume (cf. CSI `AdapterHostPort._persist`)."""
        path = self._run_dir / "adapter" / "safe_state.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "files": {key: str(item) for key, item in self._files.items()},
                    "bound": {key: _opened_row(item) for key, item in self._bound.items()},
                    "opened": {
                        key: {
                            "path": str(item.path),
                            "units": item.units,
                            "server_model_id": item.server_model_id,
                            "instance": _opened_row(item.instance),
                        }
                        for key, item in self._opened.items()
                    },
                }
            ),
            encoding="utf-8",
        )

    def _load_run_state(self) -> None:
        """Reload the bindings an earlier port persisted (constructor files win; instances rebuilt unowned)."""
        path = self._run_dir / "adapter" / "safe_state.json"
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
        bound = saved.get("bound")
        if isinstance(bound, dict):
            for key, row in bound.items():
                if (instance := _opened_from_row(row, _SafeOpenedInstance)) is not None:
                    self._bound[key] = instance
        opened = saved.get("opened")
        if isinstance(opened, dict):
            for key, row in opened.items():
                if not isinstance(row, dict):
                    continue
                instance = _opened_from_row(row.get("instance"), _SafeOpenedInstance)
                if instance is None:
                    continue
                self._opened[key] = _SafeWorkingCopy(
                    path=Path(str(row["path"])), instance=instance,
                    units=str(row["units"]), server_model_id=str(row["server_model_id"]),
                )  # fmt: skip

    async def preflight(self, min_builds: Mapping[str, str]) -> list[ServerCheck]:
        return await self._sessions.preflight(min_builds)

    def session_epoch(self, host_key: str) -> int:
        return self._sessions.session_epoch(host_key)

    async def acquire(self, host_key: str) -> HostLease:
        if host_key == self._host_key:
            instances = {item.instance_id: item for item in self._bound.values()}
            for instance in instances.values():
                if self._session.alive(instance):
                    self._locks.acquire("SAFE", ProcessIdentity(instance.pid, instance.started_at, instance.exe_name))
        return HostLease(host_key=host_key, lease_id=self._ids.new_ulid())

    async def release(self, lease: HostLease) -> None:
        self._locks.release_all()

    async def working_copy(self, model_key: str, folder: Path) -> str:
        source = self._files[model_key]
        self._identity.resolve(source)
        opened = await self._session.working_copy(
            source, folder, self._clock.now(), instance=self._bound.get("__host__")
        )
        copy_key = f"{model_key}@copy"
        self._bound[copy_key] = opened.instance
        self._bound["__host__"] = opened.instance
        self._opened[copy_key] = opened
        self._files[copy_key] = opened.path
        self._persist_state()
        return f"{model_key}@copy"

    async def open_original(self, model_key: str) -> Path:
        """Open the file of `model_key` on the run's own instance and bind it (cf. `EtabsHostPort.open_original`)."""
        try:
            source = self._files[model_key]
        except KeyError:
            raise ContractError(ErrorCode.NOT_FOUND, f"no file is bound for {model_key}", received=model_key) from None
        self._identity.resolve(source)
        opened = await self._session.open_model(source, self._bound.get("__host__"), self._clock.now())
        status = await _safe_invoke_tool(self._call, self._ids, "safe_get_model_status", {})
        data = status["data"]
        units = data.get("present_units")
        server_model_id = data.get("model_id")
        if not isinstance(units, str) or not units or not isinstance(server_model_id, str) or not server_model_id:
            raise ContractError(
                ErrorCode.INTERNAL,
                "safe_get_model_status gave no usable present_units/model_id",
                incident_id=self._ids.new_ulid(),
            )
        self._bound[model_key] = opened
        self._bound["__host__"] = opened
        # `read_units` reads the expected units from `_opened[model_key]`; `working_copy` fills it the same way.
        self._opened[model_key] = _SafeWorkingCopy(
            path=source, instance=opened, units=units, server_model_id=server_model_id
        )
        self._persist_state()
        return source

    async def ensure_launched(self) -> _SafeOpenedInstance:
        instance = self._bound.get("__host__")
        if instance is not None and self._session.owns(instance) and self._session.alive(instance):
            return instance
        instance = await self._session.launch(self._clock.now())
        self._bound["__host__"] = instance
        return instance

    def owns(self, instance_id: str) -> bool:
        return any(
            item.instance_id == instance_id and self._session.owns(item) and self._session.alive(item)
            for item in self._bound.values()
        )

    async def locate(self, model_key: str) -> HostInstance | None:
        instance = self._bound.get(model_key)
        if instance is None and model_key in self._files:
            # SAFE launches its own instance (spec 0017): nothing has the run's file open until the run
            # opens it, so the first bind of a known file opens the original on the launched instance --
            # the launch-mode counterpart of the ETABS attach rebind by status path. A key that was bound
            # and died stays unlocated (never reopened implicitly, cf. `started_instances`).
            await self.open_original(model_key)
            instance = self._bound.get(model_key)
        return (
            None
            if instance is None or not self._session.alive(instance)
            else HostInstance(
                instance_id=instance.instance_id,
                pid=instance.pid,
                process_started_at=instance.observed_at,
                program="SAFE",
            )
        )

    async def model_state(self, model_key: str, instance_id: str) -> HostModelState:
        instance = self._bound.get(model_key)
        if instance is None or instance.instance_id != instance_id:
            return HostModelState(loaded=False)
        read = await self._reader.read()
        resolution = self._identity.resolve(self._files[model_key])
        return HostModelState(
            loaded=True,
            model_id=resolution.model_id,
            revision=resolution.revision,
            fingerprint=read.fingerprint,
            file_sha256=hashlib.sha256(self._files[model_key].read_bytes()).hexdigest(),
        )

    async def check_model(self, model_key: str) -> Envelope:
        if model_key not in self._bound:
            raise ContractError(ErrorCode.PRECONDITION_FAILED, "not open", precondition=Precondition.model_open)
        started = self._clock.now()
        reply = await _safe_invoke_tool(self._call, self._ids, "safe_check_model", {})
        issues = _safe_map_check_issues(reply["data"].get("issues"))
        issues.extend(_safe_soil_issues(await _safe_read_area_details(self._call, self._ids)))
        status = await _safe_invoke_tool(self._call, self._ids, "safe_get_model_status", {})
        if status["data"].get("locked") is True:
            issues.append(
                ModelIssue(
                    severity=Severity.INFO,
                    code="MODEL_LOCKED",
                    subject=Subject(kind=SubjectKind.MODEL, id="model"),
                    message="the model is locked",
                )
            )
        summary = CheckModelSummary(
            errors=sum(1 for issue in issues if issue.severity is Severity.ERROR),
            warnings=sum(1 for issue in issues if issue.severity is Severity.WARNING),
            infos=sum(1 for issue in issues if issue.severity is Severity.INFO),
            clean=not any(issue.severity is Severity.ERROR for issue in issues),
        )
        return make_envelope(
            self._store,
            tool="safe-mcp/safe_check_model",
            kind="issues.model_check/1",
            payload=ModelCheck(summary=summary, issues=issues).model_dump(mode="json"),
            summary=summary.model_dump(mode="json"),
            reply={"ok": True},
            check=self._check,
            host=None,
            inputs={},
            started_at=started,
            duration_ms=0,
        )

    async def save(self, model_key: str, role: str) -> SavedModel:
        await self._session.save()
        path = self._files[model_key]
        read = await self._reader.read()
        state = self._identity.record_save(self._identity.resolve(path).model_id, path, read.fingerprint)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        return SavedModel(
            model_id=state.model_id,
            revision=state.revision,
            fingerprint=read.fingerprint,
            file_sha256=digest,
            file_name=path.name,
        )

    async def read_units(self, model_key: str, instance_id: str) -> UnitsState:
        instance = self._bound.get(model_key)
        loaded = instance is not None and instance.instance_id == instance_id
        if not loaded:
            return UnitsState(loaded=False, ok=True, present=None, expected="")
        present = (await self._reader.read()).status.units
        expected = self._opened[model_key].units
        return UnitsState(loaded=True, ok=present == expected, present=present, expected=expected)

    async def restore(self, model_key: str, saved: SavedModel) -> HostInstance:
        bound = self._bound.get(model_key)
        if bound is not None and self._session.alive(bound) and not self._session.owns(bound):
            instance = await self._session.reopen(bound, self._files[model_key], saved.file_sha256)
        else:
            instance = await self._session.restore(self._files[model_key], saved.file_sha256, bound, self._clock.now())
        self._bound[model_key] = instance
        self._bound["__host__"] = instance
        self._persist_state()
        return HostInstance(
            instance_id=instance.instance_id,
            pid=instance.pid,
            process_started_at=instance.observed_at,
            program="SAFE",
        )

    def model_files(self, model_key: str) -> tuple[Path, ...]:
        return (self._files[model_key],)

    def model_path(self, model_key: str) -> Path | None:
        """The file behind `model_key` (a working copy included), or `None` when the run holds none."""
        return self._files.get(model_key)

    async def started_instances(self, host_key: str) -> list[HostInstance]:
        if host_key != self._host_key:
            return []
        instances: dict[str, HostInstance] = {}
        for key, opened in self._bound.items():
            if self._session.owns(opened) and (instance := await self.locate(key)) is not None:
                instances[instance.instance_id] = instance
        return list(instances.values())

    async def close_started(self, host_key: str, instances: Sequence[HostInstance]) -> None:

        if host_key != self._host_key:
            return
        requested = {instance.instance_id for instance in instances}
        opened = [item for item in self._bound.values() if item.instance_id in requested]
        await self._session.close(
            [
                StartedInstance(pid=item.pid, started_at=item.started_at, program=item.exe_name, visible=item.visible)
                for item in opened
            ]
        )


class _SafeBinder:
    """Tool model binding over the run's SAFE HostPort."""

    def __init__(self, host: SafeRunHostPort, states: ModelStateStore, host_key: str, product: str) -> None:
        self._host, self._states, self._host_key, self._product = host, states, host_key, product

    def model_file(self, model_key: str) -> Path | None:
        """The file behind `model_key`, for the tool port's save verification (lane 12, review 7.1)."""
        return self._host.model_path(model_key)

    async def binding(self, host_key: str, model: str | None, descriptor: ToolDescriptor) -> Binding:
        del descriptor
        if host_key != self._host_key:
            raise _not_open()
        if model is not None:
            held = await self._host.locate(model)
            if held is None or held.pid is None:
                raise _not_open()
            state = await self._host.model_state(model, held.instance_id)
            if state.model_id is None or state.revision is None:
                raise _not_open()
            return Binding(
                target=HostTarget(product=self._product, pid=held.pid),
                host=HostInfo(
                    program=self._product.lower(), version="", model_id=state.model_id, model_revision=state.revision
                ),
                owned=self._host.owns(held.instance_id),
            )
        instance = await self._host.ensure_launched()
        return Binding(
            target=HostTarget(product=self._product, pid=instance.pid), owned=self._host.owns(instance.instance_id)
        )

    def revision(self, model_id: str) -> int | None:
        state = self._states.get(model_id)
        return None if state is None else state.revision


class _RevitMcpBinder:
    """Tool model binding over the run's revit-mcp HostPort (spec 0019 section 4.12).

    The binding target is the bound instance's pid; the bound document's stamped `model_id` rides
    in the tool port's durable ledger target, read from the host port. `owned` is always false:
    the adapter never starts Revit.
    """

    def __init__(self, host: Any, states: ModelStateStore, host_key: str) -> None:
        self._host, self._states, self._host_key = host, states, host_key

    async def binding(self, host_key: str, model: str | None, descriptor: ToolDescriptor) -> Binding:
        del descriptor
        if model is None or host_key != self._host_key or (held := await self._host.locate(model)) is None:
            raise _not_open()
        state = await self._host.model_state(model, held.instance_id)
        if state.model_id is None or state.revision is None or held.pid is None:
            raise _not_open()
        return Binding(
            target=HostTarget(product="Revit", pid=held.pid),
            host=HostInfo(program="revit", version="", model_id=state.model_id, model_revision=state.revision),
        )

    def revision(self, model_id: str) -> int | None:
        """The model state's current revision; an identity the store does not track is untracked."""
        state = self._states.get(model_id)
        return None if state is None else state.revision


def _generic_profile_text(name: str) -> str:
    """The text of the reviewed profile `profiles/<name>.toml` (spec 0022 4.2); tests monkeypatch this lookup."""
    path = importlib.resources.files("eng_harness.adapters.generic_mcp") / "profiles" / f"{name}.toml"
    try:
        return path.read_text(encoding="utf-8")
    except OSError as error:
        raise GenericProfileError(f"{name}.toml: {error}") from error


_GENERIC_GAP = "G-0022-H1"  # drawing sessions through a profiled server (spec 0022 section 4.9)


def _generic_gap(method: str) -> NotImplementedGap:
    """The `NotImplementedGap` of a drawing lifecycle method of the generic run host port (spec 0022 section 4.9)."""
    return NotImplementedGap(
        f"{method}: drawing sessions through a profiled server (spec 0021 section 4.3 and 4.4), planned as a"
        " later task",
        evidence=(_GENERIC_GAP,),
    )


class _LazyGenericToolPort:
    """The `ToolPort` of a generic-mcp section, building the real `GenericToolPort` at its first use (spec 0022 4.9).

    An unprofiled tool is answered from the profile with `INVALID_ARGUMENT` and no server is started (AC3).
    """

    def __init__(
        self,
        *,
        profile: GenericProfile,
        config: ServersConfig,
        server: str,
        role: str,
        servers: ServerManager,
        store: ResultStore,
        ledger: WriteLedger,
        clock: Clock,
        ids: IdSource,
        check: ServerCheck,
        engine_pid: int,
        run_dir: Path,
        workspace_root: Path,
    ) -> None:
        self._profile, self._config = profile, config
        self._server, self._role, self._servers, self._store = server, role, servers, store
        self._ledger, self._clock, self._ids, self._check = ledger, clock, ids, check
        self._engine_pid = engine_pid
        # B-990 (spec 0022 section 4.7): declared path arguments may resolve only inside these roots.
        self._allowed_roots = (run_dir, workspace_root)
        self._port: GenericToolPort | None = None

    def _profiled(self, tool: str) -> None:
        try:
            self._profile.descriptor(tool)
        except KeyError:
            raise ContractError(ErrorCode.INVALID_ARGUMENT, f"{tool} is not profiled", field="tool") from None

    async def _ensure(self) -> GenericToolPort:
        if self._port is None:
            listed = await self._servers.list_tools(self._server, self._role)
            schemas = {tool.name: tool.input_schema for tool in listed}
            check_profile_schemas(self._profile, schemas)
            # A profiled file-based server has no host instance, so the ledger target names the profiled server
            # and the journaling engine process.
            self._port = GenericToolPort(
                profile=self._profile,
                schemas=schemas,
                target=HostTarget(product=self._profile.server, pid=self._engine_pid),
                config=self._config,
                server=self._server,
                caller=self._servers,
                store=self._store,
                ledger=self._ledger,
                clock=self._clock,
                ids=self._ids,
                check=self._check,
                allowed_roots=self._allowed_roots,
            )
        return self._port

    async def describe(self, tool: str) -> ToolInfo:
        if self._port is None:
            self._profiled(tool)
        return await (await self._ensure()).describe(tool)

    def unreleased_tools(self) -> Mapping[str, str]:
        return {} if self._port is None else self._port.unreleased_tools()

    async def call(
        self, tool: str, args: Mapping[str, JsonValue], *, op_id: str, model: str | None, approved: bool = True
    ) -> Envelope:
        # The engine calls this port after its own approval gate (the ToolPort protocol carries no approval
        # flag, as with the CSI port, which sends `confirm` per descriptor), so a call that reaches here
        # through the engine is approved. A direct `GenericToolPort` call keeps the AC6 rule: no approval,
        # no `confirm`.
        if self._port is None:
            self._profiled(tool)
        return await (await self._ensure()).call(tool, args, op_id=op_id, model=model, approved=approved)

    def supports_reconcile(self, tool: str) -> bool:
        if self._port is not None:
            return self._port.supports_reconcile(tool)
        try:
            entry = self._profile.descriptor(tool)
        except KeyError:
            return False
        return entry.effect == "write" and entry.reconcile_tool is not None

    async def reconcile(self, tool: str, args: Mapping[str, JsonValue], op_id: str) -> Reconciliation:
        if self._port is None:
            self._profiled(tool)
        return await (await self._ensure()).reconcile(tool, args, op_id)

    async def read_back(self, tool: str, args: Mapping[str, JsonValue]) -> Envelope | None:
        if self._port is None:
            self._profiled(tool)
        return await (await self._ensure()).read_back(tool, args)

    async def preview(self, tool: str, args: Mapping[str, JsonValue]) -> Preview:
        if self._port is None:
            self._profiled(tool)
        # The engine previews a write before it mints the step's `op_id`, but a profiled write's schema
        # requires its `op_id` parameter, so the preview would always fail validation through the engine.
        # Inject a placeholder the preview only validates and stores; the real call carries the step's.
        entry = self._profile.descriptor(tool)
        shown = dict(args)
        if entry.op_id_param is not None and entry.op_id_param not in shown:
            shown[entry.op_id_param] = "preview"
        return await (await self._ensure()).preview(tool, shown)


class _GenericRunHostPort:
    """The run host port of a generic-mcp section: no host program, no machine lock (spec 0022 section 4.9)."""

    def __init__(
        self,
        *,
        profile: GenericProfile,
        server: str,
        role: str,
        servers: ServerManager,
        command: str,
        ids: IdSource,
        pin: BuildPin,
        args: tuple[str, ...] = (),
        fingerprint_pin: str | None = None,
    ) -> None:
        self._profile, self._server, self._role = profile, server, role
        self._servers, self._command, self._ids = servers, command, ids
        self._pin, self._args = pin, args
        self._fingerprint_pin = fingerprint_pin

    async def preflight(self, min_builds: Mapping[str, str]) -> list[ServerCheck]:
        """The generic build check against the profile pin, over the live tool list and server info."""
        try:
            listed = await self._servers.list_tools(self._server, self._role)
        except ToolFailed as error:
            # As in ServerManager.preflight: a start or live-read failure is an unchecked ServerCheck, so the
            # engine refuses the run with SERVER_CHECK_FAILED instead of crashing.
            build = f"{(self._pin.sasaah_commit or '')[:12]}+{(self._pin.exe_sha256 or '')[:12]}"
            return [
                ServerCheck(
                    server=self._server,
                    build=build,
                    min_build=_min_build_for(min_builds, self._server, "generic-mcp"),
                    fingerprint="",
                    expected_fingerprint="",
                    ok=False,
                    reason=error.detail.message,
                )
            ]
        try:
            exe_sha256 = hashlib.sha256(Path(self._command).read_bytes()).hexdigest()
        except OSError:
            exe_sha256 = ""
        seen = Observed(
            exe_sha256=exe_sha256,
            server_info=self._servers.server_info(self._server, self._role),
            tools={tool.name: tool.input_schema for tool in listed},
            status={},
        )
        # Lane 20: an owner-pinned profile also pins the `--project`/entry-point checkout,
        # fail closed when the section must name one but named none; a third-party profile
        # pins no commit and is unaffected, and an interpreter section keeps today's check.
        expectation = self._profile.build_expectation()
        if self._fingerprint_pin:
            expectation = replace(expectation, tool_fingerprint=self._fingerprint_pin)
        checkout = None
        fail_closed = False
        if expectation.server_commit is not None and expectation.uv_lock_sha256 is not None:
            path = standalone_checkout(self._command, self._args)
            checkout = observe_checkout(path) if path is not None else None
            fail_closed = requires_standalone_checkout(self._command, self._args)
        return [check_generic_build(self._server, expectation, seen, checkout, fail_closed=fail_closed)]

    def session_epoch(self, host_key: str) -> int:
        return self._servers.session_epoch(host_key)

    async def acquire(self, host_key: str) -> HostLease:
        return HostLease(host_key=host_key, lease_id=self._ids.new_ulid())

    async def release(self, lease: HostLease) -> None:
        del lease

    async def locate(self, model_key: str) -> HostInstance | None:
        raise _generic_gap("locate")

    async def model_state(self, model_key: str, instance_id: str) -> HostModelState:
        raise _generic_gap("model_state")

    async def check_model(self, model_key: str) -> Envelope:
        raise _generic_gap("check_model")

    async def save(self, model_key: str, role: str) -> SavedModel:
        raise _generic_gap("save")

    async def read_units(self, model_key: str, instance_id: str) -> UnitsState:
        raise _generic_gap("read_units")

    async def working_copy(self, model_key: str, folder: Path) -> str:
        raise _generic_gap("working_copy")

    async def restore(self, model_key: str, saved: SavedModel) -> HostInstance:
        raise _generic_gap("restore")

    def model_files(self, model_key: str) -> tuple[Path, ...]:
        raise _generic_gap("model_files")

    async def started_instances(self, host_key: str) -> list[HostInstance]:
        del host_key
        return []

    async def close_started(self, host_key: str, instances: Sequence[HostInstance]) -> None:
        del host_key, instances


def _cli_port(
    config: ServersConfig,
    workspace: Workspace,
    run_dir: Path,
    clock: Clock,
    ids: IdSource,
    launcher: ProcessLauncher,
    inspector: ProcessInspector,
) -> CliToolPort | None:
    """The port of the `[cli_tools.*]` entries, `None` without any; `ConfigError` for an entry it cannot serve.

    Its `harness.cli_run/1` results go through a store over the run's workspace whose registry holds that kind, which
    `HARNESS_KINDS` does not register (spec 0002 A1 lists it, `_kinds.py` is outside plan task T19b; see the CHANGELOG).
    """
    if not config.cli_tools:
        return None
    store = ResultStore(workspace, HARNESS_KINDS.extend(CLI_KINDS), ids, clock)
    try:
        return CliToolPort(
            config=config, store=store, launcher=launcher, run_dir=run_dir, clock=clock, inspector=inspector
        )
    except ValueError as error:
        raise ConfigError("cli_tools", str(error)) from error


_LOCAL_TOOL_MODULES: Mapping[str, str] = {
    "sasaah-csi-mcp": "eng_harness.adapters.csi._tools",
    "etabs-mcp": "eng_harness.adapters.etabs_mcp._tools",
    "safe-mcp": "eng_harness.adapters.safe_mcp._tools",
    "sasaah-revit-mcp": "eng_harness.adapters.revit._tools",
}
"""The `_tools` module holding each adapter's own `LOCAL_TOOLS` table (the `_local` pattern); an adapter
absent here serves no adapter-local tool. The tool names themselves are never listed here."""


def _adapter_local_tool_names(adapter: str) -> frozenset[str]:
    """The adapter-local tool names of `adapter`, read from its own `LOCAL_TOOLS` table.

    The composed local reads (for example `etabs_read_model_state`) are in no packaged allowlist file and
    may be absent from a section's loaded allowlist, so `_multi_ports` unions them into the served set
    from the adapter's table itself.
    """
    module_name = _LOCAL_TOOL_MODULES.get(adapter)
    if module_name is None:
        return frozenset()
    tools = getattr(importlib.import_module(module_name), "LOCAL_TOOLS", ())
    return frozenset(tool.name for tool in tools)


def _section_tool_names(port: ToolPort) -> frozenset[str]:
    """The tool names one section's port serves: its own served allowlist (which includes its composed local
    reads, not only the packaged allowlist file), its generic profile, or its CSI-plus-cli routing."""
    allowlist = getattr(port, "_allowlist", None)
    if allowlist is not None:
        return frozenset(tool.name for tool in allowlist.tools)
    profile = getattr(port, "_profile", None)
    if profile is not None:
        return frozenset(tool.name for tool in profile.tools)
    csi = getattr(port, "_csi", None)
    if csi is not None:
        return _section_tool_names(csi) | frozenset(getattr(port, "_cli_tools", frozenset()))
    return frozenset()


def _multi_ports(
    config: ServersConfig,
    workspace: Workspace,
    store: ResultStore,
    run_dir: Path,
    clock: Clock,
    ids: IdSource,
    *,
    inspector: ProcessInspector | None,
    launcher: ProcessLauncher | None,
    lock_dir: Path | None,
    files: Mapping[str, Path] | None,
    checks: Mapping[str, ServerCheck] | None,
    allowlists: Mapping[str, Callable[[str | None], Allowlist]] | None,
    visible: bool,
    loaded: Mapping[str, Allowlist],
    generic_profiles: Mapping[str, GenericProfile],
) -> AdapterPorts:
    """Wire one run over several server sections (lane 18, option A of docs/build/proposals/multi-server-runs.md).

    Each section's ports are built exactly as the single-section path builds them, on a `ServersConfig` holding
    only that section (the shared `host_programs`, and the shared `cli_tools` for a CSI section, which is the
    one that serves them) and with the `files` subset routed to it. The result's tool port routes each tool to
    the section whose loaded allowlist or profile serves it; its host port routes by `host_key` and by the model
    map of `route_models` (plus each model's `@copy` key). Model routing is settled — and refused when a model
    is claimed by no section or several — before any section is built, so nothing is started or sent.
    """
    routed = route_models(files or {}, config.servers, config.model_servers, generic_profiles)
    children: dict[str, AdapterPorts] = {}
    for name, section in config.servers.items():
        # A copy, not a rebuild: the section is already validated (its standalone pin is normalized), and
        # revalidating it would refuse its own normalized build fields.
        sub_config = config.model_copy(
            update={
                "servers": {name: section},
                "cli_tools": config.cli_tools if section.adapter == "sasaah-csi-mcp" else {},
                "model_servers": {},
            }
        )
        subset = {key: path for key, path in (files or {}).items() if routed[key] == name}
        children[name] = build_ports(
            sub_config,
            workspace,
            store,
            run_dir,
            clock,
            ids,
            inspector=inspector,
            launcher=launcher,
            lock_dir=lock_dir,
            files=subset,
            checks=checks,
            allowlists=allowlists,
            visible=visible,
        )
    tool_sections: dict[str, tuple[ToolPort, frozenset[str]]] = {}
    host_sections: dict[str, tuple[HostPort, str]] = {}
    for name, section in config.servers.items():
        tools = _section_tool_names(children[name].tool_port)
        if not tools:
            if section.adapter == "generic-mcp":
                tools = frozenset(tool.name for tool in generic_profiles[name].tools)
            else:
                tools = frozenset(tool.name for tool in loaded[name].tools)
        if section.adapter == "sasaah-csi-mcp":
            tools = tools | frozenset(config.cli_tools)
        # Adapter-local composed tools are in no allowlist file; each section serves its own (lane 18).
        tools = tools | _adapter_local_tool_names(section.adapter)
        tool_sections[name] = (children[name].tool_port, tools)
        host_sections[name] = (children[name].host_port, section.host_key)
    model_sections = {
        **{f"{key}@copy": section for key, section in routed.items() if not key.endswith("@copy")},
        **routed,
    }
    try:
        tool_port: ToolPort = RoutedToolPort(tool_sections)
        host_port: HostPort = RoutedHostPort(host_sections, model_sections, servers=config.servers)
    except ValueError as error:
        raise ConfigError("servers", str(error)) from error
    # The composite's own manager is never entered (each child's is, through `_children`); it only satisfies
    # the `AdapterPorts.servers` field of a multi-section run.
    servers = ServerManager(config, run_dir, launcher=launcher)
    return AdapterPorts(tool_port, host_port, servers, _children=tuple(children.values()))


def build_ports(
    config: ServersConfig,
    workspace: Workspace,
    store: ResultStore,
    run_dir: Path,
    clock: Clock,
    ids: IdSource,
    *,
    inspector: ProcessInspector | None = None,
    launcher: ProcessLauncher | None = None,
    lock_dir: Path | None = None,
    files: Mapping[str, Path] | None = None,
    checks: Mapping[str, ServerCheck] | None = None,
    allowlists: Mapping[str, Callable[[str | None], Allowlist]] | None = None,
    visible: bool = False,
) -> AdapterPorts:
    """Wire CSI ports for the server product and command-line tools (spec 0002 4.1, AC41, AC43 to AC45; spec 0008 4.1).

    Enter the result around Engine.start/resume. No process starts here. Each `[cli_tools.*]` entry is served by the
    command-line tool adapter beside the CSI tools (AC43); unsupported server adapters/configurations and a
    command-line tool the adapter has no argument model for raise ConfigError rather than silently losing a capability.
    """
    from dataclasses import replace as _replace

    from eng_harness.adapters.idea import idea_allowlist
    from eng_harness.adapters.idea._toolport import IdeaRunHostPort, IdeaToolPort
    from eng_harness.adapters.revit import revit_allowlist
    from eng_harness.kinds.idea import IDEA_KINDS

    idea_adapter = "sasaah-idea-mcp"
    loaders: dict[str, Callable[[str | None], Allowlist]] = {
        "sasaah-csi-mcp": csi_allowlist,
        idea_adapter: idea_allowlist,
        **(allowlists or {}),
        "sasaah-revit-mcp": lambda _route: revit_allowlist(),
        # The etabs-mcp section loads its allowlist here; its ports are wired by the dispatch below (spec 0016 T13).
        "etabs-mcp": lambda _route: etabs_mcp_allowlist(),
        # The safe-mcp section loads its allowlist here; its ports are wired by the dispatch below (spec 0017 T15).
        "safe-mcp": lambda _route: safe_mcp_allowlist(),
        # The T3 to T8 ports wire the dispatch below this selection; until then a sap2000-mcp section loads its
        # allowlist here and the dispatch guard below reports the adapter not yet implemented (spec 0018 T1).
        "sap2000-mcp": lambda _route: sap2000_mcp_allowlist(),
        # The revit-mcp dispatch below this selection (spec 0019 section 4.12, plan 0019 T11).
        "revit-mcp": lambda _route: revit_mcp_allowlist(),
        # The idea-statica-mcp section loads its route allowlist here; its ports wire below (spec 0020 T9a).
        "idea-statica-mcp": lambda route: idea_statica_mcp_allowlist(route),
    }
    # A switched-off section (`enabled = false`) is left out as if absent: no allowlist or profile load, no
    # routing, no manager. A run whose models route only to it is refused by `route_models` below (or in
    # `_multi_ports`, over this filtered mapping) in the usual claimed-by-none words.
    enabled_servers = {n: s for n, s in config.servers.items() if s.enabled}
    if len(enabled_servers) != len(config.servers):
        config = config.model_copy(update={"servers": enabled_servers})
    if not enabled_servers:
        if files:
            route_models(files, {}, config.model_servers, {})  # raises the claimed-by-none refusal
        raise ConfigError(
            "servers", "no server section is enabled: every [servers.*] section is switched off (enabled = false)"
        )
    loaded: dict[str, Allowlist] = {}
    generic_profiles: dict[str, GenericProfile] = {}
    for name, section in config.servers.items():
        if section.adapter == "generic-mcp":
            # No allowlist: the profile is the reviewed data (spec 0022 section 4.1). The section carries no
            # server-name field (a product is refused for generic-mcp), so the profile's server name has nothing
            # to compare against: the file must exist and load (spec 0022 section 4.3 rule 6).
            if section.profile is None:
                raise ConfigError(f"servers.{name}.profile", "profile is required for generic-mcp")
            try:
                profile_text = _generic_profile_text(section.profile)
                loaded_profile = load_profile(profile_text, f"{section.profile}.toml")
                # Lane 18 D5 (v1): the section's own tool declarations merge onto the packaged profile
                # in the safer direction only; the profile file itself is never edited.
                generic_profiles[name] = merge_declared_tools(loaded_profile, section.declared_tools)
            except (GenericProfileError, OSError) as error:
                raise ConfigError(f"servers.{name}.profile", str(error)) from error
            continue
        if section.adapter not in loaders:
            raise ConfigError(f"servers.{name}.adapter", "this adapter is not implemented")
        allowlist = loaders[section.adapter](section.route)
        loaded[name] = allowlist if section.adapter == "sasaah-revit-mcp" else allowlist.for_product(section.product)
    if len(config.servers) > 1:
        return _multi_ports(
            config,
            workspace,
            store,
            run_dir,
            clock,
            ids,
            inspector=inspector,
            launcher=launcher,
            lock_dir=lock_dir,
            files=files,
            checks=checks,
            allowlists=allowlists,
            visible=visible,
            loaded=loaded,
            generic_profiles=generic_profiles,
        )
    if len(config.servers) != 1:
        raise ConfigError("servers", "CSI port wiring requires one server section")
    name, section = next(iter(config.servers.items()))
    if section.adapter not in (
        "sasaah-csi-mcp",
        "sasaah-revit-mcp",
        idea_adapter,
        "etabs-mcp",
        "sap2000-mcp",
        "safe-mcp",
        "revit-mcp",
        "generic-mcp",
        "idea-statica-mcp",
    ):
        # Selection is by the section's adapter value.
        raise ConfigError(f"servers.{name}.adapter", "this adapter is not implemented")
    is_revit = section.adapter == "sasaah-revit-mcp"
    product = section.product  # the server's product profile (spec 0002 4.6, spec 0008 4.1)
    program = (
        None
        if is_revit
        or section.adapter in (idea_adapter, "sap2000-mcp", "safe-mcp", "revit-mcp", "generic-mcp", "idea-statica-mcp")
        else config.host_program(product)
    )
    inspector = inspector if inspector is not None else platform_inspector()
    launcher = launcher if launcher is not None else platform_launcher(inspector)
    cli = _cli_port(config, workspace, run_dir, clock, ids, launcher, inspector)
    if is_revit and cli is not None:
        raise ConfigError("cli_tools", "Revit port wiring does not serve command-line tools")
    engine = inspector.identity(os.getpid())
    if engine is None:
        raise ConfigError("servers", "the engine process identity cannot be read")
    locks = HostLocks(
        lock_dir if lock_dir is not None else default_lock_dir(os.environ, home=Path.home(), windows=os.name == "nt"),
        run_id=run_dir.name,
        engine=engine,
        clock=clock,
    )
    guard = ProcessGuard(inspector, run_dir, host_exes=() if program is None else program.executables)
    if is_revit:
        _destructive = frozenset(
            {
                "revit_set_type_parameter_values",
                "revit_set_element_parameter_values",
                "revit_set_parameter_value_by_guid",
                "revit_change_element_type",
            }
        )
        _revit_check = {}
        for _role in ("read", "write"):
            _base = revit_allowlist(role=_role).build_expectation()
            _revit_check[f"{name}/{_role}"] = _replace(
                _base,
                status_tool="revit_connection_status",
                destructive_tools=_destructive if _role == "write" else frozenset(),
            )
        servers = ServerManager(config, run_dir, launcher=launcher, helpers=guard, check=_revit_check)
    elif section.adapter == "generic-mcp":
        # No CSI check mapping: the generic build check runs in the host port's preflight (spec 0022 section 4.9).
        # The workspace root feeds the dxf-mcp `--allow-dir` confinement (B-990).
        servers = ServerManager(config, run_dir, launcher=launcher, helpers=guard, workspace=workspace.root)
    else:
        expectations = {key: allowlist.build_expectation() for key, allowlist in loaded.items()}
        if section.adapter == "etabs-mcp":
            # The etabs-mcp build check reads `etabs_get_server_info`, not the CSI status tool (spec 0016 AC2).
            expectations[name] = etabs_build_expectation()
        if section.adapter == "sap2000-mcp":
            expectations[name] = _replace(
                sap2000_mcp_allowlist().build_expectation(), status_tool="sap_get_server_info"
            )
        if section.adapter == "safe-mcp":
            expectations[name] = _replace(safe_mcp_allowlist().build_expectation(), status_tool="safe_get_server_info")
        if section.adapter == "revit-mcp":
            # The revit-mcp build check reads `revit_get_server_info` (spec 0019 section 4.3).
            expectations[name] = _replace(
                revit_mcp_allowlist().for_product(product).build_expectation(),
                status_tool="revit_get_server_info",
            )
        servers = ServerManager(config, run_dir, launcher=launcher, helpers=guard, check=expectations)
    pin = section.build
    check = (checks or {}).get(name) or ServerCheck(
        server=name,
        # The etabs-mcp pin carries no executable (spec 0016 section 4.2): an unchecked etabs port shows the
        # normalized commit with an empty hash half until its first check runs.
        build=f"{(pin.sasaah_commit or '')[:12]}+{(pin.exe_sha256 or '')[:12]}",
        min_build="",
        fingerprint="",
        expected_fingerprint="",
        ok=False,
        reason="unchecked",
    )
    states = ModelStateStore(workspace, clock)
    if section.adapter == idea_adapter:
        if cli is not None:
            raise ConfigError("cli_tools", "IDEA port wiring does not serve command-line tools")
        if section.route is None:
            raise ConfigError(f"servers.{name}.route", "IDEA port wiring requires a route")
        idea_store = ResultStore(workspace, HARNESS_KINDS.extend(IDEA_KINDS), ids, clock)
        idea_host = IdeaRunHostPort(
            identity=IdentityStore(workspace=workspace, states=states, ids=ids),
            sessions=servers,
            locks=locks,
            clock=clock,
            ids=ids,
            run_dir=run_dir,
            files=files or {},
            store=idea_store,
            server=name,
            host_key=section.host_key,
            route=section.route,
            service_url=section.service_url,
        )
        tool_port = IdeaToolPort(
            config=config,
            allowlist=loaded[name],
            server=name,
            caller=servers,
            host=idea_host,
            states=states,
            store=idea_store,
            run_dir=run_dir,
            clock=clock,
            ids=ids,
            check=check,
        )
        return AdapterPorts(tool_port, idea_host, servers)
    if section.adapter == "idea-statica-mcp":
        # The idea-statica-mcp dispatch (spec 0020 T9a): route allowlist, IdeaHostPort and its tool port.
        if cli is not None:
            raise ConfigError("cli_tools", "idea-statica-mcp port wiring does not serve command-line tools")
        if section.route is None:
            raise ConfigError(f"servers.{name}.route", "idea-statica-mcp port wiring requires a route")
        statica_host = IdeaHostPort(
            identity=IdentityStore(workspace=workspace, states=states, ids=ids),
            sessions=servers,
            locks=locks,
            clock=clock,
            ids=ids,
            run_dir=run_dir,
            files=files or {},
            route=section.route,
            service_url=section.service_url,
            server=name,
            host_key=section.host_key,
            store=store,
        )
        statica_host.load_bindings()
        statica_tool = IdeaStaticaToolPort(
            binder=IdeaStaticaBinder(host=statica_host, states=states, host_key=section.host_key),
            config=config,
            server=name,
            caller=servers,
            host=statica_host,
            store=store,
            ledger=WriteLedger(run_dir),
            clock=clock,
            ids=ids,
            check=check,
            allowlist=loaded[name],
            route=section.route,
            errors=IdeaStaticaErrorMapper(ids),
            run_dir=run_dir,
        )
        return AdapterPorts(statica_tool, statica_host, servers)
    if is_revit:
        # Revit dispatch, after the IDEA dispatch (amendment B-611); B-617 references and Q10/Q11 evidence.
        if section.pipe_name is None:
            raise ConfigError(f"servers.{name}.pipe_name", "pipe_name is required for Revit")
        from eng_harness.adapters.revit._checks import WrittenItems as _RevitWritten

        revit_written, revit_tolerance = _RevitWritten(), _FrozenTolerance(run_dir, store)
        revit_host = _RevitRunHostPort(
            identity=IdentityStore(workspace=workspace, states=states, ids=ids),
            sessions=servers,
            locks=locks,
            clock=clock,
            ids=ids,
            run_dir=run_dir,
            files=files or {},
            pipe_name=section.pipe_name,
            server=name,
            host_key=section.host_key,
            store=store,
            check=check,
            written=revit_written,
            tolerance=revit_tolerance,
        )
        revit_host.load_bindings()
        revit_tool = _RevitRunToolPort(
            config=config,
            allowlist=loaded[name],
            server=name,
            caller=servers,
            host=revit_host,
            store=store,
            run_dir=run_dir,
            clock=clock,
            ids=ids,
            check=check,
            written=revit_written,
            tolerance=revit_tolerance,
        )
        return AdapterPorts(revit_tool, revit_host, servers)
    if section.adapter == "etabs-mcp":
        # The etabs-mcp dispatch (spec 0016 AC27, section 3.12): the T3 host port and the T5, T6 and T10 tool port.
        if cli is not None:
            raise ConfigError("cli_tools", "etabs-mcp port wiring does not serve command-line tools")
        etabs_host = EtabsHostPort(
            identity=IdentityStore(workspace=workspace, states=states, ids=ids),
            sessions=servers,
            inspector=inspector,
            locks=locks,
            clock=clock,
            ids=ids,
            run_dir=run_dir,
            files=files or {},
            server=name,
            config=section,
        )
        etabs_binder = _EtabsBinder(host=etabs_host, states=states, host_key=section.host_key, product=product)
        etabs_tool = EtabsToolPort(
            binder=etabs_binder,
            config=config,
            server=name,
            caller=servers,
            store=store,
            ledger=WriteLedger(run_dir),
            clock=clock,
            ids=ids,
            check=check,
            errors=EtabsErrorMapper(ids),
            reconciler=EtabsReconciler(),
        )
        return AdapterPorts(etabs_tool, etabs_host, servers)
    if section.adapter == "sap2000-mcp":
        if cli is not None:
            raise ConfigError("cli_tools", "sap2000-mcp port wiring does not serve command-line tools")
        sap_host = SapRunHostPort(
            identity=IdentityStore(workspace=workspace, states=states, ids=ids),
            states=states,
            sessions=servers,
            inspector=inspector,
            locks=locks,
            clock=clock,
            ids=ids,
            run_dir=run_dir,
            files=files or {},
            server=name,
            config=section,
            visible=visible,
            store=store,
            check=check,
        )
        host_port: HostPort = sap_host
        sap_tool = SapToolPort(
            binder=_SapBinder(sap_host, states, section.host_key, product),
            config=config,
            server=name,
            caller=servers,
            store=store,
            ledger=WriteLedger(run_dir),
            clock=clock,
            ids=ids,
            check=check,
            errors=SapErrorMapper(ids),
            reconciler=SapReconciler(),
        )
        return AdapterPorts(sap_tool, host_port, servers)
    if section.adapter == "safe-mcp":
        if cli is not None:
            raise ConfigError("cli_tools", "safe-mcp port wiring does not serve command-line tools")
        safe_host = SafeRunHostPort(
            identity=IdentityStore(workspace=workspace, states=states, ids=ids),
            states=states,
            sessions=servers,
            inspector=inspector,
            locks=locks,
            clock=clock,
            ids=ids,
            run_dir=run_dir,
            files=files or {},
            server=name,
            config=section,
            visible=visible,
            store=store,
            check=check,
        )
        host_port = safe_host
        safe_binder = _SafeBinder(safe_host, states, section.host_key, product)
        safe_tool = SafeToolPort(
            binder=safe_binder,
            model_file=safe_binder.model_file,
            config=config,
            server=name,
            caller=servers,
            store=store,
            ledger=WriteLedger(run_dir),
            clock=clock,
            ids=ids,
            check=check,
            # The basis freezes in the journal header after build_ports runs on a fresh run, so the
            # provider itself is passed and read lazily at each read-back and reconcile (as for CSI);
            # a missing frozen value keeps T7's missing-tolerance behavior (never a default).
            tolerance=_FrozenTolerance(run_dir, store),
            errors=SafeErrorMapper(ids),
        )
        return AdapterPorts(safe_tool, host_port, servers)
    if section.adapter == "revit-mcp":
        # The revit-mcp dispatch (spec 0019 section 4.12): the MCP host port (never starts Revit)
        # and the tool port on the shared AdapterToolPort framework; the sasaah-revit-mcp branch
        # above keeps the 0011 port.
        if cli is not None:
            raise ConfigError("cli_tools", "revit-mcp port wiring does not serve command-line tools")
        from eng_harness.adapters.revit._errors_mcp import RevitMcpErrorMapper
        from eng_harness.adapters.revit._reconcile_mcp import RevitMcpReconciler
        from eng_harness.adapters.revit._session_mcp import RevitMcpHostPort
        from eng_harness.adapters.revit._toolport_mcp import RevitMcpToolPort

        role_name = next(iter(section.roles))

        async def revit_call(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
            result = await servers.call(name, role_name, tool, arguments, effect)
            return result.model_dump(by_alias=True, mode="json")

        revit_mcp_host = RevitMcpHostPort(
            call=revit_call,
            identity=IdentityStore(workspace=workspace, states=states, ids=ids),
            locks=locks,
            inspector=inspector,
            clock=clock,
            ids=ids,
            files=files or {},
            host_key=section.host_key,
            host_instance=int(section.host_instance) if section.host_instance else None,
            sessions=servers,
            store=store,
            check=check,
        )
        frozen_tolerance = _FrozenTolerance(run_dir, store)
        revit_mcp_tool = RevitMcpToolPort(
            binder=_RevitMcpBinder(revit_mcp_host, states, section.host_key),
            config=config,
            server=name,
            caller=servers,
            store=store,
            ledger=WriteLedger(run_dir),
            clock=clock,
            ids=ids,
            check=check,
            errors=RevitMcpErrorMapper(ids),
            reconciler=RevitMcpReconciler(tolerance=frozen_tolerance),
            tolerance=frozen_tolerance,
            save_after_write=True,
            host=revit_mcp_host,
            run_dir=run_dir,
        )
        return AdapterPorts(revit_mcp_tool, revit_mcp_host, servers)
    if section.adapter == "generic-mcp":
        # The generic-mcp dispatch (spec 0022 AC15, AC16, 4.9): lazy profiled port, no-host-program host port.
        if cli is not None:
            raise ConfigError("cli_tools", "generic-mcp port wiring does not serve command-line tools")
        generic_profile = generic_profiles[name]
        role = next(iter(section.roles))
        gap_host = _GenericRunHostPort(
            profile=generic_profile,
            server=name,
            role=role,
            servers=servers,
            command=section.command,
            ids=ids,
            pin=section.build,
            args=section.args,
            fingerprint_pin=section.tool_fingerprint_pin,
        )
        if generic_profile.session is None:
            generic_host: HostPort = gap_host
        else:
            # A profile with a `[session]` table gets the drawing-session host port (spec 0022 4.10,
            # closing G-0022-H1), sharing the gap port's preflight; without one the gap port stands.
            generic_host = GenericSessionHostPort(
                profile=generic_profile,
                server=name,
                role=role,
                servers=servers,
                preflight=gap_host.preflight,
                ids=ids,
                identity=IdentityStore(workspace=workspace, states=states, ids=ids),
                clock=clock,
                store=store,
                check=check,
                run_dir=run_dir,
                files=files or {},
                host_key=section.host_key,
                ledger=WriteLedger(run_dir),
                target=HostTarget(product=generic_profile.server, pid=engine.pid),
            )
        generic_tool = _LazyGenericToolPort(
            profile=generic_profile,
            config=config,
            server=name,
            role=role,
            servers=servers,
            store=store,
            ledger=WriteLedger(run_dir),
            clock=clock,
            ids=ids,
            check=check,
            engine_pid=engine.pid,
            run_dir=run_dir,
            workspace_root=workspace.root,
        )
        return AdapterPorts(generic_tool, generic_host, servers)
    if program is None:
        raise ConfigError("host_programs", "CSI port wiring requires a host program")
    written, tolerance = WrittenItems(), _FrozenTolerance(run_dir, store)
    host = AdapterHostPort(
        identity=IdentityStore(workspace=workspace, states=states, ids=ids),
        states=states,
        sessions=servers,
        guard=guard,
        inspector=inspector,
        locks=locks,
        clock=clock,
        ids=ids,
        run_dir=run_dir,
        product=product,
        program=product.lower(),
        exe_name=program.executables[0],
        server=name,
        host_key=section.host_key,
        files=files or {},
        readback=ReadBack(written, store, check),
        tolerance=tolerance,
        visible=visible,
    )
    tool = CsiToolPort(
        config=config,
        server=name,
        caller=servers,
        binder=host,
        store=store,
        ledger=WriteLedger(run_dir),
        clock=clock,
        ids=ids,
        check=check,
        errors=CsiErrorMapper(ids),
        reconciler=CsiReconciler(product=product, tolerance_ratio=None, tolerance=tolerance),
        written=written,
        wrote=host.wrote,
        revisions=_RunRevisions(run_dir / "copies", run_dir / "adapter/revisions.json"),
        reopened=host.reopened,
        saved=host.tool_saved,
        opener=host.open_original,
        record_pre_image=True,
        open_model_bound=host.open_model_bound,
    )
    return AdapterPorts(tool if cli is None else _RoutedTools(tool, cli, frozenset(config.cli_tools)), host, servers)


__all__ = ["AdapterPorts", "Allowlist", "AllowlistError", "ToolDescriptor", "build_ports", "load_allowlist"]
