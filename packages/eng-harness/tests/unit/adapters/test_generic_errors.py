"""The generic-MCP error table (plan 0022 T4; spec 0022 section 4.6, AC10).

Expected values are the rows of the spec's table written out here, not read back from the code under test: each
row names the server code, its precondition, the call effect and the contract code, `retryable` (the rule of
eng-contract 04 section 8.1), the host fields and the contract precondition. Until the eng-contract minors for
`drawing_open` and `units_confirmed` land, `drawing_open` maps to `CONFLICT` and `units_confirmed` (or a missing
precondition with a units message, the shape the fake serves) maps to `PRECONDITION_FAILED` with the
`units_verified` twin and the units hint; `path_allowed` maps to `HOST_ERROR` with the value in `host_code`.
The adapter import is at the top so a missing module fails the test.
"""

import json as _json
from typing import Any

import pytest
from eng_contract.errors import ErrorCode, Precondition
from eng_contract.ids import FixedClock, SeededIdSource
from mcp import types as _mcp

from eng_harness.adapters._errors import ErrorReply
from eng_harness.adapters.generic_mcp._errors import (
    GENERIC_ERROR_TABLE,
    GenericErrorMapper,
    parse_generic_error_reply,
)
from eng_harness.servers import CallEffect

R, W = CallEffect.READ, CallEffect.WRITE
C = ErrorCode
P = Precondition
_NO_UNITS = "original text"
_UNITS = "The drawing units are not confirmed; writes need confirmed units."
# (server code, precondition, effect, reply data, message, contract code, retryable,
#  host_code, host_method, contract precondition)
ROWS: list[
    tuple[str | None, str | None, CallEffect, dict[str, Any], str, ErrorCode, bool, Any, Any, Precondition | None]
] = [
    ("INVALID_ARGUMENT", None, R, {}, _NO_UNITS, C.INVALID_ARGUMENT, False, None, None, None),
    ("INVALID_ARGUMENT", None, W, {}, _NO_UNITS, C.INVALID_ARGUMENT, False, None, None, None),
    ("OUT_OF_RANGE", None, R, {}, _NO_UNITS, C.OUT_OF_RANGE, False, None, None, None),
    ("NOT_FOUND", None, R, {}, _NO_UNITS, C.NOT_FOUND, False, None, None, None),
    ("CONFLICT", None, W, {}, _NO_UNITS, C.CONFLICT, False, None, None, None),
    ("PRECONDITION_FAILED", "drawing_open", R, {}, _NO_UNITS, C.CONFLICT, False, None, None, None),
    ("PRECONDITION_FAILED", "drawing_open", W, {}, _NO_UNITS, C.CONFLICT, False, None, None, None),
    (
        "PRECONDITION_FAILED",
        "units_confirmed",
        R,
        {},
        _UNITS,
        C.PRECONDITION_FAILED,
        False,
        None,
        None,
        P.units_verified,
    ),
    (
        "PRECONDITION_FAILED",
        "units_confirmed",
        W,
        {},
        _UNITS,
        C.PRECONDITION_FAILED,
        False,
        None,
        None,
        P.units_verified,
    ),
    ("PRECONDITION_FAILED", None, W, {}, _UNITS, C.PRECONDITION_FAILED, False, None, None, P.units_verified),
    ("PRECONDITION_FAILED", "path_allowed", W, {}, _NO_UNITS, C.HOST_ERROR, False, "path_allowed", None, None),
    (
        "PRECONDITION_FAILED",
        "local_workspace",
        R,
        {},
        _NO_UNITS,
        C.PRECONDITION_FAILED,
        False,
        None,
        None,
        P.local_workspace,
    ),
    ("PRECONDITION_FAILED", "model_open", R, {}, _NO_UNITS, C.PRECONDITION_FAILED, False, None, None, P.model_open),
    (
        "PRECONDITION_FAILED",
        "analysis_current",
        W,
        {},
        _NO_UNITS,
        C.PRECONDITION_FAILED,
        False,
        None,
        None,
        P.analysis_current,
    ),
    ("PRECONDITION_FAILED", None, R, {}, _NO_UNITS, C.INTERNAL, False, None, None, None),
    ("PRECONDITION_FAILED", "bogus", W, {}, _NO_UNITS, C.INTERNAL, False, None, None, None),
    ("CONFIRMATION_REQUIRED", None, W, {}, _NO_UNITS, C.CONFIRMATION_REQUIRED, False, None, None, None),
    ("LIMIT_EXCEEDED", None, R, {}, _NO_UNITS, C.LIMIT_EXCEEDED, False, None, None, None),
    ("HOST_NOT_CONNECTED", None, R, {}, _NO_UNITS, C.HOST_NOT_CONNECTED, True, None, None, None),
    ("HOST_BUSY", None, R, {"host_code": 7}, _NO_UNITS, C.HOST_BUSY, True, "7", None, None),
    ("HOST_WEDGED", None, R, {}, _NO_UNITS, C.HOST_WEDGED, True, None, None, None),
    ("HOST_LOCKED", None, W, {}, _NO_UNITS, C.HOST_LOCKED, False, None, None, None),
    (
        "HOST_ERROR",
        None,
        R,
        {"host_code": "9", "host_method": "Host.Bar"},
        _NO_UNITS,
        C.HOST_ERROR,
        False,
        "9",
        "Host.Bar",
        None,
    ),
    ("HOST_ERROR", None, W, {}, _NO_UNITS, C.HOST_ERROR, False, None, None, None),
    ("TIMEOUT_NO_EFFECT", None, R, {}, _NO_UNITS, C.TIMEOUT_NO_EFFECT, True, None, None, None),
    ("TIMEOUT_NO_EFFECT", None, W, {}, _NO_UNITS, C.TIMEOUT_NO_EFFECT, True, None, None, None),
    ("TIMEOUT_UNKNOWN_OUTCOME", None, R, {}, _NO_UNITS, C.TIMEOUT_UNKNOWN_OUTCOME, False, None, None, None),
    ("TIMEOUT_UNKNOWN_OUTCOME", None, W, {}, _NO_UNITS, C.TIMEOUT_UNKNOWN_OUTCOME, False, None, None, None),
    ("NOT_SUPPORTED_BY_VERSION", None, R, {}, _NO_UNITS, C.NOT_SUPPORTED_BY_VERSION, False, None, None, None),
    ("NOT_SUPPORTED_BY_VERSION", None, W, {}, _NO_UNITS, C.NOT_SUPPORTED_BY_VERSION, False, None, None, None),
    ("INTERNAL", None, R, {}, _NO_UNITS, C.INTERNAL, False, None, None, None),
    ("INTERNAL", None, W, {}, _NO_UNITS, C.INTERNAL, False, None, None, None),
    ("BOGUS_CODE", None, R, {}, _NO_UNITS, C.INTERNAL, False, None, None, None),
    (None, None, W, {}, _NO_UNITS, C.INTERNAL, False, None, None, None),
]


