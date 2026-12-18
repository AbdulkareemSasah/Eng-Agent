"""Batched member decisions against the etabs-mcp fake process (spec 0013 AC19, WS step 13, plan 0013 T12).

Scenario (synthetic seed in conftest.py; derivation in test_cycle.py): Failing and Failing2 both fail the axial
check at ConcSq (code status FAIL), but every concrete column is NEEDS_ENGINEER by CW-G1 (Q19, R2), so the rule
`cm.fail_matched` (column status FAIL) answers none of them: Concrete (no proposal), Failing (650 mm, matched by
ConcBig) and Failing2 (700 mm, no model section) all reach the engineer on one batched screen. The engineer
chooses `change_section` for Failing2 anyway; the change set refuses it with CW-G3 and no item.
"""

from eng_harness.engine import RunStatus
from eng_harness.journal import _events as ev

from .conftest import (
    BIG_SECTION,
    FAILING,
    FAILING2,
    LAYOUT,
    LAYOUT_BIG,
    ColumnStand,
    DesignScript,
    rect_proposal,
    run_design,
)


def _frame_section(stand: ColumnStand, frame_id: str) -> str:
    for row in stand.model()["frames"]:
        if row["name"] == frame_id:
            return str(row["section"])
    raise AssertionError(frame_id)


def test_one_batched_screen(column_stand: ColumnStand) -> None:
    """AC19: unresolved members share one screen; a change_section without a match is refused CW-G3."""
    outcome = run_design(
        column_stand,
        DesignScript(
            frames=[FAILING, FAILING2, "Concrete"],
            layouts=[LAYOUT, LAYOUT_BIG],
            turns=["revise", "accept"],
            proposals=[[rect_proposal(FAILING, 650.0), rect_proposal(FAILING2, 700.0)]],
            # All three calls in review order: Concrete (no proposal), Failing (matched), Failing2 (no section).
            member_choices=[["keep", "change_section", "change_section"]],
        ),
    )
    assert outcome.status is RunStatus.COMPLETED, outcome
    assert outcome.output is not None

    made = [
        event.payload
        for event in column_stand.events()
        if isinstance(event.payload, ev.DecisionMade) and event.payload.point == "column_design_member_action"
    ]
    assert [(row.choice, row.decided_by.startswith("engineer:")) for row in made] == [
        ("keep", True),
        ("change_section", True),
        ("change_section", True),
    ]
    # One batched screen: all three engineer choices share one batch request id.
    assert made[0].request_id is not None
    assert made[0].request_id == made[1].request_id == made[2].request_id
    titles = [
        event.payload.title
        for event in column_stand.events()
        if isinstance(event.payload, ev.InputRequested) and event.payload.title == "3 decisions"
    ]
    assert len(titles) == 1

    (generated,) = column_stand.results("harness.column_change_set")
    assert generated["items"] == [{"id": FAILING, "kind": "frame_section", "frames": [FAILING], "section": BIG_SECTION}]
    assert generated["issues"] == [{"frame_id": FAILING2, "code": "NOT_IMPLEMENTED", "gap": "CW-G3"}]
    assert _frame_section(column_stand, FAILING) == BIG_SECTION
    assert _frame_section(column_stand, FAILING2) == "ConcSq"
    # The fake records the port's dry run and the real write of the one item: two calls.
    assert len(column_stand.calls("etabs_assign_frame_sections")) == 2
