"""Revit-MCP error mapping table (spec 0019 §4.7, AC6)."""

from typing import Any, Literal

import pytest
from eng_contract.errors import ErrorCode, Precondition
from eng_contract.ids import FixedClock, SeededIdSource

from eng_harness.adapters._errors import ErrorReply
from eng_harness.adapters.revit._errors_mcp import RevitMcpErrorMapper, write_certainty
from eng_harness.servers import CallEffect

R, W = CallEffect.READ, CallEffect.WRITE
C = ErrorCode
Certainty = Literal["not_applied", "reconcile"] | None

# (server code, effect, payload data, contract code, retryable, certainty, details)
ROWS: list[tuple[str, CallEffect, dict[str, Any], ErrorCode, bool, Certainty, dict[str, Any]]] = [
    ("INVALID_ARGUMENT", R, {"field": "name"}, C.INVALID_ARGUMENT, False, None, {"field": "name"}),
    (
        "INVALID_ARGUMENT",
        W,
        {"field": "name", "expected": {"kind": "string"}, "received": 7},
        C.INVALID_ARGUMENT,
        False,
        "not_applied",
        {"field": "name", "expected": {"kind": "string"}, "received": 7},
    ),
    ("OUT_OF_RANGE", W, {"field": "offset"}, C.OUT_OF_RANGE, False, "not_applied", {"field": "offset"}),
    ("UNIT_MISMATCH", R, {"field": "length"}, C.UNIT_MISMATCH, False, None, {"field": "length"}),
    ("NOT_FOUND", R, {}, C.NOT_FOUND, False, None, {}),
    ("NOT_FOUND", W, {}, C.NOT_FOUND, False, "reconcile", {}),
    ("CONFLICT", R, {}, C.CONFLICT, False, None, {}),
    ("CONFLICT", W, {}, C.CONFLICT, False, "not_applied", {}),
    (
        "PRECONDITION_FAILED",
        W,
        {"precondition": "local_workspace"},
        C.PRECONDITION_FAILED,
        False,
        "not_applied",
        {"precondition": Precondition.local_workspace},
    ),
    (
        "PRECONDITION_FAILED",
        W,
        {"precondition": "document_open"},
        C.PRECONDITION_FAILED,
        False,
        "not_applied",
        {"precondition": Precondition.model_open},
    ),
    (
        "PRECONDITION_FAILED",
        W,
        {"precondition": "document_writable"},
        C.HOST_ERROR,
        False,
        "not_applied",
        {"host_code": "document_writable"},
    ),
    (
        "PRECONDITION_FAILED",
        W,
        {"precondition": "view_active"},
        C.HOST_ERROR,
        False,
        "not_applied",
        {"host_code": "view_active"},
    ),
    (
        "PRECONDITION_FAILED",
        W,
        {"precondition": "elements_editable"},
        C.HOST_ERROR,
        False,
        "not_applied",
        {"host_code": "elements_editable"},
    ),
    (
        "PRECONDITION_FAILED",
        W,
        {"precondition": "path_allowed"},
        C.HOST_ERROR,
        False,
        "not_applied",
        {"host_code": "path_allowed"},
    ),
    ("PRECONDITION_FAILED", W, {}, C.INTERNAL, False, "not_applied", {"incident_id": "generated"}),
    (
        "PRECONDITION_FAILED",
        W,
        {"precondition": "bogus"},
        C.INTERNAL,
        False,
        "not_applied",
        {"incident_id": "generated"},
    ),
    (
        "CONFIRMATION_REQUIRED",
        W,
        {"host_code": "DECLINED_IN_HOST"},
        C.CONFIRMATION_REQUIRED,
        False,
        "not_applied",
        {"message": "declined in Revit"},
    ),
    ("CONFIRMATION_REQUIRED", W, {}, C.CONFIRMATION_REQUIRED, False, "not_applied", {}),
    ("LIMIT_EXCEEDED", R, {"hint": "narrow the page"}, C.LIMIT_EXCEEDED, False, None, {"hint": "narrow the page"}),
    ("HOST_NOT_CONNECTED", W, {}, C.HOST_NOT_CONNECTED, True, "not_applied", {}),
    ("HOST_BUSY", W, {"host_code": "MODAL_DIALOG"}, C.HOST_BUSY, True, "not_applied", {"host_code": "MODAL_DIALOG"}),
    ("HOST_LOCKED", W, {}, C.HOST_LOCKED, False, "not_applied", {}),
    ("TIMEOUT_NO_EFFECT", R, {}, C.TIMEOUT_NO_EFFECT, True, None, {}),
    ("TIMEOUT_NO_EFFECT", W, {}, C.TIMEOUT_NO_EFFECT, True, "not_applied", {}),
    (
        "TIMEOUT_UNKNOWN_OUTCOME",
        R,
        {"op_id": "server-op"},
        C.TIMEOUT_UNKNOWN_OUTCOME,
        False,
        None,
        {"op_id": "server-op"},
    ),
    (
        "TIMEOUT_UNKNOWN_OUTCOME",
        W,
        {"op_id": "server-op"},
        C.TIMEOUT_UNKNOWN_OUTCOME,
        False,
        "reconcile",
        {"op_id": "server-op"},
    ),
    ("NOT_SUPPORTED_BY_VERSION", W, {}, C.NOT_SUPPORTED_BY_VERSION, False, "not_applied", {}),
    (
        "HOST_ERROR",
        R,
        {"host_code": "E42", "host_messages": ["Revit failed"]},
        C.HOST_ERROR,
        False,
        None,
        {"host_code": "E42", "host_messages": ["Revit failed"]},
    ),
    (
        "HOST_ERROR",
        W,
        {"host_code": "E42", "host_messages": ["Revit failed"], "incident_id": "inc-1"},
        C.HOST_ERROR,
        False,
        "reconcile",
        {"host_code": "E42", "host_messages": ["Revit failed"], "incident_id": "inc-1"},
    ),
    (
        "INTERNAL",
        W,
        {"host_code": "E42", "host_messages": ["failure"], "incident_id": "inc-2"},
        C.INTERNAL,
        False,
        "reconcile",
        {"host_code": "E42", "host_messages": ["failure"], "incident_id": "inc-2"},
    ),
    (
        "INTERNAL",
        R,
        {"host_code": "E42", "host_messages": ["failure"], "incident_id": "inc-3"},
        C.INTERNAL,
        False,
        None,
        {"host_code": "E42", "host_messages": ["failure"], "incident_id": "inc-3"},
    ),
    ("FUTURE_CODE", R, {}, C.INTERNAL, False, None, {"incident_id": "generated"}),
    ("FUTURE_CODE", W, {}, C.INTERNAL, False, "reconcile", {"incident_id": "generated"}),
]


