"""IDEA StatiCa reply parsing (plan 0020 T5; spec 0020 section 4.5, AC10 positive shape).

Reply fixtures are written from the server output models at the pinned commit
(`idea-statica-mcp@5c154b5:src/idea_statica_mcp/tools/core.py`, `file.py`, `read.py`, `results.py`):
paths reduce to base names, free texts cut at 500, kernel messages verbatim, and any other shape is
`HOST_ERROR` (`UNEXPECTED_REPLY`), never a bare validation error.
"""

import json
from typing import Any

import pytest
from eng_contract.errors import ContractError, ErrorCode

from eng_harness.adapters.idea_statica_mcp._replies import (
    TEXT_LIMIT,
    ParsedReply,
    cut_text,
    data_of,
    parse_check_results,
    parse_idea_reply,
    parse_loads,
    parse_project,
    parse_status,
    reduce_paths,
)

PROVENANCE = {
    "tool": "idea-statica-mcp/idea_get_model_status",
    "tool_version": "test",
    "host": {"program": "IDEA StatiCa Connection", "backend": "rest", "project_path": r"C:\work\proj.ideaCon"},
    "started_at": "2026-01-01T00:00:00Z",
    "duration_ms": 3,
}

STATUS_DATA = {
    "is_open": True,
    "original_path": r"C:\work\models\proj.ideaCon",
    "working_copy_path": "/workspace/ws/proj.ideaCon",
    "dirty": True,
    "analysis_current": False,
    "backend": "rest",
    "version": "24.1",
    "model_id": "mdl_01ARZ3NDEKTSV4RRFFQ69G5FAV",
    "model_revision": 2,
    "outside_change_detected": False,
}


