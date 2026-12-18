"""Promotion and sign-off of the edit cycle (plan 0007 T9b; spec 0007 AC21, AC22)."""

from pathlib import Path
from typing import Any

from eng_harness.engine import RunStatus
from eng_harness.journal import EventType
from eng_harness.journal import _events as ev
from eng_harness.ports import ApprovalRequest, InputRequest

from .conftest import (
    CLEAN_STEEL,
    Stand,
    build_stand,
    cycle_responder,
    seed_clean,
    seed_results,
    shipped_cycle,
    unlock,
)


def _play(stand: Stand, responder: Any, **kwargs: Any) -> Any:
    return stand.play(shipped_cycle(), responder, workflow="model_edit_cycle", **kwargs)


def test_promote_and_conflict(tmp_path: Path) -> None:
    """AC21: accept runs a PROMOTION approval then ctx.promote; the backup exists and the original holds the
    accepted revision. An original changed since the copy is CONFLICT, nothing is copied, and the run escalates."""
    ok = build_stand(tmp_path / "ok")
    seed_clean(ok)
    outcome = _play(ok, cycle_responder())
    assert outcome.status is RunStatus.COMPLETED, outcome
    assert any(a.kind == "promotion" for a in ok.approvals.presented)
    assert (ok.run_dir / "backups" / ok.original.name).is_file()
    assert outcome.output is not None
    assert outcome.output.signed is True
    assert outcome.output.promoted.model_key == "m" or outcome.output.promoted.model_key == ok.original.name
    # conflict path: change the original between the promotion approval and the promote step
    bad = build_stand(tmp_path / "bad")
    seed_clean(bad)
    seen: list[str] = []

    def on_approval(stand_i: Stand, shown: ApprovalRequest) -> Any:
        if shown.kind == "promotion":
            seen.append(shown.request_id)
            stand_i.original.write_bytes(b"changed by hand after the copy")
            return stand_i.approve(shown)
        return stand_i.approve(shown)

    refused = _play(bad, cycle_responder(on_approval=on_approval))
    assert seen, "promotion was not asked"
    assert refused.status is RunStatus.NEEDS_ENGINEER, refused
    assert refused.escalation is not None
    assert "conflict" in (refused.escalation.detail or "").lower() or refused.escalation.reason in {
        "unhandled_error",
        "block_escalation",
    }
    assert bad.original.read_bytes() == b"changed by hand after the copy"


def test_sign_off_and_draft(stand: Stand) -> None:
    """AC22: after promotion a SIGN_OFF approval follows, signed_off is journaled, and run_completed.draft is
    true while any calc or rule used is draft."""
    seed_clean(stand)
    outcome = _play(stand, cycle_responder())
    assert outcome.status is RunStatus.COMPLETED, outcome
    assert any(a.kind == "sign_off" for a in stand.approvals.presented)
    signed = [e.payload for e in stand.events() if e.type is EventType.SIGNED_OFF]
    assert signed
    completed = [e.payload for e in stand.events() if isinstance(e.payload, ev.RunCompleted)]
    assert completed
    assert completed[-1].draft is True
    assert outcome.output is not None
    assert outcome.output.signed is True


def test_sign_off_exception_items(stand: Stand) -> None:
    """AC22 (amendment B-544, B-670): design verdicts that are neither PASS nor NOT_APPLICABLE in two cycles give the
    SIGN_OFF preview, after the outputs, the outcome and the verdict counts, one item `exc_<n>` per exception in
    stored order across the cycles, with the page's label text `<subject.kind> <subject.id> <check_id> <status>`; each
    exception carries the ref of its verdict (spec 0006 4.4.6 as amended by lane 22, decision 9: it had no refs); the
    run is then signed."""
    seed_clean(stand)
    seed_results(stand, design={"steel": [{**CLEAN_STEEL[0], "ratio": 1.5}]})

    def on_turn(stand_i: Stand, shown: InputRequest, n: int) -> Any:
        if n == 1:
            unlock(stand_i)
            seed_results(stand_i, design={"steel": [{**CLEAN_STEEL[0], "ratio": 1.7}]})
            return stand_i.choose(shown, "more_edits")
        return stand_i.choose(shown, "accept")

    outcome = _play(stand, cycle_responder(on_turn=on_turn))
    assert outcome.status is RunStatus.COMPLETED, outcome
    results = stand.results("harness.host_design_verdicts")
    assert len(results) == 2
    result_ids = [
        e.payload.result.ref
        for e in stand.events()
        if isinstance(e.payload, ev.StepCompleted)
        and e.payload.calc
        and e.payload.calc.id == "harness.host_design_verdicts"
        and e.payload.result is not None
    ]
    places = [
        f"{rid}#/verdicts/{i}"
        for rid, result in zip(result_ids, results, strict=True)
        for i, v in enumerate(result["verdicts"])
        if v["status"] not in ("PASS", "NOT_APPLICABLE")
    ]
    exceptions = [
        f"{v['subject']['kind']} {v['subject']['id']} {v['check_id']} {v['status']}"
        for result in results
        for v in result["verdicts"]
        if v["status"] not in ("PASS", "NOT_APPLICABLE")
    ]
    assert len(exceptions) == 2
    (request,) = {a.request_id: a for a in stand.approvals.presented if a.kind == "sign_off"}.values()
    preview: dict[str, Any] = dict(stand.store.payload(request.preview_ref))
    items = [(i["id"], i["label"], i["refs"]) for i in preview["items"]]
    assert [i for i, _, _ in items] == list(request.items)
    outputs = [i for i in items if i[0].startswith("out_")]
    assert items[: len(outputs)] == outputs
    stated, counts, *rest = items[len(outputs) :]
    assert stated[0] == "outcome"
    assert stated[1] == "Accepted after edit cycles: 2; the accepted revision is promoted over the original"
    statuses = [v["status"] for result in results for v in result["verdicts"]]
    expected = ", ".join(
        f"{s} {statuses.count(s)}" for s in ("PASS", "FAIL", "NOT_APPLICABLE", "NEEDS_ENGINEER", "ERROR")
    )
    assert counts == ("verdict_counts", f"Verdicts by status: {expected}", [{"$ref": rid} for rid in result_ids])
    assert [(i, label) for i, label, _ in rest] == [(f"exc_{n}", text) for n, text in enumerate(exceptions, 1)]
    assert [refs for _, _, refs in rest] == [[{"$ref": place}] for place in places]  # host verdicts have no trace
    assert outcome.output is not None
    assert outcome.output.signed is True
