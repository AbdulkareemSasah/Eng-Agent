"""`eng_harness.workflows._sign_off.sign_off_preview`: what an engineer signs (spec 0006 4.4.6, lane 22 decision 9).

The helper builds the `SIGN_OFF` preview from the run's own stored results only, read through `ctx.read`: the outputs,
the outcome, the counts of stored verdicts by status and one item per exception carrying the ref of its trace.
"""

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import pytest
from eng_contract.refs import Ref

from eng_harness.ctx import Preview
from eng_harness.workflows._sign_off import COUNTS, OUTCOME, sign_off_preview

SET_A = "res_01HF7YAT0000000000000000A1"
SET_B = "res_01HF7YAT0000000000000000B2"
TRACE = "res_01HF7YAT0000000000000000C3"
SCHEDULE = "res_01HF7YAT0000000000000000D4"


def _ref(text: str) -> Ref:
    return Ref.model_validate({"$ref": text})


def _verdict(subject: str, status: str, *, trace: str | None = None) -> dict[str, Any]:
    verdict: dict[str, Any] = {
        "source": "host", "check_id": "steel:ratio", "code": "AISC", "subject": {"kind": "frame", "id": subject},
        "status": status, "governing": True,
    }  # fmt: skip
    if trace is not None:
        verdict["trace_ref"] = trace
    return verdict


@dataclass
class _Read:
    data: Any


@dataclass
class _Ctx:
    """A ctx that only reads stored results, and records every read."""

    stored: Mapping[str, Mapping[str, Any]]
    reads: list[tuple[str, str]] = field(default_factory=list)

    async def read(self, ref: Ref, pointer: str = "") -> _Read:
        self.reads.append((ref.ref, pointer))
        value: Any = self.stored[ref.ref]
        for part in pointer.strip("/").split("/") if pointer else ():
            value = value[part]
        return _Read(value)


STORED = {
    SET_A: {
        "verdicts": [
            _verdict("C1", "PASS"),
            _verdict("C2", "FAIL", trace="#/traces/1"),
            _verdict("C3", "NOT_APPLICABLE"),
        ]
    },
    SET_B: {
        "verdicts": [
            _verdict("C4", "NEEDS_ENGINEER"),
            _verdict("C5", "ERROR", trace=f"{TRACE}#/traces/0"),
            _verdict("C6", "PASS"),
        ]
    },
}


def _preview(
    ctx: _Ctx,
    verdict_results: Sequence[str] = (SET_A, SET_B),
    *,
    outputs: Sequence[tuple[str, str]] = (("Footing schedule", SCHEDULE),),
    models: Sequence[str] = (),
) -> Preview:
    return asyncio.run(
        sign_off_preview(
            ctx,
            outputs=tuple((label, _ref(ref)) for label, ref in outputs),
            outcome="Review accepted; footings: PASSED 3",
            outcome_refs=(_ref(SCHEDULE),),
            verdict_results=tuple(_ref(ref) for ref in verdict_results),
            models=tuple(models),
        )
    )


def _items(preview: Preview) -> list[tuple[str, str, list[str]]]:
    return [(item.id, item.label, [ref.ref for ref in item.refs]) for item in preview.items]


def test_the_items_are_outputs_outcome_counts_then_one_per_exception_in_stored_order() -> None:
    preview = _preview(_Ctx(STORED))
    assert [item_id for item_id, _, _ in _items(preview)] == [
        "out_0", OUTCOME, COUNTS, "exc_1", "exc_2", "exc_3",
    ]  # fmt: skip
    assert (preview.diff_ref, preview.models) == (None, ())


def test_the_outputs_and_the_outcome_keep_their_labels_and_refs() -> None:
    items = _items(_preview(_Ctx(STORED)))
    assert items[0] == ("out_0", "Footing schedule", [SCHEDULE])
    assert items[1] == (OUTCOME, "Review accepted; footings: PASSED 3", [SCHEDULE])


def test_the_counts_are_counts_of_stored_verdicts_by_status_zeros_included() -> None:
    _, label, refs = _items(_preview(_Ctx(STORED)))[2]
    assert label == "Verdicts by status: PASS 2, FAIL 1, NOT_APPLICABLE 1, NEEDS_ENGINEER 1, ERROR 1"
    assert refs == [SET_A, SET_B]


def test_each_exception_has_the_page_label_and_the_ref_of_its_trace() -> None:
    exceptions = _items(_preview(_Ctx(STORED)))[3:]
    assert exceptions == [
        ("exc_1", "frame C2 steel:ratio FAIL", [f"{SET_A}#/traces/1"]),  # a local trace, rebased onto its result
        ("exc_2", "frame C4 steel:ratio NEEDS_ENGINEER", [f"{SET_B}#/verdicts/0"]),  # no trace: the verdict itself
        ("exc_3", "frame C5 steel:ratio ERROR", [f"{TRACE}#/traces/0"]),  # a full trace ref, as stored
    ]


def test_with_no_verdict_results_the_counts_are_zero_and_there_is_no_exception() -> None:
    ctx = _Ctx(STORED)
    items = _items(_preview(ctx, ()))
    assert [item_id for item_id, _, _ in items] == ["out_0", OUTCOME, COUNTS]
    assert items[2] == (COUNTS, "Verdicts by status: PASS 0, FAIL 0, NOT_APPLICABLE 0, NEEDS_ENGINEER 0, ERROR 0", [])
    assert ctx.reads == []


def test_only_stored_results_are_read_once_each_through_ctx_read() -> None:
    ctx = _Ctx(STORED)
    _preview(ctx)
    assert ctx.reads == [(SET_A, "/verdicts"), (SET_B, "/verdicts")]


def test_the_models_are_passed_through_and_the_outputs_are_numbered_in_order() -> None:
    outputs = (("Plan", SCHEDULE), ("Read-back", SET_A))
    items = _items(_preview(_Ctx(STORED), (), outputs=outputs, models=("etabs", "revit")))
    assert [item_id for item_id, _, _ in items[:2]] == ["out_0", "out_1"]
    assert _preview(_Ctx(STORED), (), models=("etabs", "revit")).models == ("etabs", "revit")


def test_a_verdict_with_an_unknown_status_is_refused() -> None:
    stored = {SET_A: {"verdicts": [_verdict("C1", "MAYBE")]}}
    with pytest.raises(ValueError, match="MAYBE"):
        _preview(_Ctx(stored), (SET_A,))
