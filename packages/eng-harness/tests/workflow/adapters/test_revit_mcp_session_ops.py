"""Revit-MCP session operations against the synthetic fake as a real process (plan 0019 T7; AC10, AC21 to AC23).

The fake under `tests/fakes/revit_mcp/` is driven over stdio JSON-RPC (the pattern of
`tests/fakes/revit_mcp/test_server.py`); the port's host call runs each reply exchange in a worker
thread and records every tool and arguments so the sent calls are observable.
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import json
import os
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.store import LocationClass, ModelStateStore, Workspace

from eng_harness.adapters._identity import IdentityStore
from eng_harness.adapters.revit._parameters import load_role_map
from eng_harness.adapters.revit._session_mcp import RevitMcpHostPort
from eng_harness.adapters.revit._state_mcp import McpStateReader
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


def _run(coro: Any) -> Any:
    return anyio.run(lambda: coro)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _port(
    rpc: Rpc,
    tmp_path: Path,
    *,
    wrap: Callable[[str, dict[str, Any], dict[str, Any]], dict[str, Any] | None] | None = None,
    run_id: str = "run-1",
    lock_dir: Path | None = None,
) -> tuple[RevitMcpHostPort, IdentityStore, Path]:
    """A host port over the fake process, with a source model file of known bytes."""
    clock = FixedClock(_START_MS, 1)
    ids = SeededIdSource(b"revit-mcp-session", clock)
    workspace = Workspace(root=tmp_path / "ws", classification=LocationClass.LOCAL)
    identity = IdentityStore(workspace=workspace, states=ModelStateStore(workspace, clock), ids=ids)
    source = tmp_path / "src" / "tower.rvt"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(b"fake-rvt-bytes-original")
    locks = HostLocks(
        lock_dir if lock_dir is not None else tmp_path / "locks",
        run_id=run_id,
        engine=ProcessIdentity(os.getpid(), "engine-start", "python"),
        clock=clock,
    )

    async def call(tool: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
        del effect
        result = await anyio.to_thread.run_sync(functools.partial(rpc.call, tool, arguments))
        if wrap is not None:
            wrapped = wrap(tool, arguments, result)
            if wrapped is not None:
                return wrapped
        return result

    port = RevitMcpHostPort(
        call=call,
        identity=identity,
        locks=locks,
        inspector=platform_inspector(),
        clock=clock,
        ids=ids,
        files={"model": source},
    )
    return port, identity, source


def test_working_copy(rpc: Rpc, tmp_path: Path) -> None:
    """AC21: the copy's hash equals the original's, open is called on the copy path with a fresh op_id."""
    port, _identity, source = _port(rpc, tmp_path)
    folder = tmp_path / "work"
    key = _run(port.working_copy("model", folder))
    assert key == "model@copy"
    copy_path = folder / "tower.rvt"
    assert copy_path.read_bytes() == source.read_bytes()
    assert _sha(copy_path) == _sha(source)
    opens = [args for tool, args in rpc.calls if tool == "revit_open_document"]
    assert len(opens) == 1
    assert opens[0]["path"] == str(copy_path.resolve())
    assert opens[0]["op_id"]
    # The reply's stamped model_id differs from the fake's initial bound document.
    assert port.stamped_model_id(key) == "mdl_fake0002"
    assert port.stamped_model_id(key) != "mdl_fake0001"
    assert port.model_files(key) == (copy_path.resolve(),)


def test_working_copy_identity(rpc: Rpc, tmp_path: Path) -> None:
    """AC10/AC21: the working copy is registered derived_from the original; the stamp is the live identity."""
    port, identity, source = _port(rpc, tmp_path)
    original = identity.resolve(source)
    key = _run(port.working_copy("model", tmp_path / "work"))
    copy_path = tmp_path / "work" / "tower.rvt"
    resolved = identity.resolve(copy_path)
    assert resolved.derived_from == original.model_id
    assert resolved.model_id != original.model_id
    assert port.harness_model_id(key) == resolved.model_id
    assert port.stamped_model_id(key) == "mdl_fake0002"


def test_engineer_save_registered(rpc: Rpc, tmp_path: Path) -> None:
    """AC10: an engineer save keeps the stamped identity and moves only the revision."""
    state: dict[str, int | None] = {"revision": None}

    def wrap(tool: str, arguments: dict[str, Any], result: dict[str, Any]) -> dict[str, Any] | None:
        del arguments
        if tool != "revit_get_model_status" or state["revision"] is None:
            return None
        body = json.loads(json.dumps(result["structuredContent"]))
        body["data"]["model_revision"] = state["revision"]
        body["provenance"]["host"]["model_revision"] = state["revision"]
        return {"structuredContent": body, "content": result["content"], "isError": False}

    port, identity, _source = _port(rpc, tmp_path, wrap=wrap)
    key = _run(port.working_copy("model", tmp_path / "work"))
    stamped = port.stamped_model_id(key)
    harness_before = port.harness_model_id(key)
    revision_before = identity.resolve(port.model_files(key)[0]).revision
    port.note_fingerprint(key, "fp-1")
    state["revision"] = 99
    port.register_engineer_save(key, fingerprint="fp-1", revision=99)
    assert port.stamped_model_id(key) == stamped
    assert port.harness_model_id(key) == harness_before
    # Same fingerprint: the harness-side revision is unchanged (the stamp moved only the live revision).
    assert identity.resolve(port.model_files(key)[0]).revision == revision_before
    instance = _run(port.locate(key))
    assert instance is not None
    model_state = _run(port.model_state(key, instance.instance_id))
    assert model_state.loaded is True
    assert model_state.revision == 99
    assert model_state.model_id == harness_before


def test_workshared_refused(rpc: Rpc, tmp_path: Path) -> None:
    """AC21: a workshared model is refused PRECONDITION_FAILED (model_open) before any write."""

    def wrap(tool: str, arguments: dict[str, Any], result: dict[str, Any]) -> dict[str, Any] | None:
        del arguments
        if tool != "revit_get_model_status":
            return None
        body = json.loads(json.dumps(result["structuredContent"]))
        body["data"]["workshared"] = True
        return {"structuredContent": body, "content": result["content"], "isError": False}

    port, _identity, _source = _port(rpc, tmp_path, wrap=wrap)
    folder = tmp_path / "work"
    with pytest.raises(ContractError) as refused:
        _run(port.working_copy("model", folder))
    assert refused.value.detail.code is ErrorCode.PRECONDITION_FAILED
    assert refused.value.detail.precondition is not None
    assert refused.value.detail.precondition.value == "model_open"
    # Nothing was written: no open call left the adapter and no copy was made.
    assert [tool for tool, _args in rpc.calls] == ["revit_get_model_status"]
    assert not folder.exists()


def test_save_and_save_as(rpc: Rpc, tmp_path: Path) -> None:
    """AC22 as corrected: identity kept, revision moves by the adapter's own save; save-as records lineage."""
    port, identity, source = _port(rpc, tmp_path)
    key = _run(port.working_copy("model", tmp_path / "work"))
    harness_before = port.harness_model_id(key)
    saved = _run(port.save(key, "main"))
    assert saved.model_id == harness_before
    assert port.stamped_model_id(key) == "mdl_fake0002"  # the stamp is kept
    assert saved.revision == 43  # the real server bumps once per committed write (open was 42)
    assert port.take_adapter_writes() == {key: 43}
    assert saved.file_name == "tower.rvt"
    assert saved.file_sha256 == _sha(source)

    dest = tmp_path / "issued" / "tower-issued.rvt"
    saved_as = _run(port.save_as(key, dest))
    assert dest.read_bytes() == source.read_bytes()
    assert port.stamped_model_id(key) == "mdl_fake0002"  # the stamp survives save-as
    assert saved_as.model_id != harness_before
    assert identity.resolve(dest).derived_from == harness_before
    assert saved_as.file_name == "tower-issued.rvt"
    assert saved_as.revision == 44
    assert port.take_adapter_writes() == {key: 44}
    writes = [args for tool, args in rpc.calls if tool in ("revit_save_document", "revit_save_document_as")]
    assert [args["op_id"] for args in writes] == [writes[0]["op_id"], writes[1]["op_id"]]
    assert writes[0]["op_id"] != writes[1]["op_id"]  # fresh op_id per write
    assert writes[1]["path"] == str(dest.resolve())


