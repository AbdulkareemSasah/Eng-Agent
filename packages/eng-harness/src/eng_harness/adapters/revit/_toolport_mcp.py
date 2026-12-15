"""Revit-MCP tool port on the shared `AdapterToolPort` framework (plan 0019 T11; spec 0019 section 4.12).

`build_ports` dispatches on the adapter name: `sasaah-revit-mcp` keeps the 0011 port, `revit-mcp`
builds this port (and `RevitMcpHostPort`). The port serves the four section 4.8 edit writes — like
the SAP2000 dispatch, the allowlist is reduced to the served tools and the reads run through the
host port's state reader and this port's own read-back/reconcile reads. Caller arguments keep the
0011 section 4.8 shape (`$ref` objects in `element_ids`, `type_id`/`type_ids`/`source_type_id`,
`value_mm` for lengths; a stale write-result `type_id` is accepted per 0011 Q12 through the edits
builder). Every write is settled the same way: canonical arguments are validated, references
resolve against the prior read fetched from the host, the wire arguments are built by
`_edits_mcp.build_edit_args` (its shared-type, duplicate-name, parameter-resolution and
active-document rules run before anything is sent), the pre-image is observed and stored, the
durable ledger entry is appended before the send, the write is sent with the journaled `op_id`,
and the written items are read back (`_checks_mcp`) with the result stored as
`harness.revit_write_result/1`. The durable ledger target records the instance pid and the bound
(document-stamped) `model_id`, with the sent wire arguments beside it so a resumed flow can
reconcile without resending. In `work_on_copy` wiring (`save_after_write`) a real
`revit_save_document` follows every applied write, because the edits live only in the open
document until saved; `approve_each_write` works through the framework preview (canonical
arguments plus the observed pre-image, nothing sent). A lost write reconciles through
`RevitMcpReconciler` (server op first, then reading). Units: canonical in, the server's suffixed
metric units on the wire through the edits builder. Errors: `INVALID_ARGUMENT` for a tool outside
the served set or a reference that does not resolve; host failures map through
`RevitMcpErrorMapper`; a timed-out or lost write wedges the host until `reconcile`.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, cast

from eng_contract.canonical import payload_sha256
from eng_contract.envelope import Envelope, make_failure
from eng_contract.errors import ContractError, ErrorCode, ErrorDetail
from eng_contract.ids import Clock, IdSource, Timestamp
from eng_contract.params import ParamModel, eng_param
from eng_contract.quantity import Quantity
from eng_contract.refs import Ref, RefRule, resolve_ref
from eng_contract.store import ResultStore
from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError, model_validator

from eng_harness.adapters._allowlist import Allowlist
from eng_harness.adapters._args import validate_call
from eng_harness.adapters._descriptors import ToolDescriptor
from eng_harness.adapters._envelope import make_envelope, parse_reply
from eng_harness.adapters._errors import ErrorReply, HostHealth
from eng_harness.adapters._ledger import WriteLedger
from eng_harness.adapters._toolport import AdapterToolPort, Binding, HostCaller, LostWrite, ModelBinder
from eng_harness.adapters.revit import revit_mcp_allowlist
from eng_harness.adapters.revit._checks_mcp import expect_write, readback_issues
from eng_harness.adapters.revit._edits_mcp import EDIT_TOOLS, build_edit_args
from eng_harness.adapters.revit._errors_mcp import RevitMcpErrorMapper
from eng_harness.adapters.revit._reconcile_mcp import RevitMcpReconciler
from eng_harness.adapters.revit._replies_mcp import parse_revit_mcp_reply
from eng_harness.errors import ToolFailed
from eng_harness.kinds.revit import RevitWriteResult, WriteTarget
from eng_harness.ports import Reconciliation, ServerCheck
from eng_harness.servers import CallEffect, ServersConfig

__all__ = [
    "EDIT_MODELS",
    "EDIT_TOOLS",
    "RevitMcpToolPort",
    "tool_allowlist",
]

_BOUNDS_SOURCE = "spec 0011 section 5: a written length is positive"
_STRUCTURE_KINDS = frozenset({"harness.revit_structure/1", "harness.frame_element_map/1"})
_Obj = Mapping[str, JsonValue]
_TIMEOUTS = frozenset({ErrorCode.TIMEOUT_NO_EFFECT, ErrorCode.TIMEOUT_UNKNOWN_OUTCOME})
_PAGE_LIMIT = 5000  # the server list ceiling (service/paging.py PAGE_MAX_LIMIT)
_DETAIL_CHUNK = 100


def _untracked(model_id: str) -> int | None:
    """The revision of no model: references of a lost write are read for values, not checked for age."""
    return None


def _raised(detail: ErrorDetail) -> ContractError:
    names = ("incident_id", "host_code", "host_method", "precondition", "field", "hint", "op_id")
    extra = {name: value for name in names if (value := getattr(detail, name)) is not None}
    return ContractError(detail.code, detail.message, retryable=detail.retryable, **extra)


def _error_reply(error: Mapping[str, Any]) -> ErrorReply:
    code = error.get("code")
    return ErrorReply(
        code=code if isinstance(code, str) else None,
        message=str(error.get("message") or "the host call failed"),
        data={str(key): value for key, value in error.items() if key not in ("code", "message")},
    )


class CreateFamilyTypeInput(ParamModel):
    """`revit_create_family_type` caller shape: a family (by name or a source type) and the new name."""

    model: str
    family: str | None = None
    source_type_id: int | None = eng_param(default=None, ref_capable=True, stale_ok=True)
    new_type_name: str = Field(min_length=1)

    @model_validator(mode="after")
    def _exactly_one_family(self) -> CreateFamilyTypeInput:
        if (self.family is None) == (self.source_type_id is None):
            raise ValueError("give exactly one of family and source_type_id")
        return self


class _TypeAddressing(ParamModel):
    """One type addressed by id, by stamped unique id, or by family and name (exactly one)."""

    type_id: int | None = eng_param(default=None, ref_capable=True, stale_ok=True)
    type_unique_id: str | None = None
    type_family: str | None = None
    type_name: str | None = None

    @model_validator(mode="after")
    def _exactly_one_type(self) -> _TypeAddressing:
        addressed = sum(
            [
                self.type_id is not None,
                self.type_unique_id is not None,
                self.type_family is not None or self.type_name is not None,
            ]
        )
        if addressed != 1 or (self.type_family is None) != (self.type_name is None):
            raise ValueError("give exactly one type address: type_id, type_unique_id, or type_family with type_name")
        return self


class _ParameterWrite(ParamModel):
    """One parameter write: a typed parameter (or a spec list), with `value_mm` for lengths."""

    parameter: dict[str, str] | None = None
    parameter_name: str | None = None
    value_mm: Quantity | None = eng_param(
        default=None, unit="mm", ref_capable=True, engineering_quantity=True, gt=0, bounds_source=_BOUNDS_SOURCE
    )
    value: Any = None
    unit: str | None = None
    parameters: list[dict[str, JsonValue]] | None = None

    @model_validator(mode="after")
    def _exactly_one_source(self) -> _ParameterWrite:
        single = self.parameter is not None or self.parameter_name is not None
        listed = self.parameters is not None
        if single == listed:
            raise ValueError("give either a single parameter (parameter or parameter_name) or a parameters list")
        if single and self.value_mm is None and self.value is None:
            raise ValueError("a parameter write needs value or value_mm")
        return self


class SetFamilyTypeParametersInput(_TypeAddressing, _ParameterWrite):
    """`revit_set_family_type_parameters`: one type, its exact instance set, one parameter write."""

    model: str
    expected_instances: list[int] = Field(min_length=1)


class SetElementParametersInput(_ParameterWrite):
    """`revit_set_element_parameters`: element references and one parameter write."""

    model: str
    element_ids: list[Ref | int | str] = Field(min_length=1)


class SetElementTypeInput(_TypeAddressing):
    """`revit_set_element_type`: element references and the target type."""

    model: str
    element_ids: list[Ref | int | str] = Field(min_length=1)


EDIT_MODELS: dict[str, type[ParamModel]] = {
    "CreateFamilyTypeInput": CreateFamilyTypeInput,
    "SetFamilyTypeParametersInput": SetFamilyTypeParametersInput,
    "SetElementParametersInput": SetElementParametersInput,
    "SetElementTypeInput": SetElementTypeInput,
}
_KIND_BY_TOOL: dict[str, str] = {tool: kind for kind, tool in EDIT_TOOLS.items()}


def tool_allowlist() -> Allowlist:
    """The packaged revit-mcp allowlist reduced to the four edit writes this port serves."""
    full = revit_mcp_allowlist()
    return full.model_copy(update={"tools": tuple(tool for tool in full.tools if tool.name in EDIT_TOOLS.values())})


class _McpTarget(BaseModel):
    """The durable ledger target (spec 0019 section 4.12): the instance pid and the bound `model_id`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    product: str = Field(min_length=1)
    pid: int = Field(ge=1)
    model_id: str = Field(min_length=1)


