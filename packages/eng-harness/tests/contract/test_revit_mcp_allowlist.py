"""The revit-mcp allowlist pinned against the synthetic fake (plan 0019 T2; spec 0019 AC2, AC25).

The synthetic fake under ``tests/fakes/revit_mcp/`` serves the documented input schemas of the
31 allowlisted tools at the pinned commit (``schemas.json``, obtained from the server's tool
registry unchanged; ADR-0037 item 3: the fake is built from documented replies and no server
code is copied). The fake is started as a real stdio process, as the sap2000-mcp fake tests do,
so its ``tools/list`` is the same surface the contract test in later tasks pins against the
fake-mode server.
"""

import asyncio
import importlib.resources
import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from eng_harness.adapters._allowlist import Allowlist, load_allowlist

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
FAKE = PACKAGE_ROOT / "tests" / "fakes" / "revit_mcp"
SERVER = FAKE / "server.py"
SCHEMAS = FAKE / "schemas.json"
# The pinned revit-mcp repository commit (version 1.0.0rc1; `revit-mcp --version`).
_PINNED_COMMIT = "f07b31ec17d8c10f560000f48020027c79f8e858"
# `tool_list_fingerprint` over the 31 schemas at the pinned commit.
_PINNED_FINGERPRINT = "947c4a6dfcfd77e64b611c4814108a3c9ddefdee4334ed97bd56b7dfc9491992"


def _allowlist() -> Allowlist:
    """The packaged revit-mcp allowlist, loaded as data (no loader function ships yet)."""
    text = (
        importlib.resources.files("eng_harness.adapters.revit")
        .joinpath("_allowlist_mcp.toml")
        .read_text(encoding="utf-8")
    )
    return load_allowlist(text, "revit/_allowlist_mcp.toml")


def _documented() -> dict[str, Any]:
    """The documented schemas at the pinned commit (`schemas.json` beside the fake)."""
    assert SCHEMAS.is_file(), "the T2 fake ships its documented schemas at tests/fakes/revit_mcp/schemas.json"
    raw = json.loads(SCHEMAS.read_text(encoding="utf-8"))
    assert isinstance(raw, dict)
    return raw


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


def test_against_fake_server(rpc: Rpc) -> None:
    """AC25: every allowlisted tool is listed by the fake with the documented schema, and the
    fake lists nothing outside the allowlist."""
    allowlist = _allowlist()
    documented = _documented()
    assert documented["revit_mcp_commit"] == _PINNED_COMMIT == allowlist.sasaah_commit
    expected = {tool["name"]: tool["input_schema"] for tool in documented["tools"]}
    assert set(expected) == set(allowlist.tool_names)
    assert len(expected) == 31

    result = rpc.request("tools/list", {})
    listed = {tool["name"]: tool["inputSchema"] for tool in result["tools"]}
    assert set(listed) == set(allowlist.tool_names)  # nothing outside the allowlist
    for name in sorted(allowlist.tool_names):
        assert listed[name] == expected[name], name


def test_fingerprints_from_server(rpc: Rpc) -> None:
    """AC2: `tool_list_fingerprint` over the fake's `tools/list` equals the pinned header value."""
    from eng_harness.servers._buildcheck import tool_list_fingerprint

    allowlist = _allowlist()
    assert allowlist.adapter == "revit-mcp"
    assert allowlist.fingerprint_source == "s12-inventory"
    assert set(allowlist.fingerprint) == {"Revit"}
    assert allowlist.tool_fingerprint == _PINNED_FINGERPRINT

    result = rpc.request("tools/list", {})
    schemas = {tool["name"]: tool["inputSchema"] for tool in result["tools"]}
    assert tool_list_fingerprint(schemas) == _PINNED_FINGERPRINT
    assert tool_list_fingerprint(schemas) == allowlist.tool_fingerprint
