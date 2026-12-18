"""Map the revit-mcp failure envelope to contract errors (spec 0019 §4.7)."""

import logging
from typing import Literal

from eng_contract.errors import ContractError, ErrorCode, ErrorDetail, Precondition
from eng_contract.ids import IdSource

from eng_harness.adapters._errors import ErrorReply
from eng_harness.servers import CallEffect

__all__ = ["REVIT_MCP_ERROR_TABLE", "RevitMcpErrorMapper", "write_certainty"]

_LOG = logging.getLogger(__name__)
_C = ErrorCode
REVIT_MCP_ERROR_TABLE: dict[str, ErrorCode] = {
    "INVALID_ARGUMENT": _C.INVALID_ARGUMENT,
    "OUT_OF_RANGE": _C.OUT_OF_RANGE,
    "UNIT_MISMATCH": _C.UNIT_MISMATCH,
    "NOT_FOUND": _C.NOT_FOUND,
    "CONFLICT": _C.CONFLICT,
    "CONFIRMATION_REQUIRED": _C.CONFIRMATION_REQUIRED,
    "LIMIT_EXCEEDED": _C.LIMIT_EXCEEDED,
    "HOST_NOT_CONNECTED": _C.HOST_NOT_CONNECTED,
    "HOST_BUSY": _C.HOST_BUSY,
    "HOST_LOCKED": _C.HOST_LOCKED,
    "HOST_ERROR": _C.HOST_ERROR,
    "TIMEOUT_NO_EFFECT": _C.TIMEOUT_NO_EFFECT,
    "TIMEOUT_UNKNOWN_OUTCOME": _C.TIMEOUT_UNKNOWN_OUTCOME,
    "NOT_SUPPORTED_BY_VERSION": _C.NOT_SUPPORTED_BY_VERSION,
    "INTERNAL": _C.INTERNAL,
}
"""Server codes with direct contract twins; preconditions are resolved by the mapper."""

_CONTRACT_PRECONDITIONS: dict[str, Precondition] = {
    "document_open": Precondition.model_open,
    "local_workspace": Precondition.local_workspace,
}
_SERVER_PRECONDITIONS = frozenset({"document_writable", "view_active", "elements_editable", "path_allowed"})
_RETRYABLE = {
    _C.HOST_NOT_CONNECTED,
    _C.HOST_BUSY,
    _C.TIMEOUT_NO_EFFECT,
}
# revit-mcp's _RETRYABLE also includes HOST_LOCKED; spec 0019 §4.7 says it is never retried.
_CERTAIN_PRECONDITIONS = _SERVER_PRECONDITIONS


class RevitMcpErrorMapper:
    """Translate a Revit-MCP error reply without losing the server's useful diagnostics."""

    def __init__(self, ids: IdSource) -> None:
        self._ids = ids

    def map(self, reply: ErrorReply, *, effect: CallEffect, tool: str, op_id: str) -> ErrorDetail:
        """Return a validated contract error detail for one failed tool call."""
        code = reply.code or "no code"
        data = reply.data
        extra: dict[str, object] = {}
        contract_code = REVIT_MCP_ERROR_TABLE.get(code)

        if code == "PRECONDITION_FAILED":
            precondition = data.get("precondition")
            if precondition == "document_open":
                contract_code = _C.PRECONDITION_FAILED
                extra["precondition"] = Precondition.model_open
            elif precondition == "local_workspace":
                contract_code = _C.PRECONDITION_FAILED
                extra["precondition"] = Precondition.local_workspace
            elif isinstance(precondition, str) and precondition in _SERVER_PRECONDITIONS:
                contract_code = _C.HOST_ERROR
                extra["host_code"] = precondition
            else:
                contract_code = _C.INTERNAL
                message_suffix = (
                    f" | precondition={precondition}" if precondition is not None else " | precondition missing"
                )
                message = f"{code}: {reply.message}{message_suffix}"
        if code == "CONFIRMATION_REQUIRED" and data.get("host_code") == "DECLINED_IN_HOST":
            message = "declined in Revit"
        elif not (code == "PRECONDITION_FAILED" and contract_code is _C.INTERNAL):
            message = f"{code}: {reply.message}"
        contract_code = contract_code or _C.INTERNAL

        # The contract has no host_messages field. Keep these server diagnostics in the message.
        host_messages = data.get("host_messages")
        if isinstance(host_messages, list):
            messages = [item for item in host_messages if isinstance(item, str)]
            if messages:
                message += " | " + "; ".join(messages)
        host_code = data.get("host_code")
        if contract_code in (_C.HOST_ERROR, _C.HOST_BUSY) and "host_code" not in extra and isinstance(host_code, str):
            extra["host_code"] = host_code[:200]

        for key in ("field", "expected", "received", "hint"):
            value = data.get(key)
            if value is not None:
                extra[key] = value

        if contract_code is _C.TIMEOUT_UNKNOWN_OUTCOME:
            # The server op id identifies its journal entry; use the call op id if it omitted one.
            server_op_id = data.get("op_id")
            extra["op_id"] = server_op_id if isinstance(server_op_id, str) and server_op_id else op_id
        if contract_code is _C.INTERNAL:
            incident_id = data.get("incident_id")
            extra["incident_id"] = incident_id if isinstance(incident_id, str) and incident_id else self._ids.new_ulid()
            _LOG.error("unmapped Revit-MCP error", extra={"incident_id": extra["incident_id"], "tool": tool})

        if contract_code is _C.INTERNAL and host_code is not None:
            message += f" | host_code={host_code}"
        if data.get("incident_id") and contract_code is not _C.INTERNAL:
            message += f" | incident_id={data['incident_id']}"
        message = message[:1990]
        retryable = contract_code in _RETRYABLE
        if contract_code in (_C.HOST_ERROR, _C.TIMEOUT_UNKNOWN_OUTCOME):
            retryable = False
        del effect  # the caller uses write_certainty with the same effect for reconciliation decisions
        return ContractError(contract_code or _C.INTERNAL, message, retryable=retryable, **extra).detail


def write_certainty(detail: ErrorDetail, *, effect: CallEffect) -> Literal["not_applied", "reconcile"] | None:
    """Return the spec's write outcome certainty, or ``None`` for reads."""
    if effect is CallEffect.READ:
        return None
    if detail.code is _C.TIMEOUT_UNKNOWN_OUTCOME:
        return "reconcile"
    if detail.code is _C.INTERNAL and detail.message.startswith("PRECONDITION_FAILED:"):
        return "not_applied"
    if detail.code in (_C.NOT_FOUND, _C.HOST_ERROR, _C.INTERNAL):
        if detail.code is _C.HOST_ERROR and detail.host_code in _CERTAIN_PRECONDITIONS:
            return "not_applied"
        return "reconcile"
    return "not_applied"
