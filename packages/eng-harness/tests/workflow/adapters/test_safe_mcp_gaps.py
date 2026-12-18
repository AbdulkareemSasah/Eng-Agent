"""SAFE gap registry on the fake (plan 0017 T3; spec 0017 AC22, section 11).

Every gap G1 to G9 raises `NotImplementedGap` naming its gap id before anything is sent: host slab
design, punching output, views, F2K import, tendon loads, design strips, the FE result extras, the
read extras, and the two process gaps. The adapter import is inside the test so a missing module
fails the test.
"""

from pathlib import Path

import pytest

from eng_harness.errors import HarnessCode, NotImplementedGap

from . import _safe_mcp_case as case


def test_gaps_not_implemented(control: Path) -> None:
    """AC22: every gap raises `NotImplementedGap` with its gap id and nothing is sent."""
    from eng_harness.adapters.safe_mcp import _gaps as gaps

    sent = len(case.safe_calls(control))
    for step in (
        "slab_design",
        "design_results",
        "views",
        "f2k_import",
        "tendon_loads",
        "design_strips",
        "fe_results",
        "read_extras",
    ):
        with pytest.raises(NotImplementedGap) as refused:
            gaps.refuse_step(step)
        assert refused.value.code is HarnessCode.NOT_IMPLEMENTED
        assert refused.value.evidence == (gaps.STEP_GAPS[step],)
    for gap_id in ("G1", "G2", "G3", "G4", "G5", "G6", "G7", "G8", "G9"):
        with pytest.raises(NotImplementedGap) as refused:
            gaps.raise_gap(gap_id)
        assert refused.value.code is HarnessCode.NOT_IMPLEMENTED
        assert refused.value.evidence == (gap_id,)
    assert len(case.safe_calls(control)) == sent  # nothing was sent for any gap


def test_gap_step_wiring_covers_every_gap() -> None:
    """Every gap id is raised by a step or directly; every step names a known gap."""
    from eng_harness.adapters.safe_mcp import _gaps as gaps

    assert set(gaps.GAPS) == {"G1", "G2", "G3", "G4", "G5", "G6", "G7", "G8", "G9"}
    assert set(gaps.STEP_GAPS.values()) <= set(gaps.GAPS)
    assert set(gaps.STEP_GAPS) == {
        "slab_design",
        "design_results",
        "views",
        "f2k_import",
        "tendon_loads",
        "design_strips",
        "fe_results",
        "read_extras",
    }


def test_unknown_gap_and_step() -> None:
    """An unknown gap id or step is a `KeyError`: gaps are a closed registry, never a message."""
    from eng_harness.adapters.safe_mcp import _gaps as gaps

    with pytest.raises(KeyError):
        gaps.raise_gap("G10")
    with pytest.raises(KeyError):
        gaps.refuse_step("run_analysis")
