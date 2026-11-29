"""IDEA error table (plan 0014 T4; spec 0014 AC17, section 4.8).

Expected values are the rows of the spec's S-12 / IdeaErrors.cs table written out here, not read back from the
code under test. A reply with no code is the unexpected-error row (S/Program.cs:105).
"""

import logging
from typing import Any

import pytest
from eng_contract.errors import ErrorCode, ErrorDetail, Precondition
from eng_contract.ids import FixedClock, SeededIdSource

import eng_harness.adapters.idea._errors as errors_mod
from eng_harness.adapters._errors import ErrorReply
from eng_harness.adapters.idea._errors import (
    IDEA_ERROR_TABLE,
    IDEA_HOST_ERROR_CODES,
    IdeaErrorMapper,
    Row,
    license_seat_hint,
)
from eng_harness.servers import CallEffect

R, W = CallEffect.READ, CallEffect.WRITE
C = ErrorCode
# (sasaah code, effect, tool, contract code, retryable, host_code, host_method, precondition, field)
ROWS: list[
    tuple[str | None, CallEffect, str, ErrorCode, bool, str | None, str | None, Precondition | None, str | None]
] = [
    ("no_project", R, "idea_list_connections", C.PRECONDITION_FAILED, False, None, None, Precondition.model_open, None),
    ("no_project", W, "idea_open_project", C.PRECONDITION_FAILED, False, None, None, Precondition.model_open, None),
    ("connection_not_found", R, "idea_get_check_results", C.NOT_FOUND, False, None, None, None, "connection"),
    ("connection_not_found", W, "idea_calculate", C.NOT_FOUND, False, None, None, None, "connection"),
    ("service_unavailable", R, "idea_status", C.HOST_NOT_CONNECTED, True, None, None, None, None),
    ("service_unavailable", W, "idea_calculate", C.HOST_NOT_CONNECTED, True, None, None, None, None),
    ("unsupported_by_version", R, "idea_status", C.NOT_SUPPORTED_BY_VERSION, False, None, None, None, None),
    ("api_not_available", W, "idea_open_project", C.NOT_SUPPORTED_BY_VERSION, False, None, None, None, None),
    ("timeout", R, "idea_list_connections", C.TIMEOUT_NO_EFFECT, True, None, None, None, None),
    ("timeout", R, "idea_native_calculate", C.TIMEOUT_NO_EFFECT, True, None, None, None, None),
    ("timeout", W, "idea_calculate", C.TIMEOUT_UNKNOWN_OUTCOME, False, None, None, None, None),
    ("timeout", W, "idea_native_set_loads", C.TIMEOUT_UNKNOWN_OUTCOME, False, None, None, None, None),
    ("iom_error", R, "idea_native_get_loads", C.HOST_ERROR, False, "iom_error", "idea_native_get_loads", None, None),
    ("idea_error", W, "idea_native_set_loads", C.HOST_ERROR, False, "idea_error", "idea_native_set_loads", None, None),
    ("confirmation_required", W, "idea_calculate", C.CONFIRMATION_REQUIRED, False, None, None, None, None),
    ("read_only", W, "idea_open_project", C.INTERNAL, False, None, None, None, None),
    ("script_disabled", R, "idea_status", C.INTERNAL, False, None, None, None, None),
    (None, R, "idea_list_connections", C.INTERNAL, False, None, None, None, None),
    (None, W, "idea_calculate", C.TIMEOUT_UNKNOWN_OUTCOME, False, None, None, None, None),
    (None, R, "idea_native_calculate", C.TIMEOUT_UNKNOWN_OUTCOME, False, None, None, None, None),
]  # fmt: skip


def _mapper() -> IdeaErrorMapper:
    return IdeaErrorMapper(SeededIdSource(b"idea-errors", FixedClock(1_767_225_600_000, 1)))


def _map(
    code: str | None,
    effect: CallEffect,
    tool: str,
    *,
    message: str = "m",
    data: dict[str, Any] | None = None,
) -> Any:
    reply = ErrorReply(code=code, message=message, data=data or {})
    return _mapper().map(reply, effect=effect, tool=tool, op_id="op-idea")


