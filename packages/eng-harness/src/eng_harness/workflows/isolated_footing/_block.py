"""The isolated footing design block (spec 0010 §§4.5 and 4.6).

The block routes stored references through the calcs and records each footing's last results.
Dimensions and verdicts come from those calcs. Step errors propagate to the engine.
"""

from collections.abc import Sequence
from typing import Any, cast

from eng_contract.quantity import Quantity
from eng_contract.refs import Ref
from pydantic import BaseModel, ConfigDict

from eng_harness.block import block
from eng_harness.ctx import DecisionRequest
from eng_harness.rules import footing as footing_rules
from eng_harness.workflows.isolated_footing._points import FIX_STRATEGY_POLICY, FootingAction, FootingFailureState

_CHECK_IDS = {
    "bearing": "aci318_14.13_3_1_1.bearing_pressure_service",
    "one_way_shear": "aci318_14.22_5_5_1.one_way_shear",
    "punching": "aci318_14.22_6_5_2.punching_shear",
    "flexure": "aci318_14.13_2_7_1.flexure_at_column_face",
    "min_steel": "aci318_14.8_6_1_1.min_flexural_reinforcement",
    "development": "aci318_14.25_4_2_3.development_length_bottom_bars",
}
CHECK_BASE_IDS = tuple(_CHECK_IDS.values())
_NEEDS = "NEEDS_ENGINEER"
_WIDTH = "WIDTH_TOO_SMALL"
_LIMIT = "LIMIT_REACHED"
_GRID = ("Lx_mm", "Ly_mm")
_LOADS = ("FX_kN", "FY_kN", "FZ_kN", "MX_kNm", "MY_kNm")
_STEEL = ("As_x_mm2", "As_y_mm2")
_DEPTHS = ("d_x_mm", "d_y_mm")
type _Row = dict[str, Any]
type _Source = tuple[Ref, list[str]]
type _Triple = tuple[Ref, Ref, Ref]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class DesignIsolatedFootingInput(_Frozen):
    """Stored subjects, reactions, case answers and the early engineer quantities (B-635)."""

    subjects: Ref
    reactions: Ref
    service_cases: Ref
    factored_cases: Ref
    check_ids: dict[str, str]
    engineer_plan: Ref
    engineer_depth: Ref
    engineer_spacing: Ref


class FootingDimensions(_Frozen):
    """The engineer supplies one square plan size, a depth and a spacing (Q17)."""

    L: Quantity
    h: Quantity
    s: Quantity


class FootingClosure(_Frozen):
    """A closed footing and the last stored records containing its row."""

    id: str
    status: str
    reason: str | None
    dims_ref: Ref
    design_ref: Ref | None
    status_ref: Ref | None


class FootingDecision(_Frozen):
    """The decision taken for a footing in one round, in journal order."""

    id: str
    choice: FootingAction
    decided_by: str


class DesignIsolatedFootingOutput(_Frozen):
    """Last design and status for the schedule, alongside closure and round evidence."""

    design: Ref | None
    status: Ref | None
    closures: list[FootingClosure]
    decisions: list[FootingDecision]
    verdict_sets: list[Ref]
    rounds: int


def _pointer(ref: Ref, path: str) -> Ref:
    return Ref.model_validate({"$ref": f"{ref.ref}#{path}"})


def _fields(ref: Ref, path: str, names: Sequence[str]) -> dict[str, Ref]:
    return {name: _pointer(ref, f"{path}/{name}") for name in names}


async def _rows(ctx: Any, ref: Ref, path: str = "/footings") -> list[_Row]:
    return cast("list[_Row]", (await ctx.read(ref, path)).data)


def _cases_ref(ref: Ref, field: str) -> Ref:
    return ref if "#" in ref.ref else _pointer(ref, f"/fields/{field}/value")


