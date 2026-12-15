"""The etabs-mcp error table (plan 0016 T1; spec 0016 section 4.8).

Expected values are the rows of the spec's table written out here, not read back from the code under test: each
row names the server code, its precondition, the call effect and the contract code, `retryable` (the rule of
eng-contract 04 section 8.1) and the host fields. Until the eng-contract minor for `model_path_ascii` and
`host_visible` lands, those two map to `HOST_ERROR` with the server precondition in `host_code` (spec 0016
section 4.8 interim rows); the post-minor `PRECONDITION_FAILED` mapping is a spec change, not a test fix.
"""

import json as _json
from typing import Any

import pytest
from eng_contract.errors import ErrorCode, Precondition
from eng_contract.ids import FixedClock, SeededIdSource

from eng_harness.adapters._errors import ErrorReply
from eng_harness.adapters.etabs_mcp._errors import (
    ETABS_ERROR_TABLE,
    EtabsErrorMapper,
    parse_etabs_error_reply,
)
from eng_harness.servers import CallEffect

R, W = CallEffect.READ, CallEffect.WRITE
C = ErrorCode
# (server code, precondition, effect, reply data, contract code, retryable, host_code, host_method)
ROWS: list[tuple[str | None, str | None, CallEffect, dict[str, Any], ErrorCode, bool, Any, Any]] = [
    ("INVALID_ARGUMENT", None, R, {}, C.INVALID_ARGUMENT, False, None, None),
    ("INVALID_ARGUMENT", None, W, {}, C.INVALID_ARGUMENT, False, None, None),
    ("OUT_OF_RANGE", None, R, {}, C.INTERNAL, False, None, None),
    ("UNIT_MISMATCH", None, W, {}, C.INTERNAL, False, None, None),
    ("NOT_FOUND", None, R, {}, C.NOT_FOUND, False, None, None),
    ("CONFLICT", None, W, {}, C.CONFLICT, False, None, None),
    ("PRECONDITION_FAILED", "model_open", R, {}, C.PRECONDITION_FAILED, False, None, None),
    ("PRECONDITION_FAILED", "model_saved", W, {}, C.PRECONDITION_FAILED, False, None, None),
    ("PRECONDITION_FAILED", "analysis_current", R, {}, C.PRECONDITION_FAILED, False, None, None),
    ("PRECONDITION_FAILED", "units_verified", W, {}, C.PRECONDITION_FAILED, False, None, None),
    ("PRECONDITION_FAILED", "local_workspace", R, {}, C.PRECONDITION_FAILED, False, None, None),
    ("PRECONDITION_FAILED", "model_unlocked", R, {}, C.HOST_LOCKED, False, None, None),
    ("PRECONDITION_FAILED", "model_unlocked", W, {}, C.HOST_LOCKED, False, None, None),
    ("PRECONDITION_FAILED", "host_owned", R, {}, C.CONFLICT, False, None, None),
    ("PRECONDITION_FAILED", "host_owned", W, {}, C.CONFLICT, False, None, None),
    ("PRECONDITION_FAILED", "model_path_ascii", W, {}, C.HOST_ERROR, False, "model_path_ascii", None),
    ("PRECONDITION_FAILED", "host_visible", R, {}, C.HOST_ERROR, False, "host_visible", None),
    ("PRECONDITION_FAILED", None, R, {}, C.INTERNAL, False, None, None),
    ("PRECONDITION_FAILED", "bogus", W, {}, C.INTERNAL, False, None, None),
    ("CONFIRMATION_REQUIRED", None, W, {}, C.CONFIRMATION_REQUIRED, False, None, None),
    ("LIMIT_EXCEEDED", None, R, {}, C.LIMIT_EXCEEDED, False, None, None),
    ("HOST_NOT_CONNECTED", None, R, {}, C.HOST_NOT_CONNECTED, True, None, None),
    ("HOST_BUSY", None, R, {"host_code": 7}, C.HOST_BUSY, True, "7", None),
    ("HOST_WEDGED", None, R, {}, C.HOST_WEDGED, True, None, None),
    ("HOST_LOCKED", None, W, {}, C.HOST_LOCKED, False, None, None),
    (
        "HOST_ERROR",
        None,
        R,
        {"host_code": "9", "host_method": "SapModel.Bar"},
        C.HOST_ERROR,
        False,
        "9",
        "SapModel.Bar",
    ),
    ("HOST_ERROR", None, W, {}, C.HOST_ERROR, False, None, None),
    ("TIMEOUT_NO_EFFECT", None, R, {}, C.TIMEOUT_NO_EFFECT, True, None, None),
    ("TIMEOUT_NO_EFFECT", None, W, {}, C.TIMEOUT_NO_EFFECT, True, None, None),
    ("TIMEOUT_UNKNOWN_OUTCOME", None, R, {}, C.TIMEOUT_UNKNOWN_OUTCOME, False, None, None),
    ("TIMEOUT_UNKNOWN_OUTCOME", None, W, {}, C.TIMEOUT_UNKNOWN_OUTCOME, False, None, None),
    ("NOT_SUPPORTED_BY_VERSION", None, R, {}, C.NOT_SUPPORTED_BY_VERSION, False, None, None),
    ("NOT_SUPPORTED_BY_VERSION", None, W, {}, C.NOT_SUPPORTED_BY_VERSION, False, None, None),
    ("INTERNAL", None, R, {}, C.INTERNAL, False, None, None),
    ("INTERNAL", None, W, {}, C.INTERNAL, False, None, None),
    ("BOGUS_CODE", None, R, {}, C.INTERNAL, False, None, None),
    (None, None, W, {}, C.INTERNAL, False, None, None),
]


