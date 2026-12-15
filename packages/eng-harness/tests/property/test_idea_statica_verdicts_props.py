"""Property: the IDEA StatiCa host-verdict mapping never upgrades a host FAIL (plan 0020 T5; spec 0020 AC10)."""

from eng_contract.verdicts import VerdictStatus
from hypothesis import given, settings
from hypothesis import strategies as st

from eng_harness.adapters.idea_statica_mcp import _verdicts as statica_verdicts

_finite = st.floats(min_value=-1e6, max_value=1e6, allow_nan=False, allow_infinity=False)
_names = st.text(min_size=0, max_size=40)


@settings(derandomize=True, max_examples=200, deadline=None)
@given(ratio=_finite, name=_names)
def test_no_status_upgrade(ratio: float, name: str) -> None:
    """AC10: when the host reports FAIL, the adapter never emits PASS, at any finite ratio."""
    item = {
        "source": "host",
        "check_id": None,
        "name": name,
        "code": "EN 1993",
        "subject": {"kind": "connection", "id": "guid-1", "name": "CON1", "component": name, "case": None},
        "demand": None,
        "capacity": None,
        "ratio": ratio,
        "ratio_limit": 1.0,
        "status": "FAIL",
    }
    verdict = statica_verdicts.map_check(item, design_code="EN 1993", route="legacy21")
    assert verdict.status is not VerdictStatus.PASS
    assert verdict.source.value == "host"
    if verdict.status is VerdictStatus.FAIL:
        # A kept FAIL is always consistent with the limit: ratio > 1.0 (Verdict enforces it too).
        assert verdict.ratio is not None
        assert verdict.ratio > 1.0
