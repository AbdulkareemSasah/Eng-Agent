"""Revit-MCP read-back and check_model against the synthetic fake (plan 0019 T9; AC19).

The fake under `tests/fakes/revit_mcp/` is driven over stdio JSON-RPC (the pattern of
`test_revit_mcp_state.py`). Writes go through `send_edit` (T8) so the read-back expectations are
built from the real wire arguments; a wrap hook rewrites read replies to force mismatches.
"""

from __future__ import annotations

import asyncio
import copy
import functools
import json
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.issues import Severity

from eng_harness.adapters._args import HostTarget
from eng_harness.adapters._ledger import WriteLedger
from eng_harness.adapters.revit._checks_mcp import (
    check_model,
    check_model_issues,
    expect_write,
    readback_issues,
)
from eng_harness.adapters.revit._edits_mcp import build_edit_args, send_edit
from eng_harness.servers import CallEffect

_FAKE = Path(__file__).resolve().parents[2] / "fakes" / "revit_mcp" / "server.py"
_MODEL_ID = "mdl_fake0001"
_TARGET = HostTarget(product="Revit", pid=4242)
_FAMILY = "Concrete-Rectangular-Column"
_TOLERANCE = 0.01  # the frozen checks.readback_relative_tolerance_ratio value of these tests


class Rpc:
    """Newline-delimited JSON-RPC over the fake's stdio, driven from a private event loop."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self.proc = self.loop.run_until_complete(
            asyncio.create_subprocess_exec(
                sys.executable,
                str(_FAKE),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                limit=2**20,
            )
        )
        self._id = 0
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.request(
            "initialize",
            {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}},
        )
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def send(self, message: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write((json.dumps(message) + "\n").encode())
        self.loop.run_until_complete(self.proc.stdin.drain())

    def readline(self) -> str:
        assert self.proc.stdout is not None
        return self.loop.run_until_complete(asyncio.wait_for(self.proc.stdout.readline(), 30)).decode()

    def wait(self) -> int:
        return self.loop.run_until_complete(asyncio.wait_for(self.proc.wait(), 10))

    def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self._id += 1
        self.send({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params})
        line = self.readline()
        assert line, "the fake closed its output"
        reply = json.loads(line)
        assert reply["id"] == self._id
        result = reply["result"]
        assert isinstance(result, dict)
        return result

    def call(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((tool, dict(arguments)))
        result = self.request("tools/call", {"name": tool, "arguments": arguments})
        return {
            "content": result["content"],
            "structuredContent": result["structuredContent"],
            "isError": bool(result.get("isError")),
        }

    def close(self) -> None:
        assert self.proc.stdin is not None
        if not self.proc.stdin.is_closing():
            self.proc.stdin.close()
        self.wait()
        self.loop.close()


@pytest.fixture
def rpc() -> Iterator[Rpc]:
    client = Rpc()
    yield client
    client.close()


def _prior() -> dict[str, Any]:
    return {
        "elements": [
            {
                "unique_id": "uid-test-col1",
                "element_id": 2000001,
                "type_id": 300001,
                "parameters": [
                    {"key": "b", "name": "b", "storage": "double", "value": 400.0, "unit": "mm"},
                ],
            }
        ],
        "types": [
            {
                "type_id": 300001,
                "unique_id": "type-col-400",
                "family": _FAMILY,
                "name": "400x400",
                "instance_ids": [2000001],
                "parameters": [
                    {"key": "b", "name": "b", "storage": "double", "value": 400.0, "unit": "mm"},
                ],
            },
            {
                "type_id": 300005,
                "unique_id": "type-col-round",
                "family": "Concrete-Circular-Column",
                "name": "D350",
                "instance_ids": [],
                "parameters": [],
            },
        ],
    }


def _host_call(
    rpc: Rpc, wrap: Callable[[str, dict[str, Any], dict[str, Any]], dict[str, Any] | None] | None = None
) -> Any:
    async def call(tool: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
        del effect
        result = await anyio.to_thread.run_sync(functools.partial(rpc.call, tool, arguments))
        if wrap is not None:
            wrapped = wrap(tool, arguments, result)
            if wrapped is not None:
                return wrapped
        return result

    return call


def _run(coro: Any) -> Any:
    return anyio.run(lambda: coro)


def _write(rpc: Rpc, ledger: WriteLedger, kind: str, **kwargs: Any) -> Any:
    """Send one edit through T8 and return `(result, wire_args)`."""
    _, wire = build_edit_args(kind, prior=_prior(), **kwargs)
    result = _run(
        send_edit(_host_call(rpc), ledger, _TARGET, bound_model_id=_MODEL_ID, kind=kind, prior=_prior(), **kwargs)
    )
    return result, wire


def _rewrite(tool_name: str, mutate: Any) -> Any:
    """A wrap hook rewriting one read tool's structured reply in place (deep copy)."""

    def wrap(tool: str, arguments: dict[str, Any], result: dict[str, Any]) -> dict[str, Any] | None:
        del arguments
        if tool != tool_name:
            return None
        body = copy.deepcopy(result["structuredContent"])
        if not body.get("ok"):
            return None
        mutate(body["data"])
        return {"structuredContent": body, "content": result["content"], "isError": False}

    return wrap


