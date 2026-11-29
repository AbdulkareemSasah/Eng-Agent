"""Unit tests of `harness.column_review` version 2 (plan 0013 T10b; spec 0013 AC8, section 4.4.3 R2 and R5).

Every expected value is derived by hand from the rules; the inputs are synthetic.
"""

from typing import Any

from eng_contract.verdicts import VerdictStatus

from eng_harness.calc import InputMeta, RefMeta, TraceBuilder
from eng_harness.calcs.column_design.column_review import ReviewInput, column_review

MAX_AXIAL = "aci318_14.22_4_2_1.max_axial_strength"
AXIAL_FLEXURE = "aci318_14.22_4_1_1.axial_flexure_uniaxial"
REINF = "aci318_14.10_6_1_1.longitudinal_reinforcement_limits"
HOST_STEEL = "host.steel_design_ratio"
SHA = "a" * 64
SRC = "engineer:trial@2026-11-01T00:00:00.000Z"
KINDS = {
    "selection": "harness.column_selection/1",
    "host": "harness.host_design_verdicts/1",
    "max_axial_strength": "verdicts.set/1",
    "axial_flexure_uniaxial": "verdicts.set/1",
    "longitudinal_reinforcement_limits": "verdicts.set/1",
    "items": "harness.column_check_items/1",
    "basis": "basis.design_basis/1",
}


def _header(calc_id: str) -> dict[str, Any]:
    return {
        "calc": {"id": calc_id, "version": 1, "content_sha256": SHA, "status": "draft"},
        "draft": True,
        "trace": {
            "calc_id": calc_id,
            "calc_version": "1",
            "content_sha256": SHA,
            "inputs": [],
            "constants": [],
            "steps": [],
            "outputs": [],
        },
    }


def _counts(verdicts: list[dict[str, Any]]) -> dict[str, int]:
    return {s.value: sum(1 for v in verdicts if v["status"] == s.value) for s in VerdictStatus}


def _column(frame_id: str, material: str = "C30", section: str = "C40", shape: str = "rectangular") -> dict[str, Any]:
    return {
        "frame_id": frame_id,
        "section": section,
        "shape": shape,
        "material": material,
        "story": "L1",
        "length_mm": 3000.0,
    }


def _selection(*columns: dict[str, Any]) -> dict[str, Any]:
    return _header("harness.column_select") | {"status": "PASS", "columns": list(columns), "excluded": [], "issues": []}


def _host(verdicts: list[dict[str, Any]]) -> dict[str, Any]:
    return _header("harness.host_design_verdicts") | {
        "verdicts": verdicts,
        "traces": [],
        "counts": _counts(verdicts),
    }


def _verdict(
    check_id: str,
    frame_id: str,
    status: str,
    ratio: float | None = None,
    *,
    source: str = "code_pack",
    unit: str = "kN",
    station: float | None = 0.0,
    case: str = "ULS1",
    trace_ref: str | None = None,
) -> dict[str, Any]:
    code_pack = source == "code_pack"
    verdict: dict[str, Any] = {
        "source": source,
        "check_id": check_id,
        "code": "ACI 318-14" if code_pack else "host_steel_design",
        "clause": "22.4.2.1" if code_pack else None,
        "subject": {"kind": "frame", "id": frame_id, "station_mm": station, "case": case},
        "demand": None,
        "capacity": None,
        "ratio": ratio,
        "ratio_limit": 1.0,
        "status": status,
        "governing": False,
        "trace_ref": trace_ref,
        "assumptions": [],
    }
    if code_pack and status in ("PASS", "FAIL") and ratio is not None:
        verdict["demand"] = {"value": ratio * 1000.0, "unit": unit}
        verdict["capacity"] = {"value": 1000.0, "unit": unit}
    return verdict


def _trace(check_id: str, messages: list[str] | None = None) -> dict[str, Any]:
    return {
        "calc_id": check_id,
        "calc_version": "0.1.0",
        "content_sha256": SHA,
        "inputs": [],
        "constants": [],
        "steps": [],
        "outputs": [],
        "messages": messages or [],
    }


def _verdict_set(verdicts: list[dict[str, Any]], traces: list[dict[str, Any]]) -> dict[str, Any]:
    return {"verdicts": verdicts, "traces": traces, "counts": _counts(verdicts), "draft": True}


