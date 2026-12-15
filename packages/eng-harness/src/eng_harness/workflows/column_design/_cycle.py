"""The review cycle of `column_design`, steps 3 to 10 (spec 0013 4.6; plan 0013 T11).

`column_cycle_once` composes the edit cycle's `read_state` and `run_and_summarize` blocks on etabs-mcp
(`engineer_turn=False`, Q18) with selection, frame forces, demands, code checks and review, ending at the
column turn. Steps 11 to 14 are T12. Values move by reference only; step errors pass through unchanged.
"""

from typing import Any

from eng_contract.refs import Ref
from eng_contract.verdicts import VerdictStatus
from pydantic import BaseModel, ConfigDict

from eng_harness.block import block
from eng_harness.workflows.column_design._points import COLUMN_POLICY, TurnAction, TurnState
from eng_harness.workflows.column_design._requests import ColumnLayoutRequest, ColumnScopeRequest, request_refusal
from eng_harness.workflows.model_edit_cycle._cycle import (
    ReadInput,
    StateRefs,
    SummarizeInput,
    read_state,
    run_and_summarize,
)

_ADAPTER = "etabs-mcp"  # the server section adapter of the column run (spec 0016 4.2; B-830)
_CODE_CHECKS = (
    ("max_axial_strength", "aci318_14.22_4_2_1.max_axial_strength"),
    ("axial_flexure_uniaxial", "aci318_14.22_4_1_1.axial_flexure_uniaxial"),
    ("longitudinal_reinforcement_limits", "aci318_14.10_6_1_1.longitudinal_reinforcement_limits"),
)
"""The review input field of each code check and its id (spec 0013 4.4.3, 4.5)."""
_WORST = (
    VerdictStatus.FAIL,
    VerdictStatus.ERROR,
    VerdictStatus.NEEDS_ENGINEER,
    VerdictStatus.PASS,
    VerdictStatus.NOT_APPLICABLE,
)
"""Status order of spec 0003 4.9 S5, worst first; used for the turn's review status."""


