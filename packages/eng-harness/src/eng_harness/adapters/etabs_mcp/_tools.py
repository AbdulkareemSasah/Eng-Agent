"""The ETABS `ToolPort` over the edit, analysis, result and design tools (plan 0016 T5 and T6).

Every write runs `dry_run` first with the journaled `op_id` and then applies with the same `op_id`
(spec 0016 §4.6); no call carries a `target` (the server binds its instance at startup). The dry-run
envelope is stored and referenced from the apply result's summary. A dry_run failure sends nothing
and ledgers nothing; a timed-out apply wedges the host until `reconcile` stores the server's report
(see `_reconcile`). Reconciliation of a write the server never journaled is `not_applied`.
`supports_reconcile` is true for every write. Analysis runs through the same dry_run-first write path
with `confirm_save` and the synchronous `wait` fixed true (spec 0016 §4.7, 0002 C1 carried over); reads
send one call with no `target`, no ledger and no `op_id`, and the three tabled results readers map to
their neutral kinds with canonical units while every other read stores the host reply raw. The steel and
concrete host design rows store raw and unchanged as `harness.csi_design_results/1`, never a verdict
(shear-wall and slab design results stay raw); the concrete design-combination list stays the
EG-1 gap until the live check settles it. Units: canonical in, the server's own boundary units out
(the two match, so values pass through unchanged). Errors: `INVALID_ARGUMENT` for a tool outside the
served set; `NOT_SUPPORTED_BY_VERSION` is never retried or re-expressed. The adapter-local composed reads of
`_read_state_tool` are served beside the port (the CSI `_local` pattern in `adapters/csi/_tools.py`).
The two session operations are served beside the port too (spec 0016 §4.11, the CSI `SESSION_TOOLS`
pattern): the port-served `etabs_save_model` delegates to the T3 HostPort save and the port-served
revision open (`etabs_open_model` with a `revision`) delegates to the HostPort restore of the step 7
snapshot, so the T11 mapped names keep going through `ctx.tool` unchanged. Snapshots live in the
port for the run; a revision no save of this run made is `NOT_FOUND`.
"""

import math
from collections.abc import Awaitable, Callable, Collection, Mapping
from pathlib import Path
from typing import Any, Literal, NoReturn, Protocol, cast

from eng_contract.canonical import payload_sha256
from eng_contract.envelope import Envelope, SuccessEnvelope, make_failure
from eng_contract.errors import ContractError, ErrorCode, ErrorDetail
from eng_contract.ids import Clock, IdSource, Timestamp
from eng_contract.kinds.forces import JointReactions, MemberEnd, StoryDrifts
from eng_contract.params import ParamModel
from eng_contract.refs import Ref
from eng_contract.store import ResultStore
from eng_contract.units import convert
from pydantic import Field, JsonValue

from eng_harness.adapters._allowlist import Allowlist
from eng_harness.adapters._args import validate_call
from eng_harness.adapters._descriptors import ToolDescriptor
from eng_harness.adapters._envelope import make_envelope, parse_reply
from eng_harness.adapters._errors import ErrorReply, HostHealth
from eng_harness.adapters._ledger import LedgerEntry, WriteLedger
from eng_harness.adapters._toolport import (
    AdapterToolPort,
    Binding,
    Builder,
    Decision,
    HostCaller,
    ModelBinder,
    Reader,
)
from eng_harness.adapters.etabs_mcp import etabs_mcp_allowlist
from eng_harness.adapters.etabs_mcp._edits import EDIT_BUILDERS, EDIT_MODELS, LabelRef
from eng_harness.adapters.etabs_mcp._errors import EtabsErrorMapper, parse_etabs_error_reply
from eng_harness.adapters.etabs_mcp._read_state_tool import READ_TOOLS, ModelArgs
from eng_harness.adapters.etabs_mcp._reconcile import EtabsReconciler
from eng_harness.adapters.etabs_mcp._replies import data_of
from eng_harness.errors import NotImplementedGap, ToolFailed
from eng_harness.kinds.csi import CsiRows
from eng_harness.ports import HostInstance, Reconciliation, SavedModel, ServerCheck
from eng_harness.servers import CallEffect, ServersConfig

__all__ = [
    "ANALYSIS_BUILDERS",
    "ANALYSIS_MODELS",
    "EDIT_TOOLS",
    "READ_BUILDERS",
    "RESULT_READERS",
    "RESULT_TOOLS",
    "SESSION_TOOLS",
    "EtabsToolPort",
    "ResultReader",
    "tool_allowlist",
]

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


class ResultReader(Protocol):
    """A neutral reader: the reply, the binding, and the validated call for the case/combo split."""

    def __call__(
        self, reply: _Obj, binding: Binding, args: ParamModel | None = ...
    ) -> tuple[dict[str, JsonValue], dict[str, JsonValue]]: ...


