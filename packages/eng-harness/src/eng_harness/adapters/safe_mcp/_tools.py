"""The SAFE `ToolPort` over the merged T6 to T8 modules (plan 0017 T14; spec 0017 AC27, 4.11).

`SafeToolPort` serves the footing stage's tools through `ctx.tool` in the `EtabsToolPort` pattern:
`safe_assign_joint_loads` and `safe_define_load_combinations` (writes, with the T7 read-back and
reconcile), `safe_save_model`, `safe_run_analysis` on the long class with `safe_get_analysis_status`,
`safe_get_soil_pressures` and `safe_get_base_reactions`, plus the T13 composed read
`safe_read_model_state` as adapter-local. No call carries a `target` (the server binds its instance
at startup) and no tool outside the served set is accepted (`INVALID_ARGUMENT`).

One `ctx.tool` write call is exactly one server batch under the engine-journaled `op_id`, passed
unchanged to the server request and to `safe_reconcile_operation`: the port never mints an adapter
id, never accepts an `op_id` from the caller's arguments and never splits one call into several
batches (a joint-loads call over the 500-row server batch rule is refused before anything is
sent). The ledger entry is appended before the send, with the pre-write punch-dimension snapshot
recorded as its durable pre-image (`record_pre_image`/`read_back` path); reconciliation uses that
recorded pre-image, never a fresh post-write read. Host error replies map through
`SafeErrorMapper`. Units: canonical in, the server's boundary units out (the two match, so values
pass through the T6 `_item` conversion unchanged).
"""

import hashlib
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Literal, cast

from eng_contract.canonical import payload_sha256
from eng_contract.envelope import Envelope, SuccessEnvelope, make_failure
from eng_contract.errors import ContractError, ErrorCode, ErrorDetail
from eng_contract.ids import Clock, IdSource
from eng_contract.kinds.model import Combination
from eng_contract.params import ParamModel
from eng_contract.refs import Ref, RefString
from eng_contract.store import ResultStore
from pydantic import Field, JsonValue

from eng_harness._kinds import (
    BaseReactions,
    JointLoad,
    JointLoads,
    SafeAnalysisStatus,
    SafeSoilPressures,
    SafeSoilPressureSummary,
)
from eng_harness.adapters._allowlist import Allowlist
from eng_harness.adapters._args import validate_call
from eng_harness.adapters._descriptors import ToolDescriptor
from eng_harness.adapters._envelope import make_envelope, parse_reply
from eng_harness.adapters._errors import HostHealth
from eng_harness.adapters._ledger import LedgerEntry, WriteLedger
from eng_harness.adapters._toolport import (
    AdapterToolPort,
    Binding,
    Builder,
    Decision,
    HostCaller,
    HostRead,
    LostWrite,
    ModelBinder,
    Reader,
)
from eng_harness.adapters.safe_mcp import safe_mcp_allowlist
from eng_harness.adapters.safe_mcp._analysis import _bad as _analysis_bad
from eng_harness.adapters.safe_mcp._analysis import _flag, map_analysis_case
from eng_harness.adapters.safe_mcp._checks import (
    _JOINT_LOAD_FIELDS,
    _JOINT_LOADS_TABLE,
    _TABLE_TOOL,
    SafeLoadChecker,
    index_punch_dims,
)
from eng_harness.adapters.safe_mcp._edits import _item, _prepare_combinations, _prepare_joint_loads, combo_name
from eng_harness.adapters.safe_mcp._errors import SafeErrorMapper, page_items, parse_safe_error_reply, success_body
from eng_harness.adapters.safe_mcp._read_state_tool import READ_TOOLS, ModelArgs
from eng_harness.adapters.safe_mcp._reconcile import SafeReconciler, reconcile_answer
from eng_harness.adapters.safe_mcp._results import (
    _SOURCE_TAG,
    _checked_selection,
    map_base_row,
    map_soil_row,
)
from eng_harness.adapters.safe_mcp._results import (
    _bad as _results_bad,
)
from eng_harness.adapters.safe_mcp._state import _COMBO as _SERVER_COMBO_TYPES
from eng_harness.adapters.safe_mcp._state import HostCall, _num
from eng_harness.errors import ToolFailed
from eng_harness.ports import Reconciliation, ServerCheck
from eng_harness.servers import CallEffect, ServersConfig

__all__ = [
    "AssignJointLoadsArgs",
    "DefineLoadCombinationsArgs",
    "GetAnalysisStatusArgs",
    "GetBaseReactionsArgs",
    "GetSoilPressuresArgs",
    "RunAnalysisArgs",
    "SafeToolPort",
    "SaveModelArgs",
    "tool_allowlist",
]

_ASSIGN = "safe_assign_joint_loads"
_COMBOS = "safe_define_load_combinations"
_SAVE = "safe_save_model"
_RUN = "safe_run_analysis"
_STATUS = "safe_get_analysis_status"
_SOIL = "safe_get_soil_pressures"
_BASE = "safe_get_base_reactions"
_ASSIGNED_TOOL = "safe_get_assigned_loads"
_RECONCILE_TOOL = "safe_reconcile_operation"
_COMBO_LIST_TOOL = "safe_list_load_combinations"
_PAGE_LIMIT = 5000  # the server maximum page size, as the state reader pages (spec 0017 4.4)
_BATCH = 500  # the server batch rule for writes (safe-mcp PLAN section 6.1 rule 4)
_TIMEOUTS = frozenset({ErrorCode.TIMEOUT_NO_EFFECT, ErrorCode.TIMEOUT_UNKNOWN_OUTCOME})
_Obj = Mapping[str, JsonValue]

