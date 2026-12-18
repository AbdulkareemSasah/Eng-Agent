"""Revit-MCP model-state reader against the synthetic fake as a real process (plan 0019 T6; AC8, AC9, AC11, AC12).

The fake under `tests/fakes/revit_mcp/` is driven over stdio JSON-RPC (the pattern of
`tests/fakes/revit_mcp/test_server.py`); the reader's host call runs each reply exchange in a worker
thread and records every tool and arguments so paging and the no-write-on-mismatch rule are observable.
"""

from __future__ import annotations

import asyncio
import functools
import json
import re
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.kinds import NEUTRAL_KINDS

from eng_harness._kinds import HARNESS_KINDS
from eng_harness.adapters.revit._parameters import load_role_map
from eng_harness.adapters.revit._state_mcp import McpStateReader, check_active_document
from eng_harness.servers import CallEffect

_FAKE = Path(__file__).resolve().parents[2] / "fakes" / "revit_mcp" / "server.py"
_MODEL_ID = "mdl_fake0001"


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
                limit=2**20,  # the 31-tool list is one long line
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


def _role_map() -> Any:
    """The family role map over the fake's families (spec 0019 §4.8 roles, by display name)."""

    def roles(**named: str) -> dict[str, dict[str, Any]]:
        return {name: {"name": value, "status": "candidate"} for name, value in named.items()}

    return load_role_map(
        {
            "Concrete-Rectangular-Column": roles(
                section_b="b", section_h="h", rotation="Cross-Section Rotation", material="Material"
            ),
            "Concrete-Rectangular-Beam": roles(
                section_b="b", section_h="h", rotation="Cross-Section Rotation", material="Material"
            ),
            "Concrete-Circular-Column": roles(section_D="Diameter"),
        }
    )


