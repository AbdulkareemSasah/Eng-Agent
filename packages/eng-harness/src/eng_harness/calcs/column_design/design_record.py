"""Calc `harness.column_design_record` v1: store the accepted design record (spec 0013 4.2, 4.6 step 15).

Purpose: the workflow hands over the accepted revision identity (snapshot name, fingerprint, file hash), the frames
changed across the run and the references of the selection and the last review; this calc stores them as
`harness.column_design_record/1` so a later `column_revit_update` run can gate on the fingerprint and read the changed
frames. It holds no engineering value and reads no basis field. Units: none.
Errors: `ContractError` `INVALID_ARGUMENT` for a duplicate `frame_id` in `changed`; the kind validation at store
refused a malformed fingerprint or file hash.
"""

from typing import Self

from eng_contract.errors import ContractError, ErrorCode
from pydantic import BaseModel, ConfigDict, model_validator

from eng_harness.calc import CalcInput, InputMeta, TraceBuilder, calc
from eng_harness.kinds.edit_cycle import Label

__all__ = ["ChangedRow", "RecordBody", "RecordInput", "column_design_record"]


class _M(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class ChangedRow(_M):
    """One frame whose section changed in the design run, with the sections before and after (spec 0013 AC22)."""

    frame_id: Label
    from_section: Label
    to_section: Label


class RecordInput(CalcInput):
    """The accepted revision identity, fingerprint and file hash, the changed frames and the selection/review refs."""

    revision: Label
    fingerprint: Label
    file_sha256: Label
    changed: list[ChangedRow]
    selection: Label
    review: Label

    @model_validator(mode="after")
    def _changed_unique(self) -> Self:
        ids = [row.frame_id for row in self.changed]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate frame id in changed")
        return self


class RecordBody(_M):
    """The payload of `harness.column_design_record/1` without `calc`, `draft` and `trace`."""

    revision: Label
    fingerprint: Label
    file_sha256: Label
    changed: list[ChangedRow]
    selection: Label
    review: Label


@calc(
    id="harness.column_design_record",
    version=1,
    output_kind="harness.column_design_record/1",
    title="Accepted column design record of a promoted run",
    method_source="eng-harness spec 0013 section 4.2 and 4.6 step 15 (plan 0013 T12)",
    verification="draft",
)
def column_design_record(inp: RecordInput, meta: InputMeta, trace: TraceBuilder) -> RecordBody:
    """Store the hand-over values unchanged, sorted by frame id; a duplicate frame id is refused.

    Raises:
        ContractError: a duplicate `frame_id` in `changed` (the input model also refuses it).
    """
    _ = meta  # every input is a literal hand-over value or a reference string, never a resolved record
    ids = [row.frame_id for row in inp.changed]
    if len(ids) != len(set(ids)):
        raise ContractError(ErrorCode.INVALID_ARGUMENT, "duplicate frame id in changed", field="changed")
    changed = sorted(inp.changed, key=lambda row: row.frame_id)
    trace.input("revision", inp.revision)
    trace.input("fingerprint", inp.fingerprint)
    trace.input("file_sha256", inp.file_sha256)
    trace.input("selection", inp.selection)
    trace.input("review", inp.review)
    trace.step("changed", len(changed), formula="changed frames sorted by frame id", source="spec 0013 AC22")
    trace.output("revision", "fingerprint", "file_sha256", "changed", "selection", "review")
    return RecordBody(
        revision=inp.revision,
        fingerprint=inp.fingerprint,
        file_sha256=inp.file_sha256,
        changed=changed,
        selection=inp.selection,
        review=inp.review,
    )
