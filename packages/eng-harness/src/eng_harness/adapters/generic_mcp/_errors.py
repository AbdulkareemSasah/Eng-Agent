"""The generic-MCP error table (plan 0022 T4; spec 0022 section 4.6, AC10).

Purpose: map a profiled server's error reply to a contract error. Every server code passes through to the same
contract code with the same retryable flag, except the precondition rows. An MCP-protocol error and an `isError`
reply map the same way; text with no code maps to `INTERNAL` with an incident id. Units: none. Errors: none
raised; an unknown code, a code the contract has no twin for, or a `PRECONDITION_FAILED` whose precondition is
missing or unknown is `INTERNAL` with a new incident id. Interim (the eng-contract minors for `drawing_open` and
`units_confirmed` have not landed): `drawing_open` is `CONFLICT`; `units_confirmed` (or no precondition with a
units message, the shape the fake serves) is `PRECONDITION_FAILED` with the `units_verified` twin and the units
hint; `path_allowed` is `HOST_ERROR` with the value in `host_code`.

The server vocabulary is the documented failure envelope (`{"ok": false, "error": {...}}`); the pass-through rows
below name the codes the contract twins (`HOST_BUSY` and `HOST_WEDGED` included). `ErrorReply` carries no
precondition, so the adapter parses the failure envelope with `parse_generic_error_reply` (the `error` object
unwrapped, its `precondition`, `hint`, `host_code` and `host_method` kept in `data`) and maps that.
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

__all__ = ["GENERIC_ERROR_TABLE", "GenericErrorMapper", "parse_generic_error_reply"]

_LOG = logging.getLogger(__name__)

_C = ErrorCode
GENERIC_ERROR_TABLE: dict[str, ErrorCode] = {
    "INVALID_ARGUMENT": _C.INVALID_ARGUMENT,
    "OUT_OF_RANGE": _C.OUT_OF_RANGE,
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
"""Server code to contract code; `PRECONDITION_FAILED` is decided by `GenericErrorMapper` on the precondition."""

_CONTRACT_PRECONDITIONS: dict[str, Precondition] = {
    "model_open": Precondition.model_open,
    "model_saved": Precondition.model_saved,
    "analysis_current": Precondition.analysis_current,
    "units_verified": Precondition.units_verified,
    "local_workspace": Precondition.local_workspace,
}
"""Preconditions the contract names: passed through on `PRECONDITION_FAILED` (spec 0022 section 4.6)."""

_MAX = 200  # ErrorDetail.host_code and host_method limit


def parse_generic_error_reply(result: Mapping[str, Any]) -> ErrorReply | None:
    """The error of a profiled-server tool result, or `None` when it is not an `isError` result.

    The server serializes the failure envelope (`{"ok": false, "error": {...}}`) as the text block, so the
    shared parser (which reads the top level) cannot see it: the `error` object is unwrapped here and its
    `precondition`, `hint`, `host_code` and `host_method` are kept in `data` for the mapper. A bare MCP error
    object (`{"error": {...}}`, without the tool-result wrapper) maps the same way (AC10).
    """
    error: Any = None
    if "content" in result or "isError" in result:
        raw = extract_raw_reply(result)
        if not raw.is_error:
            return None
        body = raw.json_texts[0] if len(raw.json_texts) == 1 else None
        if isinstance(body, dict):
            error = body.get("error")
        if not isinstance(error, dict):
            return ErrorReply(code=None, message="\n".join(raw.texts), data={})
    elif isinstance(result.get("error"), dict):
        error = result["error"]
    else:
        return None
    data: dict[str, JsonValue] = {}
    precondition = error.get("precondition")
    if isinstance(precondition, str) and precondition:
        data["precondition"] = precondition
    hint = error.get("hint")
    if isinstance(hint, str) and hint:
        data["hint"] = hint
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


class GenericErrorMapper:
    """Maps profiled-server error replies by the table of spec 0022 section 4.6."""

    def __init__(self, ids: IdSource) -> None:
        """`ids` gives the incident id of an `INTERNAL` error."""
        self._ids = ids

    def map(self, reply: ErrorReply, *, effect: CallEffect, tool: str, op_id: str) -> ErrorDetail:
        """The contract error for `reply`; an unknown outcome carries `op_id`."""
        del effect  # the server pre-splits timeouts and outcomes; the effect does not change the mapping
        shown = f"{reply.code or 'no code'}: {reply.message}"[:1990]
        data = reply.data
        extra: dict[str, Any] = {}
        code: ErrorCode
        precondition = data.get("precondition")
        precondition = precondition if isinstance(precondition, str) and precondition else None
        if reply.code == "PRECONDITION_FAILED" and precondition == "drawing_open":
            code = ErrorCode.CONFLICT  # interim; PRECONDITION_FAILED after the eng-contract minor
        elif reply.code == "PRECONDITION_FAILED" and (
            precondition == "units_confirmed" or (precondition is None and "unit" in reply.message.lower())
        ):
            code = ErrorCode.PRECONDITION_FAILED  # interim; the minor renames units_verified to units_confirmed
            extra["precondition"] = Precondition.units_verified
        elif reply.code == "PRECONDITION_FAILED" and precondition == "path_allowed":
            code = ErrorCode.HOST_ERROR  # interim; HOST_ERROR until the minor names the precondition
            extra["host_code"] = precondition
        elif (
            reply.code == "PRECONDITION_FAILED"
            and precondition is not None
            and (twin := _CONTRACT_PRECONDITIONS.get(precondition)) is not None
        ):
            code = ErrorCode.PRECONDITION_FAILED
            extra["precondition"] = twin
        elif (row := GENERIC_ERROR_TABLE.get(reply.code or "")) is not None:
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
        if code in (ErrorCode.HOST_ERROR, ErrorCode.HOST_BUSY) and "host_code" not in extra:
            host_code = data.get("host_code")
            if isinstance(host_code, str) and host_code:
                extra["host_code"] = host_code[:_MAX]
            elif isinstance(host_code, int) and not isinstance(host_code, bool):
                extra["host_code"] = str(host_code)
            host_method = data.get("host_method")
            if isinstance(host_method, str) and host_method:
                extra["host_method"] = host_method[:_MAX]
        retryable = False if code is ErrorCode.HOST_ERROR else None
        return ContractError(code, shown, retryable=retryable, **extra).detail