def _result(body: Any, *, is_error: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": json.dumps(body)}], "isError": is_error}


def _envelope(data: Any, **overrides: Any) -> dict[str, Any]:
    body = {
        "ok": True,
        "kind": "idea.model_status/1",
        "summary": {"is_open": True},
        "data": data,
        "complete": True,
        "warnings": [],
        "provenance": PROVENANCE,
    }
    return {**body, **overrides}


def test_parse_envelope_and_status() -> None:
    """The positive shape: envelope fields parse, paths reduce to base names, status validates."""
    parsed = parse_idea_reply(_result(_envelope(STATUS_DATA)))
    assert isinstance(parsed, ParsedReply)
    assert parsed.kind == "idea.model_status/1"
    assert parsed.complete is True
    assert parsed.warnings == ()
    status = parse_status(data_of(parsed))
    assert status.is_open is True
    assert status.model_revision == 2
    assert status.original_path == "proj.ideaCon"
    assert status.working_copy_path == "proj.ideaCon"
    assert parsed.body["provenance"]["host"]["project_path"] == "proj.ideaCon"


def test_envelope_warnings_and_incomplete() -> None:
    body = _envelope(
        STATUS_DATA,
        complete=False,
        warnings=[{"code": "PARTIAL_DATA", "message": "x" * 900}],
    )
    parsed = parse_idea_reply(_result(body))
    assert parsed.complete is False
    assert len(parsed.warnings) == 1
    assert parsed.warnings[0].code == "PARTIAL_DATA"
    assert len(parsed.warnings[0].message) == TEXT_LIMIT


@pytest.mark.parametrize(
    "body",
    [
        {"ok": False, "error": {"code": "INTERNAL", "message": "m"}},
        {"ok": True, "data": {}},  # no kind/summary
        {"kind": "idea.x/1", "summary": {}},  # no ok
        {"ok": True, "kind": "idea.x/1", "summary": [], "data": {}},
        {"ok": True, "kind": "idea.x/1", "summary": {}, "data": [1]},
        {"ok": True, "kind": "idea.x/1", "summary": {}, "data": {}, "complete": "yes"},
        {"ok": True, "kind": "idea.x/1", "summary": {}, "data": {}, "warnings": [{"code": "X"}]},
        "not json",
    ],
)
def test_bad_envelopes_are_unexpected_reply(body: Any) -> None:
    with pytest.raises(ContractError) as caught:
        parse_idea_reply(_result(body, is_error=isinstance(body, dict) and body.get("ok") is False))
    assert caught.value.detail.code is ErrorCode.HOST_ERROR
    assert caught.value.detail.host_code == "UNEXPECTED_REPLY"
    assert caught.value.detail.retryable is False


def test_data_of_none_is_unexpected_reply() -> None:
    parsed = parse_idea_reply(_result(_envelope(None)))
    with pytest.raises(ContractError) as caught:
        data_of(parsed)
    assert caught.value.detail.host_code == "UNEXPECTED_REPLY"


def test_text_cut_and_path_reduction() -> None:
    assert cut_text("x" * 900) == "x" * TEXT_LIMIT
    assert cut_text("short") == "short"
    assert reduce_paths(r"D:\a\b\c.ideaCon") == "c.ideaCon"
    assert reduce_paths("/a/b/c.ideaCon") == "c.ideaCon"
    assert reduce_paths("relative/name") == "relative/name"
    assert reduce_paths({"p": r"C:\x\y.ideaCon", "n": 1}) == {"p": "y.ideaCon", "n": 1}


def test_parse_project() -> None:
    project = parse_project(
        {
            "model_id": "mdl_1",
            "model_revision": 0,
            "original_path": r"C:\work\proj.ideaCon",
            "working_copy_path": r"C:\ws\proj.ideaCon",
            "project_name": "proj",
            "design_code": "EN 1993",
            "connections": [
                {"id": 1, "identifier": "guid-1", "name": "CON1", "description": "d"},
                {"id": 2, "identifier": "guid-2", "name": "CON2", "description": ""},
            ],
            "dirty": False,
            "analysis_current": False,
        }
    )
    assert project.original_path == "proj.ideaCon"
    assert [c.identifier for c in project.connections] == ["guid-1", "guid-2"]
    assert project.design_code == "EN 1993"


def test_parse_loads_canonical_segments() -> None:
    page = parse_loads(
        {
            "items": [
                {
                    "name": "LC1",
                    "id": 7,
                    "active": True,
                    "segments": [
                        {
                            "member_id": 11,
                            "position": 0,
                            "nx_kN": 1.5,
                            "vy_kN": 0,  # an int JSON number is a canonical quantity too
                            "vz_kN": -2.5,
                            "mx_kNm": 0.0,
                            "my_kNm": 3.25,
                            "mz_kNm": 0.0,
                        }
                    ],
                    "connection_id": "guid-1",
                    "connection_name": "CON1",
                    "segment_count": 1,
                }
            ],
            "total": 1,
            "offset": 0,
            "limit": 200,
            "has_more": False,
        }
    )
    assert page.has_more is False
    segment = page.items[0].segments[0]
    assert (segment.member_id, segment.position, segment.nx_kn, segment.vy_kn) == (11, 0, 1.5, 0.0)
    assert page.items[0].connection_name == "CON1"


def test_parse_check_results_kernel_verbatim() -> None:
    long_message = "kernel says: " + "y" * 900
    results = parse_check_results(
        {
            "items": [
                {
                    "source": "host",
                    "check_id": "CHK1",
                    "name": "Plates",
                    "code": "EN 1993",
                    "subject": {
                        "kind": "connection",
                        "id": "guid-1",
                        "name": "CON1",
                        "component": "Plate",
                        "case": "LC1",
                    },
                    "demand": {"value": 150.0, "unit": "%"},
                    "capacity": {"value": 100.0, "unit": "%"},
                    "ratio": 1.5,
                    "ratio_limit": 1.0,
                    "status": "FAIL",
                }
            ],
            "connections": [
                {
                    "identifier": "guid-1",
                    "name": "CON1",
                    "calculated": True,
                    "passed": False,
                    "bolts": [],
                    "plates": [{"name": "P1"}],
                    "welds": [],
                    "kernel_messages": [
                        {"connection_id": "guid-1", "code": "K1", "severity": "error", "message": long_message}
                    ],
                }
            ],
            "kernel_messages": [
                {"connection_id": "guid-1", "code": "K1", "severity": "error", "message": long_message}
            ],
        }
    )
    assert results.items[0].ratio == 1.5
    assert results.items[0].status == "FAIL"
    assert results.connections[0].kernel_messages[0].message == long_message  # verbatim, never cut
    assert results.kernel_messages[0].message == long_message


@pytest.mark.parametrize(
    ("parser", "payload"),
    [
        (parse_status, {**STATUS_DATA, "dirty": "yes"}),
        (parse_status, {k: v for k, v in STATUS_DATA.items() if k != "backend"}),
        (parse_project, {"model_id": "m"}),
        (parse_loads, {"items": [], "total": 0, "offset": 0, "limit": 0, "has_more": False}),
        (parse_check_results, {"items": [], "connections": [], "kernel_messages": [{"code": "x"}]}),
        (parse_check_results, {"items": [{"name": "x"}], "connections": [], "kernel_messages": []}),
    ],
)
def test_bad_payloads_are_unexpected_reply(parser: Any, payload: dict[str, Any]) -> None:
    with pytest.raises(ContractError) as caught:
        parser(payload)
    assert caught.value.detail.code is ErrorCode.HOST_ERROR
    assert caught.value.detail.host_code == "UNEXPECTED_REPLY"
