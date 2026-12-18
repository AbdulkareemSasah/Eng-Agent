"""Kill the cycle at each write step and resume through reconcile (plan 0017 T9; spec 0017 AC24).

The fake crashes mid-call (`crash_during_call`, persisted model and journal): the write raises
`TIMEOUT_UNKNOWN_OUTCOME` through the manager exit, so the `pytest.raises` sits inside the
manager block. The next call restarts only the lost role against the persisted snapshot, the
reconcile of the cut `op_id` answers never-applied, the write is sent once more, and the cycle
completes without a repeated load write. The cycle rig and the record-scenario case lists are
reused from the cycle module, so the missing record script fails this test at the base too.
"""

import json
from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.errors import ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource
from workflow.adapters import _safe_mcp_case as case
from workflow.test_safe_mcp_cycle import HostCall, _call, _recorded_cases, _session

from eng_harness._kinds import JointLoad, JointLoads
from eng_harness.adapters.safe_mcp._analysis import SafeAnalysisRunner
from eng_harness.adapters.safe_mcp._checks import index_assigned, read_assigned_loads
from eng_harness.adapters.safe_mcp._edits import SafeEditWriter
from eng_harness.adapters.safe_mcp._errors import success_body
from eng_harness.adapters.safe_mcp._reconcile import reconcile_answer
from eng_harness.adapters.safe_mcp._results import read_base_reactions, read_soil_pressures
from eng_harness.adapters.safe_mcp._session_ops import parse_safe_error_reply
from eng_harness.errors import ToolFailed
from eng_harness.servers import CallEffect
from eng_harness.servers._guard import StartedInstance

_START = 1_700_000_000_000
_TOL = 1e-6  # the basis `checks.readback_relative_tolerance_ratio` stand-in of these tests

_CUTS = ("safe_assign_joint_loads", "safe_save_model", "safe_run_analysis")


def _persisted_control(tmp_path: Path) -> Path:
    """A control file whose fake persists its model and journal for crash-matrix restarts."""
    path = tmp_path / "resume-control.json"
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
                "persist_model": True,
            }
        )
    )
    return path


def _cut_args(cut: str) -> tuple[str, dict[str, Any]]:
    """The cut write with its explicit `op_id`: the same call is sent again after the crash."""
    if cut == "safe_assign_joint_loads":
        return "op-loads-1", {
            "op_id": "op-loads-1",
            "items": [
                {
                    "joint": "P1",
                    "pattern": "Dead",
                    "fx_kN": 10.0,
                    "fy_kN": 20.0,
                    "fz_kN": -150.0,
                    "mx_kNm": 1.0,
                    "my_kNm": 2.0,
                    "mz_kNm": 3.0,
                    "mode": "replace",
                }
            ],
        }
    if cut == "safe_save_model":
        return "op-save-1", {"op_id": "op-save-1", "confirm": True}
    assert cut == "safe_run_analysis"
    return "op-analysis-1", {"op_id": "op-analysis-1", "wait": True}


async def _reconcile_unknown(call: HostCall, op_id: str) -> None:
    """The cut never reached the journal: its reconcile errors with `NOT_FOUND`."""
    raw = await call("safe_reconcile_operation", {"op_id": op_id}, CallEffect.READ)
    failure = parse_safe_error_reply(dict(raw))
    assert failure is not None, op_id
    assert failure.code == "NOT_FOUND", op_id


async def _reconcile_applied(call: HostCall, control: Path, tool: str) -> None:
    """The journal holds the resent write: its reconcile answer is `applied` with evidence."""
    op_id = next(entry for entry in case.safe_calls(control) if entry["tool"] == tool)["op_id"]
    raw = await call("safe_reconcile_operation", {"op_id": op_id}, CallEffect.READ)
    assert not raw.get("isError"), tool
    status, evidence = reconcile_answer(success_body(dict(raw), tool="safe_reconcile_operation"))
    assert status == "applied", tool
    assert evidence, tool


