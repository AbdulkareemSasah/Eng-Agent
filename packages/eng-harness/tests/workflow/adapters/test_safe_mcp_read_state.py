"""Composed read `safe_read_model_state` through `SafeToolPort` (plan 0017 T13; spec 0017 AC9, AC10, §4.4).

The composed read serves the T5 state reader through `ctx.tool` for the footing cross-check
(plan 0010 T11): the nine §4.4 kinds and the host status, each stored as its own result with the
references in the answer summary. The port runs against the fake as a real process with the
session-style config; the partial-page fault answers `LIMIT_EXCEEDED` through the port. The adapter
imports are inside the tests so a missing module fails the test.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import anyio
from eng_contract.envelope import FailureEnvelope, HostInfo, SuccessEnvelope
from eng_contract.errors import ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.store import ResultStore

from eng_harness.adapters._args import HostTarget
from eng_harness.adapters._descriptors import ToolDescriptor
from eng_harness.adapters._toolport import Binding
from eng_harness.ports import ServerCheck
from eng_harness.servers import CallEffect, ServerManager

from . import _safe_mcp_case as case

PARTS = {  # summary key: stored kind of `safe_read_model_state` (spec 0017 §4.4)
    "grids": "model.grid_system/1",
    "points": "harness.model_points/1",
    "areas": "model.area_placements/1",
    "frames": "model.frame_placements/1",
    "sections": "model.sections/1",
    "materials": "model.materials/1",
    "loads": "model.load_set/1",
    "joint_loads": "harness.joint_loads/1",
    "soil_supports": "harness.safe_soil_supports/1",
}
STATUS_KIND = "harness.csi_model_status/1"  # the carried status kind (spec 0017 §4.4)
STATUS = {  # the status of the default footing model opened as `run.FDB`
    "file_name": "run.FDB",
    "locked": False,
    "object_counts": {
        "area_sections": 4,
        "areas": 1,
        "assigned": 1,
        "cases": 1,
        "combos": 1,
        "frames": 1,
        "grids": 1,
        "joints": 4,
        "materials": 4,
        "patterns": 2,
        "springs": 3,
        "stories": 0,
    },
    "program_version": "22.0.0",
    "units": "kN_m_C",
}
TOOLS = {  # the state reads the composed read sends (spec 0017 §4.4)
    "safe_get_model_status",
    "safe_list_stories",
    "safe_list_grids",
    "safe_list_joints",
    "safe_list_frames",
    "safe_get_frame_details",
    "safe_list_areas",
    "safe_get_area_details",
    "safe_list_area_sections",
    "safe_list_materials",
    "safe_list_spring_properties",
    "safe_list_load_patterns",
    "safe_list_load_cases",
    "safe_list_load_combinations",
    "safe_get_assigned_loads",
}
_PID = 4242  # the fake's bound instance (no target is ever sent, spec 0017 §4.2)
_HOST = HostInfo(program="SAFE", version="22.0.0", model_id="mdl_01ARZ3NDEKTSV4RRFFQ69G5FAV", model_revision=0)
CHECK = ServerCheck(
    server="safe-mcp", build="test-build", min_build="", fingerprint="d" * 64,
    expected_fingerprint="d" * 64, ok=True, reason=None,
)  # fmt: skip


class _Binder:
    """The bound instance of the only model; safe-mcp binds its instance at startup (no target)."""

    async def binding(self, host_key: str, model: str | None, descriptor: ToolDescriptor) -> Binding:
        return Binding(target=HostTarget(product="SAFE", pid=_PID), host=_HOST, owned=True)

    def revision(self, model_id: str) -> int | None:
        return None


class _Recorder:
    """The session side: the manager, noting the role, tool and arguments of each call."""

    def __init__(self, manager: ServerManager) -> None:
        self.manager = manager
        self.sent: list[tuple[str, str, dict[str, Any]]] = []

    async def call(self, server: str, role: str, tool: str, arguments: Any, effect: CallEffect) -> Any:
        self.sent.append((role, tool, dict(arguments)))
        return await self.manager.call(server, role, tool, arguments, effect)


def _port(
    recorder: _Recorder,
    config: Any,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> Any:
    """The `SafeToolPort` with the composed read (imported late so a missing module fails the test)."""
    from eng_harness.adapters._ledger import WriteLedger
    from eng_harness.adapters.safe_mcp._tools import SafeToolPort

    return SafeToolPort(
        binder=_Binder(),
        config=config,
        server="safe",
        caller=recorder,
        store=store,
        ledger=WriteLedger(run_dir),
        clock=clock,
        ids=ids,
        check=CHECK,
    )


def _run(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
    body: Callable[[Any, _Recorder], Awaitable[None]],
) -> None:
    """Run `body` with the port over the fake; the model is open before the first tool step."""

    async def scenario() -> None:
        from eng_harness.servers._platform import platform_inspector, platform_launcher

        config = case.make_safe_config(tmp_path, control)
        launcher = platform_launcher(platform_inspector())
        async with ServerManager(config, tmp_path / "run", launcher=launcher) as manager:
            source = tmp_path / "run.FDB"
            source.write_bytes(b"model-v1")
            await manager.call(
                "safe",
                "main",
                "safe_open_model",
                {"op_id": ids.new_ulid(), "path": str(source)},
                CallEffect.WRITE,
            )
            recorder = _Recorder(manager)
            await body(_port(recorder, config, store, run_dir, clock, ids), recorder)

    anyio.run(scenario)


def test_model_state_parts_and_kinds(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """AC9: the composed read stores the nine §4.4 kinds and the status, each as its own result."""
    from eng_harness.adapters.safe_mcp._read_state_tool import READ_TOOLS

    assert set(READ_TOOLS) == {"safe_read_model_state"}

    async def body(port: Any, recorder: _Recorder) -> None:
        info = await port.describe("safe_read_model_state")
        assert (info.effect, info.action, info.model_param) == ("read", "plain", "model")
        assert port.supports_reconcile("safe_read_model_state") is False
        answer = await port.call("safe_read_model_state", {"model": "m"}, op_id="op-rs-1", model="m")
        assert isinstance(answer, SuccessEnvelope), answer
        assert answer.kind == STATUS_KIND
        assert answer.provenance.tool == "safe-mcp/safe_read_model_state"
        assert set(answer.summary) == set(PARTS)
        for key, kind in PARTS.items():
            ref = answer.summary[key]
            assert isinstance(ref, str)
            assert store.get(ref).kind == kind, key
        assert store.get(answer.result_id).complete
        grids: Any = store.payload(str(answer.summary["grids"]))
        assert [system["name"] for system in grids["systems"]] == ["G1"]
        assert len(grids["systems"][0]["lines"]) == 4
        points: Any = store.payload(str(answer.summary["points"]))
        assert [point["name"] for point in points["points"]] == ["P1", "P2", "P3", "P4"]
        assert (points["points"][0]["x_mm"], points["points"][0]["y_mm"], points["points"][0]["z_mm"]) == (
            0.0,
            0.0,
            0.0,
        )
        frames_payload: Any = store.payload(str(answer.summary["frames"]))
        frames: Any = {row["id"]: row for row in frames_payload["frames"]}
        assert [(name, frames[name]["kind"]) for name in sorted(frames)] == [("F1", "other")]
        assert frames["F1"]["section"] == "GB300"
        areas_payload: Any = store.payload(str(answer.summary["areas"]))
        areas: Any = {row["id"]: row for row in areas_payload["areas"]}
        assert [(name, areas[name]["kind"]) for name in sorted(areas)] == [("A1", "slab")]
        assert areas["A1"]["section"] == "S250"
        sections: Any = store.payload(str(answer.summary["sections"]))
        assert {row["name"] for row in sections["area_sections"]} == {"S250", "W250", "D200"}
        materials: Any = store.payload(str(answer.summary["materials"]))
        assert [row["name"] for row in materials["materials"]] == ["A992", "ALU1"]
        loads: Any = store.payload(str(answer.summary["loads"]))
        assert [pattern["name"] for pattern in loads["patterns"]] == ["Dead", "Live"]
        assert [(combo["name"], combo["type"]) for combo in loads["combinations"]] == [("COMB1", "envelope")]
        assert loads["combinations"][0]["items"][0]["case"]["case"] == "CASE1"
        joint_loads: Any = store.payload(str(answer.summary["joint_loads"]))
        assert [(row["joint"], row["pattern"]) for row in joint_loads["loads"]] == [("P1", "Dead")]
        assert (joint_loads["loads"][0]["FX_kN"], joint_loads["loads"][0]["FZ_kN"]) == (10.0, -150.0)
        supports: Any = store.payload(str(answer.summary["soil_supports"]))
        assert [prop["name"] for prop in supports["properties"]] == ["SOIL"]
        assert [(row["area"], row["property"]) for row in supports["assignments"]] == [("A1", "SOIL")]
        assert answer.data == STATUS
        assert answer.data == store.payload(answer.result_id)
        assert {tool for _, tool, _ in recorder.sent} == TOOLS
        for _, _, arguments in recorder.sent:
            assert "target" not in arguments  # the server binds its instance at startup (spec 0017 §4.3)
            assert "model" not in arguments

    _run(tmp_path, control, store, run_dir, clock, ids, body)


def test_partial_raises(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """AC10: a page with `complete: false` answers `LIMIT_EXCEEDED` with the received count."""
    from eng_harness.adapters.safe_mcp._read_state_tool import READ_TOOLS

    assert set(READ_TOOLS) == {"safe_read_model_state"}

    case.arm_fault(control, "partial_page", "safe_list_joints")

    async def body(port: Any, recorder: _Recorder) -> None:
        del recorder
        answer = await port.call("safe_read_model_state", {"model": "m"}, op_id="op-rs-2", model="m")
        assert isinstance(answer, FailureEnvelope), answer
        assert answer.error.code is ErrorCode.LIMIT_EXCEEDED
        assert answer.error.received == 4  # the joints page arrived but is incomplete

    _run(tmp_path, control, store, run_dir, clock, ids, body)
