"""The `column_design` workflow part 1 (spec 0013 4.2, 4.6, 4.7; plan 0013 T11, B-830): the definition,
table A basis fields and steps 1 to 10 and 15. The T11 run returns `record: null` (Q20); T12 adds steps
11 to 14 and the design record. Step errors of the ctx calls reach the engine unchanged.
"""

from typing import Any

from eng_contract.refs import Ref
from pydantic import BaseModel, ConfigDict

from eng_harness.block import FieldSpec, ModelFile, workflow
from eng_harness.ctx import ModelHandle
from eng_harness.workflows.column_design._cycle import (
    CycleInput,
    CycleOutput,
    LayoutsAnswer,
    ScopeAnswer,
    column_cycle_once,
    combinations_ref,
)
from eng_harness.workflows.column_design._points import TurnAction
from eng_harness.workflows.column_design._requests import (
    ColumnLayoutRequest,
    ColumnProposalRequest,
    ColumnScopeRequest,
    request_refusal,
)
from eng_harness.workflows.isolated_footing import ETABS_BUILD
from eng_harness.workflows.model_edit_cycle import BASIS_FIELDS as _EDIT_FIELDS
from eng_harness.workflows.model_edit_cycle import AcceptedRevision, FinishInput, finish

__all__ = [
    "BASIS_FIELDS",
    "ETABS_BUILD",
    "ColumnDesignInput",
    "ColumnDesignOutput",
    "ColumnLayoutRequest",
    "ColumnProposalRequest",
    "ColumnScopeRequest",
    "column_cycle_once",
    "column_design",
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
    """The edit cycle's output fields plus `record`, null until T12 stores it (Q20)."""

    accepted_revision: AcceptedRevision
    cycles: int
    promoted: ModelHandle
    summaries: tuple[Ref, ...]
    signed: bool
    record: Ref | None = None


@workflow(
    name="column_design",
    version=1,
    description="Review and design the selected ETABS columns: scope, forces, code checks, engineer turn.",
    min_server_builds={"etabs_mcp": ETABS_BUILD},
    always_ask=("etabs_delete_analysis_results",),
    basis_fields=BASIS_FIELDS,
    copy_on_open=True,
)
async def column_design(ctx: Any, inp: ColumnDesignInput) -> ColumnDesignOutput:
    """Steps 1 to 10 and 15: ask scope and layouts, run review cycles to acceptance, finish (spec 0013 4.6)."""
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
    last = done[-1]
    finished = await ctx.block(
        finish,
        FinishInput(
            model=model,
            outputs=(("Analysis summary", last.analysis), ("Column review", last.review)),
            verdicts=tuple(verdicts),
        ),
    )
    return ColumnDesignOutput(
        accepted_revision=AcceptedRevision(
            model_id=finished.model_id,
            revision=finished.revision,
            fingerprint=finished.fingerprint or finished.file_sha256,
            file_sha256=finished.file_sha256,
        ),
        cycles=len(done),
        promoted=finished.promoted,
        summaries=last.summaries,
        signed=finished.signed,
        record=None,
    )
