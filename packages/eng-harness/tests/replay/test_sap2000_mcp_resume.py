"""Kill the cycle at each write step and resume through reconcile (plan 0018 T8; spec 0018 AC22).

The fake crashes mid-call (`crash_during_call`, persisted model and journal): the write raises
`TIMEOUT_UNKNOWN_OUTCOME` through the manager, so the `pytest.raises` sits inside the manager
block. The next call restarts only the lost role against the persisted snapshot, the reconcile
of the cut `op_id` answers `NOT_FOUND` (nothing was ever applied under it), the write is sent
once more with the same `op_id`, and the cycle completes without a repeated write. The closing
write goes through the production tool port, so the T5 modules stay in this test's path.
Runs on Linux and on Windows through the platform launcher (lane 7 fixtures).
"""

import json
from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.errors import ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.mcp import extract_raw_reply
from eng_contract.store import ResultStore
from workflow.adapters import _sap2000_mcp_case as case
from workflow.test_sap2000_mcp_cycle import HostCall, _applied, _Binder, _call, _port, _read_back, _session

from eng_harness.adapters.sap2000_mcp._errors import parse_sap_error_reply
from eng_harness.errors import ToolFailed
from eng_harness.servers import CallEffect

_START = 1_700_000_000_000

_CUTS = ("sap_assign_frame_sections", "sap_save_model", "sap_run_analysis")


def _persisted_control(tmp_path: Path) -> Path:
    """A control file whose fake persists its model and journal for crash-matrix restarts."""
    path = tmp_path / "resume-control.json"
    path.write_text(json.dumps({"faults": [], "seed": {}, "persist_model": True}))
    return path


def _cut_args(cut: str) -> tuple[str, dict[str, Any]]:
    """The cut write with its explicit `op_id`: the same call is sent again after the crash."""
    if cut == "sap_assign_frame_sections":
        return "op-assign-1", {"op_id": "op-assign-1", "items": [{"name": "F1", "section": "FSEC-R"}]}
    if cut == "sap_save_model":
        return "op-save-1", {"op_id": "op-save-1", "confirm": True}
    assert cut == "sap_run_analysis"
    return "op-run-1", {"op_id": "op-run-1", "wait": True, "cases": ["Dead", "Live"]}


async def _reconcile_unknown(call: HostCall, op_id: str) -> None:
    """The cut never reached the journal: its reconcile errors with `NOT_FOUND`."""
    raw = await call("sap_reconcile_operation", {"op_id": op_id}, CallEffect.READ)
    failure = parse_sap_error_reply(raw)
    assert failure is not None, op_id
    assert failure.code == "NOT_FOUND", op_id


async def _reconcile_applied(call: HostCall, control: Path, tool: str) -> None:
    """The journal holds the resent write: its reconcile answer is `applied` with evidence."""
    op_id = next(entry for entry in case.sap_calls(control) if entry["tool"] == tool)["op_id"]
    assert isinstance(op_id, str)
    raw = await call("sap_reconcile_operation", {"op_id": op_id}, CallEffect.READ)
    reply = extract_raw_reply(raw)
    assert not reply.is_error, tool
    assert len(reply.json_texts) == 1, tool
    first = reply.json_texts[0]
    assert isinstance(first, dict), tool
    data = first.get("data")
    assert isinstance(data, dict), tool
    assert data["op_id"] == op_id, tool
    assert data["status"] == "applied", tool
    evidence = data["evidence"]
    assert isinstance(evidence, list), tool
    assert evidence, tool