RESULT_TOOLS = frozenset({  # the §4.7 analysis, result, design and table tools; T6 readers (T5 owns the edits)
    "etabs_run_analysis", "etabs_set_run_cases", "etabs_get_analysis_status",
    "etabs_delete_analysis_results", "etabs_get_joint_reactions", "etabs_get_frame_forces",
    "etabs_get_story_drifts", "etabs_get_base_reactions", "etabs_get_joint_displacements",
    "etabs_get_modal_results", "etabs_get_frame_joint_forces", "etabs_get_area_forces",
    "etabs_get_link_forces", "etabs_get_pier_forces", "etabs_get_spandrel_forces",
    "etabs_get_story_forces", "etabs_run_design", "etabs_get_design_results",
    "etabs_get_shear_wall_design_results", "etabs_get_slab_design_results",
    "etabs_list_design_combinations", "etabs_list_tables", "etabs_get_table_fields", "etabs_read_table",
})  # fmt: skip


class _PagedArgs(ParamModel):
    """A read with the server's paging: from zero, at most the documented maximum (spec §4.5 Q2)."""

    model: str
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=200, ge=1, le=5000)


class _CasedArgs(_PagedArgs):
    """A results read over load cases, combinations, or both (the server refuses neither selected)."""

    cases: list[str] = Field(default_factory=list)
    combos: list[str] = Field(default_factory=list)


class RunAnalysisArgs(ParamModel):
    """`etabs_run_analysis`: the whole model, or one subset of cases; the port fixes `wait` true (C1)."""

    model: str
    cases: list[str] = Field(default_factory=list)


class SetRunCasesArgs(ParamModel):
    """`etabs_set_run_cases`: the run flags of cases, all cases, or nothing (the server refuses the last)."""

    model: str
    cases: list[str] = Field(default_factory=list)
    run: bool = True
    all_cases: bool = False


class DeleteAnalysisResultsArgs(ParamModel):
    """`etabs_delete_analysis_results`: one case or everything; the port confirms (unlock deletes)."""

    model: str
    case: str = ""
    all_cases: bool = True


_DesignKind = Literal[
    "steel", "concrete", "shear_wall", "composite_beam", "composite_column", "slab"
]  # the server's design kinds


class RunDesignArgs(ParamModel):
    """`etabs_run_design`: one design kind on current results; the port fixes `wait` true (C1)."""

    model: str
    kind: _DesignKind


class GetAnalysisStatusArgs(ParamModel):
    """`etabs_get_analysis_status`: the run status per load case (polled only after a timeout)."""

    model: str


class GetJointReactionsArgs(_CasedArgs):
    """`etabs_get_joint_reactions`: one joint by name or label reference, else every reaction."""

    name: str | None = None
    joint_label: LabelRef | None = None


class GetFrameForcesArgs(_CasedArgs):
    """`etabs_get_frame_forces`: one frame by name or label reference, else every frame force."""

    name: str | None = None
    frame_label: LabelRef | None = None


class GetStoryDriftsArgs(_CasedArgs):
    """`etabs_get_story_drifts`: one story or direction, else every drift."""

    story: str | None = None
    direction: Literal["X", "Y"] | None = None


class GetBaseReactionsArgs(_CasedArgs):
    """`etabs_get_base_reactions`: global reactions with the centroid (no neutral kind: stored raw)."""


class GetJointDisplacementsArgs(_CasedArgs):
    """`etabs_get_joint_displacements`: one joint by name or label reference (no neutral kind: raw)."""

    name: str | None = None
    joint_label: LabelRef | None = None


class GetModalResultsArgs(_PagedArgs):
    """`etabs_get_modal_results`: periods and mass ratios of the modal cases (no neutral kind: raw)."""

    cases: list[str] = Field(default_factory=list)


class GetFrameJointForcesArgs(_CasedArgs):
    """`etabs_get_frame_joint_forces`: frame end forces at joints (no neutral kind: stored raw)."""

    name: str | None = None
    frame_label: LabelRef | None = None
    joint: str | None = None


class GetAreaForcesArgs(_CasedArgs):
    """`etabs_get_area_forces`: shell resultants or joint forces (no neutral kind: stored raw)."""

    name: str | None = None
    area_label: LabelRef | None = None
    mode: Literal["shell", "joint"] = "shell"


class GetLinkForcesArgs(_CasedArgs):
    """`etabs_get_link_forces`: one link by name, else every link force (no neutral kind: raw)."""

    name: str | None = None


class GetPierForcesArgs(_CasedArgs):
    """`etabs_get_pier_forces`: one pier or story, else every pier force (no neutral kind: raw)."""

    pier: str | None = None
    story: str | None = None


class GetSpandrelForcesArgs(_CasedArgs):
    """`etabs_get_spandrel_forces`: one spandrel or story, else every spandrel force (raw)."""

    spandrel: str | None = None
    story: str | None = None


