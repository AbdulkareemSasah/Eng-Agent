"""IDEA StatiCa tool port on the shared framework (plan 0020 T9a; spec 0020 AC7, AC8, sections 4.4, 4.10).

`IdeaStaticaToolPort` extends `AdapterToolPort` over the configured route's allowlist
(`idea_statica_mcp_allowlist(route)`): a tool outside the served set is refused with `refuse_tool`
before anything is sent (version-unsupported names name their recorded reason). The server takes
no `target`, so calls dispatch through `IdeaHostPort` (single `main` role, its mapped errors and
session rules) rather than the framework's target-bearing wire shape; writes are ledgered before
sending on the shared `WriteLedger` with the binding target and, for loads, the observed
pre-image. The load write `idea_set_load_effects` takes a load plan (refs to
`forces.member_end/1` rows) and goes through `IdeaHostPort.set_load_effects` and its read-back;
its preview builds the sent items with the plan and sends nothing. Units: boundary kN / kN.m
throughout. Errors: `ContractError` for validation, binding and host failures (a lost call is a
failure envelope, wedging the host until reconciliation); `NotImplementedGap` IG-2 propagates from
the load builder when the packaged load map is unconfirmed, before any write.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Literal, cast

from eng_contract.canonical import payload_sha256
from eng_contract.envelope import Envelope, HostInfo, LiteralInput, RefInput, SuccessEnvelope, make_failure
from eng_contract.errors import ContractError, ErrorCode, ErrorDetail, Precondition
from eng_contract.ids import Clock, IdSource
from eng_contract.kinds.basis import DesignBasis
from eng_contract.kinds.verdicts import VerdictSet
from eng_contract.refs import Ref
from eng_contract.store import ModelStateStore, ResultStore
from pydantic import JsonValue

from eng_harness.adapters._allowlist import Allowlist
from eng_harness.adapters._args import HostTarget, validate_call
from eng_harness.adapters._descriptors import ToolDescriptor
from eng_harness.adapters._envelope import make_envelope
from eng_harness.adapters._errors import HostHealth
from eng_harness.adapters._ledger import LedgerEntry, WriteLedger
from eng_harness.adapters._toolport import AdapterToolPort, Binding, Decision, HostCaller
from eng_harness.adapters.idea_statica_mcp import _loads as loads
from eng_harness.adapters.idea_statica_mcp import refuse_tool
from eng_harness.adapters.idea_statica_mcp._calculate import get_check_results, run_calculation
from eng_harness.adapters.idea_statica_mcp._errors import IdeaStaticaErrorMapper, parse_idea_statica_error_reply
from eng_harness.adapters.idea_statica_mcp._reconcile import IdeaStaticaReconciler, reconcile_calculation
from eng_harness.adapters.idea_statica_mcp._replies import parse_idea_reply, parse_loads
from eng_harness.adapters.idea_statica_mcp._session_ops import IdeaHostPort
from eng_harness.adapters.idea_statica_mcp._tools import (
    ARGS_MODELS,
    TOOL_MODELS,
    GetCheckResultsInput,
    LoadEffectItem,
    RunCalculationInput,
    SaveProjectAsInput,
    SetLoadEffectsInput,
)
from eng_harness.basis import BasisInvalid, StoreBasisPort
from eng_harness.ctx import ModelHandle, Preview, PreviewItem
from eng_harness.errors import JournalIntegrityError, ToolFailed
from eng_harness.journal import JournalReader
from eng_harness.ports import Reconciliation, ServerCheck, ToolInfo
from eng_harness.servers import CallEffect, ServersConfig

__all__ = ["LOAD_TOOL", "IdeaStaticaBinder", "IdeaStaticaToolPort", "tool_allowlist"]

LOAD_TOOL = "idea_set_load_effects"
_OPEN_TOOL = "idea_open_project"
_CLOSE_TOOL = "idea_close_project"
_SAVE_TOOL = "idea_save_project"
_SAVE_AS_TOOL = "idea_save_project_as"
_STATUS_TOOL = "idea_get_model_status"
_SERVER_INFO_TOOL = "idea_get_server_info"
_LIST_LOADS_TOOL = "idea_list_load_effects"
_UNITS = "kN,kN.m,mm,MPa,deg"
_CALC_TOOL = "idea_run_calculation"
_CHECK_TOOL = "idea_get_check_results"
_ROLE = "main"
_TIMEOUTS = frozenset({ErrorCode.TIMEOUT_NO_EFFECT, ErrorCode.TIMEOUT_UNKNOWN_OUTCOME})
_Obj = Mapping[str, JsonValue]
BasisProvider = Callable[[], DesignBasis | None]


def _untracked(_model_id: str) -> int | None:
    """The revision of no model: references of a lost write are read for values, not checked for age."""
    return None


def _raised(detail: ErrorDetail) -> ContractError:
    """The raised form of a mapped host error, carrying every optional field the detail sets."""
    names = (
        "incident_id",
        "host_code",
        "host_method",
        "precondition",
        "hint",
        "op_id",
        "field",
        "expected",
        "received",
    )
    extra = {name: value for name in names if (value := getattr(detail, name, None)) is not None}
    return ContractError(detail.code, detail.message, retryable=detail.retryable, **extra)


def _not_open() -> ContractError:
    return ContractError(ErrorCode.PRECONDITION_FAILED, "no unique open model", precondition=Precondition.model_open)


def tool_allowlist(route: str | None = None) -> Allowlist:
    """The route allowlist reduced to the tools this port wires (those with argument models)."""
    from eng_harness.adapters.idea_statica_mcp import idea_statica_mcp_allowlist

    full = idea_statica_mcp_allowlist(route)
    kept = tuple(tool for tool in full.tools if tool.name in TOOL_MODELS)
    return full.model_copy(update={"tools": kept})


class IdeaStaticaBinder:
    """The `ModelBinder` of the IDEA tool port over `IdeaHostPort` (spec 0020 section 4.10)."""

    def __init__(self, *, host: IdeaHostPort, states: ModelStateStore, host_key: str) -> None:
        self._host, self._states, self._host_key = host, states, host_key

    async def binding(self, host_key: str, model: str | None, descriptor: ToolDescriptor) -> Binding:
        """The binding of the open model `model`; `PRECONDITION_FAILED` (`model_open`) when it is not open."""
        del descriptor
        if host_key != self._host_key:
            raise _not_open()
        key = model if model is not None else self._host.open_model_key
        if key is None:
            raise _not_open()
        held = await self._host.locate(key)
        if held is None:
            raise _not_open()
        state = await self._host.model_state(key, held.instance_id)
        if state.model_id is None or state.revision is None:
            raise _not_open()
        pid = held.pid
        owned = False
        if pid is None:
            started = await self._host.started_instances(host_key)
            owned = any(item.instance_id == held.instance_id for item in started)
            pid = started[0].pid if started and started[0].pid is not None else os.getpid()
        units = await self._host.read_units(key, held.instance_id)
        return Binding(
            target=HostTarget(product="IDEA", pid=pid),
            units_system=units.expected or _UNITS,
            host=HostInfo(program="idea", version="", model_id=state.model_id, model_revision=state.revision),
            owned=owned,
        )

    def revision(self, model_id: str) -> int | None:
        """The model state's current revision; an untracked identity is untracked (`None`)."""
        state = self._states.get(model_id)
        return None if state is None else state.revision