@pytest.mark.parametrize(
    ("code", "effect", "tool", "want", "retryable", "host_code", "host_method", "precondition", "field"),
    ROWS,
)
def test_mapping_table(
    code: str | None,
    effect: CallEffect,
    tool: str,
    want: ErrorCode,
    retryable: bool,
    host_code: str | None,
    host_method: str | None,
    precondition: Precondition | None,
    field: str | None,
) -> None:
    # AC17: contract code, retryable, host_code, host_method and precondition as tabled
    text = "The server encountered an unexpected error." if code is None else "original host text"
    detail = _map(code, effect, tool, message=text)
    assert detail.code is want
    assert detail.retryable is retryable
    assert (detail.host_code, detail.host_method) == (host_code, host_method)
    assert detail.precondition is precondition
    assert detail.field == field
    assert (code or "no code") in detail.message
    assert text in detail.message
    assert (detail.incident_id is not None) is (want is C.INTERNAL)
    assert (detail.op_id == "op-idea") is (want is C.TIMEOUT_UNKNOWN_OUTCOME)


def test_every_sasaah_code_is_in_the_table() -> None:
    # S-12 §6 / IdeaErrors.cs:31-41, plus the no-code row exercised above
    codes = {row[0] for row in ROWS if row[0] is not None}
    assert codes == set(IDEA_ERROR_TABLE) | {"iom_error", "idea_error"}


def test_unknown_sasaah_code_is_internal() -> None:
    assert _map("brand_new_code", W, "idea_calculate").code is C.INTERNAL


def test_license_seat_hint_on_refusal_text() -> None:
    # §4.9: hint only when the host text contains licen or seat
    detail = _map(
        "service_unavailable",
        W,
        "idea_calculate",
        message="IDEA StatiCa service refused request: no license seat available.",
    )
    assert detail.code is C.HOST_NOT_CONNECTED
    assert detail.hint is not None
    assert "license seat" in detail.hint.lower()
    plain = _map("service_unavailable", W, "idea_calculate", message="service down")
    assert plain.hint is None


# --- strengthened tests (B-606): exact values, so that a changed token, constant or branch fails ---

ERR_SRC = "04_Deployments/Sasaah.Mcp.Idea.Server/IdeaErrors.cs:31-41"  # S-12 §6, spec 4.8
SES_SRC = "04_Deployments/Sasaah.Mcp.Idea.Server/IdeaSession.cs:85-104"  # spec 4.8 timeout rule
LICENSE_HINT = "license seat may be unavailable (hint only; Sasaah has no license logic)"  # spec 4.9


def _fresh_ids() -> SeededIdSource:
    return SeededIdSource(b"idea-errors", FixedClock(1_767_225_600_000, 1))


def _reply(code: str | None, message: str = "m") -> ErrorReply:
    return ErrorReply(code=code, message=message, data={})


def test_table_rows_are_exact() -> None:
    # every row of spec 4.8 with its Sasaah source; read and write equal except timeout
    expected = {
        "no_project": Row(C.PRECONDITION_FAILED, C.PRECONDITION_FAILED, ERR_SRC),
        "connection_not_found": Row(C.NOT_FOUND, C.NOT_FOUND, ERR_SRC),
        "service_unavailable": Row(C.HOST_NOT_CONNECTED, C.HOST_NOT_CONNECTED, ERR_SRC),
        "unsupported_by_version": Row(C.NOT_SUPPORTED_BY_VERSION, C.NOT_SUPPORTED_BY_VERSION, ERR_SRC),
        "api_not_available": Row(C.NOT_SUPPORTED_BY_VERSION, C.NOT_SUPPORTED_BY_VERSION, ERR_SRC),
        "timeout": Row(C.TIMEOUT_NO_EFFECT, C.TIMEOUT_UNKNOWN_OUTCOME, SES_SRC),
        "confirmation_required": Row(C.CONFIRMATION_REQUIRED, C.CONFIRMATION_REQUIRED, ERR_SRC),
        "read_only": Row(C.INTERNAL, C.INTERNAL, ERR_SRC),
        "script_disabled": Row(C.INTERNAL, C.INTERNAL, ERR_SRC),
    }
    assert expected == IDEA_ERROR_TABLE


def test_host_error_codes_are_exact() -> None:
    assert frozenset({"iom_error", "idea_error"}) == IDEA_HOST_ERROR_CODES


def test_public_names_are_exact() -> None:
    assert errors_mod.__all__ == [
        "IDEA_ERROR_TABLE",
        "IDEA_HOST_ERROR_CODES",
        "IdeaErrorMapper",
        "Row",
        "license_seat_hint",
    ]


def test_whole_detail_no_project_read_has_model_open() -> None:
    assert _map("no_project", R, "idea_list_connections", message="original host text") == ErrorDetail(
        code=C.PRECONDITION_FAILED,
        message="no_project: original host text",
        retryable=False,
        precondition=Precondition.model_open,
    )


