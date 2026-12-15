"""Revit-MCP error mapping table (spec 0019 §4.7, AC6)."""

from typing import Any, Literal

import pytest
from eng_contract.errors import ContractError, ErrorCode, Precondition
from eng_contract.ids import FixedClock, SeededIdSource

from eng_harness.adapters._errors import ErrorReply
from eng_harness.adapters.revit._errors_mcp import REVIT_MCP_ERROR_TABLE, RevitMcpErrorMapper, write_certainty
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


def _mapper() -> RevitMcpErrorMapper:
    return RevitMcpErrorMapper(SeededIdSource(b"revit-mcp-errors", FixedClock(1_767_225_600_000, 1)))


def _map(code: str | None, data: dict[str, Any], effect: CallEffect = W) -> Any:
    return _mapper().map(
        ErrorReply(code=code, message="original server message", data=data),
        effect=effect,
        tool="revit_set_element_type",
        op_id="op-763",
    )


def test_error_table_is_exactly_the_fifteen_direct_codes() -> None:
    """The direct table holds the 15 server twins; PRECONDITION_FAILED is resolved by the mapper."""
    assert REVIT_MCP_ERROR_TABLE == {
        "INVALID_ARGUMENT": C.INVALID_ARGUMENT,
        "OUT_OF_RANGE": C.OUT_OF_RANGE,
        "UNIT_MISMATCH": C.UNIT_MISMATCH,
        "NOT_FOUND": C.NOT_FOUND,
        "CONFLICT": C.CONFLICT,
        "CONFIRMATION_REQUIRED": C.CONFIRMATION_REQUIRED,
        "LIMIT_EXCEEDED": C.LIMIT_EXCEEDED,
        "HOST_NOT_CONNECTED": C.HOST_NOT_CONNECTED,
        "HOST_BUSY": C.HOST_BUSY,
        "HOST_LOCKED": C.HOST_LOCKED,
        "HOST_ERROR": C.HOST_ERROR,
        "TIMEOUT_NO_EFFECT": C.TIMEOUT_NO_EFFECT,
        "TIMEOUT_UNKNOWN_OUTCOME": C.TIMEOUT_UNKNOWN_OUTCOME,
        "NOT_SUPPORTED_BY_VERSION": C.NOT_SUPPORTED_BY_VERSION,
        "INTERNAL": C.INTERNAL,
    }
    assert "PRECONDITION_FAILED" not in REVIT_MCP_ERROR_TABLE


@pytest.mark.parametrize("server_code", [*sorted(REVIT_MCP_ERROR_TABLE), "FUTURE_CODE"])
def test_exact_message_prefix_for_every_code(server_code: str) -> None:
    """Every unmapped-special code keeps the exact ``"<code>: <message>"`` shape."""
    detail = _map(server_code, {})
    assert detail.message == f"{server_code}: original server message"
    assert detail.code is REVIT_MCP_ERROR_TABLE.get(server_code, C.INTERNAL)


@pytest.mark.parametrize("code", [None, ""])
def test_missing_code_is_internal_no_code(code: str | None) -> None:
    detail = _map(code, {})
    assert detail.code is C.INTERNAL
    assert detail.message == "no code: original server message"
    assert detail.incident_id
    assert detail.retryable is False
    assert write_certainty(detail, effect=W) == "reconcile"
    assert write_certainty(detail, effect=R) is None


@pytest.mark.parametrize(
    ("data", "suffix"),
    [
        ({}, " | precondition missing"),
        ({"precondition": None}, " | precondition missing"),
        ({"precondition": "bogus"}, " | precondition=bogus"),
        ({"precondition": 123}, " | precondition=123"),
        ({"precondition": ""}, " | precondition="),
    ],
)
def test_precondition_failed_unknown_suffixes(data: dict[str, Any], suffix: str) -> None:
    """Missing/unknown preconditions map to INTERNAL with the exact suffix and a write certainty of not applied."""
    detail = _map("PRECONDITION_FAILED", data)
    assert detail.code is C.INTERNAL
    assert detail.message == f"PRECONDITION_FAILED: original server message{suffix}"
    assert detail.precondition is None
    assert detail.incident_id
    assert write_certainty(detail, effect=W) == "not_applied"
    assert write_certainty(detail, effect=R) is None


@pytest.mark.parametrize(
    ("precondition", "want_precondition", "want_code", "want_host_code"),
    [
        ("document_open", Precondition.model_open, C.PRECONDITION_FAILED, None),
        ("local_workspace", Precondition.local_workspace, C.PRECONDITION_FAILED, None),
        ("document_writable", None, C.HOST_ERROR, "document_writable"),
        ("view_active", None, C.HOST_ERROR, "view_active"),
        ("elements_editable", None, C.HOST_ERROR, "elements_editable"),
        ("path_allowed", None, C.HOST_ERROR, "path_allowed"),
    ],
)
def test_every_precondition_branch_exact_message(
    precondition: str, want_precondition: Precondition | None, want_code: ErrorCode, want_host_code: str | None
) -> None:
    detail = _map("PRECONDITION_FAILED", {"precondition": precondition})
    assert detail.code is want_code
    assert detail.precondition is want_precondition
    assert detail.host_code == want_host_code
    assert detail.message == "PRECONDITION_FAILED: original server message"
    assert write_certainty(detail, effect=W) == "not_applied"


