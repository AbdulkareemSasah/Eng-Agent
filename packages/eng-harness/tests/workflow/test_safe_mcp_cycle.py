"""SAFE end-to-end cycle over the fake (plan 0017 T9; spec 0017 AC23, section 4.4).

The AC23 block runs the real engine path (the real `ServerManager` against the fake server
process): launch, open a copy, read the state, import loads, check, save, run the analysis,
read soil pressures and base reactions, and end the run. The fake's op journal holds every
write step (each `safe_reconcile_operation` answers `applied`), the calls record holds every
step with the check and the save in order, and `close_started` ends only the launched
instance. The result case lists come from the T9 record-mode scenario, loaded by path: its
absence is the red case before T9.
"""

import importlib.util
import json
import os
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any, cast

import anyio
import pytest
from eng_contract.ids import FixedClock, SeededIdSource

from eng_harness._kinds import JointLoad, JointLoads, ModelPoints
from eng_harness.adapters.safe_mcp._analysis import SafeAnalysisRunner
from eng_harness.adapters.safe_mcp._checks import SafeLoadChecker, read_assigned_loads
from eng_harness.adapters.safe_mcp._edits import SafeEditWriter
from eng_harness.adapters.safe_mcp._errors import success_body
from eng_harness.adapters.safe_mcp._reconcile import reconcile_answer
from eng_harness.adapters.safe_mcp._results import read_base_reactions, read_soil_pressures
from eng_harness.adapters.safe_mcp._session_ops import SafeMcpSession
from eng_harness.adapters.safe_mcp._state import SafeStateReader
from eng_harness.servers import CallEffect, ServerManager
from eng_harness.servers._guard import ProcessGuard, StartedInstance
from eng_harness.servers._hostlock import HostLocks
from eng_harness.servers._procinfo import ProcessIdentity
from workflow.adapters import _safe_mcp_case as case

_PACKAGE = Path(__file__).resolve().parents[2]
_START = 1_700_000_000_000
_TOL = 1e-6  # the basis `checks.readback_relative_tolerance_ratio` stand-in of these tests

HostCall = Callable[[str, dict[str, Any], CallEffect], Awaitable[Mapping[str, Any]]]


