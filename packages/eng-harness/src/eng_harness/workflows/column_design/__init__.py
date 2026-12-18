"""The `column_design` workflow (spec 0013 4.2, 4.6, 4.7; plan 0013 T11 and T12, B-830): the definition,
table A basis fields, the review cycles of steps 3 to 10, proposals and apply of steps 11 to 14 after a
`revise` turn, and step 15 with the design record stored before `finish`; the Revit update run
`column_revit_update` (T13) is exported from `_revit`. Step errors of the ctx calls
reach the engine unchanged.
"""

from typing import Any, cast

from eng_contract.refs import Ref
from pydantic import BaseModel, ConfigDict

from eng_harness.block import FieldSpec, ModelFile, workflow
from eng_harness.ctx import ModelHandle
from eng_harness.workflows.column_design._cycle import (
    ChangedFrame,
    CycleInput,
    CycleOutput,
    LayoutsAnswer,
    ProposeInput,
    ScopeAnswer,
    _ref,
    column_cycle_once,
    combinations_ref,
    propose_and_apply,
)
from eng_harness.workflows.column_design._points import TurnAction
from eng_harness.workflows.column_design._requests import (
    ColumnLayoutRequest,
    ColumnProposalRequest,
    ColumnScopeRequest,
    request_refusal,
)
from eng_harness.workflows.column_design._revit import (
    ColumnRevitInput,
    ColumnRevitOutput,
    column_revit_update,
)
from eng_harness.workflows.isolated_footing import ETABS_BUILD
from eng_harness.workflows.model_edit_cycle import BASIS_FIELDS as _EDIT_FIELDS
from eng_harness.workflows.model_edit_cycle import AcceptedRevision, FinishInput, finish
from eng_harness.workflows.model_edit_cycle._finish import accepted_outcome

__all__ = [
    "BASIS_FIELDS",
    "ETABS_BUILD",
    "ColumnDesignInput",
    "ColumnDesignOutput",
    "ColumnLayoutRequest",
    "ColumnProposalRequest",
    "ColumnRevitInput",
    "ColumnRevitOutput",
    "ColumnScopeRequest",
    "column_cycle_once",
    "column_design",
    "column_revit_update",
    "request_refusal",
]


def _quantity(path: str, label: str, unit: str) -> FieldSpec:
    return FieldSpec(path=path, kind="quantity", label=label, unit=unit)


def _count(path: str, label: str) -> FieldSpec:
    return FieldSpec(path=path, kind="count", label=label)


BASIS_FIELDS: tuple[FieldSpec, ...] = (
    *_EDIT_FIELDS,
    _quantity("materials.concrete_fc_MPa", "Concrete compressive strength", "MPa"),
    _quantity("materials.rebar_fy_MPa", "Reinforcement yield strength", "MPa"),
    _quantity("columns.effective_length_factor_ratio", "Effective length factor of columns", "1"),
    _quantity("modeling.section_increment_mm", "Section size increment", "mm"),
    # Text, not the table's choice: FieldSpec refuses a choice of fewer than two values
    # (basis/_fields.py); the single admitted value stays "up" (spec 0013 4.7).
    FieldSpec(path="modeling.section_rounding", kind="text", label="Section rounding direction"),
    _count("attempts.column_inputs", "Attempts to obtain valid column scope and layout answers"),
)


