"""The idea-statica-mcp error table (plan 0020 T4; spec 0020 section 4.8, AC14).

Purpose: map a server failure envelope (`{"ok": false, "error": {...}}`, the `ErrorDetail` fields of
`idea-statica-mcp@5c154b5:src/idea_statica_mcp/kinds/envelope.py`) to a contract error. Every server code passes
through to the same contract code with the contract retryable rule, except the rows of the spec table:
a REST license-seat refusal (`PRECONDITION_FAILED` with `precondition: license_seat`, a precondition the
contract does not name) is `HOST_NOT_CONNECTED` with a seat hint; `host_code` and `host_method` are carried
only on `HOST_ERROR` and `HOST_BUSY` (the only codes the contract allows them on); `op_id` is carried on
`TIMEOUT_UNKNOWN_OUTCOME` (and on a server `CONFLICT`) from the reply when the server sent one, else the
caller's `op_id`. A reply that is neither a valid failure envelope nor a code the contract twins is
`INTERNAL` with a new incident id; no precondition outside the contract vocabulary is invented. `HOST_ERROR`
is never retryable (spec 0020 section 4.8); every other code takes its retryable flag from the contract
retry rules (`eng_contract.errors.RETRY_RULES`), which the server mirrors.

Timeouts (spec 0020 section 4.8, AC15): the server pre-splits its own timeouts (a non-mutating call answers
`TIMEOUT_NO_EFFECT`, a mutating call `TIMEOUT_UNKNOWN_OUTCOME` with its `op_id`), and those pass through the
table above. A client-side timeout that never reached the server as a reply is mapped by `timeout_detail`:
a read and `idea_run_calculation` (non-mutating in the server, no server `op_id`, B-783) give
`TIMEOUT_NO_EFFECT`; every other write gives `TIMEOUT_UNKNOWN_OUTCOME` with the caller's `op_id`. After any
timeout the host is wedged for that model (`apply_timeout` on the shared `HostHealth`): a write is decided by
reconciling its `op_id`, a calculation by a status read (`clear_wedged_after_status_read`); the server itself
answers `HOST_WEDGED` until the stuck call returns. Units: none. Errors: none raised.
"""

import logging
import re
from collections.abc import Mapping
from typing import Any

from eng_contract.errors import ContractError, ErrorCode, ErrorDetail, Precondition
from eng_contract.ids import IdSource
from eng_contract.mcp import extract_raw_reply
from pydantic import JsonValue

from eng_harness.adapters._errors import ErrorReply, HostHealth
from eng_harness.servers import CallEffect

__all__ = [
    "CALCULATION_TOOL",
    "IDEA_STATICA_ERROR_TABLE",
    "LICENSE_SEAT_HINT",
    "SERVER_ERROR_CODES",
    "IdeaStaticaErrorMapper",
    "apply_timeout",
    "clear_wedged_after_status_read",
    "parse_idea_statica_error_reply",
    "timeout_detail",
]

_LOG = logging.getLogger(__name__)

SERVER_ERROR_CODES = frozenset(
    {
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
)
"""The closed server vocabulary (`idea-statica-mcp@5c154b5:src/idea_statica_mcp/kinds/envelope.py`)."""

_C = ErrorCode
IDEA_STATICA_ERROR_TABLE: dict[str, ErrorCode] = {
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
"""Server code to contract code (pass-through); `PRECONDITION_FAILED` is decided by the mapper on the
precondition, because the server vocabulary (`license_seat` included) is wider than the contract's."""

_CONTRACT_PRECONDITIONS: dict[str, Precondition] = {
    "model_open": Precondition.model_open,
    "model_saved": Precondition.model_saved,
    "analysis_current": Precondition.analysis_current,
    "units_verified": Precondition.units_verified,
    "local_workspace": Precondition.local_workspace,
}
"""Preconditions the contract names: passed through on `PRECONDITION_FAILED` (spec 0020 section 4.8)."""

LICENSE_SEAT_HINT = "No IDEA StatiCa license seat is available; free a license seat and retry."
"""Hint naming the seat on every license-seat mapping to `HOST_NOT_CONNECTED` (spec 0020 section 4.9, AC16)."""

_MAX = 200  # ErrorDetail.host_code, host_method and op_id limit
_MAX_TEXT = 2000  # ErrorDetail.hint limit
_FIELD_PATH = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*|\[(0|[1-9][0-9]*)\])*$")


def _text(data: Mapping[str, Any], key: str) -> str | None:
    value = data.get(key)
    return value if isinstance(value, str) and value else None


def _host_text(data: Mapping[str, Any], key: str) -> str | None:
    value = data.get(key)
    if isinstance(value, str) and value:
        return value[:_MAX]
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)[:_MAX]
    return None