def _mapper() -> EtabsErrorMapper:
    return EtabsErrorMapper(SeededIdSource(b"errors", FixedClock(1_767_225_600_000, 1)))


@pytest.mark.parametrize(
    ("code", "precondition", "effect", "data", "want", "retryable", "host_code", "host_method"), ROWS
)
def test_mapping_table(
    code: str | None,
    precondition: str | None,
    effect: CallEffect,
    data: dict[str, Any],
    want: ErrorCode,
    retryable: bool,
    host_code: Any,
    host_method: Any,
) -> None:
    # Contract code, retryable and host fields as tabled; the original code and message are kept.
    fields = dict(data)
    if precondition is not None:
        fields["precondition"] = precondition
    reply = ErrorReply(code=code, message="original text", data=fields)
    detail = _mapper().map(reply, effect=effect, tool="etabs_x", op_id="op-9")
    assert detail.code is want
    assert detail.retryable is retryable
    assert (detail.host_code, detail.host_method) == (host_code, host_method)
    assert (code or "no code") in detail.message
    assert "original text" in detail.message
    assert (detail.incident_id is not None) is (want is C.INTERNAL)
    assert (detail.op_id == "op-9") is (want is C.TIMEOUT_UNKNOWN_OUTCOME)


def test_precondition_values_pass_through() -> None:
    # Every contract-known precondition is carried on PRECONDITION_FAILED (spec 4.8 pass-through).
    for name, member in (
        ("model_open", Precondition.model_open),
        ("model_saved", Precondition.model_saved),
        ("analysis_current", Precondition.analysis_current),
        ("units_verified", Precondition.units_verified),
        ("local_workspace", Precondition.local_workspace),
    ):
        reply = ErrorReply(code="PRECONDITION_FAILED", message="m", data={"precondition": name})
        assert _mapper().map(reply, effect=R, tool="etabs_x", op_id="op-9").precondition is member


