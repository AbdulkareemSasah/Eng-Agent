"""Contract tests of the harness-owned safe-mcp fake (plan 0017 T2; spec 0017 AC26)."""

import asyncio
import json
import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
FAKE = PACKAGE_ROOT / "tests" / "fakes" / "safe_mcp"
SCHEMAS = FAKE / "schemas.json"
SERVER = FAKE / "server.py"


def _documented() -> dict[str, Any]:
    """The documented schemas at the pinned commit (plan 0017 section 4.8, reviewed data)."""
    raw = json.loads(SCHEMAS.read_text(encoding="utf-8"))
    assert isinstance(raw, dict)
    return raw


class Rpc:
    """Newline-delimited JSON-RPC over the fake's stdio, driven from a private event loop."""

    def __init__(self, control: Path) -> None:
        self.loop = asyncio.new_event_loop()
        env = {**os.environ, "SAFE_MCP_FAKE_CONTROL": str(control)}
        self.proc = self.loop.run_until_complete(
            asyncio.create_subprocess_exec(
                sys.executable,
                str(SERVER),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                env=env,
                limit=2**20,  # the 10-tool list is one long line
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
        self.loop.run_until_complete(asyncio.wait_for(self.proc.wait(), 10))
        self.loop.close()


@pytest.fixture
def control_file(tmp_path: Path) -> Path:
    path = tmp_path / "control.json"
    path.write_text(json.dumps({"faults": [], "seed": {}}))
    return path


@pytest.fixture
def rpc(control_file: Path) -> Iterator[Rpc]:
    client = Rpc(control_file)
    yield client
    client.close()


def test_fake_matches_output_schemas(rpc: Rpc) -> None:
    """AC26: the fake serves the documented outputSchemas for every allowlisted tool.

    The documented copy carries the pinned commit, serves exactly the allowlisted
    tool names, its tool-list fingerprint equals the pinned one, and the live
    tools/list serves the documented input and output schemas for every tool.
    """
    from eng_harness.adapters.safe_mcp import safe_mcp_allowlist
    from eng_harness.servers._buildcheck import tool_list_fingerprint

    documented = _documented()
    allowlist = safe_mcp_allowlist()
    assert documented["safe_mcp_commit"] == allowlist.sasaah_commit
    entries = {tool["name"]: tool for tool in documented["tools"]}
    assert set(entries) == set(allowlist.tool_names)
    assert tool_list_fingerprint({name: entry["input_schema"] for name, entry in entries.items()}) == (
        allowlist.tool_fingerprint
    )
    listed = {tool["name"]: tool for tool in rpc.request("tools/list", {})["tools"]}
    assert set(listed) == set(entries)
    for name, entry in entries.items():
        assert listed[name]["inputSchema"] == entry["input_schema"]
        assert listed[name]["outputSchema"] == entry["output_schema"]
