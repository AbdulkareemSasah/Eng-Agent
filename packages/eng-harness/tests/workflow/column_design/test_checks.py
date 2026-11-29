"""ACI applicability and host gaps in the engineer's review (spec 0013 AC18, amendment B-638 Q19)."""

from eng_contract.kinds.verdicts import VerdictSet
from eng_contract.verdicts import VerdictSource, VerdictStatus

from eng_harness.engine import RunStatus
from eng_harness.kinds.edit_cycle import HostDesignVerdicts

from .conftest import CHECKS, CONCRETE, STEEL, ColumnStand, calc_result, calc_results, review, run_columns


def test_gaps_reach_review(column_stand: ColumnStand) -> None:
    outcome = run_columns(column_stand, include_concrete=True)
    assert outcome.status is RunStatus.COMPLETED, outcome
    summary = review(column_stand)
    rows = {row.frame_id: row for row in summary.columns}
    assert set(rows) == {STEEL, *CONCRETE}
    assert set(summary.attention) == set(CONCRETE)
    assert summary.failing == []
    assert rows[STEEL].status is VerdictStatus.PASS
    assert rows[STEEL].host_status is VerdictStatus.PASS
    assert rows[STEEL].code_status is VerdictStatus.NOT_APPLICABLE
    assert rows[STEEL].not_checked == rows[STEEL].gaps == []
    assert rows["Circular"].code_status is VerdictStatus.NOT_APPLICABLE
    assert set(rows["Circular"].not_checked) == {"SHAPE_NOT_CHECKED", "host_design_verdict"}
    assert rows["Concrete"].code_status is VerdictStatus.PASS
    assert rows["Concrete"].not_checked == ["host_design_verdict"]
    for name in ("Biaxial", "Slender", "Tension"):
        assert rows[name].code_status is VerdictStatus.NEEDS_ENGINEER

    # CK §6.2 and the axial-flexure and maximum-axial clause specs.
    assert {name: set(rows[name].gaps) for name in CONCRETE} == {
        "Biaxial": {"CW-G1", "G-1"},
        "Slender": {"CW-G1", "G-2"},
        "Tension": {"CW-G1", "G-1", "G-3"},
        "Circular": {"CW-G1"},
        "Concrete": {"CW-G1"},
    }
    for name in CONCRETE:
        assert rows[name].status is VerdictStatus.NEEDS_ENGINEER
        assert rows[name].host_status is VerdictStatus.NOT_APPLICABLE
        assert "host_design_verdict" in rows[name].not_checked

    host_results = calc_results(column_stand, "harness.host_design_verdicts")
    assert host_results
    host = HostDesignVerdicts.model_validate(column_stand.store.payload(host_results[-1].ref))
    (steel,) = host.verdicts
    assert (steel.subject.id, steel.source, steel.status) == (STEEL, VerdictSource.HOST, VerdictStatus.PASS)
    expected_members = {(STEEL, VerdictSource.HOST, steel.check_id, steel.status)}
    for check, gaps in zip(CHECKS, ({"Slender", "Tension"}, {"Biaxial", "Slender", "Tension"}, set()), strict=True):
        ref = calc_result(column_stand, check).ref
        assert column_stand.store.get(ref).producer.tool == "structural-codes/evaluate_batch"
        verdicts = VerdictSet.model_validate(column_stand.store.payload(ref)).verdicts
        assert {v.subject.id for v in verdicts} == set(CONCRETE) - {"Circular"}
        assert {v.subject.id for v in verdicts if v.status is VerdictStatus.NEEDS_ENGINEER} == gaps
        assert all(v.source is VerdictSource.CODE_PACK and v.check_id == check and v.clause for v in verdicts)
        expected_members.update((v.subject.id, v.source, v.check_id, v.status) for v in verdicts)
    assert {(m.frame_id, m.source, m.check_id, m.status) for m in summary.members} == expected_members
