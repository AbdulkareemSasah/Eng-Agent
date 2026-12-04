"""SAP2000 model-state reader on the fake (plan 0018 T4; spec 0018 AC9 to AC11, AC21).

The reader runs against the synthetic sap2000-mcp fake through the standard launcher
(spec 0018 section 4.11, route A). The adapter import is inside the helpers so a missing
module fails the tests. Seeds replace whole lists of the fake's in-memory model.
"""

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.kinds.model import (
    AreaPlacements,
    FramePlacements,
    LoadSet,
    Materials,
    OtherShape,
    Sections,
)

from eng_harness._kinds import ModelPoints
from eng_harness.servers import CallEffect, ServerManager

from . import _sap2000_mcp_case as case

_START = 1_700_000_000_000


def _reader(manager: ServerManager, clock: FixedClock, key: bytes) -> tuple[Any, SeededIdSource]:
    """The state reader over `manager` on the single `main` role (the import fails first)."""
    from eng_harness.adapters.sap2000_mcp import _state as state

    ids = SeededIdSource(key, clock)

    async def call(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
        result = await manager.call("sap2000", "main", tool, arguments, effect)
        return result.model_dump(by_alias=True, mode="json")

    return state.SapMcpStateReader(call=call, ids=ids), ids


def _envelope(data: dict[str, Any], *, kind: str = "sap.joints/1") -> dict[str, Any]:
    """A success envelope in the server shape (kinds/envelope.py) around `data`."""
    return {
        "ok": True,
        "kind": kind,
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


def _result(body: dict[str, Any], *, blocks: int = 1, error: bool = False) -> Mapping[str, Any]:
    """An MCP result mapping carrying `body` as `blocks` JSON text blocks."""
    return {"content": [{"type": "text", "text": json.dumps(body)} for _ in range(blocks)], "isError": error}


_STATUS = {
    "model_id": "mdl_x",
    "model_path": None,
    "model_revision": 0,
    "model_open": True,
    "model_saved": False,
    "locked": False,
    "analysis_current": False,
    "dirty": False,
    "units_verified": True,
    "current_units": "kN_mm_C",
}

_JOINTS = [
    {"name": "J1", "label": "J1", "x_mm": 0.0, "y_mm": 0.0, "z_mm": 0.0, "csys": "Global", "restraint": [True] * 6},
    {"name": "J2", "label": "J2", "x_mm": 6000.0, "y_mm": 0.0, "z_mm": 0.0, "csys": "Global", "restraint": [True] * 6},
    {"name": "J3", "label": "J3", "x_mm": 0.0, "y_mm": 0.0, "z_mm": 3500.0, "csys": "Global", "restraint": [False] * 6},
    {
        "name": "J4",
        "label": "J4",
        "x_mm": 6000.0,
        "y_mm": 0.0,
        "z_mm": 3500.0,
        "csys": "Global",
        "restraint": [False] * 6,
    },
]

_FRAMES = [
    {
        "name": "F1",
        "label": "F1",
        "point1": "J1",
        "point2": "J3",
        "section": "FSEC-R",
        "auto_select": False,
        "local_axes_angle_deg": 0.0,
        "local_axes_advanced": False,
    },
    {
        "name": "F2",
        "label": "F2",
        "point1": "J3",
        "point2": "J4",
        "section": "FSEC-R",
        "auto_select": False,
        "local_axes_angle_deg": 0.0,
        "local_axes_advanced": False,
    },
]

_BROKEN_JOINTS = [
    *_JOINTS,
    {
        "name": "JX",
        "label": "JX",
        "x_mm": 999.0,
        "y_mm": 999.0,
        "z_mm": 999.0,
        "csys": "Global",
        "restraint": [False] * 6,
    },
]

_BROKEN_FRAMES = [
    *_FRAMES,
    {
        "name": "FX",
        "label": "FX",
        "point1": "J1",
        "point2": "J2",
        "section": "NOPE",
        "auto_select": False,
        "local_axes_angle_deg": 0.0,
        "local_axes_advanced": False,
    },
]


def test_kinds_and_fingerprint(tmp_path: Path, control: Path) -> None:
    """AC9: the seven kinds validate on the seed model; the fingerprint repeats and moves on edits."""
    from eng_harness.adapters.sap2000_mcp import _state as state

    clock = FixedClock(_START)

    async def body() -> None:
        config = case.make_sap2000_config(tmp_path, control)
        manager = ServerManager(config, tmp_path / "run")
        reader, ids = _reader(manager, clock, b"kinds")
        async with manager:
            first = await reader.read()
            assert set(first.payloads) == {
                "model.frame_placements/1",
                "model.area_placements/1",
                "harness.model_points/1",
                "model.sections/1",
                "model.materials/1",
                "model.load_set/1",
                "harness.model_check/1",
            }
            frames = first.payloads["model.frame_placements/1"]
            assert isinstance(frames, FramePlacements)
            assert [(frame.id, frame.kind, frame.story) for frame in frames.frames] == [
                ("F1", "other", None),
                ("F2", "other", None),
            ]
            first_frame = frames.frames[0]
            assert first_frame.section == "FSEC-R"
            assert (first_frame.i_joint, first_frame.j_joint) == ("J1", "J3")
            assert (first_frame.i.x_mm, first_frame.i.y_mm, first_frame.i.z_mm) == (0.0, 0.0, 0.0)
            assert (first_frame.j.x_mm, first_frame.j.y_mm, first_frame.j.z_mm) == (0.0, 0.0, 3500.0)
            assert first_frame.rotation_deg == 0.0
            areas = first.payloads["model.area_placements/1"]
            assert isinstance(areas, AreaPlacements)
            assert [(area.id, area.kind, area.section) for area in areas.areas] == [("A1", "other", "SLAB-200")]
            assert len(areas.areas[0].points) == 4
            assert areas.areas[0].joints == ["J1", "J2", "J4", "J3"]
            points = first.payloads["harness.model_points/1"]
            assert isinstance(points, ModelPoints)
            assert [(point.name, point.x_mm, point.y_mm, point.z_mm) for point in points.points] == [
                ("J1", 0.0, 0.0, 0.0),
                ("J2", 6000.0, 0.0, 0.0),
                ("J3", 0.0, 0.0, 3500.0),
                ("J4", 6000.0, 0.0, 3500.0),
            ]
            sections = first.payloads["model.sections/1"]
            assert isinstance(sections, Sections)
            assert [(part.name, part.material) for part in sections.frame_sections] == [("FSEC-R", "C30")]
            assert sections.frame_sections[0].shape.type == "other"
            shape = sections.frame_sections[0].shape
            assert isinstance(shape, OtherShape)
            assert shape.host_shape == "rectangle"
            assert sections.area_sections == []
            materials = first.payloads["model.materials/1"]
            assert isinstance(materials, Materials)
            assert materials.materials == []
            loads = first.payloads["model.load_set/1"]
            assert isinstance(loads, LoadSet)
            assert [(pattern.name, pattern.type, pattern.self_weight_ratio) for pattern in loads.patterns] == [
                ("Dead", "dead", 1.0),
                ("Live", "live", 0.0),
            ]
            assert [(combo.name, combo.type) for combo in loads.combinations] == [("ULS", "linear_add")]
            assert [
                (item.case.case, item.case.case_type, item.scale_ratio) for item in loads.combinations[0].items
            ] == [
                ("Dead", "load_case", 1.2),
                ("Live", "load_case", 1.6),
            ]
            assert loads.frame_loads == []
            assert loads.area_loads == []
            check = first.payloads["harness.model_check/1"]
            assert isinstance(check, state.ModelCheck)
            assert check.model_id == "mdl_fake0001"
            assert check.issues == []
            assert first.status.model_id == "mdl_fake0001"
            assert first.status.model_revision == 0
            assert first.status.dirty is False
            assert first.status.locked is False
            assert first.status.analysis_current is False
            assert first.status.units_verified is True
            assert first.status.units == "kN_mm_C"
            assert first.status.file_name == ""
            assert len(first.fingerprint) == 64

            second = await reader.read()
            assert second.fingerprint == first.fingerprint

            added = await manager.call(
                "sap2000",
                "main",
                "sap_add_frames",
                {
                    "op_id": ids.new_ulid(),
                    "items": [
                        {"by": "points", "point1": {"name": "J1"}, "point2": {"name": "J2"}, "section": "FSEC-R"}
                    ],
                },
                CallEffect.WRITE,
            )
            assert not added.is_error
            assert (await reader.read()).fingerprint != first.fingerprint

            restrained = await manager.call(
                "sap2000",
                "main",
                "sap_assign_restraints",
                {"op_id": ids.new_ulid(), "items": [{"joint": {"name": "J3"}, "preset": "pinned"}]},
                CallEffect.WRITE,
            )
            assert not restrained.is_error
            assert (await reader.read()).fingerprint != first.fingerprint

            defined = await manager.call(
                "sap2000",
                "main",
                "sap_define_materials",
                {"op_id": ids.new_ulid(), "items": [{"name": "M2", "material_type": "steel"}]},
                CallEffect.WRITE,
            )
            assert not defined.is_error
            assert (await reader.read()).fingerprint != first.fingerprint
            assert len(state.fingerprint({}, {})) == 64

    anyio.run(body)


def test_declared_absences(tmp_path: Path, control: Path) -> None:
    """AC10: stories and grids stay absent; materials and area kinds stay out with info issues."""
    from eng_harness.adapters.sap2000_mcp import _state as state

    clock = FixedClock(_START)

    async def body() -> None:
        config = case.make_sap2000_config(tmp_path, control)
        manager = ServerManager(config, tmp_path / "run")
        reader, _ = _reader(manager, clock, b"absent")
        async with manager:
            read = await reader.read()
            assert "model.stories/1" not in read.payloads
            assert not any("grid" in kind for kind in read.payloads)
            codes = {issue.code: issue for issue in read.issues}
            assert codes["LEVELS_NOT_AVAILABLE"].subject.kind == "model"
            assert codes["GRID_NOT_AVAILABLE"].subject.kind == "model"
            assert codes["MATERIAL_VALUE_OMITTED"].subject.id == "C30"
            assert codes["SECTION_TYPE_NOT_MAPPED"].subject.id == "SLAB-200"
            materials = read.payloads["model.materials/1"]
            assert isinstance(materials, Materials)
            assert materials.materials == []
            sections = read.payloads["model.sections/1"]
            assert isinstance(sections, Sections)
            assert sections.area_sections == []
            assert len(state.fingerprint({"a": [1]}, {"a": 1})) == 64

    anyio.run(body)


def test_paging_and_limit(tmp_path: Path, control: Path) -> None:
    """AC11: a full page is followed past the end; a LIMIT_EXCEEDED keeps the received count."""
    from eng_harness.adapters.sap2000_mcp import _state as state

    clock = FixedClock(_START)
    joints = [
        {
            "name": f"J{i:04d}",
            "label": f"J{i:04d}",
            "x_mm": float(i),
            "y_mm": 0.0,
            "z_mm": 0.0,
            "csys": "Global",
            "restraint": [False] * 6,
        }
        for i in range(state._PAGE_LIMIT)
    ]
    control.write_text(json.dumps({"faults": [], "seed": {"joints": joints, "frames": [], "areas": []}}))

    async def body() -> None:
        config = case.make_sap2000_config(tmp_path, control)
        manager = ServerManager(config, tmp_path / "run")
        reader, _ = _reader(manager, clock, b"paging")
        async with manager:
            read = await reader.read()
            points = read.payloads["harness.model_points/1"]
            assert isinstance(points, ModelPoints)
            assert len(points.points) == state._PAGE_LIMIT
            joint_calls = [call for call in case.sap_calls(control) if call["tool"] == "sap_list_joints"]
            assert len(joint_calls) == 2  # the full first page is followed past the end

    anyio.run(body)

    async def limited() -> None:
        received = state._PAGE_LIMIT

        async def stub(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
            if tool == "sap_get_model_status":
                return _result(_envelope(_STATUS, kind="sap.model_status/1"))
            assert tool == "sap_list_joints"
            if arguments["offset"] == 0:
                page = [
                    {
                        "name": f"S{i}",
                        "label": f"S{i}",
                        "x_mm": 0.0,
                        "y_mm": 0.0,
                        "z_mm": 0.0,
                        "csys": "Global",
                        "restraint": [False] * 6,
                    }
                    for i in range(received)
                ]
                return _result(_envelope({"items": page}, kind="sap.joints/1"))
            return _result(
                {
                    "ok": False,
                    "error": {
                        "code": "LIMIT_EXCEEDED",
                        "message": "limit 6000 exceeds maximum 5000.",
                        "retryable": False,
                    },
                },
                error=True,
            )

        reader = state.SapMcpStateReader(call=stub, ids=SeededIdSource(b"limited", FixedClock(_START)))
        with pytest.raises(ContractError) as caught:
            await reader.read()
        assert caught.value.detail.code is ErrorCode.LIMIT_EXCEEDED
        assert caught.value.detail.received == received

    anyio.run(limited)


def test_check_model_findings(tmp_path: Path, control: Path) -> None:
    """AC21: the deterministic findings become harness.model_check/1, never a verdict."""
    from eng_harness.adapters.sap2000_mcp import _state as state

    control.write_text(json.dumps({"faults": [], "seed": {"joints": _BROKEN_JOINTS, "frames": _BROKEN_FRAMES}}))
    clock = FixedClock(_START)

    async def body() -> None:
        config = case.make_sap2000_config(tmp_path, control)
        manager = ServerManager(config, tmp_path / "run")
        reader, _ = _reader(manager, clock, b"check")
        async with manager:
            read = await reader.read()
            check = read.payloads["harness.model_check/1"]
            assert isinstance(check, state.ModelCheck)
            assert check.model_id == "mdl_fake0001"
            by_code = {issue.code: issue for issue in check.issues}
            missing = by_code["FRAME_WITHOUT_SECTION"]
            assert missing.severity == "error"
            assert (missing.subject.kind, missing.subject.id) == ("frame", "FX")
            loose = by_code["JOINT_UNCONNECTED"]
            assert loose.severity == "warning"
            assert (loose.subject.kind, loose.subject.id) == ("joint", "JX")
            assert len(check.issues) == 2

    anyio.run(body)


def test_assigned_loads_and_directions(tmp_path: Path, control: Path) -> None:
    """AC9: typed frame and area loads map with directions; the rest stays out with an issue."""
    seed: dict[str, Any] = {
        "load_patterns": [
            {"name": "Dead", "pattern_type": "dead", "self_weight_multiplier_ratio": 1.0},
            {"name": "Live", "pattern_type": "live", "self_weight_multiplier_ratio": 0.0},
            {"name": "Move", "pattern_type": "move", "self_weight_multiplier_ratio": 0.0},
            {"name": "SuperDead", "pattern_type": "superdead", "self_weight_multiplier_ratio": 0.0},
            {"name": "Rooflive", "pattern_type": "rooflive", "self_weight_multiplier_ratio": 0.0},
            {"name": "Snow", "pattern_type": "snow", "self_weight_multiplier_ratio": 0.0},
            {"name": "Wind", "pattern_type": "wind", "self_weight_multiplier_ratio": 0.0},
            {"name": "Quake", "pattern_type": "quake", "self_weight_multiplier_ratio": 0.0},
        ],
        "load_combinations": [
            {
                "name": "ULS",
                "combo_type": "LinearAdd",
                "components": [
                    {"kind": "case", "name": "Dead", "scale_factor": 1.2},
                    {"kind": "case", "name": "Live", "scale_factor": 1.6},
                ],
            },
            {
                "name": "ENV",
                "combo_type": "Envelope",
                "components": [
                    {"kind": "case", "name": "Dead", "scale_factor": 1.0},
                    {"kind": "combo", "name": "ULS", "scale_factor": 0.5},
                ],
            },
            {
                "name": "ABS",
                "combo_type": "AbsAdd",
                "components": [{"kind": "case", "name": "Dead", "scale_factor": 1.0}],
            },
            {
                "name": "SRS",
                "combo_type": "SRSS",
                "components": [{"kind": "case", "name": "Live", "scale_factor": 1.0}],
            },
            {
                "name": "RNG",
                "combo_type": "RangeAdd",
                "components": [{"kind": "case", "name": "Live", "scale_factor": 1.0}],
            },
        ],
        "assigned_loads": [
            {
                "object_type": "joint",
                "object_name": "J3",
                "load_pattern": "Dead",
                "load_kind": "force",
                "csys": "Global",
                "values": {"f1": 0.0, "f2": 0.0, "f3": -25.0, "m1": 0.0, "m2": 0.0, "m3": 0.0},
            },
            {
                "object_type": "joint",
                "object_name": "J3",
                "load_pattern": "Dead",
                "load_kind": "temperature",
                "csys": "Global",
                "values": {"value": 10.0},
            },
            {
                "object_type": "frame",
                "object_name": "F1",
                "load_pattern": "Dead",
                "load_kind": "distributed",
                "csys": "Global",
                "values": {
                    "dir": 10,
                    "val1": 5.0,
                    "val2": 5.0,
                    "rd1": 0.0,
                    "rd2": 1.0,
                    "dist1": 0.0,
                    "dist2": 0.0,
                    "relative": 1,
                },
            },
            {
                "object_type": "frame",
                "object_name": "F1",
                "load_pattern": "Live",
                "load_kind": "distributed",
                "csys": "Global",
                "values": {
                    "dir": 10,
                    "val1": 5.0,
                    "val2": 3.0,
                    "rd1": 0.0,
                    "rd2": 1.0,
                    "dist1": 0.0,
                    "dist2": 0.0,
                    "relative": 1,
                },
            },
            {
                "object_type": "frame",
                "object_name": "F1",
                "load_pattern": "Dead",
                "load_kind": "point",
                "csys": "Global",
                "values": {"dir": 10, "value": 5.0, "dist": 100.0},
            },
            {
                "object_type": "frame",
                "object_name": "F1",
                "load_pattern": "Dead",
                "load_kind": "temperature",
                "csys": "Global",
                "values": {"value": 10.0},
            },
            {
                "object_type": "area",
                "object_name": "A1",
                "load_pattern": "Dead",
                "load_kind": "uniform",
                "csys": "Global",
                "values": {"dir": 4, "value": 2.5},
            },
            {
                "object_type": "area",
                "object_name": "A1",
                "load_pattern": "Live",
                "load_kind": "uniform",
                "csys": "Global",
                "values": {"dir": 11, "value": 1.5},
            },
            {
                "object_type": "area",
                "object_name": "A1",
                "load_pattern": "Dead",
                "load_kind": "temperature",
                "csys": "Global",
                "values": {"value": 10.0},
            },
        ],
    }
    for code in (4, 5, 6, 1, 2, 3):
        seed["assigned_loads"].append(
            {
                "object_type": "frame",
                "object_name": "F2",
                "load_pattern": "Live",
                "load_kind": "distributed",
                "csys": "Global",
                "values": {
                    "dir": code,
                    "val1": 1.0,
                    "val2": 1.0,
                    "rd1": 0.0,
                    "rd2": 1.0,
                    "dist1": 0.0,
                    "dist2": 0.0,
                    "relative": 1,
                },
            }
        )
    control.write_text(json.dumps({"faults": [], "seed": seed}))
    clock = FixedClock(_START)

    async def body() -> None:
        config = case.make_sap2000_config(tmp_path, control)
        manager = ServerManager(config, tmp_path / "run")
        reader, _ = _reader(manager, clock, b"loads")
        async with manager:
            read = await reader.read()
            loads = read.payloads["model.load_set/1"]
            assert isinstance(loads, LoadSet)
            assert [(pattern.name, pattern.type) for pattern in loads.patterns] == [
                ("Dead", "dead"),
                ("Live", "live"),
                ("Move", "other"),
                ("SuperDead", "superimposed_dead"),
                ("Rooflive", "roof_live"),
                ("Snow", "snow"),
                ("Wind", "wind"),
                ("Quake", "seismic"),
            ]
            assert [(combo.name, combo.type) for combo in loads.combinations] == [
                ("ULS", "linear_add"),
                ("ENV", "envelope"),
                ("ABS", "absolute_add"),
                ("SRS", "srss"),
                ("RNG", "range"),
            ]
            assert [(item.case.case, item.case.case_type) for item in loads.combinations[1].items] == [
                ("Dead", "load_case"),
                ("ULS", "load_combination"),
            ]
            assert [(load.frame, load.pattern, load.direction, load.w_kN_m) for load in loads.frame_loads] == [
                ("F1", "Dead", "gravity", 5.0),
                ("F2", "Live", "global_x", 1.0),
                ("F2", "Live", "global_y", 1.0),
                ("F2", "Live", "global_z", 1.0),
                ("F2", "Live", "local_1", 1.0),
                ("F2", "Live", "local_2", 1.0),
                ("F2", "Live", "local_3", 1.0),
            ]
            assert [(load.area, load.pattern, load.direction, load.q_kPa) for load in loads.area_loads] == [
                ("A1", "Dead", "global_x", 2.5),
                ("A1", "Live", "gravity", 1.5),
            ]
            assert [
                (issue.code, issue.subject.id) for issue in read.issues if issue.code == "FRAME_LOAD_NOT_UNIFORM"
            ] == [("FRAME_LOAD_NOT_UNIFORM", "F1")]

    anyio.run(body)


def test_unusable_replies_raise() -> None:
    """Every reply value the neutral kinds cannot carry raises HOST_ERROR (UNEXPECTED_REPLY)."""
    from eng_harness.adapters.sap2000_mcp import _state as state

    frame = {"name": "F1", "label": "F1", "point1": "J1", "point2": "J3", "section": "FSEC-R"}
    with pytest.raises(ContractError) as missing:
        state._frame_placements([frame], [])
    assert missing.value.detail.code is ErrorCode.HOST_ERROR
    area = {"name": "A1", "points": ["J1", "J2", "J4", "J3"], "section": "SLAB-200"}
    with pytest.raises(ContractError):
        state._area_placements([area], [])
    with pytest.raises(ContractError):
        state._points([{"name": "J1", "x_mm": True, "y_mm": 0.0, "z_mm": 0.0}])
    with pytest.raises(ContractError):
        state._sap_status(
            {
                "model_id": "m",
                "model_revision": "3",
                "model_path": None,
                "dirty": False,
                "locked": False,
                "analysis_current": False,
                "units_verified": True,
                "current_units": "kN_mm_C",
            }
        )
    with pytest.raises(ContractError):
        state._sap_status({})
    patterns = [{"name": "Dead", "pattern_type_name": "Dead", "self_weight_multiplier": 1.0}]
    combos = [
        {"name": "W", "combo_type_name": "Weird", "components": [{"kind": "case", "name": "Dead", "scale_factor": 1.0}]}
    ]
    with pytest.raises(ContractError):
        state._load_set(patterns, combos, {})
    bad_combo = [
        {
            "name": "W",
            "combo_type_name": "LinearAdd",
            "components": [{"kind": "bogus", "name": "Dead", "scale_factor": 1.0}],
        }
    ]
    with pytest.raises(ContractError):
        state._load_set(patterns, bad_combo, {})
    no_scale = [{"name": "W", "combo_type_name": "LinearAdd", "components": [{"kind": "case", "name": "Dead"}]}]
    with pytest.raises(ContractError):
        state._load_set(patterns, no_scale, {})
    with pytest.raises(ContractError):
        state._load_set(
            patterns,
            [],
            {
                "frame": [
                    {
                        "object_type": "frame",
                        "object_name": "F1",
                        "load_pattern": "Dead",
                        "load_kind": "bogus",
                        "csys": "Global",
                        "values": {},
                    }
                ]
            },
        )
    with pytest.raises(ContractError):
        state._load_set(
            patterns,
            [],
            {
                "frame": [
                    {
                        "object_type": "frame",
                        "object_name": "F1",
                        "load_pattern": "Dead",
                        "load_kind": "distributed",
                        "csys": "Global",
                        "values": {
                            "dir": 99,
                            "val1": 1.0,
                            "val2": 1.0,
                            "rd1": 0.0,
                            "rd2": 1.0,
                            "dist1": 0.0,
                            "dist2": 0.0,
                            "relative": 1,
                        },
                    }
                ]
            },
        )
    with pytest.raises(ContractError):
        state._model_check(
            {
                "model_id": "m",
                "issues": [{"severity": "bogus", "code": "C", "subject": {"subject": "x"}, "message": "m"}],
            }
        )
    with pytest.raises(ContractError):
        state._model_check(
            {
                "model_id": "m",
                "issues": [{"severity": "bogus", "code": "C", "subject": {"kind": "model", "id": "m"}, "message": "m"}],
            }
        )
    with pytest.raises(ContractError):
        state._model_check(
            {
                "model_id": "m",
                "issues": [{"severity": "error", "code": "C", "subject": {"kind": "bogus", "id": "m"}, "message": "m"}],
            }
        )


def test_unusable_envelopes_raise() -> None:
    """A reply without one success envelope, a refused `ok`, or no data section raises HOST_ERROR."""
    from eng_harness.adapters.sap2000_mcp import _state as state

    def stub_for(raw: Mapping[str, Any]) -> Any:
        async def stub(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
            assert tool == "sap_get_model_status"
            return raw

        return stub

    async def body() -> None:
        bodies = [
            _result(_envelope(_STATUS, kind="sap.model_status/1"), blocks=2),
            _result({**_envelope(_STATUS, kind="sap.model_status/1"), "ok": False}),
            _result(
                {key: value for key, value in _envelope(_STATUS, kind="sap.model_status/1").items() if key != "data"}
            ),
        ]
        for raw in bodies:
            reader = state.SapMcpStateReader(call=stub_for(raw), ids=SeededIdSource(b"envelope", FixedClock(_START)))
            with pytest.raises(ContractError) as caught:
                await reader.read()
            assert caught.value.detail.code is ErrorCode.HOST_ERROR

    anyio.run(body)