def _item_payload(item: LoadEffectItem) -> dict[str, Any]:
    """One sent load item as JSON (an integral position goes as a JSON integer)."""
    payload: dict[str, Any] = item.model_dump(mode="json", by_alias=True)
    if float(item.position).is_integer():
        payload["position"] = int(item.position)
    return payload


class IdeaStaticaToolPort(AdapterToolPort):
    """The IDEA `ToolPort`: describe, call, preview and read-back over `IdeaHostPort`."""

    def __init__(
        self,
        *,
        binder: IdeaStaticaBinder,
        config: ServersConfig,
        server: str,
        caller: HostCaller,
        host: IdeaHostPort,
        store: ResultStore,
        ledger: WriteLedger,
        clock: Clock,
        ids: IdSource,
        check: ServerCheck,
        allowlist: Allowlist | None = None,
        route: str | None = None,
        errors: IdeaStaticaErrorMapper | None = None,
        health: HostHealth | None = None,
        load_map: loads.LoadMap | None = None,
        basis_provider: BasisProvider | None = None,
        run_dir: Path | None = None,
        timeout_s: float | None = None,
        **wiring: Any,
    ) -> None:  # fmt: skip
        self._host = host
        self._route_name = route or host.route
        self._full_allowlist = allowlist if allowlist is not None else tool_allowlist(self._route_name)
        self._mapper = errors or IdeaStaticaErrorMapper(ids)
        self._load_map = load_map if load_map is not None else loads.load_shipped_map()
        self._basis_provider = basis_provider
        self._run_dir = run_dir
        self._basis_cache: DesignBasis | None = None
        self._basis_loaded = False
        roles = config.servers[server].roles
        served = tuple(
            tool.model_copy(update={"result_kind": None})
            for tool in self._full_allowlist.tools
            if tool.name in TOOL_MODELS and any(tool.timeout_class in role.classes for role in roles.values())
        )
        route_timeout = next((role.call_timeout_s for role in roles.values()), None)
        self._role_timeout_s = (
            float(timeout_s) if timeout_s is not None else (float(route_timeout) if route_timeout is not None else None)
        )
        health_obj = health or HostHealth()
        if "reconciler" not in wiring:
            # Placeholder tolerance: reconcile() builds the deciding reconciler with the basis tolerance.
            wiring["reconciler"] = IdeaStaticaReconciler(
                server=server,
                role=_ROLE,
                mapper=self._mapper,
                tolerance_ratio=None,
                health=health_obj,
                host_key=config.servers[server].host_key,
            )
        super().__init__(
            allowlist=self._full_allowlist.model_copy(update={"tools": served}),
            config=config,
            server=server,
            caller=caller,
            binder=binder,
            store=store,
            ledger=ledger,
            clock=clock,
            ids=ids,
            check=check,
            arg_models=dict(ARGS_MODELS),
            builders={},
            readers={},
            health=health_obj,
            errors=self._mapper,
            **wiring,
        )

    @property
    def host_port(self) -> IdeaHostPort:
        """The session port this tool port dispatches through."""
        return self._host

    @property
    def load_map(self) -> loads.LoadMap:
        """The load map loads are built with (the packaged owner-unconfirmed map by default)."""
        return self._load_map

    def _refuse_unserved(self, tool: str) -> None:
        """Refuse `tool` through the route allowlist before sending; `INVALID_ARGUMENT` when unwired here."""
        refuse_tool(self._full_allowlist, tool)
        raise ContractError(
            ErrorCode.INVALID_ARGUMENT, f"{tool} is not wired in the idea-statica-mcp tool port", field="tool"
        )

    def _descriptor(self, tool: str) -> ToolDescriptor:
        try:
            return self._find(tool)
        except ContractError:
            self._refuse_unserved(tool)
            raise

    async def describe(self, tool: str) -> ToolInfo:
        """The tool's info; an unserved tool is refused through the route allowlist (AC2)."""
        try:
            return await super().describe(tool)
        except ContractError:
            self._refuse_unserved(tool)
            raise

    def _basis(self) -> DesignBasis:
        """The run's frozen basis (journal header), or an empty basis when none is readable."""
        if self._basis_provider is not None:
            basis = self._basis_provider()
            return basis if basis is not None else DesignBasis(template=None, fields={})
        if self._basis_loaded:
            return self._basis_cache if self._basis_cache is not None else DesignBasis(template=None, fields={})
        self._basis_loaded = True
        if self._run_dir is None:
            return DesignBasis(template=None, fields={})
        try:
            reader = JournalReader(self._run_dir)
            try:
                basis_ref = reader.header().basis_ref
            finally:
                reader.close()
            self._basis_cache = StoreBasisPort(self._store).load(basis_ref).basis
        except JournalIntegrityError, BasisInvalid:
            self._basis_cache = None
        return self._basis_cache if self._basis_cache is not None else DesignBasis(template=None, fields={})

    def _design_code(self) -> str:
        field = self._basis().fields.get("connection.design_code")
        if field is None or not field.confirmed or not isinstance(field.value, str):
            return ""
        return field.value

    def _tolerance(self) -> float | None:
        return loads.readback_tolerance(self._basis())

    def _host_key(self) -> str:
        return self._config.servers[self._server].host_key

    def _append_ledger(
        self,
        descriptor: ToolDescriptor,
        args: _Obj,
        binding: Binding,
        op_id: str,
        pre_image_ref: str | None = None,
    ) -> None:
        """Durably record the write intent before sending; `INTERNAL` when the ledger cannot be made durable."""
        entry = LedgerEntry(
            op_id=op_id,
            tool=descriptor.name,
            args_sha256=payload_sha256(dict(args)),
            target=binding.target,
            pre_image_ref=pre_image_ref,
            sent_at=self._clock.now(),
        )
        try:
            self._ledger.append(entry)
        except OSError as error:
            incident = self._ids.new_ulid()
            raise ContractError(
                ErrorCode.INTERNAL, f"{descriptor.name} not sent, ledger: {error}", incident_id=incident
            ) from error

    async def _binding_or_none(self, descriptor: ToolDescriptor, model: str | None) -> Binding:
        """The binding of `model` when open, else a host-less binding on the engine process (host reads)."""
        try:
            return await self._binder.binding(self._host_key(), model, descriptor)
        except ContractError:
            return Binding(target=HostTarget(product="IDEA", pid=os.getpid()), host=None)

    @staticmethod
    def _call_args(args: _Obj) -> dict[str, JsonValue]:
        """Canonical arguments without the model selector (the wire models carry no `model` field)."""
        return {key: value for key, value in args.items() if key != "model"}

    @staticmethod
    def _model_key(args: _Obj, model: str | None) -> str | None:
        raw = args.get("model")
        key = raw if isinstance(raw, str) else None
        if key is not None and model is not None and key != model:
            raise ContractError(ErrorCode.INVALID_ARGUMENT, "model selectors disagree", field="model")
        return key if key is not None else model

    async def call(self, tool: str, args: _Obj, *, op_id: str, model: str | None) -> Envelope:
        """Call `tool`; an unserved tool is refused before sending, a lost call is a failure envelope."""
        try:
            descriptor = self._descriptor(tool)
            return await self._dispatch_call(descriptor, args, op_id, model)
        except (ContractError, ToolFailed) as error:
            return make_failure(error.detail)

    async def _dispatch_call(self, descriptor: ToolDescriptor, args: _Obj, op_id: str, model: str | None) -> Envelope:
        name = descriptor.name
        if name == LOAD_TOOL:
            return await self._load_call(descriptor, args, op_id, model)
        if name == _CALC_TOOL:
            return await self._calculation_call(descriptor, args, op_id, model)
        if name == _CHECK_TOOL:
            return await self._check_results_call(descriptor, args, op_id, model)
        if name == _OPEN_TOOL:
            return await self._open_call(descriptor, args, op_id, model)
        if name in (_CLOSE_TOOL, _SAVE_TOOL, _SAVE_AS_TOOL):
            return await self._session_write_call(descriptor, args, op_id, model)
        return await self._generic_call(descriptor, args, op_id, model)

    def _store_result(
        self,
        descriptor: ToolDescriptor,
        payload: dict[str, JsonValue],
        *,
        host: HostInfo | None,
        inputs: Mapping[str, RefInput | LiteralInput],
        started: Any,
        began: int,
        summary: dict[str, JsonValue] | None = None,
        reply: Mapping[str, JsonValue] | None = None,
    ) -> SuccessEnvelope:
        """Store one result envelope of this port (kind `harness.run_output/1` unless overridden by callers)."""
        return make_envelope(
            self._store,
            tool=f"{self._allowlist.adapter}/{descriptor.name}",
            kind="harness.run_output/1",
            payload=payload,
            summary=summary or {},
            reply=dict(reply or {}),
            check=self._check,
            host=host,
            inputs=inputs,
            started_at=started,
            duration_ms=self._clock.now_ms() - began,
        )

    def _load_map_confirmed(self) -> bool:
        return self._load_map.status == "confirmed"

    def _verdict_envelope(
        self,
        descriptor: ToolDescriptor,
        verdicts: VerdictSet,
        kernel_messages: tuple[dict[str, Any], ...],
        *,
        binding: Binding,
        inputs: Mapping[str, RefInput | LiteralInput],
        started: Any,
        began: int,
    ) -> SuccessEnvelope:
        """Store host verdicts as `verdicts.set/1`; the verbatim kernel messages ride a side result."""
        side = self._store_result(
            descriptor,
            {"value": {"kernel_messages": [dict(entry) for entry in kernel_messages]}},
            host=binding.host,
            inputs={},
            started=started,
            began=began,
        )
        return make_envelope(
            self._store,
            tool=f"{self._allowlist.adapter}/{descriptor.name}",
            kind="verdicts.set/1",
            payload=cast("dict[str, JsonValue]", verdicts.model_dump(mode="json")),
            summary={"kernel_messages_ref": side.result_id},
            reply={},
            check=self._check,
            host=binding.host,
            inputs=inputs,
            started_at=started,
            duration_ms=self._clock.now_ms() - began,
        )

    async def _calculation_call(
        self, descriptor: ToolDescriptor, args: _Obj, op_id: str, model: str | None
    ) -> Envelope:
        """`idea_run_calculation` through `_calculate` with the role timeout; host verdicts out (AC10, AC11)."""
        self._health.check(self._host_key())
        started, began = self._clock.now(), self._clock.now_ms()
        validated = validate_call(
            self._models[descriptor.args_model],
            self._call_args(args),
            source=self._store,
            current_revision=self._binder.revision,
        )
        key = self._model_key(args, model)
        binding = await self._binder.binding(self._host_key(), key, descriptor)
        if self._role_timeout_s is None:
            raise ContractError(
                ErrorCode.INTERNAL,
                "no role timeout is configured for the calculation",
                incident_id=self._ids.new_ulid(),
            )
        self._append_ledger(descriptor, args, binding, op_id, binding.pre_image_ref)
        calc_args = cast(RunCalculationInput, validated.model)
        try:
            result = await run_calculation(
                self._caller,
                server=self._server,
                role=_ROLE,
                mapper=self._mapper,
                design_code=self._design_code(),
                route=self._route_name,
                load_map_confirmed=self._load_map_confirmed(),
                connection_ids=calc_args.connection_ids,
                wait=calc_args.wait,
                timeout_s=self._role_timeout_s,
                op_id=op_id,
                health=self._health,
                host_key=self._host_key(),
            )
        except ToolFailed as error:
            raise self._lost(error.detail, self._host_key(), op_id, bump_epoch=False) from error
        return self._verdict_envelope(
            descriptor,
            result.verdicts,
            result.kernel_messages,
            binding=binding,
            inputs=validated.inputs,
            started=started,
            began=began,
        )

    async def _check_results_call(
        self, descriptor: ToolDescriptor, args: _Obj, op_id: str, model: str | None
    ) -> Envelope:
        """`idea_get_check_results` through `_calculate`: stale analysis refuses before any verdict read (AC10)."""
        self._health.check(self._host_key())
        started, began = self._clock.now(), self._clock.now_ms()
        validated = validate_call(
            self._models[descriptor.args_model],
            self._call_args(args),
            source=self._store,
            current_revision=self._binder.revision,
        )
        key = self._model_key(args, model)
        binding = await self._binder.binding(self._host_key(), key, descriptor)
        try:
            result = await get_check_results(
                self._caller,
                server=self._server,
                role=_ROLE,
                mapper=self._mapper,
                design_code=self._design_code(),
                route=self._route_name,
                load_map_confirmed=self._load_map_confirmed(),
                connection_id=cast(GetCheckResultsInput, validated.model).connection_id,
                health=self._health,
                host_key=self._host_key(),
            )
        except ToolFailed as error:
            raise self._lost(error.detail, self._host_key(), op_id, bump_epoch=False) from error
        return self._verdict_envelope(
            descriptor,
            result.verdicts,
            result.kernel_messages,
            binding=binding,
            inputs=validated.inputs,
            started=started,
            began=began,
        )

    async def _read(self, tool: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
        """A read on the `main` role for reconciliation, with idea-statica-mcp failures mapped (AC15)."""
        try:
            result = await self._caller.call(self._server, _ROLE, tool, arguments, effect)
        except ToolFailed as error:
            raise _raised(error.detail) from error
        dumped: Mapping[str, Any] = result.model_dump(by_alias=True, mode="json")
        if (failure := parse_idea_statica_error_reply(dumped)) is not None:
            raise _raised(self._mapper.map(failure, effect=effect, tool=tool, op_id=""))
        body = parse_idea_reply(dumped).body
        return body

    async def reconcile(self, tool: str, args: _Obj, op_id: str) -> Reconciliation:
        """Decide a lost write by probe plus read-back, a lost calculation by status read (AC11, AC15).

        The basis tolerance comes from the frozen basis at reconcile time (never a default number);
        a lost calculation stays `unknown` without a re-run until a status read decides it.
        """
        descriptor = self._descriptor(tool)
        if descriptor.effect != "write":
            raise ContractError(ErrorCode.INVALID_ARGUMENT, f"{tool} has no reconciler", field="tool")
        started, began = self._clock.now(), self._clock.now_ms()
        if tool == _CALC_TOOL:
            return await self._reconcile_calculation(descriptor, args, op_id, started, began)
        if tool == LOAD_TOOL:
            model_arg = args.get("model")
            _key, _plan, _provenance, items = self._load_plan(args, model_arg if isinstance(model_arg, str) else None)
            lost_model: Any = SetLoadEffectsInput(items=items)
            lost_inputs: Mapping[str, RefInput | LiteralInput] = _provenance
        elif tool == _SAVE_AS_TOOL and "path" not in args:
            lost_model = SaveProjectAsInput.model_construct(path=None)
            lost_inputs = {}
        else:
            validated = validate_call(
                self._models[descriptor.args_model],
                self._call_args(args),
                source=self._store,
                current_revision=_untracked,
            )
            lost_model = validated.model
            lost_inputs = validated.inputs
        lost = await self._lost_write(descriptor, lost_model, args, op_id)
        reconciler = IdeaStaticaReconciler(
            server=self._server,
            role=_ROLE,
            mapper=self._mapper,
            tolerance_ratio=self._tolerance(),
            health=self._health,
            host_key=self._host_key(),
        )
        try:
            decision = await reconciler.decide(lost, self._read, op_id)
        except ContractError as error:
            if error.detail.code not in _TIMEOUTS:
                raise
            decision = Decision(outcome="unknown", evidence={"read_failed": error.detail.code.value})
        stored = self._stored(descriptor, lost, lost_inputs, {"value": decision.evidence}, started, began)
        self._health.reconciled(op_id)
        return Reconciliation(
            outcome=decision.outcome,
            missing=decision.missing,
            evidence=(Ref.model_validate({"$ref": stored.result_id}),),
        )

    async def _reconcile_calculation(
        self, descriptor: ToolDescriptor, args: _Obj, op_id: str, started: Any, began: int
    ) -> Reconciliation:
        """A lost calculation by one status read (B-783): completed verdicts, else `unknown`, never a re-run."""
        validated = validate_call(
            self._models[descriptor.args_model], self._call_args(args), source=self._store, current_revision=_untracked
        )
        lost = await self._lost_write(descriptor, validated.model, args, op_id)
        decision = await reconcile_calculation(
            self._caller,
            server=self._server,
            role=_ROLE,
            mapper=self._mapper,
            design_code=self._design_code(),
            route=self._route_name,
            load_map_confirmed=self._load_map_confirmed(),
            op_id=op_id,
            health=self._health,
            host_key=self._host_key(),
        )
        if decision.outcome == "completed" and decision.results is not None:
            envelope = self._verdict_envelope(
                descriptor,
                decision.results.verdicts,
                decision.results.kernel_messages,
                binding=lost.binding,
                inputs=validated.inputs,
                started=started,
                began=began,
            )
            evidence = cast("dict[str, JsonValue]", dict(decision.evidence))
            evidence["verdicts_ref"] = envelope.result_id
            outcome: Literal["applied", "unknown"] = "applied"
        else:
            evidence = cast("dict[str, JsonValue]", dict(decision.evidence))
            outcome = "unknown"
        stored = self._stored(descriptor, lost, validated.inputs, {"value": evidence}, started, began)
        if outcome != "unknown":
            self._health.reconciled(op_id)
        return Reconciliation(outcome=outcome, missing=(), evidence=(Ref.model_validate({"$ref": stored.result_id}),))

    async def _generic_call(self, descriptor: ToolDescriptor, args: _Obj, op_id: str, model: str | None) -> Envelope:
        """A plain read or write through `IdeaHostPort.call_tool`: ledgered first when it writes, no `target`."""
        self._health.check(self._host_key())
        started, began = self._clock.now(), self._clock.now_ms()
        validated = validate_call(
            self._models[descriptor.args_model],
            self._call_args(args),
            source=self._store,
            current_revision=self._binder.revision,
        )
        key = self._model_key(args, model)
        if descriptor.name in (_STATUS_TOOL, _SERVER_INFO_TOOL):
            binding = await self._binding_or_none(descriptor, key)
        else:
            binding = await self._binder.binding(self._host_key(), key, descriptor)
        sent: dict[str, Any] = {
            field: value
            for field, value in validated.model.model_dump(mode="json", by_alias=True, exclude_none=True).items()
            if field != "model"
        }
        effect = CallEffect.WRITE if descriptor.effect == "write" else CallEffect.READ
        if effect is CallEffect.WRITE:
            self._append_ledger(descriptor, args, binding, op_id, binding.pre_image_ref)
            sent["op_id"] = op_id
            if descriptor.confirm == "approved":
                sent["confirm"] = True
        try:
            data = await self._host.call_tool(descriptor.name, sent, effect, op_id=op_id)
        except ToolFailed as error:
            raise self._lost(error.detail, self._host_key(), op_id, bump_epoch=False) from error
        except ContractError as error:
            if error.detail.code in _TIMEOUTS:
                raise self._lost(error.detail, self._host_key(), op_id, bump_epoch=True) from error
            raise
        return self._store_result(
            descriptor,
            {"value": data},
            host=binding.host,
            inputs=validated.inputs,
            started=started,
            began=began,
            reply=data,
        )

    async def _open_call(self, descriptor: ToolDescriptor, args: _Obj, op_id: str, model: str | None) -> Envelope:
        """`idea_open_project` through the host port's single-open session rules (AC6)."""
        self._health.check(self._host_key())
        started, began = self._clock.now(), self._clock.now_ms()
        key = self._model_key(args, model)
        if key is None:
            raise ContractError(ErrorCode.INVALID_ARGUMENT, "missing model key", field="model")
        fallback = await self._binding_or_none(descriptor, key)
        self._append_ledger(descriptor, args, fallback, op_id, fallback.pre_image_ref)
        try:
            await self._host.open(key)
        except ToolFailed as error:
            raise self._lost(error.detail, self._host_key(), op_id, bump_epoch=False) from error
        binding = await self._binding_or_none(descriptor, key)
        return self._store_result(
            descriptor,
            {"value": {"model": key, "open": True}},
            host=binding.host,
            inputs={},
            started=started,
            began=began,
        )

    async def _session_write_call(
        self, descriptor: ToolDescriptor, args: _Obj, op_id: str, model: str | None
    ) -> Envelope:
        """Close/save/save-as through the host port (dirty-close and backup rules stay there, AC4/AC6)."""
        self._health.check(self._host_key())
        started, began = self._clock.now(), self._clock.now_ms()
        raw_args = self._call_args(args)
        # Save-as may omit `path` (the host port mints a new out path); the other session writes need none.
        validated = (
            None
            if descriptor.name == _SAVE_AS_TOOL and "path" not in raw_args
            else validate_call(
                self._models[descriptor.args_model],
                raw_args,
                source=self._store,
                current_revision=self._binder.revision,
            )
        )
        key = self._model_key(args, model) or self._host.open_model_key
        if key is None:
            raise _not_open()
        binding = await self._binder.binding(self._host_key(), key, descriptor)
        self._append_ledger(descriptor, args, binding, op_id, binding.pre_image_ref)
        try:
            if descriptor.name == _CLOSE_TOOL:
                data: Any = await self._host.close_project(key, approved=True)
            elif descriptor.name == _SAVE_TOOL:
                data = await self._host.save_project(key, approved=True)
            else:
                raw_path = validated.model.model_dump(mode="json").get("path") if validated is not None else None
                dest = Path(str(raw_path)) if isinstance(raw_path, str) and raw_path else None
                _target, data = await self._host.save_as(key, dest, approved=True)
        except ToolFailed as error:
            raise self._lost(error.detail, self._host_key(), op_id, bump_epoch=False) from error
        except ContractError as error:
            if error.detail.code in _TIMEOUTS:
                raise self._lost(error.detail, self._host_key(), op_id, bump_epoch=True) from error
            raise
        return self._store_result(
            descriptor,
            {"value": data},
            host=binding.host,
            inputs=validated.inputs if validated is not None else {},
            started=started,
            began=began,
            reply=data if isinstance(data, Mapping) else {},
        )

    def _load_plan(self, args: _Obj, model: str | None) -> tuple[str, loads.LoadPlan, dict[str, RefInput], list[Any]]:
        """The plan, its built items and ref provenance of a load call; the IG-2 gap propagates."""
        raw = {key: value for key, value in args.items() if key != "model"}
        key = self._model_key(args, model)
        if key is None:
            raise ContractError(ErrorCode.INVALID_ARGUMENT, "missing model key", field="model")
        typed: dict[str, Any] = dict(raw)
        items, provenance = loads.build_items_from_raw(
            typed, load_map=self._load_map, source=self._store, current_revision=self._binder.revision
        )
        plan = loads.LoadPlan.model_validate(typed)
        return key, plan, self._envelope_inputs(plan, provenance), items

    @staticmethod
    def _envelope_inputs(plan: loads.LoadPlan, provenance: Mapping[str, RefInput]) -> dict[str, RefInput]:
        """The builder provenance under envelope field paths (`effects[0].entries[0].row`)."""
        inputs: dict[str, RefInput] = {}
        for effect_index, effect in enumerate(plan.effects):
            for entry_index in range(len(effect.entries)):
                source_key = f"effects.{effect.name}.entries.{entry_index}.row"
                if source_key in provenance:
                    inputs[f"effects[{effect_index}].entries[{entry_index}].row"] = provenance[source_key]
        return inputs

    async def _load_call(self, descriptor: ToolDescriptor, args: _Obj, op_id: str, model: str | None) -> Envelope:
        """`idea_set_load_effects` through `IdeaHostPort.set_load_effects` and its read-back (AC7, AC8)."""
        self._health.check(self._host_key())
        started, began = self._clock.now(), self._clock.now_ms()
        key, plan, provenance, _items = self._load_plan(args, model)
        binding = await self._binder.binding(self._host_key(), key, descriptor)
        pre_image_ref: str | None = None
        before = await self.read_back(descriptor.name, args)
        if isinstance(before, SuccessEnvelope):
            pre_image_ref = f"{before.result_id}#/value/observed"
        self._append_ledger(descriptor, args, binding, op_id, pre_image_ref)
        await self._host.ensure_route_ready(key)
        try:
            result = await self._host.set_load_effects(
                key,
                plan=plan,
                load_map=self._load_map,
                source=self._store,
                current_revision=self._binder.revision,
                basis=self._basis(),
                op_id=op_id,
            )
        except ToolFailed as error:
            raise self._lost(error.detail, self._host_key(), op_id, bump_epoch=False) from error
        except ContractError as error:
            if error.detail.code in _TIMEOUTS:
                raise self._lost(error.detail, self._host_key(), op_id, bump_epoch=True) from error
            raise
        summary: dict[str, JsonValue] = {}
        if result.issues:
            summary["readback_issues"] = [issue.code for issue in result.issues]
        payload: dict[str, JsonValue] = {
            "value": {
                "model": key,
                "op_id": op_id,
                "items": [_item_payload(item) for item in result.items],
                "read_back": list(result.read_back),
                "model_revision": result.model_revision,
            }
        }
        return self._store_result(
            descriptor, payload, host=binding.host, inputs=provenance, started=started, began=began, summary=summary
        )

    async def _plain_preview(self, descriptor: ToolDescriptor, args: _Obj) -> Preview:
        """A plain tool's preview: validated canonical arguments; the open tool previews with no model bound."""
        started, began = self._clock.now(), self._clock.now_ms()
        key = self._model_key(args, None)
        if descriptor.name == _OPEN_TOOL:
            canonical = self._store_result(
                descriptor,
                {"value": {"model": key}},
                host=None,
                inputs={},
                started=started,
                began=began,
            )
            refs: tuple[Ref, ...] = (Ref.model_validate({"$ref": canonical.result_id}),)
            return Preview(
                items=(PreviewItem(id=descriptor.name, label=f"{descriptor.name}: {key or 'host'}", refs=refs),),
                models=(),
                diff_ref=None,
            )
        raw_args = self._call_args(args)
        validated = (
            None
            if descriptor.name == _SAVE_AS_TOOL and "path" not in raw_args
            else validate_call(
                self._models[descriptor.args_model],
                raw_args,
                source=self._store,
                current_revision=self._binder.revision,
            )
        )
        binding = await self._binder.binding(self._host_key(), key, descriptor)
        canonical = self._store_result(
            descriptor,
            {
                "value": (
                    validated.model.model_dump(mode="json", by_alias=True, exclude_none=True)
                    if validated is not None
                    else {}
                )
            },
            host=binding.host,
            inputs=validated.inputs if validated is not None else {},
            started=started,
            began=began,
        )
        models: tuple[ModelHandle | str, ...] = ()
        if binding.host is not None:
            models = (
                ModelHandle(model_key=key or "", model_id=binding.host.model_id, revision=binding.host.model_revision),
            )
        return Preview(
            items=(
                PreviewItem(
                    id=descriptor.name,
                    label=f"{descriptor.name}: {key or 'host'}",
                    refs=(Ref.model_validate({"$ref": canonical.result_id}),),
                ),
            ),
            models=models,
            diff_ref=None,
        )

    async def preview(self, tool: str, args: _Obj) -> Preview:
        """Canonical arguments and the bound model, without sending (AC7); an open previews unbound."""
        descriptor = self._descriptor(tool)
        if tool != LOAD_TOOL:
            return await self._plain_preview(descriptor, args)
        self._health.check(self._host_key())
        started, began = self._clock.now(), self._clock.now_ms()
        model_arg = args.get("model")
        key, plan, provenance, items = self._load_plan(args, model_arg if isinstance(model_arg, str) else None)
        binding = await self._binder.binding(self._host_key(), key, descriptor)
        canonical = self._store_result(
            descriptor,
            {
                "value": {
                    "plan": plan.model_dump(mode="json", by_alias=True),
                    "items": [_item_payload(item) for item in items],
                }
            },
            host=binding.host,
            inputs=provenance,
            started=started,
            began=began,
        )
        refs: tuple[Ref, ...] = (Ref.model_validate({"$ref": canonical.result_id}),)
        refs += tuple(Ref.model_validate({"$ref": str(item.ref)}) for item in provenance.values())
        models: tuple[ModelHandle | str, ...] = ()
        if binding.host is not None:
            models = (ModelHandle(model_key=key, model_id=binding.host.model_id, revision=binding.host.model_revision),)
        return Preview(items=(PreviewItem(id=tool, label=f"{tool}: {key}", refs=refs),), models=models, diff_ref=None)

    async def read_back(self, tool: str, args: _Obj) -> Envelope | None:
        """The loads a write left, as `value.observed`; `None` for tools with no read-back here (AC8)."""
        descriptor = self._descriptor(tool)
        if tool != LOAD_TOOL:
            return await super().read_back(tool, args)
        started, began = self._clock.now(), self._clock.now_ms()
        connection_id = self._readback_connection(args)
        page = await _read_all_loads(self._host, connection_id)
        observed = cast(
            "dict[str, JsonValue]", {"observed": [dict(effect) for effect in loads.canonical_effects(page)]}
        )
        key = self._model_key(args, None)
        binding = await self._binding_or_none(descriptor, key)
        return self._store_result(
            descriptor,
            {"value": observed},
            host=binding.host,
            inputs={},
            started=started,
            began=began,
        )

    @staticmethod
    def _readback_connection(args: _Obj) -> str:
        """The connection of a load plan (or of sent items) for the read-back list."""
        raw_connection = args.get("connection_id")
        if isinstance(raw_connection, str) and raw_connection:
            return raw_connection
        items = args.get("items")
        if isinstance(items, list):
            for item in items:
                if isinstance(item, Mapping):
                    connection = item.get("connection_id")
                    if isinstance(connection, str) and connection:
                        return connection
        raise ContractError(ErrorCode.INVALID_ARGUMENT, "load read-back needs a connection_id", field="connection_id")


async def _read_all_loads(port: IdeaHostPort, connection_id: str) -> Any:
    """Every `idea_list_load_effects` page for one connection, merged in page order."""
    from eng_harness.adapters.idea_statica_mcp._replies import StaticaLoadPage

    merged: list[Any] = []
    offset = 0
    while True:
        data = await port.call_tool(
            _LIST_LOADS_TOOL, {"connection_id": connection_id, "limit": 500, "offset": offset}, CallEffect.READ
        )
        page = parse_loads(data)
        merged.extend(page.items)
        if not page.has_more or len(merged) >= page.total:
            return StaticaLoadPage(items=merged, total=page.total, offset=0, limit=max(1, len(merged)), has_more=False)
        offset += page.limit