def test_whole_detail_connection_not_found_names_the_field() -> None:
    assert _map("connection_not_found", W, "idea_calculate", message="gone") == ErrorDetail(
        code=C.NOT_FOUND, message="connection_not_found: gone", retryable=False, field="connection"
    )


def test_whole_detail_service_unavailable_is_retryable_with_exact_message() -> None:
    assert _map("service_unavailable", R, "idea_status", message="down") == ErrorDetail(
        code=C.HOST_NOT_CONNECTED, message="service_unavailable: down", retryable=True
    )


def test_whole_detail_timeout_write_carries_the_given_op_id() -> None:
    detail = _mapper().map(_reply("timeout", "original host text"), effect=W, tool="idea_calculate", op_id="op-7")
    assert detail == ErrorDetail(
        code=C.TIMEOUT_UNKNOWN_OUTCOME,
        message="timeout: original host text",
        retryable=False,
        op_id="op-7",
    )


def test_whole_detail_timeout_read_has_no_op_id() -> None:
    detail = _mapper().map(_reply("timeout", "t"), effect=R, tool="idea_status", op_id="op-7")
    assert detail == ErrorDetail(code=C.TIMEOUT_NO_EFFECT, message="timeout: t", retryable=True)


def test_whole_detail_idea_error_write_is_host_error() -> None:
    assert _map("idea_error", W, "idea_native_set_loads", message="bad") == ErrorDetail(
        code=C.HOST_ERROR,
        message="idea_error: bad",
        retryable=False,
        host_code="idea_error",
        host_method="idea_native_set_loads",
    )


def test_whole_detail_internal_read_has_the_first_incident_id() -> None:
    assert _map("script_disabled", R, "idea_status", message="off") == ErrorDetail(
        code=C.INTERNAL,
        message="script_disabled: off",
        retryable=False,
        incident_id=_fresh_ids().new_ulid(),
    )


def test_no_code_read_is_internal_with_exact_message() -> None:
    text = "The server encountered an unexpected error."
    assert _mapper().map(_reply(None, text), effect=R, tool="idea_list_connections", op_id="op") == ErrorDetail(
        code=C.INTERNAL,
        message=f"no code: {text}",
        retryable=False,
        incident_id=_fresh_ids().new_ulid(),
    )


def test_no_code_write_is_unknown_outcome_with_exact_message() -> None:
    assert _mapper().map(_reply(None, "unexpected"), effect=W, tool="idea_calculate", op_id="op-9") == ErrorDetail(
        code=C.TIMEOUT_UNKNOWN_OUTCOME, message="no code: unexpected", retryable=False, op_id="op-9"
    )


@pytest.mark.parametrize("effect", [R, W])
def test_no_code_on_analysis_is_unknown_outcome(effect: CallEffect) -> None:
    # no-code analysis branch of map(): _ANALYSIS_NO_CODE_TOOLS, spec 4.8 "write or analysis"
    detail = _mapper().map(_reply(None, "unexpected"), effect=effect, tool="idea_native_calculate", op_id="op-a")
    assert detail == ErrorDetail(
        code=C.TIMEOUT_UNKNOWN_OUTCOME, message="no code: unexpected", retryable=False, op_id="op-a"
    )


def test_empty_code_string_read_is_internal_with_incident() -> None:
    # "" is a code that no row names: an unknown code is INTERNAL on a read
    detail = _mapper().map(_reply("", "text"), effect=R, tool="idea_status", op_id="op")
    assert detail.code is C.INTERNAL
    assert detail.incident_id == _fresh_ids().new_ulid()


def test_unknown_code_with_empty_message_keeps_the_code_prefix() -> None:
    assert _map("brand_new_code", W, "idea_calculate", message="") == ErrorDetail(
        code=C.INTERNAL,
        message="brand_new_code: ",
        retryable=False,
        incident_id=_fresh_ids().new_ulid(),
    )


def test_host_error_with_empty_message_keeps_the_code_prefix() -> None:
    assert _map("iom_error", R, "idea_native_get_loads", message="") == ErrorDetail(
        code=C.HOST_ERROR,
        message="iom_error: ",
        retryable=False,
        host_code="iom_error",
        host_method="idea_native_get_loads",
    )


def test_op_id_is_passed_through_unchanged() -> None:
    detail = _mapper().map(_reply("timeout", "t"), effect=W, tool="idea_native_set_loads", op_id="op-xyz-42")
    assert detail.op_id == "op-xyz-42"


