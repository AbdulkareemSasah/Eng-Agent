"""The idea-statica-mcp error table (plan 0020 T4; spec 0020 section 4.8, AC14).

Expected values are the rows of the spec table written out here, not read back from the code under test: each
row names the server code, its precondition or reply fields, and the contract code, `retryable` (the rule of
eng-contract 04 section 8.1), and the host fields. Server vocabulary and `ErrorDetail` fields are those of
`idea-statica-mcp@5c154b5:src/idea_statica_mcp/kinds/envelope.py`.
"""

import json as _json
from typing import Any

import pytest
from eng_contract.errors import ErrorCode, Precondition
from eng_contract.ids import FixedClock, SeededIdSource

from eng_harness.adapters._errors import ErrorReply
from eng_harness.adapters.idea_statica_mcp._errors import (
    IDEA_STATICA_ERROR_TABLE,
    SERVER_ERROR_CODES,
    IdeaStaticaErrorMapper,
    parse_idea_statica_error_reply,
)
from eng_harness.servers import CallEffect

R, W = CallEffect.READ, CallEffect.WRITE
C = ErrorCode
# (server code, reply data, effect, contract code, retryable, host_code, host_method)
ROWS: list[tuple[str | None, dict[str, Any], CallEffect, ErrorCode, bool, Any, Any]] = [
    ("INVALID_ARGUMENT", {"field": "connection_id"}, R, C.INVALID_ARGUMENT, False, None, None),
    ("INVALID_ARGUMENT", {"field": "items"}, W, C.INVALID_ARGUMENT, False, None, None),
    ("OUT_OF_RANGE", {}, R, C.OUT_OF_RANGE, False, None, None),
    ("UNIT_MISMATCH", {}, W, C.UNIT_MISMATCH, False, None, None),
    ("NOT_FOUND", {"field": "connection_id"}, R, C.NOT_FOUND, False, None, None),
    ("NOT_FOUND", {"hint": "Enable the toolset first."}, W, C.NOT_FOUND, False, None, None),
    ("CONFLICT", {"op_id": "srv-op"}, W, C.CONFLICT, False, None, None),
    ("CONFIRMATION_REQUIRED", {"field": "confirm"}, W, C.CONFIRMATION_REQUIRED, False, None, None),
    ("LIMIT_EXCEEDED", {"field": "items"}, R, C.LIMIT_EXCEEDED, False, None, None),
    ("HOST_NOT_CONNECTED", {}, R, C.HOST_NOT_CONNECTED, True, None, None),
    ("HOST_BUSY", {"host_code": "B1", "host_method": "calculate"}, R, C.HOST_BUSY, True, "B1", "calculate"),
    ("HOST_WEDGED", {"host_method": "calculate"}, R, C.HOST_WEDGED, True, None, None),
    ("HOST_LOCKED", {}, W, C.HOST_LOCKED, False, None, None),
    ("HOST_ERROR", {"host_code": "E42", "host_method": "calculate"}, R, C.HOST_ERROR, False, "E42", "calculate"),
    ("HOST_ERROR", {}, W, C.HOST_ERROR, False, None, None),
    ("TIMEOUT_NO_EFFECT", {"host_method": "calculate"}, R, C.TIMEOUT_NO_EFFECT, True, None, None),
    ("TIMEOUT_NO_EFFECT", {}, W, C.TIMEOUT_NO_EFFECT, True, None, None),
    ("TIMEOUT_UNKNOWN_OUTCOME", {"op_id": "srv-op"}, W, C.TIMEOUT_UNKNOWN_OUTCOME, False, None, None),
    ("TIMEOUT_UNKNOWN_OUTCOME", {}, W, C.TIMEOUT_UNKNOWN_OUTCOME, False, None, None),
    ("NOT_SUPPORTED_BY_VERSION", {"hint": "Not on 21.x."}, R, C.NOT_SUPPORTED_BY_VERSION, False, None, None),
    ("INTERNAL", {}, R, C.INTERNAL, False, None, None),
    ("PRECONDITION_FAILED", {"precondition": "model_open"}, R, C.PRECONDITION_FAILED, False, None, None),
    ("PRECONDITION_FAILED", {"precondition": "analysis_current"}, R, C.PRECONDITION_FAILED, False, None, None),
    ("PRECONDITION_FAILED", {"precondition": "local_workspace"}, W, C.PRECONDITION_FAILED, False, None, None),
    ("PRECONDITION_FAILED", {"precondition": "model_saved"}, R, C.PRECONDITION_FAILED, False, None, None),
    ("PRECONDITION_FAILED", {"precondition": "units_verified"}, R, C.PRECONDITION_FAILED, False, None, None),
    ("PRECONDITION_FAILED", {"precondition": "license_seat"}, R, C.HOST_NOT_CONNECTED, True, None, None),
    ("PRECONDITION_FAILED", {"precondition": "bogus"}, R, C.INTERNAL, False, None, None),
    ("PRECONDITION_FAILED", {}, W, C.INTERNAL, False, None, None),
    ("BOGUS_CODE", {}, R, C.INTERNAL, False, None, None),
    (None, {}, W, C.INTERNAL, False, None, None),
]


