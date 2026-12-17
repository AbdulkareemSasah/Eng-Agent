"""Review cycles against the etabs-mcp fake process (spec 0013 AC15-AC17, AC20, AC22; WS steps 1-15, B-830).

Hand derivation of the failing-column scenario (synthetic seed in conftest.py): Failing is ConcSq 500x500 mm
with the usual layout (4+4 tied bars of 314 mm2, d' = 50 mm), so Ag = 250000 mm2 and Ast = 3768 mm2. Its one
ULS row has host P = -5500 kN, so Pu = 5500 kN (E3), M3 = 60 kNm, M2 = 0, lu = 3000 mm, k = 1.0, fc = 30 MPa,
fy = 420 MPa. Maximum axial (Eq. 22.4.2.2; tied alpha = 0.80, phi = 0.65): Po = (0.85*30*(250000-3768) +
420*3768) * 0.001 = 7861.5 kN and phi*Pn,max = 0.65*0.80*Po = 4088 kN < 5500 kN: FAIL at 500x500. At ConcBig
650x650 (Ag = 422500 mm2, same layout): Po = (25.5*(422500-3768) + 420*3768) * 0.001 = 12260 kN and
phi*Pn,max = 6375 kN > 5500 kN: PASS. Slenderness: k*lu/(0.30*h) = 3000/150 = 20 <= 22 at 500 mm (and smaller
at 650 mm), so neither strength check stops at gap G-2. The column still carries CW-G1 (E8), so its column
status stays NEEDS_ENGINEER; the passing is the member transition FAIL -> PASS in the review changes.
"""

import json
from typing import Any

from eng_contract.verdicts import VerdictStatus

from eng_harness.engine import RunStatus
from eng_harness.journal import _events as ev
from eng_harness.kinds.column_design import ColumnReview

from .conftest import (
    BIG_SECTION,
    CHECKS,
    FAILING,
    LAYOUT,
    LAYOUT_BIG,
    STEEL,
    STEEL_RATIO,
    ColumnStand,
    DesignScript,
    calc_result,
    calc_results,
    hand_assign,
    hand_define_and_assign,
    rect_proposal,
    review,
    run_columns,
    run_design,
)

_TRACKED = {
    "etabs_read_model_state",
    "harness.model_diff",
    "harness.column_select",
    "etabs_run_analysis",
    "etabs_run_design",
    "etabs_get_frame_forces",
    "harness.host_design_verdicts",
    "harness.column_demands",
    "harness.column_review",
}


