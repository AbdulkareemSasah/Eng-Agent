"""IDEA StatiCa calculation and verdict reads on the synthetic fake (plan 0020 T8a; spec 0020 AC10, AC11).

The fake runs as a real process through `ServerManager` and the shared launcher
(`tests/fakes/idea_statica/launch.py`). A counting caller records every host call so the
no-`op_id`, never-re-run and never-read-on-stale rules are observable; one stub-caller
test drives the `wait: false` poll to `analysis_current` (the fake never completes a
queued run by itself, so its poll times out instead).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.errors import ContractError, ErrorCode, Precondition
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.verdicts import VerdictStatus
from fakes.idea_statica.launch import SERVER, config, control, manager, set_faults, wrapper
from mcp import types

from eng_harness.adapters._errors import HostHealth
from eng_harness.adapters.idea_statica_mcp._calculate import (
    get_check_results,
    run_calculation,
)
from eng_harness.adapters.idea_statica_mcp._errors import IdeaStaticaErrorMapper
from eng_harness.servers import CallEffect

GUID = "00000000-0000-0000-0000-000000000001"
_START = 1_700_000_000_000
HOST_KEY = "idea"


def _mapper() -> IdeaStaticaErrorMapper:
    return IdeaStaticaErrorMapper(SeededIdSource(b"calc", FixedClock(_START, 1)))


class CountingCaller:
    """Delegates to the `ServerManager` and records `(tool, arguments)` of every call."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def call(self, server: str, role: str, tool: str, arguments: Any, effect: CallEffect) -> Any:
        self.calls.append((tool, dict(arguments)))
        return await self._inner.call(server, role, tool, arguments, effect)

    def tools(self) -> list[str]:
        return [tool for tool, _ in self.calls]

    def args_of(self, tool: str) -> list[dict[str, Any]]:
        return [args for name, args in self.calls if name == tool]


async def _open(caller: Any, tmp_path: Path) -> None:
    result = await caller.call(
        SERVER, "main", "idea_open_project", {"path": str(tmp_path / "synthetic.ideaCon")}, CallEffect.WRITE
    )
    assert result.is_error is False, result.model_dump(by_alias=True)


_LOAD_ITEM = {
    "connection_id": GUID,
    "load_effect_name": "synthetic-load",
    "member_id": 1,
    "position": 0,
    "n_kN": 1.0,
    "qy_kN": 2.0,
    "qz_kN": 3.0,
    "mx_kNm": 4.0,
    "my_kNm": 5.0,
    "mz_kNm": 6.0,
}


def _rig(tmp_path: Path, faults: list[dict[str, Any]] | None = None) -> tuple[Any, Path]:
    ctl = control(tmp_path, faults or [])
    return config(ctl, wrapper(tmp_path), "rest"), ctl


def test_stale_results_precondition(tmp_path: Path) -> None:
    """AC10: stale analysis refuses with `analysis_current` before any verdict is read."""
    cfg, _ = _rig(tmp_path)

    async def body() -> None:
        async with manager(cfg, tmp_path) as mgr:
            caller = CountingCaller(mgr)
            await _open(caller, tmp_path)
            with pytest.raises(ContractError) as caught:
                await get_check_results(
                    caller,
                    server=SERVER,
                    role="main",
                    mapper=_mapper(),
                    design_code="synthetic",
                    route="rest",
                    load_map_confirmed=True,
                )
            assert caught.value.detail.code is ErrorCode.PRECONDITION_FAILED
            assert caught.value.detail.precondition is Precondition.analysis_current
            assert "idea_get_check_results" not in caller.tools()

            # Fresh results, then a write makes them stale again: same refusal.
            await run_calculation(
                caller,
                server=SERVER,
                role="main",
                mapper=_mapper(),
                design_code="synthetic",
                route="rest",
                load_map_confirmed=True,
                wait=True,
            )
            written = await caller.call(
                SERVER,
                "main",
                "idea_set_load_effects",
                {"items": [_LOAD_ITEM], "op_id": "op-write"},
                CallEffect.WRITE,
            )
            assert written.is_error is False
            before = len(caller.args_of("idea_get_check_results"))
            with pytest.raises(ContractError) as stale:
                await get_check_results(
                    caller,
                    server=SERVER,
                    role="main",
                    mapper=_mapper(),
                    design_code="synthetic",
                    route="rest",
                    load_map_confirmed=True,
                )
            assert stale.value.detail.precondition is Precondition.analysis_current
            assert len(caller.args_of("idea_get_check_results")) == before

    anyio.run(body)


