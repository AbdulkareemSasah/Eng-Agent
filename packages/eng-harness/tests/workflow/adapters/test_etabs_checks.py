"""ETABS check_model code mapping (plan 0016 T4; spec 0016 AC10, §4.4).

Workflow tests drive the synthetic etabs-mcp fake as a real process through the harness session of
`test_etabs_state` (same launcher, same config helper); the mapping-table tests call the mapper
directly so every code row is pinned without a server.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.issues import CheckModelSummary, Severity
from eng_contract.verdicts import SubjectKind

from eng_harness.servers import CallEffect, ServerManager

from .test_etabs_state import _etabs_config, _run


def _seed_issues() -> dict[str, Any]:
    """A model that trips seven check codes: three errors, four warnings."""
    return {
        "model_open": True,
        "model_path": "C:\\models\\état.EDB",
        "model_id": "mdl_check",
        "model_revision": 3,
        "units": "kN_m_C",
        "units_verified": False,
        "mass_sources": [],
        "analysis_messages": [{"severity": "warning", "message": "lateral drift exceeds the limit"}],
        "joints": [
            {
                "name": "J1",
                "x_mm": 0.0,
                "y_mm": 0.0,
                "z_mm": 0.0,
                "label": "",
                "story": "",
                "restraint": [True] * 6,
            },
            {
                "name": "J2",
                "x_mm": 6000.0,
                "y_mm": 0.0,
                "z_mm": 0.0,
                "label": "",
                "story": "",
                "restraint": [False] * 6,
            },
            {
                "name": "J9",
                "x_mm": 9000.0,
                "y_mm": 9000.0,
                "z_mm": 9000.0,
                "label": "",
                "story": "",
                "restraint": [False] * 6,
            },
        ],
        "frames": [
            {
                "name": "F1",
                "point1": "J1",
                "point2": "J2",
                "section": "",
                "label": "",
                "story": "",
                "design_orientation": "Beam",
            }
        ],
        "load_combos": [
            {"name": "BAD", "type": "linear_add", "items": [{"kind": "case", "name": "Nope", "factor": 1.0}]}
        ],
    }


def test_check_model_issues(tmp_path: Path) -> None:
    """AC10: every §4.4 code maps to its harness kind with no tolerance; the summary validates."""
    control = tmp_path / "control.json"
    config = _etabs_config(tmp_path, control, _seed_issues())

    async def body(manager: ServerManager) -> None:
        from eng_harness.adapters.etabs_mcp._checks import check_issues

        result = await manager.call("etabs_mcp", "main", "etabs_check_model", {}, CallEffect.READ)
        assert not result.is_error
        summary, issues = check_issues(result.model_dump(by_alias=True))
        assert [(issue.code, issue.severity, issue.subject.kind, issue.subject.id) for issue in issues] == [
            ("SECTION_UNDEFINED", Severity.ERROR, SubjectKind.FRAME, "F1"),
            ("JOINT_UNCONNECTED", Severity.WARNING, SubjectKind.JOINT, "J9"),
            ("COMBO_REFERENCE_MISSING", Severity.ERROR, SubjectKind.LOAD_COMBINATION, "BAD"),
            ("MASS_SOURCE_MISSING", Severity.WARNING, SubjectKind.MODEL, "mdl_check"),
            ("ANALYSIS_WARNING", Severity.WARNING, SubjectKind.MODEL, "0"),
            ("UNIT_STATE_UNKNOWN", Severity.ERROR, SubjectKind.MODEL, "mdl_check"),
            ("MODEL_PATH_NOT_ASCII", Severity.WARNING, SubjectKind.MODEL, "mdl_check"),
        ]
        assert summary == CheckModelSummary(errors=3, warnings=4, infos=0, clean=False)

    _run(tmp_path, config, body)

    clean = dict(_seed_issues())
    clean.update(
        {
            "model_path": "C:\\models\\clean.EDB",
            "units_verified": True,
            "mass_sources": ["MSSSRC1"],
            "analysis_messages": [],
            "joints": [row for row in _seed_issues()["joints"] if row["name"] != "J9"],
            "frames": [{**_seed_issues()["frames"][0], "section": "S1"}],
            "load_combos": [],
        }
    )

    async def clean_body(manager: ServerManager) -> None:
        from eng_harness.adapters.etabs_mcp._checks import check_issues

        result = await manager.call("etabs_mcp", "main", "etabs_check_model", {}, CallEffect.READ)
        assert not result.is_error
        summary, issues = check_issues(result.model_dump(by_alias=True))
        assert issues == []
        assert summary == CheckModelSummary(errors=0, warnings=0, infos=0, clean=True)

    _run(tmp_path, _etabs_config(tmp_path, control, clean), clean_body)


def _body(code: str, severity: str = "error", kind: str = "frame", subject: str = "F1") -> dict[str, Any]:
    """A minimal check_model envelope body with one issue of `code`."""
    return {
        "ok": True,
        "kind": "etabs.model_check/1",
        "summary": {"errors": 1, "warnings": 0, "infos": 0, "clean": False},
        "data": {
            "issues": [
                {
                    "severity": severity,
                    "code": code,
                    "subject": {"kind": kind, "id": subject},
                    "message": f"{code} on {subject}.",
                }
            ]
        },
        "complete": True,
        "warnings": [],
        "provenance": {},
    }


def _dump(body: dict[str, Any]) -> dict[str, Any]:
    """The MCP result shape the mapper reads: one JSON text block plus structured content."""
    text = json.dumps(body)
    return {"content": [{"type": "text", "text": text}], "structuredContent": body, "isError": False}


def test_check_code_table() -> None:
    """Every §4.4 code maps to its harness kind; the three 0002 twins remap, the rest pass through."""
    from eng_harness.adapters.etabs_mcp._checks import check_issues

    cases = [
        ("FRAME_WITHOUT_SECTION", "SECTION_UNDEFINED"),
        ("AREA_WITHOUT_SECTION", "SECTION_UNDEFINED"),
        ("COMBINATION_MISSING_REFERENCE", "COMBO_REFERENCE_MISSING"),
        ("JOINT_UNCONNECTED", "JOINT_UNCONNECTED"),
        ("JOINT_DUPLICATE", "JOINT_DUPLICATE"),
        ("FRAME_DUPLICATE", "FRAME_DUPLICATE"),
        ("FRAME_ZERO_LENGTH", "FRAME_ZERO_LENGTH"),
        ("FRAME_END_NEAR_MISS", "FRAME_END_NEAR_MISS"),
        ("STRUCTURE_WITHOUT_RESTRAINTS", "STRUCTURE_WITHOUT_RESTRAINTS"),
        ("MASS_SOURCE_MISSING", "MASS_SOURCE_MISSING"),
        ("AREA_OUTSIDE_STORY", "AREA_OUTSIDE_STORY"),
        ("ANALYSIS_WARNING", "ANALYSIS_WARNING"),
        ("ANALYSIS_INSTABILITY", "ANALYSIS_INSTABILITY"),
        ("UNIT_STATE_UNKNOWN", "UNIT_STATE_UNKNOWN"),
        ("MODEL_PATH_NOT_ASCII", "MODEL_PATH_NOT_ASCII"),
    ]
    for server_code, harness_code in cases:
        _, issues = check_issues(_dump(_body(server_code)))
        assert [(issue.code, issue.severity) for issue in issues] == [(harness_code, Severity.ERROR)]

    _, warnings = check_issues(
        _dump(
            {
                **_body("JOINT_UNCONNECTED", severity="warning", kind="joint", subject="J1"),
                "summary": {"errors": 0, "warnings": 1, "infos": 0, "clean": False},
            }
        )
    )
    assert [(issue.code, issue.severity, issue.subject.kind) for issue in warnings] == [
        ("JOINT_UNCONNECTED", Severity.WARNING, SubjectKind.JOINT)
    ]
    _, infos = check_issues(
        _dump(
            {
                **_body("STRUCTURE_WITHOUT_RESTRAINTS", severity="info", kind="model", subject="m"),
                "summary": {"errors": 0, "warnings": 0, "infos": 1, "clean": True},
            }
        )
    )
    assert [(issue.code, issue.severity) for issue in infos] == [("STRUCTURE_WITHOUT_RESTRAINTS", Severity.INFO)]


def test_check_analysis_subject_is_the_model() -> None:
    """The server's `analysis` subject has no SubjectKind twin, so it maps to the model."""
    from eng_harness.adapters.etabs_mcp._checks import check_issues

    _, issues = check_issues(
        _dump(
            {
                **_body("ANALYSIS_INSTABILITY", kind="analysis", subject="2"),
                "summary": {"errors": 1, "warnings": 0, "infos": 0, "clean": False},
            }
        )
    )
    assert [(issue.subject.kind, issue.subject.id) for issue in issues] == [(SubjectKind.MODEL, "2")]