class GetStoryForcesArgs(_CasedArgs):
    """`etabs_get_story_forces`: one story or location, else every story force (no neutral kind: raw)."""

    story: str | None = None
    location: str | None = None


class GetDesignResultsArgs(_PagedArgs):
    """`etabs_get_design_results`: the rows of a steel or concrete design already run (raw, never a verdict)."""

    kind: Literal["steel", "concrete"]
    frame: str | None = None
    section: str | None = None
    combo: str | None = None


class GetShearWallDesignResultsArgs(_PagedArgs):
    """`etabs_get_shear_wall_design_results`: one wall, pier or story, else every row (raw)."""

    name: str | None = None
    pier: str | None = None
    story: str | None = None


class GetSlabDesignResultsArgs(_PagedArgs):
    """`etabs_get_slab_design_results`: one strip or story, else every row (raw)."""

    name: str | None = None
    strip: str | None = None
    story: str | None = None


class ListDesignCombinationsArgs(ParamModel):
    """`etabs_list_design_combinations`: the strength combinations of one kind (concrete stays EG-1)."""

    model: str
    kind: Literal["steel", "concrete"]


class ListTablesArgs(_PagedArgs):
    """`etabs_list_tables`: the database tables with the documented filters (raw typed-read fallback)."""

    name_prefix: str | None = None
    importable_only: bool = False
    non_empty_only: bool = False


class GetTableFieldsArgs(ParamModel):
    """`etabs_get_table_fields`: the field metadata of one database table (raw)."""

    model: str
    table: str = Field(min_length=1)


class ReadTableArgs(_CasedArgs):
    """`etabs_read_table`: the rows of one database table with projection and filtering (raw).

    The server-side filters and `convert_to_si` are the real server's lane-9 additions (optional,
    off by default); they pass through unchanged when set.
    """

    table: str = Field(min_length=1)
    fields: list[str] | None = None
    group: str | None = None
    row_filter: dict[str, str] | None = None
    load_case: str | None = None
    load_combo: str | None = None
    story: str | None = None
    object_label: str | None = None
    convert_to_si: bool = False


ANALYSIS_MODELS: dict[str, type[ParamModel]] = {  # by the allowlist's `args_model`
    "RunAnalysisArgs": RunAnalysisArgs,
    "SetRunCasesArgs": SetRunCasesArgs,
    "DeleteAnalysisResultsArgs": DeleteAnalysisResultsArgs,
    "RunDesignArgs": RunDesignArgs,
    "GetAnalysisStatusArgs": GetAnalysisStatusArgs,
    "GetJointReactionsArgs": GetJointReactionsArgs,
    "GetFrameForcesArgs": GetFrameForcesArgs,
    "GetStoryDriftsArgs": GetStoryDriftsArgs,
    "GetBaseReactionsArgs": GetBaseReactionsArgs,
    "GetJointDisplacementsArgs": GetJointDisplacementsArgs,
    "GetModalResultsArgs": GetModalResultsArgs,
    "GetFrameJointForcesArgs": GetFrameJointForcesArgs,
    "GetAreaForcesArgs": GetAreaForcesArgs,
    "GetLinkForcesArgs": GetLinkForcesArgs,
    "GetPierForcesArgs": GetPierForcesArgs,
    "GetSpandrelForcesArgs": GetSpandrelForcesArgs,
    "GetStoryForcesArgs": GetStoryForcesArgs,
    "GetDesignResultsArgs": GetDesignResultsArgs,
    "GetShearWallDesignResultsArgs": GetShearWallDesignResultsArgs,
    "GetSlabDesignResultsArgs": GetSlabDesignResultsArgs,
    "ListDesignCombinationsArgs": ListDesignCombinationsArgs,
    "ListTablesArgs": ListTablesArgs,
    "GetTableFieldsArgs": GetTableFieldsArgs,
    "ReadTableArgs": ReadTableArgs,
    "ModelArgs": ModelArgs,
}


def _builder[M: ParamModel](cls: type[M], build: Callable[[M, Binding], dict[str, JsonValue]]) -> Builder:
    """A `Builder` from a canonical model: the wrong model is a `TypeError` naming both (T5 pattern)."""

    def run(model: ParamModel, descriptor: ToolDescriptor, binding: Binding) -> dict[str, JsonValue]:
        if not isinstance(model, cls):
            raise TypeError(f"{descriptor.name} builds from {cls.__name__}, not {type(model).__name__}")
        return build(model, binding)

    return run


def _run_analysis(model: RunAnalysisArgs, binding: Binding) -> dict[str, JsonValue]:
    """`etabs_run_analysis`: the engine's save came first, so the run confirms and waits synchronously."""
    del binding  # the port adds `op_id`; no target ever goes out
    return {"cases": list(model.cases) or None, "confirm_save": True, "wait": True}


