"""Behaviors of the synthetic revit-mcp fake server (spec 0019 section 4.13), run as a real process."""

import asyncio
import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

SERVER = Path(__file__).resolve().parent / "server.py"


class Rpc:
    """Newline-delimited JSON-RPC over the fake's stdio, driven from a private event loop."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self.proc = self.loop.run_until_complete(
            asyncio.create_subprocess_exec(
                sys.executable,
                str(SERVER),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                limit=2**20,  # the 31-tool list is one long line
            )
        )
        self._id = 0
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

    def call(self, tool: str, /, **arguments: Any) -> tuple[bool, dict[str, Any]]:
        result = self.request("tools/call", {"name": tool, "arguments": arguments})
        assert result.get("structuredContent") == json.loads(result["content"][0]["text"])
        blocks = result["content"]
        assert len(blocks) == 1
        assert blocks[0]["type"] == "text"
        body = json.loads(blocks[0]["text"])
        return bool(result.get("isError")), body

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


def test_tool_list_matches_schemas(rpc: Rpc) -> None:
    """The fake serves exactly the 31 allowlisted tools with the documented schemas."""
    result = rpc.request("tools/list", {})
    names = [tool["name"] for tool in result["tools"]]
    assert len(names) == 31
    assert all(name.startswith("revit_") for name in names)
    assert len(set(names)) == 31
    schemas = json.loads((Path(__file__).resolve().parent / "schemas.json").read_text())
    documented = {tool["name"]: tool["input_schema"] for tool in schemas["tools"]}
    assert set(names) == set(documented)
    by_name = {tool["name"]: tool for tool in result["tools"]}
    for name, schema in documented.items():
        assert by_name[name]["inputSchema"] == schema


def test_get_server_info_envelope(rpc: Rpc) -> None:
    """The documented server-info reply carries the revit-mcp envelope with host provenance."""
    is_error, body = rpc.call("revit_get_server_info")
    assert not is_error
    assert body["ok"] is True
    assert body["kind"] == "revit.server_info/1"
    assert set(body) == {"ok", "kind", "summary", "data", "complete", "warnings", "provenance"}
    assert body["data"]["server_version"] == "1.0.0rc1"
    assert body["data"]["connected"] is True
    assert body["data"]["instances"][0]["revit_year"] == 2026
    host = body["provenance"]["host"]
    assert host["program"] == "Revit"
    assert host["pid"] == 4242
    assert host["model_id"] == "mdl_fake0001"
    assert body["provenance"]["tool"] == "revit-mcp/revit_get_server_info"


def test_get_model_status_envelope(rpc: Rpc) -> None:
    """The documented model-status reply carries the stamped identity and revision."""
    is_error, body = rpc.call("revit_get_model_status")
    assert not is_error
    assert body["kind"] == "revit.model_status/1"
    assert body["data"]["connected"] is True
    assert body["data"]["model_id"] == "mdl_fake0001"
    assert body["data"]["model_revision"] == 41
    assert body["data"]["document"] == "tower.rvt"
    assert body["provenance"]["host"]["model_revision"] == 41


def test_unserved_tool_refused(rpc: Rpc) -> None:
    """Tools outside the served read replies are refused before any call."""
    failed, body = rpc.call("revit_create_family_type", items=[], op_id="op-1")
    assert failed
    assert body["error"]["code"] == "INVALID_ARGUMENT"
    failed, body = rpc.call("revit_run_plan", name="nope")
    assert failed
    assert body["error"]["code"] == "INVALID_ARGUMENT"


def test_list_levels_paging(rpc: Rpc) -> None:
    """Plan 0019 T6: the read lists page by offset/limit over the fixed model."""
    failed, body = rpc.call("revit_list_levels", offset=1, limit=1)
    assert not failed
    assert [row["name"] for row in body["data"]["items"]] == ["L2"]
    assert body["data"]["total"] == 3
    failed, body = rpc.call("revit_list_structural_columns", offset=1, limit=1)
    assert not failed
    assert [row["unique_id"] for row in body["data"]["items"]] == ["uid-test-col2"]
    assert body["data"]["total"] == 2
    failed, body = rpc.call("revit_get_element_parameters", element={"unique_id": "uid-test-col1"})
    assert not failed
    assert body["data"]["parameters"][0]["name"] == "Cross-Section Rotation"