def test_every_server_code_is_mapped() -> None:
    """The table decides every code of the server vocabulary (src/etabs_mcp/errors.py) except PRECONDITION_FAILED,
    which the mapper branches on the precondition."""
    assert set(ETABS_ERROR_TABLE) == {
        "INVALID_ARGUMENT",
        "OUT_OF_RANGE",
        "UNIT_MISMATCH",
        "NOT_FOUND",
        "CONFLICT",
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


def test_long_messages_are_bounded() -> None:
    reply = ErrorReply(code="NOT_FOUND", message="m" * 3000, data={})
    assert _mapper().map(reply, effect=R, tool="etabs_x", op_id="op-9").message == f"NOT_FOUND: {'m' * 3000}"[:1990]


def test_hint_passes_through() -> None:
    hinted = ErrorReply(code="NOT_FOUND", message="m", data={"hint": "Call etabs_open_model first."})
    assert _mapper().map(hinted, effect=R, tool="etabs_x", op_id="op-9").hint == "Call etabs_open_model first."
    bare = ErrorReply(code="NOT_FOUND", message="m", data={})
    assert _mapper().map(bare, effect=R, tool="etabs_x", op_id="op-9").hint is None


def test_host_error_retryable_follows_the_server() -> None:
    """Lane 9: HOST_ERROR is the contract's depends code; the real server marks its launch failure
    retryable=True (host/com.py), so the server flag passes through instead of a forced False."""
    reply = ErrorReply(code="HOST_ERROR", message="Could not start ETABS", data={"retryable": True})
    assert _mapper().map(reply, effect=W, tool="etabs_open_model", op_id="op-1").retryable is True
    reply = ErrorReply(code="HOST_ERROR", message="COM refused", data={"retryable": False})
    assert _mapper().map(reply, effect=W, tool="etabs_open_model", op_id="op-1").retryable is False


def test_long_host_fields_are_capped() -> None:
    reply = ErrorReply(code="HOST_ERROR", message="m", data={"host_code": "x" * 300, "host_method": "y" * 300})
    capped = _mapper().map(reply, effect=R, tool="etabs_x", op_id="op-9")
    assert (capped.host_code, capped.host_method) == ("x" * 200, "y" * 200)


def test_path_ascii_keeps_its_precondition() -> None:
    """The interim host_code is the precondition even when the reply carries its own host_code (spec 4.8)."""
    reply = ErrorReply(
        code="PRECONDITION_FAILED", message="m", data={"precondition": "model_path_ascii", "host_code": "12"}
    )
    detail = _mapper().map(reply, effect=W, tool="etabs_x", op_id="op-9")
    assert (detail.code, detail.host_code) == (C.HOST_ERROR, "model_path_ascii")


def _text_result(payload: Any, *, is_error: bool = True) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": _json.dumps(payload)}], "isError": is_error}


def test_parse_envelope_error() -> None:
    """The etabs failure envelope unwraps to its code, message, precondition and hint (spec 4.8)."""
    error = {
        "code": "PRECONDITION_FAILED",
        "message": "Model file path contains non-ASCII characters.",
        "retryable": False,
        "precondition": "model_path_ascii",
        "hint": "Save a copy to an ASCII-only path.",
    }
    parsed = parse_etabs_error_reply(_text_result({"ok": False, "error": error}))
    assert parsed is not None
    assert (parsed.code, parsed.message) == ("PRECONDITION_FAILED", error["message"])
    assert parsed.data == {
        "precondition": "model_path_ascii",
        "hint": "Save a copy to an ASCII-only path.",
        "retryable": False,
    }
    assert _mapper().map(parsed, effect=W, tool="etabs_run_analysis", op_id="op-1").code is C.HOST_ERROR


def test_parse_success_is_none() -> None:
    assert parse_etabs_error_reply(_text_result({"ok": True, "data": {}}, is_error=False)) is None


def test_parse_garbage_has_no_code() -> None:
    for payload in ({"unexpected": 1}, {"ok": False}, "not json"):
        if isinstance(payload, str):
            result: dict[str, Any] = {"content": [{"type": "text", "text": payload}], "isError": True}
        else:
            result = _text_result(payload)
        parsed = parse_etabs_error_reply(result)
        assert parsed is not None
        assert parsed.code is None


def test_parse_non_string_fields_ignored() -> None:
    error = {"code": 7, "message": None, "precondition": 9, "hint": "", "host_code": 12, "host_method": ["x"]}
    parsed = parse_etabs_error_reply(_text_result({"ok": False, "error": error}))
    assert parsed is not None
    assert (parsed.code, parsed.message) == (None, "")
    assert parsed.data == {"host_code": "12"}