async def _copy(ctx: Any, kind: str, sources: Sequence[_Source], wanted: dict[str, Ref]) -> Ref | None:
    """Fold sources in storage order, keeping each selected row from its last applicable source."""
    active = ((ref, [key for key in ids if wanted.get(key) == ref]) for ref, ids in sources)
    participating = ((ref, ids) for ref, ids in active if ids)
    first = next(participating, None)
    if first is None:
        return None
    base, ids = first
    selected = list(ids)
    extras = list(participating)
    calc = f"harness.footing_rows_{kind}"
    if not extras:
        return cast(Ref, (await ctx.calc(calc, {"base": base, "extra": base, "ids": selected})).ref)
    for extra, ids in extras:
        selected.extend(ids)
        base = (await ctx.calc(calc, {"base": base, "extra": extra, "ids": selected})).ref
    return base


async def _checks(
    ctx: Any,
    inp: DesignIsolatedFootingInput,
    design: Ref,
    design_rows: Sequence[_Row],
    subjects: Sequence[_Row],
    reactions: Sequence[_Row],
    service: Sequence[str],
    factored: Sequence[str],
) -> dict[str, Ref]:
    """Build the six batches with record pointers and the check schemas' enum inputs."""
    basis = ctx.basis
    ratio = {"ratio_limit": basis.ref("limits.ratio_limit_ratio")}
    concrete = (await ctx.read(basis.ref("materials.concrete_class"))).data
    coating = (await ctx.read(basis.ref("materials.rebar_coating"))).data
    strength = {"fc_MPa": basis.ref("materials.concrete_fc_MPa")}
    steel = {"fy_MPa": basis.ref("materials.rebar_fy_MPa")}
    bearing = {
        name: basis.ref(path)
        for name, path in {
            "soil_depth_mm": "foundation.soil_depth_above_footing_mm",
            "gamma_s_kN_m3": "foundation.soil_unit_weight_kN_m3",
            "gamma_c_kN_m3": "materials.concrete_unit_weight_kN_m3",
            "surcharge_kPa": "foundation.surcharge_kPa",
            "q_allow_kPa": "foundation.allowable_bearing_pressure_kPa",
            "allowable_kind": "foundation.allowable_bearing_kind",
        }.items()
    }
    by_id = {row["id"]: (index, row["joint"]) for index, row in enumerate(subjects)}
    batches: dict[str, list[_Row]] = {name: [] for name in _CHECK_IDS}
    for index, row in enumerate(design_rows):
        key = row["id"]
        subject = {"kind": "footing", "id": key}
        subject_index, joint = by_id[key]
        column = _fields(inp.subjects, f"/subjects/{subject_index}", ("cx_mm", "cy_mm"))
        path = f"/footings/{index}"
        dims = _fields(design, path, _GRID)
        layout = _fields(design, path, (*_DEPTHS, *_STEEL, "d_mm", "h_mm", "reaction_height_mm"))
        for reaction_index, reaction in enumerate(reactions):
            if reaction["joint"] != joint:
                continue
            case = reaction["case"]["case"]
            loads = _fields(inp.reactions, f"/rows/{reaction_index}", _LOADS)
            common = loads | dims | ratio | {"reaction_height_mm": layout["reaction_height_mm"]}
            if case in service:
                args = common | bearing | {"h_mm": layout["h_mm"]}
                batches["bearing"].append({"subject": subject, "inputs": args})
            if case in factored:
                base = common | column | strength
                shear = base | {"concrete_class": concrete}
                one_way = shear | {name: layout[name] for name in _DEPTHS}
                punching = shear | {"d_mm": layout["d_mm"]}
                flexure = base | steel | {name: layout[name] for name in (*_DEPTHS, *_STEEL)}
                batches["one_way_shear"].append({"subject": subject, "inputs": one_way})
                batches["punching"].append({"subject": subject, "inputs": punching})
                batches["flexure"].append({"subject": subject, "inputs": flexure})
        minimum = dims | ratio | steel | {name: layout[name] for name in ("h_mm", *_STEEL)}
        development = dims | column | strength | steel | ratio | {"concrete_class": concrete, "coating": coating}
        development.update(_fields(design, path, ("s_x_mm", "s_y_mm", "end_cover_mm")))
        for axis in ("x", "y"):
            development[f"db_{axis}_mm"] = _pointer(design, f"{path}/db_mm")
            development[f"cover_{axis}_mm"] = _pointer(design, f"{path}/cover_mm")
        batches["min_steel"].append({"subject": subject, "inputs": minimum})
        batches["development"].append({"subject": subject, "inputs": development})
    return {
        family: (await ctx.calc(inp.check_ids[base], {"items": batches[family]})).ref
        for family, base in _CHECK_IDS.items()
    }


