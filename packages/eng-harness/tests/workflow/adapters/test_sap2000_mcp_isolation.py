"""SAP2000 second-server isolation on the fakes (plan 0018 T3; spec 0018 AC4).

One server process drives one instance for its whole life: a crash on the `sap2000` role restarts
only that role, so only its `session_epoch` increases, its launch ownership is lost, and the `safe`
server is untouched and still answers. The adapter import is inside the test so a missing module
fails the test.
"""

import json
import os
from pathlib import Path

import anyio
import pytest
from eng_contract.errors import ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource

from eng_harness.errors import ToolFailed
from eng_harness.servers import CallEffect, ServerManager, ServersConfig
from eng_harness.servers._guard import ProcessGuard
from eng_harness.servers._hostlock import HostLocks
from eng_harness.servers._procinfo import ProcessIdentity

from . import _safe_mcp_case as safe_case
from . import _sap2000_mcp_case as case

_START = 1_700_000_000_000


def test_epochs_independent(tmp_path: Path, control: Path) -> None:
    """AC4: a crash on the sap2000 role raises only its epoch and loses only its launch ownership."""
    from eng_harness.adapters.safe_mcp._session_ops import SafeMcpSession
    from eng_harness.adapters.sap2000_mcp._session_ops import SapMcpSession

    clock = FixedClock(_START)
    safe_control = tmp_path / "safe_control.json"
    safe_control.write_text(json.dumps({"faults": [], "seed": {}}))
    sap_section = case.make_sap2000_config(tmp_path, control).servers["sap2000"]
    safe_section = safe_case.make_safe_config(tmp_path, safe_control).servers["safe"]
    # Validated once from plain data: passing the sections back into a new `ServersConfig`
    # would re-validate them and refuse the adapter's own build-pin fields.
    config = ServersConfig.model_validate(
        {"servers": {"sap2000": case.section_dict(sap_section), "safe": case.section_dict(safe_section)}}
    )
    locks = HostLocks(
        tmp_path / "locks", run_id="b701-iso", engine=ProcessIdentity(os.getpid(), "t0", "python"), clock=clock
    )

    async def body() -> None:
        sap_inspector = case.SapLaunchInspector(control)
        safe_inspector = safe_case.SafeLaunchInspector(safe_control)
        sap_guard = ProcessGuard(sap_inspector, tmp_path / "run-sap", host_exes=[case.SAP2000_EXE])
        safe_guard = ProcessGuard(safe_inspector, tmp_path / "run-safe", host_exes=[safe_case.SAFE_EXE])
        manager = ServerManager(config, tmp_path / "run")
        sap = SapMcpSession(
            sessions=manager,
            guard=sap_guard,
            inspector=sap_inspector,
            locks=locks,
            ids=SeededIdSource(b"sap-iso", clock),
        )
        safe = SafeMcpSession(
            sessions=manager,
            guard=safe_guard,
            inspector=safe_inspector,
            locks=locks,
            ids=SeededIdSource(b"safe-iso", clock),
        )
        async with manager:
            sap_opened = await sap.launch(clock.now())
            safe_opened = await safe.launch(clock.now())
            assert sap_opened.exe_name == "SAP2000.exe"
            assert safe_opened.exe_name == "SAFE.exe"

            sap_epoch_0 = manager.session_epoch("sap2000")
            safe_epoch_0 = manager.session_epoch("safe")
            sap_role_0 = manager.role_session("sap2000", "main")
            safe_role_0 = manager.role_session("safe", "main")

            case.arm_fault(control, "crash_during_call", "sap_get_model_status")
            with pytest.raises(ToolFailed) as crashed:
                await manager.call("sap2000", "main", "sap_get_model_status", {}, CallEffect.READ)
            assert crashed.value.detail.code is ErrorCode.HOST_NOT_CONNECTED

            revived = await manager.call("sap2000", "main", "sap_get_server_info", {}, CallEffect.READ)
            assert not revived.is_error  # the next call restarts only the lost role
            # The loss (+1) and the restart (+1) both raise the epoch; the other server stays at its own.
            assert manager.session_epoch("sap2000") == sap_epoch_0 + 2
            assert manager.session_epoch("safe") == safe_epoch_0
            assert manager.role_session("sap2000", "main") > sap_role_0
            assert manager.role_session("safe", "main") == safe_role_0
            assert not sap.owns(sap_opened)  # the crash ended the role's launch ownership
            assert safe.owns(safe_opened)  # the other product keeps its launch and lock

            safe_reply = await manager.call("safe", "main", "safe_get_server_info", {}, CallEffect.READ)
            assert not safe_reply.is_error  # the other server still answers

    anyio.run(body)
