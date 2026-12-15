"""Hand-derived IDEA StatiCa check-item mapping cases (plan 0020 T5; spec 0020 AC10, section 4.5).

Each case is written from the server shape (`CheckVerdictItem`: host `status`, host `ratio`) and the
expected contract status is derived in its comment from the rules kept from spec 0014 section 4.5:
pass needs ratio <= 1.0, fail needs ratio > 1.0, disagreements and zero-with-pass go to the engineer,
a non-finite ratio is ERROR. No expected value is read back from the code under test.
"""

from typing import Any

import pytest
from eng_contract.verdicts import VerdictStatus

from eng_harness.adapters.idea_statica_mcp import _verdicts as statica_verdicts


def _item(name: str, status: str, ratio: Any) -> dict[str, Any]:
    return {
        "source": "host",
        "check_id": None,
        "name": name,
        "code": "EN 1993",
        "subject": {"kind": "connection", "id": "guid-1", "name": "CON1", "component": name, "case": None},
        "demand": None,
        "capacity": None,
        "ratio": ratio,
        "ratio_limit": 1.0,
        "status": status,
    }


# (item, expected status, expected ratio) — derived per case in the trailing comment.
_CASES: list[tuple[dict[str, Any], VerdictStatus, float | None]] = [
    # Host PASS, ratio 0.875 <= 1.0: consistent pass stays PASS.
    (_item("Plates", "PASS", 0.875), VerdictStatus.PASS, 0.875),
    # Host PASS at the limit 1.0: ratio <= limit, still PASS.
    (_item("AtLimitPass", "PASS", 1.0), VerdictStatus.PASS, 1.0),
    # Host PASS but ratio 1.03 > 1.0: inconsistent, never a pass; the engineer decides.
    (_item("Bolts", "PASS", 1.03), VerdictStatus.NEEDS_ENGINEER, 1.03),
    # Host PASS with ratio exactly 0: the zero-with-pass case goes to the engineer.
    (_item("Buckling", "PASS", 0.0), VerdictStatus.NEEDS_ENGINEER, 0.0),
    # Host FAIL but ratio 0.8 <= 1.0: inconsistent, never upgraded to PASS and never invented FAIL.
    (_item("Welds", "FAIL", 0.8), VerdictStatus.NEEDS_ENGINEER, 0.8),
    # Host FAIL at the limit 1.0: fail needs ratio > 1.0, so this goes to the engineer.
    (_item("AtLimitFail", "FAIL", 1.0), VerdictStatus.NEEDS_ENGINEER, 1.0),
    # Host FAIL, ratio 1.12 > 1.0: consistent fail stays FAIL.
    (_item("Concrete", "FAIL", 1.12), VerdictStatus.FAIL, 1.12),
    # Host NOT_APPLICABLE keeps its ratio for the record.
    (_item("Skipped", "NOT_APPLICABLE", 0.5), VerdictStatus.NOT_APPLICABLE, 0.5),
    # Host NOT_APPLICABLE at zero: not a pass, so no zero assumption; ratio stays 0.
    (_item("SkippedZero", "NOT_APPLICABLE", 0.0), VerdictStatus.NOT_APPLICABLE, 0.0),
    # Host NOT_APPLICABLE with a negative ratio (the server's not-calculated sentinel shape):
    # a negative ratio is no ratio, so NOT_APPLICABLE with ratio None.
    (_item("SkippedNegative", "NOT_APPLICABLE", -1.0), VerdictStatus.NOT_APPLICABLE, None),
    # Host PASS with a negative ratio: unusable value, goes to the engineer with no ratio.
    (_item("Negative", "PASS", -5.0), VerdictStatus.NEEDS_ENGINEER, None),
    # Host ERROR with no ratio stays ERROR with no ratio.
    (_item("Errored", "ERROR", None), VerdictStatus.ERROR, None),
    # Host PASS with a missing ratio (the server's null-value rows): cannot verify, engineer decides.
    (_item("MissingPass", "PASS", None), VerdictStatus.NEEDS_ENGINEER, None),
    # Host FAIL with a missing ratio: cannot verify against the limit, engineer decides.
    (_item("MissingFail", "FAIL", None), VerdictStatus.NEEDS_ENGINEER, None),
    # A non-finite ratio is ERROR whatever the host flag says (spec 0014 rule kept).
    (_item("NonFinite", "PASS", float("nan")), VerdictStatus.ERROR, None),
    # A non-numeric ratio is ERROR with no ratio (never coerced).
    (_item("NonNumeric", "PASS", "not-a-number"), VerdictStatus.ERROR, None),
    # An unknown host status is never invented into PASS/FAIL: the engineer decides, ratio kept.
    (_item("UnknownStatus", "WHATEVER", 0.5), VerdictStatus.NEEDS_ENGINEER, 0.5),
]


@pytest.mark.parametrize(("item", "status", "ratio"), _CASES, ids=[c[0]["name"] for c in _CASES])
def test_mapping_cases(item: dict[str, Any], status: VerdictStatus, ratio: float | None) -> None:
    """AC10: host status wins only when consistent with ratio_limit 1.0; disagreements go to the engineer."""
    verdict = statica_verdicts.map_check(item, design_code="EN 1993", route="legacy21")
    assert verdict.source.value == "host"
    assert verdict.status is status
    assert verdict.ratio == ratio
    assert verdict.ratio_limit == 1.0
    assert verdict.code == "EN 1993"
    assert verdict.clause is None
    assert verdict.demand is None
    assert verdict.capacity is None
    assert verdict.governing is False
    assert verdict.trace_ref is None
    assert verdict.subject.kind.value == "joint"
    assert verdict.subject.id == "CON1"
    assert verdict.subject.station_mm is None
    assert verdict.subject.case is None
    assert verdict.check_id == f"idea:{statica_verdicts.slug(str(item.get('name') or ''))}"
    assert "host-native check of IDEA StatiCa; not merged with code-pack verdicts" in verdict.assumptions
    if item["status"] == "PASS" and item["ratio"] == 0.0:
        assert any("utilization is exactly zero" in a for a in verdict.assumptions)
