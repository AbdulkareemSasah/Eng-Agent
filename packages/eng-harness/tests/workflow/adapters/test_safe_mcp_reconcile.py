"""SAFE write reconciliation over the fake (plan 0017 T7; spec 0017 AC18, sections 4.5, 4.7).

The reconciler runs the real engine path (the real `ServerManager` against the fake server process):
it first asks `safe_reconcile_operation` for the call's `op_id` and then applies the read-back rules
row by row. A reconcile on an `op_id` the server never journaled is `NOT_FOUND` and means the write
never happened (`not_applied`), never `INTERNAL`. The adapter imports are at the top so a missing
module fails the test. Error assertions run inside the manager block: an error raised through the
manager exit arrives grouped by the task group.
"""

import json
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource
from mcp import types

from eng_harness._kinds import JointLoad, JointLoads
from eng_harness.adapters.safe_mcp._checks import index_assigned, read_assigned_loads
from eng_harness.adapters.safe_mcp._edits import SafeEditWriter
from eng_harness.adapters.safe_mcp._reconcile import SafeReconciler, reconcile_answer
from eng_harness.servers import CallEffect, ServerManager

from . import _safe_mcp_case as case

_START = 1_700_000_000_000
_TOL = 1e-6  # the basis `checks.readback_relative_tolerance_ratio` stand-in of these tests

HostCall = Callable[[str, dict[str, Any], CallEffect], Awaitable[Mapping[str, Any]]]


def _row(
    joint: str,
    pattern: str,
    fx: float = 0.0,
    fy: float = 0.0,
    fz: float = 0.0,
    mx: float = 0.0,
    my: float = 0.0,
    mz: float = 0.0,
    *,
    punch_x_mm: float | None = None,
    punch_y_mm: float | None = None,
) -> JointLoad:
    """One written load row; the six components default to the clearing row."""
    return JointLoad(
        joint=joint,
        pattern=pattern,
        fx_kn=fx,
        fy_kn=fy,
        fz_kn=fz,
        mx_knm=mx,
        my_knm=my,
        mz_knm=mz,
        punch_x_mm=punch_x_mm,
        punch_y_mm=punch_y_mm,
    )


async def _open(tmp_path: Path, run: str, ids: SeededIdSource, manager: ServerManager) -> HostCall:
    """Write a `.FDB` copy, open it on the fake, and return the role-call helper."""
    source = tmp_path / f"{run}.FDB"
    source.write_bytes(b"model-v1")
    await manager.call(
        "safe",
        "main",
        "safe_open_model",
        {"op_id": ids.new_ulid(), "path": str(source)},
        CallEffect.WRITE,
    )

    async def call(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
        result = await manager.call("safe", "main", tool, arguments, effect)
        return result.model_dump(by_alias=True, mode="json")

    return call


def _last_op_id(control: Path, tool: str) -> str:
    """The `op_id` of the last call of `tool` the fake answered."""
    op_id = next(entry for entry in reversed(case.safe_calls(control)) if entry["tool"] == tool)["op_id"]
    assert isinstance(op_id, str)
    return op_id


def _error_result(code: str, **fields: Any) -> dict[str, Any]:
    """A dumped host error reply with the server's nested `error.code` shape (the trap of B-706)."""
    body = {"ok": False, "error": {"code": code, "message": "refused", **fields}}
    text = json.dumps(body)
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=text)],
        structured_content=body,
        is_error=True,
    ).model_dump(by_alias=True, mode="json")


def _ok_result(data: dict[str, Any], *, summary: dict[str, Any] | None = None) -> dict[str, Any]:
    """A dumped host success reply carrying `data` (with the live `com` adapter flag)."""
    body = {
        "ok": True,
        "kind": "safe.operation_reconciliation/1",
        "summary": {} if summary is None else summary,
        "data": data,
        "complete": True,
        "warnings": [],
        "provenance": {
            "tool": "safe-mcp/safe_reconcile_operation",
            "adapter": "com",
            "host": {"program": "SAFE", "version": "22.0.0", "pid": 4242},
        },
    }
    text = json.dumps(body)
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=text)],
        structured_content=body,
        is_error=False,
    ).model_dump(by_alias=True, mode="json")