def test_parse_rejects_malformed_envelope() -> None:
    """A success reply with a non-object summary is UNEXPECTED_REPLY, never a bare error."""
    from eng_harness.adapters.etabs_mcp._replies import parse_etabs_reply

    with pytest.raises(ContractError) as caught:
        parse_etabs_reply(_dump({**_body("FRAME_ZERO_LENGTH"), "summary": ["errors"]}))
    assert caught.value.detail.code is ErrorCode.HOST_ERROR


def test_check_rejects_bad_rows() -> None:
    """An unknown severity or subject kind, a miscounted summary, or a missing issues list is UNEXPECTED_REPLY."""
    from eng_harness.adapters.etabs_mcp._checks import check_issues

    with pytest.raises(ContractError) as severity_caught:
        check_issues(_dump(_body("FRAME_ZERO_LENGTH", severity="fatal")))
    assert severity_caught.value.detail.code is ErrorCode.HOST_ERROR

    with pytest.raises(ContractError) as kind_caught:
        check_issues(_dump(_body("FRAME_ZERO_LENGTH", kind="tendon")))
    assert kind_caught.value.detail.code is ErrorCode.HOST_ERROR

    mismatch = _body("FRAME_ZERO_LENGTH")
    mismatch["summary"] = {"errors": 0, "warnings": 0, "infos": 0, "clean": True}
    with pytest.raises(ContractError) as summary_caught:
        check_issues(_dump(mismatch))
    assert summary_caught.value.detail.code is ErrorCode.HOST_ERROR

    for bad in ({"ok": True}, {"ok": True, "data": {}}, {"ok": True, "data": {"issues": [{"code": "X"}]}}):
        with pytest.raises(ContractError) as shape_caught:
            check_issues(_dump({**_body("FRAME_ZERO_LENGTH"), **bad, "data": bad.get("data", {})}))
        assert shape_caught.value.detail.code is ErrorCode.HOST_ERROR

    base = _body("FRAME_ZERO_LENGTH")
    for malformed in (
        {**base, "data": {"issues": "oops"}},
        {**base, "data": {"issues": ["oops"]}},
        {**base, "summary": None},
    ):
        with pytest.raises(ContractError) as malformed_caught:
            check_issues(_dump(malformed))
        assert malformed_caught.value.detail.code is ErrorCode.HOST_ERROR