def _set_run_cases(model: SetRunCasesArgs, binding: Binding) -> dict[str, JsonValue]:
    """`etabs_set_run_cases`: the run flags pass through; the server refuses an empty selection."""
    del binding
    return {"cases": list(model.cases), "run": model.run, "all_cases": model.all_cases}


def _delete_analysis_results(model: DeleteAnalysisResultsArgs, binding: Binding) -> dict[str, JsonValue]:
    """`etabs_delete_analysis_results`: one case or everything; the port confirms the deletion."""
    del binding
    return {"case": model.case, "all_cases": model.all_cases}


def _run_design(model: RunDesignArgs, binding: Binding) -> dict[str, JsonValue]:
    """`etabs_run_design`: one design kind on current results, synchronously (0002 C1 carried over)."""
    del binding
    return {"kind": model.kind, "wait": True}


ANALYSIS_BUILDERS: dict[str, Builder] = {
    "etabs_run_analysis": _builder(RunAnalysisArgs, _run_analysis),
    "etabs_set_run_cases": _builder(SetRunCasesArgs, _set_run_cases),
    "etabs_delete_analysis_results": _builder(DeleteAnalysisResultsArgs, _delete_analysis_results),
    "etabs_run_design": _builder(RunDesignArgs, _run_design),
}


def _send_all(model: ParamModel, descriptor: ToolDescriptor, binding: Binding) -> dict[str, JsonValue]:
    """A read's canonical arguments as the host arguments: no `model`, no `target`, nothing added."""
    del descriptor, binding
    return {key: value for key, value in model.model_dump(mode="json").items() if key != "model" and value is not None}


def _design_combinations(model: ListDesignCombinationsArgs, binding: Binding) -> dict[str, JsonValue]:
    """`etabs_list_design_combinations`: steel passes through; concrete stays gap EG-1 (V-18, spec §11)."""
    del binding
    if model.kind == "concrete":
        raise NotImplementedGap(
            "concrete design combinations return -99 on ETABS 22 (V-18); combinations stay engineer input",
            evidence=("EG-1",),
        )
    return {"kind": model.kind}


def _read_table(model: ReadTableArgs, binding: Binding) -> dict[str, JsonValue]:
    """`etabs_read_table`: `convert_to_si` goes out only when asked.

    The real server's `ReadTableInput.convert_to_si` defaults to `False`
    (`tools/tables.py` at the pin), so sending `False` would only restate the
    server default; omit it unless the caller asked for the conversion.
    """
    del binding
    sent = {key: value for key, value in model.model_dump(mode="json").items() if key != "model" and value is not None}
    if sent.get("convert_to_si") is not True:
        sent.pop("convert_to_si", None)
    return sent


READ_BUILDERS: dict[str, Builder] = {
    "etabs_list_design_combinations": _builder(ListDesignCombinationsArgs, _design_combinations),
    "etabs_read_table": _builder(ReadTableArgs, _read_table),
}  # every other read sends its canonical arguments unchanged (`_send_all`)


def _unexpected(tool: str, field: str, received: object) -> NoReturn:
    """Raise `HOST_ERROR` (`UNEXPECTED_REPLY`) for a missing or unusable reply value, never a bare error."""
    raise ContractError(
        ErrorCode.HOST_ERROR,
        f"{tool}: the host reply field {field} is not usable",
        retryable=False,
        host_code="UNEXPECTED_REPLY",
        field=field,
        received=received,
    )