def test_server_precondition_host_code_is_not_overwritten_by_data_host_code() -> None:
    detail = _map("PRECONDITION_FAILED", {"precondition": "document_writable", "host_code": "OTHER"})
    assert detail.code is C.HOST_ERROR
    assert detail.host_code == "document_writable"


def test_confirmation_required_declined_only_for_declined_in_host() -> None:
    assert _map("CONFIRMATION_REQUIRED", {"host_code": "DECLINED_IN_HOST"}).message == "declined in Revit"
    for code, data in [
        ("CONFIRMATION_REQUIRED", {"host_code": "SOMETHING_ELSE"}),
        ("CONFIRMATION_REQUIRED", {}),
        ("HOST_ERROR", {"host_code": "DECLINED_IN_HOST"}),
    ]:
        detail = _map(code, data)
        assert detail.message == f"{code}: original server message"


@pytest.mark.parametrize(
    ("host_messages", "suffix"),
    [
        (["a", "b"], " | a; b"),
        (["a", 1, None, "b"], " | a; b"),
        ([], ""),
        ([1, 2], ""),
        ("oops", ""),
    ],
)
def test_host_messages_filtered_and_joined(host_messages: Any, suffix: str) -> None:
    detail = _map("HOST_ERROR", {"host_code": "E42", "host_messages": host_messages})
    assert detail.message == f"HOST_ERROR: original server message{suffix}"


def test_host_code_truncated_to_200_for_host_error_and_busy_only() -> None:
    for code in ("HOST_ERROR", "HOST_BUSY"):
        detail = _map(code, {"host_code": "H" * 250})
        assert detail.host_code == "H" * 200
        assert detail.host_code is not None
        assert len(detail.host_code) == 200
    # Other codes never carry host_code as a detail field.
    assert _map("INVALID_ARGUMENT", {"field": "f", "host_code": "X"}).host_code is None
    assert _map("CONFLICT", {"host_code": "X"}).host_code is None
    # INTERNAL keeps the full host_code in the message instead.
    internal = _map("INTERNAL", {"host_code": "H" * 250})
    assert internal.host_code is None
    assert internal.message == "INTERNAL: original server message | host_code=" + "H" * 250


def test_falsy_field_expected_received_hint_are_carried() -> None:
    detail = _map("INVALID_ARGUMENT", {"field": "f", "expected": {}, "received": 0})
    assert detail.field == "f"
    assert detail.expected == {}
    assert detail.received == 0


@pytest.mark.parametrize("server_op_id", [None, "", 42])
def test_timeout_unknown_op_id_falls_back_to_call_op_id(server_op_id: Any) -> None:
    data: dict[str, Any] = {} if server_op_id is None else {"op_id": server_op_id}
    detail = _map("TIMEOUT_UNKNOWN_OUTCOME", data)
    assert detail.op_id == "op-763"


@pytest.mark.parametrize("incident_id", [None, "", 42])
def test_internal_incident_id_generated_when_missing_empty_or_non_string(incident_id: Any) -> None:
    data: dict[str, Any] = {} if incident_id is None else {"incident_id": incident_id}
    detail = _map("INTERNAL", data)
    assert detail.incident_id
    assert detail.incident_id not in ("",)


def test_internal_incident_id_from_data_and_generated_ids_differ() -> None:
    mapper = _mapper()
    kept = mapper.map(
        ErrorReply(code="INTERNAL", message="m", data={"incident_id": "inc-9"}), effect=W, tool="t", op_id="o"
    )
    assert kept.incident_id == "inc-9"
    first = mapper.map(ErrorReply(code="INTERNAL", message="m", data={}), effect=W, tool="t", op_id="o")
    second = mapper.map(ErrorReply(code="INTERNAL", message="m", data={}), effect=W, tool="t", op_id="o")
    assert first.incident_id
    assert second.incident_id
    assert first.incident_id != second.incident_id


def test_internal_host_code_and_non_internal_incident_id_exact_messages() -> None:
    internal = _map("INTERNAL", {"host_code": "E42", "host_messages": ["failure"], "incident_id": "inc-2"})
    assert internal.message == "INTERNAL: original server message | failure | host_code=E42"
    host_error = _map("HOST_ERROR", {"host_code": "E42", "host_messages": ["Revit failed"], "incident_id": "inc-1"})
    assert host_error.message == "HOST_ERROR: original server message | Revit failed | incident_id=inc-1"
    assert host_error.incident_id is None