class _McpLedgerEntry(BaseModel):
    """One write about to be sent, with its wire arguments and pre-image evidence (0011 section 4.12)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    op_id: str = Field(min_length=1)
    tool: str = Field(min_length=1)
    args_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    target: _McpTarget
    pre_image_ref: str | None
    sent: dict[str, JsonValue]
    sent_at: Timestamp


class _McpWriteLedger:
    """Append before sending, fsynced like the shared ledger (`run/adapter/ops.jsonl`)."""

    def __init__(self, run_dir: Path) -> None:
        self.path = run_dir / "adapter" / "ops.jsonl"

    def append(self, entry: _McpLedgerEntry) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        created = not self.path.exists()
        with self.path.open("ab") as handle:
            handle.write(entry.model_dump_json().encode("utf-8") + b"\n")
            handle.flush()
            os.fsync(handle.fileno())
        if created and os.name == "posix":
            directory = os.open(self.path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)

    def find(self, op_id: str) -> _McpLedgerEntry | None:
        found: _McpLedgerEntry | None = None
        if not self.path.exists():
            return None
        with self.path.open("rb") as handle:
            for line in handle:
                try:
                    entry = _McpLedgerEntry.model_validate_json(line)
                except ValidationError:
                    continue
                if entry.op_id == op_id:
                    found = entry
        return found


def _targeted_type_row(types: list[dict[str, Any]], kwargs: Mapping[str, Any]) -> dict[str, Any] | None:
    """The prior type row the kwargs address, by id, unique id, or family and name."""
    if kwargs.get("type_id") is not None:
        return next(
            (
                row
                for row in types
                if row.get("type_id") == kwargs["type_id"] or row.get("element_id") == kwargs["type_id"]
            ),
            None,
        )
    if isinstance(kwargs.get("type_unique_id"), str):
        return next((row for row in types if row.get("unique_id") == kwargs["type_unique_id"]), None)
    if kwargs.get("source_type_id") is not None:
        return next(
            (
                row
                for row in types
                if row.get("type_id") == kwargs["source_type_id"] or row.get("element_id") == kwargs["source_type_id"]
            ),
            None,
        )
    if kwargs.get("type_family") is not None and kwargs.get("type_name") is not None:
        return next(
            (
                row
                for row in types
                if row.get("family") == kwargs["type_family"] and row.get("name") == kwargs["type_name"]
            ),
            None,
        )
    return None


def _dicts(value: object) -> list[dict[str, Any]]:
    """The mapping rows of a reply list field (empty when the field is not a list of objects)."""
    return [dict(row) for row in value if isinstance(row, Mapping)] if isinstance(value, list) else []


def _mapping(value: object) -> dict[str, Any]:
    """One reply object field as a dict (empty when it is not an object)."""
    return dict(value) if isinstance(value, Mapping) else {}


def _dummy_reader(
    reply: Mapping[str, JsonValue], binding: Binding
) -> tuple[dict[str, JsonValue], dict[str, JsonValue]]:
    """Unused by this port (it stores its own write result); the framework only requires a reader."""
    del reply, binding
    return {}, {}


class RevitMcpToolPort(AdapterToolPort):
    """The revit-mcp write port: prior read, pre-image, ledger, send, read-back, save settlement."""

    def __init__(
        self,
        *,
        binder: ModelBinder,
        config: ServersConfig,
        server: str,
        caller: HostCaller,
        store: ResultStore,
        ledger: WriteLedger,
        clock: Clock,
        ids: IdSource,
        check: ServerCheck,
        errors: RevitMcpErrorMapper,
        reconciler: RevitMcpReconciler | None = None,
        tolerance: Callable[[], float | None] | None = None,
        save_after_write: bool = False,
        host: Any = None,
        run_dir: Path | None = None,
    ) -> None:
        self._mapper = errors
        self._tolerance = tolerance or (lambda: None)
        self._save_after_write = save_after_write
        self._host = host
        self._run_dir = run_dir
        self._custom_ledger: _McpWriteLedger | None = None
        super().__init__(
            allowlist=tool_allowlist(),
            config=config,
            server=server,
            caller=caller,
            binder=binder,
            store=store,
            ledger=ledger,
            clock=clock,
            ids=ids,
            check=check,
            arg_models=dict(EDIT_MODELS),
            readers=dict.fromkeys(EDIT_TOOLS.values(), _dummy_reader),
            health=HostHealth(),
            errors=errors,
            reconciler=reconciler,
            record_pre_image=True,
        )

    # -- wiring helpers -----------------------------------------------------

    def _ledger_for(self, run_dir: Path | None) -> _McpWriteLedger:
        if self._custom_ledger is None:
            root = run_dir or self._run_dir or self._ledger.path.parent.parent
            self._custom_ledger = _McpWriteLedger(root.resolve())
        return self._custom_ledger

    def _role(self, timeout_class: str) -> str:
        section = self._config.servers[self._server]
        return next(name for name, role in section.roles.items() if timeout_class in role.classes)

    def _stamped(self, model_key: str | None) -> str:
        stamped = self._host.stamped_model_id(model_key) if self._host is not None and model_key else None
        if not isinstance(stamped, str) or not stamped:
            raise ContractError(ErrorCode.PRECONDITION_FAILED, "no document is bound for the model", field="model")
        return stamped

    async def _read(self, tool: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, JsonValue]:
        """A read on the role that serves the `call` class; failures mapped through the T4 mapper."""
        role = self._role("call")
        try:
            result = await self._caller.call(self._server, role, tool, arguments, effect)
        except ToolFailed as error:
            raise _raised(error.detail) from error
        dumped = result.model_dump(by_alias=True, mode="json")
        parsed = parse_revit_mcp_reply(dumped)
        if parsed.raw_error is not None:
            detail = self._mapper.map(_error_reply(parsed.raw_error), effect=effect, tool=tool, op_id="")
            raise _raised(detail)
        return parse_reply(dumped)

    async def _raw_call(self, tool: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
        """The raw result mapping `_checks_mcp` reads (its HostCall shape)."""
        del effect
        result = await self._caller.call(self._server, self._role("call"), tool, arguments, CallEffect.READ)
        return result.model_dump(by_alias=True, mode="json")

    def _map_failure(self, raw_error: Mapping[str, Any], *, tool: str, op_id: str) -> ErrorDetail:
        return self._mapper.map(_error_reply(raw_error), effect=CallEffect.WRITE, tool=tool, op_id=op_id)

    # -- prior read and wire building ---------------------------------------

    async def _paged(self, tool: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        offset = 0
        while True:
            body = await self._read(tool, {"offset": offset, "limit": _PAGE_LIMIT}, CallEffect.READ)
            data = body.get("data")
            page = _dicts(data.get("items")) if isinstance(data, dict) else []
            rows.extend(page)
            total = data.get("total") if isinstance(data, dict) else None
            offset += len(page)
            if not page or (isinstance(total, int) and offset >= total):
                return rows
            if not isinstance(total, int) and len(page) < _PAGE_LIMIT:
                return rows

    async def _prior(self, *, type_rows_wanted: set[str], element_uids_wanted: set[str]) -> dict[str, Any]:
        """The edits prior read: family types, element details, and the targeted parameters."""
        type_rows: list[dict[str, Any]] = []
        for row in await self._paged("revit_list_family_types"):
            type_rows.append(
                {
                    "type_id": row.get("element_id"),
                    "unique_id": row.get("unique_id"),
                    "family": row.get("family"),
                    "name": row.get("name"),
                    "instance_ids": [],
                    "parameters": [],
                }
            )
        listed: list[dict[str, Any]] = []
        for tool in ("revit_list_structural_columns", "revit_list_structural_framing"):
            listed.extend(await self._paged(tool))
        elements: list[dict[str, Any]] = []
        for start in range(0, len(listed), _DETAIL_CHUNK):
            chunk = [str(row["unique_id"]) for row in listed[start : start + _DETAIL_CHUNK] if row.get("unique_id")]
            if not chunk:
                continue
            body = await self._read(
                "revit_get_elements", {"elements": [{"unique_id": uid} for uid in chunk]}, CallEffect.READ
            )
            data = body.get("data")
            items = data.get("items") if isinstance(data, dict) else None
            for row in _dicts(items):
                type_ref = _mapping(row.get("type"))
                elements.append(
                    {
                        "unique_id": row.get("unique_id"),
                        "element_id": row.get("element_id"),
                        "type_id": type_ref.get("element_id"),
                        "type_unique_id": row.get("type_unique_id") or type_ref.get("unique_id"),
                        "parameters": _dicts(row.get("parameters")),
                    }
                )
        by_type_uid = {str(row["unique_id"]): row for row in type_rows if isinstance(row.get("unique_id"), str)}
        for element in elements:
            type_row = by_type_uid.get(str(element.get("type_unique_id") or ""))
            if type_row is not None and isinstance(element.get("element_id"), int):
                type_row["instance_ids"].append(element["element_id"])
        for type_row in type_rows:
            type_row["instance_ids"] = sorted(set(type_row["instance_ids"]))
        for type_row in type_rows:
            if isinstance(type_row.get("unique_id"), str) and type_row["unique_id"] in type_rows_wanted:
                body = await self._read(
                    "revit_get_type_parameters", {"type": {"unique_id": type_row["unique_id"]}}, CallEffect.READ
                )
                data = body.get("data")
                params = data.get("parameters") if isinstance(data, dict) else None
                type_row["parameters"] = (
                    [dict(p) for p in params if isinstance(p, Mapping)] if isinstance(params, list) else []
                )
        for element in elements:
            if isinstance(element.get("unique_id"), str) and element["unique_id"] in element_uids_wanted:
                body = await self._read(
                    "revit_get_element_parameters",
                    {"element": {"unique_id": element["unique_id"]}},
                    CallEffect.READ,
                )
                data = body.get("data")
                params = data.get("parameters") if isinstance(data, dict) else None
                if isinstance(params, list):
                    element["parameters"] = [dict(p) for p in params if isinstance(p, Mapping)]
        return {"elements": elements, "types": type_rows}

    def _resolve_element_entries(self, entries: list[Any]) -> list[Any]:
        """Canonical element entries to edits-builder entries (unique_id strings where resolved)."""
        resolved: list[Any] = []
        for entry in entries:
            if isinstance(entry, Ref):
                ref = entry.ref
                rule = RefRule(kinds=_STRUCTURE_KINDS, field="element_ids")
                value = resolve_ref(ref, rule, self._store, self._binder.revision).value
                if not isinstance(value, Mapping):
                    raise ContractError(
                        ErrorCode.INVALID_ARGUMENT, "element ref must select a whole row", field="element_ids"
                    )
                uid = value.get("unique_id")
                resolved.append(str(uid) if isinstance(uid, str) and uid else entry)
            else:
                resolved.append(entry)
        return resolved

    def _edit_kwargs(self, descriptor: ToolDescriptor, model: ParamModel, raw_args: _Obj) -> dict[str, Any]:
        """The `_edits_mcp` kwargs of one canonical call (references resolved where the store can)."""
        del raw_args  # resolved from the validated model; raw `$ref`s ride along as Ref objects
        kwargs: dict[str, Any] = {}
        if descriptor.name == "revit_create_family_type":
            if getattr(model, "family", None) is not None:
                kwargs["family"] = model.family  # type: ignore[attr-defined]
            if getattr(model, "source_type_id", None) is not None:
                kwargs["source_type_id"] = model.source_type_id  # type: ignore[attr-defined]
            kwargs["new_type_name"] = getattr(model, "new_type_name", None)
            return kwargs
        for key in ("type_id", "type_unique_id", "type_family", "type_name", "expected_instances"):
            value = getattr(model, key, None)
            if value is not None:
                kwargs[key] = value
        element_ids = getattr(model, "element_ids", None)
        if element_ids is not None:
            kwargs["element_ids"] = self._resolve_element_entries(list(element_ids))
        for key in ("parameter", "parameter_name", "value_mm", "value", "unit", "parameters"):
            value = getattr(model, key, None)
            if value is not None:
                kwargs[key] = value.value if key == "value_mm" and isinstance(value, Quantity) else value
        return kwargs

    async def _wire_for(
        self, descriptor: ToolDescriptor, model: ParamModel, raw_args: _Obj
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """`(wire arguments without op_id, prior read)` for one canonical write, fully validated."""
        kwargs = self._edit_kwargs(descriptor, model, raw_args)
        # First pass with an empty prior resolves plain unique_id addressing; the shared-type and
        # resolution rules need the real prior, fetched for the targets the kwargs name.
        type_wanted: set[str] = set()
        if isinstance(kwargs.get("type_unique_id"), str):
            type_wanted.add(str(kwargs["type_unique_id"]))
        element_wanted = {entry for entry in kwargs.get("element_ids") or () if isinstance(entry, str)}
        prior = await self._prior(type_rows_wanted=type_wanted, element_uids_wanted=element_wanted)
        # The targeted type's and elements' parameters, read into the prior rows for resolution.
        row = _targeted_type_row(prior["types"], kwargs)
        if row is not None and isinstance(row.get("unique_id"), str) and not row.get("parameters"):
            body = await self._read(
                "revit_get_type_parameters", {"type": {"unique_id": row["unique_id"]}}, CallEffect.READ
            )
            data = body.get("data")
            params = data.get("parameters") if isinstance(data, dict) else None
            if isinstance(params, list):
                row["parameters"] = [dict(p) for p in params if isinstance(p, Mapping)]
        for entry in kwargs.get("element_ids") or ():
            element = next(
                (
                    item
                    for item in prior["elements"]
                    if (isinstance(entry, str) and item.get("unique_id") == entry)
                    or (isinstance(entry, int) and item.get("element_id") == entry)
                    or (
                        isinstance(entry, Mapping)
                        and item.get("unique_id") == entry.get("unique_id")
                        and entry.get("unique_id") is not None
                    )
                ),
                None,
            )
            if element is not None and isinstance(element.get("unique_id"), str):
                body = await self._read(
                    "revit_get_element_parameters",
                    {"element": {"unique_id": element["unique_id"]}},
                    CallEffect.READ,
                )
                data = body.get("data")
                params = data.get("parameters") if isinstance(data, dict) else None
                if isinstance(params, list):
                    element["parameters"] = [dict(p) for p in params if isinstance(p, Mapping)]
        _tool, wire = build_edit_args(_KIND_BY_TOOL[descriptor.name], prior=prior, **kwargs)
        return wire, prior

    async def _check_active(self, stamped: str) -> None:
        """The bound document must still be active before the send (AC11, nothing else sent)."""
        body = await self._read("revit_get_model_status", {}, CallEffect.READ)
        data = body.get("data")
        reported = data.get("model_id") if isinstance(data, dict) else None
        if reported != stamped:
            raise ContractError(
                ErrorCode.CONFLICT,
                f"the active document model_id {reported!r} is not the bound document {stamped!r}",
                retryable=False,
                field="model_open",
                received=reported if isinstance(reported, str) else None,
            )

    def _targets(
        self, descriptor: ToolDescriptor, wire: Mapping[str, Any], prior: Mapping[str, Any], reply: Mapping[str, Any]
    ) -> list[WriteTarget]:
        """The write-result targets of one applied write (created type read from the reply changes)."""
        changes = reply.get("changes") if isinstance(reply.get("changes"), Mapping) else {}
        created = changes.get("created") if isinstance(changes, Mapping) else None
        if descriptor.name == "revit_create_family_type" and isinstance(created, list) and created:
            first = created[0]
            if isinstance(first, Mapping):
                return [
                    WriteTarget(
                        unique_id=str(first["unique_id"]) if isinstance(first.get("unique_id"), str) else None,
                        type_id=int(first["element_id"])
                        if isinstance(first.get("element_id"), int) and not isinstance(first.get("element_id"), bool)
                        else None,
                    )
                ]
        targets: list[WriteTarget] = []
        for item in _dicts(wire.get("items")):
            element_ref = _mapping(item.get("element"))
            type_ref = _mapping(item.get("type"))
            unique_id = element_ref.get("unique_id") or type_ref.get("unique_id")
            type_id: int | None = None
            if isinstance(type_ref.get("unique_id"), str):
                row = next(
                    (r for r in _dicts(prior.get("types")) if r.get("unique_id") == type_ref["unique_id"]),
                    None,
                )
                raw_id = row.get("type_id") if row is not None else None
                type_id = int(raw_id) if isinstance(raw_id, int) and not isinstance(raw_id, bool) else None
            elif isinstance(type_ref.get("element_id"), int):
                type_id = int(type_ref["element_id"])
            targets.append(
                WriteTarget(
                    unique_id=str(unique_id) if isinstance(unique_id, str) and unique_id else None,
                    type_id=type_id,
                )
            )
        # A target with no id at all cannot be stored; the caller refs always carry one in practice.
        return [target for target in targets if target.unique_id or target.type_id is not None] or [
            WriteTarget(unique_id="model")
        ]

    async def call(self, tool: str, args: Mapping[str, JsonValue], *, op_id: str, model: str | None) -> Envelope:
        """As `AdapterToolPort.call`: a ledgered write with read-back; failures are failure envelopes."""
        try:
            return await self._call(self._find(tool), args, op_id, model)
        except (ContractError, ToolFailed) as error:
            return make_failure(error.detail)

    async def _call(
        self, descriptor: ToolDescriptor, args: Mapping[str, JsonValue], op_id: str, model: str | None
    ) -> Envelope:
        section = self._config.servers[self._server]
        self._health.check(section.host_key)
        role = self._role(descriptor.timeout_class)
        started, began = self._clock.now(), self._clock.now_ms()
        validated = validate_call(
            self._models[descriptor.args_model], args, source=self._store, current_revision=self._binder.revision
        )
        binding = await self._binder.binding(section.host_key, model, descriptor)
        wire, prior = await self._wire_for(descriptor, validated.model, args)
        stamped = self._stamped(model)
        await self._check_active(stamped)
        # Pre-image: observe the targets before the send and store it for the ledger (section 4.10).
        pre_image_ref: str | None = None
        if self._reconciler is not None:
            lost_before = LostWrite(descriptor, validated.model, binding, known=False, pre_image=None)
            observed = await cast(RevitMcpReconciler, self._reconciler).observe(lost_before, self._read, requested=wire)
            if observed is not None:
                stored = make_envelope(
                    self._store,
                    tool=f"{self._allowlist.adapter}/{descriptor.name}",
                    kind="harness.run_output/1",
                    payload={"value": observed},
                    summary={},
                    reply={},
                    check=self._check,
                    host=binding.host,
                    inputs=validated.inputs,
                    started_at=started,
                    duration_ms=self._clock.now_ms() - began,
                )
                pre_image_ref = f"{stored.result_id}#/value"
        sent: dict[str, Any] = {**wire, "op_id": op_id}
        entry = _McpLedgerEntry(
            op_id=op_id,
            tool=descriptor.name,
            args_sha256=payload_sha256(dict(args)),
            target=_McpTarget(product="Revit", pid=binding.target.pid, model_id=stamped),
            pre_image_ref=pre_image_ref,
            sent={str(k): v for k, v in sent.items()},
            sent_at=self._clock.now(),
        )
        try:
            self._ledger_for(None).append(entry)
        except OSError as error:
            incident = self._ids.new_ulid()
            raise ContractError(
                ErrorCode.INTERNAL, f"{descriptor.name} not sent, ledger: {error}", incident_id=incident
            ) from error
        try:
            result = await self._caller.call(self._server, role, descriptor.name, sent, CallEffect.WRITE)
        except ToolFailed as error:
            raise self._lost(error.detail, section.host_key, op_id, bump_epoch=False) from error
        dumped = result.model_dump(by_alias=True, mode="json")
        parsed = parse_revit_mcp_reply(dumped)
        if parsed.raw_error is not None:
            detail = self._map_failure(parsed.raw_error, tool=descriptor.name, op_id=op_id)
            raise self._lost(detail, section.host_key, op_id, bump_epoch=True)
        reply = parse_reply(dumped)
        # Settlement: mandatory read-back, then the work_on_copy save, then the stored result.
        try:
            tolerance = self._tolerance()
        except Exception:
            tolerance = None
        issues = await readback_issues(self._raw_call, expect_write(descriptor.name, wire), tolerance_ratio=tolerance)
        if self._save_after_write:
            await self._save_settlement(section.host_key, role, op_id, model)
        host = binding.host
        revision = parsed.data.get("model_revision") if parsed.data else None
        if host is not None and isinstance(revision, int) and not isinstance(revision, bool):
            host = host.model_copy(update={"model_revision": revision})
        targets = self._targets(descriptor, wire, prior, reply)
        summary_text = f"{descriptor.name} op_id={op_id} model_revision={revision}"
        payload = RevitWriteResult(
            tool=descriptor.name, op_id=op_id, targets=targets, reply_summary=summary_text[:200]
        ).model_dump(mode="json")
        summary: dict[str, JsonValue] = {"model_revision": revision if isinstance(revision, int) else None}
        if issues:
            summary["readback_issues"] = [issue.code for issue in issues]
        return make_envelope(
            self._store,
            tool=f"{self._allowlist.adapter}/{descriptor.name}",
            kind=descriptor.result_kind or "harness.run_output/1",
            payload=cast("dict[str, JsonValue]", payload),
            summary=summary,
            reply=reply,
            check=self._check,
            host=host,
            inputs=validated.inputs,
            started_at=started,
            duration_ms=self._clock.now_ms() - began,
        )

    async def _save_settlement(self, host_key: str, role: str, op_id: str, model: str | None) -> None:
        """The real save after an applied write (`work_on_copy`): the copy file must carry the edit."""
        save_op = f"{op_id}:save"
        try:
            result = await self._caller.call(
                self._server, role, "revit_save_document", {"op_id": save_op}, CallEffect.WRITE
            )
        except ToolFailed as error:
            raise self._lost(error.detail, host_key, op_id, bump_epoch=False) from error
        dumped = result.model_dump(by_alias=True, mode="json")
        parsed = parse_revit_mcp_reply(dumped)
        if parsed.raw_error is not None:
            detail = self._map_failure(parsed.raw_error, tool="revit_save_document", op_id=save_op)
            raise self._lost(detail, host_key, op_id, bump_epoch=True)
        if self._host is not None and model is not None and hasattr(self._host, "note_adapter_write"):
            self._host.note_adapter_write(model)

    async def _lost_write(
        self, descriptor: ToolDescriptor, model: ParamModel, args: _Obj, op_id: str | None
    ) -> LostWrite:
        """The lost write of `op_id`: its journaled wire arguments' pre-image from the durable ledger."""
        key = args.get("model")
        binding = await self._binder.binding(
            self._config.servers[self._server].host_key, key if isinstance(key, str) else None, descriptor
        )
        entry = self._ledger_for(None).find(op_id) if op_id else None
        ref = entry.pre_image_ref if entry is not None else None
        pre_image = None
        if ref is not None:
            pre_image = resolve_ref(ref, RefRule(), self._store, _untracked).value
        return LostWrite(descriptor, model, binding, ref is not None, pre_image)

    async def reconcile(self, tool: str, args: Mapping[str, JsonValue], op_id: str) -> Reconciliation:
        """Decide whether the call `op_id` of `tool` took effect: server op first, then reading."""
        descriptor, reconciler = self._find(tool), self._reconciler
        if not isinstance(reconciler, RevitMcpReconciler):
            raise ContractError(ErrorCode.INVALID_ARGUMENT, f"{tool} has no reconciler", field="tool")
        started, began = self._clock.now(), self._clock.now_ms()
        validated = validate_call(
            self._models[descriptor.args_model], args, source=self._store, current_revision=_untracked
        )
        lost = await self._lost_write(descriptor, validated.model, args, op_id)
        entry = self._ledger_for(None).find(op_id)
        decision = await reconciler.decide(
            lost, self._read, op_id, requested=dict(entry.sent) if entry is not None else None
        )
        stored = self._stored(descriptor, lost, validated.inputs, {"value": decision.evidence}, started, began)
        self._health.reconciled(op_id)
        return Reconciliation(
            outcome=decision.outcome,
            missing=decision.missing,
            evidence=(Ref.model_validate({"$ref": stored.result_id}),),
        )

    async def read_back(self, tool: str, args: Mapping[str, JsonValue]) -> Envelope | None:
        """The state a write of `tool` left (or, before it, its pre-image), observed through the reconciler."""
        descriptor = self._find(tool)
        if self._reconciler is None or not self.supports_reconcile(tool):
            return None
        started, began = self._clock.now(), self._clock.now_ms()
        validated = validate_call(
            self._models[descriptor.args_model], args, source=self._store, current_revision=_untracked
        )
        wire, _prior = await self._wire_for(descriptor, validated.model, args)
        lost = await self._lost_write(descriptor, validated.model, args, None)
        observed = await cast(RevitMcpReconciler, self._reconciler).observe(lost, self._read, requested=wire)
        if observed is None:
            return None
        return self._stored(descriptor, lost, validated.inputs, {"value": observed}, started, began)
