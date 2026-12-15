"""The review cycle of `column_design`, steps 3 to 14 (spec 0013 4.6; plan 0013 T11 and T12).

`column_cycle_once` composes the edit cycle's `read_state` and `run_and_summarize` blocks on etabs-mcp
(`engineer_turn=False`, Q18) with selection, frame forces, demands, code checks and review, ending at the
column turn. `propose_and_apply` holds steps 11 to 14 after a `revise` turn: the proposal request, rounding
per dimension, matching, the batched member decisions, the generated change set and the edit cycle's
`apply_change_set` on etabs-mcp. Values move by reference only; step errors pass through unchanged.
"""

from typing import Any, cast

from eng_contract.refs import Ref
from eng_contract.verdicts import VerdictStatus
from pydantic import BaseModel, ConfigDict

from eng_harness.block import block
from eng_harness.ctx import DecisionRequest
from eng_harness.rules.column_design import member_fail_matched, member_no_proposal
from eng_harness.workflows.column_design._points import (
    COLUMN_POLICY,
    MemberAction,
    MemberState,
    ProposalState,
    TurnAction,
    TurnState,
)
from eng_harness.workflows.column_design._requests import (
    ColumnLayoutRequest,
    ColumnProposalRequest,
    ColumnScopeRequest,
    request_refusal,
)
from eng_harness.workflows.model_edit_cycle._cycle import (
    ApplyInput,
    ReadInput,
    Route,
    StateRefs,
    SummarizeInput,
    apply_change_set,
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
    diff: Ref
    sections: Ref
    materials: Ref
    selection: Ref
    analysis: Ref
    review: Ref
    summaries: tuple[Ref, ...]
    designs: tuple[tuple[str, Ref], ...]
    verdicts: tuple[Ref, ...]
    turn: TurnAction


class ProposalsAnswer(_M):
    """The proposal screen: one field holding the `ColumnProposalRequest` object (the scope pattern)."""

    proposals: ColumnProposalRequest


class ChangedFrame(_M):
    """One frame whose section the apply step wrote, with the sections before and after (spec 0013 AC22)."""

    frame_id: str
    from_section: str
    to_section: str


class ProposeInput(_M):
    """Steps 11 to 14: model key, the cycle read and its diff, the selection, sections and review references."""

    model: str
    state: StateRefs
    diff: Ref
    selection: Ref
    sections: Ref
    review: Ref


class ProposeOutput(_M):
    """How the apply step ended, the frames it wrote and matched, and the generated change set reference."""

    route: Route
    changed: tuple[ChangedFrame, ...]
    change_set: Ref | None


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


@block(name="column_cycle_once", version=3)
async def column_cycle_once(ctx: Any, inp: CycleInput) -> CycleOutput:
    """Steps 3 to 10 of one cycle: read, select, analyse and design, forces, demands, checks, review, turn."""
    read = await ctx.block(read_state, ReadInput(model=inp.model, previous=inp.previous_state, adapter=_ADAPTER))
    # Frames and sections for the step 4 selection come from this read (no save before it); StateRefs carries
    # compared fields only. Steps 7 and 8 use the sections and materials of the step 13 read that
    # run_and_summarize exposes, which carries the current revision after the analysis saves.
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
    if summarized.sections is None or summarized.materials is None:
        await ctx.escalate(
            "column_design: the post-analysis read holds no sections or materials", (summarized.analysis,)
        )
    fresh_sections = cast(Ref, summarized.sections)
    fresh_materials = cast(Ref, summarized.materials)
    review = await check_columns(
        ctx,
        CheckInput(
            model=inp.model,
            selection=selection.ref,
            sections=fresh_sections,
            materials=fresh_materials,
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
        diff=read.diff,
        sections=fresh_sections,
        materials=fresh_materials,
        selection=selection.ref,
        analysis=summarized.analysis,
        review=review,
        summaries=summaries,
        designs=summarized.designs,
        verdicts=summarized.verdicts,
        turn=turn.choice,
    )


async def _rounded_size(ctx: Any, dim_ref: Ref) -> Ref:
    """Step 12 rounding of one proposed dimension; the size reference points at `#/size` (spec 0013 4.4.4)."""
    rounded = await ctx.calc("harness.section_round", {"required": dim_ref, "basis": ctx.basis.record_ref()})
    return _ref(f"{rounded.ref.ref}#/size")


def _dimension_ref(ctx: Any, base: str, position: int, dim: str, value: Any) -> Ref:
    """The reference of one proposed dimension: the basis field for a basis value, the answer number for an input.

    An input length holds its canonical number under `value_mm` (spec 0007 4.3.1), the key a reference reaches.
    """
    if value.source == "basis":
        return cast(Ref, ctx.basis.ref(value.path))
    return _ref(f"{base}/columns/{position}/required/{dim}/value_mm")


@block(name="propose_and_apply", version=2)
async def propose_and_apply(ctx: Any, inp: ProposeInput) -> ProposeOutput:
    """Steps 11 to 14: proposals, rounding, matching, member decisions, change set, apply (spec 0013 4.6)."""
    async for _ in ctx.attempts(ctx.basis.count("attempts.column_inputs")):
        asked = await ctx.ask(ProposalsAnswer, title="Column proposals")
        break
    rows = await _data(ctx, inp.selection, "/columns")
    positioned = {row["frame_id"]: (index, row) for index, row in enumerate(rows)}
    base = asked.field_ref("proposals").ref
    matches: dict[str, tuple[Ref, Any]] = {}
    entries: list[dict[str, Any]] = []
    for position, proposal in enumerate(asked.answer.proposals.columns):
        found = positioned.get(proposal.frame_id)
        if found is None:
            await ctx.escalate("column_design: a proposal names a column outside the selection", (inp.selection,))
        index, _row = cast(tuple[int, Any], found)
        required = proposal.required
        args: dict[str, Any] = {
            "column": _ref(f"{inp.selection.ref}#/columns/{index}"),
            "sections": inp.sections,
            "basis": ctx.basis.record_ref(),
        }
        if hasattr(required, "b"):
            args["size_b"] = await _rounded_size(ctx, _dimension_ref(ctx, base, position, "b", required.b))
            args["size_h"] = await _rounded_size(ctx, _dimension_ref(ctx, base, position, "h", required.h))
        else:
            args["size_d"] = await _rounded_size(ctx, _dimension_ref(ctx, base, position, "D", required.D))
        matched = await ctx.calc("harness.column_section_match", args)
        data = await _data(ctx, matched.ref, "")
        matches[proposal.frame_id] = (matched.ref, data)
        entries.append(
            {
                "frame_id": proposal.frame_id,
                "status": data["status"],
                "section": data["section"],
                "names": data["names"],
            }
        )
    review_rows = await _data(ctx, inp.review, "/columns")
    requests: list[DecisionRequest] = []
    for row in review_rows:
        held = matches.get(row["frame_id"])
        refs = (inp.selection, inp.review, held[0]) if held is not None else (inp.selection, inp.review)
        state = MemberState(
            status=VerdictStatus(row["status"]),
            host_status=VerdictStatus(row["host_status"]),
            code_status=VerdictStatus(row["code_status"]),
            has_not_checked=bool(row["not_checked"]),
            proposal=ProposalState(held[1]["status"]) if held is not None else ProposalState.NONE,
            refs=refs,
        )
        requests.append(
            DecisionRequest(
                "column_design_member_action",
                MemberAction,
                state,
                (member_no_proposal, member_fail_matched),
                COLUMN_POLICY,
            )
        )
    decided = await ctx.decide_many(requests)
    accepted = [
        row["frame_id"]
        for row, decision in zip(review_rows, decided, strict=True)
        if decision.choice is MemberAction.CHANGE_SECTION
    ]
    change_set = await ctx.calc("harness.column_change_set", {"matches": entries, "accepted": accepted})
    # The cycle's analysis locked the model; the apply writes under the host's rules, so delete the results
    # first (an always-ask tool of this workflow: the engine asks before it runs). The fresh read also carries
    # the working-copy identity the analysis created, which the read-back invariant needs on the before side.
    fresh = await ctx.tool("etabs_read_model_state", {"model": inp.model})
    if await _data(ctx, fresh.ref, "/locked"):
        await ctx.tool("etabs_delete_analysis_results", {"model": inp.model, "all_cases": True})
    fresh_state = StateRefs(
        status=fresh.ref,
        stories=_ref(fresh.summary["stories"]),
        frames=_ref(fresh.summary["frames"]),
        areas=_ref(fresh.summary["areas"]),
        loads=_ref(fresh.summary["loads"]),
        restraints=_ref(fresh.summary["restraints"]),
        names=_ref(fresh.summary["loads"]),
        sections=_ref(fresh.summary["sections"]),
    )
    applied = await ctx.block(
        apply_change_set,
        ApplyInput(
            model=inp.model,
            state=fresh_state,
            diff=inp.diff,
            change_set=change_set.ref,
            adapter=_ADAPTER,
        ),
    )
    changed: list[ChangedFrame] = []
    if applied.route is Route.DONE and applied.readback is not None:
        written = {
            item["item_id"] for item in await _data(ctx, applied.readback, "/items") if item["result"] == "match"
        }
        for item in await _data(ctx, change_set.ref, "/items"):
            if item["id"] in written:
                frame_id = item["frames"][0]
                changed.append(
                    ChangedFrame(
                        frame_id=frame_id,
                        from_section=positioned[frame_id][1]["section"],
                        to_section=item["section"],
                    )
                )
    changed.sort(key=lambda row: row.frame_id)
    return ProposeOutput(route=applied.route, changed=tuple(changed), change_set=change_set.ref)