def test_internal_incident_ids_are_the_source_ids_in_order() -> None:
    mapper = _mapper()
    first = mapper.map(_reply("read_only"), effect=R, tool="idea_open_project", op_id="op")
    second = mapper.map(_reply("read_only"), effect=R, tool="idea_open_project", op_id="op")
    source = _fresh_ids()
    assert first.incident_id == source.new_ulid()
    assert second.incident_id == source.new_ulid()
    assert first.incident_id != second.incident_id


def test_internal_is_logged_once_at_error_with_incident_and_tool(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG, logger=errors_mod.__name__):
        detail = _mapper().map(_reply("script_disabled"), effect=R, tool="idea_status", op_id="op")
    records = [r for r in caplog.records if r.name == errors_mod.__name__]
    assert len(records) == 1
    assert records[0].levelno == logging.ERROR
    assert records[0].getMessage() == "unmapped host error"
    assert vars(records[0])["incident_id"] == detail.incident_id
    assert vars(records[0])["tool"] == "idea_status"


def test_mapped_errors_are_not_logged(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG, logger=errors_mod.__name__):
        _map("timeout", W, "idea_calculate", message="x")
        _map("iom_error", R, "idea_status")
        _map(None, W, "idea_calculate")
    assert [r for r in caplog.records if r.name == errors_mod.__name__] == []


@pytest.mark.parametrize(
    "message", ["licen", "seat", "LICENSE", "Seat", "licence expired", "no SEAT left", "unlicensed"]
)
def test_license_hint_when_licen_or_seat_appears(message: str) -> None:
    # §4.9: "licen" alone, "seat" alone, mixed case, both spellings
    assert license_seat_hint(message) == LICENSE_HINT


@pytest.mark.parametrize("message", ["", "service down", "licnse sea"])
def test_no_license_hint_without_licen_or_seat(message: str) -> None:
    assert license_seat_hint(message) is None


def test_license_hint_on_a_refusal_is_exact() -> None:
    detail = _map("service_unavailable", W, "idea_calculate", message="refused: no license seat")
    assert detail == ErrorDetail(
        code=C.HOST_NOT_CONNECTED,
        message="service_unavailable: refused: no license seat",
        retryable=True,
        hint=LICENSE_HINT,
    )


def test_license_hint_applies_to_internal_too() -> None:
    detail = _mapper().map(_reply("read_only", "no seat"), effect=R, tool="idea_open_project", op_id="op")
    assert detail.code is C.INTERNAL
    assert detail.hint == LICENSE_HINT
    assert detail.incident_id == _fresh_ids().new_ulid()


def test_no_hint_on_a_timeout_without_license_words() -> None:
    assert _map("timeout", R, "idea_status", message="slow").hint is None


def test_message_of_exactly_1990_characters_is_kept_whole() -> None:
    # "iom_error: " is 11 characters; 11 + 1979 = 1990
    detail = _map("iom_error", R, "idea_native_get_loads", message="a" * 1979)
    assert len(detail.message) == 1990
    assert detail.message == "iom_error: " + "a" * 1979


def test_message_of_1989_characters_is_kept_whole() -> None:
    detail = _map("iom_error", R, "idea_native_get_loads", message="a" * 1978)
    assert detail.message == "iom_error: " + "a" * 1978


def test_message_one_over_the_limit_is_cut_to_1990() -> None:
    detail = _map("iom_error", R, "idea_native_get_loads", message="a" * 1980)
    assert len(detail.message) == 1990
    assert detail.message == "iom_error: " + "a" * 1979


def test_long_message_is_cut_to_its_prefix_and_keeps_the_code() -> None:
    detail = _map("iom_error", W, "idea_native_set_loads", message="b" * 3000)
    assert detail.message == "iom_error: " + "b" * 1979
    assert detail.host_code == "iom_error"
    assert detail.host_method == "idea_native_set_loads"


def test_no_code_long_message_is_cut_to_1990() -> None:
    detail = _mapper().map(_reply(None, "c" * 3000), effect=R, tool="idea_status", op_id="op")
    assert len(detail.message) == 1990
    assert detail.message == "no code: " + "c" * 1981


def test_host_method_of_200_characters_is_kept_whole() -> None:
    # ErrorDetail.host_method max_length is 200 (eng_contract/errors.py)
    tool = "idea_" + "t" * 195
    detail = _map("iom_error", W, tool)
    assert len(detail.host_method or "") == 200
    assert detail.host_method == tool


def test_host_method_of_201_characters_is_cut_to_200() -> None:
    tool = "idea_" + "t" * 195 + "Z"
    detail = _map("idea_error", W, tool)
    assert detail.host_method == "idea_" + "t" * 195
    assert detail.host_code == "idea_error"
