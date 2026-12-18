"""SAP2000 result readers on the fake (plan 0018 T6; spec 0018 AC18).

Joint reactions, frame forces and base reactions map to their kinds in canonical units, rows keep
station and step type, and the requested case/combo selection is passed through. The adapter import
is inside the helpers so a missing module fails the tests.
"""

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.errors import ContractError, ErrorCode, Precondition
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.kinds.forces import JointReactions, MemberEnd

from eng_harness._kinds import BaseReactions
from eng_harness.servers import CallEffect, ServerManager
from eng_harness.servers._guard import ProcessGuard
from eng_harness.servers._hostlock import HostLocks
from eng_harness.servers._procinfo import ProcessIdentity

from . import _sap2000_mcp_case as case

_START = 1_700_000_000_000


def _reads(tmp_path: Path, control: Path, clock: FixedClock, key: bytes) -> tuple[Any, SeededIdSource, ServerManager]:
    """The result readers with their server on the single `main` role (the import fails first)."""
    from eng_harness.adapters.sap2000_mcp import _results as results

    manager = ServerManager(case.make_sap2000_config(tmp_path, control), tmp_path / "run")
    ids = SeededIdSource(key, clock)

    async def call(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
        result = await manager.call("sap2000", "main", tool, arguments, effect)
        return result.model_dump(by_alias=True, mode="json")

    return results.SapMcpResults(call=call, ids=ids), ids, manager


async def _opened(manager: ServerManager, tmp_path: Path, control: Path, clock: FixedClock, ids: SeededIdSource) -> Any:
    """A working copy opened on the launched instance and saved."""
    from eng_harness.adapters.sap2000_mcp._session_ops import SapMcpSession

    run_dir = tmp_path / "run"
    inspector = case.SapLaunchInspector(control)
    guard = ProcessGuard(inspector, run_dir, host_exes=[case.SAP2000_EXE])
    locks = HostLocks(
        tmp_path / "locks",
        run_id="b710",
        engine=ProcessIdentity(os.getpid(), "t0", "python"),
        clock=clock,
    )
    session = SapMcpSession(sessions=manager, guard=guard, inspector=inspector, locks=locks, ids=ids)
    source = tmp_path / "model.SDB"
    source.write_bytes(b"model-v1")
    working = await session.working_copy(source, run_dir / "copies", clock.now())
    await session.save()
    return working


async def _run_current(manager: ServerManager, ids: SeededIdSource) -> None:
    """Set the run flags and run the analysis through raw calls, so the results are current."""
    set_cases = await manager.call(
        "sap2000",
        "main",
        "sap_set_run_cases",
        {
            "op_id": ids.new_ulid(),
            "items": [{"case": "Dead", "run": True}, {"case": "Live", "run": True}],
        },
        CallEffect.WRITE,
    )
    assert not set_cases.is_error
    ran = await manager.call(
        "sap2000", "main", "sap_run_analysis", {"op_id": ids.new_ulid(), "wait": True}, CallEffect.WRITE
    )
    assert not ran.is_error


def _envelope(data: dict[str, Any]) -> dict[str, Any]:
    """A success envelope in the server shape around `data`."""
    return {
        "ok": True,
        "kind": "sap.joint_reactions/1",
        "summary": {"count": 1, "offset": 0, "limit": 200, "total": 1},
        "data": data,
        "complete": True,
        "warnings": [],
        "provenance": {
            "tool": "sap2000-mcp/test",
            "tool_version": "0.1.0",
            "host": {"program": "SAP2000", "pid": 4242, "model_id": "mdl_x", "model_revision": 0},
            "started_at": "2026-01-01T00:00:00.000Z",
            "duration_ms": 0,
        },
    }


def _result(body: dict[str, Any], *, error: bool = False) -> Mapping[str, Any]:
    """An MCP result mapping carrying `body` as one JSON text block."""
    return {"content": [{"type": "text", "text": json.dumps(body)}], "isError": error}


def _joint_row(name: str, case: str = "Dead") -> dict[str, Any]:
    """One valid joint-reaction row in boundary units."""
    return {
        "obj": name,
        "elm": name,
        "load_case": case,
        "step_type": "Max",
        "step_num": 0.0,
        "f1_kN": 0.0,
        "f2_kN": 0.0,
        "f3_kN": 12.5,
        "m1_kNm": 0.0,
        "m2_kNm": 0.0,
        "m3_kNm": 0.0,
    }


def test_reply_kinds_and_units(tmp_path: Path, control: Path) -> None:
    """AC18: the replies become joint reactions, member end forces and base reactions in canonical
    units, rows keep station and step type, and the selection is passed through."""
    clock = FixedClock(_START)

    async def body() -> None:
        reads, ids, manager = _reads(tmp_path, control, clock, b"replies")
        async with manager:
            await _opened(manager, tmp_path, control, clock, ids)
            await _run_current(manager, ids)
            joints = await reads.joint_reactions()
            assert isinstance(joints, JointReactions)
            assert joints.axes == "global"
            assert len(joints.rows) == 4
            first = joints.rows[0]
            assert (first.joint, first.case.case, first.case.case_type, first.case.step) == (
                "J1",
                "Dead",
                "load_case",
                "Max",
            )
            assert (first.FX_kN, first.FY_kN, first.FZ_kN) == (0.0, 0.0, 12.5)
            assert (first.MX_kNm, first.MY_kNm, first.MZ_kNm) == (0.0, 0.0, 0.0)
            dead = await reads.joint_reactions(cases=["Dead"])
            assert len(dead.rows) == 2
            assert {row.case.case for row in dead.rows} == {"Dead"}
            combo = await reads.joint_reactions(combos=["Dead"])
            assert len(combo.rows) == 2
            assert {row.case.case_type for row in combo.rows} == {"load_combination"}
            assert (await reads.joint_reactions(combos=["ULS"])).rows == []
            named = await reads.joint_reactions(names=["J1"])
            assert {row.joint for row in named.rows} == {"J1"}
            assert len((await reads.joint_reactions(steps=[0.0])).rows) == 4
            assert (await reads.joint_reactions(step_types=["Min"])).rows == []
            forces = await reads.frame_forces()
            assert isinstance(forces, MemberEnd)
            assert forces.sign_convention == "host_local/1"
            assert len(forces.rows) == 12
            first_force = [row for row in forces.rows if row.member == "F1"][:3]
            assert [row.station_mm for row in first_force] == [0.0, 1500.0, 3000.0]
            assert first_force[0].P_kN == -12.5
            assert first_force[0].end is None
            assert first_force[0].case.step == "Max"
            selected = await reads.frame_forces(objects=["F1"], cases=["Dead"])
            assert len(selected.rows) == 3
            assert {row.member for row in selected.rows} == {"F1"}
            base = await reads.base_reactions()
            assert isinstance(base, BaseReactions)
            assert base.moment_reference == "host_unconfirmed/1"
            assert len(base.rows) == 2
            assert (base.rows[0].case.case, base.rows[0].fz_kn) == ("Dead", 25.0)
            assert (base.rows[0].mx_knm, base.rows[0].my_knm, base.rows[0].mz_knm) == (0.0, 0.0, 0.0)

    anyio.run(body)


def test_results_paging_and_limit(tmp_path: Path, control: Path) -> None:
    """AC11: a full page is followed past the end; a `LIMIT_EXCEEDED` keeps the received count."""
    from eng_harness.adapters.sap2000_mcp import _results as results

    async def paged() -> None:
        async def stub(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
            assert tool == "sap_get_joint_reactions"
            assert effect is CallEffect.READ
            rows = [_joint_row(f"J{i:04d}") for i in range(results._PAGE_LIMIT)] if arguments["offset"] == 0 else []
            return _result(_envelope({"items": rows}))

        reads = results.SapMcpResults(call=stub, ids=SeededIdSource(b"results-paged", FixedClock(_START)))
        joints = await reads.joint_reactions()
        assert len(joints.rows) == results._PAGE_LIMIT

    anyio.run(paged)

    async def limited() -> None:
        async def stub(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
            assert tool == "sap_get_joint_reactions"
            if arguments["offset"] == 0:
                rows = [_joint_row(f"J{i:04d}") for i in range(results._PAGE_LIMIT)]
                return _result(_envelope({"items": rows}))
            return _result(
                {
                    "ok": False,
                    "error": {"code": "LIMIT_EXCEEDED", "message": "limit 6000 exceeds maximum 5000."},
                },
                error=True,
            )

        reads = results.SapMcpResults(call=stub, ids=SeededIdSource(b"results-limited", FixedClock(_START)))
        with pytest.raises(ContractError) as caught:
            await reads.joint_reactions()
        assert caught.value.detail.code is ErrorCode.LIMIT_EXCEEDED
        assert caught.value.detail.received == results._PAGE_LIMIT

    anyio.run(limited)


def test_results_error_paths(tmp_path: Path, control: Path) -> None:
    """AC18: a stale read maps the host error; a malformed row is `HOST_ERROR`."""
    from eng_harness.adapters.sap2000_mcp import _results as results

    del tmp_path, control

    async def stale() -> None:
        async def stub(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
            assert tool == "sap_get_joint_reactions"
            assert effect is CallEffect.READ
            assert arguments["cases"] == []
            return _result(
                {
                    "ok": False,
                    "error": {
                        "code": "PRECONDITION_FAILED",
                        "message": "Current analysis results are missing.",
                        "precondition": "analysis_current",
                    },
                },
                error=True,
            )

        reads = results.SapMcpResults(call=stub, ids=SeededIdSource(b"results-stale", FixedClock(_START)))
        with pytest.raises(ContractError) as caught:
            await reads.joint_reactions()
        assert caught.value.detail.code is ErrorCode.PRECONDITION_FAILED
        assert caught.value.detail.precondition is Precondition.analysis_current

    anyio.run(stale)

    async def malformed() -> None:
        row = _joint_row("J1")
        del row["f1_kN"]

        async def stub(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
            assert tool == "sap_get_joint_reactions"
            return _result(_envelope({"items": [row]}))

        reads = results.SapMcpResults(call=stub, ids=SeededIdSource(b"results-malformed", FixedClock(_START)))
        with pytest.raises(ContractError) as caught:
            await reads.joint_reactions()
        assert caught.value.detail.code is ErrorCode.HOST_ERROR
        assert caught.value.detail.host_code == "UNEXPECTED_REPLY"

    anyio.run(malformed)