@pytest.mark.parametrize(("code", "effect", "data", "want", "retryable", "certainty", "details"), ROWS)
def test_mapping_table(
    code: str,
    effect: CallEffect,
    data: dict[str, Any],
    want: ErrorCode,
    retryable: bool,
    certainty: Certainty,
    details: dict[str, Any],
) -> None:
    mapper = RevitMcpErrorMapper(SeededIdSource(b"revit-mcp-errors", FixedClock(1_767_225_600_000, 1)))
    detail = mapper.map(
        ErrorReply(code=code, message="original server message", data=data),
        effect=effect,
        tool="revit_set_element_type",
        op_id="op-763",
    )
    assert detail.code is want
    assert detail.retryable is retryable
    assert write_certainty(detail, effect=effect) == certainty
    assert detail.field == details.get("field")
    assert detail.expected == details.get("expected")
    assert detail.received == details.get("received")
    assert detail.precondition == details.get("precondition")
    assert detail.hint == details.get("hint")
    expected_host_code = None if want is C.INTERNAL else details.get("host_code")
    assert detail.host_code == expected_host_code
    assert (detail.incident_id is not None) is (want is C.INTERNAL)
    if details.get("incident_id"):
        if want is C.INTERNAL:
            if details["incident_id"] == "generated":
                assert detail.incident_id
            else:
                assert detail.incident_id == details["incident_id"]
        else:
            assert f"incident_id={details['incident_id']}" in detail.message
    if details.get("op_id"):
        assert detail.op_id == details["op_id"]
    if "message" in details:
        assert detail.message == "declined in Revit"
    if "host_messages" in details:
        assert all(message in detail.message for message in details["host_messages"])
    assert "original server message" in detail.message or (
        code == "CONFIRMATION_REQUIRED" and data.get("host_code") == "DECLINED_IN_HOST"
    )
