"""ACI applicability and host gaps in the engineer's review (spec 0013 AC18, amendments B-649, B-830).

Hand derivation (synthetic seed in conftest.py; every number below is that seed's). Rectangular concrete
columns are 500x500 mm with layout 4+4 bars of 314 mm2 and d' = 50 mm, so Ag = 250000 mm2 and
Ast = 314 * (2*4 + 2*4 - 4) = 3768 mm2, rho = 0.015072 inside 0.01..0.08 (ACI 318-14 10.6.1.1: PASS).
Basis fc = 30 MPa (>= 17, Table 19.2.1.1), fy = 420 MPa (<= 550, Table 20.2.2.4(a)), k = 1.0.
Short-column limit (6.2.5(a), 6.2.5.1(b)): k*lu/(0.30*500) <= 22, so lu = 3000 gives 20 (short) and the
Slender lu = 7000 gives 46.7 (not short, gap G-2 in both strength checks).
Maximum axial (Eq. 22.4.2.2, Table 22.4.2.1(a) tied 0.80, Table 21.2.2 tied phi 0.65):
Po = (0.85*30*(250000-3768) + 420*3768) * 0.001 = 7861.5 kN, phiPn_max = 0.65*0.80*Po = 4088 kN.
Compression rows have Pu = 800 kN (host P = -800, E3 negates), well under 4088: PASS where the
preconditions pass. Biaxial (M2 = -40, M3 = -60 on a symmetric section) keeps Mu = 60, Mu_other = 40, so
axial-flexure UNIAXIAL fails naming gap G-1 (22.4.1.1); its maximum-axial row still passes.
Tension (host P = +800, Pu = -800) fails AXIAL_COMPRESSION: G-1 in max_axial (22.4.3) and G-3 in
axial-flexure (22.4.3 with flexure). Concrete (plain compression uniaxial) passes both strength checks
and the limits check, so its code status is PASS and only CW-G1 (E8 host_design_verdict) keeps it at
NEEDS_ENGINEER. Circular is SHAPE_NOT_CHECKED plus CW-G1 with no code item. Steel is host_only (E7) with
the host ratio 0.5 below the basis limit 1.0: PASS, no not_checked, no gaps.
"""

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
    assert rows["Circular"].not_checked == ["SHAPE_NOT_CHECKED", "host_design_verdict"]
    assert rows["Concrete"].code_status is VerdictStatus.PASS
    assert rows["Concrete"].not_checked == ["host_design_verdict"]
    for name in ("Biaxial", "Slender", "Tension"):
        assert rows[name].code_status is VerdictStatus.NEEDS_ENGINEER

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
    (steel_verdict,) = host.verdicts
    assert (steel_verdict.subject.id, steel_verdict.source, steel_verdict.status) == (
        STEEL,
        VerdictSource.HOST,
        VerdictStatus.PASS,
    )
    expected_members = {(STEEL, VerdictSource.HOST, steel_verdict.check_id, steel_verdict.status)}
    rectangular = set(CONCRETE) - {"Circular"}
    for check, needs in zip(
        CHECKS,
        ({"Slender", "Tension"}, {"Biaxial", "Slender", "Tension"}, set()),
        strict=True,
    ):
        ref = calc_result(column_stand, check).ref
        assert column_stand.store.get(ref).producer.tool == "structural-codes/evaluate_batch"
        verdicts = VerdictSet.model_validate(column_stand.store.payload(ref)).verdicts
        assert {v.subject.id for v in verdicts} == rectangular
        assert {v.subject.id for v in verdicts if v.status is VerdictStatus.NEEDS_ENGINEER} == needs
        assert all(v.source is VerdictSource.CODE_PACK and v.check_id == check and v.clause for v in verdicts)
        expected_members.update((v.subject.id, v.source, v.check_id, v.status) for v in verdicts)
    assert {(m.frame_id, m.source, m.check_id, m.status) for m in summary.members} == expected_members