def test_restore_checkpoint(rpc: Rpc, tmp_path: Path) -> None:
    """AC22: the named checkpoint is applied with confirm true and later state is reported lost."""
    port, _identity, _source = _port(rpc, tmp_path)
    key = _run(port.working_copy("model", tmp_path / "work"))
    checkpoint = _run(port.save_checkpoint(key, "checkpoint-a"))
    assert checkpoint.id == "cp-1"
    assert checkpoint.name == "checkpoint-a"
    listed = _run(port.list_checkpoints(key))
    assert [(row.id, row.name, row.revision) for row in listed] == [("cp-1", "checkpoint-a", 42)]

    assert port.take_adapter_writes() == {key: 43}  # the checkpoint save bumped 42 to 43
    restored = _run(port.restore_checkpoint(key, "checkpoint-a"))
    assert port.take_adapter_writes() == {key: 44}
    assert restored.checkpoint_id == "cp-1"
    assert restored.checkpoint_name == "checkpoint-a"
    assert restored.revision_before == 43
    assert restored.revision_after == 44
    assert restored.later_state_lost is True
    applies = [args for tool, args in rpc.calls if tool == "revit_apply_document_checkpoint"]
    assert len(applies) == 1
    assert applies[0]["confirm"] is True
    assert applies[0]["checkpoint"] == {"name": "checkpoint-a"}
    assert applies[0]["op_id"]