def _recorded_cases() -> tuple[list[str], list[str]]:
    """The result case lists of the T9 record scenario; its absence is the red case before T9."""
    path = _PACKAGE / "acceptance" / "scripts" / "record_safe_mcp.py"
    assert path.is_file(), "the safe-mcp record-mode scenario is missing"
    spec = importlib.util.spec_from_file_location("record_safe_mcp", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return list(module.RESULT_CASES), list(module.RESULT_COMBOS)


def _seeded_control(tmp_path: Path) -> Path:
    """A control file whose fake serves soil pressures and base reactions for the cycle."""
    path = tmp_path / "cycle-control.json"
    path.write_text(
        json.dumps(
            {
                "faults": [],
                "seed": {
                    "model": {
                        "soil_pressures": [
                            {
                                "area": "A1",
                                "joint": "P1",
                                "spring": "SOIL",
                                "load_case": "CASE1",
                                "step_type": "",
                                "step_num": 0.0,
                                "ks_kN_m3": 20000.0,
                                "u3_mm": -3.0,
                                "nonlinearity": "compression_only",
                            }
                        ],
                        "base_reactions": {
                            "centroid_x_mm": 3000.0,
                            "centroid_y_mm": 3000.0,
                            "centroid_z_mm": 0.0,
                            "items": [
                                {
                                    "load_case": "CASE1",
                                    "fx_kN": 1.0,
                                    "fy_kN": 0.0,
                                    "fz_kN": 300.0,
                                    "mx_kNm": 0.0,
                                    "my_kNm": 0.0,
                                    "mz_kNm": 0.0,
                                }
                            ],
                        },
                    }
                },
            }
        )
    )
    return path


def _session(
    tmp_path: Path, control: Path, clock: FixedClock, ids: SeededIdSource
) -> tuple[SafeMcpSession, ServerManager, case.SafeLaunchInspector]:
    """The session, its server and the inspector, inside `async with` (the T3 setup)."""
    run_dir = tmp_path / "run"
    inspector = case.SafeLaunchInspector(control)
    guard = ProcessGuard(inspector, run_dir, host_exes=[case.SAFE_EXE])
    locks = HostLocks(
        tmp_path / "locks", run_id="b714-cycle", engine=ProcessIdentity(os.getpid(), "t0", "python"), clock=clock
    )
    manager = ServerManager(case.make_safe_config(tmp_path, control), run_dir, helpers=guard)
    return SafeMcpSession(sessions=manager, guard=guard, inspector=inspector, locks=locks, ids=ids), manager, inspector


async def _call(manager: ServerManager) -> HostCall:
    """One role call returning the raw tool result (the manager returns error replies, never raises)."""

    async def call(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
        result = await manager.call("safe", "main", tool, arguments, effect)
        return result.model_dump(by_alias=True, mode="json")

    return call


def _op_id(control: Path, tool: str) -> str:
    """The `op_id` of the `tool` call the fake answered."""
    found = next(entry for entry in case.safe_calls(control) if entry["tool"] == tool)["op_id"]
    assert isinstance(found, str)
    return found


async def _reconciled(call: HostCall, control: Path, tool: str) -> None:
    """The journal holds the `tool` write: its reconcile answer is `applied` with evidence."""
    raw = await call("safe_reconcile_operation", {"op_id": _op_id(control, tool)}, CallEffect.READ)
    assert not raw.get("isError"), tool
    status, evidence = reconcile_answer(success_body(dict(raw), tool="safe_reconcile_operation"))
    assert status == "applied", tool
    assert evidence, tool


def test_cycle_steps(tmp_path: Path, control: Path) -> None:
    """AC23: launch, open, read, import, check, save, analyse, read results; the journal holds
    every step, and only the started instance is closed."""
    del control  # the cycle seeds its own control with the result rows it reads
    cases, combos = _recorded_cases()
    clock = FixedClock(_START)
    ids = SeededIdSource(b"safe-cycle", clock)
    seeded = _seeded_control(tmp_path)

    async def body() -> None:
        session, manager, inspector = _session(tmp_path, seeded, clock, ids)
        source = tmp_path / "model.FDB"
        source.write_bytes(b"model-v1")
        original = source.read_bytes()
        async with manager:
            call = await _call(manager)
            working = await session.working_copy(source, tmp_path / "run" / "copies", clock.now())
            assert working.path.suffix == ".FDB"
            assert working.path.read_bytes() == original

            state = await SafeStateReader(call=call, ids=ids).read()
            assert set(state.payloads) == {
                "model.grid_system/1",
                "model.area_placements/1",
                "model.frame_placements/1",
                "harness.model_points/1",
                "model.sections/1",
                "model.materials/1",
                "model.load_set/1",
                "harness.joint_loads/1",
                "harness.safe_soil_supports/1",
            }
            assert len(state.fingerprint) == 64
            points = cast(ModelPoints, state.payloads["harness.model_points/1"])
            assert [point.name for point in points.points] == ["P1", "P2", "P3", "P4"]

            before = {
                (row["object_name"], row["load_pattern"]): (row.get("x_dim_mm"), row.get("y_dim_mm"))
                for row in await read_assigned_loads(call, ids)
            }
            payload = JointLoads(
                loads=[
                    JointLoad(
                        joint="P1",
                        pattern="Dead",
                        fx_kn=12.0,
                        fy_kn=0.0,
                        fz_kn=-150.0,
                        mx_knm=0.0,
                        my_knm=0.0,
                        mz_knm=0.0,
                        punch_x_mm=400.0,
                        punch_y_mm=600.0,
                    )
                ]
            )
            assert (await SafeEditWriter(call=call, ids=ids).import_joint_loads(payload)).written == 1
            checked = await SafeLoadChecker(call=call, ids=ids).check(
                payload, before=before, tolerance_ratio=_TOL, locked=False
            )
            assert checked.issues == ()
            assert checked.summary.clean is True

            saved = await session.save()
            assert saved["saved_to"] == str(working.path)

            runner = SafeAnalysisRunner(call=call, ids=ids)
            done = await runner.run()
            assert done.completed is True
            assert done.locked is True
            assert (await runner.status()).locked is True

            pressures = await read_soil_pressures(call, ids, cases=cases, combos=combos)
            assert len(pressures.rows) == 1
            assert pressures.rows[0].pressure_kpa == pytest.approx(60.0)
            base = await read_base_reactions(call, ids, cases=cases, combos=combos)
            assert len(base.rows) == 1
            assert (base.rows[0].fx_kn, base.rows[0].fz_kn) == (1.0, 300.0)

            for tool in ("safe_open_model", "safe_assign_joint_loads", "safe_save_model", "safe_run_analysis"):
                await _reconciled(call, seeded, tool)
            names = [entry["tool"] for entry in case.safe_calls(seeded)]
            assert names.index("safe_open_model") < names.index("safe_assign_joint_loads")
            assert names.index("safe_assign_joint_loads") < names.index("safe_save_model")
            assert names.index("safe_save_model") < names.index("safe_run_analysis")
            assert names.index("safe_run_analysis") < names.index("safe_get_soil_pressures")
            assert names.index("safe_get_soil_pressures") < names.index("safe_get_base_reactions")
            assert "safe_check_model" in names
            assert "safe_save_model" in names
            assert source.read_bytes() == original

            inspector.running[5000] = ProcessIdentity(5000, "t9", case.SAFE_EXE)  # foreign: never touched
            started = StartedInstance(working.instance.pid, working.instance.started_at, "SAFE.exe", False)
            await session.close([started])
            assert inspector.terminated == [
                ProcessIdentity(working.instance.pid, working.instance.started_at, "SAFE.exe")
            ]
            assert 5000 in inspector.running

    anyio.run(body)
