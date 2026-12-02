"""SAP2000 end-to-end block on the fake (plan 0018 T8; spec 0018 AC22).

The block drives the production session, state reader, tool port, analysis runner and result
readers against the synthetic sap2000-mcp fake as a real process: launch, open a copy, read the
state, define and assign a section, save, set the run cases, run the analysis, read joint
reactions, frame forces and base reactions, and end the run. Every write step's op journal entry
reconciles `applied` with evidence, the calls record holds the steps in order with the check and
the save, the original file is unchanged, and `close_started` ends only the launched instance.
On machines without /proc these tests fail; the lead runs them on Linux.
"""

from __future__ import annotations

import os
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

import anyio
from eng_contract.envelope import HostInfo, SuccessEnvelope
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.kinds.model import FramePlacements
from eng_contract.store import ResultStore

from eng_harness.adapters._args import HostTarget
from eng_harness.adapters._ledger import WriteLedger
from eng_harness.adapters._toolport import Binding
from eng_harness.ports import ServerCheck
from eng_harness.servers import CallEffect, ServerManager
from eng_harness.servers._guard import ProcessGuard, StartedInstance
from eng_harness.servers._hostlock import HostLocks
from eng_harness.servers._procinfo import ProcessIdentity
from workflow.adapters import _sap2000_mcp_case as case

_START = 1_700_000_000_000
_PID = 4242  # the fake's bound instance (tests/fakes/sap2000_mcp/server.py)

HostCall = Callable[[str, dict[str, Any], CallEffect], Awaitable[Mapping[str, Any]]]

_CHECK = ServerCheck(
    server="sap2000", build="test-build", min_build="", fingerprint="d" * 64,
    expected_fingerprint="d" * 64, ok=True, reason=None,
)  # fmt: skip
_HOST = HostInfo(
    program="SAP2000",
    version="26.0.0",
    model_id="mdl_01ARZ3NDEKTSV4RRFFQ69G5FAV",
    model_revision=0,
)


def _session(
    tmp_path: Path, control: Path, clock: FixedClock, ids: SeededIdSource
) -> tuple[Any, ServerManager, case.SapLaunchInspector]:
    """The session, its server and the inspector, inside `async with` (the T3 setup)."""
    from eng_harness.adapters.sap2000_mcp._session_ops import SapMcpSession

    run_dir = tmp_path / "run"
    run_dir.mkdir(parents=True, exist_ok=True)
    inspector = case.SapLaunchInspector(control)
    guard = ProcessGuard(inspector, run_dir, host_exes=[case.SAP2000_EXE])
    locks = HostLocks(
        tmp_path / "locks", run_id="b716-cycle", engine=ProcessIdentity(os.getpid(), "t0", "python"), clock=clock
    )
    manager = ServerManager(case.make_sap2000_config(tmp_path, control), run_dir, helpers=guard)
    return (
        SapMcpSession(sessions=manager, guard=guard, inspector=inspector, locks=locks, ids=ids),
        manager,
        inspector,
    )