def _num(value: object, *, tool: str, field: str) -> float:
    """A host quantity as a finite float: bools and non-numbers are not quantities, never coerced."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        _unexpected(tool, field, value)
    if not math.isfinite(value):
        _unexpected(tool, field, value)
    return float(value)


def _req_str(row: Mapping[str, Any], key: str, *, tool: str) -> str:
    """A required non-empty host string; `UNEXPECTED_REPLY` when missing, empty or not a string."""
    value = row.get(key)
    if not isinstance(value, str) or not value:
        _unexpected(tool, key, value)
    return value


def _case_ref(row: Mapping[str, Any], combos: Collection[str], *, tool: str) -> dict[str, Any]:
    """The neutral case of a result row: a combination when the request selected it, else a load case.

    A row with no step type is not stepped, so its step is `None` whatever numeric filler the host
    reports; otherwise the step is the host's number as reported.
    """
    load_case = _req_str(row, "load_case", tool=tool)
    step_type = row.get("step_type")
    step = row.get("step")
    step_value: str | None
    if not isinstance(step_type, str) or step_type == "" or step is None or step == "":
        step_value = None
    elif isinstance(step, bool) or not isinstance(step, int | float | str):
        _unexpected(tool, "step", step)
    else:
        step_value = str(step)
    return {
        "case": load_case,
        "case_type": "load_combination" if load_case in combos else "load_case",
        "step": step_value,
    }


def _joint_reactions(
    reply: _Obj, binding: Binding, args: ParamModel | None = None
) -> tuple[dict[str, JsonValue], dict[str, JsonValue]]:
    """`etabs_get_joint_reactions` to `forces.joint_reactions/1`: global axes, kilonewtons and kilonewton-metres."""
    del binding
    combos = list(args.combos) if isinstance(args, _CasedArgs) else []
    try:
        items = [dict(row) for row in dict(data_of(reply))["items"]]
        rows = [
            {
                "joint": _req_str(row, "joint", tool="etabs_get_joint_reactions"),
                "case": _case_ref(row, combos, tool="etabs_get_joint_reactions"),
                "FX_kN": convert(_num(row["f1_kN"], tool="etabs_get_joint_reactions", field="f1_kN"), "kN", "kN"),
                "FY_kN": convert(_num(row["f2_kN"], tool="etabs_get_joint_reactions", field="f2_kN"), "kN", "kN"),
                "FZ_kN": convert(_num(row["f3_kN"], tool="etabs_get_joint_reactions", field="f3_kN"), "kN", "kN"),
                "MX_kNm": convert(
                    _num(row["m1_kNm"], tool="etabs_get_joint_reactions", field="m1_kNm"), "kN.m", "kN.m"
                ),
                "MY_kNm": convert(
                    _num(row["m2_kNm"], tool="etabs_get_joint_reactions", field="m2_kNm"), "kN.m", "kN.m"
                ),
                "MZ_kNm": convert(
                    _num(row["m3_kNm"], tool="etabs_get_joint_reactions", field="m3_kNm"), "kN.m", "kN.m"
                ),
            }
            for row in items
        ]
        return JointReactions.model_validate({"axes": "global", "rows": rows}).model_dump(mode="json"), {}
    except (KeyError, TypeError, ValueError) as error:
        _unexpected("etabs_get_joint_reactions", "rows", repr(error))


def _member_forces(
    reply: _Obj, binding: Binding, args: ParamModel | None = None
) -> tuple[dict[str, JsonValue], dict[str, JsonValue]]:
    """`etabs_get_frame_forces` to `forces.member_end/1`: host-local signs, stations in millimetres."""
    del binding
    combos = list(args.combos) if isinstance(args, _CasedArgs) else []
    try:
        items = [dict(row) for row in dict(data_of(reply))["items"]]
        rows = [
            {
                "member": _req_str(row, "frame", tool="etabs_get_frame_forces"),
                "case": _case_ref(row, combos, tool="etabs_get_frame_forces"),
                "end": None,
                "station_mm": convert(
                    _num(row["station_mm"], tool="etabs_get_frame_forces", field="station_mm"), "mm", "mm"
                ),
                "P_kN": convert(_num(row["p_kN"], tool="etabs_get_frame_forces", field="p_kN"), "kN", "kN"),
                "V2_kN": convert(_num(row["v2_kN"], tool="etabs_get_frame_forces", field="v2_kN"), "kN", "kN"),
                "V3_kN": convert(_num(row["v3_kN"], tool="etabs_get_frame_forces", field="v3_kN"), "kN", "kN"),
                "T_kNm": convert(_num(row["t_kNm"], tool="etabs_get_frame_forces", field="t_kNm"), "kN.m", "kN.m"),
                "M2_kNm": convert(_num(row["m2_kNm"], tool="etabs_get_frame_forces", field="m2_kNm"), "kN.m", "kN.m"),
                "M3_kNm": convert(_num(row["m3_kNm"], tool="etabs_get_frame_forces", field="m3_kNm"), "kN.m", "kN.m"),
            }
            for row in items
        ]
        return MemberEnd.model_validate({"sign_convention": "host_local/1", "rows": rows}).model_dump(mode="json"), {}
    except (KeyError, TypeError, ValueError) as error:
        _unexpected("etabs_get_frame_forces", "rows", repr(error))


def _story_drifts(
    reply: _Obj, binding: Binding, args: ParamModel | None = None
) -> tuple[dict[str, JsonValue], dict[str, JsonValue]]:
    """`etabs_get_story_drifts` to `forces.story_drifts/1`: ratios dimensionless, points in millimetres."""
    del binding
    combos = list(args.combos) if isinstance(args, _CasedArgs) else []
    try:
        items = [dict(row) for row in dict(data_of(reply))["items"]]
        rows = [
            {
                "story": _req_str(row, "story", tool="etabs_get_story_drifts"),
                "case": _case_ref(row, combos, tool="etabs_get_story_drifts"),
                "direction": _req_str(row, "direction", tool="etabs_get_story_drifts"),
                "drift_ratio": convert(
                    _num(row["drift_ratio"], tool="etabs_get_story_drifts", field="drift_ratio"), "1", "1"
                ),
                "point": row.get("label") or None,
                "x_mm": convert(_num(row["x_mm"], tool="etabs_get_story_drifts", field="x_mm"), "mm", "mm"),
                "y_mm": convert(_num(row["y_mm"], tool="etabs_get_story_drifts", field="y_mm"), "mm", "mm"),
                "z_mm": convert(_num(row["z_mm"], tool="etabs_get_story_drifts", field="z_mm"), "mm", "mm"),
            }
            for row in items
        ]
        return StoryDrifts.model_validate({"rows": rows}).model_dump(mode="json"), {}
    except (KeyError, TypeError, ValueError) as error:
        _unexpected("etabs_get_story_drifts", "rows", repr(error))


def _design_results(
    reply: _Obj, binding: Binding, args: ParamModel | None = None
) -> tuple[dict[str, JsonValue], dict[str, JsonValue]]:
    """`etabs_get_design_results` to `harness.csi_design_results/1`: the host's rows raw, never a verdict."""
    del binding, args
    try:
        items = [dict(row) for row in dict(data_of(reply))["items"]]
        return CsiRows.model_validate({"rows": items}).model_dump(mode="json"), {}
    except (KeyError, TypeError, ValueError) as error:
        _unexpected("etabs_get_design_results", "rows", repr(error))