@pytest.mark.parametrize("cut", list(_CUTS))
def test_crash_matrix(tmp_path: Path, cut: str) -> None:
    """AC24: killed at each write step, the cycle reconciles and completes with one load write."""
    cases, combos = _recorded_cases()
    clock = FixedClock(_START)
    ids = SeededIdSource(b"safe-resume", clock)
    control = _persisted_control(tmp_path)
    op_id, arguments = _cut_args(cut)
    payload = JointLoads(
        loads=[
            JointLoad(
                joint="P1",
                pattern="Dead",
                fx_kn=10.0,
                fy_kn=20.0,
                fz_kn=-150.0,
                mx_knm=1.0,
                my_knm=2.0,
                mz_knm=3.0,
            )
        ]
    )

    async def body() -> None:
        session, manager, inspector = _session(tmp_path, control, clock, ids)
        source = tmp_path / "model.FDB"
        source.write_bytes(b"model-v1")
        async with manager:
            call = await _call(manager)
            working = await session.working_copy(source, tmp_path / "run" / "copies", clock.now())
            if cut in ("safe_save_model", "safe_run_analysis"):
                assert (await SafeEditWriter(call=call, ids=ids).import_joint_loads(payload)).written == 1
            if cut == "safe_run_analysis":
                assert (await session.save())["saved_to"] == str(working.path)

            case.arm_fault(control, "crash_during_call", cut)
            with pytest.raises(ToolFailed) as lost:
                await manager.call("safe", "main", cut, arguments, CallEffect.WRITE)
            assert lost.value.detail.code is ErrorCode.TIMEOUT_UNKNOWN_OUTCOME

            # The role restarts on the next call against the persisted snapshot; the cut
            # crashed before dispatch, so its reconcile answers never-applied.
            await _reconcile_unknown(call, op_id)
            resent = await manager.call("safe", "main", cut, arguments, CallEffect.WRITE)
            assert not resent.is_error, cut
            await _reconcile_applied(call, control, cut)

            if cut == "safe_assign_joint_loads":
                assert (await session.save())["saved_to"] == str(working.path)
                done = await SafeAnalysisRunner(call=call, ids=ids).run()
                assert done.completed is True
            elif cut == "safe_save_model":
                done = await SafeAnalysisRunner(call=call, ids=ids).run()
                assert done.completed is True
            assert (await SafeAnalysisRunner(call=call, ids=ids).status()).locked is True
            pressures = await read_soil_pressures(call, ids, cases=cases, combos=combos)
            assert len(pressures.rows) == 1
            assert pressures.rows[0].pressure_kpa == pytest.approx(60.0)
            base = await read_base_reactions(call, ids, cases=cases, combos=combos)
            assert len(base.rows) == 1
            assert (base.rows[0].fx_kn, base.rows[0].fz_kn) == (1.0, 300.0)

            assigned = index_assigned(await read_assigned_loads(call, ids))
            assert assigned[("P1", "Dead")]["fx_kN"] == pytest.approx(10.0)
            # AC24: the load was never repeated: the crashed attempt is unnoted, the resend is the one write.
            assert len([entry for entry in case.safe_calls(control) if entry["tool"] == "safe_assign_joint_loads"]) == 1

            started = StartedInstance(working.instance.pid, working.instance.started_at, "SAFE.exe", False)
            await session.close([started])
            assert working.instance.pid in [identity.pid for identity in inspector.terminated]

    anyio.run(body)


def test_fresh_port_relocates_saved_copy(tmp_path: Path) -> None:
    """Lane 17: a fresh `SafeRunHostPort` over the same run dir reloads the working copy's binding.

    After a crash the resume builds a new port knowing only the original's file; the saved copy must
    still be locatable by key and restorable from its file, as the CSI port's persisted state allows
    (the engine's host-state screen restores a saved-but-unbound copy through this path).
    """
    import hashlib
    import os

    from eng_contract.store import LocationClass, ModelStateStore, ResultStore, Workspace
    from workflow.test_safe_mcp_cycle import _session as safe_session

    from eng_harness._kinds import HARNESS_KINDS
    from eng_harness.adapters import SafeRunHostPort
    from eng_harness.adapters._identity import IdentityStore
    from eng_harness.ports import SavedModel, ServerCheck
    from eng_harness.servers._hostlock import HostLocks
    from eng_harness.servers._procinfo import ProcessIdentity

    clock = FixedClock(_START)
    ids = SeededIdSource(b"safe-lane17-port", clock)
    control = _persisted_control(tmp_path)
    source = tmp_path / "model.FDB"
    source.write_bytes(b"model-v1")
    workspace = Workspace(root=tmp_path / "ws", classification=LocationClass.LOCAL)
    states = ModelStateStore(workspace, clock)
    identity = IdentityStore(workspace=workspace, states=states, ids=ids)
    store = ResultStore(workspace, HARNESS_KINDS, ids, clock)
    check = ServerCheck(
        server="safe", build="test-build", min_build="", fingerprint="d" * 64,
        expected_fingerprint="d" * 64, ok=True, reason=None,
    )  # fmt: skip

    async def body() -> None:
        _session, manager, inspector = safe_session(tmp_path, control, clock, ids)
        config = case.make_safe_config(tmp_path, control)

        def make_port(tag: str) -> SafeRunHostPort:
            return SafeRunHostPort(
                identity=identity, states=states, sessions=manager, inspector=inspector,
                locks=HostLocks(
                    tmp_path / f"locks-{tag}", run_id="lane17-safe",
                    engine=ProcessIdentity(os.getpid(), "t0", "python"), clock=clock,
                ),
                clock=clock, ids=ids, run_dir=tmp_path / "run", files={"m": source},
                server="safe", config=config.servers["safe"], visible=False,
                store=store, check=check,
            )  # fmt: skip

        async with manager:
            first = make_port("one")
            copy_key = await first.working_copy("m", tmp_path / "run" / "copies")
            held_first = await first.locate(copy_key)
            assert held_first is not None

            fresh = make_port("two")
            held = await fresh.locate(copy_key)
            assert held is not None
            assert held.instance_id == held_first.instance_id
            copy_path = fresh.model_files(copy_key)[0]
            assert copy_path.name == source.name
            assert copy_path.is_file()
            saved = SavedModel(
                model_id="mdl_01ARZ3NDEKTSV4RRFFQ69G5FAV",
                revision=0,
                fingerprint="",
                file_sha256=hashlib.sha256(copy_path.read_bytes()).hexdigest(),
                file_name=copy_path.name,
            )
            restored = await fresh.restore(copy_key, saved)
            assert restored.pid == held.pid

    anyio.run(body)