def test_review_only_cycle(column_stand: ColumnStand) -> None:
    outcome = run_columns(column_stand, include_concrete=False)
    assert outcome.status is RunStatus.COMPLETED, outcome
    assert outcome.output is not None
    output = outcome.output.model_dump(mode="json")
    assert output["signed"] is True
    assert output["cycles"] == 1
    # Q20 as amended by T12: the completed run returns the stored design record, not null any more.
    assert isinstance(output["record"], dict)
    record = column_stand.store.payload(output["record"]["$ref"])
    assert record["changed"] == []
    assert record["fingerprint"] == output["accepted_revision"]["fingerprint"]
    assert record["file_sha256"] == output["accepted_revision"]["file_sha256"]
    review_result = calc_result(column_stand, "harness.column_review")
    assert {"$ref": review_result.ref} in output["summaries"]

    summary = review(column_stand)
    (steel,) = summary.columns
    assert (steel.frame_id, steel.status, steel.host_status, steel.code_status) == (
        STEEL,
        VerdictStatus.PASS,
        VerdictStatus.PASS,
        VerdictStatus.NOT_APPLICABLE,
    )
    assert steel.not_checked == steel.gaps == summary.failing == summary.attention == []
    assert steel.governing is not None
    assert steel.governing.ratio == STEEL_RATIO
    host_results = calc_results(column_stand, "harness.host_design_verdicts")
    assert host_results
    assert any(steel.governing.ref == f"{result.ref}#/verdicts/0" for result in host_results)
    assert all(not column_stand.results(check) for check in CHECKS)  # steel is host-only (CW-G5)

    milestones: list[str] = []
    for event in column_stand.events():
        row = event.payload
        if isinstance(row, ev.RunHeader):
            assert row.servers
            milestones.append(row.workflow)
        elif isinstance(row, ev.ModelSaved) and row.role in {"working_copy", "pre_analysis", "promoted"}:
            milestones.append(row.role)
        elif isinstance(row, ev.InputRequested) and row.kind == "block":
            milestones.append("ask")
        elif isinstance(row, ev.StepStarted):
            if row.name in _TRACKED:
                milestones.append(row.name)
            if row.kind == "tool":
                assert not row.name.startswith(("etabs_assign", "etabs_define", "etabs_delete")), row
        elif isinstance(row, ev.DecisionMade) and row.point.endswith("engineer_turn"):
            assert row.point == "column_design_engineer_turn"
            assert row.choice == "accept"
            assert row.decided_by.startswith("engineer:")
            milestones.append(row.point)
        elif isinstance(row, ev.ApprovalRequested):
            milestones.append(row.kind)
        elif isinstance(row, ev.SignedOff):
            milestones.append("signed_off")
        elif isinstance(row, ev.RunCompleted):
            assert row.draft is True

    assert milestones[0] == "column_design"
    asks = [i for i, name in enumerate(milestones) if name == "ask"]
    assert len(asks) == 2  # scope and layouts (step 2), before any read
    assert asks[-1] < milestones.index("etabs_read_model_state")
    assert milestones.index("working_copy") < milestones.index("pre_analysis")
    assert milestones.index("harness.model_diff") < milestones.index("harness.column_select")
    assert milestones.index("pre_analysis") < milestones.index("etabs_run_analysis")
    assert milestones.index("etabs_run_analysis") < milestones.index("etabs_run_design")
    design_idx = milestones.index("etabs_run_design")
    review_idx = milestones.index("harness.column_review")
    middle = milestones[design_idx + 1 : review_idx]
    assert "harness.host_design_verdicts" in middle
    assert "etabs_get_frame_forces" in middle
    assert "harness.column_demands" in middle
    assert middle.index("etabs_get_frame_forces") < middle.index("harness.column_demands")
    # T12 adds the acceptance read for the design record between the turn and promotion.
    assert milestones[review_idx:] == [
        "harness.column_review",
        "column_design_engineer_turn",
        "etabs_read_model_state",
        "promotion",
        "promoted",
        "sign_off",
        "signed_off",
    ]


def _frame_section(stand: ColumnStand, frame_id: str) -> str:
    """The section the fake currently holds for one frame."""
    for row in stand.model()["frames"]:
        if row["name"] == frame_id:
            return str(row["section"])
    raise AssertionError(frame_id)


def _reviews(stand: ColumnStand) -> list[ColumnReview]:
    return [ColumnReview.model_validate(payload) for payload in stand.results("harness.column_review")]


def test_revise_applies_section(column_stand: ColumnStand) -> None:
    """AC16: a matched proposal is approved, written and read back PASS; the next review shows the member passing."""
    outcome = run_design(
        column_stand,
        DesignScript(
            frames=[FAILING],
            layouts=[LAYOUT, LAYOUT_BIG],
            turns=["revise", "accept"],
            proposals=[[rect_proposal(FAILING, 650.0)]],
            # The column status is NEEDS_ENGINEER (CW-G1, Q19), so no rule answers the member action.
            member_choices=[["change_section"]],
        ),
    )
    assert outcome.status is RunStatus.COMPLETED, outcome
    assert outcome.output is not None
    output = outcome.output.model_dump(mode="json")
    assert output["cycles"] == 2
    assert output["record"] is not None

    (generated,) = column_stand.results("harness.column_change_set")
    assert generated["items"] == [{"id": FAILING, "kind": "frame_section", "frames": [FAILING], "section": BIG_SECTION}]
    assert generated["issues"] == []
    assert _frame_section(column_stand, FAILING) == BIG_SECTION
    # The fake records the port's dry run and the real write of the one item: two calls.
    assert len(column_stand.calls("etabs_assign_frame_sections")) == 2
    readbacks = column_stand.results("harness.readback_check")
    assert readbacks[-1]["status"] == "PASS"

    first, second = _reviews(column_stand)
    (row,) = first.columns
    # Code FAIL under the CW-G1 column status NEEDS_ENGINEER (Q19).
    assert (row.frame_id, row.status, row.code_status) == (FAILING, VerdictStatus.NEEDS_ENGINEER, VerdictStatus.FAIL)
    newly = {(change.frame_id, change.source.value, change.check_id) for change in second.changes.newly_passing}
    assert (FAILING, "code_pack", "aci318_14.22_4_2_1.max_axial_strength") in newly