def _call(manager: ServerManager) -> HostCall:
    """One role call returning the raw tool result (the manager returns error replies, never raises)."""

    async def call(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
        result = await manager.call("sap2000", "main", tool, arguments, effect)
        return result.model_dump(by_alias=True, mode="json")

    return call


class _Binder:
    """The bound instance of the only model; the server binds it at startup (no target)."""

    async def binding(self, host_key: str, model: str | None, descriptor: Any) -> Any:
        return Binding(target=HostTarget(product="SAP2000", pid=_PID), host=_HOST, owned=True)

    def revision(self, model_id: str) -> int | None:
        return None


def _port(
    binder: Any,
    config: Any,
    caller: Any,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> Any:
    """The `SapToolPort` over the fake (imported late so a missing module fails the test)."""
    from eng_harness.adapters.sap2000_mcp._edits import SapToolPort
    from eng_harness.adapters.sap2000_mcp._errors import SapErrorMapper

    return SapToolPort(
        binder=binder,
        config=config,
        server="sap2000",
        caller=caller,
        store=store,
        ledger=WriteLedger(run_dir),
        clock=clock,
        ids=ids,
        check=_CHECK,
        errors=SapErrorMapper(ids),
    )


async def _applied(port: Any, tool: str, items: list[dict[str, Any]], op_id: str) -> dict[str, Any]:
    """Call `tool` through the port and return its applied-write body (the dry_run goes first)."""
    reply = await port.call(tool, {"model": "m", "items": items}, op_id=op_id, model="m")
    assert isinstance(reply, SuccessEnvelope), reply
    assert isinstance(reply.data, dict)
    body = reply.data["value"]
    assert isinstance(body, dict)
    data = body["data"]
    assert isinstance(data, dict)
    assert data["op_id"] == op_id
    assert data["dry_run"] is False
    return body


def _read_back(body: dict[str, Any]) -> list[dict[str, Any]]:
    """The typed read-back rows of an applied-write body: the reply's data objects."""
    rows = body["read_back"]
    assert isinstance(rows, list)
    assert all(isinstance(row, dict) for row in rows)
    return rows


async def _reconciled(manager: ServerManager, control: Path, tool: str) -> None:
    """The fake's op journal holds the `tool` write: its reconcile answer is `applied` with evidence."""
    op_id = next(entry for entry in case.sap_calls(control) if entry["tool"] == tool)["op_id"]
    assert isinstance(op_id, str)
    result = await manager.call("sap2000", "main", "sap_reconcile_operation", {"op_id": op_id}, CallEffect.READ)
    assert not result.is_error, tool
    body = case.sap_body(result)
    data = body["data"]
    assert isinstance(data, dict)
    assert data["op_id"] == op_id, tool
    assert data["status"] == "applied", tool
    evidence = data["evidence"]
    assert isinstance(evidence, list), tool
    assert evidence, tool


def test_cycle_steps(tmp_path: Path, control: Path, store: ResultStore, clock: FixedClock, ids: SeededIdSource) -> None:
    """AC22: open the copy, read the state, assign a section, save, analyse, read forces and
    reactions; the journal holds every step, and only the started instance is closed."""

    async def body() -> None:
        from eng_harness.adapters.sap2000_mcp import _state as state
        from eng_harness.adapters.sap2000_mcp._analysis import SapMcpAnalysis
        from eng_harness.adapters.sap2000_mcp._results import SapMcpResults

        session, manager, inspector = _session(tmp_path, control, clock, ids)
        source = tmp_path / "model.SDB"
        source.write_bytes(b"model-v1")
        original = source.read_bytes()
        async with manager:
            call = _call(manager)
            working = await session.working_copy(source, tmp_path / "run" / "copies", clock.now())
            assert working.path.suffix == ".SDB"
            assert working.path.read_bytes() == original

            read = await state.SapMcpStateReader(call=call, ids=ids).read()
            assert set(read.payloads) == {
                "model.frame_placements/1",
                "model.area_placements/1",
                "harness.model_points/1",
                "model.sections/1",
                "model.materials/1",
                "model.load_set/1",
                "harness.model_check/1",
            }
            frames = read.payloads["model.frame_placements/1"]
            assert isinstance(frames, FramePlacements)
            assert [(frame.id, frame.kind) for frame in frames.frames] == [("F1", "other"), ("F2", "other")]
            assert len(read.fingerprint) == 64

            port = _port(
                _Binder(), case.make_sap2000_config(tmp_path, control), manager, store, tmp_path / "run", clock, ids
            )
            defined = await _applied(
                port,
                "sap_define_frame_sections",
                [
                    {
                        "name": "RS1",
                        "material": "C30",
                        "shape": {"kind": "rectangle", "depth_mm": 400.0, "width_mm": 400.0},
                    }
                ],
                "op-define-1",
            )
            assert [row["name"] for row in _read_back(defined)] == ["RS1"]
            assigned = await _applied(
                port, "sap_assign_frame_sections", [{"name": "F1", "section": "RS1"}], "op-assign-1"
            )
            assert _read_back(assigned)[0]["section"] == "RS1"

            saved = await session.save()
            assert saved["saved_to"] == str(working.path)

            runner = SapMcpAnalysis(call=call, ids=ids)
            flags = await runner.set_run_cases([{"case": "Dead", "run": True}, {"case": "Live", "run": True}])
            assert [(flag.case, flag.run) for flag in flags.flags] == [("Dead", True), ("Live", True)]
            finished = await runner.run(["Dead", "Live"])
            assert finished.status == "finished"
            assert finished.locked is True
            assert finished.saved_to == str(working.path)

            reads = SapMcpResults(call=call, ids=ids)
            joints = await reads.joint_reactions()
            assert len(joints.rows) == 4
            assert (joints.rows[0].joint, joints.rows[0].case.case, joints.rows[0].FZ_kN) == ("J1", "Dead", 12.5)
            forces = await reads.frame_forces()
            assert len(forces.rows) == 12
            first_force = next(row for row in forces.rows if row.member == "F1")
            assert (first_force.station_mm, first_force.P_kN, first_force.case.step) == (0.0, -12.5, "Max")
            base = await reads.base_reactions()
            assert len(base.rows) == 2
            assert (base.rows[0].case.case, base.rows[0].fz_kn) == ("Dead", 25.0)

            for tool in (
                "sap_open_model",
                "sap_define_frame_sections",
                "sap_assign_frame_sections",
                "sap_save_model",
                "sap_set_run_cases",
                "sap_run_analysis",
            ):
                await _reconciled(manager, control, tool)
            names = [entry["tool"] for entry in case.sap_calls(control)]
            assert (
                names.index("sap_open_model")
                < names.index("sap_define_frame_sections")
                < names.index("sap_assign_frame_sections")
                < names.index("sap_save_model")
                < names.index("sap_set_run_cases")
                < names.index("sap_run_analysis")
                < names.index("sap_get_joint_reactions")
            )
            assert names.index("sap_run_analysis") < names.index("sap_get_frame_forces")
            assert "sap_check_model" in names
            assert "sap_save_model" in names
            assert source.read_bytes() == original

            inspector.running[5000] = ProcessIdentity(5000, "t9", case.SAP2000_EXE)  # foreign: never touched
            started = StartedInstance(working.instance.pid, working.instance.started_at, "SAP2000.exe", False)
            await session.close([started])
            assert inspector.terminated == [
                ProcessIdentity(working.instance.pid, working.instance.started_at, "SAP2000.exe")
            ]
            assert 5000 in inspector.running

    anyio.run(body)