def _field_path(data: Mapping[str, Any]) -> str | None:
    value = _text(data, "field")
    if value is not None and len(value) <= 512 and _FIELD_PATH.match(value):
        return value
    return None


def _mentions_seat(*texts: str | None) -> bool:
    return any("licen" in text.lower() or "seat" in text.lower() for text in texts if text)


def parse_idea_statica_error_reply(result: Mapping[str, Any]) -> ErrorReply | None:
    """The error of an idea-statica-mcp tool result, or `None` when it is not an `isError` result.

    The server serializes the failure envelope (`{"ok": false, "error": {...}}`) as the text block (and as
    structured content), so the `error` object is unwrapped here and its `precondition`, `hint`, `field`,
    `retryable`, `host_code`, `host_method`, `op_id` and `incident_id` are kept in `data` for the mapper.
    An `isError` result that is no valid failure envelope keeps `code=None`, which the mapper reads as
    `INTERNAL` (spec 0020 section 4.8, last row).
    """
    raw = extract_raw_reply(result)
    if not raw.is_error:
        return None
    body = raw.json_texts[0] if len(raw.json_texts) == 1 else None
    error = body.get("error") if isinstance(body, dict) and body.get("ok") is False else None
    if not isinstance(error, dict):
        return ErrorReply(code=None, message="\n".join(raw.texts), data={})
    data: dict[str, JsonValue] = {}
    for key in ("precondition", "hint", "field", "host_code", "host_method", "op_id", "incident_id"):
        value = error.get(key)
        if isinstance(value, str) and value:
            data[key] = value
        elif isinstance(value, int) and not isinstance(value, bool) and key in ("host_code", "host_method"):
            data[key] = str(value)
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


class IdeaStaticaErrorMapper:
    """Maps idea-statica-mcp error replies by the table of spec 0020 section 4.8."""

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
        precondition = _text(data, "precondition")
        if reply.code == "PRECONDITION_FAILED" and precondition == "license_seat":
            code = ErrorCode.HOST_NOT_CONNECTED  # the contract has no license_seat precondition (spec 4.9)
        elif (
            reply.code == "PRECONDITION_FAILED" and precondition is not None and precondition in _CONTRACT_PRECONDITIONS
        ):
            code = ErrorCode.PRECONDITION_FAILED
            extra["precondition"] = _CONTRACT_PRECONDITIONS[precondition]
        elif reply.code == "PRECONDITION_FAILED":
            code = ErrorCode.INTERNAL  # a precondition the contract lacks is not invented
        elif (row := IDEA_STATICA_ERROR_TABLE.get(reply.code or "")) is not None:
            code = row
        else:
            code = ErrorCode.INTERNAL
        if (field := _field_path(data)) is not None and code is not ErrorCode.INTERNAL:
            extra["field"] = field
        if code is ErrorCode.TIMEOUT_UNKNOWN_OUTCOME:
            extra["op_id"] = (_text(data, "op_id") or op_id)[:_MAX]
        elif code is ErrorCode.CONFLICT and (conflict_op := _text(data, "op_id")) is not None:
            extra["op_id"] = conflict_op[:_MAX]
        if code is ErrorCode.INTERNAL:
            incident = _text(data, "incident_id")
            extra["incident_id"] = (
                incident[:64]
                if incident is not None and len(incident) <= 64 and reply.code == "INTERNAL"
                else self._ids.new_ulid()
            )
            _LOG.error("unmapped host error", extra={"incident_id": extra["incident_id"], "tool": tool})
        hint = _text(data, "hint")
        seat_refusal = code is ErrorCode.HOST_NOT_CONNECTED and (
            precondition == "license_seat" or _mentions_seat(reply.message, hint)
        )
        if seat_refusal and (hint is None or "seat" not in hint.lower()):
            hint = f"{LICENSE_SEAT_HINT} {hint}".strip() if hint else LICENSE_SEAT_HINT
        if hint:
            extra["hint"] = hint[:_MAX_TEXT]
        if code in (ErrorCode.HOST_ERROR, ErrorCode.HOST_BUSY):
            if (host_code := _host_text(data, "host_code")) is not None:
                extra["host_code"] = host_code
            if (host_method := _host_text(data, "host_method")) is not None:
                extra["host_method"] = host_method
        retryable = False if code is ErrorCode.HOST_ERROR else None
        return ContractError(code, shown, retryable=retryable, **extra).detail