def test_missing_section_then_hand_edit(column_stand: ColumnStand) -> None:
    """AC17: no matching section writes nothing and shows CW-G3; the hand-defined section then matches."""
    outcome = run_design(
        column_stand,
        DesignScript(
            frames=[FAILING],
            layouts=[LAYOUT, LAYOUT_BIG],
            turns=["revise", "hand_edit", "revise", "accept"],
            proposals=[[rect_proposal(FAILING, 700.0)], [rect_proposal(FAILING, 700.0)]],
            # Cycle 1: FAIL without a match reaches the engineer. Cycle 3: the hand-assigned column is
            # NEEDS_ENGINEER (CW-G1) with a match, which no rule answers either.
            member_choices=[["change_section"], ["change_section"]],
            on_hand_edit=lambda stand: hand_define_and_assign(stand, FAILING, "Conc700", 700.0),
        ),
    )
    assert outcome.status is RunStatus.COMPLETED, outcome
    assert outcome.output is not None
    assert outcome.output.model_dump(mode="json")["cycles"] == 4

    first_set, second_set = column_stand.results("harness.column_change_set")
    assert first_set["items"] == []
    assert first_set["issues"] == [{"frame_id": FAILING, "code": "NOT_IMPLEMENTED", "gap": "CW-G3"}]
    assert second_set["items"] == [{"id": FAILING, "kind": "frame_section", "frames": [FAILING], "section": "Conc700"}]
    assert second_set["issues"] == []
    # One assign in the whole run (the fake's dry run plus the real write): the matched cycle only;
    # the CW-G3 cycle wrote nothing.
    assert len(column_stand.calls("etabs_assign_frame_sections")) == 2
    assert _frame_section(column_stand, FAILING) == "Conc700"

    diffs = column_stand.results("harness.model_diff")
    shown = json.dumps(diffs[2]["changes"])
    assert FAILING in shown
    assert "Conc700" in shown


def test_hand_edit_kept_and_flagged(column_stand: ColumnStand) -> None:
    """AC20: a hand edit between cycles is in the diff, warns in the check and rides the approval preview."""
    outcome = run_design(
        column_stand,
        DesignScript(
            frames=[FAILING],
            layouts=[LAYOUT, LAYOUT_BIG],
            turns=["hand_edit", "revise", "accept"],
            proposals=[[rect_proposal(FAILING, 650.0)]],
            member_choices=[["change_section"]],
            on_hand_edit=lambda stand: hand_assign(stand, FAILING, BIG_SECTION),
        ),
    )
    assert outcome.status is RunStatus.COMPLETED, outcome
    assert outcome.output is not None

    diffs = calc_results(column_stand, "harness.model_diff")
    second_diff = column_stand.store.payload(diffs[1].ref)
    assert FAILING in json.dumps(second_diff["changes"])

    checks = column_stand.results("harness.change_set_check")
    assert any(issue["code"] == "CONFLICTS_WITH_ENGINEER_CHANGE" for payload in checks for issue in payload["issues"])
    previews = [
        column_stand.store.payload(event.payload.preview_ref)
        for event in column_stand.events()
        if isinstance(event.payload, ev.ApprovalRequested) and event.payload.kind == "change_set"
    ]
    assert {"$ref": diffs[1].ref} in [preview["diff_ref"] for preview in previews]
    # The hand edit is kept: the apply writes the same section back and read-back passes.
    assert _frame_section(column_stand, FAILING) == BIG_SECTION
    assert column_stand.results("harness.readback_check")[-1]["status"] == "PASS"


