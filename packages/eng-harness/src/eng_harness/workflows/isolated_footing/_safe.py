"""The SAFE cross-check block `footing_safe_cross_check` (spec 0010 section 4.9; plan 0010 T11).

Purpose: steps 1 to 7 of spec 0017 section 4.4 through `ctx.tool` only — the composed
`safe_read_model_state` read, `harness.reactions_to_joint_loads` per engineer case list,
one change-set approval, batched `safe_assign_joint_loads` (at most 500 rows per call, in
(joint, pattern) order) and `safe_define_load_combinations` for combinations SAFE lacks,
`safe_save_model`, `safe_run_analysis`, `safe_get_analysis_status`, soil pressures and base
reactions, then `harness.safe_equilibrium`. The whole merged load payload is validated
against the composed state before the first write: duplicate (joint, pattern) keys, joints
or patterns the SAFE model does not hold, and all-zero rows (which clear the assignment,
warning `ZERO_LOAD_CLEARED`). No SAFE result changes a footing verdict: a stage failure
stops the stage, is returned as the block status and reason, and the design stands.
Units: canonical throughout (the tool port converts at the boundary). Errors: a failed
tool step stops the stage with its contract code as the reason, except a soil-pressure
`LIMIT_EXCEEDED`, which is reported and the stage continues (spec 0010 AC26).
"""

from collections.abc import Sequence
from typing import Any, cast

from eng_contract.errors import ErrorCode
from eng_contract.refs import Ref
from pydantic import BaseModel, ConfigDict

from eng_harness.block import block
from eng_harness.ctx import Preview, PreviewItem
from eng_harness.errors import ToolFailed

_FIELDS = ("FX_kN", "FY_kN", "FZ_kN", "MX_kNm", "MY_kNm", "MZ_kNm")
_ITEM = "safe_stage"
_OK = "OK"
_NEEDS = "NEEDS_ENGINEER"
type _Row = dict[str, Any]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class FootingSafeInput(_Frozen):
    """The SAFE model name and the stored ETABS subjects, reactions, load set and case lists."""

    model: str
    subjects: Ref
    reactions: Ref
    etabs_load_set: Ref
    service_cases: Ref
    factored_cases: Ref


class FootingSafeOutput(_Frozen):
    """The equilibrium result and the raw soil pressures, or the reason the stage stopped."""

    equilibrium: Ref | None
    soil_pressures: Ref | None
    status: str
    reason: str | None
    warnings: list[str]


def _stopped(reason: str, warnings: Sequence[str] = ()) -> FootingSafeOutput:
    return FootingSafeOutput(
        equilibrium=None, soil_pressures=None, status=_NEEDS, reason=reason, warnings=list(warnings)
    )


def _summary_ref(value: object) -> Ref:
    """A summary reference as a `Ref`."""
    return Ref.model_validate({"$ref": value})


async def _payload(ctx: Any, ref: Ref, pointer: str = "") -> Any:
    """The decoded payload of a stored result."""
    return (await ctx.read(ref, pointer)).data


def _cases(ref: Ref, field: str) -> Ref:
    """The case-list field of an engineer answer, by whole record or by field pointer."""
    return ref if "#" in ref.ref else Ref.model_validate({"$ref": f"{ref.ref}#/fields/{field}/value"})


async def _list(ctx: Any, ref: Ref, field: str) -> list[str]:
    """The engineer case names of one list field, by whole record or by field pointer."""
    target = ref if "#" in ref.ref else Ref.model_validate({"$ref": f"{ref.ref}#/fields/{field}/value"})
    return cast("list[str]", (await ctx.read(target)).data)


def _code(exc: ToolFailed) -> str:
    """The stage-stop reason of a failed tool step: its contract code."""
    return str(exc.detail.code)


def _validate(rows: Sequence[_Row], joints: set[str], patterns: set[str]) -> tuple[str | None, list[str]]:
    """Every merged row before the first write: duplicate, unknown joint or pattern, zero clears."""
    seen: set[tuple[str, str]] = set()
    warnings: list[str] = []
    for row in rows:
        key = (str(row["joint"]), str(row["pattern"]))
        if key in seen:
            return "DUPLICATE_LOAD", warnings
        seen.add(key)
        if key[0] not in joints:
            return "JOINT_NOT_FOUND", warnings
        if key[1] not in patterns:
            return "PATTERN_NOT_FOUND", warnings
        if not any(row[name] for name in _FIELDS):
            warnings.append(f"ZERO_LOAD_CLEARED {key[0]}/{key[1]}")
    return None, warnings


def _merged(payloads: Sequence[_Row]) -> tuple[list[_Row], list[_Row], str | None]:
    """Loads deduplicated by (joint, pattern) and sorted, combinations by name, or the conflict."""
    loads: dict[tuple[str, str], _Row] = {}
    combos: dict[str, _Row] = {}
    for payload in payloads:
        for row in payload["loads"]:
            key = (str(row["joint"]), str(row["pattern"]))
            if key in loads and loads[key] != row:
                return [], [], "DUPLICATE_LOAD"
            loads[key] = row
        for combo in payload["combinations_to_add"]:
            if str(combo["name"]) in combos and combos[str(combo["name"])] != combo:
                return [], [], "COMBO_CONFLICT"
            combos[str(combo["name"])] = combo
    return [loads[key] for key in sorted(loads)], [combos[name] for name in sorted(combos)], None


