"""Unit test of `harness.analysis_summary` v2 message shapes (plan 0013 T11 on etabs-mcp).

The calc reads no column of a message (gap EC-G3: every message is `unclassified`), so the CSI shape
(`harness.csi_analysis_messages/1`, rows as dicts) and the etabs-mcp shape
(`harness.etabs_analysis_messages/1`, rows as lists) with the same number of rows give the same counts.
"""

from typing import Any

from eng_harness.calc import InputMeta, RefMeta, TraceBuilder
from eng_harness.calcs.edit_cycle.analysis_summary import SummaryInput, analysis_summary

_DRIFTS: dict[str, Any] = {
    "rows": [
        {
            "story": "S1",
            "case": {"case": "EQX", "case_type": "load_case", "step": None},
            "direction": "X",
            "drift_ratio": 0.004,
        }
    ]
}
_BASIS: dict[str, Any] = {
    "template": None,
    "fields": {
        "limits.drift_ratio": {
            "value": 0.01,
            "unit": "1",
            "source": "engineer:test@2026-01-01T00:00:00.000Z",
            "confirmed": True,
            "citation": None,
        }
    },
}
_REFS: dict[str, tuple[str, str]] = {
    "messages": ("res_00000000000000000000000001", "harness.csi_analysis_messages/1"),
    "drifts": ("res_00000000000000000000000002", "forces.story_drifts/1"),
    "basis": ("res_00000000000000000000000003", "basis.design_basis/1"),
}


def _meta(messages_kind: str) -> InputMeta:
    refs = dict(_REFS)
    refs["messages"] = (refs["messages"][0], messages_kind)
    return InputMeta(
        refs={
            name: RefMeta(
                result_id=result_id,
                ref=result_id,
                kind=kind,
                complete=True,
                model_id=None,
                model_revision=None,
                parents=(),
                producer_tool="csi",
            )
            for name, (result_id, kind) in refs.items()
        }
    )


def _run(messages: dict[str, Any], messages_kind: str) -> dict[str, Any]:
    inp = SummaryInput.model_validate({"messages": messages, "drifts": _DRIFTS, "basis": _BASIS})
    return analysis_summary(inp, _meta(messages_kind), TraceBuilder()).model_dump(mode="json")


def test_etabs_messages_shape_gives_the_same_counts_as_the_csi_shape() -> None:
    csi = _run({"rows": [{"message": "one"}, {"message": "two"}, {"message": "three"}]}, _REFS["messages"][1])
    etabs = _run(
        {
            "table": "Analysis Messages",
            "columns": ["Message"],
            "rows": [["one"], ["two"], ["three"]],
        },
        "harness.etabs_analysis_messages/1",
    )
    assert etabs == csi
    assert etabs["counts"] == {"error": 0, "warning": 0, "info": 0, "unclassified": 3}
    assert (etabs["has_errors"], etabs["has_unclassified"], etabs["status"]) == (False, True, "NEEDS_ENGINEER")


def test_etabs_messages_shape_with_no_rows_is_clean() -> None:
    etabs = _run(
        {"table": "Analysis Messages", "columns": ["Message"], "rows": []},
        "harness.etabs_analysis_messages/1",
    )
    assert etabs["counts"] == {"error": 0, "warning": 0, "info": 0, "unclassified": 0}
    assert etabs["status"] == "PASS"