def test_reconcile_outcomes(tmp_path: Path, control: Path) -> None:
    """AC18: the server answer is first evidence, then the read-back rules decide row by row."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"reconcile-outcomes", clock)
    payload = JointLoads(
        loads=[
            _row("P1", "Dead", 10.0, 20.0, -150.0, 1.0, 2.0, 3.0),
            _row("P2", "Live", 0.0, 5.0, -50.0, 0.0, 0.0, 0.0),
        ]
    )

    async def body() -> None:
        config = case.make_safe_config(tmp_path, control)
        manager = ServerManager(config, tmp_path / "run")
        async with manager:
            call = await _open(tmp_path, "run", ids, manager)
            before = _last_op_id(control, "safe_open_model")
            assert before  # the ledger op_id went through on the write
            await SafeEditWriter(call=call, ids=ids).import_joint_loads(payload)
            op_id = _last_op_id(control, "safe_assign_joint_loads")
            reconciler = SafeReconciler(call=call, ids=ids)

            # An applied answer is evidence: no row is read back again.
            sent = len(case.safe_calls(control))
            applied = await reconciler.reconcile(op_id, expected=payload, before={}, tolerance_ratio=_TOL)
            assert applied.outcome == "applied"
            assert applied.missing == ()
            assert applied.evidence
            answered = case.safe_calls(control)[sent:]
            assert [entry["tool"] for entry in answered] == ["safe_reconcile_operation"]

            # An op_id the server never journaled is NOT_FOUND: the write never happened.
            unknown = await reconciler.reconcile(
                "op-never-journaled", expected=payload, before={}, tolerance_ratio=_TOL
            )
            assert unknown.outcome == "not_applied"
            assert unknown.missing == (("P1", "Dead"), ("P2", "Live"))
            assert any("NOT_FOUND" in line for line in unknown.evidence)

            # A timeout before the apply journals nothing: the reply is returned, never raised.
            early = ids.new_ulid()
            case.arm_fault(control, "timeout_before_apply", "safe_assign_joint_loads")
            refused = await manager.call(
                "safe",
                "main",
                "safe_assign_joint_loads",
                {
                    "op_id": early,
                    "items": [
                        {
                            "joint": "P3",
                            "pattern": "Dead",
                            "fx_kN": 1.0,
                            "fy_kN": 0.0,
                            "fz_kN": -5.0,
                            "mx_kNm": 0.0,
                            "my_kNm": 0.0,
                            "mz_kNm": 0.0,
                            "mode": "replace",
                        }
                    ],
                },
                CallEffect.WRITE,
            )
            assert refused.is_error
            assert case.safe_body(refused)["error"]["code"] == "TIMEOUT_NO_EFFECT"
            early_outcome = await reconciler.reconcile(
                early,
                expected=JointLoads(loads=[_row("P3", "Dead", 1.0, 0.0, -5.0)]),
                before={},
                tolerance_ratio=_TOL,
            )
            assert early_outcome.outcome == "not_applied"
            assert early_outcome.missing == (("P3", "Dead"),)

            # An undetermined answer reconciles row by row: the rows read back, so applied.
            late_payload = JointLoads(loads=[_row("P4", "Dead", 2.0, 0.0, -8.0)])
            case.arm_fault(control, "timeout_after_apply", "safe_assign_joint_loads")
            with pytest.raises(ContractError) as timed_out:
                await SafeEditWriter(call=call, ids=ids).import_joint_loads(late_payload)
            assert timed_out.value.detail.code is ErrorCode.TIMEOUT_UNKNOWN_OUTCOME
            late = _last_op_id(control, "safe_assign_joint_loads")
            late_outcome = await reconciler.reconcile(late, expected=late_payload, before={}, tolerance_ratio=_TOL)
            assert late_outcome.outcome == "applied"
            assert late_outcome.missing == ()

            # Without a tolerance the rows cannot be compared: unknown, never a repeat.
            late_unknown = await reconciler.reconcile(late, expected=late_payload, before={}, tolerance_ratio=None)
            assert late_unknown.outcome == "unknown"

        # A partial answer reconciles row by row: the cleared row is missing, so partial.
        partial_path = tmp_path / "partial-control.json"
        partial_path.write_text(json.dumps({"faults": [], "seed": {}}))
        partial_manager = ServerManager(case.make_safe_config(tmp_path, partial_path), tmp_path / "run-partial")
        async with partial_manager:
            partial_call = await _open(tmp_path, "run-partial", ids, partial_manager)
            await SafeEditWriter(call=partial_call, ids=ids).import_joint_loads(payload)
            partial_op = _last_op_id(partial_path, "safe_assign_joint_loads")
            await SafeEditWriter(call=partial_call, ids=ids).import_joint_loads(JointLoads(loads=[_row("P2", "Live")]))
            case.arm_fault(partial_path, "reconcile_partial", "safe_reconcile_operation")
            partial = await SafeReconciler(call=partial_call, ids=ids).reconcile(
                partial_op, expected=payload, before={}, tolerance_ratio=_TOL
            )
            assert partial.outcome == "partial"
            assert partial.missing == (("P2", "Live"),)

            # Every row missing is not_applied; no row to check is unknown.
            case.arm_fault(partial_path, "reconcile_partial", "safe_reconcile_operation")
            gone = await SafeReconciler(call=partial_call, ids=ids).reconcile(
                partial_op,
                expected=JointLoads(loads=[_row("P2", "Live", 0.0, 5.0, -50.0)]),
                before={},
                tolerance_ratio=_TOL,
            )
            assert gone.outcome == "not_applied"
            assert gone.missing == (("P2", "Live"),)
            case.arm_fault(partial_path, "reconcile_partial", "safe_reconcile_operation")
            empty = await SafeReconciler(call=partial_call, ids=ids).reconcile(
                partial_op, expected=JointLoads(loads=[]), before={}, tolerance_ratio=_TOL
            )
            assert empty.outcome == "unknown"

        # A failure envelope carries the code nested under error.code (the trap of B-706).
        async def failing(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
            del tool, arguments, effect
            return _error_result("CONFLICT", op_id="op-x")

        with pytest.raises(ContractError) as conflict:
            await SafeReconciler(call=failing, ids=ids).reconcile(
                "op-x", expected=payload, before={}, tolerance_ratio=_TOL
            )
        assert conflict.value.detail.code is ErrorCode.CONFLICT

        # Status shortcuts need no re-read; the evidence is carried.
        scripted_bodies = [
            _ok_result({"op_id": "op-a", "status": "applied", "evidence": ["host says applied"]}),
            _ok_result({"op_id": "op-n", "status": "not_applied", "evidence": ["host says missing"]}),
        ]
        seen_tools: list[str] = []

        async def scripted(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
            del arguments, effect
            seen_tools.append(tool)
            return scripted_bodies.pop(0)

        shortcuts = SafeReconciler(call=scripted, ids=ids)
        done = await shortcuts.reconcile("op-a", expected=payload, before={}, tolerance_ratio=_TOL)
        assert done.outcome == "applied"
        assert done.missing == ()
        assert done.evidence == ("host says applied", "op_id 'op-a' applied on the host")
        assert seen_tools == ["safe_reconcile_operation"]
        lost = await shortcuts.reconcile("op-n", expected=payload, before={}, tolerance_ratio=_TOL)
        assert lost.outcome == "not_applied"
        assert lost.missing == (("P1", "Dead"), ("P2", "Live"))
        assert seen_tools == ["safe_reconcile_operation"] * 2

        # Paging joins every page; a truncated page without rows is unexpected, never an outcome.
        first = {"object_name": "P1", "load_pattern": "Dead"}
        second = {"object_name": "P2", "load_pattern": "Live"}
        two_bodies = [
            _ok_result({"items": [first]}, summary={"truncated": True}),
            _ok_result({"items": [second]}, summary={"truncated": False}),
        ]

        async def two_pages(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
            del tool, arguments, effect
            return two_bodies.pop(0)

        assert await read_assigned_loads(two_pages, ids) == [first, second]
        cut_bodies = [
            _ok_result({"items": [first]}, summary={"truncated": True}),
            _ok_result({"items": []}, summary={"truncated": True}),
        ]

        async def cut_page(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
            del tool, arguments, effect
            return cut_bodies.pop(0)

        with pytest.raises(ContractError) as truncated:
            await read_assigned_loads(cut_page, ids)
        assert truncated.value.detail.host_code == "UNEXPECTED_REPLY"

        # Assigned rows outside the documented shape index to nothing.
        for bad_rows in (
            "not-a-list",
            [None],
            [{"object_name": "P1"}],
            [{"object_name": 1, "load_pattern": "Dead"}],
        ):
            with pytest.raises(ContractError) as bad_index:
                index_assigned(bad_rows)
            assert bad_index.value.detail.host_code == "UNEXPECTED_REPLY"
            assert bad_index.value.detail.host_method == "safe_get_assigned_loads"

    anyio.run(body)


@pytest.mark.parametrize(
    "data",
    [
        {"op_id": "op-1", "status": "bogus", "evidence": []},  # status outside the documented answers
        {"op_id": "op-1", "evidence": []},  # no status at all
        {"op_id": "op-1", "status": "applied", "evidence": "not-a-list"},  # evidence not a list
        {"op_id": "op-1", "status": "applied", "evidence": [123]},  # evidence not strings
        "not-an-object",  # data not an object
    ],
)
def test_reconcile_answer_shape_refused(data: Any) -> None:
    """AC18: a reconcile answer outside the documented shape is `UNEXPECTED_REPLY`."""
    with pytest.raises(ContractError) as refused:
        reconcile_answer({"ok": True, "data": data})
    assert refused.value.detail.code is ErrorCode.HOST_ERROR
    assert refused.value.detail.host_code == "UNEXPECTED_REPLY"
    assert refused.value.detail.host_method == "safe_reconcile_operation"