SERVED_TOOLS = frozenset({_ASSIGN, _COMBOS, _SAVE, _RUN, _STATUS, _SOIL, _BASE})
"""The allowlisted tools this port serves beside the adapter-local composed read (AC27)."""


class AssignJointLoadsArgs(ParamModel):
    """`safe_assign_joint_loads`: one batch of at most 500 neutral joint-load rows (T11 slices)."""

    model: str
    loads: list[JointLoad]


class DefineLoadCombinationsArgs(ParamModel):
    """`safe_define_load_combinations`: the neutral combinations of one batch (T6 mapping)."""

    model: str
    combos: list[Combination]


class SaveModelArgs(ParamModel):
    """`safe_save_model`: the bound model; the port supplies the journaled `op_id` and confirm."""

    model: str


class RunAnalysisArgs(ParamModel):
    """`safe_run_analysis`: the bound model on the long class; the port fixes `wait` true."""

    model: str


class GetAnalysisStatusArgs(ParamModel):
    """`safe_get_analysis_status`: the raw per-case status of the bound model."""

    model: str


class GetSoilPressuresArgs(ParamModel):
    """`safe_get_soil_pressures`: the explicit case list (required) with group/footing filters."""

    model: str
    load_cases: list[str] = Field(default_factory=list)
    load_combinations: list[str] = Field(default_factory=list)
    area: str | None = None
    group: str | None = None


class GetBaseReactionsArgs(ParamModel):
    """`safe_get_base_reactions`: the explicit case list (required), in canonical units."""

    model: str
    load_cases: list[str] = Field(default_factory=list)
    load_combinations: list[str] = Field(default_factory=list)


_ARG_MODELS: dict[str, type[ParamModel]] = {
    "ModelArgs": ModelArgs,
    "AssignJointLoadsArgs": AssignJointLoadsArgs,
    "DefineLoadCombinationsArgs": DefineLoadCombinationsArgs,
    "SaveModelArgs": SaveModelArgs,
    "RunAnalysisArgs": RunAnalysisArgs,
    "GetAnalysisStatusArgs": GetAnalysisStatusArgs,
    "GetSoilPressuresArgs": GetSoilPressuresArgs,
    "GetBaseReactionsArgs": GetBaseReactionsArgs,
}


def _local(name: str, args_model: str) -> ToolDescriptor:
    return ToolDescriptor(
        name=name, kind="read", timeout_class="call", effect="read",
        action="plain", args_model=args_model, units="none", confirm="never",
        products=("SAFE",),
    )  # fmt: skip


LOCAL_TOOLS = (  # adapter-local (spec 0017 §4.10): not in the server's tool list, so not in the allowlist file
    _local("safe_read_model_state", "ModelArgs"),
)
_LOCAL_NAMES = frozenset(tool.name for tool in LOCAL_TOOLS)


def tool_allowlist() -> Allowlist:
    """The packaged safe-mcp allowlist reduced to the served tools plus the adapter-local read."""
    full = safe_mcp_allowlist()
    served = tuple(tool for tool in full.tools if tool.name in SERVED_TOOLS)
    return full.model_copy(update={"tools": (*served, *LOCAL_TOOLS)})


def _raised(detail: ErrorDetail) -> ContractError:
    """The `ContractError` of a mapped host failure (the generic port's read path)."""
    names = ("incident_id", "host_code", "host_method", "precondition", "field", "expected", "received")
    extra = {name: value for name in names if (value := getattr(detail, name)) is not None}
    return ContractError(detail.code, detail.message, retryable=detail.retryable, **extra)


def _file_facts(path: Path | None) -> dict[str, JsonValue] | None:
    """The facts of one model file: existence, size, SHA-256 and mtime (ns); `None` when unprobeable."""
    if path is None:
        return None
    try:
        stats = path.stat()
    except OSError:
        return {"exists": False, "size": None, "sha256": None, "mtime_ns": None}
    try:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None
    # mtime as a string: nanosecond counts exceed the JSON safe-integer range the store enforces.
    return {"exists": True, "size": stats.st_size, "sha256": digest, "mtime_ns": str(stats.st_mtime_ns)}


def _file_outcome(before: Any, now: dict[str, JsonValue] | None) -> str | None:
    """`applied`/`not_applied` from a save's file facts against its pre-image; `None` when unverifiable.

    An unchanged file is a save that did not happen; a changed existing file (or a created one) is a
    save that did; a vanished file proves neither.
    """
    if not isinstance(before, dict) or now is None:
        return None
    if before == now:
        return "not_applied"
    if now.get("exists") is True:
        return "applied"
    return None


def _untracked(model_id: str) -> int | None:
    """The revision of no model: the references of a lost write are read for their values."""
    return None