def test_wait_true_verdicts_and_kernel_messages(tmp_path: Path) -> None:
    """AC10/AC11: `wait: true` sends no `op_id`; verdicts are host verdicts and kernel text is verbatim."""
    cfg, _ = _rig(tmp_path)

    async def body() -> None:
        async with manager(cfg, tmp_path) as mgr:
            caller = CountingCaller(mgr)
            await _open(caller, tmp_path)
            result = await run_calculation(
                caller,
                server=SERVER,
                role="main",
                mapper=_mapper(),
                design_code="synthetic",
                route="rest",
                load_map_confirmed=True,
                connection_ids=[GUID],
                wait=True,
            )
            assert caller.args_of("idea_run_calculation") == [{"connection_ids": [GUID], "wait": True}]
            assert result.calculation["status"] == "completed"
            assert result.status.analysis_current is True
            statuses = [verdict.status for verdict in result.verdicts.verdicts]
            assert VerdictStatus.FAIL in statuses  # the host FAIL (ratio 1.5) is never upgraded
            assert VerdictStatus.ERROR in statuses
            assert all(verdict.ratio_limit == 1.0 for verdict in result.verdicts.verdicts)
            assert result.kernel_messages[0]["message"] == "Synthetic kernel message."
            assert result.kernel_messages[0]["code"] == "SYNTHETIC_KERNEL"

    anyio.run(body)


def test_wait_false_timeout_no_rerun(tmp_path: Path) -> None:
    """AC11: a queued run that never becomes current times out `unknown`; it is never re-run."""
    cfg, _ = _rig(tmp_path)
    health = HostHealth()

    async def body() -> None:
        async with manager(cfg, tmp_path) as mgr:
            caller = CountingCaller(mgr)
            await _open(caller, tmp_path)
            with pytest.raises(ContractError) as caught:
                await run_calculation(
                    caller,
                    server=SERVER,
                    role="main",
                    mapper=_mapper(),
                    design_code="synthetic",
                    route="rest",
                    load_map_confirmed=True,
                    wait=False,
                    timeout_s=0.3,
                    poll_interval_s=0.05,
                    op_id="calc-1",
                    health=health,
                    host_key=HOST_KEY,
                )
            assert caught.value.detail.code is ErrorCode.TIMEOUT_NO_EFFECT
            assert caught.value.detail.op_id is None  # a calculation has no server op_id (B-783)
            assert caller.args_of("idea_run_calculation") == [{"wait": False}]  # sent exactly once
            assert caller.tools().count("idea_get_model_status") >= 2  # the poll really ran
            assert health.wedged(HOST_KEY) == "calc-1"  # undecided until a status read decides it

    anyio.run(body)


def test_calculation_timeout_keeps_no_effect(tmp_path: Path) -> None:
    """AC11: the server calculation timeout stays `TIMEOUT_NO_EFFECT` and wedges the host."""
    cfg, ctl = _rig(tmp_path)
    health = HostHealth()

    async def body() -> None:
        async with manager(cfg, tmp_path) as mgr:
            caller = CountingCaller(mgr)
            await _open(caller, tmp_path)
            set_faults(ctl, [{"fault": "calculation_timeout", "tool": "idea_run_calculation"}])
            with pytest.raises(ContractError) as caught:
                await run_calculation(
                    caller,
                    server=SERVER,
                    role="main",
                    mapper=_mapper(),
                    design_code="synthetic",
                    route="rest",
                    load_map_confirmed=True,
                    wait=True,
                    op_id="calc-1",
                    health=health,
                    host_key=HOST_KEY,
                )
            assert caught.value.detail.code is ErrorCode.TIMEOUT_NO_EFFECT
            assert caught.value.detail.op_id is None
            assert caller.args_of("idea_run_calculation") == [{"wait": True}]
            assert health.wedged(HOST_KEY) == "calc-1"

    anyio.run(body)