async def _reasons(ctx: Any, verdict_sets: dict[str, Ref]) -> dict[str, str]:
    """Read the terminal precondition or gap note of each NEEDS_ENGINEER verdict."""
    reasons: dict[str, str] = {}
    for family, ref in verdict_sets.items():
        record = cast(_Row, (await ctx.read(ref)).data)
        for verdict in record["verdicts"]:
            trace = verdict["trace_ref"]
            if verdict["status"] != _NEEDS or trace is None:
                continue
            key = verdict["subject"]["id"]
            evidence = cast(_Row, (await ctx.read(ref, trace.removeprefix("#"))).data)
            # The runner records input notes first and appends `CODE (clause): reason` when the check stops.
            message = next(reversed(evidence["messages"]), "")
            code, opening, detail = message.partition(" (")
            if not opening or "): " not in detail or ": " in code:
                continue
            if family == "bearing" and code == "FULL_CONTACT":
                reasons[key] = "G-1"
            else:
                reasons.setdefault(key, code)
    return reasons


def _request(row: _Row) -> DecisionRequest:
    state = dict(row["state"])
    state["hand_sized"] = state.pop("engineer_sized")
    return DecisionRequest(
        "footing_fix_strategy",
        FootingAction,
        FootingFailureState.model_validate(state),
        footing_rules.FOOTING_RULES,
        FIX_STRATEGY_POLICY,
    )


async def _resize(ctx: Any, layout_dims: Ref, actions: dict[str, str], engineer: _Triple) -> tuple[Ref, list[_Row]]:
    dims = await ctx.calc(
        "harness.footing_rows_dims",
        {
            "base": layout_dims,
            "extra": layout_dims,
            "ids": list(actions),
        },
    )
    plan, depth, spacing = engineer
    resized = await ctx.calc(
        "harness.footing_resize",
        {
            "dims": dims.ref,
            "actions": actions,
            "engineer_plan": plan,
            "engineer_depth": depth,
            "engineer_spacing": spacing,
            "basis": ctx.basis.record_ref(),
        },
    )
    return resized.ref, await _rows(ctx, resized.ref)