RESULT_READERS: dict[str, ResultReader] = {
    "etabs_get_joint_reactions": _joint_reactions,
    "etabs_get_frame_forces": _member_forces,
    "etabs_get_story_drifts": _story_drifts,
    "etabs_get_design_results": _design_results,
}  # the tabled neutral kinds and the raw host design rows; every other read stores the host reply raw


def _local(name: str, args_model: str) -> ToolDescriptor:
    return ToolDescriptor(
        name=name, kind="read", timeout_class="call", effect="read",
        action="plain", args_model=args_model, units="none", confirm="never",
        products=("ETABS",),
    )  # fmt: skip


LOCAL_TOOLS = (  # adapter-local (spec 0016 §4.10): not in the server's tool list, so not in the allowlist file
    _local("etabs_read_model_state", "ModelArgs"),
    _local("etabs_read_analysis_messages", "ModelArgs"),
)

SESSION_TOOLS = frozenset({"etabs_save_model", "etabs_open_model"})  # allowlisted; the cycle's save and restore


class SaveModelArgs(ParamModel):
    """Port-served `etabs_save_model`: the open file in place, and with `as_new_revision` a snapshot
    of it under the recorded revision (the CSI `SaveModelArgs` pattern, spec 0016 §4.11)."""

    model: str
    as_new_revision: bool = False


class OpenModelArgs(ParamModel):
    """Port-served `etabs_open_model` as the cycle's revision open: `revision` is the base name of a
    snapshot of this run (the CSI `OpenRevisionArgs` pattern, spec 0016 §4.11)."""

    model: str
    revision: str


SESSION_MODELS: dict[str, type[ParamModel]] = {  # by the allowlist's `args_model`
    "SaveModelArgs": SaveModelArgs,
    "OpenModelArgs": OpenModelArgs,
}


def tool_allowlist() -> Allowlist:
    """The packaged etabs-mcp allowlist reduced to the edit, analysis, result and design tools, the
    session operations of `SESSION_TOOLS`, plus the adapter-local composed reads."""
    full = etabs_mcp_allowlist()
    kept = EDIT_TOOLS | RESULT_TOOLS | SESSION_TOOLS | {tool.name for tool in LOCAL_TOOLS}
    return full.model_copy(update={"tools": (*(tool for tool in full.tools if tool.name in kept), *LOCAL_TOOLS)})