def _mapper() -> GenericErrorMapper:
    return GenericErrorMapper(SeededIdSource(b"errors", FixedClock(1_767_225_600_000, 1)))


@pytest.mark.parametrize(
    ("code", "precondition", "effect", "data", "message", "want", "retryable", "host_code", "host_method", "want_pre"),
    ROWS,
)
def test_mapping_table(
    code: str | None,
    precondition: str | None,
    effect: CallEffect,
    data: dict[str, Any],
    message: str,
    want: ErrorCode,
    retryable: bool,
    host_code: Any,
    host_method: Any,
    want_pre: Precondition | None,
) -> None:
    # Contract code, retryable and host fields as tabled; the original code and message are kept.
    fields = dict(data)
    if precondition is not None:
        fields["precondition"] = precondition
    reply = ErrorReply(code=code, message=message, data=fields)
    detail = _mapper().map(reply, effect=effect, tool="test_add_entities", op_id="op-9")
    assert detail.code is want
    assert detail.retryable is retryable
    assert (detail.host_code, detail.host_method) == (host_code, host_method)
    assert detail.precondition == want_pre
    assert (code or "no code") in detail.message
    assert message in detail.message
    assert (detail.incident_id is not None) is (want is C.INTERNAL)
    assert (detail.op_id == "op-9") is (want is C.TIMEOUT_UNKNOWN_OUTCOME)


def _envelope(code: str | None, message: str, data: dict[str, Any]) -> dict[str, Any]:
    """The documented failure envelope of one server error."""
    error: dict[str, Any] = {"code": code, "message": message, "retryable": False}
    error.update(data)
    return {"ok": False, "error": error}


@pytest.mark.parametrize(
    ("code", "data", "want", "host_code"),
    [
        ("CONFLICT", {}, C.CONFLICT, None),
        ("PRECONDITION_FAILED", {"precondition": "drawing_open"}, C.CONFLICT, None),
        ("TIMEOUT_UNKNOWN_OUTCOME", {}, C.TIMEOUT_UNKNOWN_OUTCOME, None),
    ],
)
def test_mcp_error_and_is_error_reply_map_the_same_way(
    code: str | None, data: dict[str, Any], want: ErrorCode, host_code: Any
) -> None:
    """The same server failure as an `isError` tool result and as a bare MCP error maps identically (AC10)."""
    envelope = _envelope(code, "original text", data)
    erroneous = _mcp.CallToolResult(
        content=[_mcp.TextContent(type="text", text=_json.dumps(envelope))], is_error=True
    ).model_dump(by_alias=True, mode="json")
    bare = {"jsonrpc": "2.0", "id": 1, "error": envelope["error"]}
    first = parse_generic_error_reply(erroneous)
    second = parse_generic_error_reply(bare)
    assert first is not None
    assert second is not None
    assert (first.code, first.message, first.data) == (second.code, second.message, second.data)
    for reply in (first, second):
        detail = _mapper().map(reply, effect=W, tool="test_add_entities", op_id="op-9")
        assert detail.code is want
        assert (detail.host_code, detail.op_id) == (host_code, "op-9" if want is C.TIMEOUT_UNKNOWN_OUTCOME else None)


