"""SAFE success-reply shapes: unexpected replies, offline stubs and paging (plan 0017 T5).

The spec 0017 section 4.7 error table lives once in `_session_ops` (`SafeErrorMapper`,
`parse_safe_error_reply`, reused here so the mapping has a single home); this module
adds the success-envelope layer the model-state reader needs. A reply whose shape does
not match the tool's `outputSchema` is `HOST_ERROR` (`UNEXPECTED_REPLY`) with the tool
as `host_method`; a well-formed reply the server invented with no host behind it
(`provenance.adapter == "fake"`, the server's fake-host mode) is `HOST_ERROR`
(`OFFLINE_STUB`); a page with `complete: false` is `LIMIT_EXCEEDED` with the received
count and nothing is stored (spec 0017 AC10, AC13). Units: none.
"""

from collections.abc import Mapping
from typing import Any, NoReturn

from eng_contract.errors import ContractError, ErrorCode
from eng_contract.mcp import extract_raw_reply

from eng_harness.adapters.safe_mcp._session_ops import SafeErrorMapper, parse_safe_error_reply

__all__ = ["SafeErrorMapper", "page_items", "parse_safe_error_reply", "success_body"]

_FAKE_ADAPTER = "fake"  # the adapter the server reports with no SAFE behind the reply


def _bad_reply(tool: str, message: str, *, host_code: str) -> NoReturn:
    """Raise `HOST_ERROR` (`UNEXPECTED_REPLY` or `OFFLINE_STUB`) naming the tool."""
    raise ContractError(
        ErrorCode.HOST_ERROR, f"{tool}: {message}", retryable=False, host_code=host_code, host_method=tool
    )


def success_body(result: Mapping[str, Any], *, tool: str) -> dict[str, Any]:
    """The success envelope body of a safe-mcp reply; `UNEXPECTED_REPLY` or `OFFLINE_STUB`.

    Every tool `outputSchema` carries a `data` object, so a missing or unusable one
    is a shape mismatch. Error replies are mapped by the caller first (the session
    pattern); a bare unexpected shape here is `UNEXPECTED_REPLY`, never `OFFLINE_STUB`
    (the stub flag needs a well-formed envelope).
    """
    raw = extract_raw_reply(result)
    body = raw.json_texts[0] if len(raw.json_texts) == 1 and not raw.other_blocks else None
    if raw.is_error or not isinstance(body, dict) or body.get("ok") is not True:
        _bad_reply(tool, "the host reply does not match the tool schema", host_code="UNEXPECTED_REPLY")
    if not isinstance(body.get("data"), dict):
        _bad_reply(tool, "the host reply carries no data object", host_code="UNEXPECTED_REPLY")
    provenance = body.get("provenance")
    adapter = provenance.get("adapter") if isinstance(provenance, dict) else None
    if adapter == _FAKE_ADAPTER:
        _bad_reply(tool, "the server invented the reply with no host behind it", host_code="OFFLINE_STUB")
    return body


def page_items(body: Mapping[str, Any], *, tool: str) -> tuple[list[dict[str, Any]], bool]:
    """The `(items, truncated)` of a paged list reply; `LIMIT_EXCEEDED` on `complete: false`.

    The body passed `success_body`, so `data` is an object; the page shape below is
    checked here.

    Raises:
        ContractError: `LIMIT_EXCEEDED` with the received count when the page is
            incomplete (nothing is stored); `HOST_ERROR` (`UNEXPECTED_REPLY`) for
            any other shape.
    """
    data = body["data"]
    rows = data.get("items")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        _bad_reply(tool, "the host reply carries no item list", host_code="UNEXPECTED_REPLY")
    summary = body.get("summary")
    if not isinstance(summary, dict):
        _bad_reply(tool, "the host reply carries no summary", host_code="UNEXPECTED_REPLY")
    complete = body.get("complete", True)
    if not isinstance(complete, bool):
        _bad_reply(tool, "the host reply carries no complete flag", host_code="UNEXPECTED_REPLY")
    if not complete:
        raise ContractError(ErrorCode.LIMIT_EXCEEDED, f"{tool}: the host page is incomplete", received=len(rows))
    truncated = summary.get("truncated", False)
    if not isinstance(truncated, bool):
        _bad_reply(tool, "the host reply carries no truncation flag", host_code="UNEXPECTED_REPLY")
    return [dict(row) for row in rows], truncated