def test_mismatch(rpc: Rpc, tmp_path: Path) -> None:
    """AC19: a differing read-back is READBACK_MISMATCH; unreadable is READBACK_UNAVAILABLE."""
    ledger = WriteLedger(tmp_path / "run")
    _, wire = _write(
        rpc,
        ledger,
        "set_family_type_parameters",
        type_id=300001,
        parameter_name="b",
        value_mm=450.0,
        expected_instances=[2000001],
    )
    expects = expect_write("revit_set_family_type_parameters", wire)
    # The fake applied 450, so the read-back passes at the basis tolerance.
    ok = _run(readback_issues(_host_call(rpc), expects, tolerance_ratio=_TOLERANCE))
    assert ok == []
    # Within the tolerance band (450 * 1.005) still passes.
    near = _run(
        readback_issues(
            _host_call(
                rpc, wrap=_rewrite("revit_get_type_parameters", lambda d: d["parameters"][0].update(value=452.0))
            ),
            expects,
            tolerance_ratio=_TOLERANCE,
        )
    )
    assert near == []
    # Outside the band is a mismatch (error).
    bad = _run(
        readback_issues(
            _host_call(
                rpc, wrap=_rewrite("revit_get_type_parameters", lambda d: d["parameters"][0].update(value=999.0))
            ),
            expects,
            tolerance_ratio=_TOLERANCE,
        )
    )
    assert [issue.code for issue in bad] == ["READBACK_MISMATCH"]
    assert bad[0].severity is Severity.ERROR
    # Without the basis tolerance a length cannot be judged.
    blind = _run(readback_issues(_host_call(rpc), expects, tolerance_ratio=None))
    assert [issue.code for issue in blind] == ["READBACK_UNAVAILABLE"]


def test_readback_unavailable_and_element_missing(rpc: Rpc, tmp_path: Path) -> None:
    """AC19: a failed read is READBACK_UNAVAILABLE; a missing element after retype is ELEMENT_MISSING."""
    ledger = WriteLedger(tmp_path / "run")
    _, wire = _write(
        rpc,
        ledger,
        "set_element_parameters",
        element_ids=[2000001],
        parameter_name="b",
        value_mm=410.0,
    )
    expects = expect_write("revit_set_element_parameters", wire)

    def broken(tool: str, arguments: dict[str, Any], result: dict[str, Any]) -> dict[str, Any] | None:
        del arguments
        if tool != "revit_get_element_parameters":
            return None
        body = copy.deepcopy(result["structuredContent"])
        body["ok"] = False
        body["error"] = {"code": "HOST_ERROR", "message": "read failed", "retryable": False}
        return {"structuredContent": body, "content": result["content"], "isError": True}

    issues = _run(readback_issues(_host_call(rpc, wrap=broken), expects, tolerance_ratio=_TOLERANCE))
    assert [issue.code for issue in issues] == ["READBACK_UNAVAILABLE"]
    assert issues[0].severity is Severity.ERROR
    # An element that is gone after a type assignment is ELEMENT_MISSING, not a mismatch.
    ghost = expect_write(
        "revit_set_element_type",
        {"items": [{"element": {"unique_id": "uid-gone"}, "type": {"unique_id": "type-col-round"}}]},
    )
    missing = _run(readback_issues(_host_call(rpc), ghost, tolerance_ratio=_TOLERANCE))
    assert [issue.code for issue in missing] == ["ELEMENT_MISSING"]
    assert missing[0].severity is Severity.ERROR