@pytest.mark.parametrize("cut", list(_CUTS))
def test_crash_matrix(tmp_path: Path, store: ResultStore, cut: str) -> None:
    """AC22: killed at each write step, the cycle reconciles and completes with one section assign."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"sap2000-resume", clock)
    control = _persisted_control(tmp_path)
    op_id, arguments = _cut_args(cut)

    async def body() -> None:
        from eng_harness.adapters.sap2000_mcp._analysis import SapMcpAnalysis
        from eng_harness.adapters.sap2000_mcp._results import SapMcpResults

        session, manager, _inspector = _session(tmp_path, control, clock, ids)
        source = tmp_path / "model.SDB"
        source.write_bytes(b"model-v1")
        async with manager:
            call = _call(manager)
            working = await session.working_copy(source, tmp_path / "run" / "copies", clock.now())
            if cut in ("sap_save_model", "sap_run_analysis"):
                prefix = await manager.call(
                    "sap2000",
                    "main",
                    "sap_assign_frame_sections",
                    {"op_id": "op-assign-1", "items": [{"name": "F1", "section": "FSEC-R"}]},
                    CallEffect.WRITE,
                )
                assert not prefix.is_error
            if cut == "sap_run_analysis":
                saved = await session.save()
                assert saved["saved_to"] == str(working.path)

            case.arm_fault(control, "crash_during_call", cut)
            with pytest.raises(ToolFailed) as lost:
                await manager.call("sap2000", "main", cut, arguments, CallEffect.WRITE)
            assert lost.value.detail.code is ErrorCode.TIMEOUT_UNKNOWN_OUTCOME

            # The role restarts on the next call against the persisted snapshot; the cut
            # crashed before dispatch, so its reconcile answers never-applied.
            await _reconcile_unknown(call, op_id)
            resent = await manager.call("sap2000", "main", cut, arguments, CallEffect.WRITE)
            assert not resent.is_error, cut
            await _reconcile_applied(call, control, cut)

            if cut == "sap_assign_frame_sections":
                assert (await session.save())["saved_to"] == str(working.path)
            runner = SapMcpAnalysis(call=call, ids=ids)
            if cut != "sap_run_analysis":
                finished = await runner.run(["Dead", "Live"])
                assert finished.status == "finished"
            assert (await runner.status()).locked is True

            reads = SapMcpResults(call=call, ids=ids)
            joints = await reads.joint_reactions()
            assert len(joints.rows) == 4
            forces = await reads.frame_forces()
            assert len(forces.rows) == 12
            assert next(row for row in forces.rows if row.member == "F1").P_kN == -12.5

            frames = await call("sap_list_frames", {}, CallEffect.READ)
            reply = extract_raw_reply(frames)
            assert not reply.is_error, cut
            assert len(reply.json_texts) == 1, cut
            body = reply.json_texts[0]
            assert isinstance(body, dict), cut
            listed = body.get("data")
            assert isinstance(listed, dict)
            items = listed.get("items")
            assert isinstance(items, list)
            match = next(row for row in items if isinstance(row, dict) and row["name"] == "F1")
            assert isinstance(match, dict), cut
            assert match["section"] == "FSEC-R"
            # AC22: the section assign was never repeated: the crashed attempt is unnoted,
            # the resend is the one write.
            calls = case.sap_calls(control)
            assert len([entry for entry in calls if entry["tool"] == cut]) == 1
            assigns = [entry for entry in calls if entry["tool"] == "sap_assign_frame_sections"]
            assert len(assigns) == 1
            assert source.read_bytes() == b"model-v1"

            # The production port still writes after the crash and restart (the T5 path).
            # Analysis locked the model, so the results go first (the documented unlock step).
            unlocked = await manager.call(
                "sap2000",
                "main",
                "sap_delete_analysis_results",
                {"op_id": "op-unlock-1", "confirm": True},
                CallEffect.WRITE,
            )
            assert not unlocked.is_error, cut
            port = _port(
                _Binder(), case.make_sap2000_config(tmp_path, control), manager, store, tmp_path / "run", clock, ids
            )
            extra = await _applied(
                port,
                "sap_define_frame_sections",
                [
                    {
                        "name": "RS9",
                        "material": "C30",
                        "shape": {"kind": "rectangle", "depth_mm": 400.0, "width_mm": 400.0},
                    }
                ],
                "op-extra-1",
            )
            assert [row["name"] for row in _read_back(extra)] == ["RS9"]

    anyio.run(body)


def test_fresh_port_relocates_saved_copy(tmp_path: Path) -> None:
    """Lane 17: a fresh `SapRunHostPort` over the same run dir reloads the working copy's binding.

    After a crash the resume builds a new port knowing only the original's file; the saved copy must
    still be locatable by key and restorable from its file, as the CSI port's persisted state allows
    (the engine's host-state screen restores a saved-but-unbound copy through this path).
    """
    import hashlib
    import os

    from eng_contract.store import LocationClass, ModelStateStore, Workspace
    from workflow.test_sap2000_mcp_cycle import _session as sap_session

    from eng_harness._kinds import HARNESS_KINDS
    from eng_harness.adapters import SapRunHostPort
    from eng_harness.adapters._identity import IdentityStore
    from eng_harness.ports import SavedModel, ServerCheck
    from eng_harness.servers._hostlock import HostLocks
    from eng_harness.servers._procinfo import ProcessIdentity

    clock = FixedClock(_START)
    ids = SeededIdSource(b"sap-lane17-port", clock)
    control = _persisted_control(tmp_path)
    source = tmp_path / "model.SDB"
    source.write_bytes(b"model-v1")
    workspace = Workspace(root=tmp_path / "ws", classification=LocationClass.LOCAL)
    states = ModelStateStore(workspace, clock)
    identity = IdentityStore(workspace=workspace, states=states, ids=ids)
    store = ResultStore(workspace, HARNESS_KINDS, ids, clock)
    check = ServerCheck(
        server="sap2000", build="test-build", min_build="", fingerprint="d" * 64,
        expected_fingerprint="d" * 64, ok=True, reason=None,
    )  # fmt: skip

    async def body() -> None:
        _session, manager, inspector = sap_session(tmp_path, control, clock, ids)
        config = case.make_sap2000_config(tmp_path, control)

        def make_port(tag: str) -> SapRunHostPort:
            return SapRunHostPort(
                identity=identity, states=states, sessions=manager, inspector=inspector,
                locks=HostLocks(
                    tmp_path / f"locks-{tag}", run_id="lane17-sap",
                    engine=ProcessIdentity(os.getpid(), "t0", "python"), clock=clock,
                ),
                clock=clock, ids=ids, run_dir=tmp_path / "run", files={"m": source},
                server="sap2000", config=config.servers["sap2000"], visible=False,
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