async def _paged_punch_dims(read: HostRead) -> dict[tuple[str, str], tuple[float | None, float | None]]:
    """Every punch dimension through the port's parsed-body read, paged from the joint-loads table.

    The assigned-loads reply carries no dimensions on the real server, so the pre-write snapshot
    reads them from `safe_read_table` like the checker's read-back does.
    """
    found: dict[tuple[str, str], tuple[float | None, float | None]] = {}
    offset = 0
    while True:
        body = await read(
            _TABLE_TOOL,
            {
                "table_key": _JOINT_LOADS_TABLE,
                "fields": list(_JOINT_LOAD_FIELDS),
                "offset": offset,
                "limit": _PAGE_LIMIT,
            },
            CallEffect.READ,
        )
        data = body["data"]
        rows = data.get("rows")
        if body.get("complete") is False:
            received = len(rows) if isinstance(rows, list) else 0
            raise ContractError(
                ErrorCode.LIMIT_EXCEEDED, f"{_TABLE_TOOL}: the host page is incomplete", received=received
            )
        found.update(index_punch_dims(rows, data.get("column_units")))
        summary = body.get("summary")
        if not isinstance(summary, dict) or summary.get("truncated") is not True:
            return found
        if not rows:
            _results_bad(_TABLE_TOOL, "rows", "the host truncated a page without rows")
        offset += len(rows)


async def _paged_items(read: HostRead, tool: str, arguments: dict[str, Any]) -> list[dict[str, Any]]:
    """Every item of a paged safe read through the port's parsed-body `read`, pages joined."""
    rows: list[dict[str, Any]] = []
    offset = 0
    while True:
        body = await read(tool, {**arguments, "offset": offset, "limit": _PAGE_LIMIT}, CallEffect.READ)
        items, truncated = page_items(body, tool=tool)
        rows.extend(items)
        if not truncated:
            return rows
        if not items:
            raise ContractError(
                ErrorCode.HOST_ERROR,
                f"{tool}: the host truncated a page without rows",
                retryable=False,
                host_code="UNEXPECTED_REPLY",
                host_method=tool,
                field="items",
            )
        offset += len(items)


def _dim(value: Any) -> float | None:
    """One stored punch dimension: a number, or `None` when the snapshot held none."""
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _before_dims(lost: LostWrite) -> dict[tuple[str, str], tuple[float | None, float | None]]:
    """The durable pre-image snapshot: `{joint: {pattern: [x_dim_mm, y_dim_mm]}}` by key."""
    if not lost.known or not isinstance(lost.pre_image, dict):
        return {}
    found: dict[tuple[str, str], tuple[float | None, float | None]] = {}
    for joint, by_pattern in lost.pre_image.items():
        if not isinstance(by_pattern, dict):
            continue
        for pattern, dims in by_pattern.items():
            if isinstance(dims, list) and len(dims) == 2:
                found[(str(joint), str(pattern))] = (_dim(dims[0]), _dim(dims[1]))
    return found


def _missing_keys(lost: LostWrite) -> tuple[str, ...]:
    """The `Decision.missing` labels of a lost write: `joint/pattern`, else combination names."""
    if isinstance(lost.model, AssignJointLoadsArgs):
        return tuple(f"{row.joint}/{row.pattern}" for row in lost.model.loads)
    if isinstance(lost.model, DefineLoadCombinationsArgs):
        return tuple(combo.name for combo in lost.model.combos)
    return ()


def _combo_found(row: Mapping[str, Any]) -> tuple[str, tuple[str, tuple[tuple[str, str, float], ...]]] | None:
    """One listed combination as `(native type, components)`; `None` outside the documented shape."""
    name, code, components = row.get("name"), row.get("combo_type"), row.get("components")
    native = _SERVER_COMBO_TYPES.get(code) if isinstance(code, int) and not isinstance(code, bool) else None
    if not isinstance(name, str) or native is None or not isinstance(components, list):
        return None
    parts: list[tuple[str, str, float]] = []
    for part in components:
        if not isinstance(part, dict) or not isinstance(part.get("kind"), str) or not isinstance(part.get("name"), str):
            return None
        factor = part.get("factor")
        if isinstance(factor, bool) or not isinstance(factor, int | float):
            return None
        parts.append((part["kind"], part["name"], float(factor)))
    return name, (combo_name(native), tuple(parts))