def test_never_starts_or_closes(rpc: Rpc, tmp_path: Path) -> None:
    """AC23: started_instances is empty and close_started does nothing; no start/close tool is ever sent."""
    port, _identity, _source = _port(rpc, tmp_path)
    key = _run(port.working_copy("model", tmp_path / "work"))
    instance = _run(port.locate(key))
    assert instance is not None
    assert _run(port.started_instances("revit")) == []
    calls_before = len(rpc.calls)
    assert _run(port.close_started("revit", [instance])) is None
    assert len(rpc.calls) == calls_before  # close_started sent nothing at all
    sent_tools = {tool for tool, _args in rpc.calls}
    assert sent_tools <= {"revit_get_model_status", "revit_open_document"}
    assert not any("close" in tool or "exit" in tool or "launch" in tool for tool in sent_tools)


def _role_map() -> Any:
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


def test_own_saves_are_not_model_changed_outside(rpc: Rpc, tmp_path: Path) -> None:
    """The adapter's own save, save-as and checkpoint save move the revision without MODEL_CHANGED_OUTSIDE."""
    port, _identity, _source = _port(rpc, tmp_path)

    async def call(tool: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
        del effect
        return await anyio.to_thread.run_sync(functools.partial(rpc.call, tool, arguments))

    reader = McpStateReader(call=call, role_map=_role_map())
    key = _run(port.working_copy("model", tmp_path / "work"))
    stamped = port.stamped_model_id(key)
    assert stamped == "mdl_fake0002"
    first = _run(reader.read(bound_model_id=stamped))
    assert first.revision == 42
    assert "MODEL_CHANGED_OUTSIDE" not in {issue.code for issue in first.issues}

    def note_drained() -> dict[str, int]:
        drained = port.take_adapter_writes()
        for _model_key in drained:
            reader.note_adapter_write()
        return drained

    saved = _run(port.save(key, "main"))
    assert saved.revision == 43
    assert note_drained() == {key: 43}
    after_save = _run(reader.read(bound_model_id=stamped))
    assert after_save.revision == 43
    assert "MODEL_CHANGED_OUTSIDE" not in {issue.code for issue in after_save.issues}
    assert port.stamped_model_id(key) == stamped  # identity kept, revision moved

    checkpoint = _run(port.save_checkpoint(key, "checkpoint-x"))
    assert checkpoint.id == "cp-1"
    assert note_drained() == {key: 44}
    after_checkpoint = _run(reader.read(bound_model_id=stamped))
    assert after_checkpoint.revision == 44
    assert "MODEL_CHANGED_OUTSIDE" not in {issue.code for issue in after_checkpoint.issues}

    saved_as = _run(port.save_as(key, tmp_path / "issued" / "tower-issued.rvt"))
    assert saved_as.revision == 45
    assert note_drained() == {key: 45}
    after_save_as = _run(reader.read(bound_model_id=stamped))
    assert after_save_as.revision == 45
    assert "MODEL_CHANGED_OUTSIDE" not in {issue.code for issue in after_save_as.issues}
    assert port.stamped_model_id(key) == stamped
