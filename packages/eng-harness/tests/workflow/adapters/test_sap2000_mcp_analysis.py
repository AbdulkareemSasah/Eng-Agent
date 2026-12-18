"""SAP2000 run cases and analysis on the fake (plan 0018 T6; spec 0018 AC17).

Run cases are set with `sap_set_run_cases` first, the analysis runs on the `long` class after the
engine's save, the status reports the host lock state, and a locked write is refused. The adapter
import is inside the helpers so a missing module fails the tests.
"""

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource

from eng_harness.servers import CallEffect, ServerManager
from eng_harness.servers._guard import ProcessGuard
from eng_harness.servers._hostlock import HostLocks
from eng_harness.servers._procinfo import ProcessIdentity

from . import _sap2000_mcp_case as case

_START = 1_700_000_000_000


def _analysis(
    tmp_path: Path, control: Path, clock: FixedClock, key: bytes
) -> tuple[Any, SeededIdSource, ServerManager]:
    """The analysis runner with its server on the single `main` role (the import fails first)."""
    from eng_harness.adapters.sap2000_mcp import _analysis as analysis

    manager = ServerManager(case.make_sap2000_config(tmp_path, control), tmp_path / "run")
    ids = SeededIdSource(key, clock)

    async def call(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
        result = await manager.call("sap2000", "main", tool, arguments, effect)
        return result.model_dump(by_alias=True, mode="json")

    return analysis.SapMcpAnalysis(call=call, ids=ids), ids, manager


async def _opened(
    manager: ServerManager, tmp_path: Path, control: Path, clock: FixedClock, ids: SeededIdSource
) -> tuple[Any, dict[str, Any]]:
    """A working copy opened on the launched instance and saved, with the save record."""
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
    saved = await session.save()
    return working, saved


def _envelope(data: dict[str, Any]) -> dict[str, Any]:
    """A success envelope in the server shape around `data`."""
    return {
        "ok": True,
        "kind": "sap.analysis_status/1",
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


def test_run_cases_then_long_analysis(tmp_path: Path, control: Path) -> None:
    """AC17: run cases are set first, the analysis runs long after the save, the status reports
    locked, a locked write is refused, and every write carries its op_id."""
    clock = FixedClock(_START)

    async def body() -> None:
        runner, ids, manager = _analysis(tmp_path, control, clock, b"run-cases")
        async with manager:
            working, saved = await _opened(manager, tmp_path, control, clock, ids)
            assert saved["saved_to"] == str(working.path)
            flags = await runner.set_run_cases([{"case": "Dead", "run": True}, {"case": "Live", "run": False}])
            assert [(flag.case, flag.run) for flag in flags.flags] == [
                ("Dead", True),
                ("Live", False),
            ]
            writes = [
                call for call in case.sap_calls(control) if call["tool"] in ("sap_set_run_cases", "sap_run_analysis")
            ]
            assert [call["tool"] for call in writes] == ["sap_set_run_cases"]
            assert writes[0]["op_id"]
            with pytest.raises(ContractError) as unknown:
                await runner.set_run_cases([{"case": "Nope", "run": True}])
            assert unknown.value.detail.code is ErrorCode.NOT_FOUND
            finished = await runner.run(["Dead"])
            assert finished.status == "finished"
            assert finished.wait is True
            assert finished.all_finished is True
            assert finished.locked is True
            assert finished.saved_to == str(working.path)
            assert [(item.case, item.status_code, item.status_name) for item in finished.items] == [
                ("Dead", 4, "Finished"),
                ("Live", 4, "Finished"),
            ]
            started = await runner.run(wait=False)
            assert started.status == "started"
            assert started.wait is False
            current = await runner.status()
            assert current.locked is True
            assert current.all_finished is True
            assert current.saved_to == str(working.path)
            assert [(item.case, item.status_code) for item in current.items] == [
                ("Dead", 4),
                ("Live", 4),
            ]
            from eng_harness.adapters.sap2000_mcp import sap2000_mcp_allowlist

            allow = sap2000_mcp_allowlist()
            assert allow.descriptor("sap_run_analysis").timeout_class == "long"
            assert allow.descriptor("sap_set_run_cases").timeout_class == "call"
            writes = [
                call for call in case.sap_calls(control) if call["tool"] in ("sap_set_run_cases", "sap_run_analysis")
            ]
            assert len(writes) >= 3
            assert len({call["op_id"] for call in writes}) == len(writes)
            assert all(call["op_id"] for call in writes)
            from eng_harness.adapters.sap2000_mcp._errors import SapErrorMapper, parse_sap_error_reply

            refused = await manager.call(
                "sap2000",
                "main",
                "sap_add_frames",
                {
                    "op_id": ids.new_ulid(),
                    "items": [
                        {
                            "by": "points",
                            "point1": {"name": "J1"},
                            "point2": {"name": "J2"},
                            "section": "FSEC-R",
                        }
                    ],
                },
                CallEffect.WRITE,
            )
            assert refused.is_error
            reply = parse_sap_error_reply(refused.model_dump(by_alias=True, mode="json"))
            assert reply is not None
            detail = SapErrorMapper(ids).map(reply, effect=CallEffect.WRITE, tool="sap_add_frames", op_id="x")
            assert detail.code is ErrorCode.HOST_LOCKED

    anyio.run(body)


def test_analysis_limit_and_bad_reply(tmp_path: Path, control: Path) -> None:
    """AC17: an oversized run-case batch is `LIMIT_EXCEEDED`."""
    clock = FixedClock(_START)

    async def body() -> None:
        runner, _, manager = _analysis(tmp_path, control, clock, b"analysis-limit")
        async with manager:
            with pytest.raises(ContractError) as limited:
                await runner.set_run_cases([{"case": f"C{i}", "run": True} for i in range(501)])
            assert limited.value.detail.code is ErrorCode.LIMIT_EXCEEDED

    anyio.run(body)


def test_analysis_bad_reply() -> None:
    """AC17: a status reply without its fields is `HOST_ERROR` (`UNEXPECTED_REPLY`)."""
    from eng_harness.adapters.sap2000_mcp import _analysis as analysis

    async def stubbed() -> None:
        async def missing(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
            assert tool == "sap_get_analysis_status"
            assert effect is CallEffect.READ
            assert arguments == {}
            return _result(_envelope({"all_finished": True}))

        reader = analysis.SapMcpAnalysis(call=missing, ids=SeededIdSource(b"analysis-bad", FixedClock(_START)))
        with pytest.raises(ContractError) as bad:
            await reader.status()
        assert bad.value.detail.code is ErrorCode.HOST_ERROR
        assert bad.value.detail.host_code == "UNEXPECTED_REPLY"

    anyio.run(stubbed)