class _SafeReconciler:
    """The port's reconciler: the server's answer first, then the T7 rules row by row (AC18, AC27).

    Joint loads reuse `_checks.compare_row` with the durable ledger pre-image and the frozen basis
    tolerance; combinations read back from `safe_list_load_combinations`. `tolerance` resolves the
    basis field `checks.readback_relative_tolerance_ratio` (`None` keeps T7's missing-tolerance
    behavior: the row is `unknown`, never repeated). A save is verified by the file itself (lane 12,
    review 7.1): the real server reconciles a completed `safe_save_model` as `undetermined`, so its
    non-`applied` answers never decide a file write alone — the model file's facts against the
    recorded pre-image do, and an unverifiable file is `unknown` for the engineer.
    """

    def __init__(
        self,
        *,
        tolerance: Callable[[], float | None],
        ids: IdSource,
        model_file: Callable[[str], Path | None] | None = None,
    ) -> None:
        self._tolerance, self._ids, self._model_file = tolerance, ids, model_file

    async def observe(self, lost: LostWrite, read: HostRead) -> dict[str, JsonValue] | None:
        """The pre-write snapshot of the write's rows, or `None` when the tool has no read-back."""
        if isinstance(lost.model, AssignJointLoadsArgs):
            by_dims = await _paged_punch_dims(read)
            snapshot: dict[str, JsonValue] = {}
            for row in lost.model.loads:
                found_dims = by_dims.get((row.joint, row.pattern), (None, None))
                dims: list[JsonValue] = [_dim(found_dims[0]), _dim(found_dims[1])]
                if row.joint not in snapshot:
                    snapshot[row.joint] = {}
                nested = snapshot[row.joint]
                if isinstance(nested, dict):
                    nested[row.pattern] = dims
            return snapshot
        if isinstance(lost.model, DefineLoadCombinationsArgs):
            names = {combo.name for combo in lost.model.combos}
            combos: dict[str, JsonValue] = {}
            for listed in await _paged_items(read, _COMBO_LIST_TOOL, {}):
                found = _combo_found(listed)
                if found is not None and found[0] in names:
                    combos[found[0]] = {
                        "combo_type": found[1][0],
                        "components": cast("list[JsonValue]", [list(part) for part in found[1][1]]),
                    }
            return combos
        if isinstance(lost.model, SaveModelArgs) and self._model_file is not None:
            facts = _file_facts(self._model_file(lost.model.model))
            return cast("JsonValue", facts) if facts is not None else None
        return None

    async def decide(
        self, lost: LostWrite, read: HostRead, op_id: str = "", host_call: HostCall | None = None
    ) -> Decision:
        """The outcome of the lost write under `op_id, from the server answer plus read-back."""
        if isinstance(lost.model, AssignJointLoadsArgs) and host_call is not None:
            result = await SafeReconciler(call=host_call, ids=self._ids).reconcile(
                op_id,
                expected=JointLoads(loads=list(lost.model.loads)),
                before=_before_dims(lost),
                tolerance_ratio=self._tolerance(),
            )
            missing = tuple(f"{joint}/{pattern}" for joint, pattern in result.missing)
            return Decision(
                outcome=result.outcome,
                missing=missing,
                evidence={
                    "outcome": result.outcome,
                    "missing": list(missing),
                    "evidence": list(result.evidence),
                },
            )
        body: dict[str, Any]
        if host_call is not None:
            # The raw path (as the T7 reconciler reads it): the parsed-body read cannot see the
            # server's NOT_FOUND envelope, which `parse_reply` reports as UNEXPECTED_REPLY.
            raw = dict(await host_call(_RECONCILE_TOOL, {"op_id": op_id}, CallEffect.READ))
            if (reply := parse_safe_error_reply(raw)) is not None:
                if reply.code == "NOT_FOUND":
                    return self._not_found(lost, op_id)
                detail = SafeErrorMapper(self._ids).map(
                    reply, effect=CallEffect.READ, tool=_RECONCILE_TOOL, op_id=op_id
                )
                raise _raised(detail)
            body = success_body(raw, tool=_RECONCILE_TOOL)
        else:
            try:
                body = await read(_RECONCILE_TOOL, {"op_id": op_id}, CallEffect.READ)
            except ContractError as error:
                if error.detail.code is not ErrorCode.NOT_FOUND:
                    raise
                return self._not_found(lost, op_id)
        status, lines = reconcile_answer(body)
        evidence: dict[str, JsonValue] = {"status": status, "op_id": op_id, "server_evidence": list(lines)}
        if status == "applied":
            return Decision(outcome="applied", evidence=evidence)
        if isinstance(lost.model, SaveModelArgs):
            return self._decide_save(lost, evidence)
        if status == "not_applied":
            missing = _missing_keys(lost)
            return Decision(outcome="not_applied", evidence={**evidence, "missing": list(missing)}, missing=missing)
        if isinstance(lost.model, DefineLoadCombinationsArgs):
            return await self._decide_combos(lost.model, read, evidence)
        return Decision(outcome="unknown", evidence=evidence)

    def _not_found(self, lost: LostWrite, op_id: str) -> Decision:
        """The server never journaled `op_id`: a save still verifies by its file (review 7.1)."""
        evidence: dict[str, JsonValue] = {
            "status": "NOT_FOUND",
            "op_id": op_id,
            "server_evidence": [f"{_RECONCILE_TOOL} reports NOT_FOUND for op_id {op_id!r}"],
        }
        if isinstance(lost.model, SaveModelArgs):
            return self._decide_save(lost, evidence)
        missing = _missing_keys(lost)
        return Decision(outcome="not_applied", evidence={**evidence, "missing": list(missing)}, missing=missing)

    def _decide_save(self, lost: LostWrite, evidence: dict[str, JsonValue]) -> Decision:
        """A save's outcome from the model file itself against its recorded pre-image (review 7.1).

        The server's non-`applied` answers for file writes are wrong on the real server (a completed
        save reconciles `undetermined`), so they never repeat a file write alone: an unchanged file
        is `not_applied`, a changed one `applied`, and an unverifiable one `unknown`.
        """
        if not isinstance(lost.model, SaveModelArgs):  # narrowed by both callers
            return Decision(outcome="unknown", evidence=evidence)
        now = _file_facts(self._model_file(lost.model.model)) if self._model_file is not None else None
        outcome = _file_outcome(lost.pre_image if lost.known else None, now)
        probed: dict[str, JsonValue] = {"file_before": lost.pre_image if lost.known else None, "file_now": now}
        if outcome is None:
            return Decision(outcome="unknown", evidence={**evidence, **probed})
        outcome_literal: Literal["applied", "not_applied"] = "applied" if outcome == "applied" else "not_applied"
        return Decision(outcome=outcome_literal, evidence={**evidence, **probed})

    async def _decide_combos(
        self, args: DefineLoadCombinationsArgs, read: HostRead, evidence: dict[str, JsonValue]
    ) -> Decision:
        """Read-back of a partial or undetermined combinations answer against the wanted items."""
        if not args.combos:
            return Decision(outcome="unknown", evidence=evidence)
        found: dict[str, tuple[str, tuple[tuple[str, str, float], ...]]] = {}
        for row in await _paged_items(read, _COMBO_LIST_TOOL, {}):
            parsed = _combo_found(row)
            if parsed is not None:
                found[parsed[0]] = parsed[1]
        wanted = {item["name"]: item for item in _prepare_combinations(args.combos)}
        missing: list[str] = []
        for combo in args.combos:
            item = wanted[combo.name]
            components = item["components"]
            if not isinstance(components, list) or any(not isinstance(part, dict) for part in components):
                missing.append(combo.name)
                continue
            want_parts = tuple(
                (str(part["kind"]), str(part["name"]), float(part["factor"]))
                for part in components
                if "kind" in part and "name" in part and "factor" in part
            )
            if found.get(combo.name) != (str(item["combo_type"]), want_parts):
                missing.append(combo.name)
        if not missing:
            return Decision(outcome="applied", evidence=evidence)
        outcome: Literal["applied", "not_applied", "partial", "unknown"] = (
            "not_applied" if len(missing) == len(args.combos) else "partial"
        )
        return Decision(
            outcome=outcome,
            evidence={**evidence, "missing": cast("list[JsonValue]", missing)},
            missing=tuple(missing),
        )