def _items(
    not_checked: list[dict[str, Any]] | None = None, host_only: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    body = _header("harness.column_demands") | {
        "items": {MAX_AXIAL: [], AXIAL_FLEXURE: [], REINF: []},
        "not_checked": not_checked or [],
    }
    if host_only:
        body["host_only"] = host_only
    return body


def _basis(top_n: int = 5) -> dict[str, Any]:
    return {
        "template": None,
        "fields": {
            "report.top_n": {"value": top_n, "unit": None, "source": SRC, "confirmed": True, "citation": None}
        },
    }


def _run(data: dict[str, Any]) -> dict[str, Any]:
    names = [name for name in KINDS if data.get(name) is not None]
    meta = InputMeta(
        refs={
            name: RefMeta(
                result_id=f"res_01KRV{'0' * 20}{idx}",
                ref=f"res_01KRV{'0' * 20}{idx}",
                kind=KINDS[name],
                complete=True,
                model_id=None,
                model_revision=None,
                parents=(),
                producer_tool="fixture_tool",
            )
            for idx, name in enumerate(names, 1)
        }
    )
    inp = ReviewInput.model_validate(data)
    return column_review(inp, meta, TraceBuilder()).model_dump(mode="json")


def _row(out: dict[str, Any], frame_id: str) -> dict[str, Any]:
    return next(row for row in out["columns"] if row["frame_id"] == frame_id)


def test_code_pack_gap_ids_reach_row() -> None:
    """AC8, R5 (amendment B-649): the G-<n> tokens of the trace messages of NEEDS_ENGINEER code verdicts reach gaps.

    Two message forms: a raised gap `G-4 (clause): reason` and a precondition message naming `gap G-1` in its text.
    Hand derivation: traces 0 and 1 belong to the two NEEDS_ENGINEER verdicts of C1 and give G-4 and G-1; CW-G1 is not a
    G-<n> token; the PASS verdict of C1 (trace 2) and the verdict of a column not selected do not count.
    """
    verdicts = [
        _verdict(AXIAL_FLEXURE, "C1", "NEEDS_ENGINEER", unit="kN.m", station=0.0, case="ULS1", trace_ref="#/traces/0"),
        _verdict(AXIAL_FLEXURE, "C1", "NEEDS_ENGINEER", unit="kN.m", station=3000.0, case="ULS2", trace_ref="#/traces/1"),
        _verdict(AXIAL_FLEXURE, "C1", "PASS", 0.5, unit="kN.m", station=0.0, case="ULS1", trace_ref="#/traces/2"),
        _verdict(AXIAL_FLEXURE, "C9", "NEEDS_ENGINEER", unit="kN.m", station=0.0, case="ULS1", trace_ref="#/traces/3"),
    ]
    traces = [
        _trace(AXIAL_FLEXURE, ["G-4 (22.4.1.1): slenderness effects are not checked; CW-G1 is a host gap"]),
        _trace(AXIAL_FLEXURE, ["UNIAXIAL (22.4.1.1): Mu_other_kNm must be zero; biaxial bending is gap G-1"]),
        _trace(AXIAL_FLEXURE, ["G-9 (22.4.1.1): stated on a PASS verdict, so not a gap of the row"]),
        _trace(AXIAL_FLEXURE, ["G-7 (22.4.1.1): a column that is not selected"]),
    ]
    out = _run(
        {
            "selection": _selection(_column("C1")),
            "host": _host([]),
            "axial_flexure_uniaxial": _verdict_set(verdicts, traces),
            "items": _items(),
            "basis": _basis(),
        }
    )
    row = _row(out, "C1")
    assert row["gaps"] == ["G-1", "G-4"]
    assert row["status"] == "NEEDS_ENGINEER"
    assert row["not_checked"] == []


def test_host_design_verdict_gap_needs_engineer() -> None:
    """AC8, R2 and R5 (amendment B-649): a concrete column with a host_design_verdict not_checked entry is
    NEEDS_ENGINEER with gap CW-G1, even when its code check passes; it has no host member and no host ratio."""
    out = _run(
        {
            "selection": _selection(_column("C1")),
            "host": _host([]),
            "max_axial_strength": _verdict_set(
                [_verdict(MAX_AXIAL, "C1", "PASS", 0.3, trace_ref="#/traces/0")], [_trace(MAX_AXIAL)]
            ),
            "items": _items(not_checked=[{"frame_id": "C1", "code": "host_design_verdict", "gap": "CW-G1"}]),
            "basis": _basis(),
        }
    )
    row = _row(out, "C1")
    assert row["status"] == "NEEDS_ENGINEER"
    assert row["code_status"] == "PASS"
    assert row["host_status"] == "NOT_APPLICABLE"
    assert row["not_checked"] == ["host_design_verdict"]
    assert row["gaps"] == ["CW-G1"]
    assert [m for m in out["members"] if m["source"] == "host"] == []


def test_host_only_column_status_from_host() -> None:
    """AC8, R2 (amendment B-649): a steel column in items.host_only has the status of its host members only.

    C1 has a host PASS (0.4): status PASS, not_checked and gaps empty. C2 has no host verdict: no member, NEEDS_ENGINEER.
    """
    out = _run(
        {
            "selection": _selection(
                _column("C1", material="S355", section="SR40"),
                _column("C2", material="S355", section="SC50", shape="circular"),
            ),
            "host": _host([_verdict(HOST_STEEL, "C1", "PASS", 0.4, source="host", station=None)]),
            "items": _items(
                host_only=[
                    {"frame_id": "C1", "code": "MATERIAL_NOT_CONCRETE", "material_type": "steel"},
                    {"frame_id": "C2", "code": "MATERIAL_NOT_CONCRETE", "material_type": "steel"},
                ]
            ),
            "basis": _basis(),
        }
    )
    first = _row(out, "C1")
    assert (first["status"], first["host_status"], first["code_status"]) == ("PASS", "PASS", "NOT_APPLICABLE")
    assert (first["not_checked"], first["gaps"]) == ([], [])
    second = _row(out, "C2")
    assert second["status"] == "NEEDS_ENGINEER"
    assert (second["not_checked"], second["gaps"]) == ([], [])
    assert out["attention"] == ["C2"]
