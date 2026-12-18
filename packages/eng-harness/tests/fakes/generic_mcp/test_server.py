"""Behaviors of the synthetic generic-mcp fake server (plan 0022 T2; spec 0022 AC14), run as a real process."""

import asyncio
import json
import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

SERVER = Path(__file__).resolve().parent / "server.py"


class Rpc:
    """Newline-delimited JSON-RPC over the fake's stdio, driven from a private event loop."""

    def __init__(self, control: Path, *, persist: bool = False) -> None:
        self.loop = asyncio.new_event_loop()
        if not control.is_file():
            # A restart after a crash keeps the persisted sessions and journal: never wipe the file here.
            seed: dict[str, Any] = {"faults": [], "persist_model": persist, "seed": {}}
            control.write_text(json.dumps(seed))
        env = {**os.environ, "GENERIC_MCP_FAKE_CONTROL": str(control)}
        self.proc = self.loop.run_until_complete(
            asyncio.create_subprocess_exec(
                sys.executable,
                str(SERVER),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                env=env,
                limit=2**20,
            )
        )
        self._control = control
        self._id = 0
        self.request(
            "initialize",
            {"capabilities": {}, "clientInfo": {"name": "t", "version": "0"}, "protocolVersion": "2025-03-26"},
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
        self.send({"id": self._id, "jsonrpc": "2.0", "method": method, "params": params})
        line = self.readline()
        assert line, "the fake closed its output"
        reply = json.loads(line)
        assert reply["id"] == self._id
        result = reply["result"]
        assert isinstance(result, dict)
        return result

    def call(self, tool: str, /, **arguments: Any) -> tuple[bool, dict[str, Any]]:
        result = self.request("tools/call", {"arguments": arguments, "name": tool})
        assert result.get("structuredContent") == json.loads(result["content"][0]["text"])
        blocks = result["content"]
        assert len(blocks) == 1
        assert blocks[0]["type"] == "text"
        body = json.loads(blocks[0]["text"])
        return bool(result.get("isError")), body

    def raw_line(self, tool: str, /, **arguments: Any) -> str:
        """Send one call and return its raw output line ("" when the fake died)."""
        self._id += 1
        self.send(
            {"id": self._id, "jsonrpc": "2.0", "method": "tools/call", "params": {"arguments": arguments, "name": tool}}
        )
        return self.readline()

    def close(self) -> None:
        assert self.proc.stdin is not None
        if not self.proc.stdin.is_closing():
            self.proc.stdin.close()
        self.wait()
        self.loop.close()


@pytest.fixture
def control(tmp_path: Path) -> Path:
    return tmp_path / "control.json"


@pytest.fixture
def rpc(control: Path) -> Iterator[Rpc]:
    client = Rpc(control)
    yield client
    client.close()


def _fault(control: Path, fault: str, **extra: Any) -> None:
    data = json.loads(control.read_text())
    data.setdefault("faults", []).append({"fault": fault, **extra})
    control.write_text(json.dumps(data))


def _open(rpc: Rpc, path: str = "plan.dxf") -> str:
    failed, body = rpc.call("test_open_drawing", path=path, drawing_units="mm")
    assert not failed
    drawing_id = body["data"]["drawing_id"]
    assert isinstance(drawing_id, str)
    return drawing_id


def test_tool_list_matches_profile(rpc: Rpc) -> None:
    """The fake serves exactly the 10 test-profile tools with the declared schemas."""
    result = rpc.request("tools/list", {})
    names = [tool["name"] for tool in result["tools"]]
    assert len(names) == 10
    assert len(set(names)) == 10
    schemas = json.loads((Path(__file__).resolve().parent / "schemas.json").read_text())
    documented = {tool["name"]: tool["input_schema"] for tool in schemas["tools"]}
    assert set(names) == set(documented)
    by_name = {tool["name"]: tool for tool in result["tools"]}
    assert by_name["test_add_entities"]["inputSchema"] == documented["test_add_entities"]


def test_envelope_shape(rpc: Rpc) -> None:
    """Success replies carry the documented envelope with drawing provenance."""
    failed, body = rpc.call("test_get_server_info")
    assert not failed
    assert body["ok"] is True
    assert body["kind"] == "test.server_info/1"
    assert set(body) == {"complete", "data", "kind", "ok", "provenance", "summary", "warnings"}
    assert body["provenance"]["tool"] == "test-mcp/test_get_server_info"
    assert body["provenance"]["tool_version"] == "0.1.0"
    drawing_id = _open(rpc)
    _, listed = rpc.call("test_list_entities", drawing_id=drawing_id)
    assert listed["provenance"]["drawing"]["drawing_id"] == drawing_id
    assert listed["provenance"]["drawing"]["units"] == "mm"


def test_open_reuses_path_and_close_releases(rpc: Rpc) -> None:
    """A second open of the same path reuses the session; close releases it."""
    first = _open(rpc)
    failed, body = rpc.call("test_open_drawing", path="plan.dxf", drawing_units="mm")
    assert not failed
    assert body["data"]["drawing_id"] == first
    failed, _ = rpc.call("test_close_drawing", drawing_id=first)
    assert not failed
    failed, body = rpc.call("test_list_entities", drawing_id=first)
    assert failed
    assert body["error"]["code"] == "PRECONDITION_FAILED"
    assert body["error"]["precondition"] == "drawing_open"


def test_seed_lists_and_check_clean(rpc: Rpc) -> None:
    """The seeded drawing lists suffixed entities unchanged and checks clean."""
    drawing_id = _open(rpc)
    _, listed = rpc.call("test_list_entities", drawing_id=drawing_id)
    assert listed["summary"]["total"] == 3
    assert listed["data"]["items"][0]["x_mm"] == 0.0
    failed, checked = rpc.call("test_check_model", drawing_id=drawing_id)
    assert not failed
    assert checked["data"]["issues"] == []
    assert checked["summary"]["by_code"] == {}


def test_add_replay_and_conflict(rpc: Rpc) -> None:
    """A repeated op_id with the same inputs replays; changed inputs are CONFLICT."""
    drawing_id = _open(rpc)
    op_id = "op-add-0001"
    items = [{"entity_type": "LINE", "x_mm": 1.0}]
    failed, body = rpc.call("test_add_entities", confirm=True, drawing_id=drawing_id, items=items, op_id=op_id)
    assert not failed
    assert body["summary"]["added"] == 1
    added = body["data"]["change_set"]["added"]
    assert len(added) == 1
    assert added[0]["handle"].startswith("H")
    replayed_error, replayed = rpc.call(
        "test_add_entities", confirm=True, drawing_id=drawing_id, items=items, op_id=op_id
    )
    assert not replayed_error
    assert replayed["data"]["change_set"] == body["data"]["change_set"]
    assert any(warning["code"] == "HOST_WARNING" for warning in replayed["warnings"])
    conflicted, conflict = rpc.call(
        "test_add_entities",
        confirm=True,
        drawing_id=drawing_id,
        items=[{"entity_type": "LINE", "x_mm": 2.0}],
        op_id=op_id,
    )
    assert conflicted
    assert conflict["error"]["code"] == "CONFLICT"


def test_confirm_required(rpc: Rpc) -> None:
    """A write without confirm:true is refused and applies nothing."""
    drawing_id = _open(rpc)
    failed, body = rpc.call(
        "test_add_entities", drawing_id=drawing_id, items=[{"entity_type": "LINE"}], op_id="op-nc-1"
    )
    assert failed
    assert body["error"]["code"] == "CONFIRMATION_REQUIRED"
    _, listed = rpc.call("test_list_entities", drawing_id=drawing_id)
    assert listed["summary"]["total"] == 3


def test_write_needs_confirmed_units(rpc: Rpc) -> None:
    """A write on a drawing opened without units fails PRECONDITION_FAILED with no precondition value."""
    failed, body = rpc.call("test_open_drawing", path="nounits.dxf")
    assert not failed
    drawing_id = body["data"]["drawing_id"]
    failed, body = rpc.call(
        "test_add_entities", confirm=True, drawing_id=drawing_id, items=[{"entity_type": "LINE"}], op_id="op-u-1"
    )
    assert failed
    assert body["error"]["code"] == "PRECONDITION_FAILED"
    assert "units" in body["error"]["message"]
    assert "precondition" not in body["error"]


def test_dry_run_plans_without_mutating(rpc: Rpc) -> None:
    """dry_run returns the planned change set and leaves the drawing alone."""
    drawing_id = _open(rpc)
    failed, body = rpc.call(
        "test_add_entities",
        confirm=True,
        drawing_id=drawing_id,
        dry_run=True,
        items=[{"entity_type": "LINE"}],
        op_id="op-dry-1",
    )
    assert not failed
    assert body["data"]["change_set"]["dry_run"] is True
    _, listed = rpc.call("test_list_entities", drawing_id=drawing_id)
    assert listed["summary"]["total"] == 3


def test_timeout_after_apply_then_reconcile(rpc: Rpc, control: Path) -> None:
    """A write lost to a timeout reconciles to applied with the same op_id."""
    drawing_id = _open(rpc)
    op_id = "op-timeout-0001"
    _fault(control, "timeout_after_apply", tool="test_add_entities")
    failed, body = rpc.call(
        "test_add_entities", confirm=True, drawing_id=drawing_id, items=[{"entity_type": "LINE"}], op_id=op_id
    )
    assert failed
    assert body["error"]["code"] == "TIMEOUT_UNKNOWN_OUTCOME"
    assert body["error"]["op_id"] == op_id
    failed, report = rpc.call("test_reconcile_operation", op_id=op_id)
    assert not failed
    assert report["data"]["status"] == "applied"
    assert report["data"]["evidence"]["recorded"] is True
    _, listed = rpc.call("test_list_entities", drawing_id=drawing_id)
    assert listed["summary"]["total"] == 4


def test_timeout_before_apply_retries_cleanly(rpc: Rpc, control: Path) -> None:
    """A write lost before dispatch journals nothing: the retry applies and the lost op_id reconciles unknown."""
    drawing_id = _open(rpc)
    op_id = "op-timeout-0002"
    _fault(control, "timeout_before_apply", tool="test_add_entities")
    failed, body = rpc.call(
        "test_add_entities", confirm=True, drawing_id=drawing_id, items=[{"entity_type": "LINE"}], op_id=op_id
    )
    assert failed
    assert body["error"]["code"] == "TIMEOUT_NO_EFFECT"
    assert body["error"]["retryable"] is True
    failed, retried = rpc.call(
        "test_add_entities", confirm=True, drawing_id=drawing_id, items=[{"entity_type": "LINE"}], op_id=op_id
    )
    assert not failed
    assert retried["summary"]["added"] == 1
    failed, missing = rpc.call("test_reconcile_operation", op_id="op-never-0001")
    assert failed
    assert missing["error"]["code"] == "NOT_FOUND"


def test_crash_then_reconcile(control: Path) -> None:
    """A crashed write applies nothing; the earlier journaled write still reconciles after the restart."""
    rpc = Rpc(control, persist=True)
    drawing_id = _open(rpc)
    failed, _ = rpc.call(
        "test_add_entities", confirm=True, drawing_id=drawing_id, items=[{"entity_type": "LINE"}], op_id="op-c-1"
    )
    assert not failed
    _fault(control, "crash_during_call", tool="test_add_entities")
    line = rpc.raw_line(
        "test_add_entities", confirm=True, drawing_id=drawing_id, items=[{"entity_type": "LINE"}], op_id="op-c-2"
    )
    assert line == ""
    assert rpc.wait() == 1
    rpc.loop.close()
    restarted = Rpc(control, persist=True)
    try:
        failed, report = restarted.call("test_reconcile_operation", op_id="op-c-1")
        assert not failed
        assert report["data"]["status"] == "applied"
        failed, missing = restarted.call("test_reconcile_operation", op_id="op-c-2")
        assert failed
        assert missing["error"]["code"] == "NOT_FOUND"
    finally:
        restarted.close()


def test_unsupported_direction_refused(rpc: Rpc) -> None:
    """The declared-unsupported dwg direction answers NOT_SUPPORTED_BY_VERSION; dxf imports."""
    failed, body = rpc.call("test_import_drawing", confirm=True, op_id="op-dwg-1", path="plan.dwg", source_format="dwg")
    assert failed
    assert body["error"]["code"] == "NOT_SUPPORTED_BY_VERSION"
    assert body["error"]["retryable"] is False
    failed, imported = rpc.call(
        "test_import_drawing", confirm=True, op_id="op-dxf-1", path="plan.dxf", source_format="dxf"
    )
    assert not failed
    assert imported["data"]["drawing_id"]
    failed, unapproved = rpc.call("test_import_drawing", op_id="op-dxf-2", path="plan2.dxf", source_format="dxf")
    assert failed
    assert unapproved["error"]["code"] == "CONFIRMATION_REQUIRED"


def test_paging_and_limit(rpc: Rpc) -> None:
    """Pages slice the entities; an over-large limit is refused whole."""
    drawing_id = _open(rpc)
    _, page = rpc.call("test_list_entities", drawing_id=drawing_id, limit=2, offset=10)
    assert page["data"]["items"] == []
    assert page["summary"]["total"] == 3
    assert page["complete"] is True
    failed, body = rpc.call("test_list_entities", drawing_id=drawing_id, limit=5001)
    assert failed
    assert body["error"]["code"] == "LIMIT_EXCEEDED"


def test_changed_outside_warns_once(rpc: Rpc, control: Path) -> None:
    """A changed_outside fault warns once on the next read, then stays quiet."""
    drawing_id = _open(rpc)
    _fault(control, "changed_outside")
    _, listed = rpc.call("test_list_entities", drawing_id=drawing_id)
    assert [warning["code"] for warning in listed["warnings"]] == ["MODEL_CHANGED_OUTSIDE"]
    _, again = rpc.call("test_list_entities", drawing_id=drawing_id)
    assert again["warnings"] == []


def test_units_left_changed_blocks_writes(rpc: Rpc, control: Path) -> None:
    """A units_left_changed fault unverifies the drawing; the next write fails on units."""
    drawing_id = _open(rpc)
    _fault(control, "units_left_changed", units="cm")
    _, listed = rpc.call("test_list_entities", drawing_id=drawing_id)
    assert listed["provenance"]["drawing"]["units"] == "cm"
    failed, body = rpc.call(
        "test_add_entities", confirm=True, drawing_id=drawing_id, items=[{"entity_type": "LINE"}], op_id="op-u-2"
    )
    assert failed
    assert body["error"]["code"] == "PRECONDITION_FAILED"


def test_unserved_tool_refused(rpc: Rpc) -> None:
    """Tools outside the 8 declared names are refused before any call."""
    failed, body = rpc.call("test_run_script", op_id="op-nope-1")
    assert failed
    assert body["error"]["code"] == "INVALID_ARGUMENT"