def _builder[M: ParamModel](cls: type[M], build: Callable[[M, Binding], dict[str, JsonValue]]) -> Builder:
    """A `Builder` from a canonical model: the wrong model is a `TypeError` naming both (Etabs pattern)."""

    def run(model: ParamModel, descriptor: ToolDescriptor, binding: Binding) -> dict[str, JsonValue]:
        if not isinstance(model, cls):
            raise TypeError(f"{descriptor.name} builds from {cls.__name__}, not {type(model).__name__}")
        return build(model, binding)

    return run


def _assign(model: AssignJointLoadsArgs, binding: Binding) -> dict[str, JsonValue]:
    """One batch: over 500 rows is refused before anything is sent or ledgered; `_item` serializes it."""
    del binding
    if len(model.loads) > _BATCH:
        raise ContractError(
            ErrorCode.INVALID_ARGUMENT,
            f"{_ASSIGN}: one call is one batch of at most {_BATCH} rows, got {len(model.loads)}",
            field="loads",
        )
    prepared = _prepare_joint_loads(JointLoads(loads=list(model.loads)))
    batch = prepared.batches[0] if prepared.batches else ()
    return cast("dict[str, JsonValue]", {"items": [_item(row) for row in batch]})


def _combos(model: DefineLoadCombinationsArgs, binding: Binding) -> dict[str, JsonValue]:
    """The prepared combination items of one batch; over 500 is refused before anything is sent."""
    del binding
    if len(model.combos) > _BATCH:
        raise ContractError(
            ErrorCode.INVALID_ARGUMENT,
            f"{_COMBOS}: one call is one batch of at most {_BATCH} items, got {len(model.combos)}",
            field="combos",
        )
    return cast("dict[str, JsonValue]", {"items": _prepare_combinations(list(model.combos))})


def _save(model: SaveModelArgs, binding: Binding) -> dict[str, JsonValue]:
    """`safe_save_model` of the bound model: the port supplies the journaled `op_id` and `confirm`."""
    del model, binding
    return {}


def _run(model: RunAnalysisArgs, binding: Binding) -> dict[str, JsonValue]:
    """`safe_run_analysis` on the long class: `wait` fixed true (the engine's save came first)."""
    del model, binding
    return {"wait": True}


def _status_args(model: GetAnalysisStatusArgs, binding: Binding) -> dict[str, JsonValue]:
    """`safe_get_analysis_status`: no arguments beside the bound instance."""
    del model, binding
    return {}


def _soil_args(model: GetSoilPressuresArgs, binding: Binding) -> dict[str, JsonValue]:
    """The explicit case list (required, before any send) with the group/footing filters."""
    del binding
    cases, combos = _checked_selection(_SOIL, list(model.load_cases), list(model.load_combinations))
    arguments: dict[str, JsonValue] = {
        "load_cases": cast("list[JsonValue]", cases),
        "load_combinations": cast("list[JsonValue]", combos),
    }
    if model.area is not None:
        arguments["area"] = model.area
    if model.group is not None:
        arguments["group"] = model.group
    return arguments


def _base_args(model: GetBaseReactionsArgs, binding: Binding) -> dict[str, JsonValue]:
    """The explicit case list (required, before any send) of the base reactions."""
    del binding
    cases, combos = _checked_selection(_BASE, list(model.load_cases), list(model.load_combinations))
    return {
        "load_cases": cast("list[JsonValue]", cases),
        "load_combinations": cast("list[JsonValue]", combos),
    }


BUILDERS: dict[str, Builder] = {
    _ASSIGN: _builder(AssignJointLoadsArgs, _assign),
    _COMBOS: _builder(DefineLoadCombinationsArgs, _combos),
    _SAVE: _builder(SaveModelArgs, _save),
    _RUN: _builder(RunAnalysisArgs, _run),
    _STATUS: _builder(GetAnalysisStatusArgs, _status_args),
    _SOIL: _builder(GetSoilPressuresArgs, _soil_args),
    _BASE: _builder(GetBaseReactionsArgs, _base_args),
}
"""The served tools' builders: canonical models to host arguments, no `target`, no `model`."""


