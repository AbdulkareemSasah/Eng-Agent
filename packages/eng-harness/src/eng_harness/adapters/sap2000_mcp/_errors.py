"""The sap2000-mcp error table (plan 0018 T3; spec 0018 section 4.8, AC6 to AC8).

Purpose: map a sap2000-mcp error reply to a contract error. Units: none. Errors: none raised; an unknown code, a
code the contract has no twin for, or a `PRECONDITION_FAILED` whose precondition is missing or unknown is
`INTERNAL` with a new incident id. Interim (the eng-contract minor for `server_owned_instance` has not landed):
`PRECONDITION_FAILED` with `model_unlocked` is `HOST_LOCKED` and with `host_owned` or `host_visible` is
`CONFLICT`, until the minor completes the specified `PRECONDITION_FAILED` mapping; with `model_path_ascii`
(which the contract does not name) it is `HOST_ERROR` with the precondition in `host_code`, as on etabs-mcp.

The server vocabulary is the closed 17-code set of `kinds/envelope.py` (every code twins the contract by name, so
the table passes all of them through); `HOST_ERROR` carries the COM fault in `host_code`/`host_method` and is
never retried. `ErrorReply` carries no precondition, so the adapter parses the sap2000 failure envelope with
`parse_sap_error_reply` (the `error` object unwrapped, its `precondition`, `hint`, `field`, `op_id`, `host_code`
and `host_method` kept in `data`) and maps that.
"""

import logging
from collections.abc import Mapping
from typing import Any

from eng_contract.errors import ContractError, ErrorCode, ErrorDetail, Precondition
from eng_contract.ids import IdSource
from eng_contract.mcp import extract_raw_reply
from pydantic import JsonValue

from eng_harness.adapters._errors import ErrorReply
from eng_harness.servers import CallEffect

__all__ = ["SAP2000_ERROR_TABLE", "SapErrorMapper", "parse_sap_error_reply"]

_LOG = logging.getLogger(__name__)

_C = ErrorCode
SAP2000_ERROR_TABLE: dict[str, ErrorCode] = {
    "INVALID_ARGUMENT": _C.INVALID_ARGUMENT,
    "OUT_OF_RANGE": _C.OUT_OF_RANGE,
    "UNIT_MISMATCH": _C.UNIT_MISMATCH,
    "NOT_FOUND": _C.NOT_FOUND,
    "CONFLICT": _C.CONFLICT,
    "CONFIRMATION_REQUIRED": _C.CONFIRMATION_REQUIRED,
    "LIMIT_EXCEEDED": _C.LIMIT_EXCEEDED,
    "HOST_NOT_CONNECTED": _C.HOST_NOT_CONNECTED,
    "HOST_BUSY": _C.HOST_BUSY,
    "HOST_WEDGED": _C.HOST_WEDGED,
    "HOST_LOCKED": _C.HOST_LOCKED,
    "HOST_ERROR": _C.HOST_ERROR,
    "TIMEOUT_NO_EFFECT": _C.TIMEOUT_NO_EFFECT,
    "TIMEOUT_UNKNOWN_OUTCOME": _C.TIMEOUT_UNKNOWN_OUTCOME,
    "NOT_SUPPORTED_BY_VERSION": _C.NOT_SUPPORTED_BY_VERSION,
    "INTERNAL": _C.INTERNAL,
}
"""Server code to contract code; `PRECONDITION_FAILED` is decided by `SapErrorMapper` on the precondition."""

_CONTRACT_PRECONDITIONS: dict[str, Precondition] = {
    "model_open": Precondition.model_open,
    "model_saved": Precondition.model_saved,
    "analysis_current": Precondition.analysis_current,
    "units_verified": Precondition.units_verified,
    "local_workspace": Precondition.local_workspace,
}
"""Preconditions the contract names: passed through on `PRECONDITION_FAILED` (spec 0018 section 4.8)."""

_MAX = 200  # ErrorDetail.host_code and host_method limit