def test_message_truncated_to_exactly_1990_chars() -> None:
    long = _mapper().map(
        ErrorReply(code="HOST_ERROR", message="x" * 3000, data={"host_code": "E42"}),
        effect=W,
        tool="t",
        op_id="o",
    )
    assert len(long.message) == 1990
    assert long.message == "HOST_ERROR: " + "x" * 1978
    # The 1990th character survives; the 1991st is dropped.
    kept = _mapper().map(
        ErrorReply(code="HOST_ERROR", message="y" * 1977 + "Z", data={"host_code": "E42"}),
        effect=W,
        tool="t",
        op_id="o",
    )
    assert len(kept.message) == 1990
    assert kept.message.endswith("Z")
    dropped = _mapper().map(
        ErrorReply(code="HOST_ERROR", message="y" * 1978 + "Z", data={"host_code": "E42"}),
        effect=W,
        tool="t",
        op_id="o",
    )
    assert len(dropped.message) == 1990
    assert not dropped.message.endswith("Z")


@pytest.mark.parametrize(
    ("server_code", "retryable"),
    [
        ("HOST_NOT_CONNECTED", True),
        ("HOST_BUSY", True),
        ("TIMEOUT_NO_EFFECT", True),
        ("HOST_LOCKED", False),
        ("HOST_ERROR", False),
        ("TIMEOUT_UNKNOWN_OUTCOME", False),
        ("INTERNAL", False),
        ("INVALID_ARGUMENT", False),
        ("OUT_OF_RANGE", False),
        ("UNIT_MISMATCH", False),
        ("NOT_FOUND", False),
        ("CONFLICT", False),
        ("CONFIRMATION_REQUIRED", False),
        ("LIMIT_EXCEEDED", False),
        ("NOT_SUPPORTED_BY_VERSION", False),
    ],
)
def test_retryable_exactly_the_three_retryable_codes(server_code: str, retryable: bool) -> None:
    assert _map(server_code, {}).retryable is retryable


def _detail(code: ErrorCode, message: str = "m", **extra: Any) -> Any:
    if code is C.INTERNAL:
        extra.setdefault("incident_id", "inc-1")
    retryable = code in (C.HOST_NOT_CONNECTED, C.HOST_BUSY, C.TIMEOUT_NO_EFFECT)
    return ContractError(code, message, retryable=retryable, **extra).detail


@pytest.mark.parametrize(
    "code",
    [
        C.TIMEOUT_UNKNOWN_OUTCOME,
        C.NOT_FOUND,
        C.HOST_ERROR,
        C.INVALID_ARGUMENT,
        C.CONFLICT,
        C.TIMEOUT_NO_EFFECT,
    ],
)
def test_write_certainty_read_is_always_none(code: ErrorCode) -> None:
    assert write_certainty(_detail(code), effect=R) is None


def test_write_certainty_timeout_unknown_wins_over_precondition_message() -> None:
    detail = _detail(C.TIMEOUT_UNKNOWN_OUTCOME, "PRECONDITION_FAILED: x")
    assert write_certainty(detail, effect=W) == "reconcile"


@pytest.mark.parametrize(
    ("message", "certainty"),
    [
        ("PRECONDITION_FAILED:", "not_applied"),
        ("PRECONDITION_FAILED: x", "not_applied"),
        ("xPRECONDITION_FAILED:", "reconcile"),
        ("PRECONDITION_FAILED", "reconcile"),
        ("precondition_failed: x", "reconcile"),
    ],
)
def test_write_certainty_internal_precondition_prefix(message: str, certainty: str) -> None:
    assert write_certainty(_detail(C.INTERNAL, message), effect=W) == certainty


@pytest.mark.parametrize("host_code", ["document_writable", "view_active", "elements_editable", "path_allowed"])
def test_write_certainty_host_error_certain_preconditions(host_code: str) -> None:
    assert write_certainty(_detail(C.HOST_ERROR, host_code=host_code), effect=W) == "not_applied"


@pytest.mark.parametrize("host_code", [None, "document_open", "local_workspace", "E42", ""])
def test_write_certainty_host_error_other_host_codes_reconcile(host_code: str | None) -> None:
    assert write_certainty(_detail(C.HOST_ERROR, host_code=host_code), effect=W) == "reconcile"


@pytest.mark.parametrize(
    "code",
    [
        C.INVALID_ARGUMENT,
        C.OUT_OF_RANGE,
        C.UNIT_MISMATCH,
        C.CONFLICT,
        C.CONFIRMATION_REQUIRED,
        C.LIMIT_EXCEEDED,
        C.HOST_NOT_CONNECTED,
        C.HOST_BUSY,
        C.HOST_LOCKED,
        C.TIMEOUT_NO_EFFECT,
        C.NOT_SUPPORTED_BY_VERSION,
    ],
)
def test_write_certainty_default_branch_not_applied(code: ErrorCode) -> None:
    assert write_certainty(_detail(code), effect=W) == "not_applied"
    assert write_certainty(_detail(code), effect=R) is None


def test_write_certainty_precondition_failed_code_default_not_applied() -> None:
    detail = ContractError(
        C.PRECONDITION_FAILED, "m", retryable=False, precondition=Precondition.model_open
    ).detail
    assert write_certainty(detail, effect=W) == "not_applied"
    assert write_certainty(detail, effect=R) is None