def _status_reader(args: GetAnalysisStatusArgs, reply: dict[str, Any]) -> dict[str, JsonValue]:
    """The raw status reply as `harness.safe_analysis_status/1` (T8 mapping, codes stay raw)."""
    del args
    data = reply.get("data")
    if not isinstance(data, dict):
        _analysis_bad(_STATUS, "data", "the analysis status reply carries no data object")
    cases = data.get("cases")
    if not isinstance(cases, list):
        _analysis_bad(_STATUS, "cases", "the analysis status reply carries no case list")
    status = SafeAnalysisStatus(
        locked=_flag(data, tool=_STATUS, field="locked"),
        analysis_current=_flag(data, tool=_STATUS, field="analysis_current"),
        all_finished=_flag(data, tool=_STATUS, field="all_finished"),
        cases=[map_analysis_case(row) for row in cases],
    )
    return cast("dict[str, JsonValue]", status.model_dump(mode="json", by_alias=True))


def _soil_reader(args: GetSoilPressuresArgs, reply: dict[str, Any]) -> dict[str, JsonValue]:
    """Joined soil-pressure rows as `harness.safe_soil_pressures/1` (T8 mapping and unique key)."""
    cases, combos = _checked_selection(_SOIL, list(args.load_cases), list(args.load_combinations))
    items = reply["data"].get("items")
    if not isinstance(items, list):
        _results_bad(_SOIL, "items", "the soil-pressure reply carries no item list")
    rows = [map_soil_row(row, cases=cases, combos=combos) for row in items]
    seen: set[tuple[str | None, str | None, str, str | None]] = set()
    for row in rows:
        key = (row.area, row.joint, row.case.case, row.case.step)
        if key in seen:
            _results_bad(_SOIL, "items", f"the (area, joint, case, step) key is not unique: {key!r}")
        seen.add(key)
    pressures = [row.pressure_kpa for row in rows]
    payload = SafeSoilPressures(
        source_table=_SOURCE_TAG,
        sign_convention="host_unconfirmed/1",
        field_map_status="reference",
        rows=rows,
        summary=SafeSoilPressureSummary(
            count=len(rows),
            min_kpa=min(pressures) if pressures else None,
            max_kpa=max(pressures) if pressures else None,
        ),
    )
    return cast("dict[str, JsonValue]", payload.model_dump(mode="json", by_alias=True))


def _base_reader(args: GetBaseReactionsArgs, reply: dict[str, Any]) -> dict[str, JsonValue]:
    """Joined base-reaction rows as `harness.base_reactions/1` with the centroid as evidence (T8)."""
    cases, combos = _checked_selection(_BASE, list(args.load_cases), list(args.load_combinations))
    data = reply["data"]
    items = data.get("items")
    if not isinstance(items, list):
        _results_bad(_BASE, "items", "the base-reactions reply carries no item list")
    payload = BaseReactions(
        moment_reference="host_unconfirmed/1",
        centroid_x_mm=_num(data.get("centroid_x_mm"), field="centroid_x_mm", tool=_BASE),
        centroid_y_mm=_num(data.get("centroid_y_mm"), field="centroid_y_mm", tool=_BASE),
        rows=[map_base_row(row, cases=cases, combos=combos) for row in items],
    )
    return cast("dict[str, JsonValue]", payload.model_dump(mode="json", by_alias=True))


RESULT_READERS: dict[str, Callable[[ParamModel, dict[str, Any]], dict[str, JsonValue]]] = {
    _STATUS: cast("Callable[[ParamModel, dict[str, Any]], dict[str, JsonValue]]", _status_reader),
    _SOIL: cast("Callable[[ParamModel, dict[str, Any]], dict[str, JsonValue]]", _soil_reader),
    _BASE: cast("Callable[[ParamModel, dict[str, Any]], dict[str, JsonValue]]", _base_reader),
}
"""The served result reads' readers over one joined reply (the validated call selects the cases)."""