CALCULATION_TOOL = "idea_run_calculation"
"""The one analysis tool: non-mutating in the server and without a server `op_id` (B-783, spec 0020 AC11)."""


def timeout_detail(*, tool: str, effect: CallEffect, op_id: str) -> ErrorDetail:
    """The contract error of a client-side timeout of `tool` that never arrived as a server reply (AC15).

    A read gives `TIMEOUT_NO_EFFECT`; `idea_run_calculation` gives `TIMEOUT_NO_EFFECT` whatever its call
    effect, because the server runs it as a non-mutating call and takes no `op_id`; any other write
    (`idea_set_load_effects`, `idea_apply_joint_loads`, every other mutating tool) gives
    `TIMEOUT_UNKNOWN_OUTCOME` carrying the caller's `op_id` for reconciliation.
    """
    if tool == CALCULATION_TOOL:
        return ContractError(
            ErrorCode.TIMEOUT_NO_EFFECT,
            f"{tool} timed out; the outcome is unknown until a status read decides it "
            "and it is never re-run automatically",
        ).detail
    if effect is CallEffect.READ:
        return ContractError(
            ErrorCode.TIMEOUT_NO_EFFECT,
            f"{tool} timed out before taking effect",
        ).detail
    return ContractError(
        ErrorCode.TIMEOUT_UNKNOWN_OUTCOME,
        f"{tool} timed out; the outcome is unknown until op_id {op_id} is reconciled",
        op_id=op_id[:_MAX],
    ).detail


def apply_timeout(
    health: HostHealth,
    host_key: str,
    *,
    tool: str,
    effect: CallEffect,
    op_id: str,
    bump_epoch: bool = False,
) -> ErrorDetail:
    """`timeout_detail` for `tool`, with the host wedged for this model (`host_key`) until it is decided.

    A write is decided by reconciling its `op_id` (`HostHealth.reconciled`); a calculation timeout is
    decided by a status read (`clear_wedged_after_status_read`). `bump_epoch` is for a timeout the adapter
    observes itself, where the session did not already increase the epoch (spec 0002 section 4.5.6).
    """
    detail = timeout_detail(tool=tool, effect=effect, op_id=op_id)
    health.mark_wedged(host_key, op_id, bump_epoch=bump_epoch)
    return detail


def clear_wedged_after_status_read(health: HostHealth, host_key: str) -> bool:
    """Free a wedged host once a status read has decided the outstanding timeout; True when one was wedged.

    Status reads are never refused while wedged, so a calculation timeout (`TIMEOUT_NO_EFFECT`, decided by
    `analysis_current` on `idea_get_model_status`) clears here; a write timeout still needs reconciliation
    of its `op_id`, which the caller runs instead of calling this.
    """
    op_id = health.wedged(host_key)
    if op_id is None:
        return False
    health.reconciled(op_id)
    return True
