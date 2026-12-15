"""Review-only run against the etabs-mcp fake process (spec 0013 AC15, WS steps 1-10 and 15, B-830)."""

from eng_contract.verdicts import VerdictStatus

from eng_harness.engine import RunStatus
from eng_harness.journal import _events as ev

from .conftest import CHECKS, STEEL, STEEL_RATIO, ColumnStand, calc_result, calc_results, review, run_columns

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
    assert output["record"] is None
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
    assert milestones[review_idx:] == [
        "harness.column_review",
        "column_design_engineer_turn",
        "promotion",
        "promoted",
        "sign_off",
        "signed_off",
    ]
