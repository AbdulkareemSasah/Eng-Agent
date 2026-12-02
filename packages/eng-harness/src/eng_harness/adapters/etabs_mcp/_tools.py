"""The ETABS `ToolPort` over the edit tools with dry_run first and op_id pass-through (plan 0016 T5).

Every write runs `dry_run` first with the journaled `op_id` and then applies with the same `op_id`
(spec 0016 §4.6); no call carries a `target` (the server binds its instance at startup). The dry-run
envelope is stored and referenced from the apply result's summary. A dry_run failure sends nothing
and ledgers nothing; a timed-out apply wedges the host until `reconcile` stores the server's report
(see `_reconcile`). Reconciliation of a write the server never journaled is `not_applied`.
`supports_reconcile` is true for every write. Units: canonical in, the server's own boundary units out
(the two match, so values pass through unchanged). Errors: `INVALID_ARGUMENT` for a tool outside the
edit set; `NOT_SUPPORTED_BY_VERSION` is never retried or re-expressed.
"""

from collections.abc import Mapping
from typing import Any

from eng_contract.canonical import payload_sha256
from eng_contract.envelope import Envelope, SuccessEnvelope, make_failure
from eng_contract.errors import ContractError, ErrorCode, ErrorDetail
from eng_contract.ids import Clock, IdSource, Timestamp
from eng_contract.refs import Ref
from eng_contract.store import ResultStore
from pydantic import JsonValue

from eng_harness.adapters._allowlist import Allowlist
from eng_harness.adapters._args import validate_call
from eng_harness.adapters._descriptors import ToolDescriptor
from eng_harness.adapters._envelope import make_envelope, parse_reply
from eng_harness.adapters._errors import ErrorReply, HostHealth
from eng_harness.adapters._ledger import LedgerEntry, WriteLedger
from eng_harness.adapters._toolport import AdapterToolPort, Decision, HostCaller, ModelBinder
from eng_harness.adapters.etabs_mcp import etabs_mcp_allowlist
from eng_harness.adapters.etabs_mcp._edits import EDIT_BUILDERS, EDIT_MODELS
from eng_harness.adapters.etabs_mcp._errors import EtabsErrorMapper, parse_etabs_error_reply
from eng_harness.adapters.etabs_mcp._reconcile import EtabsReconciler
from eng_harness.errors import ToolFailed
from eng_harness.ports import Reconciliation, ServerCheck
from eng_harness.servers import CallEffect, ServersConfig

__all__ = ["EDIT_TOOLS", "EtabsToolPort", "tool_allowlist"]

EDIT_TOOLS = frozenset({  # the §4.6 edit tools; T6 adds the analysis, result and design readers
    "etabs_define_frame_sections", "etabs_define_area_sections", "etabs_define_materials",
    "etabs_define_frame_section_reinforcement", "etabs_define_load_patterns",
    "etabs_define_load_combinations", "etabs_define_auto_seismic", "etabs_define_auto_wind",
    "etabs_define_mass_source", "etabs_assign_frame_sections", "etabs_assign_area_sections",
    "etabs_assign_frame_loads", "etabs_assign_area_loads", "etabs_assign_joint_loads",
    "etabs_assign_restraints", "etabs_assign_frame_local_axes", "etabs_assign_frame_end_offsets",
    "etabs_assign_frame_releases", "etabs_assign_frame_insertion_points",
    "etabs_assign_area_insertion_points", "etabs_assign_frame_modifiers", "etabs_assign_area_modifiers",
    "etabs_assign_diaphragms", "etabs_assign_groups", "etabs_assign_pier_labels",
    "etabs_assign_spandrel_labels", "etabs_move_objects", "etabs_delete_objects",
    "etabs_delete_definitions", "etabs_delete_loads",
})  # fmt: skip
_TIMEOUTS = frozenset({ErrorCode.TIMEOUT_NO_EFFECT, ErrorCode.TIMEOUT_UNKNOWN_OUTCOME})
_Obj = Mapping[str, JsonValue]