def _envelope(data: dict[str, Any]) -> types.CallToolResult:
    body = {"ok": True, "kind": "synthetic", "summary": {}, "data": data, "complete": True, "warnings": []}
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(body))],
        structured_content=body,
        is_error=False,
    )


def _status_data(analysis_current: bool) -> dict[str, Any]:
    return {
        "is_open": True,
        "original_path": "synthetic.ideaCon",
        "working_copy_path": "synthetic.ideaCon",
        "dirty": False,
        "analysis_current": analysis_current,
        "backend": "none",
        "version": None,
        "model_id": "synthetic-model",
        "model_revision": 0,
        "outside_change_detected": False,
    }


class StubCaller:
    """Scripted replies: status reads flip to current on the last one; everything else is fixed."""

    def __init__(self, current_from: int) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._status_reads = 0
        self._current_from = current_from

    async def call(self, server: str, role: str, tool: str, arguments: Any, effect: CallEffect) -> Any:
        del server, role, effect
        self.calls.append((tool, dict(arguments)))
        if tool == "idea_get_model_status":
            self._status_reads += 1
            return _envelope(_status_data(self._status_reads >= self._current_from))
        if tool == "idea_run_calculation":
            return _envelope(
                {
                    "status": "queued",
                    "completed": False,
                    "analysis_current": False,
                    "connections": [],
                    "pending_connections": [GUID],
                }
            )
        if tool == "idea_get_check_results":
            return _envelope(
                {
                    "items": [
                        {
                            "source": "host",
                            "check_id": "synthetic-pass",
                            "name": "Synthetic pass check",
                            "code": "synthetic",
                            "subject": {
                                "kind": "connection",
                                "id": GUID,
                                "name": "synthetic-connection",
                                "component": "Plate",
                                "case": "synthetic-load",
                            },
                            "demand": None,
                            "capacity": None,
                            "ratio": 0.5,
                            "ratio_limit": 1.0,
                            "status": "PASS",
                        }
                    ],
                    "connections": [
                        {
                            "identifier": GUID,
                            "name": "synthetic-connection",
                            "calculated": True,
                            "passed": True,
                            "bolts": [],
                            "plates": [],
                            "welds": [],
                            "kernel_messages": [],
                        }
                    ],
                    "kernel_messages": [],
                }
            )
        raise AssertionError(f"unexpected tool {tool}")

    def tools(self) -> list[str]:
        return [tool for tool, _ in self.calls]


def test_wait_false_polls_until_current() -> None:
    """AC11: `wait: false` is decided by polling `analysis_current`, with no `op_id` sent."""

    async def body() -> None:
        caller = StubCaller(current_from=3)
        result = await run_calculation(
            caller,
            server=SERVER,
            role="main",
            mapper=_mapper(),
            design_code="synthetic",
            route="rest",
            load_map_confirmed=True,
            wait=False,
            timeout_s=5.0,
            poll_interval_s=0.01,
        )
        assert [args for tool, args in caller.calls if tool == "idea_run_calculation"] == [{"wait": False}]
        assert caller.tools().count("idea_get_model_status") >= 3
        assert result.status.analysis_current is True
        assert [verdict.status for verdict in result.verdicts.verdicts] == [VerdictStatus.PASS]

    anyio.run(body)


def test_stale_stub_never_sends_check_results() -> None:
    """AC10: the stale guard fires on the status read alone; the results tool is never sent."""

    async def body() -> None:
        caller = StubCaller(current_from=99)
        with pytest.raises(ContractError) as caught:
            await get_check_results(
                caller,
                server=SERVER,
                role="main",
                mapper=_mapper(),
                design_code="synthetic",
                route="rest",
                load_map_confirmed=True,
            )
        assert caught.value.detail.precondition is Precondition.analysis_current
        assert caller.tools() == ["idea_get_model_status"]

    anyio.run(body)
