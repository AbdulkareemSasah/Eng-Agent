"""SAFE second-process isolation on the fake (plan 0017 T3; spec 0017 AC5).

One server process drives one SAFE instance for its whole life: a second process that binds the
same instance is refused with `HOST_LOCKED` on every call, so the adapter uses the single
topology only. The adapter import is inside the test so a missing module fails the test.
"""

import os
from pathlib import Path

import anyio
import pytest
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource

from eng_harness.servers import ServerManager

from . import _safe_mcp_case as case

_START = 1_700_000_000_000


def test_second_process_locked(tmp_path: Path, control: Path) -> None:
    """AC5: while the first server process holds the instance, the second answers `HOST_LOCKED`."""
    from eng_harness.adapters.safe_mcp._session_ops import SafeMcpSession
    from eng_harness.servers._guard import ProcessGuard
    from eng_harness.servers._hostlock import HostLocks
    from eng_harness.servers._procinfo import ProcessIdentity

    clock = FixedClock(_START)

    def _session(run: str, run_dir: Path, control_path: Path, seed: bytes) -> tuple[SafeMcpSession, ServerManager]:
        ids = SeededIdSource(seed, clock)
        inspector = case.SafeLaunchInspector(control_path)
        guard = ProcessGuard(inspector, run_dir, host_exes=[case.SAFE_EXE])
        locks = HostLocks(
            tmp_path / f"locks-{run}", run_id=run, engine=ProcessIdentity(os.getpid(), "t0", "python"), clock=clock
        )
        manager = ServerManager(case.make_safe_config(tmp_path, control_path), run_dir, helpers=guard)
        return SafeMcpSession(sessions=manager, guard=guard, inspector=inspector, locks=locks, ids=ids), manager

    async def body() -> None:
        first, manager1 = _session("first", tmp_path / "run-1", control, b"first")
        second, manager2 = _session("second", tmp_path / "run-2", control, b"second")
        async with manager1:
            opened = await first.launch(clock.now())
            assert opened.exe_name == "SAFE.exe"
            assert opened.visible is False
            async with manager2:
                with pytest.raises(ContractError) as refused:
                    await second.launch(clock.now())
                assert refused.value.detail.code is ErrorCode.HOST_LOCKED
                with pytest.raises(ContractError) as write_refused:  # every later call alike, reads and writes
                    await second.save()
                assert write_refused.value.detail.code is ErrorCode.HOST_LOCKED

    anyio.run(body)
