"""SAFE joint-load import over the fake (plan 0017 T6; spec 0017 AC14, AC15, section 4.5).

The writer runs the real engine path (the real `ServerManager` against the fake
server process) and imports `harness.joint_loads/1` payloads through
`safe_assign_joint_loads`: rows go out in `(joint, pattern)` order in batches of at
most 500 with one adapter `op_id` per call, values converted from `kN` and `kN.m`,
punch dimensions carried, every row validated before the first send, and all-zero
rows clearing with `ZERO_LOAD_CLEARED`. The adapter import is at the top so a
missing module fails the test. Error assertions run inside the manager block: an
error raised through the manager exit arrives grouped by the task group.
"""

import json
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource

from eng_harness._kinds import JointLoad, JointLoads
from eng_harness.adapters.safe_mcp._edits import SafeEditWriter
from eng_harness.adapters.safe_mcp._errors import success_body
from eng_harness.servers import CallEffect, ServerManager

from . import _safe_mcp_case as case

_START = 1_700_000_000_000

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
    """One import row; the six components default to the all-zero clearing row."""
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


async def _assigned(call: HostCall) -> list[dict[str, Any]]:
    """The point-load rows the fake holds, in storage order."""
    raw = await call("safe_get_assigned_loads", {"object_type": "point", "offset": 0, "limit": 5000}, CallEffect.READ)
    return list(success_body(raw, tool="safe_get_assigned_loads")["data"]["items"])


async def _table_dims(call: HostCall) -> dict[tuple[str, str], tuple[float | None, float | None]]:
    """The punch dimensions from the joint-loads table (lane 12: assigned rows carry none)."""
    raw = await call(
        "safe_read_table",
        {
            "table_key": "Joint Loads Assignments - Force",
            "fields": ["UniqueName", "LoadPattern", "XDim", "YDim"],
            "offset": 0,
            "limit": 5000,
        },
        CallEffect.READ,
    )
    rows = success_body(raw, tool="safe_read_table")["data"]["rows"]

    def dim(cell: str) -> float | None:
        return None if cell == "" else float(cell) * 1000.0  # the table's XDim/YDim unit is metres

    return {(row["UniqueName"], row["LoadPattern"]): (dim(row["XDim"]), dim(row["YDim"])) for row in rows}


def _assign_calls(control: Path) -> list[dict[str, Any]]:
    """The `safe_assign_joint_loads` calls the fake has answered, in order."""
    return [entry for entry in case.safe_calls(control) if entry["tool"] == "safe_assign_joint_loads"]


def _seeded_joints(tmp_path: Path, name: str, count: int) -> Path:
    """A control file whose fake serves `count` joints named `B000` and up."""
    path = tmp_path / name
    joints = [{"name": f"B{i:03d}", "x_mm": float(i), "y_mm": 0.0, "z_mm": 0.0} for i in range(count)]
    path.write_text(json.dumps({"faults": [], "seed": {"model": {"joints": joints}}}))
    return path


