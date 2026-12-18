"""What an engineer signs: the `SIGN_OFF` preview of every shipped workflow (spec 0006 4.4.6, lane 22 decision 9).

Purpose: one helper builds the sign-off preview from the run's own stored results only, read through `ctx.read`,
never from the interface. Its items, in order: the outputs (`out_<n>`); the workflow's outcome (`outcome`), stated
by the workflow from its own results; the counts of the stored verdicts by status (`verdict_counts`); and one item per
exception (`exc_<n>`), a verdict that is neither `PASS` nor `NOT_APPLICABLE`, labelled and numbered as the sign-off
page does, with the ref of its trace (a payload-local `#/traces/<i>` rebased onto its result) or, for a verdict with
no trace, the verdict's own place `<result>#/verdicts/<i>`. Nothing is computed that the store does not hold. The
items are items of the preview, so `shown_sha256` covers them. A sign-off is asked when no other request of the run
is open, so there is no item for an open request.

Units: none. Errors: `ValueError` for a stored verdict whose status is not a `VerdictStatus`; `ctx.read` errors pass.
"""

from collections.abc import Sequence
from typing import Any

from eng_contract.refs import Ref
from eng_contract.verdicts import VerdictStatus

from eng_harness.ctx import ModelHandle, Preview, PreviewItem

OUTCOME = "outcome"
COUNTS = "verdict_counts"
_OK = frozenset({VerdictStatus.PASS, VerdictStatus.NOT_APPLICABLE})


def _ref(text: str) -> Ref:
    return Ref.model_validate({"$ref": text})


def _trace(result: Ref, index: int, verdict: dict[str, Any]) -> Ref:
    """The verdict's trace, rebased onto its result when local, or the verdict's own place when it has none."""
    result_id = result.ref.partition("#")[0]
    trace = verdict.get("trace_ref")
    if trace is None:
        return _ref(f"{result_id}#/verdicts/{index}")
    text = str(trace)
    return _ref(f"{result_id}{text}" if text.startswith("#") else text)


async def sign_off_preview(
    ctx: Any,
    *,
    outputs: Sequence[tuple[str, Ref]],
    outcome: str,
    outcome_refs: Sequence[Ref] = (),
    verdict_results: Sequence[Ref] = (),
    models: Sequence[ModelHandle | str] = (),
) -> Preview:
    """The `SIGN_OFF` preview: outputs, outcome, verdict counts, then one item per exception in stored order.

    `verdict_results` are the run's stored verdict results (`verdicts.set/1` or `harness.host_design_verdicts/1`) in
    the order the journal holds their steps, each read once at `/verdicts`.

    Raises:
        ValueError: a stored verdict's status is not a `VerdictStatus`.
    """
    items = [PreviewItem(id=f"out_{n}", label=label, refs=(ref,)) for n, (label, ref) in enumerate(outputs)]
    items.append(PreviewItem(id=OUTCOME, label=outcome, refs=tuple(outcome_refs)))
    seen: list[VerdictStatus] = []  # one entry per stored verdict; counted by `list.count` below
    exceptions: list[PreviewItem] = []
    for result in verdict_results:
        for index, verdict in enumerate((await ctx.read(result, "/verdicts")).data):
            status = VerdictStatus(verdict["status"])
            seen.append(status)
            if status in _OK:
                continue
            subject = verdict["subject"]
            label = f"{subject['kind']} {subject['id']} {verdict['check_id']} {status}"
            exceptions.append(
                PreviewItem(id=f"exc_{len((*exceptions, None))}", label=label, refs=(_trace(result, index, verdict),))
            )
    counted = ", ".join(f"{status} {seen.count(status)}" for status in VerdictStatus)  # StrEnum: its own value
    items.append(PreviewItem(id=COUNTS, label=f"Verdicts by status: {counted}", refs=tuple(verdict_results)))
    return Preview(items=(*items, *exceptions), diff_ref=None, models=tuple(models))


__all__ = ["COUNTS", "OUTCOME", "sign_off_preview"]