class _M(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ScopeAnswer(_M):
    """The scope screen: one field holding the `ColumnScopeRequest` object (the change-set pattern)."""

    scope: ColumnScopeRequest


class LayoutsAnswer(_M):
    """The layout screen, shaped like the demands calc's `layouts` input (see `ScopeAnswer`)."""

    layouts: ColumnLayoutRequest


def combinations_ref(asked: Any) -> Ref:
    return Ref.model_validate({"$ref": f"{asked.ref.ref}#/fields/scope/value/combinations"})


class CycleInput(_M):
    """One review cycle: model key, scope and layout references, previous read, review and summaries."""

    model: str
    scope: Ref
    combinations_ref: Ref
    combos: tuple[str, ...]
    layouts: Ref
    previous_state: StateRefs | None
    previous_review: Ref | None
    previous_designs: tuple[tuple[str, Ref], ...] = ()


class CycleOutput(_M):
    state: StateRefs
    selection: Ref
    analysis: Ref
    review: Ref
    summaries: tuple[Ref, ...]
    designs: tuple[tuple[str, Ref], ...]
    verdicts: tuple[Ref, ...]
    turn: TurnAction


class CheckInput(_M):
    """Steps 6 to 9: model key, selection, sections, materials, layouts, combinations, host, previous."""

    model: str
    selection: Ref
    sections: Ref
    materials: Ref
    layouts: Ref
    combinations_ref: Ref
    combos: tuple[str, ...]
    host: Ref
    previous_review: Ref | None


def _ref(value: object) -> Ref:
    return Ref.model_validate({"$ref": value})


async def _data(ctx: Any, ref: Ref, pointer: str) -> Any:
    return (await ctx.read(ref, pointer)).data


def _worst(statuses: list[VerdictStatus]) -> VerdictStatus:
    return min(statuses, key=_WORST.index) if statuses else VerdictStatus.NOT_APPLICABLE


async def check_columns(ctx: Any, inp: CheckInput) -> Ref:
    """Steps 6 to 9: frame forces, demands, the code checks with items, and the review (spec 0013 4.6)."""
    forces = await ctx.tool("etabs_get_frame_forces", {"model": inp.model, "cases": [], "combos": list(inp.combos)})
    demands = await ctx.calc(
        "harness.column_demands",
        {
            "selection": inp.selection,
            "forces": forces.ref,
            "sections": inp.sections,
            "materials": inp.materials,
            "layouts": inp.layouts,
            "combinations": inp.combinations_ref,
            "basis": ctx.basis.record_ref(),
        },
    )
    items = await _data(ctx, demands.ref, "/items")
    args: dict[str, Any] = {
        "selection": inp.selection,
        "host": inp.host,
        "items": demands.ref,
        "basis": ctx.basis.record_ref(),
    }
    for field, check_id in _CODE_CHECKS:
        if items.get(check_id):
            batch = Ref.model_validate({"$ref": f"{demands.ref.ref}#/items/{check_id}"})
            args[field] = (await ctx.calc(check_id, {"batch": batch})).ref
    if inp.previous_review is not None:
        args["previous"] = inp.previous_review
    reviewed = await ctx.calc("harness.column_review", args)
    ref: Ref = reviewed.ref
    return ref


@block(name="column_cycle_once", version=1)
async def column_cycle_once(ctx: Any, inp: CycleInput) -> CycleOutput:
    """Steps 3 to 10 of one cycle: read, select, analyse and design, forces, demands, checks, review, turn."""
    read = await ctx.block(read_state, ReadInput(model=inp.model, previous=inp.previous_state, adapter=_ADAPTER))
    # Sections and materials for steps 4, 7, 8 come from this read; StateRefs carries compared fields only.
    state_read = await ctx.tool("etabs_read_model_state", {"model": inp.model})
    parts = {key: _ref(value) for key, value in state_read.summary.items()}
    scope_ref, combos_ref, combos = inp.scope, inp.combinations_ref, inp.combos
    selection: Any = None  # the first attempt computes; a FAIL answer re-asks the scope (step 4)
    async for _ in ctx.attempts(ctx.basis.count("attempts.column_inputs")):
        if selection is not None:
            if await _data(ctx, selection.ref, "/status") == "PASS":
                break
            asked = await ctx.ask(ScopeAnswer, title="Column scope")
            if request_refusal(asked.answer.scope) is not None:
                continue
            scope_ref = asked.field_ref("scope")
            combos_ref = combinations_ref(asked)
            combos = tuple(asked.answer.scope.combinations)
        selection = await ctx.calc(
            "harness.column_select",
            {
                "scope": scope_ref,
                "frames": parts["frames"],
                "sections": parts["sections"],
                "basis": ctx.basis.record_ref(),
            },
        )
    if await _data(ctx, selection.ref, "/status") != "PASS":
        await ctx.escalate("column_design: the selection has no columns or unknown names", (selection.ref,))
    summarized = await ctx.block(
        run_and_summarize,
        SummarizeInput(
            model=inp.model,
            state=read.state,
            diff=read.diff,
            readback=None,
            previous_designs=inp.previous_designs,
            engineer_turn=False,
            adapter=_ADAPTER,
        ),
    )
    if not summarized.verdicts:
        await ctx.escalate("column_design: no host design verdicts were produced", (summarized.analysis,))
    review = await check_columns(
        ctx,
        CheckInput(
            model=inp.model,
            selection=selection.ref,
            sections=parts["sections"],
            materials=parts["materials"],
            layouts=inp.layouts,
            combinations_ref=combos_ref,
            combos=combos,
            host=summarized.verdicts[0],
            previous_review=inp.previous_review,
        ),
    )
    rows = await _data(ctx, review, "/columns")
    worst = _worst([VerdictStatus(row["status"]) for row in rows])
    turn = await ctx.decide(
        "column_design_engineer_turn",
        TurnAction,
        TurnState(
            review_status=worst,
            readback_status=VerdictStatus.NOT_APPLICABLE,
            counts=(f"review {worst}", f"columns {len(rows)}"),
            refs=(review, selection.ref),
        ),
        (),
        COLUMN_POLICY,
    )
    summaries = (summarized.analysis, *(ref for _, ref in summarized.designs), review)
    return CycleOutput(
        state=read.state,
        selection=selection.ref,
        analysis=summarized.analysis,
        review=review,
        summaries=summaries,
        designs=summarized.designs,
        verdicts=summarized.verdicts,
        turn=turn.choice,
    )