def tool_allowlist() -> Allowlist:
    """The packaged etabs-mcp allowlist reduced to the edit tools of spec 0016 §4.6."""
    full = etabs_mcp_allowlist()
    return full.model_copy(update={"tools": tuple(tool for tool in full.tools if tool.name in EDIT_TOOLS)})


def _untracked(model_id: str) -> int | None:
    """The revision of no model: the references of a lost write are read for their values, not checked for age."""
    return None


def _raised(detail: ErrorDetail) -> ContractError:
    """The raised form of a mapped host error (the base port's rule: hint and op_id stay in the detail)."""
    names = ("incident_id", "host_code", "host_method", "precondition")
    extra = {name: value for name in names if (value := getattr(detail, name)) is not None}
    return ContractError(detail.code, detail.message, retryable=detail.retryable, **extra)


class EtabsToolPort(AdapterToolPort):
    """`AdapterToolPort` with dry_run first, the journaled op_id passed through and no `target`."""

    def __init__(
        self, *, binder: ModelBinder, config: ServersConfig, server: str, caller: HostCaller,
        store: ResultStore, ledger: WriteLedger, clock: Clock, ids: IdSource, check: ServerCheck,
        errors: EtabsErrorMapper, reconciler: EtabsReconciler | None = None, **wiring: Any,
    ) -> None:  # fmt: skip
        self._mapper = errors
        super().__init__(
            allowlist=tool_allowlist(), config=config, server=server, caller=caller, binder=binder,
            store=store, ledger=ledger, clock=clock, ids=ids, check=check, arg_models=EDIT_MODELS,
            builders=dict(EDIT_BUILDERS), health=HostHealth(), errors=errors, reconciler=reconciler,
            **wiring,
        )  # fmt: skip

    async def call(self, tool: str, args: _Obj, *, op_id: str, model: str | None) -> Envelope:
        """As `AdapterToolPort.call`; `NOT_SUPPORTED_BY_VERSION` is surfaced, never retried.

        Raises:
            ContractError: `INVALID_ARGUMENT` for a tool outside the edit set.
        """
        try:
            return await self._call(self._find(tool), args, op_id, model)
        except (ContractError, ToolFailed) as error:
            return make_failure(error.detail)

    async def _call(self, descriptor: ToolDescriptor, args: _Obj, op_id: str, model: str | None) -> Envelope:
        section = self._config.servers[self._server]
        self._health.check(section.host_key)  # a wedged host gets nothing until the engine has reconciled
        role = next(name for name, item in section.roles.items() if descriptor.timeout_class in item.classes)
        started, began = self._clock.now(), self._clock.now_ms()
        validated = validate_call(
            self._models[descriptor.args_model],
            args,
            source=self._store,
            current_revision=self._binder.revision,
        )
        binding = await self._binder.binding(section.host_key, model, descriptor)
        sent = self._builders[descriptor.name](validated.model, descriptor, binding)
        host_args: dict[str, JsonValue] = {**sent, "op_id": op_id}
        if descriptor.confirm == "approved":
            host_args["confirm"] = True
        dry = await self._caller.call(
            self._server, role, descriptor.name, {**host_args, "dry_run": True}, CallEffect.READ
        )
        dry_dumped = dry.model_dump(by_alias=True, mode="json")
        if (failure := parse_etabs_error_reply(dry_dumped)) is not None:
            raise self._lost(self._map(failure, descriptor, op_id), section.host_key, op_id, bump_epoch=True)
        dry_body = parse_reply(dry_dumped)
        try:
            self._ledger.append(
                LedgerEntry(
                    op_id=op_id,
                    tool=descriptor.name,
                    args_sha256=payload_sha256(dict(args)),
                    target=binding.target,
                    pre_image_ref=binding.pre_image_ref,
                    sent_at=self._clock.now(),
                )
            )
        except OSError as error:
            incident = self._ids.new_ulid()
            raise ContractError(
                ErrorCode.INTERNAL, f"{descriptor.name} not sent, ledger: {error}", incident_id=incident
            ) from error
        result = await self._caller.call(self._server, role, descriptor.name, host_args, CallEffect.WRITE)
        dumped = result.model_dump(by_alias=True, mode="json")
        if (failure := parse_etabs_error_reply(dumped)) is not None:
            raise self._lost(self._map(failure, descriptor, op_id), section.host_key, op_id, bump_epoch=True)
        reply = parse_reply(dumped)
        stored = self._stored_dry_run(descriptor, validated, binding, dry_body, started, began)
        return make_envelope(
            self._store, tool=f"{self._allowlist.adapter}/{descriptor.name}",
            kind=descriptor.result_kind or "harness.run_output/1", payload={"value": reply},
            summary={"dry_run": stored.result_id}, reply=reply, check=self._check, host=binding.host,
            inputs=validated.inputs, started_at=started, duration_ms=self._clock.now_ms() - began,
        )  # fmt: skip

    def _map(self, failure: ErrorReply, descriptor: ToolDescriptor, op_id: str) -> ErrorDetail:
        """The contract error of a host failure reply."""
        return self._mapper.map(failure, effect=CallEffect.WRITE, tool=descriptor.name, op_id=op_id)

    async def _read(self, tool: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
        """A read on the role that serves the `call` class, with the etabs failure envelope unwrapped.

        The shared read parses the top-level code the Sasaah replies carry; the etabs-mcp failure
        envelope nests it under `error`, so without this override every host failure (for example the
        `NOT_FOUND` of a reconcile on an op_id the server never journaled) maps to `INTERNAL`.
        """
        section = self._config.servers[self._server]
        role = next(name for name, item in section.roles.items() if "call" in item.classes)
        try:
            result = await self._caller.call(self._server, role, tool, arguments, effect)
        except ToolFailed as error:
            raise _raised(error.detail) from error
        dumped = result.model_dump(by_alias=True, mode="json")
        if (failure := parse_etabs_error_reply(dumped)) is not None:
            raise _raised(self._mapper.map(failure, effect=effect, tool=tool, op_id=""))
        return parse_reply(dumped)

    def _stored_dry_run(
        self,
        descriptor: ToolDescriptor,
        validated: Any,
        binding: Any,
        dry_body: dict[str, JsonValue],
        started: Timestamp,
        began: int,
    ) -> SuccessEnvelope:
        """Store the dry-run envelope the apply result references."""
        return make_envelope(
            self._store, tool=f"{self._allowlist.adapter}/{descriptor.name}",
            kind="harness.run_output/1", payload={"value": dry_body}, summary={}, reply=dry_body,
            check=self._check, host=binding.host, inputs=validated.inputs, started_at=started,
            duration_ms=self._clock.now_ms() - began,
        )  # fmt: skip

    async def reconcile(self, tool: str, args: _Obj, op_id: str) -> Reconciliation:
        """Decide whether the call `op_id` of `tool` took effect: the server's report is the evidence.

        Raises:
            ContractError: `INVALID_ARGUMENT` for a tool outside the edit set or without a reconciler,
                the validation errors of `args`, and any host failure other than a timeout.
        """
        descriptor, reconciler = self._find(tool), self._reconciler
        if not isinstance(reconciler, EtabsReconciler):
            raise ContractError(ErrorCode.INVALID_ARGUMENT, f"{tool} has no reconciler", field="tool")
        started, began = self._clock.now(), self._clock.now_ms()
        validated = validate_call(
            self._models[descriptor.args_model], args, source=self._store, current_revision=_untracked
        )
        lost = await self._lost_write(descriptor, validated.model, args, op_id)
        try:
            decision = await reconciler.decide(lost, self._read, op_id)
        except ContractError as error:
            if error.detail.code not in _TIMEOUTS:
                raise
            decision = Decision(outcome="unknown", evidence={"read_failed": error.detail.code.value})
        stored = self._stored(descriptor, lost, validated.inputs, {"value": decision.evidence}, started, began)
        self._health.reconciled(op_id)
        return Reconciliation(
            outcome=decision.outcome,
            missing=decision.missing,
            evidence=(Ref.model_validate({"$ref": stored.result_id}),),
        )