def test_assign_joint_loads_mapping(tmp_path: Path, control: Path) -> None:
    """AC14: rows go out in `(joint, pattern)` order in batches of 500, converted, dims carried."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"loads-mapping", clock)
    payload = JointLoads(
        loads=[
            _row("P3", "Live", 1.0, 2.0, -3.0, 0.5, 0.5, 0.5),
            _row("P1", "Dead", 10.0, 20.0, -150.0, 1.0, 2.0, 3.0, punch_x_mm=400.0, punch_y_mm=600.0),
            _row("P1", "Live", 0.0, 5.0, -50.0, 0.0, 0.0, 0.0),
            _row("P2", "Dead", 7.0, 0.0, -70.0, 0.0, 1.0, 0.0, punch_x_mm=350.0),
        ]
    )

    async def body() -> None:
        config = case.make_safe_config(tmp_path, control)
        manager = ServerManager(config, tmp_path / "run")
        async with manager:
            call = await _open(tmp_path, "run", ids, manager)
            result = await SafeEditWriter(call=call, ids=ids).import_joint_loads(payload)
            assert result.written == 4
            assert result.warnings == []
            rows = await _assigned(call)
            assert [(row["object_name"], row["load_pattern"]) for row in rows] == [
                ("P1", "Dead"),
                ("P1", "Live"),
                ("P2", "Dead"),
                ("P3", "Live"),
            ]
            by_key = {(row["object_name"], row["load_pattern"]): row for row in rows}
            first = by_key[("P1", "Dead")]
            assert (first["fx_kN"], first["fy_kN"], first["fz_kN"]) == (10.0, 20.0, -150.0)
            assert (first["mx_kNm"], first["my_kNm"], first["mz_kNm"]) == (1.0, 2.0, 3.0)
            # Lane 12: assigned rows carry no dimensions (as on the real server); the table does.
            assert "x_dim_mm" not in first
            assert "y_dim_mm" not in first
            dims = await _table_dims(call)
            assert dims[("P1", "Dead")] == (400.0, 600.0)
            assert dims[("P2", "Dead")] == (350.0, None)
            assert by_key[("P1", "Live")]["fy_kN"] == 5.0
            assert by_key[("P3", "Live")]["fz_kN"] == -3.0
            calls = _assign_calls(control)
            assert len(calls) == 1
            assert calls[0]["op_id"]

        big = _seeded_joints(tmp_path, "big-control.json", 501)
        big_config = case.make_safe_config(tmp_path, big)
        big_manager = ServerManager(big_config, tmp_path / "run-big")
        async with big_manager:
            big_call = await _open(tmp_path, "run-big", ids, big_manager)
            many = JointLoads(loads=[_row(f"B{i:03d}", "Dead", 1.0, 0.0, -1.0 * i, 0.0, 0.0, 0.0) for i in range(501)])
            big_result = await SafeEditWriter(call=big_call, ids=ids).import_joint_loads(many)
            assert big_result.written == 501
            assert big_result.warnings == []
            sent = _assign_calls(big)
            assert len(sent) == 2  # batches of at most 500
            assert sent[0]["op_id"] != sent[1]["op_id"]  # one adapter op_id per call

    anyio.run(body)


def test_zero_row_clears(tmp_path: Path, control: Path) -> None:
    """AC15: an all-zero row clears that joint-pattern load, announced with `ZERO_LOAD_CLEARED`."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"loads-zero", clock)
    payload = JointLoads(loads=[_row("P1", "Dead"), _row("P2", "Live")])

    async def body() -> None:
        config = case.make_safe_config(tmp_path, control)
        manager = ServerManager(config, tmp_path / "run")
        async with manager:
            call = await _open(tmp_path, "run", ids, manager)
            result = await SafeEditWriter(call=call, ids=ids).import_joint_loads(payload)
            assert result.written == 2
            assert [warning.code for warning in result.warnings] == ["ZERO_LOAD_CLEARED"] * 2
            assert "P1" in result.warnings[0].message
            assert "P2" in result.warnings[1].message
            assert await _assigned(call) == []  # the seeded P1/Dead load is cleared

    anyio.run(body)


def test_missing_joint_no_partial_write(tmp_path: Path, control: Path) -> None:
    """AC15: a missing joint or pattern is `NOT_FOUND` naming the row, before the first send."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"loads-missing", clock)

    async def body() -> None:
        config = case.make_safe_config(tmp_path, control)
        manager = ServerManager(config, tmp_path / "run")
        async with manager:
            call = await _open(tmp_path, "run", ids, manager)
            writer = SafeEditWriter(call=call, ids=ids)
            with pytest.raises(ContractError) as missing_joint:
                await writer.import_joint_loads(JointLoads(loads=[_row("P1", "Dead", 1.0), _row("P9", "Dead", 2.0)]))
            assert missing_joint.value.detail.code is ErrorCode.NOT_FOUND
            assert missing_joint.value.detail.field == "loads[1]"
            with pytest.raises(ContractError) as missing_pattern:
                await writer.import_joint_loads(JointLoads(loads=[_row("P1", "NOPE", 1.0)]))
            assert missing_pattern.value.detail.code is ErrorCode.NOT_FOUND
            assert missing_pattern.value.detail.field == "loads[0]"
            with pytest.raises(ContractError) as joint_first:
                await writer.import_joint_loads(JointLoads(loads=[_row("P9", "NOPE", 1.0)]))
            assert joint_first.value.detail.code is ErrorCode.NOT_FOUND
            assert "P9" in joint_first.value.detail.message
            with pytest.raises(ContractError) as duplicated:
                await writer.import_joint_loads(JointLoads(loads=[_row("P1", "Dead", 1.0), _row("P1", "Dead", 2.0)]))
            assert duplicated.value.detail.code is ErrorCode.INVALID_ARGUMENT
            assert duplicated.value.detail.field == "loads[1]"
            assert _assign_calls(control) == []  # validation runs before the first send

    anyio.run(body)