def test_design_record(column_stand: ColumnStand) -> None:
    """AC22: the accepted, promoted run stores the record before `finish`, with the changed frame and refs."""
    outcome = run_design(
        column_stand,
        DesignScript(
            frames=[FAILING],
            layouts=[LAYOUT, LAYOUT_BIG],
            turns=["revise", "accept"],
            proposals=[[rect_proposal(FAILING, 650.0)]],
            member_choices=[["change_section"]],
        ),
    )
    assert outcome.status is RunStatus.COMPLETED, outcome
    assert outcome.output is not None
    output = outcome.output.model_dump(mode="json")
    record_ref = str(output["record"]["$ref"])
    assert column_stand.store.get(record_ref).kind == "harness.column_design_record/1"
    record: dict[str, Any] = column_stand.store.payload(record_ref)
    assert record["fingerprint"] == output["accepted_revision"]["fingerprint"]
    assert record["fingerprint"].startswith("fp1:")
    assert record["file_sha256"] == output["accepted_revision"]["file_sha256"]
    assert len(record["file_sha256"]) == 64
    assert record["revision"] == _snapshot_name(column_stand)
    assert record["changed"] == [{"frame_id": FAILING, "from_section": "ConcSq", "to_section": BIG_SECTION}]
    assert record["selection"] == calc_results(column_stand, "harness.column_select")[-1].ref
    assert record["review"] == calc_results(column_stand, "harness.column_review")[-1].ref

    events = column_stand.events()
    record_at = next(
        index
        for index, event in enumerate(events)
        if isinstance(event.payload, ev.StepStarted) and event.payload.name == "harness.column_design_record"
    )
    signoff_at = next(
        index
        for index, event in enumerate(events)
        if isinstance(event.payload, ev.ApprovalRequested) and event.payload.kind == "sign_off"
    )
    assert record_at < signoff_at


def test_sign_off_shows_the_outcome_and_the_verdict_counts(column_stand: ColumnStand) -> None:
    """Lane 22, decision 9 (spec 0006 4.4.6): the ETABS stage signs off through the edit cycle's `finish`, so its
    preview holds the outputs, the outcome and the counts of the run's stored design verdicts."""
    outcome = run_design(
        column_stand,
        DesignScript(
            frames=[FAILING],
            layouts=[LAYOUT, LAYOUT_BIG],
            turns=["revise", "accept"],
            proposals=[[rect_proposal(FAILING, 650.0)]],
            member_choices=[["change_section"]],
        ),
    )
    assert outcome.status is RunStatus.COMPLETED, outcome
    (requested,) = [
        event.payload
        for event in column_stand.events()
        if isinstance(event.payload, ev.ApprovalRequested) and event.payload.kind == "sign_off"
    ]
    preview: dict[str, Any] = dict(column_stand.store.payload(requested.preview_ref))
    items = {item["id"]: item for item in preview["items"]}
    assert [key for key in items if key.startswith("out_")] == ["out_0", "out_1", "out_2"]
    assert (
        items["outcome"]["label"]
        == "Accepted after edit cycles: 2; the accepted revision is promoted over the original"
    )
    verdicts = calc_results(column_stand, "harness.host_design_verdicts")
    assert items["verdict_counts"]["refs"] == [{"$ref": result.ref} for result in verdicts]
    statuses = [v["status"] for result in verdicts for v in column_stand.store.payload(result.ref)["verdicts"]]
    counted = ", ".join(
        f"{s} {statuses.count(s)}" for s in ("PASS", "FAIL", "NOT_APPLICABLE", "NEEDS_ENGINEER", "ERROR")
    )
    assert items["verdict_counts"]["label"] == f"Verdicts by status: {counted}"
    exceptions = [key for key in items if key.startswith("exc_")]
    assert len(exceptions) == sum(status not in ("PASS", "NOT_APPLICABLE") for status in statuses)
    assert all(len(items[key]["refs"]) == 1 for key in exceptions)


def _snapshot_name(stand: ColumnStand) -> str:
    """The saved_file name of the last snapshot save in the journal (the acceptance snapshot)."""
    paths = {
        event.path
        for event in stand.events()
        if isinstance(event.payload, ev.StepStarted) and event.payload.name == "etabs_save_model"
    }
    name: str | None = None
    for event in stand.events():
        row = event.payload
        if isinstance(row, ev.StepCompleted) and event.path in paths and row.result is not None:
            saved = row.result.summary.get("saved_file")
            if isinstance(saved, dict):
                name = str(saved["name"])
    assert name is not None, "no snapshot save in the journal"
    return name
