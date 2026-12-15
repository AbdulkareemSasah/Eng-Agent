"""The pid-keyed host lock of the revit-mcp adapter against the synthetic fake (plan 0019 T7; AC4, AC24).

The fake runs as a real stdio process and reports its own process pid in `revit_get_server_info`
provenance, as the pinned server reports the bound instance pid. Two engines (two `HostLocks` over
one lock folder) race for that pid; the second gets `HOST_LOCKED`.
"""

from __future__ import annotations

import asyncio
import functools
import json
import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.store import LocationClass, ModelStateStore, Workspace

from eng_harness.adapters._identity import IdentityStore
from eng_harness.adapters.revit._session_mcp import RevitMcpHostPort
from eng_harness.servers import CallEffect
from eng_harness.servers._hostlock import HostLocks
from eng_harness.servers._platform import platform_inspector
from eng_harness.servers._procinfo import ProcessIdentity

_FAKE = Path(__file__).resolve().parents[2] / "fakes" / "revit_mcp" / "server.py"
_START_MS = 1_767_225_600_000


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


def _run(coro: Any) -> Any:
    return anyio.run(lambda: coro)


def _port(rpc: Rpc, tmp_path: Path, *, run_id: str, lock_dir: Path, clock: FixedClock, ids: Any) -> RevitMcpHostPort:
    workspace = Workspace(root=tmp_path / f"ws-{run_id}", classification=LocationClass.LOCAL)
    identity = IdentityStore(workspace=workspace, states=ModelStateStore(workspace, clock), ids=ids)
    locks = HostLocks(
        lock_dir,
        run_id=run_id,
        engine=ProcessIdentity(os.getpid(), f"engine-{run_id}", "python"),
        clock=clock,
    )

    async def call(tool: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
        del effect
        return await anyio.to_thread.run_sync(functools.partial(rpc.call, tool, arguments))

    return RevitMcpHostPort(
        call=call,
        identity=identity,
        locks=locks,  # type: ignore[arg-type]
        inspector=platform_inspector(),
        clock=clock,
        ids=ids,
        files={},
    )


def test_pid_key(rpc: Rpc, tmp_path: Path) -> None:
    """AC24/AC4: the lock is keyed by program, pid and start time; a second engine gets HOST_LOCKED."""
    clock = FixedClock(_START_MS, 1)
    ids = SeededIdSource(b"revit-mcp-hostlock", clock)
    lock_dir = tmp_path / "locks"
    first = _port(rpc, tmp_path, run_id="run-first", lock_dir=lock_dir, clock=clock, ids=ids)
    lease = _run(first.acquire("revit"))
    assert lease.host_key == "revit"

    # The pid the fake reports is its own process; the lock file follows host-<program>-<pid>-<started_at>.
    body = rpc.call("revit_get_server_info", {})["structuredContent"]
    pid = body["provenance"]["host"]["pid"]
    identity = platform_inspector().identity(pid)
    assert identity is not None
    assert body["data"]["instances"][0]["pid"] == pid
    locks = first._locks
    lock_path = locks.path("revit", identity)
    assert lock_path.is_file()
    assert f"-{pid}-" in lock_path.name
    holder = locks.holder("revit", identity)
    assert holder is not None
    assert holder.run_id == "run-first"

    second = _port(rpc, tmp_path, run_id="run-second", lock_dir=lock_dir, clock=clock, ids=ids)
    with pytest.raises(ContractError) as refused:
        _run(second.acquire("revit"))
    assert refused.value.detail.code is ErrorCode.HOST_LOCKED
    assert "run-first" in refused.value.detail.message

    _run(first.release(lease))
