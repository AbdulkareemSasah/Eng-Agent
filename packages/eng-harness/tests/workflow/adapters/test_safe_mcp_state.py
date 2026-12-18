"""SAFE model-state reader over the fake (plan 0017 T5; spec 0017 AC9, AC10, section 4.4).

The reader runs the real engine path (the real `ServerManager` against the fake
server process) and maps every state list to its neutral kind. The adapter import
is at the top so a missing module fails the test. One test reads the default
footing model twice (equal fingerprints), a seeded variant (different
fingerprint, skipped rows left out with info issues), and broken variants
(unexpected replies, a closed model, a malformed load); a second test arms the
partial-page fault. Error assertions run inside the manager block: an error
raised through the manager exit arrives grouped by the task group.
"""

import json
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource

from eng_harness.adapters.safe_mcp._state import SafeStateReader
from eng_harness.servers import CallEffect, ServerManager

from . import _safe_mcp_case as case

_START = 1_700_000_000_000

HostCall = Callable[[str, dict[str, Any], CallEffect], Awaitable[Mapping[str, Any]]]


def _seeded_control(tmp_path: Path, name: str, model: dict[str, Any]) -> Path:
    """A control file whose fake serves `model` merged over the default footing model."""
    path = tmp_path / name
    path.write_text(json.dumps({"faults": [], "seed": {"model": model}}))
    return path


async def _read_on(
    tmp_path: Path,
    run: str,
    control: Path,
    clock: FixedClock,
    ids: SeededIdSource,
    *,
    open_model: bool = True,
    expect_error: bool = False,
) -> Any:
    """Open a model copy on the fake behind `control` and return the state read.

    With `expect_error`, assert the read raises inside the manager block and return
    the `ExceptionInfo`: an error raised through the manager exit arrives grouped
    by the task group, so the test must catch it before the exit.
    """
    config = case.make_safe_config(tmp_path, control)
    manager = ServerManager(config, tmp_path / run)
    async with manager:
        source = tmp_path / f"{run}.FDB"
        source.write_bytes(b"model-v1")
        if open_model:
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

        if not expect_error:
            return await SafeStateReader(call=call, ids=ids).read()
        with pytest.raises(ContractError) as refused:
            await SafeStateReader(call=call, ids=ids).read()
        return refused