def _mapper() -> IdeaStaticaErrorMapper:
    return IdeaStaticaErrorMapper(SeededIdSource(b"errors", FixedClock(1_767_225_600_000, 1)))


@pytest.mark.parametrize(("code", "data", "effect", "want", "retryable", "host_code", "host_method"), ROWS)
def test_mapping_table(
    code: str | None,
    data: dict[str, Any],
    effect: CallEffect,
    want: ErrorCode,
    retryable: bool,
    host_code: Any,
    host_method: Any,
) -> None:
    """One case per spec 4.8 row and per passing server code: contract code, retryable and host fields hold."""
    reply = ErrorReply(code=code, message="original text", data=data)
    detail = _mapper().map(reply, effect=effect, tool="idea_x", op_id="op-9")
    assert detail.code is want
    assert detail.retryable is retryable
    assert (detail.host_code, detail.host_method) == (host_code, host_method)
    assert (code or "no code") in detail.message
    assert "original text" in detail.message
    assert (detail.incident_id is not None) is (want is C.INTERNAL)
    if want is C.TIMEOUT_UNKNOWN_OUTCOME:
        assert detail.op_id == data.get("op_id", "op-9")
    elif want is C.CONFLICT:
        assert detail.op_id == "srv-op"
    else:
        assert detail.op_id is None
    if want is C.PRECONDITION_FAILED:
        assert detail.precondition is Precondition[str(data["precondition"])]
    if code == "PRECONDITION_FAILED" and data.get("precondition") == "license_seat":
        assert detail.precondition is None
        assert detail.hint is not None
        assert "seat" in detail.hint.lower()
    if "field" in data and want is not C.INTERNAL:
        assert detail.field == data["field"]


def test_every_server_code_is_mapped() -> None:
    """The table decides every code of the server vocabulary except `PRECONDITION_FAILED`, which the mapper
    branches on the precondition (envelope.py `ErrorCode`)."""
    vocabulary = {
        "INVALID_ARGUMENT",
        "OUT_OF_RANGE",
        "UNIT_MISMATCH",
        "NOT_FOUND",
        "CONFLICT",
        "PRECONDITION_FAILED",
        "CONFIRMATION_REQUIRED",
        "LIMIT_EXCEEDED",
        "HOST_NOT_CONNECTED",
        "HOST_BUSY",
        "HOST_WEDGED",
        "HOST_LOCKED",
        "HOST_ERROR",
        "TIMEOUT_NO_EFFECT",
        "TIMEOUT_UNKNOWN_OUTCOME",
        "NOT_SUPPORTED_BY_VERSION",
        "INTERNAL",
    }
    assert vocabulary == SERVER_ERROR_CODES
    assert set(IDEA_STATICA_ERROR_TABLE) == vocabulary - {"PRECONDITION_FAILED"}
    assert all(IDEA_STATICA_ERROR_TABLE[name] is ErrorCode[name] for name in IDEA_STATICA_ERROR_TABLE)


