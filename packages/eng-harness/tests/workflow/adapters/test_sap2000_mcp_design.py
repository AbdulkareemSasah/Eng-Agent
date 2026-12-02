"""SAP2000 design runs and results on the fake (plan 0018 T6; spec 0018 AC19).

Steel and concrete design runs report raw host output, never a verdict; concrete results for named
non-beam frames stay `NotImplementedGap` (SP-3); other design kinds are refused before any call. The
adapter import is inside the helpers so a missing module fails the tests.
"""

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource

from eng_harness.errors import NotImplementedGap
from eng_harness.kinds.csi import CsiDesignRun, CsiRows
from eng_harness.servers import CallEffect, ServerManager
from eng_harness.servers._guard import ProcessGuard
from eng_harness.servers._hostlock import HostLocks
from eng_harness.servers._procinfo import ProcessIdentity

from . import _sap2000_mcp_case as case

_START = 1_700_000_000_000
_BANNED_VERDICT_KEYS = frozenset({"pass", "fail", "status_ok", "verdict", "ok_ratio"})


def _design(tmp_path: Path, control: Path, clock: FixedClock, key: bytes) -> tuple[Any, SeededIdSource, ServerManager]:
    """The design runner with its server on the single `main` role (the import fails first)."""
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
    """Set the run flags and run the analysis through raw calls, so the design is allowed."""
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


def test_steel_run_and_raw_results(tmp_path: Path, control: Path) -> None:
    """AC19: the steel run reports raw host output on the `long` class; rows carry no verdict."""
    clock = FixedClock(_START)

    async def body() -> None:
        reads, ids, manager = _design(tmp_path, control, clock, b"steel")
        async with manager:
            await _opened(manager, tmp_path, control, clock, ids)
            with pytest.raises(ContractError) as early:
                await reads.run_design("steel")
            assert early.value.detail.code is ErrorCode.PRECONDITION_FAILED
            await _run_current(manager, ids)
            combos = await reads.design_combos("steel")
            assert combos.design_kind == "steel"
            assert [(item.name, item.strength_selected) for item in combos.items] == [("DSTL1", True)]
            assert [item.name for item in (await reads.design_combos("concrete")).items] == ["DCON1"]
            run = await reads.run_design("steel")
            assert isinstance(run, CsiDesignRun)
            assert run.reply["design_kind"] == "steel"
            assert run.reply["status"] == "finished"
            assert run.reply["wait"] is True
            assert run.reply["locked"] is True
            background = await reads.run_design("steel", wait=False)
            assert background.reply["status"] == "started"
            assert background.reply["wait"] is False
            results = await reads.design_results("steel")
            assert isinstance(results, CsiRows)
            assert len(results.rows) == 2
            row = results.rows[0]
            assert (row["frame_name"], row["combo_name"], row["design_kind"]) == ("F1", "DSTL1", "steel")
            assert isinstance(row["ratio"], float)
            assert isinstance(row["host_values"], dict)
            assert not (_BANNED_VERDICT_KEYS & set(row))
            named = await reads.design_results("steel", names=["F1"])
            assert [item["frame_name"] for item in named.rows] == ["F1"]
            grouped = await reads.design_results("steel", target="group")
            assert len(grouped.rows) == 2
            from eng_harness.adapters.sap2000_mcp import sap2000_mcp_allowlist

            allow = sap2000_mcp_allowlist()
            assert allow.descriptor("sap_run_design").timeout_class == "long"
            assert allow.descriptor("sap_get_design_results").timeout_class == "call"
            assert allow.descriptor("sap_list_design_combinations").timeout_class == "call"

    anyio.run(body)


def test_concrete_non_beam_gap(tmp_path: Path, control: Path) -> None:
    """AC19: concrete results for named non-beam frames stay `NotImplementedGap` (SP-3); a
    whole-model concrete read stays allowed."""
    clock = FixedClock(_START)

    async def body() -> None:
        reads, ids, manager = _design(tmp_path, control, clock, b"concrete-gap")
        async with manager:
            await _opened(manager, tmp_path, control, clock, ids)
            await _run_current(manager, ids)
            before = len(case.sap_calls(control))
            with pytest.raises(NotImplementedGap) as gap:
                await reads.design_results("concrete", names=["F1"])
            assert gap.value.message == ("concrete design results for frames that are not beams are not implemented")
            assert gap.value.evidence == ("SP-3",)
            with pytest.raises(NotImplementedGap):
                await reads.design_results("concrete", target="group")
            assert len(case.sap_calls(control)) == before
            whole = await reads.design_results("concrete")
            assert isinstance(whole, CsiRows)
            assert len(whole.rows) == 2
            assert {row["design_kind"] for row in whole.rows} == {"concrete"}

    anyio.run(body)


def test_unwired_design_kinds_refused(tmp_path: Path, control: Path) -> None:
    """AC19: design kinds no workflow names are refused before any host call."""
    clock = FixedClock(_START)

    async def body() -> None:
        reads, ids, manager = _design(tmp_path, control, clock, b"unwired")
        async with manager:
            await _opened(manager, tmp_path, control, clock, ids)
            await _run_current(manager, ids)
            before = len(case.sap_calls(control))
            for kind in ("aluminum", "cold_formed", "concrete_shell"):
                for label, call in (
                    ("run", reads.run_design(kind)),
                    ("results", reads.design_results(kind)),
                    ("combos", reads.design_combos(kind)),
                ):
                    with pytest.raises(ContractError, match=kind) as refused:
                        await call
                    assert refused.value.detail.code is ErrorCode.NOT_SUPPORTED_BY_VERSION, label
                    assert refused.value.detail.retryable is False
            assert len(case.sap_calls(control)) == before

    anyio.run(body)