class SafeToolPort(AdapterToolPort):
    """`AdapterToolPort` with the journaled `op_id` passed through unchanged and no `target` ever sent.

    `tolerance` supplies the frozen read-back ratio (`checks.readback_relative_tolerance_ratio`); it is
    evaluated at each post-write read-back and reconcile, so a basis frozen after construction still applies.
    No provider, or a provider returning `None`, keeps T7's missing-tolerance behavior (never a default).
    """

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
        tolerance: Callable[[], float | None] | None = None,
        errors: SafeErrorMapper | None = None,
        reconciler: _SafeReconciler | None = None,
        model_file: Callable[[str], Path | None] | None = None,
        **wiring: Any,
    ) -> None:  # fmt: skip
        self._mapper = errors if errors is not None else SafeErrorMapper(ids)
        self._tolerance = tolerance
        readers = cast("dict[str, Reader]", RESULT_READERS)
        if reconciler is None:
            reconciler = _SafeReconciler(
                tolerance=tolerance if tolerance is not None else (lambda: None), ids=ids, model_file=model_file
            )
        super().__init__(
            allowlist=tool_allowlist(), config=config, server=server, caller=caller, binder=binder,
            store=store, ledger=ledger, clock=clock, ids=ids, check=check, arg_models=_ARG_MODELS,
            builders=dict(BUILDERS), readers=readers, health=HostHealth(), errors=self._mapper,
            reconciler=reconciler,
            record_pre_image=True,
            **wiring,
        )  # fmt: skip

    async def call(self, tool: str, args: Mapping[str, JsonValue], *, op_id: str, model: str | None) -> Envelope:
        """As `AdapterToolPort.call`; the composed read answers its parts, everything else sends one call.

        Raises:
            ContractError: `INVALID_ARGUMENT` for a tool outside the served set.
        """
        try:
            descriptor = self._find(tool)
            if tool in READ_TOOLS:
                return await self._read_parts(descriptor, args, model)
            return await self._call(descriptor, args, op_id, model)
        except (ContractError, ToolFailed) as error:
            return make_failure(error.detail)

    async def _pre_image(self, tool: str, args: Mapping[str, JsonValue]) -> RefString | None:
        """Point the durable ledger at the observation stored under this port's `value` key."""
        before = await self.read_back(tool, dict(args))
        if before is None:
            return None
        if not isinstance(before, SuccessEnvelope):
            raise _raised(before.error)
        return RefString(f"{before.result_id}#/value")

    async def _call(
        self, descriptor: ToolDescriptor, args: Mapping[str, JsonValue], op_id: str, model: str | None
    ) -> Envelope:
        """One `ctx.tool` call: validate and build (refusals here send nothing), ledger a write, send once."""
        if descriptor.effect == "read":
            return await self._read_call(descriptor, args, op_id, model)
        section = self._config.servers[self._server]
        self._health.check(section.host_key)  # a wedged host gets nothing until the engine has reconciled
        role = next(name for name, item in section.roles.items() if descriptor.timeout_class in item.classes)
        started, began = self._clock.now(), self._clock.now_ms()
        validated = validate_call(
            self._models[descriptor.args_model], args, source=self._store, current_revision=self._binder.revision
        )
        binding = await self._binder.binding(section.host_key, model, descriptor)
        sent = self._builders[descriptor.name](validated.model, descriptor, binding)
        if self._record_pre_image:
            binding = binding.model_copy(update={"pre_image_ref": await self._pre_image(descriptor.name, args)})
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
        host_args: dict[str, JsonValue] = {**sent, "op_id": op_id}
        if descriptor.confirm == "approved":
            host_args["confirm"] = True
        try:
            result = await self._caller.call(self._server, role, descriptor.name, host_args, CallEffect.WRITE)
        except ToolFailed as error:  # the session lost the host and increased its epoch itself
            raise self._lost(error.detail, section.host_key, op_id, bump_epoch=False) from error
        dumped = result.model_dump(by_alias=True, mode="json")
        if (failure := parse_safe_error_reply(dumped)) is not None:
            raise self._lost(self._map(failure, descriptor, op_id), section.host_key, op_id, bump_epoch=True)
        reply = parse_reply(dumped)
        payload: dict[str, JsonValue] = {"value": reply}
        summary: dict[str, JsonValue] = {}
        if descriptor.name == _ASSIGN and isinstance(validated.model, AssignJointLoadsArgs):
            before_value: JsonValue = {}
            if binding.pre_image_ref is not None:
                from eng_contract.refs import RefRule, resolve_ref

                before_value = resolve_ref(binding.pre_image_ref, RefRule(), self._store, _untracked).value
            before: dict[tuple[str, str], tuple[float | None, float | None]] = {}
            if isinstance(before_value, dict):
                for joint, patterns in before_value.items():
                    if isinstance(patterns, dict):
                        for pattern, dims in patterns.items():
                            if isinstance(dims, list) and len(dims) == 2:
                                before[(joint, pattern)] = (_dim(dims[0]), _dim(dims[1]))
            status = await self._read(_STATUS, {}, CallEffect.READ)
            status_data = status.get("data")
            locked = isinstance(status_data, dict) and status_data.get("locked") is True
            checked = await SafeLoadChecker(call=cast(HostCall, self._read_dump), ids=self._ids).check(
                JointLoads(loads=list(validated.model.loads)),
                before=before,
                tolerance_ratio=self._tolerance() if self._tolerance is not None else None,
                locked=locked,
            )
            # `harness.run_output/1` is the `Value` kind (`value` only, extra forbidden), so the
            # read-back rides inside the stored value beside the reply's own sections.
            payload["value"] = {
                **reply,
                "readback": {
                    "summary": checked.summary.model_dump(mode="json"),
                    "issues": [issue.model_dump(mode="json") for issue in checked.issues],
                },
            }
            summary = checked.summary.model_dump(mode="json")
        return make_envelope(
            self._store, tool=f"{self._allowlist.adapter}/{descriptor.name}",
            kind=descriptor.result_kind or "harness.run_output/1", payload=payload,
            summary=summary, reply=reply, check=self._check, host=binding.host, inputs=validated.inputs,
            started_at=started, duration_ms=self._clock.now_ms() - began,
        )  # fmt: skip

    async def _read_call(self, descriptor: ToolDescriptor, args: _Obj, op_id: str, model: str | None) -> Envelope:
        """A result read: the builder's selection check refuses before any send; pages join complete only."""
        del op_id  # a read carries no ledger op and no `op_id` (the server reads take none)
        section = self._config.servers[self._server]
        self._health.check(section.host_key)  # a wedged host gets nothing until the engine has reconciled
        started, began = self._clock.now(), self._clock.now_ms()
        validated = validate_call(
            self._models[descriptor.args_model], args, source=self._store, current_revision=self._binder.revision
        )
        binding = await self._binder.binding(section.host_key, model, descriptor)
        sent = self._builders[descriptor.name](validated.model, descriptor, binding)
        if descriptor.name == _STATUS:
            reply: dict[str, Any] = await self._read(descriptor.name, {}, CallEffect.READ)
        else:
            reply = await self._paged(descriptor.name, sent)
        payload = RESULT_READERS[descriptor.name](validated.model, reply)
        return make_envelope(
            self._store, tool=f"{self._allowlist.adapter}/{descriptor.name}",
            kind=descriptor.result_kind or "harness.run_output/1", payload=payload, summary={}, reply=reply,
            check=self._check, host=binding.host, inputs=validated.inputs, started_at=started,
            duration_ms=self._clock.now_ms() - began,
        )  # fmt: skip

    async def _paged(self, tool: str, sent: dict[str, JsonValue]) -> dict[str, Any]:
        """Every page of a result read joined (the first page's data section kept); `LIMIT_EXCEEDED` on a cut."""
        rows: list[dict[str, Any]] = []
        first: dict[str, Any] | None = None
        offset = 0
        while True:
            body = await self._read(tool, {**sent, "offset": offset, "limit": _PAGE_LIMIT}, CallEffect.READ)
            items, truncated = page_items(body, tool=tool)
            if first is None:
                first = {key: value for key, value in body["data"].items() if key != "items"}
            rows.extend(items)
            if not truncated:
                return {"data": {**(first or {}), "items": rows}}
            if not items:
                _results_bad(tool, "items", "the host truncated a page without rows")
            offset += len(items)

    def _map(self, failure: Any, descriptor: ToolDescriptor, op_id: str) -> ErrorDetail:
        """The contract error of a host failure reply, through `SafeErrorMapper`."""
        return self._mapper.map(failure, effect=CallEffect.WRITE, tool=descriptor.name, op_id=op_id)

    async def _read_dump(self, tool: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
        """A read on the `call` role as its dumped result (the composed read's `HostCall` shape)."""
        section = self._config.servers[self._server]
        role = next(name for name, item in section.roles.items() if "call" in item.classes)
        try:
            result = await self._caller.call(self._server, role, tool, arguments, effect)
        except ToolFailed as error:
            raise _raised(error.detail) from error
        dumped = result.model_dump(by_alias=True, mode="json")
        if tool != _RECONCILE_TOOL and (failure := parse_safe_error_reply(dumped)) is not None:
            raise _raised(self._mapper.map(failure, effect=effect, tool=tool, op_id=""))
        return dumped

    async def _read(self, tool: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
        """A read on the `call` role, as the parsed success body; host failures map through the mapper."""
        return parse_reply(await self._read_dump(tool, arguments, effect))

    async def _read_parts(self, descriptor: ToolDescriptor, args: _Obj, model: str | None) -> Envelope:
        """An adapter-local read: each part stored as its own result, the last answers (`_read_state_tool`)."""
        section = self._config.servers[self._server]
        self._health.check(section.host_key)  # a wedged host gets nothing until the engine has reconciled
        started, began = self._clock.now(), self._clock.now_ms()
        validated = validate_call(ModelArgs, args, source=self._store, current_revision=self._binder.revision)
        binding = await self._binder.binding(section.host_key, model, descriptor)
        *others, (_, kind, payload) = await READ_TOOLS[descriptor.name](self._read_dump, self._ids)

        def put(part_kind: str, part_payload: dict[str, JsonValue], summary: dict[str, JsonValue]) -> SuccessEnvelope:
            return make_envelope(
                self._store, tool=f"{self._allowlist.adapter}/{descriptor.name}", kind=part_kind, payload=part_payload,
                summary=summary, reply={}, check=self._check, host=binding.host, inputs=validated.inputs,
                started_at=started, duration_ms=self._clock.now_ms() - began,
            )  # fmt: skip

        refs: dict[str, JsonValue] = {key: put(part, body, {}).result_id for key, part, body in others}
        return put(kind, payload, refs)

    async def reconcile(self, tool: str, args: Mapping[str, JsonValue], op_id: str) -> Reconciliation:
        """Decide whether the call `op_id` of `tool` took effect: the server first, then the T7 rules.

        The journaled `op_id` goes to `safe_reconcile_operation` unchanged; the pre-image is the
        durable ledger snapshot, never a fresh post-write read.

        Raises:
            ContractError: `INVALID_ARGUMENT` for a tool outside the served set or without a reconciler,
                the validation errors of `args`, and any host failure other than a timeout.
        """
        descriptor = self._find(tool)
        if not isinstance(self._reconciler, _SafeReconciler):
            raise ContractError(ErrorCode.INVALID_ARGUMENT, f"{tool} has no reconciler", field="tool")
        started, began = self._clock.now(), self._clock.now_ms()
        validated = validate_call(
            self._models[descriptor.args_model], args, source=self._store, current_revision=_untracked
        )
        lost = await self._lost_write(descriptor, validated.model, args, op_id)
        try:
            decision = await self._reconciler.decide(lost, self._read, op_id, cast(HostCall, self._read_dump))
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