def test_every_fake_code_is_mapped() -> None:
    """The table decides every code the T2 fake can serve (tests/fakes/generic_mcp/server.py)."""
    fake_codes = {
        "INVALID_ARGUMENT",
        "OUT_OF_RANGE",
        "LIMIT_EXCEEDED",
        "NOT_FOUND",
        "CONFLICT",
        "PRECONDITION_FAILED",
        "CONFIRMATION_REQUIRED",
        "NOT_SUPPORTED_BY_VERSION",
        "TIMEOUT_NO_EFFECT",
        "TIMEOUT_UNKNOWN_OUTCOME",
    }
    assert fake_codes <= set(GENERIC_ERROR_TABLE) | {"PRECONDITION_FAILED"}


def test_parse_success_is_none() -> None:
    """A success tool result carries no error."""
    result = _mcp.CallToolResult(
        content=[_mcp.TextContent(type="text", text=_json.dumps({"ok": True}))], is_error=False
    ).model_dump(by_alias=True, mode="json")
    assert parse_generic_error_reply(result) is None


def test_parse_garbage_has_no_code() -> None:
    """An `isError` reply outside the envelope shape maps to `INTERNAL`, never a bare `KeyError`."""
    result = _mcp.CallToolResult(content=[_mcp.TextContent(type="text", text='"boom"')], is_error=True).model_dump(
        by_alias=True, mode="json"
    )
    reply = parse_generic_error_reply(result)
    assert reply is not None
    assert reply.code is None
    detail = _mapper().map(reply, effect=R, tool="test_list_entities", op_id="op-1")
    assert (detail.code, detail.message) == (C.INTERNAL, 'no code: "boom"')
    assert detail.incident_id is not None


def test_parse_envelope_without_an_error_object_has_no_code() -> None:
    """An `isError` reply whose body is not the failure envelope keeps its text with no code."""
    result = _mcp.CallToolResult(
        content=[_mcp.TextContent(type="text", text=_json.dumps({"ok": False}))], is_error=True
    ).model_dump(by_alias=True, mode="json")
    reply = parse_generic_error_reply(result)
    assert reply is not None
    assert reply.code is None
    assert _json.dumps({"ok": False}) in reply.message


def test_parse_non_string_fields_ignored() -> None:
    """Non-string envelope fields are dropped, never mapped: the reply keeps its code and message."""
    envelope = _envelope("HOST_BUSY", "busy", {"host_code": 7, "host_method": 9, "precondition": 3, "hint": 5})
    result = _mcp.CallToolResult(
        content=[_mcp.TextContent(type="text", text=_json.dumps(envelope))], is_error=True
    ).model_dump(by_alias=True, mode="json")
    reply = parse_generic_error_reply(result)
    assert reply is not None
    assert (reply.code, reply.message, reply.data) == ("HOST_BUSY", "busy", {"host_code": "7"})


def test_long_messages_are_bounded() -> None:
    """A very long server message is cut to the contract limit, keeping its code."""
    reply = ErrorReply(code="CONFLICT", message="x" * 3000, data={})
    detail = _mapper().map(reply, effect=W, tool="test_add_entities", op_id="op-1")
    assert detail.code is C.CONFLICT
    assert len(detail.message) <= 2000
    assert detail.message.startswith("CONFLICT: ")


def test_long_host_fields_are_capped() -> None:
    """Host fields longer than the contract limit are capped at 200 characters."""
    reply = ErrorReply(code="HOST_ERROR", message="bad", data={"host_code": "c" * 300, "host_method": "m" * 300})
    detail = _mapper().map(reply, effect=R, tool="test_list_entities", op_id="op-1")
    assert (detail.host_code, detail.host_method) == ("c" * 200, "m" * 200)


def test_hint_passes_through() -> None:
    """The server's hint travels with the mapped error."""
    reply = ErrorReply(code="NOT_FOUND", message="gone", data={"hint": "check the op_id"})
    detail = _mapper().map(reply, effect=R, tool="test_reconcile_operation", op_id="op-1")
    assert (detail.code, detail.hint) == (C.NOT_FOUND, "check the op_id")
