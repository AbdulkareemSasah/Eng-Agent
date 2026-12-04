"""Synthetic IDEA server contract (spec 0020 AC18; pinned catalog at 5c154b5)."""

import asyncio
import json
import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest
from jsonschema import validate

PACKAGE = Path(__file__).resolve().parents[2]
FAKE = PACKAGE / "tests" / "fakes" / "idea_statica"
SERVER = FAKE / "server.py"
SCHEMAS = FAKE / "schemas.json"
RECORDING = FAKE / "synthetic_recording.json"


class Rpc:
    """Small stdio JSON-RPC client for the standalone synthetic server."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self.proc = self.loop.run_until_complete(
            asyncio.create_subprocess_exec(
                sys.executable,
                str(SERVER),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                env=os.environ.copy(),
            )
        )
        self._id = 0
        self.request(
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "contract", "version": "1"},
            },
        )
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def send(self, message: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write((json.dumps(message) + "\n").encode())
        self.loop.run_until_complete(self.proc.stdin.drain())

    def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self._id += 1
        self.send({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params})
        assert self.proc.stdout is not None
        reply = json.loads(self.loop.run_until_complete(self.proc.stdout.readline()))
        assert reply["id"] == self._id
        return cast(dict[str, Any], reply["result"])

    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        result = self.request("tools/call", {"name": name, "arguments": arguments})
        body = json.loads(result["content"][0]["text"])
        assert result["structuredContent"] == body
        return cast(dict[str, Any], body)

    def close(self) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.close()
        self.loop.run_until_complete(self.proc.wait())
        self.loop.close()


@pytest.fixture
def rpc() -> Iterator[Rpc]:
    client = Rpc()
    try:
        yield client
    finally:
        client.close()


def test_synthetic_matches_recordings(rpc: Rpc) -> None:
    """Core, loading, results and session replies match documented synthetic records."""
    recording = json.loads(RECORDING.read_text(encoding="utf-8"))
    schemas = json.loads(SCHEMAS.read_text(encoding="utf-8"))
    entries = {tool["name"]: tool for tool in schemas["tools"]}
    assert set(entries) == {call["tool"] for call in recording["calls"]}

    listed = {tool["name"]: tool for tool in rpc.request("tools/list", {})["tools"]}
    assert set(listed) == set(entries)
    for name, entry in entries.items():
        assert listed[name]["inputSchema"] == entry["input_schema"]
        assert listed[name]["outputSchema"] == entry["output_schema"]

    for call in recording["calls"]:
        body = rpc.call(call["tool"], call["arguments"])
        expected = call["reply"]
        assert body["kind"] == expected["kind"] == entries[call["tool"]]["output_kind"]
        assert body["data"] == expected["data"], call["tool"]
        assert set(body) == {"ok", "kind", "summary", "data", "complete", "warnings", "provenance"}
        validate(body["data"], entries[call["tool"]]["output_schema"])
