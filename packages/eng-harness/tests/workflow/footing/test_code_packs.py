"""The SBC overlay run of the footing workflow (spec 0010 AC5)."""

from pathlib import Path
from typing import Any, cast

from eng_harness.block import WorkflowDef

from .conftest import etabs_stand, play_flow
from .test_block import initial
from .test_workflow import accept_all, flow, output_of


def test_sbc_all_need_engineer(tmp_path: Path) -> None:
    """AC5: under sbc304_2018 every check verdict is NEEDS_ENGINEER, footings close with their initial size."""
    from eng_harness._calc._code_packs import SBC_CHECK_IDS

    assert isinstance(flow(), WorkflowDef)
    assert len(SBC_CHECK_IDS) == 6
    stand, model = etabs_stand(tmp_path, basis={"design.code_pack": ("sbc304_2018", None)})
    stand.extra_allowed = tuple(SBC_CHECK_IDS)
    outcome = play_flow(stand, flow(), model, responder=accept_all)
    out = output_of(outcome)
    assert out.rounds == 1
    assert [step.name for step in stand.steps("decide_many")] == []
    assert [step.name for step in stand.steps("decide") if step.name != "footing_review"] == []
    assert out.schedule is not None
    scheduled = cast(list[dict[str, Any]], stand.store.payload(out.schedule.ref)["footings"])
    rows = {row["design"]["id"]: row["design"] for row in scheduled}
    assert set(rows) == {"J1"}
    lx, ly, h, s = initial(stand.basis)
    assert (rows["J1"]["Lx_mm"], rows["J1"]["Ly_mm"], rows["J1"]["h_mm"], rows["J1"]["s_mm"]) == (lx, ly, h, s)
    statuses = {
        verdict["status"]
        for ref in out.verdict_sets
        for verdict in cast(list[dict[str, Any]], stand.store.payload(ref.ref)["verdicts"])
    }
    assert statuses == {"NEEDS_ENGINEER"}
    assert {closure.id: closure.status for closure in out.closures} == {"J1": "NEEDS_ENGINEER"}