def test_kinds_and_fingerprint(tmp_path: Path, control: Path) -> None:
    """AC9: the state read yields every section-4.4 kind and a fingerprint that is
    stable across reads, changes with the model, and refuses broken variants."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"state", clock)

    async def body() -> None:
        first = await _read_on(tmp_path, "run", control, clock, ids)
        assert set(first.payloads) == {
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
        assert len(first.fingerprint) == 64
        grids = first.payloads["model.grid_system/1"]
        assert [system.name for system in grids.systems] == ["G1"]
        assert len(grids.systems[0].lines) == 4
        points = first.payloads["harness.model_points/1"]
        assert [point.name for point in points.points] == ["P1", "P2", "P3", "P4"]
        assert (points.points[0].x_mm, points.points[0].y_mm, points.points[0].z_mm) == (0.0, 0.0, 0.0)
        frames = first.payloads["model.frame_placements/1"]
        assert [(frame.id, frame.kind) for frame in frames.frames] == [("F1", "other")]
        assert frames.frames[0].section == "GB300"
        areas = first.payloads["model.area_placements/1"]
        assert [(area.id, area.kind) for area in areas.areas] == [("A1", "slab")]
        assert areas.areas[0].section == "S250"
        sections = first.payloads["model.sections/1"]
        assert {row.name for row in sections.area_sections} == {"S250", "W250", "D200"}
        materials = first.payloads["model.materials/1"]
        assert [row.name for row in materials.materials] == ["A992", "ALU1"]
        loads = first.payloads["model.load_set/1"]
        assert [pattern.name for pattern in loads.patterns] == ["Dead", "Live"]
        assert [(combo.name, combo.type) for combo in loads.combinations] == [("COMB1", "envelope")]
        assert loads.combinations[0].items[0].case.case == "CASE1"
        joint_loads = first.payloads["harness.joint_loads/1"]
        assert [(load.joint, load.pattern) for load in joint_loads.loads] == [("P1", "Dead")]
        assert (joint_loads.loads[0].fx_kn, joint_loads.loads[0].fz_kn) == (10.0, -150.0)
        supports = first.payloads["harness.safe_soil_supports/1"]
        assert [prop.name for prop in supports.properties] == ["SOIL"]
        assert [(row.area, row.property) for row in supports.assignments] == [("A1", "SOIL")]
        assert first.status.file_name == "run.FDB"
        assert first.status.locked is False
        assert first.status.units == "kN_m_C"
        assert first.status.object_counts["joints"] == 4
        assert {(issue.code, issue.subject.id) for issue in first.issues} == {
            ("SECTION_TYPE_NOT_MAPPED", "X1"),
            ("MATERIAL_VALUE_OMITTED", "C30"),
            ("MATERIAL_VALUE_OMITTED", "S420"),
            ("SPRING_KIND_NOT_MAPPED", "LN1"),
            ("SPRING_KIND_NOT_MAPPED", "PT1"),
        }

        again = await _read_on(tmp_path, "run2", control, clock, ids)
        assert again.fingerprint == first.fingerprint  # the same state reads equal

        variant = await _read_on(
            tmp_path,
            "run3",
            _seeded_control(
                tmp_path,
                "control2.json",
                {
                    "joints": [
                        {"name": n, "label": n, "story": "Base", "x_mm": x, "y_mm": 0.0, "z_mm": 0.0}
                        for n, x in (("P1", 0.0), ("P2", 6000.0), ("P3", 6000.0), ("P4", 0.0), ("P5", 3000.0))
                    ],
                    "grids": [
                        {"name": "G1", "type": "Cartesian", "origin_x_mm": 0.0, "origin_y_mm": 0.0},
                        {"name": "GX", "type": "Radial", "origin_x_mm": 0.0, "origin_y_mm": 0.0},
                    ],
                    "patterns": [
                        {"name": "Dead", "pattern_type": "Dead", "self_weight_ratio": 0.0},
                        {"name": "Live", "pattern_type": "Live", "self_weight_ratio": 0.0},
                        {"name": "RL", "pattern_type": "ReduceLive", "self_weight_ratio": 0.0},
                        {"name": "CU", "pattern_type": "Custom", "self_weight_ratio": 0.0},
                        {"name": "RF", "pattern_type": "RoofLive", "self_weight_ratio": 0.0},
                    ],
                    "combos": [
                        {
                            "name": "COMB1",
                            "combo_type": 1,
                            "combo_type_name": "Envelope",
                            "components": [{"kind": "case", "name": "CASE1", "factor": 1.0}],
                        },
                        {
                            "name": "C0",
                            "combo_type": 0,
                            "combo_type_name": "LinearAdd",
                            "components": [{"kind": "case", "name": "CASE1", "factor": 2.0}],
                        },
                        {
                            "name": "C2",
                            "combo_type": 2,
                            "combo_type_name": "AbsoluteAdd",
                            "components": [{"kind": "combo", "name": "COMB1", "factor": 1.0}],
                        },
                        {
                            "name": "C3",
                            "combo_type": 3,
                            "combo_type_name": "SRSS",
                            "components": [{"kind": "case", "name": "CASE1", "factor": 1.0}],
                        },
                        {
                            "name": "C4",
                            "combo_type": 4,
                            "combo_type_name": "RangeAdd",
                            "components": [{"kind": "combo", "name": "COMB1", "factor": 1.0}],
                        },
                        {"name": "EMPTY", "combo_type": 1, "combo_type_name": "Envelope", "components": []},
                        {
                            "name": "FUTURE",
                            "combo_type": 9,
                            "combo_type_name": "Future",
                            "components": [{"kind": "case", "name": "CASE1", "factor": 1.0}],
                        },
                        {
                            "name": "WEIRD",
                            "combo_type": 1,
                            "combo_type_name": "Envelope",
                            "components": [{"kind": "element", "name": "E1", "factor": 1.0}],
                        },
                    ],
                },
            ),
            clock,
            ids,
        )
        assert [point.name for point in variant.payloads["harness.model_points/1"].points] == [
            "P1",
            "P2",
            "P3",
            "P4",
            "P5",
        ]
        assert [system.name for system in variant.payloads["model.grid_system/1"].systems] == ["G1"]
        assert [pattern.type for pattern in variant.payloads["model.load_set/1"].patterns] == [
            "dead",
            "live",
            "other",
            "other",
            "roof_live",
        ]
        assert [(combo.name, combo.type) for combo in variant.payloads["model.load_set/1"].combinations] == [
            ("COMB1", "envelope"),
            ("C0", "linear_add"),
            ("C2", "absolute_add"),
            ("C3", "srss"),
            ("C4", "range"),
        ]
        assert variant.fingerprint != first.fingerprint
        assert {(issue.code, issue.subject.id) for issue in variant.issues} >= {
            ("GRID_TYPE_NOT_MAPPED", "GX"),
            ("COMBINATION_EMPTY_OMITTED", "EMPTY"),
            ("COMBINATION_NOT_MAPPED", "FUTURE"),
            ("COMBINATION_NOT_MAPPED", "WEIRD"),
        }

        missing = await _read_on(
            tmp_path,
            "run4",
            _seeded_control(tmp_path, "control3.json", {"area_details": []}),
            clock,
            ids,
            expect_error=True,
        )
        assert missing.value.detail.code is ErrorCode.HOST_ERROR
        assert missing.value.detail.host_code == "UNEXPECTED_REPLY"
        assert missing.value.detail.host_method == "safe_get_area_details"

        closed = await _read_on(
            tmp_path,
            "run6",
            _seeded_control(tmp_path, "control5.json", {}),
            clock,
            ids,
            open_model=False,
            expect_error=True,
        )
        assert closed.value.detail.code is ErrorCode.PRECONDITION_FAILED
        assert closed.value.detail.precondition is not None
        assert closed.value.detail.precondition.value == "model_open"

        non_number = await _read_on(
            tmp_path,
            "run5",
            _seeded_control(
                tmp_path,
                "control4.json",
                {
                    "assigned": [
                        {
                            "object_type": "point",
                            "object_name": "P1",
                            "load_pattern": "Dead",
                            "load_type": "Force",
                            "direction": 10,
                            "direction_name": "Gravity",
                            "csys": "Global",
                            "fx_kN": 10.0,
                            "fy_kN": 20.0,
                            "fz_kN": None,
                            "mx_kNm": 1.0,
                            "my_kNm": 2.0,
                            "mz_kNm": 3.0,
                        }
                    ]
                },
            ),
            clock,
            ids,
            expect_error=True,
        )
        assert non_number.value.detail.code is ErrorCode.HOST_ERROR
        assert non_number.value.detail.host_code == "UNEXPECTED_REPLY"
        assert non_number.value.detail.host_method == "safe_get_assigned_loads"

    anyio.run(body)


def test_details_chunked_at_the_server_batch_cap(tmp_path: Path) -> None:
    """Lane 12 (review 5.3): the real server caps one detail batch at 500 names, so a state read of
    501 frames chunks the frame-details call 500 + 1 instead of failing live."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"state-chunk", clock)
    point = {"point": "P1", "x_mm": 0.0, "y_mm": 0.0, "z_mm": 0.0}
    point2 = {"point": "P2", "x_mm": 1000.0, "y_mm": 0.0, "z_mm": 0.0}
    names = [f"F{index}" for index in range(501)]
    seeded = _seeded_control(
        tmp_path,
        "chunk-control.json",
        {
            "frames": [{"name": name, "section": "S1", "story": "Base"} for name in names],
            "frame_details": [
                {"name": name, "point1": point, "point2": point2, "local_angle_deg": 0.0} for name in names
            ],
        },
    )

    async def body() -> None:
        read = await _read_on(tmp_path, "run-chunk", seeded, clock, ids)
        frames = read.payloads["model.frame_placements/1"]
        assert len(frames.frames) == 501

    anyio.run(body)


def test_partial_raises(tmp_path: Path, control: Path) -> None:
    """AC10: a page with `complete: false` is `LIMIT_EXCEEDED` with the received count."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"partial", clock)
    case.arm_fault(control, "partial_page", "safe_list_joints")

    async def body() -> None:
        refused = await _read_on(tmp_path, "run", control, clock, ids, expect_error=True)
        assert refused.value.detail.code is ErrorCode.LIMIT_EXCEEDED
        assert refused.value.detail.received == 4  # the joints page arrived but is incomplete

    anyio.run(body)