async def _batches(ctx: Any, model: str, tool: str, field: str, rows: Sequence[Any], approval: Any) -> None:
    """Send `rows` in (joint, pattern) order, one `ctx.tool` call per batch of at most 500 rows."""
    batch: list[Any] = []
    for row in rows:
        batch.append(row)
        if len(batch) >= 500:
            await ctx.tool(tool, {"model": model, field: batch}, under=approval, item=_ITEM)
            batch = []
    if batch:
        await ctx.tool(tool, {"model": model, field: batch}, under=approval, item=_ITEM)


@block(name="footing_safe_cross_check", version=1)
async def footing_safe_cross_check(ctx: Any, inp: FootingSafeInput) -> FootingSafeOutput:
    """Write the ETABS column loads into the prepared SAFE model, analyse, and compare (4.9)."""
    try:
        state = await ctx.tool("safe_read_model_state", {"model": inp.model})
    except ToolFailed as failed:
        return _stopped(_code(failed))
    parts = {key: _summary_ref(value) for key, value in state.summary.items()}
    points = await _payload(ctx, parts["points"], "/points")
    load_set = await _payload(ctx, parts["loads"])
    service = await _list(ctx, inp.service_cases, "service_cases")
    factored = await _list(ctx, inp.factored_cases, "factored_cases")
    try:
        prepared = await ctx.calc(
            "harness.reactions_to_joint_loads",
            {
                "reactions": inp.reactions,
                "subjects": inp.subjects,
                "etabs_load_set": inp.etabs_load_set,
                "safe_points": parts["points"],
                "safe_load_set": parts["loads"],
                "cases": _cases(inp.service_cases, "service_cases"),
                "basis": ctx.basis.record_ref(),
            },
        )
        factored_prepared = await ctx.calc(
            "harness.reactions_to_joint_loads",
            {
                "reactions": inp.reactions,
                "subjects": inp.subjects,
                "etabs_load_set": inp.etabs_load_set,
                "safe_points": parts["points"],
                "safe_load_set": parts["loads"],
                "cases": _cases(inp.factored_cases, "factored_cases"),
                "basis": ctx.basis.record_ref(),
            },
        )
    except ToolFailed as failed:
        return _stopped(_code(failed))
    payloads = [await _payload(ctx, prepared.ref), await _payload(ctx, factored_prepared.ref)]
    for payload in payloads:
        if payload["status"] != _OK:
            return _stopped(str(payload["reason"]))
    rows, combos, conflict = _merged(cast("list[_Row]", payloads))
    if conflict is not None:
        return _stopped(conflict)
    joints = {str(point["name"]) for point in points}
    patterns = {str(pattern["name"]) for pattern in load_set["patterns"]}
    reason, warnings = _validate(rows, joints, patterns)
    if reason is not None:
        return _stopped(reason, warnings)
    approval = await ctx.approve(
        "SAFE cross-check: write column loads and combinations, save and analyse",
        Preview(
            items=(
                PreviewItem(
                    id=_ITEM,
                    label=f"Write {len(rows)} joint loads and {len(combos)} combinations to the SAFE model",
                    refs=(prepared.ref, factored_prepared.ref, parts["loads"]),
                ),
            ),
            diff_ref=None,
            models=(inp.model,),
        ),
    )
    if not approval.accepts(_ITEM):
        return _stopped("APPROVAL_REJECTED", warnings)
    try:
        await _batches(ctx, inp.model, "safe_assign_joint_loads", "loads", rows, approval)
        await _batches(ctx, inp.model, "safe_define_load_combinations", "combos", combos, approval)
        await ctx.tool("safe_save_model", {"model": inp.model}, under=approval, item=_ITEM)
        await ctx.tool("safe_run_analysis", {"model": inp.model}, under=approval, item=_ITEM)
        await ctx.tool("safe_get_analysis_status", {"model": inp.model})
    except ToolFailed as failed:
        return _stopped(_code(failed), warnings)
    soil_ref: Ref | None = None
    chosen = service if service else factored
    try:
        soil = await ctx.tool(
            "safe_get_soil_pressures", {"model": inp.model, "load_cases": [], "load_combinations": chosen}
        )
        soil_ref = soil.ref
    except ToolFailed as failed:
        if failed.detail.code is not ErrorCode.LIMIT_EXCEEDED:
            return _stopped(_code(failed), warnings)
        warnings.append("SOIL_PRESSURES_LIMIT_EXCEEDED")
    transferred = sorted({str(row["pattern"]) for row in rows})
    try:
        base = await ctx.tool(
            "safe_get_base_reactions", {"model": inp.model, "load_cases": transferred, "load_combinations": []}
        )
        again = await ctx.tool("safe_read_model_state", {"model": inp.model})
    except ToolFailed as failed:
        return _stopped(_code(failed), warnings)
    again_parts = {key: _summary_ref(value) for key, value in again.summary.items()}
    try:
        equilibrium = await ctx.calc(
            "harness.safe_equilibrium",
            {
                "loads": again_parts["joint_loads"],
                "base_reactions": base.ref,
                "safe_load_set": again_parts["loads"],
                "basis": ctx.basis.record_ref(),
            },
        )
    except ToolFailed as failed:
        return _stopped(_code(failed), warnings)
    return FootingSafeOutput(
        equilibrium=equilibrium.ref, soil_pressures=soil_ref, status=_OK, reason=None, warnings=warnings
    )
