"""The etabs-mcp error table (plan 0016 T1; spec 0016 section 4.8, AC7).

Purpose: map an etabs-mcp error reply to a contract error. Units: none. Errors: none raised; an unknown code, a
code the contract has no twin for, or a `PRECONDITION_FAILED` whose precondition is missing or unknown is
`INTERNAL` with a new incident id. Interim (the eng-contract minor for `model_path_ascii` and `host_visible`
has not landed): `PRECONDITION_FAILED` with `model_unlocked` is `HOST_LOCKED` and with `host_owned` is
`CONFLICT`; with `model_path_ascii` or `host_visible` it is `HOST_ERROR` with the precondition in `host_code`,
never retried, until the minor completes the specified `PRECONDITION_FAILED` mapping.

The server vocabulary is `src/etabs_mcp/errors.py` (`ErrorCode`, `Precondition`); the pass-through rows below
name the codes the contract twins (`HOST_BUSY` and `HOST_WEDGED` included). `ErrorReply` carries no precondition,
so the adapter parses the etabs failure envelope with `parse_etabs_error_reply` (the `error` object unwrapped,
its `precondition`, `hint`, `host_code` and `host_method` kept in `data`) and maps that.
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

__all__ = ["ETABS_ERROR_TABLE", "EtabsErrorMapper", "parse_etabs_error_reply"]

_LOG = logging.getLogger(__name__)

_C = ErrorCode
ETABS_ERROR_TABLE: dict[str, ErrorCode] = {
    "INVALID_ARGUMENT": _C.INVALID_ARGUMENT,
    "OUT_OF_RANGE": _C.INTERNAL,  # the contract has no twin
    "UNIT_MISMATCH": _C.INTERNAL,  # the contract has no twin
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
"""Server code to contract code; `PRECONDITION_FAILED` is decided by `EtabsErrorMapper` on the precondition."""

_CONTRACT_PRECONDITIONS: dict[str, Precondition] = {
    "model_open": Precondition.model_open,
    "model_saved": Precondition.model_saved,
    "analysis_current": Precondition.analysis_current,
    "units_verified": Precondition.units_verified,
    "local_workspace": Precondition.local_workspace,
}
"""Preconditions the contract names: passed through on `PRECONDITION_FAILED` (spec 0016 section 4.8)."""

_MAX = 200  # ErrorDetail.host_code and host_method limit


def parse_etabs_error_reply(result: Mapping[str, Any]) -> ErrorReply | None:
    """The error of an etabs-mcp tool result, or `None` when it is not an `isError` result.

    The server serializes the failure envelope (`{"ok": false, "error": {...}}`) as the text block, so the
    shared parser (which reads the top level) cannot see it: the `error` object is unwrapped here and its
    `precondition`, `hint`, `host_code` and `host_method` are kept in `data` for the mapper.
    """
    raw = extract_raw_reply(result)
    if not raw.is_error:
        return None
    body = raw.json_texts[0] if len(raw.json_texts) == 1 else None
    error = body.get("error") if isinstance(body, dict) else None
    if not isinstance(error, dict):
        return ErrorReply(code=None, message="\n".join(raw.texts), data={})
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
    retryable = error.get("retryable")
    if isinstance(retryable, bool):
        data["retryable"] = retryable
    code = error.get("code")
    message = error.get("message")
    return ErrorReply(
        code=code if isinstance(code, str) and code else None,
        message=message if isinstance(message, str) else "",
        data=data,
    )


class EtabsErrorMapper:
    """Maps etabs-mcp error replies by the table of spec 0016 section 4.8."""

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
        elif reply.code == "PRECONDITION_FAILED" and precondition == "host_owned":
            code = ErrorCode.CONFLICT  # interim; PRECONDITION_FAILED after the eng-contract minor
        elif reply.code == "PRECONDITION_FAILED" and precondition in ("model_path_ascii", "host_visible"):
            code = ErrorCode.HOST_ERROR  # interim; PRECONDITION_FAILED after the eng-contract minor
            extra["host_code"] = precondition
        elif reply.code == "PRECONDITION_FAILED" and precondition in _CONTRACT_PRECONDITIONS:
            code = ErrorCode.PRECONDITION_FAILED
            extra["precondition"] = _CONTRACT_PRECONDITIONS[precondition]
        elif (row := ETABS_ERROR_TABLE.get(reply.code or "")) is not None:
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
        # HOST_ERROR is the contract's `depends` code: the server decides (its launch failure is retryable),
        # so its flag passes through when present; every other code takes the contract rule's value.
        server_retryable = data.get("retryable")
        if code is ErrorCode.HOST_ERROR and isinstance(server_retryable, bool):
            retryable: bool | None = server_retryable
        elif code is ErrorCode.HOST_ERROR:
            retryable = False
        else:
            retryable = None
        return ContractError(code, shown, retryable=retryable, **extra).detail
