"""SAFE reply shapes: unexpected replies and offline stubs (plan 0017 T5; spec 0017 AC13).

A reply whose shape does not match the tool's `outputSchema` is `HOST_ERROR`
(`UNEXPECTED_REPLY`) with the tool as `host_method`; a well-formed reply the
server invented with no host behind it (`provenance.adapter == "fake"`, the
server's fake-host mode) is `HOST_ERROR` (`OFFLINE_STUB`). The adapter import is
at the top so a missing module fails the test.
"""

import json
from typing import Any

import pytest
from eng_contract.errors import ContractError, ErrorCode
from mcp import types

from eng_harness.adapters.safe_mcp._errors import success_body

_TOOL = "safe_list_joints"


def _result(body: dict[str, Any], *, adapter: str = "com") -> dict[str, Any]:
    """A non-error tool result carrying `body` (with the harness fake's provenance shape)."""
    body = {
        "ok": True,
        "kind": "safe.joints/1",
        "summary": {},
        "warnings": [],
        "provenance": {
            "tool": f"safe-mcp/{_TOOL}",
            "adapter": adapter,
            "host": {"program": "SAFE", "version": "22.0.0", "pid": 4242},
        },
        **body,
    }
    text = json.dumps(body)
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=text)],
        structured_content=body,
        is_error=False,
    ).model_dump(by_alias=True, mode="json")


@pytest.mark.parametrize(
    "body",
    [
        {"unexpected": 1},  # no envelope at all
        {"ok": True, "kind": "safe.joints/1"},  # no data section
        {"ok": True, "kind": "safe.joints/1", "data": [1, 2]},  # data is not an object
        {"ok": False, "kind": "safe.joints/1", "data": {"items": []}},  # failure flag without isError
    ],
)
def test_unexpected_reply(body: dict[str, Any]) -> None:
    """AC13: a reply whose shape does not match the schema is `UNEXPECTED_REPLY` naming the tool."""
    with pytest.raises(ContractError) as refused:
        success_body(_result(body), tool=_TOOL)
    assert refused.value.detail.code is ErrorCode.HOST_ERROR
    assert refused.value.detail.host_code == "UNEXPECTED_REPLY"
    assert refused.value.detail.host_method == _TOOL
    assert refused.value.detail.retryable is False


def test_offline_stub() -> None:
    """AC13: a well-formed reply invented with no host behind it is `OFFLINE_STUB` naming the tool."""
    with pytest.raises(ContractError) as refused:
        success_body(_result({"data": {"items": []}}, adapter="fake"), tool=_TOOL)
    assert refused.value.detail.code is ErrorCode.HOST_ERROR
    assert refused.value.detail.host_code == "OFFLINE_STUB"
    assert refused.value.detail.host_method == _TOOL
    assert refused.value.detail.retryable is False
    # The live path (the `com` adapter) and a reply without the flag pass through.
    assert success_body(_result({"data": {"items": []}}), tool=_TOOL)["kind"] == "safe.joints/1"
    assert success_body(_result({"data": {"items": []}}, adapter="none"), tool=_TOOL)["kind"] == ("safe.joints/1")