def _reader(
    rpc: Rpc,
    *,
    page_limit: int = 200,
    wrap: Callable[[str, dict[str, Any], dict[str, Any]], dict[str, Any] | None] | None = None,
) -> McpStateReader:
    async def call(tool: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
        del effect
        result = await anyio.to_thread.run_sync(functools.partial(rpc.call, tool, arguments))
        if wrap is not None:
            wrapped = wrap(tool, arguments, result)
            if wrapped is not None:
                return wrapped
        return result

    return McpStateReader(call=call, role_map=_role_map(), page_limit=page_limit)


def _run(coro: Any) -> Any:
    return anyio.run(lambda: coro)


def test_kinds_and_ids(rpc: Rpc) -> None:
    """AC8: the harness Revit kinds validate; every element carries unique_id and a 64-bit element_id."""
    reader = _reader(rpc)
    read = _run(reader.read(bound_model_id=_MODEL_ID))
    for kind in (
        "harness.revit_status/1",
        "harness.revit_levels/1",
        "harness.revit_grids/1",
        "harness.revit_structure/1",
    ):
        HARNESS_KINDS[kind].model_validate(read.payloads[kind].model_dump(mode="json"))
    structure = read.payloads["harness.revit_structure/1"].model_dump(mode="json")
    assert {row["unique_id"] for row in structure["elements"]} == {
        "uid-test-col1",
        "uid-test-col2",
        "uid-test-beam1",
        "uid-test-beam2",
    }
    for row in structure["elements"]:
        assert row["unique_id"]
        assert isinstance(row["element_id"], int)
        assert row["element_id"] != 0
    assert [row["name"] for row in read.payloads["harness.revit_levels/1"].model_dump(mode="json")["levels"]] == [
        "L1",
        "L2",
        "L3",
    ]
    assert re.fullmatch("[0-9a-f]{64}", read.fingerprint or "")
    assert read.model_id == _MODEL_ID
    # The server sends no grid curve data and no length_mm: no invented zero length (plan 0019 lane fix).
    assert read.payloads["harness.revit_grids/1"].model_dump(mode="json")["grids"] == []
    grid_issues = [issue for issue in read.issues if issue.code == "GRID_GEOMETRY_UNAVAILABLE"]
    assert {issue.subject.id for issue in grid_issues} == {"grid-a", "grid-1"}
    assert all(issue.severity.value == "info" for issue in grid_issues)
    assert any("'A'" in issue.message for issue in grid_issues)


def test_column_missing_offsets_leave_endpoints_unknown(rpc: Rpc) -> None:
    """The revit-mcp schema requires both offsets: a missing one leaves that endpoint unknown, never 0 mm.

    A legitimate 0.0 offset still yields both points (the fake model).
    """

    def wrap_missing(field: str, *, strip_point: bool) -> Any:
        def wrap(tool: str, arguments: dict[str, Any], result: dict[str, Any]) -> dict[str, Any] | None:
            del arguments
            body = json.loads(json.dumps(result["structuredContent"]))
            changed = False
            if tool == "revit_list_structural_columns":
                for item in body["data"]["items"]:
                    item.pop(field, None)
                changed = True
            if strip_point and tool == "revit_get_elements":
                # No detail point: the reader must fall back to position, level and base offset.
                for item in body["data"]["items"]:
                    item.get("location", {}).pop("point_mm", None)
                changed = True
            return {"structuredContent": body, "content": result["content"], "isError": False} if changed else None

        return wrap

    def column(read: Any) -> dict[str, Any]:
        structure = read.payloads["harness.revit_structure/1"].model_dump(mode="json")
        return next(row for row in structure["elements"] if row["unique_id"] == "uid-test-col1")

    baseline = column(_run(_reader(rpc).read(bound_model_id=_MODEL_ID)))
    assert baseline["i"] == {"x_mm": 0.0, "y_mm": 0.0, "z_mm": 0.0}
    assert baseline["j"] == {"x_mm": 0.0, "y_mm": 0.0, "z_mm": 3500.0}

    no_base = column(_run(_reader(rpc, wrap=wrap_missing("base_offset_mm", strip_point=True)).read()))
    assert no_base["i"] is None

    no_top = column(_run(_reader(rpc, wrap=wrap_missing("top_offset_mm", strip_point=False)).read()))
    assert no_top["i"] is not None
    assert no_top["j"] is None


def test_revision_from_server(rpc: Rpc) -> None:
    """AC8/§4.9: the revision is the server's model_revision; a jump with no adapter write is reported."""
    bumps = {"count": 0}

    def wrap(tool: str, arguments: dict[str, Any], result: dict[str, Any]) -> dict[str, Any] | None:
        del arguments
        if tool != "revit_get_model_status":
            return None
        bumps["count"] += 1
        if bumps["count"] == 1:
            return None  # the fake's own reply (revision 41)
        body = json.loads(json.dumps(result["structuredContent"]))
        body["data"]["model_revision"] = 42
        body["provenance"]["host"]["model_revision"] = 42
        return {"structuredContent": body, "content": result["content"], "isError": False}

    reader = _reader(rpc, wrap=wrap)
    first = _run(reader.read(bound_model_id=_MODEL_ID))
    assert first.revision == 41
    assert "MODEL_CHANGED_OUTSIDE" not in {issue.code for issue in first.issues}
    second = _run(reader.read(bound_model_id=_MODEL_ID))
    assert second.revision == 42
    assert "MODEL_CHANGED_OUTSIDE" in {issue.code for issue in second.issues}
    # After an adapter write the next move is ours, not outside change.
    reader.note_adapter_write()
    bumps["count"] = 1  # the next status read is the wrapped (42) one again
    third = _run(reader.read(bound_model_id=_MODEL_ID))
    assert third.revision == 42


def test_paging_completes(rpc: Rpc) -> None:
    """AC8: paged lists are read by offset/limit to completion (page limit 1 over the fake model)."""
    reader = _reader(rpc, page_limit=1)
    read = _run(reader.read(bound_model_id=_MODEL_ID))
    structure = read.payloads["harness.revit_structure/1"].model_dump(mode="json")
    assert {row["unique_id"] for row in structure["elements"]} == {
        "uid-test-col1",
        "uid-test-col2",
        "uid-test-beam1",
        "uid-test-beam2",
    }
    assert {row["name"] for row in structure["types"]} == {"400x400", "400x-", "300x600", "300x-", "D350"}
    column_offsets = [args["offset"] for tool, args in rpc.calls if tool == "revit_list_structural_columns"]
    assert column_offsets == [0, 1]
    level_offsets = [args["offset"] for tool, args in rpc.calls if tool == "revit_list_levels"]
    assert level_offsets == [0, 1, 2]


def test_active_document_checked(rpc: Rpc) -> None:
    """AC11: model_status is read first; a model_id mismatch is CONFLICT (model_open) and nothing is sent."""
    sent: list[str] = []

    async def call(tool: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
        del effect
        sent.append(tool)
        return await anyio.to_thread.run_sync(functools.partial(rpc.call, tool, arguments))

    async def scenario() -> dict[str, Any]:
        matched = await check_active_document(call, _MODEL_ID)
        with pytest.raises(ContractError) as refused:
            await check_active_document(call, "mdl_someone_elses")
        assert refused.value.detail.code is ErrorCode.CONFLICT
        assert refused.value.detail.field == "model_open"
        return matched

    status = _run(scenario())
    assert status["model_id"] == _MODEL_ID
    # Only model-status reads were sent: no write tool ever left the adapter.
    assert sent == ["revit_get_model_status", "revit_get_model_status"]


def test_failure_reply_mapped(rpc: Rpc) -> None:
    """Fix 2: a failure reply maps through RevitMcpErrorMapper, not the minimal HOST_ERROR fallback."""

    def wrap(tool: str, arguments: dict[str, Any], result: dict[str, Any]) -> dict[str, Any] | None:
        del arguments
        if tool != "revit_get_model_status":
            return None
        body = {
            "ok": False,
            "error": {"code": "HOST_NOT_CONNECTED", "message": "no instance", "retryable": False},
        }
        return {"structuredContent": body, "content": result["content"], "isError": True}

    async def call(tool: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
        del effect
        result = await anyio.to_thread.run_sync(functools.partial(rpc.call, tool, arguments))
        wrapped = wrap(tool, arguments, result)
        return wrapped if wrapped is not None else result

    with pytest.raises(ContractError) as refused:
        _run(check_active_document(call, _MODEL_ID))
    assert refused.value.detail.code is ErrorCode.HOST_NOT_CONNECTED
    assert refused.value.detail.retryable is True


def test_neutral_kinds_complete_rows_only(rpc: Rpc) -> None:
    """AC12: complete elements enter frame_placements/sections; incomplete stay in structure with info issues."""
    reader = _reader(rpc)
    read = _run(reader.read(bound_model_id=_MODEL_ID))
    frames = read.payloads["model.frame_placements/1"]
    sections = read.payloads["model.sections/1"]
    NEUTRAL_KINDS["model.frame_placements/1"].model_validate(frames.model_dump(mode="json"))
    NEUTRAL_KINDS["model.sections/1"].model_validate(sections.model_dump(mode="json"))
    frame_rows = frames.model_dump(mode="json")["frames"]
    frame_ids = {row["id"] for row in frame_rows}
    assert frame_ids == {"uid-test-col1", "uid-test-beam1"}
    by_id = {row["id"]: row for row in frame_rows}
    assert by_id["uid-test-col1"]["kind"] == "column"
    assert by_id["uid-test-col1"]["section"] == "Concrete-Rectangular-Column: 400x400"
    assert by_id["uid-test-col1"]["rotation_deg"] == 0.0
    assert by_id["uid-test-beam1"]["kind"] == "other"  # framing kind stays other until L7 (Q7)
    section_names = {row["name"] for row in sections.model_dump(mode="json")["frame_sections"]}
    assert section_names == {
        "Concrete-Rectangular-Column: 400x400",
        "Concrete-Rectangular-Beam: 300x600",
    }
    codes = {issue.code for issue in read.issues}
    assert "ROTATION_UNAVAILABLE" in codes
    assert "SECTION_ROLES_UNMAPPED" in codes
    assert "PARAMETER_ROLE_UNMAPPED" in codes
    structure = read.payloads["harness.revit_structure/1"].model_dump(mode="json")
    assert {"uid-test-col2", "uid-test-beam2"} <= {row["unique_id"] for row in structure["elements"]}