def test_license_seat_hint_from_message() -> None:
    """A seat refusal on the legacy route arrives as `HOST_NOT_CONNECTED`; the seat hint is named (section 4.9)."""
    reply = ErrorReply(code="HOST_NOT_CONNECTED", message="IDEA StatiCa license seat refused.", data={})
    detail = _mapper().map(reply, effect=R, tool="idea_open_project", op_id="op-1")
    assert detail.code is C.HOST_NOT_CONNECTED
    assert detail.retryable is True
    assert detail.hint is not None
    assert "seat" in detail.hint.lower()


def test_invalid_field_is_dropped() -> None:
    """A field that is no contract `FieldPath` is dropped, never raised on."""
    reply = ErrorReply(code="INVALID_ARGUMENT", message="m", data={"field": "not a path!"})
    assert _mapper().map(reply, effect=R, tool="idea_x", op_id="op-1").field is None


def test_long_messages_and_host_fields_are_bounded() -> None:
    reply = ErrorReply(code="HOST_ERROR", message="m" * 3000, data={"host_code": "x" * 300, "host_method": "y" * 300})
    capped = _mapper().map(reply, effect=R, tool="idea_x", op_id="op-9")
    assert capped.message == f"HOST_ERROR: {'m' * 3000}"[:1990]
    assert (capped.host_code, capped.host_method) == ("x" * 200, "y" * 200)


def _text_result(payload: Any, *, is_error: bool = True) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": _json.dumps(payload)}], "isError": is_error}


def test_parse_envelope_error() -> None:
    """The failure envelope unwraps to its code, message and `ErrorDetail` fields (envelope.py:113-128)."""
    error = {
        "code": "PRECONDITION_FAILED",
        "message": "No IDEA StatiCa license seat is available.",
        "retryable": True,
        "precondition": "license_seat",
        "hint": "Free a license seat and retry.",
        "host_method": "idea_list_load_effects",
    }
    parsed = parse_idea_statica_error_reply(_text_result({"ok": False, "error": error}))
    assert parsed is not None
    assert (parsed.code, parsed.message) == ("PRECONDITION_FAILED", error["message"])
    assert parsed.data["precondition"] == "license_seat"
    assert parsed.data["retryable"] is True
    detail = _mapper().map(parsed, effect=R, tool="idea_list_load_effects", op_id="op-1")
    assert detail.code is C.HOST_NOT_CONNECTED
    assert detail.hint == "Free a license seat and retry."


def test_parse_success_is_none() -> None:
    assert parse_idea_statica_error_reply(_text_result({"ok": True, "data": {}}, is_error=False)) is None


def test_parse_garbage_has_no_code() -> None:
    """A reply that is no valid failure envelope maps to `INTERNAL` with an incident id (section 4.8)."""
    for payload in ({"unexpected": 1}, {"ok": False}, {"ok": True, "error": {}}, "not json"):
        result: dict[str, Any] = (
            {"content": [{"type": "text", "text": payload}], "isError": True}
            if isinstance(payload, str)
            else _text_result(payload)
        )
        parsed = parse_idea_statica_error_reply(result)
        assert parsed is not None
        assert parsed.code is None
        detail = _mapper().map(parsed, effect=R, tool="idea_x", op_id="op-1")
        assert (detail.code, detail.incident_id is not None) == (C.INTERNAL, True)


def test_parse_non_string_fields_ignored() -> None:
    error = {"code": 7, "message": None, "precondition": 9, "hint": "", "host_code": 12, "retryable": "yes"}
    parsed = parse_idea_statica_error_reply(_text_result({"ok": False, "error": error}))
    assert parsed is not None
    assert (parsed.code, parsed.message) == (None, "")
    assert parsed.data == {"host_code": "12"}
