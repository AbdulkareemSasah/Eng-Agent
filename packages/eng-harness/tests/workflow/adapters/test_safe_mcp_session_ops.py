"""SAFE session operations on the fake (plan 0017 T3; spec 0017 AC6, AC7, AC8, section 4.2).

The server process drives one SAFE instance for its whole life, so the session confirms the bound
instance by before/after snapshot around `safe_get_server_info`, locks it, opens the working copy
with `safe_open_model`, and ends only started instances. The adapter import is inside the test so
a missing module fails the test.
"""

import hashlib
import os
from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.store import LocationClass, ModelStateStore, Workspace

from eng_harness.servers import ServerManager, ServersConfig
from eng_harness.servers._guard import ProcessGuard, StartedInstance
from eng_harness.servers._hostlock import HostLocks
from eng_harness.servers._procinfo import ProcessIdentity

from . import _safe_mcp_case as case

_START = 1_700_000_000_000
FIRST_PID = 4242  # the pid the fake binds (tests/fakes/safe_mcp/server.py)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _writes(control: Path) -> list[dict[str, Any]]:
    return [call for call in case.safe_calls(control) if call["tool"] in ("safe_open_model", "safe_save_model")]


async def _open(
    tmp_path: Path, config: ServersConfig, control: Path, clock: FixedClock, ids: SeededIdSource
) -> tuple[Any, ServerManager, case.SafeLaunchInspector, ModelStateStore, Workspace]:
    """The session, its server, the inspector, the model-state store and the workspace, inside `async with`."""
    from eng_harness.adapters.safe_mcp._session_ops import SafeMcpSession

    workspace = Workspace(root=tmp_path / "ws", classification=LocationClass.LOCAL)
    states = ModelStateStore(workspace, clock)
    run_dir = tmp_path / "run"
    inspector = case.SafeLaunchInspector(control)
    guard = ProcessGuard(inspector, run_dir, host_exes=[case.SAFE_EXE])
    locks = HostLocks(
        tmp_path / "locks", run_id="b696", engine=ProcessIdentity(os.getpid(), "t0", "python"), clock=clock
    )
    manager = ServerManager(config, run_dir, helpers=guard)
    session = SafeMcpSession(sessions=manager, guard=guard, inspector=inspector, locks=locks, ids=ids)
    return session, manager, inspector, states, workspace


def test_working_copy_fdb(tmp_path: Path, control: Path) -> None:
    """AC6: a hidden instance is launched and locked, the copy opens by path, hashes match, units and
    the derived-from identity are recorded; save, restore and close_started keep launch ownership."""
    from eng_harness.adapters._identity import IdentityStore

    clock = FixedClock(_START)
    ids = SeededIdSource(b"session", clock)

    async def body() -> None:
        session, manager, inspector, states, workspace = await _open(
            tmp_path, case.make_safe_config(tmp_path, control), control, clock, ids
        )
        source = tmp_path / "model.FDB"
        source.write_bytes(b"model-v1")
        identity = IdentityStore(workspace=workspace, states=states, ids=ids)
        original = identity.resolve(source)
        assert original.derived_from is None
        async with manager:
            working = await session.working_copy(source, tmp_path / "run" / "copies", clock.now())
            assert working.path.suffix == ".FDB"
            assert working.path.read_bytes() == source.read_bytes()
            assert working.instance.pid == FIRST_PID
            assert working.instance.exe_name == "SAFE.exe"
            assert working.instance.visible is False
            assert working.units == "kN_m_C"  # the fake's present units, recorded at open
            assert working.server_model_id != ""  # the server's own id, evidence only (ADR-0032 stays authoritative)
            copied = identity.resolve(working.path)
            assert copied.derived_from == original.model_id
            held = session._locks.holder(
                "SAFE", ProcessIdentity(working.instance.pid, working.instance.started_at, "SAFE.exe")
            )
            assert held is not None and held.run_id == "b696"  # the instance is locked by this run

            saved = await session.save()
            assert saved["saved_to"] == str(working.path)
            writes = _writes(control)
            assert [call["tool"] for call in writes] == ["safe_open_model", "safe_save_model"]
            assert all(call.get("op_id") for call in writes)  # AC8: every write carries its ledger op_id
            assert len({call["op_id"] for call in writes}) == len(writes)  # one op_id per call
            opened = next(call for call in case.safe_calls(control) if call["tool"] == "safe_open_model")
            assert opened["path"] == str(working.path)

            restored = await session.restore(working.path, _sha(working.path), working.instance, clock.now())
            assert restored.pid == FIRST_PID
            assert len([c for c in case.safe_calls(control) if c["tool"] == "safe_open_model"]) == 2

            sent = len(case.safe_calls(control))
            with pytest.raises(ContractError, match="hash") as refused:
                await session.restore(working.path, "0" * 64, working.instance, clock.now())
            assert refused.value.detail.code is ErrorCode.CONFLICT
            assert len(case.safe_calls(control)) == sent  # refused before any call

            inspector.running[5000] = ProcessIdentity(5000, "t9", case.SAFE_EXE)  # foreign: never passed, never touched
            started = StartedInstance(working.instance.pid, working.instance.started_at, "SAFE.exe", False)
            await session.close([started])
            assert inspector.terminated == [
                ProcessIdentity(working.instance.pid, working.instance.started_at, "SAFE.exe")
            ]
            assert 5000 in inspector.running

    anyio.run(body)