@block(name="design_isolated_footing", version=1)
async def design_isolated_footing(ctx: Any, inp: DesignIsolatedFootingInput) -> DesignIsolatedFootingOutput:
    """Size, check and close the open footings in bounded rounds (§4.6)."""
    service_ref = _cases_ref(inp.service_cases, "service_cases")
    plan = await ctx.calc(
        "harness.footing_plan_size",
        {
            "subjects": inp.subjects,
            "reactions": inp.reactions,
            "service_cases": service_ref,
            "basis": ctx.basis.record_ref(),
        },
    )
    dims: dict[str, Ref] = {}
    designs: dict[str, Ref] = {}
    checked_designs: dict[str, Ref] = {}
    statuses: dict[str, Ref] = {}
    closures: list[FootingClosure] = []
    decisions: list[FootingDecision] = []
    verdict_sets: list[Ref] = []
    rounds: list[Ref] = []
    design_sources: list[_Source] = []
    checked_statuses: list[_Source] = []

    def close(key: str, status: str, reason: str | None) -> None:
        closures.append(
            FootingClosure(
                id=key,
                status=status,
                reason=reason,
                dims_ref=dims.pop(key),
                design_ref=designs.get(key),
                status_ref=statuses.get(key),
            )
        )

    for row in await _rows(ctx, plan.ref):
        key = row["id"]
        dims[key] = plan.ref
        if row["status"] == _NEEDS:
            close(key, _NEEDS, row["reason"])
    limit = ctx.basis.count("attempts.footing_rounds") if dims else None
    if not limit:
        for key in list(dims):
            close(key, _NEEDS, "ATTEMPTS_EXHAUSTED")
        return DesignIsolatedFootingOutput(
            design=None,
            status=None,
            closures=closures,
            decisions=[],
            verdict_sets=[],
            rounds=len(rounds),
        )

    dim_sources: list[_Source] = [(plan.ref, list(dims))]
    subjects = await _rows(ctx, inp.subjects, "/subjects")
    reactions = await _rows(ctx, inp.reactions, "/rows")
    service = cast("list[str]", (await ctx.read(service_ref)).data)
    factored = cast("list[str]", (await ctx.read(_cases_ref(inp.factored_cases, "factored_cases"))).data)
    early = inp.engineer_plan, inp.engineer_depth, inp.engineer_spacing

    async for attempt in ctx.attempts(limit):
        layout_dims = await _copy(ctx, "dims", dim_sources, dims)
        if layout_dims is None:
            raise ValueError("open footings have no dimensions source")
        layout = await ctx.calc(
            "harness.footing_layout",
            {
                "dims": layout_dims,
                "subjects": inp.subjects,
                "basis": ctx.basis.record_ref(),
            },
        )
        rounds.append(layout.ref)
        for row in await _rows(ctx, layout.ref):
            key = row["id"]
            dims[key] = layout_dims
            designs[key] = layout.ref
            if row["reason"] == _WIDTH:
                close(key, _NEEDS, _WIDTH)
        if not dims:
            break

        ids = list(dims)
        design = await _copy(ctx, "design", [(layout.ref, ids)], dict.fromkeys(ids, layout.ref))
        if design is None:
            raise ValueError("open footings have no layout source")
        families = await _checks(ctx, inp, design, await _rows(ctx, design), subjects, reactions, service, factored)
        verdict_sets.extend(families.values())
        status = await ctx.calc("harness.footing_status", {"subjects": inp.subjects, "design": design, **families})
        design_sources.append((design, ids))
        checked_statuses.append((status.ref, ids))
        rows = await _rows(ctx, status.ref)
        reasons = await _reasons(ctx, families) if any(row["closure"] == "needs_engineer" for row in rows) else {}
        failing = []
        for row in rows:
            key = row["id"]
            designs[key] = checked_designs[key] = design
            statuses[key] = status.ref
            if row["closure"] == "passed":
                close(key, "PASSED", None)
            elif row["closure"] == "needs_engineer":
                close(key, _NEEDS, reasons.get(key))
            elif attempt.is_last:
                close(key, _NEEDS, "ATTEMPTS_EXHAUSTED")
            else:
                failing.append(row)
        if not dims:
            break

        selected = await ctx.decide_many([_request(row) for row in failing])
        automatic: dict[str, str] = {}
        resize_jobs: list[tuple[dict[str, str], _Triple]] = []
        for row, decision in zip(failing, selected, strict=True):
            key = row["id"]
            choice = FootingAction(decision.choice)
            decisions.append(FootingDecision(id=key, choice=choice, decided_by=decision.decided_by))
            if choice is FootingAction.COMBINE_WITH_NEIGHBOR:
                close(key, _NEEDS, "COMBINE_REQUESTED")
            elif choice is FootingAction.ASK_ENGINEER:
                answer = await ctx.ask(FootingDimensions, title=f"Dimensions for footing {key}")
                resize_jobs.append(
                    (
                        {key: "engineer_set"},
                        (answer.field_ref("L"), answer.field_ref("h"), answer.field_ref("s")),
                    )
                )
            else:
                automatic[key] = str(choice)
        if automatic:
            resize_jobs.append((automatic, early))
        dim_sources = []
        for actions, engineer in resize_jobs:
            resized, result = await _resize(ctx, layout_dims, actions, engineer)
            dim_sources.append((resized, list(actions)))
            for row in result:
                key = row["id"]
                dims[key] = resized
                if row["status"] == _LIMIT:
                    close(key, _NEEDS, _LIMIT)
        if not dims:
            break

    design_out = await _copy(ctx, "design", design_sources, checked_designs)
    status_out = await _copy(ctx, "status", checked_statuses, statuses)
    return DesignIsolatedFootingOutput(
        design=design_out,
        status=status_out,
        closures=closures,
        decisions=decisions,
        verdict_sets=verdict_sets,
        rounds=len(rounds),
    )