class _M(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ColumnDesignInput(_M):
    model: ModelFile
    visible_host: bool = True


class ColumnDesignOutput(_M):
    """The edit cycle's output fields plus `record`, the stored design record of the accepted run (Q20)."""

    accepted_revision: AcceptedRevision
    cycles: int
    promoted: ModelHandle
    summaries: tuple[Ref, ...]
    signed: bool
    record: Ref | None = None


@workflow(
    name="column_design",
    version=3,
    description="Review and design the selected ETABS columns: scope, forces, code checks, engineer turn.",
    min_server_builds={"etabs_mcp": ETABS_BUILD},
    always_ask=("etabs_delete_analysis_results",),
    basis_fields=BASIS_FIELDS,
    copy_on_open=True,
)
async def column_design(ctx: Any, inp: ColumnDesignInput) -> ColumnDesignOutput:
    """Steps 1 to 15: ask scope and layouts, run review cycles, apply revisions after a `revise` turn, store
    the design record and finish (spec 0013 4.6)."""
    model = inp.model.name
    scope_asked: Any = None
    layouts_asked: Any = None
    async for _ in ctx.attempts(ctx.basis.count("attempts.column_inputs")):
        scope_asked = await ctx.ask(ScopeAnswer, title="Column scope")
        if request_refusal(scope_asked.answer.scope) is not None:
            continue
        layouts_asked = await ctx.ask(LayoutsAnswer, title="Column layouts")
        if request_refusal(layouts_asked.answer.layouts) is not None:
            continue
        break
    if scope_asked is None or layouts_asked is None:
        await ctx.escalate("column_design: no accepted scope and layout answers", ())
    done: list[CycleOutput] = []
    previous_state = None
    previous_review: Ref | None = None
    designs: tuple[tuple[str, Ref], ...] = ()
    verdicts: list[Ref] = []
    changed: dict[str, ChangedFrame] = {}
    async for _ in ctx.attempts(ctx.basis.count("attempts.cycles")):
        out = await ctx.block(
            column_cycle_once,
            CycleInput(
                model=model,
                scope=scope_asked.field_ref("scope"),
                combinations_ref=combinations_ref(scope_asked),
                combos=tuple(scope_asked.answer.scope.combinations),
                layouts=layouts_asked.field_ref("layouts"),
                previous_state=previous_state,
                previous_review=previous_review,
                previous_designs=designs,
            ),
        )
        done.append(out)
        previous_state = out.state
        previous_review = out.review
        designs = out.designs
        verdicts.extend(out.verdicts)
        if out.turn is TurnAction.ACCEPT:
            break
        if out.turn is TurnAction.REVISE:
            applied = await ctx.block(
                propose_and_apply,
                ProposeInput(
                    model=model,
                    state=out.state,
                    diff=out.diff,
                    selection=out.selection,
                    sections=out.sections,
                    review=out.review,
                ),
            )
            for row in applied.changed:
                first = changed.get(row.frame_id)
                changed[row.frame_id] = (
                    row
                    if first is None
                    else ChangedFrame(frame_id=row.frame_id, from_section=first.from_section, to_section=row.to_section)
                )
    last = done[-1]
    saved = await ctx.tool("etabs_save_model", {"model": model, "as_new_revision": True})
    saved_file = cast(dict[str, Any], saved.summary["saved_file"])
    # The fingerprint reads the accepted state as it stands after the snapshot save (a fresh read, so every
    # section reference carries the current revision; the last cycle read predates the analysis saves).
    accepted = await ctx.tool("etabs_read_model_state", {"model": model})
    fingerprinted = await ctx.calc(
        "harness.model_fingerprint",
        {
            "stories": _ref(accepted.summary["stories"]),
            "frames": _ref(accepted.summary["frames"]),
            "areas": _ref(accepted.summary["areas"]),
            "loads": _ref(accepted.summary["loads"]),
            "restraints": _ref(accepted.summary["restraints"]),
            "sections": _ref(accepted.summary["sections"]),
            "materials": _ref(accepted.summary["materials"]),
        },
    )
    fingerprint = str((await ctx.read(fingerprinted.ref, "/fingerprint")).data)
    file_sha256 = str(saved_file["sha256"])
    record = await ctx.calc(
        "harness.column_design_record",
        {
            "revision": str(saved_file["name"]),
            "fingerprint": fingerprint,
            "file_sha256": file_sha256,
            "changed": [row.model_dump(mode="json") for row in (changed[key] for key in sorted(changed))],
            "selection": last.selection.ref,
            "review": last.review.ref,
        },
    )
    finished = await ctx.block(
        finish,
        FinishInput(
            model=model,
            outputs=(
                ("Analysis summary", last.analysis),
                ("Column review", last.review),
                ("Column design record", record.ref),
            ),
            outcome=accepted_outcome(len(done)),
            verdicts=tuple(verdicts),
        ),
    )
    return ColumnDesignOutput(
        accepted_revision=AcceptedRevision(
            model_id=finished.model_id,
            revision=finished.revision,
            fingerprint=fingerprint,
            file_sha256=file_sha256,
        ),
        cycles=len(done),
        promoted=finished.promoted,
        summaries=last.summaries,
        signed=finished.signed,
        record=record.ref,
    )