def parse_sap_error_reply(result: Mapping[str, Any]) -> ErrorReply | None:
    """The error of a sap2000-mcp tool result, or `None` when it is not an `isError` result.

    The server serializes the failure envelope (`{"ok": false, "error": {...}}`) as the text block, so the
    shared parser (which reads the top level) cannot see it: the `error` object is unwrapped here and its
    `precondition`, `hint`, `field`, `op_id`, `host_code` and `host_method` are kept in `data` for the mapper.
    """
    raw = extract_raw_reply(result)
    if not raw.is_error:
        return None
    body = raw.json_texts[0] if len(raw.json_texts) == 1 else None
    error = body.get("error") if isinstance(body, dict) else None
    if not isinstance(error, dict):
        return ErrorReply(code=None, message="\n".join(raw.texts), data={})
    data: dict[str, JsonValue] = {}
    for name in ("precondition", "hint", "field", "op_id"):
        value = error.get(name)
        if isinstance(value, str) and value:
            data[name] = value
    host_code = error.get("host_code")
    if isinstance(host_code, str) and host_code:
        data["host_code"] = host_code
    elif isinstance(host_code, int) and not isinstance(host_code, bool):
        data["host_code"] = str(host_code)
    host_method = error.get("host_method")
    if isinstance(host_method, str) and host_method:
        data["host_method"] = host_method
    code = error.get("code")
    message = error.get("message")
    return ErrorReply(
        code=code if isinstance(code, str) and code else None,
        message=message if isinstance(message, str) else "",
        data=data,
    )


class SapErrorMapper:
    """Maps sap2000-mcp error replies by the table of spec 0018 section 4.8."""

    def __init__(self, ids: IdSource) -> None:
        """`ids` gives the incident id of an `INTERNAL` error."""
        self._ids = ids

    def map(self, reply: ErrorReply, *, effect: CallEffect, tool: str, op_id: str) -> ErrorDetail:
        """The contract error for `reply`; the original code and message stay in the message (2000 characters)."""
        del effect  # the server pre-splits timeouts and outcomes; the effect does not change the mapping
        shown = f"{reply.code or 'no code'}: {reply.message}"[:1990]
        data = reply.data
        extra: dict[str, Any] = {}
        code: ErrorCode
        precondition = data.get("precondition")
        precondition = precondition if isinstance(precondition, str) and precondition else None
        if reply.code == "PRECONDITION_FAILED" and precondition == "model_unlocked":
            code = ErrorCode.HOST_LOCKED  # interim; PRECONDITION_FAILED after the eng-contract minor
        elif reply.code == "PRECONDITION_FAILED" and precondition in ("host_owned", "host_visible"):
            code = ErrorCode.CONFLICT  # interim; PRECONDITION_FAILED after the eng-contract minor
        elif reply.code == "PRECONDITION_FAILED" and precondition == "model_path_ascii":
            code = ErrorCode.HOST_ERROR  # interim; the contract names no model_path_ascii precondition
            extra["host_code"] = precondition
        elif reply.code == "PRECONDITION_FAILED" and precondition in _CONTRACT_PRECONDITIONS:
            code = ErrorCode.PRECONDITION_FAILED
            extra["precondition"] = _CONTRACT_PRECONDITIONS[precondition]
        elif (row := SAP2000_ERROR_TABLE.get(reply.code or "")) is not None:
            code = row
        else:
            code = ErrorCode.INTERNAL
        if code is ErrorCode.TIMEOUT_UNKNOWN_OUTCOME:
            extra["op_id"] = op_id
        if code is ErrorCode.INTERNAL:
            extra["incident_id"] = self._ids.new_ulid()
            _LOG.error("unmapped host error", extra={"incident_id": extra["incident_id"], "tool": tool})
        hint = data.get("hint")
        if isinstance(hint, str) and hint:
            extra["hint"] = hint
        if "field" not in extra:
            field = data.get("field")
            if isinstance(field, str) and field:
                extra["field"] = field
        if code is ErrorCode.HOST_ERROR and "host_code" not in extra:
            host_code = data.get("host_code")
            if isinstance(host_code, str) and host_code:
                extra["host_code"] = host_code[:_MAX]
            host_method = data.get("host_method")
            if isinstance(host_method, str) and host_method:
                extra["host_method"] = host_method[:_MAX]
        retryable = False if code is ErrorCode.HOST_ERROR else None
        return ContractError(code, shown, retryable=retryable, **extra).detail