def test_check_model_issues(rpc: Rpc, tmp_path: Path) -> None:
    """AC19: check_model codes map 1:1 grouped; increased warnings and outside change are added."""
    del tmp_path
    call = _host_call(rpc)
    summary, issues = _run(check_model(call, [], tolerance_ratio=_TOLERANCE, pre_image_warnings=[]))
    codes = [issue.code for issue in issues]
    assert "HOST_WARNING" in codes
    assert "REVIT_WARNINGS_INCREASED" in codes
    assert summary.clean is True
    assert summary.errors == 0
    # With the pre-image already holding the warning, no increase is reported.
    _, issues2 = _run(
        check_model(
            call,
            [],
            tolerance_ratio=_TOLERANCE,
            pre_image_warnings=[{"code": "WALL_JOIN", "count": 1}],
            model_changed_outside=True,
        )
    )
    codes2 = [issue.code for issue in issues2]
    assert "REVIT_WARNINGS_INCREASED" not in codes2
    assert "MODEL_CHANGED_OUTSIDE" in codes2
    # Pure mapping of one server reply: 1:1 codes by server severity, HOST_WARNING grouped.
    result: dict[str, Any] = {
        "structuredContent": {
            "ok": True,
            "kind": "revit.check_model/1",
            "summary": {"issue_count": 4, "errors": 1, "warnings": 3},
            "data": {
                "issues": [
                    {
                        "code": "ELEMENT_WITHOUT_TYPE",
                        "severity": "error",
                        "message": "structural element has no valid type",
                        "elements": ["uid-x"],
                    },
                    {"code": "HOST_WARNING", "severity": "warning", "message": "overlap", "elements": ["uid-a"]},
                    {"code": "HOST_WARNING", "severity": "warning", "message": "overlap", "elements": ["uid-b"]},
                    {"code": "MODEL_CHANGED_OUTSIDE", "severity": "warning", "message": "revision moved"},
                ],
                "total": 4,
            },
            "complete": True,
            "warnings": [],
            "provenance": {
                "tool": "revit-mcp/revit_check_model",
                "tool_version": "1.0.0rc1",
                "host": {
                    "program": "Revit",
                    "version": "2026",
                    "pid": 1,
                    "addin_version": "0",
                    "document": None,
                    "model_id": None,
                    "model_revision": None,
                },
            },
        },
        "content": [],
        "isError": False,
    }
    mapped_summary, mapped = check_model_issues(result)
    assert [issue.code for issue in mapped] == ["ELEMENT_WITHOUT_TYPE", "HOST_WARNING", "MODEL_CHANGED_OUTSIDE"]
    assert mapped[0].severity is Severity.ERROR
    assert "uid-a" in mapped[1].message
    assert "uid-b" in mapped[1].message
    assert (mapped_summary.errors, mapped_summary.warnings, mapped_summary.clean) == (1, 2, False)
    assert mapped[0].subject.id == "uid-x"
    # A server summary that disagrees with its issues is HOST_ERROR.
    result["structuredContent"]["summary"]["errors"] = 0
    with pytest.raises(ContractError) as caught:
        check_model_issues(result)
    assert caught.value.detail.code is ErrorCode.HOST_ERROR
