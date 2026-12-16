"""Behaviors of the synthetic safe-mcp fake server, run as a real process (spec 0017 section 4.8)."""

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

SERVER = Path(__file__).resolve().parent / "server.py"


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
                limit=2**20,  # the tool list is one long line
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


def _combinations(rpc: Rpc) -> list[dict[str, Any]]:
    error, body = rpc.call("safe_list_load_combinations", offset=0, limit=5000)
    assert not error
    assert body["ok"] is True
    rows: list[dict[str, Any]] = body["data"]["items"]
    return rows


def test_persisted_model_content_survives_restart(tmp_path: Path) -> None:
    """With `persist_model` on, a fresh process finds the combination the crashed one defined."""
    model_file = tmp_path / "footing.FDB"
    model_file.write_bytes(b"synthetic model")
    control = tmp_path / "control.json"
    control.write_text(json.dumps({"faults": [], "persist_model": True, "seed": {}}))
    rpc = Rpc(control)
    try:
        error, body = rpc.call("safe_open_model", op_id="op-open", path=str(model_file))
        assert not error
        assert body["ok"] is True
        error, body = rpc.call(
            "safe_define_load_combinations",
            op_id="op-combo",
            items=[
                {
                    "name": "S1",
                    "combo_type": "linear_add",
                    "components": [{"kind": "case", "name": "CASE1", "factor": 1.4}],
                }
            ],
        )
        assert not error
        assert body["ok"] is True
        assert {row["name"] for row in _combinations(rpc)} == {"COMB1", "S1"}
        revision = rpc.call("safe_get_model_status")[1]["data"]["model_revision"]
    finally:
        rpc.close()
    saved = json.loads(control.read_text())
    assert {row["name"] for row in saved["model"]["model"]["combos"]} == {"COMB1", "S1"}
    restarted = Rpc(control)
    try:
        by_name = {row["name"]: row for row in _combinations(restarted)}
        assert by_name["S1"]["components"] == [{"kind": "case", "name": "CASE1", "factor": 1.4}]
        status = restarted.call("safe_get_model_status")[1]
        assert status["data"]["model_revision"] == revision
        assert status["data"]["model_path"] == str(model_file)
    finally:
        restarted.close()