def _served(allowlist: Allowlist, config: ServersConfig, server: str) -> Allowlist:
    """The allowlist entries a role of `server` serves (a partial config serves a subset)."""
    roles = config.servers[server].roles
    return allowlist.model_copy(
        update={
            "tools": tuple(
                tool for tool in allowlist.tools if any(tool.timeout_class in role.classes for role in roles.values())
            )
        }
    )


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
        errors: EtabsErrorMapper, reconciler: EtabsReconciler | None = None,
        saver: Callable[[str], Awaitable[SavedModel]] | None = None,
        restorer: Callable[[str, SavedModel], Awaitable[HostInstance]] | None = None,
        **wiring: Any,
    ) -> None:  # fmt: skip
        self._mapper = errors
        self._saver, self._restorer = saver, restorer
        self._snapshots: dict[str, SavedModel] = {}
        # The readers take the validated call as a third argument (defaulted, so the base
        # two-argument protocol still applies); the cast bridges the invariant dict value type.
        readers = cast("dict[str, Reader]", RESULT_READERS)
        super().__init__(
            allowlist=_served(tool_allowlist(), config, server), config=config, server=server, caller=caller,
            binder=binder,
            store=store, ledger=ledger, clock=clock, ids=ids, check=check,
            arg_models={**EDIT_MODELS, **ANALYSIS_MODELS, **SESSION_MODELS},
            builders={**EDIT_BUILDERS, **ANALYSIS_BUILDERS}, readers=readers,
            health=HostHealth(), errors=errors, reconciler=reconciler,
            **wiring,
        )  # fmt: skip

    def supports_reconcile(self, tool: str) -> bool:
        """As `AdapterToolPort.supports_reconcile`; false for saves and restores (the engineer decides)."""
        return tool not in SESSION_TOOLS and super().supports_reconcile(tool)

    async def call(self, tool: str, args: _Obj, *, op_id: str, model: str | None) -> Envelope:
        """As `AdapterToolPort.call`; `NOT_SUPPORTED_BY_VERSION` is surfaced, never retried.

        Raises:
            ContractError: `INVALID_ARGUMENT` for a tool outside the served set.
        """
        try:
            descriptor = self._find(tool)
            if tool == "etabs_save_model":
                return await self._save_model(descriptor, args, op_id, model)
            if tool == "etabs_open_model":
                return await self._open_revision(descriptor, args, op_id, model)
            if tool in READ_TOOLS:
                return await self._read_parts(descriptor, args, model)
            return await self._call(descriptor, args, op_id, model)
        except (ContractError, ToolFailed) as error:
            return make_failure(error.detail)

    @staticmethod
    def _resolve_model_key(raw: object, model: str | None) -> str:
        arg_key = raw if isinstance(raw, str) else None
        if arg_key is not None and model is not None and arg_key != model:
            raise ContractError(
                ErrorCode.INVALID_ARGUMENT,
                f"model {model!r} does not match args model {arg_key!r}",
                field="model",
            )
        resolved = arg_key if arg_key is not None else model
        if resolved is None:
            raise ContractError(ErrorCode.INVALID_ARGUMENT, "missing model key", field="model")
        return resolved

    def _wired_saver(self) -> Callable[[str], Awaitable[SavedModel]]:
        """The HostPort save this run delegates the port-served save to; `INTERNAL` when unwired."""
        if self._saver is None:
            raise ContractError(
                ErrorCode.INTERNAL, "etabs_save_model has no host wiring", incident_id=self._ids.new_ulid()
            )
        return self._saver

    def _wired_restorer(self) -> Callable[[str, SavedModel], Awaitable[HostInstance]]:
        """The HostPort restore this run delegates the port-served revision open to."""
        if self._restorer is None:
            raise ContractError(
                ErrorCode.INTERNAL, "etabs_open_model has no host wiring", incident_id=self._ids.new_ulid()
            )
        return self._restorer

    async def _save_model(self, descriptor: ToolDescriptor, args: _Obj, op_id: str, model: str | None) -> Envelope:
        """Port-served `etabs_save_model`: the HostPort save, and with `as_new_revision` a snapshot
        of it under the recorded revision (the CSI `_new_revision` pattern, spec 0016 §4.11)."""
        del op_id  # the session operation carries no ledger op: the HostPort save mints its own op_id
        saver = self._wired_saver()
        validated = validate_call(SaveModelArgs, args, source=self._store, current_revision=self._binder.revision)
        key = self._resolve_model_key(validated.model.model, model)
        started, began = self._clock.now(), self._clock.now_ms()
        saved = await saver(key)
        # Bound after the save: the envelope's provenance reports the saved revision, which is
        # what the engine journals and the resume host-state check compares against (spec 4.5.4).
        binding = await self._binder.binding(self._config.servers[self._server].host_key, key, descriptor)
        summary: dict[str, JsonValue] = {}
        if validated.model.as_new_revision:
            name = f"{Path(saved.file_name).stem}.rev{len(self._snapshots) + 1:03d}"
            self._snapshots[name] = saved
            summary = {"saved_file": {"name": name, "sha256": saved.file_sha256}}
        return make_envelope(
            self._store, tool=f"{self._allowlist.adapter}/{descriptor.name}",
            kind="harness.run_output/1", payload={"value": {"model": key, "file": saved.file_name}},
            summary=summary, reply={}, check=self._check, host=binding.host, inputs=validated.inputs,
            started_at=started, duration_ms=self._clock.now_ms() - began,
        )  # fmt: skip

    async def _open_revision(self, descriptor: ToolDescriptor, args: _Obj, op_id: str, model: str | None) -> Envelope:
        """Port-served revision open: the HostPort restore of the step 7 snapshot `revision`."""
        del op_id  # as for the save: the HostPort restore mints its own op_id
        restorer = self._wired_restorer()
        validated = validate_call(OpenModelArgs, args, source=self._store, current_revision=self._binder.revision)
        key = self._resolve_model_key(validated.model.model, model)
        try:
            saved = self._snapshots[validated.model.revision]
        except KeyError:
            raise ContractError(
                ErrorCode.NOT_FOUND,
                f"no snapshot {validated.model.revision!r} in this run",
                received=validated.model.revision,
            ) from None
        started, began = self._clock.now(), self._clock.now_ms()
        binding = await self._binder.binding(self._config.servers[self._server].host_key, key, descriptor)
        await restorer(key, saved)
        return make_envelope(
            self._store, tool=f"{self._allowlist.adapter}/{descriptor.name}",
            kind="harness.run_output/1", payload={"value": {"model": key, "file": saved.file_name}},
            summary={"saved_file": {"name": validated.model.revision, "sha256": saved.file_sha256}},
            reply={}, check=self._check, host=binding.host, inputs=validated.inputs,
            started_at=started, duration_ms=self._clock.now_ms() - began,
        )  # fmt: skip

    async def _call(self, descriptor: ToolDescriptor, args: _Obj, op_id: str, model: str | None) -> Envelope:
        if descriptor.effect == "read":
            return await self._read_call(descriptor, args, op_id, model)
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

    async def _read_call(self, descriptor: ToolDescriptor, args: _Obj, op_id: str, model: str | None) -> Envelope:
        """A read in one call: no `target`, no ledger, no `dry_run`; the tabled readers map to neutral kinds."""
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
        sent = READ_BUILDERS.get(descriptor.name, _send_all)(validated.model, descriptor, binding)
        result = await self._caller.call(self._server, role, descriptor.name, sent, CallEffect.READ)
        dumped = result.model_dump(by_alias=True, mode="json")
        if (failure := parse_etabs_error_reply(dumped)) is not None:
            raise self._lost(self._map(failure, descriptor, op_id), section.host_key, op_id, bump_epoch=True)
        reply = parse_reply(dumped)
        reader = RESULT_READERS.get(descriptor.name)
        payload: dict[str, JsonValue]
        summary: dict[str, JsonValue]
        if reader is None:
            payload, summary = {"value": reply}, {}
        else:
            payload, summary = reader(reply, binding, validated.model)
        return make_envelope(
            self._store, tool=f"{self._allowlist.adapter}/{descriptor.name}",
            kind=descriptor.result_kind or "harness.run_output/1", payload=payload, summary=summary,
            reply=reply, check=self._check, host=binding.host, inputs=validated.inputs,
            started_at=started, duration_ms=self._clock.now_ms() - began,
        )  # fmt: skip

    def _map(self, failure: ErrorReply, descriptor: ToolDescriptor, op_id: str) -> ErrorDetail:
        """The contract error of a host failure reply."""
        return self._mapper.map(failure, effect=CallEffect.WRITE, tool=descriptor.name, op_id=op_id)

    async def _read_dump(self, tool: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
        """A read on the role that serves the `call` class, as its dumped result.

        Etabs failures are mapped (the envelope nests the code under `error`, which the shared read
        cannot see); the composed reads parse the success body themselves through the T4 reader.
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
        return dumped

    async def _read(self, tool: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
        """A read on the role that serves the `call` class, with the etabs failure envelope unwrapped.

        The shared read parses the top-level code the Sasaah replies carry; the etabs-mcp failure
        envelope nests it under `error`, so without this override every host failure (for example the
        `NOT_FOUND` of a reconcile on an op_id the server never journaled) maps to `INTERNAL`.
        """
        return parse_reply(await self._read_dump(tool, arguments, effect))

    async def _read_parts(self, descriptor: ToolDescriptor, args: _Obj, model: str | None) -> Envelope:
        """An adapter-local read: each part stored as its own result, the last one answers (`_read_state_tool`)."""
        section = self._config.servers[self._server]
        self._health.check(section.host_key)  # a wedged host gets nothing until the engine has reconciled
        started, began = self._clock.now(), self._clock.now_ms()
        validated = validate_call(ModelArgs, args, source=self._store, current_revision=self._binder.revision)
        binding = await self._binder.binding(section.host_key, model, descriptor)
        *others, (_, kind, payload) = await READ_TOOLS[descriptor.name](self._read_dump)

        def put(kind: str, payload: dict[str, JsonValue], summary: dict[str, JsonValue]) -> SuccessEnvelope:
            return make_envelope(
                self._store, tool=f"{self._allowlist.adapter}/{descriptor.name}", kind=kind, payload=payload,
                summary=summary, reply={}, check=self._check, host=binding.host, inputs=validated.inputs,
                started_at=started, duration_ms=self._clock.now_ms() - began,
            )  # fmt: skip

        refs: dict[str, JsonValue] = {key: put(part, body, {}).result_id for key, part, body in others}
        return put(kind, payload, refs)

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
        if tool in SESSION_TOOLS:
            raise ContractError(ErrorCode.INVALID_ARGUMENT, f"{tool} has no reconciler", field="tool")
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
