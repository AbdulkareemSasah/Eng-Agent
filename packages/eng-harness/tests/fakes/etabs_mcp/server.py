"""Synthetic etabs-mcp server: a test double, never packaged (spec 0016 section 4.9, lead decision D-5).

Run as a script over stdio. The tool list is generated from ``schemas.json`` (the documented input
schemas of the allowlisted ``etabs_*`` tools at the pinned commit). Replies follow the etabs-mcp
envelope shape: a success envelope (``ok``, ``kind``, ``summary``, ``data``, ``complete``,
``warnings``, ``provenance`` with ``host`` carrying pid, path, ``model_id`` and ``model_revision``)
as both ``structuredContent`` and one JSON text block, and ``isError`` with the failure envelope on
failure. The in-memory model holds stories, grids, joints, frames, areas, sections typed as the
fake's own defaults, materials with the typed fields, load patterns, cases and combinations, assigned
loads, restraints, units, ``locked``, ``model_id``, ``model_revision`` and the file path. Values are
stored in canonical kN/m/C host units (the documented ``kN_m_C`` token) and converted to the
boundary units of each reply with the documented factors. Faults come from the JSON control file
named by the environment variable ``ETABS_MCP_FAKE_CONTROL``::

    {"faults": [{"fault": "timeout_before_apply", "tool": "etabs_run_analysis"}], "seed": {...}}

A fault fires once and is removed from the file. Faults: ``timeout_before_apply``,
``timeout_after_apply``, ``crash_during_call``, ``units_left_changed`` (with optional ``units``),
``conflict_on_save`` (the next save reports the externally changed file). The ``attached`` flag
marks the instance as attached (never launched by this server), so an open with a model already open
is refused with ``host_owned``. The fake never touches the host program and imports no ``etabs-mcp``
code: every reply shape above is written fresh from the documented replies. Documented deviations
from the live server: ``etabs_open_model`` requires the file to exist but never reads it; the fake
reports its own fixed version ``0.1.0`` for the pinned commit; a ``wait: false`` analysis or design
returns ``completed: false`` without running in the background (a later ``wait: true`` call runs it);
physical-range bounds from the input schemas are not re-checked (the documented semantic rules are).
"""

import asyncio
import json
import math
import os
import sys
from pathlib import Path
from typing import Any

from mcp import types
from mcp.server import Server, ServerRequestContext
from mcp.server.stdio import stdio_server

SCHEMAS = json.loads((Path(__file__).resolve().parent / "schemas.json").read_text())
TOOLS: dict[str, dict[str, Any]] = {t["name"]: t["input_schema"] for t in SCHEMAS["tools"]}
CONTROL = os.environ.get("ETABS_MCP_FAKE_CONTROL")
PID = 4242  # the bound instance; the fake serves one instance with no target (spec 0016 section 4.3)
PROGRAM = "ETABS"
VERSION = "22.0.0"  # the fake host version reported in provenance and status
SERVER_VERSION = "0.1.0"  # the server version at the pinned commit (spec 0016 section 4.2)
DEFAULT_UNITS = "kN_m_C"
DEFAULT_LIMIT = 200  # every list tool defaults to 200 rows
MAX_LIMIT = 5000  # every list tool refuses a larger limit with LIMIT_EXCEEDED
MAX_WRITE_BATCH = 500  # every item-based write refuses a larger batch with LIMIT_EXCEEDED
STARTED_AT = "2026-01-01T00:00:00.000Z"  # the fake reports a fixed envelope timestamp
TOOLSETS = (
    "core",
    "read",
    "results",
    "file",
    "define",
    "edit",
    "loads",
    "analysis",
    "tables",
    "host_design",
)  # the v1 toolsets of the allowlist (spec 0016 section 4.2 rule 3)
# The real server lists only `verified` tools unless `--include-unverified` is passed, and the core toolset is
# always listed (registry.py `listed_tools`); no allowlisted tool is verified at the pin, so without the flag
# the fake lists these four, exactly as the real server does at the pinned commit.
CORE_TOOLS = frozenset(
    {"etabs_check_model", "etabs_get_model_status", "etabs_get_server_info", "etabs_reconcile_operation"}
)
INCLUDE_UNVERIFIED = "--include-unverified" in sys.argv

# Documented output kinds per allowlisted tool (the `kind` of each success envelope).
KINDS: dict[str, str] = {
    "etabs_open_model": "etabs.file_change/1",
    "etabs_save_model": "etabs.file_save/1",
    "etabs_save_model_as": "etabs.file_save/1",
    "etabs_get_server_info": "etabs.server_info/1",
    "etabs_check_model": "etabs.model_check/1",
    "etabs_get_model_status": "etabs.model_status/1",
    "etabs_list_stories": "etabs.stories/1",
    "etabs_list_grids": "etabs.grids/1",
    "etabs_list_frames": "etabs.frames/1",
    "etabs_get_frame_details": "etabs.frame_details/1",
    "etabs_list_frame_sections": "etabs.frame_sections/1",
    "etabs_list_area_sections": "etabs.area_sections/1",
    "etabs_list_materials": "etabs.materials/1",
    "etabs_list_areas": "etabs.areas/1",
    "etabs_get_area_details": "etabs.area_details/1",
    "etabs_list_load_patterns": "etabs.load_patterns/1",
    "etabs_list_load_cases": "etabs.load_cases/1",
    "etabs_list_load_combinations": "etabs.load_combinations/1",
    "etabs_get_assigned_loads": "etabs.assigned_loads/1",
    "etabs_list_joints": "etabs.joints/1",
    "etabs_get_joint_reactions": "etabs.joint_reactions/1",
    "etabs_get_frame_forces": "etabs.frame_forces/1",
    "etabs_get_story_drifts": "etabs.story_drifts/1",
    "etabs_get_base_reactions": "etabs.base_reactions/1",
    "etabs_get_joint_displacements": "etabs.joint_displacements/1",
    "etabs_get_modal_results": "etabs.modal_results/1",
    "etabs_get_frame_joint_forces": "etabs.frame_joint_forces/1",
    "etabs_get_area_forces": "etabs.area_forces/1",
    "etabs_get_link_forces": "etabs.link_forces/1",
    "etabs_get_pier_forces": "etabs.pier_forces/1",
    "etabs_get_spandrel_forces": "etabs.spandrel_forces/1",
    "etabs_get_story_forces": "etabs.story_forces/1",
    "etabs_get_analysis_status": "etabs.analysis_status/1",
    "etabs_list_tables": "etabs.tables/1",
    "etabs_get_table_fields": "etabs.table_fields/1",
    "etabs_read_table": "etabs.table_data/1",
    "etabs_run_analysis": "etabs.analysis_run/1",
    "etabs_set_run_cases": "etabs.analysis_cases/1",
    "etabs_delete_analysis_results": "etabs.analysis_delete/1",
    "etabs_run_design": "etabs.design_run/1",
    "etabs_get_design_results": "etabs.design_results/1",
    "etabs_get_shear_wall_design_results": "etabs.shear_wall_design_results/1",
    "etabs_get_slab_design_results": "etabs.slab_design_results/1",
    "etabs_list_design_combinations": "etabs.design_combinations/1",
    "etabs_reconcile_operation": "etabs.reconcile/1",
    "etabs_define_frame_sections": "etabs.define_change/1",
    "etabs_define_area_sections": "etabs.define_change/1",
    "etabs_define_materials": "etabs.define_change/1",
    "etabs_define_frame_section_reinforcement": "etabs.define_change/1",
    "etabs_define_load_patterns": "etabs.define_change/1",
    "etabs_define_load_combinations": "etabs.define_change/1",
    "etabs_define_auto_seismic": "etabs.define_change/1",
    "etabs_define_auto_wind": "etabs.define_change/1",
    "etabs_define_mass_source": "etabs.define_change/1",
    "etabs_assign_frame_sections": "etabs.edit_change/1",
    "etabs_assign_area_sections": "etabs.edit_change/1",
    "etabs_assign_frame_loads": "etabs.loads_change/1",
    "etabs_assign_area_loads": "etabs.loads_change/1",
    "etabs_assign_joint_loads": "etabs.loads_change/1",
    "etabs_assign_restraints": "etabs.edit_change/1",
    "etabs_assign_frame_local_axes": "etabs.edit_change/1",
    "etabs_assign_frame_end_offsets": "etabs.edit_change/1",
    "etabs_assign_frame_releases": "etabs.edit_change/1",
    "etabs_assign_frame_insertion_points": "etabs.edit_change/1",
    "etabs_assign_area_insertion_points": "etabs.edit_change/1",
    "etabs_assign_frame_modifiers": "etabs.edit_change/1",
    "etabs_assign_area_modifiers": "etabs.edit_change/1",
    "etabs_assign_diaphragms": "etabs.edit_change/1",
    "etabs_assign_groups": "etabs.edit_change/1",
    "etabs_assign_pier_labels": "etabs.edit_change/1",
    "etabs_assign_spandrel_labels": "etabs.edit_change/1",
    "etabs_move_objects": "etabs.edit_change/1",
    "etabs_delete_objects": "etabs.edit_change/1",
    "etabs_delete_definitions": "etabs.define_change/1",
    "etabs_delete_loads": "etabs.loads_change/1",
}

# Canonical host-unit (kN, m, C) to boundary-unit factors of the documented kN_m_C token.
_TO_B: dict[str, float] = {
    "mm": 1000.0,
    "mm2": 1000000.0,
    "deg": 1.0,
    "kN": 1.0,
    "kNm": 1.0,
    "kN_m": 1.0,
    "kNm_m": 1.0,
    "kPa": 1.0,
    "MPa": 0.001,
    "kN_m3": 1.0,
    "ratio": 1.0,
    "s": 1.0,
}


def to_b(value: float, unit: str) -> float:
    """Convert a canonical kN/m/C value to the boundary unit the reply names."""
    return float(value) * _TO_B[unit]


def from_b(value: float, unit: str) -> float:
    """Convert a boundary value to canonical kN/m/C storage."""
    return float(value) / _TO_B[unit]


# Writes that run without the model lock (their preconditions name no model_unlocked).
LOCK_EXEMPT = frozenset(
    {
        "etabs_open_model",
        "etabs_save_model",
        "etabs_save_model_as",
        "etabs_set_run_cases",
        "etabs_run_analysis",
        "etabs_delete_analysis_results",
        "etabs_run_design",
    }
)
# Every item-based write refuses more items with LIMIT_EXCEEDED.
WRITE_TOOLS = frozenset(
    {
        "etabs_define_frame_sections",
        "etabs_define_area_sections",
        "etabs_define_materials",
        "etabs_define_frame_section_reinforcement",
        "etabs_define_load_patterns",
        "etabs_define_load_combinations",
        "etabs_define_auto_seismic",
        "etabs_define_auto_wind",
        "etabs_define_mass_source",
        "etabs_assign_frame_sections",
        "etabs_assign_area_sections",
        "etabs_assign_frame_loads",
        "etabs_assign_area_loads",
        "etabs_assign_joint_loads",
        "etabs_assign_restraints",
        "etabs_assign_frame_local_axes",
        "etabs_assign_frame_end_offsets",
        "etabs_assign_frame_releases",
        "etabs_assign_frame_insertion_points",
        "etabs_assign_area_insertion_points",
        "etabs_assign_frame_modifiers",
        "etabs_assign_area_modifiers",
        "etabs_assign_diaphragms",
        "etabs_assign_groups",
        "etabs_assign_pier_labels",
        "etabs_assign_spandrel_labels",
        "etabs_move_objects",
        "etabs_delete_objects",
        "etabs_delete_definitions",
        "etabs_delete_loads",
    }
)
DESTRUCTIVE = frozenset(
    {
        "etabs_delete_objects",
        "etabs_delete_definitions",
        "etabs_delete_loads",
        "etabs_delete_analysis_results",
    }
)
# Restraint presets to six booleans (the server's documented mapping).
RESTRAINT_PRESETS: dict[str, tuple[bool, ...]] = {
    "fixed": (True, True, True, True, True, True),
    "pinned": (True, True, True, False, False, False),
    "roller": (False, False, True, False, False, False),
    "free": (False, False, False, False, False, False),
}
# Verdict keys the design readers strip before tagging a row `source: host`.
_BANNED_VERDICT_KEYS = frozenset({"pass", "fail", "status_ok", "verdict", "ok_ratio"})


class FakeError(Exception):
    """A failure envelope the fake answers with ``isError``."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        precondition: str | None = None,
        hint: str | None = None,
        host_code: str | int | None = None,
        host_method: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable
        self.precondition = precondition
        self.hint = hint
        self.host_code = host_code
        self.host_method = host_method


def _error_dict(error: FakeError) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "code": error.code,
        "message": str(error),
        "retryable": error.retryable,
    }
    if error.precondition is not None:
        payload["precondition"] = error.precondition
    if error.hint is not None:
        payload["hint"] = error.hint
    if error.host_code is not None:
        payload["host_code"] = error.host_code
    if error.host_method is not None:
        payload["host_method"] = error.host_method
    return payload


def _default_joints() -> list[dict[str, Any]]:
    """The default joints in canonical metres (the documented fake-host defaults)."""
    return [
        {"name": "1", "x": 0.0, "y": 0.0, "z": 0.0, "label": "P1", "story": "Base", "restraint": [True] * 6},
        {"name": "2", "x": 6.0, "y": 0.0, "z": 0.0, "label": "P2", "story": "Base", "restraint": [True] * 6},
        {"name": "3", "x": 0.0, "y": 0.0, "z": 3.5, "label": "P1", "story": "Story1", "restraint": [False] * 6},
        {"name": "4", "x": 6.0, "y": 0.0, "z": 3.5, "label": "P2", "story": "Story1", "restraint": [False] * 6},
        {"name": "5", "x": 0.0, "y": 5.0, "z": 3.5, "label": "P3", "story": "Story1", "restraint": [False] * 6},
        {"name": "6", "x": 6.0, "y": 5.0, "z": 3.5, "label": "P4", "story": "Story1", "restraint": [False] * 6},
    ]


def _seed_grid(g: dict[str, Any]) -> dict[str, Any]:
    """Convert a boundary-unit grid seed to canonical storage."""

    def _line(ln: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": str(ln.get("id", "")),
            "axis": str(ln.get("axis", "")),
            "ordinate": from_b(float(ln.get("ordinate_mm", 0.0)), "mm"),
            "visible": bool(ln.get("visible", True)),
            "bubble_loc": str(ln.get("bubble_loc", "")),
        }

    return {
        "name": g["name"],
        "type": str(g.get("type", "Cartesian")),
        "origin_x": from_b(float(g.get("origin_x_mm", 0.0)), "mm"),
        "origin_y": from_b(float(g.get("origin_y_mm", 0.0)), "mm"),
        "rotation_deg": float(g.get("rotation_deg", 0.0)),
        "x_lines": [_line(ln) for ln in g.get("x_lines", [])],
        "y_lines": [_line(ln) for ln in g.get("y_lines", [])],
        "general_lines_count": int(g.get("general_lines_count", 0)),
    }


_MATERIAL_UNITS: dict[str, str] = {
    "e_MPa": "MPa",
    "poisson": "ratio",
    "unit_weight_kN_m3": "kN_m3",
    "fy_MPa": "MPa",
    "fu_MPa": "MPa",
    "fc_MPa": "MPa",
}


_CANON_MATERIAL_KEY: dict[str, str] = {
    "e_MPa": "e",
    "poisson": "poisson",
    "unit_weight_kN_m3": "unit_weight",
    "fy_MPa": "fy",
    "fu_MPa": "fu",
    "fc_MPa": "fc",
}


def _seed_material(m: dict[str, Any]) -> dict[str, Any]:
    """Convert a boundary-unit material seed to canonical storage (R-1: missing stays missing)."""
    entry: dict[str, Any] = {"name": m["name"], "type": str(m.get("type", "Other"))}
    for boundary, unit in _MATERIAL_UNITS.items():
        if boundary in m and m[boundary] is not None:
            entry[_CANON_MATERIAL_KEY[boundary]] = from_b(float(m[boundary]), unit)
    return entry


class State:
    """The in-memory model, session and journal of the fake (canonical kN/m/C units)."""

    def __init__(self) -> None:
        control = json.loads(Path(CONTROL).read_text()) if CONTROL else {}
        self.attached = bool(control.get("attached", False))
        self.persist = bool(control.get("persist_model", False))
        seed: dict[str, Any] = control.get("seed", {})
        self.units = str(seed.get("units", DEFAULT_UNITS))
        self.units_verified = bool(seed.get("units_verified", True))
        self.units_state = "verified" if self.units_verified else "unit_state_unknown"
        self.model_open = bool(seed.get("model_open", False))
        self.model_path: str | None = seed.get("model_path")
        self.model_id: str | None = seed.get("model_id")
        self.model_revision = int(seed.get("model_revision", 0))
        self.derived_from: str | None = seed.get("derived_from")
        self.dirty = bool(seed.get("dirty", False))
        self.locked = bool(seed.get("locked", False))
        self.has_results = bool(seed.get("has_results", False))
        self.analysis_current = bool(seed.get("analysis_current", False))
        self.run_flags: dict[str, bool] = dict(seed.get("run_flags", {}))
        self.designed: set[str] = set(seed.get("designed", []))
        self.case_status: dict[str, list[Any]] = dict(seed.get("case_status", {}))
        self._id_counter = int(seed.get("id_counter", 1))
        self.stories: list[dict[str, Any]] = seed.get(
            "stories",
            [
                {
                    "name": "Base",
                    "elevation": 0.0,
                    "height": 0.0,
                    "is_master": False,
                    "similar_to": "",
                    "splice_above": False,
                    "splice_height": 0.0,
                },
                {
                    "name": "Story1",
                    "elevation": 3.5,
                    "height": 3.5,
                    "is_master": True,
                    "similar_to": "None",
                    "splice_above": False,
                    "splice_height": 0.0,
                },
                {
                    "name": "Story2",
                    "elevation": 7.0,
                    "height": 3.5,
                    "is_master": False,
                    "similar_to": "Story1",
                    "splice_above": False,
                    "splice_height": 0.0,
                },
            ],
        )
        self.grids: list[dict[str, Any]] = seed.get(
            "grids",
            [
                {
                    "name": "G1",
                    "type": "Cartesian",
                    "origin_x": 0.0,
                    "origin_y": 0.0,
                    "rotation_deg": 0.0,
                    "x_lines": [
                        {"id": "A", "axis": "X", "ordinate": 0.0, "visible": True, "bubble_loc": "End"},
                        {"id": "B", "axis": "X", "ordinate": 6.0, "visible": True, "bubble_loc": "End"},
                    ],
                    "y_lines": [
                        {"id": "1", "axis": "Y", "ordinate": 0.0, "visible": True, "bubble_loc": "End"},
                        {"id": "2", "axis": "Y", "ordinate": 5.0, "visible": True, "bubble_loc": "End"},
                    ],
                    "general_lines_count": 0,
                },
            ],
        )
        self.joints: list[dict[str, Any]] = seed.get("joints", _default_joints())
        self.frames: list[dict[str, Any]] = seed.get(
            "frames",
            [
                {
                    "name": "10",
                    "point1": "1",
                    "point2": "3",
                    "section": "C40x40",
                    "label": "C1",
                    "story": "Story1",
                    "design_orientation": "Column",
                },
                {
                    "name": "11",
                    "point1": "2",
                    "point2": "4",
                    "section": "C40x40",
                    "label": "C2",
                    "story": "Story1",
                    "design_orientation": "Column",
                },
                {
                    "name": "12",
                    "point1": "3",
                    "point2": "4",
                    "section": "B30x60",
                    "label": "B1",
                    "story": "Story1",
                    "design_orientation": "Beam",
                },
            ],
        )
        self.areas: list[dict[str, Any]] = seed.get(
            "areas",
            [
                {
                    "name": "20",
                    "points": ["3", "4", "6", "5"],
                    "section": "S20",
                    "label": "S1",
                    "story": "Story1",
                    "design_orientation": "Floor",
                },
            ],
        )
        self.frame_sections: list[dict[str, Any]] = seed.get(
            "frame_sections",
            [
                {"name": "B30x60", "type": "Rectangular", "material": "C30", "dims": {"d": 0.60, "b": 0.30}},
                {"name": "C40x40", "type": "Rectangular", "material": "C30", "dims": {"d": 0.40, "b": 0.40}},
            ],
        )
        self.area_sections: list[dict[str, Any]] = seed.get(
            "area_sections",
            [
                {"name": "S20", "type": "Slab", "material": "C30", "thickness": 0.20, "shell_type": "ShellThin"},
                {"name": "W25", "type": "Wall", "material": "C30", "thickness": 0.25, "shell_type": "ShellThin"},
            ],
        )
        self.materials: list[dict[str, Any]] = seed.get(
            "materials",
            [
                {"name": "C30", "type": "Concrete", "e": 30000000.0, "poisson": 0.2},
                {"name": "S355", "type": "Steel", "e": 210000000.0, "poisson": 0.3, "fy": 355000.0, "fu": 490000.0},
            ],
        )
        self.load_patterns: list[dict[str, Any]] = seed.get(
            "load_patterns",
            [
                {"name": "Dead", "type": "Dead", "self_weight": 1.0},
                {"name": "Live", "type": "Live", "self_weight": 0.0},
                {"name": "EQX", "type": "Quake", "self_weight": 0.0},
                {"name": "Wind", "type": "Wind", "self_weight": 0.0},
            ],
        )
        self.load_cases: list[dict[str, Any]] = seed.get(
            "load_cases",
            [
                {"name": "Dead", "type": "LinearStatic"},
                {"name": "Live", "type": "LinearStatic"},
                {"name": "EQX", "type": "LinearStatic"},
                {"name": "Modal", "type": "ModalEigen"},
            ],
        )
        self.load_combos: list[dict[str, Any]] = seed.get(
            "load_combos",
            [
                {
                    "name": "ULS",
                    "type": "linear_add",
                    "items": [
                        {"kind": "case", "name": "Dead", "factor": 1.2},
                        {"kind": "case", "name": "Live", "factor": 1.6},
                    ],
                },
                {
                    "name": "EQ1",
                    "type": "linear_add",
                    "items": [
                        {"kind": "case", "name": "Dead", "factor": 1.2},
                        {"kind": "case", "name": "EQX", "factor": 1.0},
                    ],
                },
            ],
        )
        self.assigned_loads: list[dict[str, Any]] = list(
            seed.get(
                "assigned_loads",
                [
                    {
                        "object_type": "point",
                        "object_name": "3",
                        "load_pattern": "Dead",
                        "direction": "Global",
                        "values": [0.0, 0.0, -25.0, 0.0, 0.0, 0.0],
                        "units": "kN, kNm",
                        "load_kind": "force",
                    },
                    {
                        "object_type": "frame",
                        "object_name": "12",
                        "load_pattern": "Dead",
                        "direction": "Gravity",
                        "values": [15.0, 15.0],
                        "units": "kN_m",
                        "load_kind": "distributed",
                    },
                    {
                        "object_type": "area",
                        "object_name": "20",
                        "load_pattern": "Live",
                        "direction": "Gravity",
                        "values": [2.5],
                        "units": "kPa",
                        "load_kind": "uniform",
                    },
                ],
            )
        )
        self.groups: list[str] = list(seed.get("groups", ["All", "Columns"]))
        self.group_members: dict[str, list[str]] = dict(
            seed.get(
                "group_members",
                {"All": ["1", "2", "3", "4", "5", "6", "10", "11", "12", "20"], "Columns": ["10", "11"]},
            )
        )
        self.diaphragms: list[dict[str, Any]] = seed.get("diaphragms", [{"name": "D1", "semi_rigid": False}])
        self.diaphragm_assign: dict[str, str] = dict(seed.get("diaphragm_assign", {}))
        self.piers: list[str] = list(seed.get("piers", ["P1"]))
        self.spandrels: list[dict[str, Any]] = seed.get("spandrels", [{"name": "S1", "is_multistory": False}])
        self.frame_extras: dict[str, dict[str, Any]] = dict(seed.get("frame_extras", {}))
        self.area_extras: dict[str, dict[str, Any]] = dict(seed.get("area_extras", {"20": {"pier": "P1"}}))
        self.frame_reinforcement: dict[str, dict[str, Any]] = dict(seed.get("frame_reinforcement", {}))
        self.area_springs: dict[str, str] = dict(seed.get("area_springs", {"20": "SP1"}))
        self.auto_seismic: dict[str, dict[str, Any]] = dict(seed.get("auto_seismic", {}))
        self.auto_wind: dict[str, dict[str, Any]] = dict(seed.get("auto_wind", {}))
        self.mass_sources: list[str] = list(seed.get("mass_sources", ["MSSSRC1"]))
        self.mass_source_defs: dict[str, dict[str, Any]] = dict(seed.get("mass_source_defs", {}))
        self.design_combos: dict[str, list[str]] = dict(seed.get("design_combos", {"steel": [], "concrete": []}))
        self.design_results: dict[str, list[dict[str, Any]]] = dict(
            seed.get("design_results", {"steel": [], "concrete": [], "shear_wall": [], "slab": []})
        )
        self.results: dict[str, list[dict[str, Any]]] = dict(seed.get("results", {}))
        self.modal_periods: list[dict[str, Any]] = list(seed.get("modal_periods", []))
        self.modal_participation: list[dict[str, Any]] = list(seed.get("modal_participation", []))
        self.base_centroid: dict[str, float] = dict(
            seed.get("base_centroid", {"gx_mm": 0.0, "gy_mm": 0.0, "gz_mm": 0.0})
        )
        self.tables: dict[str, dict[str, Any]] = dict(seed.get("tables", {}))
        self.analysis_messages: list[dict[str, Any]] = list(seed.get("analysis_messages", []))
        self.existing_files: list[str] = list(seed.get("existing_files", []))
        self.journal: dict[str, dict[str, Any]] = dict(seed.get("journal", {}))
        self.launched: list[int] = list(control.get("launched", []))
        if not self.run_flags:
            self.run_flags = {case["name"]: True for case in self.load_cases}
        if control.get("model") is not None:
            self._load_snapshot(dict(control["model"]))
        else:
            self._load_seeded_lengths(seed)
        self._persisted_model = json.dumps(control.get("model"), sort_keys=True)

    def _load_seeded_lengths(self, seed: dict[str, Any]) -> None:
        """Convert boundary-unit seeds to canonical storage (seeds are boundary, like replies).

        Control-file seeds name the boundary fields of each reply (``elevation_mm``,
        ``dims_mm``, ``e_MPa`` and so on); the fake converts them to canonical kN/m/C
        on load so replies convert back exactly.
        """
        if "stories" in seed:
            self.stories = [
                {
                    "name": s["name"],
                    "elevation": from_b(float(s.get("elevation_mm", 0.0)), "mm"),
                    "height": from_b(float(s.get("height_mm", 0.0)), "mm"),
                    "is_master": bool(s.get("is_master", False)),
                    "similar_to": str(s.get("similar_to", "")),
                    "splice_above": bool(s.get("splice_above", False)),
                    "splice_height": from_b(float(s.get("splice_height_mm", 0.0)), "mm"),
                }
                for s in seed["stories"]
            ]
        if "grids" in seed:
            self.grids = [_seed_grid(g) for g in seed["grids"]]
        if "joints" in seed:
            self.joints = [
                {
                    "name": j["name"],
                    "x": from_b(float(j.get("x_mm", 0.0)), "mm"),
                    "y": from_b(float(j.get("y_mm", 0.0)), "mm"),
                    "z": from_b(float(j.get("z_mm", 0.0)), "mm"),
                    "label": str(j.get("label", "")),
                    "story": str(j.get("story", "")),
                    "restraint": [bool(v) for v in j.get("restraint", [False] * 6)],
                }
                for j in seed["joints"]
            ]
        if "frame_sections" in seed:
            self.frame_sections = [
                {
                    "name": s["name"],
                    "type": str(s.get("type", "Rectangular")),
                    "material": str(s.get("material", "")),
                    "dims": {k: from_b(float(v), "mm") for k, v in dict(s.get("dims_mm", {})).items()},
                }
                for s in seed["frame_sections"]
            ]
        if "area_sections" in seed:
            self.area_sections = [
                {
                    "name": s["name"],
                    "type": str(s.get("type", "Slab")),
                    "material": str(s.get("material", "")),
                    "thickness": from_b(float(s.get("thickness_mm", 0.0)), "mm"),
                    "shell_type": str(s.get("shell_type", "")),
                }
                for s in seed["area_sections"]
            ]
        if "materials" in seed:
            self.materials = [_seed_material(m) for m in seed["materials"]]

    def pop_fault(self, tool: str, kinds: set[str]) -> dict[str, Any] | None:
        """Remove and return the first pending fault of one of ``kinds`` aimed at ``tool``."""
        if not CONTROL:
            return None
        path = Path(CONTROL)
        data = json.loads(path.read_text())
        for index, entry in enumerate(data.get("faults", [])):
            if entry["fault"] in kinds and entry.get("tool", tool) == tool:
                del data["faults"][index]
                path.write_text(json.dumps(data))
                return dict(entry)
        return None

    def mint_id(self) -> str:
        """Mint the next deterministic fake model id."""
        model_id = f"mdl_fake{self._id_counter:04d}"
        self._id_counter += 1
        return model_id

    def _snapshot(self) -> dict[str, Any]:
        """The seed-shaped model, flags and journal for crash-matrix restarts."""
        return {
            "model_open": self.model_open,
            "model_path": self.model_path,
            "model_id": self.model_id,
            "model_revision": self.model_revision,
            "derived_from": self.derived_from,
            "dirty": self.dirty,
            "locked": self.locked,
            "has_results": self.has_results,
            "analysis_current": self.analysis_current,
            "units": self.units,
            "units_verified": self.units_verified,
            "journal": self.journal,
            "id_counter": self._id_counter,
            "run_flags": self.run_flags,
            "designed": sorted(self.designed),
            "case_status": self.case_status,
            "stories": self.stories,
            "grids": self.grids,
            "joints": self.joints,
            "frames": self.frames,
            "areas": self.areas,
            "frame_sections": self.frame_sections,
            "area_sections": self.area_sections,
            "materials": self.materials,
            "load_patterns": self.load_patterns,
            "load_cases": self.load_cases,
            "load_combos": self.load_combos,
            "assigned_loads": self.assigned_loads,
            "groups": self.groups,
            "group_members": self.group_members,
            "diaphragms": self.diaphragms,
            "diaphragm_assign": self.diaphragm_assign,
            "piers": self.piers,
            "spandrels": self.spandrels,
            "frame_extras": self.frame_extras,
            "area_extras": self.area_extras,
            "frame_reinforcement": self.frame_reinforcement,
            "area_springs": self.area_springs,
            "auto_seismic": self.auto_seismic,
            "auto_wind": self.auto_wind,
            "mass_sources": self.mass_sources,
            "mass_source_defs": self.mass_source_defs,
            "design_combos": self.design_combos,
            "design_results": self.design_results,
            "results": self.results,
            "modal_periods": self.modal_periods,
            "modal_participation": self.modal_participation,
            "base_centroid": self.base_centroid,
            "tables": self.tables,
            "analysis_messages": self.analysis_messages,
            "existing_files": self.existing_files,
        }

    def _load_snapshot(self, saved: dict[str, Any]) -> None:
        """Restore canonical storage from a persisted snapshot (no conversion)."""
        for key, value in saved.items():
            if key == "designed":
                self.designed = set(value)
            elif key == "_id_counter" or key == "id_counter":
                self._id_counter = int(value)
            elif hasattr(self, key):
                setattr(self, key, value)

    def persist_state(self) -> None:
        """Write the model, flags and journal back to the control file (crash-matrix runs)."""
        if not CONTROL or not self.persist:
            return
        path = Path(CONTROL)
        data = json.loads(path.read_text())
        data["model"] = self._snapshot()
        path.write_text(json.dumps(data))
        self._persisted_model = json.dumps(data["model"], sort_keys=True)

    def reload_if_edited(self) -> None:
        """Reload the snapshot when a test edited the control file model between calls (a hand edit in the host)."""
        if not CONTROL or not self.persist:
            return
        data = json.loads(Path(CONTROL).read_text())
        model = data.get("model")
        if model is None:
            return
        marker = json.dumps(model, sort_keys=True)
        if marker != getattr(self, "_persisted_model", None):
            self._load_snapshot(dict(model))
            self._persisted_model = marker


STATE = State()


def _provenance(tool: str) -> dict[str, Any]:
    host = {
        "program": PROGRAM,
        "version": VERSION,
        "pid": PID,
        "model_path": STATE.model_path,
        "model_id": STATE.model_id,
        "model_revision": STATE.model_revision,
    }
    return {
        "tool": f"etabs-mcp/{tool}",
        "tool_version": SERVER_VERSION,
        "host": host,
        "adapter": "com",
        "started_at": STARTED_AT,
        "duration_ms": 0,
    }


def _success(
    tool: str,
    summary: dict[str, Any],
    data: dict[str, Any] | list[Any] | None,
    *,
    complete: bool = True,
    warnings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "ok": True,
        "kind": KINDS[tool],
        "summary": summary,
        "data": data,
        "complete": complete,
        "warnings": warnings or [],
        "provenance": _provenance(tool),
    }


def _paged(items: list[dict[str, Any]], offset: int, limit: int) -> tuple[dict[str, Any], list[Any]]:
    """Slice a page; OUT_OF_RANGE and LIMIT_EXCEEDED mirror the documented paging."""
    if offset < 0:
        raise FakeError("OUT_OF_RANGE", f"offset must be >= 0 (got {offset}).")
    if limit < 1:
        raise FakeError("OUT_OF_RANGE", f"limit must be >= 1 (got {limit}).")
    if limit > MAX_LIMIT:
        raise FakeError(
            "LIMIT_EXCEEDED",
            f"limit {limit} exceeds maximum {MAX_LIMIT}.",
            hint=f"Request at most {MAX_LIMIT} items per page and advance offset.",
        )
    page = items[offset : offset + limit]
    summary = {
        "count": len(page),
        "offset": offset,
        "limit": limit,
        "total": len(items),
        "truncated": (offset + len(page)) < len(items),
    }
    return summary, page


def _check_args(tool: str, args: dict[str, Any]) -> None:
    """Reject unknown or missing top-level arguments (extra is forbidden, like the server)."""
    schema = TOOLS[tool]
    properties: dict[str, Any] = schema.get("properties", {})
    unknown = sorted(name for name in args if name not in properties)
    if unknown:
        accepted = ", ".join(sorted(properties))
        raise FakeError(
            "INVALID_ARGUMENT",
            f"Input does not match schema for {tool}: {len(unknown)} error(s).",
            hint=f"Unknown argument(s) {', '.join(unknown)} for {tool}. Accepted arguments: {accepted}.",
        )
    missing = sorted(name for name in schema.get("required", []) if name not in args)
    if missing:
        raise FakeError(
            "INVALID_ARGUMENT",
            f"Input does not match schema for {tool}: {len(missing)} error(s).",
            hint=f"Missing required argument(s) {', '.join(missing)} for {tool}.",
        )


def _check_paging(args: dict[str, Any]) -> tuple[int, int]:
    offset = int(args.get("offset", 0))
    limit = int(args.get("limit", DEFAULT_LIMIT))
    if offset < 0:
        raise FakeError("OUT_OF_RANGE", f"offset must be >= 0 (got {offset}).")
    if limit < 1:
        raise FakeError("OUT_OF_RANGE", f"limit must be >= 1 (got {limit}).")
    if limit > MAX_LIMIT:
        raise FakeError(
            "LIMIT_EXCEEDED",
            f"limit {limit} exceeds maximum {MAX_LIMIT}.",
            hint=f"Request at most {MAX_LIMIT} items per page and advance offset.",
        )
    return offset, limit


def _require_open() -> None:
    """Raise PRECONDITION_FAILED (model_open) with no model open."""
    if not STATE.model_open:
        raise FakeError(
            "PRECONDITION_FAILED",
            "No model is currently open in ETABS.",
            precondition="model_open",
            hint="Call etabs_create_model or etabs_open_model first.",
        )


def _require_saved() -> None:
    """Raise PRECONDITION_FAILED (model_saved) with no saved file path."""
    if STATE.model_path is None:
        raise FakeError(
            "PRECONDITION_FAILED",
            "The model has no saved file path on disk.",
            precondition="model_saved",
            hint="Call etabs_save_model_as first.",
        )


def _require_ascii() -> None:
    """Raise PRECONDITION_FAILED (model_path_ascii) for a non-ASCII model path."""
    if STATE.model_path is not None and not STATE.model_path.isascii():
        raise FakeError(
            "PRECONDITION_FAILED",
            "Model file path contains non-ASCII characters; ETABS analysis requires ASCII.",
            precondition="model_path_ascii",
            hint="Save a copy of the model to an ASCII-only file path via etabs_save_model_as.",
        )


def _require_current() -> None:
    """Raise PRECONDITION_FAILED (analysis_current) without current results."""
    if not STATE.analysis_current:
        raise FakeError(
            "PRECONDITION_FAILED",
            "Current analysis results are missing or stale for this model revision.",
            precondition="analysis_current",
            hint="Run etabs_run_analysis before reading analysis or design results.",
        )


def _require_verified() -> None:
    """Raise PRECONDITION_FAILED (units_verified) for unverified unit state."""
    if not STATE.units_verified:
        raise FakeError(
            "PRECONDITION_FAILED",
            f"Model unit state is {STATE.units_state!r} and must be verified before writing.",
            precondition="units_verified",
            hint="Verify active units in ETABS and confirm explicitly.",
        )


def _require_unlocked(tool: str) -> None:
    """Raise PRECONDITION_FAILED (model_unlocked) for a locked write outside the exempt set."""
    if STATE.locked and tool not in LOCK_EXEMPT:
        raise FakeError(
            "PRECONDITION_FAILED",
            "The model is locked by analysis results.",
            precondition="model_unlocked",
            hint="Call etabs_delete_analysis_results (confirm:true). This deletes all analysis results.",
        )


def _canon_inputs(args: dict[str, Any]) -> dict[str, Any]:
    """The journaled inputs: everything but ``dry_run`` in canonical order."""
    return {key: args[key] for key in sorted(args) if key != "dry_run"}


def _journal_check(op_id: str, tool: str, inputs: dict[str, Any]) -> dict[str, Any] | None:
    """Replay the stored result for a repeated op_id, or raise CONFLICT (oplog rule)."""
    entry = STATE.journal.get(op_id)
    if entry is None:
        return None
    if entry["tool"] != tool or entry["inputs"] != inputs:
        raise FakeError(
            "CONFLICT",
            f"op_id {op_id!r} was already used with different inputs or tool.",
            hint="Generate a fresh op_id for different inputs.",
        )
    if entry["status"] in ("unknown_timeout", "pending") or entry.get("needs_reconcile") or entry["result"] is None:
        raise FakeError(
            "CONFLICT",
            f"op_id {op_id!r} is in {entry['status']!r} state; call etabs_reconcile_operation before retrying.",
            hint=f"Call etabs_reconcile_operation(op_id={op_id!r}).",
        )
    stored = dict(entry["result"])
    stored_warnings = list(stored.get("warnings", []))
    stored_warnings.append(
        {
            "code": "HOST_WARNING",
            "message": (
                f"Replayed the stored result of op_id {op_id!r}; no ETABS call was "
                "made. Use a new op_id (or omit it where optional) to run it again."
            ),
        }
    )
    stored["warnings"] = stored_warnings
    return stored


def _journal_begin(
    op_id: str, tool: str, inputs: dict[str, Any], planned: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """Record intent before the apply, or replay/conflict on a duplicate op_id."""
    replayed = _journal_check(op_id, tool, inputs)
    if replayed is not None:
        return replayed
    STATE.journal[op_id] = {
        "op_id": op_id,
        "tool": tool,
        "inputs": inputs,
        "planned_items": planned,
        "status": "pending",
        "result": None,
        "needs_reconcile": False,
        "revision_before": STATE.model_revision,
        "revision_after": None,
    }
    return None


def _journal_complete(op_id: str, *, status: str, result: dict[str, Any] | None, needs_reconcile: bool = False) -> None:
    entry = STATE.journal[op_id]
    entry["status"] = status
    entry["result"] = result
    entry["needs_reconcile"] = needs_reconcile
    entry["revision_after"] = STATE.model_revision


def _dry_run_envelope(tool: str, op_id: str, planned: list[dict[str, Any]], counts: dict[str, int]) -> dict[str, Any]:
    """The dry_run envelope: the planned change set, nothing mutated."""
    change_set = {
        "created": [p for p in planned if p["action"] == "create"],
        "modified": [p for p in planned if p["action"] == "modify"],
        "deleted": [p for p in planned if p["action"] == "delete"],
        "added": [],
        "removed": [],
        "dry_run": True,
        "model_revision": STATE.model_revision + 1,
        "read_back": [],
    }
    return _success(
        tool,
        {
            "op_id": op_id,
            "dry_run": True,
            "created": counts["created"],
            "modified": counts["modified"],
            "deleted": counts["deleted"],
            "planned_revision": STATE.model_revision + 1,
        },
        {"op_id": op_id, "dry_run": True, "change_set": change_set},
        warnings=list(STATE_WARNINGS),
    )


STATE_WARNINGS: list[dict[str, Any]] = []


def _write_envelope(
    tool: str,
    op_id: str,
    change_set: dict[str, Any],
    *,
    warnings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """The applied-write envelope with counts over the change set."""
    created = change_set.get("created", [])
    modified = change_set.get("modified", [])
    deleted = change_set.get("deleted", [])
    return _success(
        tool,
        {
            "op_id": op_id,
            "dry_run": False,
            "created": len(created),
            "modified": len(modified),
            "deleted": len(deleted),
            "model_revision": STATE.model_revision,
        },
        {"op_id": op_id, "dry_run": False, "change_set": change_set},
        warnings=list(warnings or STATE_WARNINGS),
    )


def _plan_counts(planned: list[dict[str, Any]]) -> dict[str, int]:
    return {
        "created": sum(1 for p in planned if p["action"] == "create"),
        "modified": sum(1 for p in planned if p["action"] == "modify"),
        "deleted": sum(1 for p in planned if p["action"] == "delete"),
    }


def _execute_write(
    tool: str,
    args: dict[str, Any],
    *,
    op_id: str,
    planned: list[dict[str, Any]],
    preconditions: tuple[str, ...] = ("open", "unlocked", "verified"),
    destructive: bool = False,
    apply: Any = None,
    validate: Any = None,
) -> dict[str, Any]:
    """The generic write pipeline: limits, confirm, validate, journal, preconditions, apply.

    ``apply`` mutates the model and returns the read-back change set (without
    ``model_revision``, which is stamped here after the revision bump).
    """

    def _bump_and_dirty() -> None:
        STATE.model_revision += 1
        STATE.dirty = True
        if STATE.analysis_current:
            STATE.analysis_current = False

    items = args.get("items", [])
    if len(items) > MAX_WRITE_BATCH:
        raise FakeError(
            "LIMIT_EXCEEDED",
            f"Write batch size {len(items)} exceeds maximum {MAX_WRITE_BATCH}.",
            hint=f"Split the batch into chunks of at most {MAX_WRITE_BATCH} items.",
        )
    if destructive and not args.get("confirm"):
        raise FakeError(
            "CONFIRMATION_REQUIRED",
            f"Destructive operation {tool!r} requires confirm=true.",
            hint="Pass confirm=true after reviewing (or run with dry_run=true).",
        )
    if validate is not None:
        validate()
    dry_run = bool(args.get("dry_run", False))
    inputs = _canon_inputs(args)
    if dry_run:
        for pre in preconditions:
            _check_precondition(pre, tool)
        return _dry_run_envelope(tool, op_id, planned, _plan_counts(planned))
    replayed = _journal_check(op_id, tool, inputs)
    if replayed is not None:
        return replayed
    for pre in preconditions:
        _check_precondition(pre, tool)
    _journal_begin(op_id, tool, inputs, planned)
    try:
        read_back = apply() if apply is not None else []
    except FakeError:
        STATE.journal[op_id]["needs_reconcile"] = True
        STATE.journal[op_id]["status"] = "failed"
        raise
    _bump_and_dirty()
    change_set = {
        "created": [p for p in planned if p["action"] == "create"],
        "modified": [p for p in planned if p["action"] == "modify"],
        "deleted": [p for p in planned if p["action"] == "delete"],
        "added": [],
        "removed": [],
        "dry_run": False,
        "model_revision": STATE.model_revision,
        "read_back": read_back,
    }
    env = _write_envelope(tool, op_id, change_set)
    _journal_complete(op_id, status="applied", result=env)
    return env


def _check_precondition(pre: str, tool: str) -> None:
    if pre == "open":
        _require_open()
    elif pre == "saved":
        _require_saved()
    elif pre == "ascii":
        _require_ascii()
    elif pre == "current":
        _require_current()
    elif pre == "verified":
        _require_verified()
    elif pre == "unlocked":
        _require_unlocked(tool)
    else:
        raise AssertionError(f"unknown precondition {pre}")


def _server_info(args: dict[str, Any]) -> dict[str, Any]:
    """The connected server-info shape with the v1 toolsets and no hidden tools."""
    del args
    data = {
        "server": "etabs-mcp",
        "version": SERVER_VERSION,
        "enabled_toolsets": list(TOOLSETS),
        "host": {
            "connected": True,
            "status": "connected",
            "mode": "launch" if not STATE.attached else "attach",
            "program": PROGRAM,
            "version": VERSION,
            "pid": PID,
            "adapter": "com",
            "model_path": STATE.model_path,
            "plugin": {
                "connected": False,
                "pipe_name": None,
                "adapter": "com",
                "plugin_version": None,
                "protocol_version": None,
                "supported_ops": [],
                "writes_enabled": False,
            },
        },
        "running_instances": [{"pid": PID, "program": PROGRAM, "version": VERSION}],
        "capabilities": {
            "include_unverified": True,
            "allow_replace_model": False,
            "allow_view_on_attached": False,
            "keep_host_on_exit": False,
            "no_backup": True,
            "allow_plugin_writes": False,
            "host_ops": {},
        },
        "hidden_tools": [],
        "plans_dir": "",
        "saved_plans_count": 0,
    }
    return _success(
        "etabs_get_server_info",
        {
            "version": SERVER_VERSION,
            "host_connected": True,
            "adapter": "com",
            "toolsets": list(TOOLSETS),
            "hidden_tools_count": 0,
        },
        data,
    )


def _model_status(args: dict[str, Any]) -> dict[str, Any]:
    """The model-status shape; the R2-1 no-model shape with no model open."""
    del args
    if not STATE.model_open:
        data = {
            "model_open": False,
            "model_saved": False,
            "model_path": None,
            "model_path_ascii": True,
            "model_id": None,
            "model_revision": 0,
            "derived_from": None,
            "locked": False,
            "has_results": False,
            "analysis_current": False,
            "dirty": False,
            "units_verified": True,
            "units_state": "verified",
            "units": STATE.units,
            "object_counts": dict.fromkeys(_object_counts(), 0),
            "program": PROGRAM,
            "version": VERSION,
        }
    else:
        data = _status_data()
    return _success(
        "etabs_get_model_status",
        {
            "model_id": data["model_id"],
            "model_revision": data["model_revision"],
            "model_saved": data["model_saved"],
            "dirty": data["dirty"],
            "locked": data["locked"],
            "analysis_current": data["analysis_current"],
            "units_verified": data["units_verified"],
            "units": data["units"],
        },
        data,
    )


def _joint_dict(joint: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": joint["name"],
        "label": joint.get("label", ""),
        "story": joint.get("story", ""),
        "x_mm": to_b(float(joint.get("x", 0.0)), "mm"),
        "y_mm": to_b(float(joint.get("y", 0.0)), "mm"),
        "z_mm": to_b(float(joint.get("z", 0.0)), "mm"),
        "restraint": list(joint.get("restraint", [False] * 6)),
    }


def _material_entry(material: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Render one material entry; R-1 omits values the host never returned.

    Returns the entry plus whether a type-expected value was omitted.
    """
    entry: dict[str, Any] = {"name": material["name"], "type": material["type"]}
    if material.get("e") is not None:
        entry["e_MPa"] = to_b(float(material["e"]), "MPa")
    if material.get("poisson") is not None:
        entry["poisson"] = material["poisson"]
    if material.get("unit_weight") is not None:
        entry["unit_weight_kN_m3"] = to_b(float(material["unit_weight"]), "kN_m3")
    if material.get("fy") is not None:
        entry["fy_MPa"] = to_b(float(material["fy"]), "MPa")
    if material.get("fu") is not None:
        entry["fu_MPa"] = to_b(float(material["fu"]), "MPa")
    if material.get("fc") is not None:
        entry["fc_MPa"] = to_b(float(material["fc"]), "MPa")
    expected = {
        "Steel": ("e_MPa", "poisson", "unit_weight_kN_m3", "fy_MPa", "fu_MPa"),
        "Concrete": ("e_MPa", "poisson", "unit_weight_kN_m3", "fc_MPa"),
        "Rebar": ("e_MPa", "poisson", "unit_weight_kN_m3", "fy_MPa", "fu_MPa"),
    }.get(str(material.get("type")))
    if expected is None:
        return entry, False
    return entry, any(key not in entry for key in expected)


def _in_group(name: str, group: str | None, kind: str) -> bool:
    """Group membership by unique name (the fake's group store)."""
    del kind
    if not group:
        return True
    return name in STATE.group_members.get(group, [])


def _lists(tool: str, args: dict[str, Any]) -> dict[str, Any]:
    """The paged model-list reads with the documented filters and row shapes."""
    _require_open()
    offset, limit = _check_paging(args)

    def _match(value: str, expected: str | None) -> bool:
        return expected is None or value.lower() == expected.lower()

    if tool == "etabs_list_stories":
        items = [
            {
                "name": s["name"],
                "elevation_mm": to_b(float(s["elevation"]), "mm"),
                "height_mm": to_b(float(s["height"]), "mm"),
                "is_master": s["is_master"],
                "similar_to": s["similar_to"],
                "splice_above": s["splice_above"],
                "splice_height_mm": to_b(float(s["splice_height"]), "mm"),
            }
            for s in sorted(STATE.stories, key=lambda s: str(s["name"]))
            if (args.get("name_prefix") is None or str(s["name"]).startswith(str(args["name_prefix"])))
            and (args.get("is_master") is None or s["is_master"] == args["is_master"])
        ]
    elif tool == "etabs_list_grids":
        items = [
            {
                "name": g["name"],
                "type": g["type"],
                "origin_x_mm": to_b(float(g["origin_x"]), "mm"),
                "origin_y_mm": to_b(float(g["origin_y"]), "mm"),
                "rotation_deg": g["rotation_deg"],
                "x_lines": [
                    {
                        "id": ln["id"],
                        "axis": ln["axis"],
                        "ordinate_mm": to_b(float(ln["ordinate"]), "mm"),
                        "visible": ln["visible"],
                        "bubble_loc": ln["bubble_loc"],
                    }
                    for ln in g["x_lines"]
                ],
                "y_lines": [
                    {
                        "id": ln["id"],
                        "axis": ln["axis"],
                        "ordinate_mm": to_b(float(ln["ordinate"]), "mm"),
                        "visible": ln["visible"],
                        "bubble_loc": ln["bubble_loc"],
                    }
                    for ln in g["y_lines"]
                ],
                "general_lines_count": g["general_lines_count"],
            }
            for g in sorted(STATE.grids, key=lambda g: str(g["name"]))
            if (args.get("name_prefix") is None or str(g["name"]).startswith(str(args["name_prefix"])))
            and _match(str(g["type"]), args.get("grid_type"))
        ]
    elif tool == "etabs_list_joints":
        items = [
            _joint_dict(j)
            for j in sorted(STATE.joints, key=lambda j: str(j["name"]))
            if (args.get("name_prefix") is None or str(j["name"]).startswith(str(args["name_prefix"])))
            and _match(str(j.get("story", "")), args.get("story"))
            and _match(str(j.get("label", "")), args.get("label"))
            and _in_group(str(j["name"]), args.get("group"), "point")
            and (not args.get("restrained_only") or any(j.get("restraint", [])))
        ]
    elif tool == "etabs_list_frames":
        items = [
            {
                "name": f["name"],
                "point1": f["point1"],
                "point2": f["point2"],
                "section": f["section"],
                "label": f.get("label", ""),
                "story": f.get("story", ""),
                "design_orientation": f.get("design_orientation", "Other"),
            }
            for f in sorted(STATE.frames, key=lambda f: str(f["name"]))
            if (args.get("name_prefix") is None or str(f["name"]).startswith(str(args["name_prefix"])))
            and _match(str(f.get("story", "")), args.get("story"))
            and _match(str(f.get("section", "")), args.get("section"))
            and _match(str(f.get("label", "")), args.get("label"))
            and _match(str(f.get("design_orientation", "")), args.get("design_orientation"))
            and _in_group(str(f["name"]), args.get("group"), "frame")
        ]
    elif tool == "etabs_list_areas":
        items = [
            {
                "name": a["name"],
                "points": list(a["points"]),
                "section": a["section"],
                "label": a.get("label", ""),
                "story": a.get("story", ""),
                "design_orientation": a.get("design_orientation", "Other"),
            }
            for a in sorted(STATE.areas, key=lambda a: str(a["name"]))
            if (args.get("name_prefix") is None or str(a["name"]).startswith(str(args["name_prefix"])))
            and _match(str(a.get("story", "")), args.get("story"))
            and _match(str(a.get("section", "")), args.get("section"))
            and _match(str(a.get("label", "")), args.get("label"))
            and _match(str(a.get("design_orientation", "")), args.get("design_orientation"))
            and _in_group(str(a["name"]), args.get("group"), "area")
        ]
    elif tool == "etabs_list_frame_sections":
        items = [
            {
                "name": s["name"],
                "type": s["type"],
                "material": s["material"],
                "dims_mm": {k: to_b(float(v), "mm") for k, v in dict(s["dims"]).items()},
            }
            for s in sorted(STATE.frame_sections, key=lambda s: str(s["name"]))
            if (args.get("name_prefix") is None or str(s["name"]).startswith(str(args["name_prefix"])))
            and _match(str(s["type"]), args.get("section_type"))
            and _match(str(s["material"]), args.get("material"))
        ]
    elif tool == "etabs_list_area_sections":
        items = [
            {
                "name": s["name"],
                "type": s["type"],
                "material": s["material"],
                "thickness_mm": to_b(float(s["thickness"]), "mm"),
                "shell_type": s["shell_type"],
            }
            for s in sorted(STATE.area_sections, key=lambda s: str(s["name"]))
            if (args.get("name_prefix") is None or str(s["name"]).startswith(str(args["name_prefix"])))
            and _match(str(s["type"]), args.get("section_type"))
            and _match(str(s["material"]), args.get("material"))
        ]
    elif tool == "etabs_list_materials":
        items = []
        omitted = 0
        for m in sorted(STATE.materials, key=lambda m: str(m["name"])):
            if args.get("name_prefix") is not None and not str(m["name"]).startswith(str(args["name_prefix"])):
                continue
            if not _match(str(m["type"]), args.get("material_type")):
                continue
            entry, was_omitted = _material_entry(m)
            items.append(entry)
            omitted += was_omitted
        warnings: list[dict[str, Any]] = []
        if omitted:
            warnings.append(
                {
                    "code": "HOST_WARNING",
                    "message": (
                        f"{omitted} material(s) had values that were not read "
                        "from the host (a PropMaterial getter failed); omitting "
                        "those values instead of reporting an unread 0."
                    ),
                }
            )
        summary, page = _paged(items, offset, limit)
        return _success(tool, summary, {"items": page}, warnings=warnings)
    elif tool == "etabs_list_load_patterns":
        items = [
            {"name": p["name"], "type": p["type"], "self_weight": p["self_weight"]}
            for p in sorted(STATE.load_patterns, key=lambda p: str(p["name"]))
            if (args.get("name_prefix") is None or str(p["name"]).startswith(str(args["name_prefix"])))
            and _match(str(p["type"]), args.get("pattern_type"))
        ]
    elif tool == "etabs_list_load_cases":
        items = [
            {"name": c["name"], "type": c["type"]}
            for c in sorted(STATE.load_cases, key=lambda c: str(c["name"]))
            if (args.get("name_prefix") is None or str(c["name"]).startswith(str(args["name_prefix"])))
            and _match(str(c["type"]), args.get("case_type"))
        ]
    elif tool == "etabs_list_load_combinations":
        items = [
            {
                "name": c["name"],
                "type": c["type"],
                "items": [dict(comp) for comp in c["items"]],
            }
            for c in sorted(STATE.load_combos, key=lambda c: str(c["name"]))
            if (args.get("name_prefix") is None or str(c["name"]).startswith(str(args["name_prefix"])))
            and (args.get("combo_type") is None or str(c["type"]) == str(args["combo_type"]))
        ]
    else:
        raise AssertionError(f"unknown list tool {tool}")
    summary, page = _paged(items, offset, limit)
    return _success(tool, summary, {"items": page})


def _frame_detail(name: str) -> dict[str, Any]:
    """One frame detail row with converted end joints, section and material."""
    frame = next((f for f in STATE.frames if f["name"] == name), None)
    if frame is None:
        raise FakeError("NOT_FOUND", f"No frame named {name}.")
    by_joint = {j["name"]: j for j in STATE.joints}
    for end in (frame["point1"], frame["point2"]):
        if end not in by_joint:
            raise FakeError("NOT_FOUND", f"No joint named {end}.")
    p1 = by_joint[frame["point1"]]
    p2 = by_joint[frame["point2"]]
    dx = float(p2["x"]) - float(p1["x"])
    dy = float(p2["y"]) - float(p1["y"])
    dz = float(p2["z"]) - float(p1["z"])
    length = math.dist(
        (float(p1["x"]), float(p1["y"]), float(p1["z"])), (float(p2["x"]), float(p2["y"]), float(p2["z"]))
    )
    local1 = [dx / length, dy / length, dz / length] if length > 0 else [0.0, 0.0, 0.0]
    section = next(
        (s for s in STATE.frame_sections if s["name"] == frame["section"]),
        {"name": frame["section"], "type": "Other", "material": "", "dims": {}},
    )
    material = next(
        (m for m in STATE.materials if m["name"] == section["material"]), {"name": section["material"], "type": "Other"}
    )
    extras = STATE.frame_extras.get(name, {})
    return {
        "name": name,
        "label": frame.get("label", ""),
        "story": frame.get("story", ""),
        "point1": _joint_dict(p1),
        "point2": _joint_dict(p2),
        "length_mm": to_b(length, "mm"),
        "section": {
            "name": section["name"],
            "type": section["type"],
            "material": section["material"],
            "dims_mm": {k: to_b(float(v), "mm") for k, v in dict(section["dims"]).items()},
        },
        "material": _material_entry(material)[0],
        "local1": local1,
        "local2": [0.0, 0.0, 0.0],
        "local3": [0.0, 0.0, 0.0],
        "angle_deg": float(extras.get("angle_deg", 0.0)),
        "advanced_axes": bool(extras.get("advanced_axes", False)),
        "cardinal_point": int(extras.get("cardinal_point", 0)),
        "offset1_mm": [to_b(float(v), "mm") for v in extras.get("offset1", [0.0, 0.0, 0.0])],
        "offset2_mm": [to_b(float(v), "mm") for v in extras.get("offset2", [0.0, 0.0, 0.0])],
        "releases_i": list(extras.get("releases_i", [False] * 6)),
        "releases_j": list(extras.get("releases_j", [False] * 6)),
        "design_orientation": frame.get("design_orientation", "Other"),
        "modifiers": list(extras.get("modifiers", [])),
    }


def _area_detail(name: str) -> dict[str, Any]:
    """One area detail row with converted points, section and assignments."""
    area = next((a for a in STATE.areas if a["name"] == name), None)
    if area is None:
        raise FakeError("NOT_FOUND", f"No area named {name}.")
    by_joint = {j["name"]: j for j in STATE.joints}
    section = next(
        (s for s in STATE.area_sections if s["name"] == area["section"]),
        {"name": area["section"], "type": "Other", "material": "", "thickness": 0.0, "shell_type": ""},
    )
    extras = STATE.area_extras.get(name, {})
    return {
        "name": name,
        "label": area.get("label", ""),
        "story": area.get("story", ""),
        "points": [_joint_dict(by_joint[p]) for p in area["points"] if p in by_joint],
        "section": {
            "name": section["name"],
            "type": section["type"],
            "material": section["material"],
            "thickness_mm": to_b(float(section["thickness"]), "mm"),
            "shell_type": section["shell_type"],
        },
        "angle_deg": float(extras.get("angle_deg", 0.0)),
        "advanced_axes": bool(extras.get("advanced_axes", False)),
        "diaphragm": extras.get("diaphragm", ""),
        "pier": extras.get("pier", ""),
        "spandrel": extras.get("spandrel", ""),
        "modifiers": list(extras.get("modifiers", [])),
    }


def _resolve_label(object_type: str, label: str, story: str) -> str:
    """Resolve a {label, story} reference to a unique name (NOT_FOUND when unknown)."""
    if object_type in ("point", "joint"):
        pool = STATE.joints
    elif object_type == "frame":
        pool = STATE.frames
    elif object_type == "area":
        pool = STATE.areas
    else:
        raise AssertionError(f"unknown label object type {object_type}")
    for row in pool:
        if row.get("label") == label and (not story or row.get("story") == story):
            return str(row["name"])
    raise FakeError("NOT_FOUND", f"No {object_type} with label {label!r} on story {story!r}.")


def _details(tool: str, args: dict[str, Any]) -> dict[str, Any]:
    """Frame and area detail reads by unique name or {label, story}."""
    _require_open()
    kind = "frame" if tool == "etabs_get_frame_details" else "area"
    names = list(args.get("names", []))
    for ref in args.get("labels", []):
        names.append(_resolve_label(kind, str(ref["label"]), str(ref["story"])))
    if not names:
        raise FakeError(
            "INVALID_ARGUMENT",
            "Pass at least one name in `names` or `{label, story}` in `labels`.",
        )
    items = [_frame_detail(name) for name in names] if kind == "frame" else [_area_detail(name) for name in names]
    return _success(tool, {"count": len(items)}, {"items": items})


def _assigned_loads(args: dict[str, Any]) -> dict[str, Any]:
    """Assigned loads converted to the boundary units of each object category."""
    _require_open()
    offset, limit = _check_paging(args)
    object_type = str(args["object_type"])
    name = args.get("name")
    label_ref = args.get("label_ref")
    if name is not None and label_ref is not None:
        raise FakeError(
            "INVALID_ARGUMENT",
            f"Pass either unique name or {object_type} label reference, not both.",
        )
    target: str | None = None
    if label_ref is not None:
        target = _resolve_label(object_type, str(label_ref["label"]), str(label_ref["story"]))
    elif name is not None:
        if not str(name).strip():
            raise FakeError("INVALID_ARGUMENT", f"{object_type} name must not be empty.")
        target = str(name)
    rows: list[dict[str, Any]] = []
    units = {"point": "kN, kNm", "frame": "kN_m", "area": "kPa"}[object_type]
    for ld in sorted(STATE.assigned_loads, key=lambda r: (str(r["object_name"]), str(r["load_pattern"]))):
        if ld["object_type"] != object_type:
            continue
        if target is not None and ld["object_name"] != target:
            continue
        if args.get("load_pattern") is not None and ld["load_pattern"] != args["load_pattern"]:
            continue
        rows.append(
            {
                "object_type": ld["object_type"],
                "object_name": ld["object_name"],
                "load_pattern": ld["load_pattern"],
                "direction": ld["direction"],
                "values": list(ld["values"]),
                "units": units,
            }
        )
    summary, page = _paged(rows, offset, limit)
    return _success("etabs_get_assigned_loads", summary, {"items": page})


def _check_model(args: dict[str, Any]) -> dict[str, Any]:
    """Integrity checks over the in-memory model with the documented issue codes."""
    _require_open()
    tol = float(args.get("joint_tolerance_mm", 1.0)) / 1000.0
    near = float(args.get("near_miss_tolerance_mm", 50.0)) / 1000.0
    issues: list[dict[str, Any]] = []

    def _issue(severity: str, code: str, kind: str, subject_id: str, message: str) -> None:
        issues.append(
            {"severity": severity, "code": code, "subject": {"kind": kind, "id": subject_id}, "message": message}
        )

    by_joint = {j["name"]: j for j in STATE.joints}
    connected: set[str] = set()
    endpoints: set[str] = set()
    seen_pairs: dict[tuple[str, str], str] = {}
    for frame in sorted(STATE.frames, key=lambda f: str(f["name"])):
        connected.add(frame["point1"])
        connected.add(frame["point2"])
        endpoints.add(frame["point1"])
        endpoints.add(frame["point2"])
        if not str(frame.get("section", "")).strip():
            _issue(
                "error",
                "FRAME_WITHOUT_SECTION",
                "frame",
                str(frame["name"]),
                f"Frame {frame['name']!r} has no assigned section.",
            )
        c1 = by_joint.get(frame["point1"])
        c2 = by_joint.get(frame["point2"])
        if c1 is not None and c2 is not None:
            dist = math.dist((c1["x"], c1["y"], c1["z"]), (c2["x"], c2["y"], c2["z"]))
        else:
            dist = math.inf
        if frame["point1"] == frame["point2"] or dist <= tol:
            _issue(
                "error", "FRAME_ZERO_LENGTH", "frame", str(frame["name"]), f"Frame {frame['name']!r} has zero length."
            )
            continue
        pair = (min(frame["point1"], frame["point2"]), max(frame["point1"], frame["point2"]))
        if pair in seen_pairs:
            _issue(
                "error",
                "FRAME_DUPLICATE",
                "frame",
                str(frame["name"]),
                f"Frame {frame['name']!r} duplicates frame {seen_pairs[pair]!r}.",
            )
        else:
            seen_pairs[pair] = str(frame["name"])
    elevations = sorted(float(s["elevation"]) for s in STATE.stories)
    for area in sorted(STATE.areas, key=lambda a: str(a["name"])):
        for pt in area["points"]:
            connected.add(pt)
        if not str(area.get("section", "")).strip():
            _issue(
                "error",
                "AREA_WITHOUT_SECTION",
                "area",
                str(area["name"]),
                f"Area {area['name']!r} has no assigned section.",
            )
        if elevations:
            zs = [by_joint[p]["z"] for p in area["points"] if p in by_joint]
            if zs and (min(zs) < min(elevations) - tol or max(zs) > max(elevations) + tol):
                _issue(
                    "warning",
                    "AREA_OUTSIDE_STORY",
                    "area",
                    str(area["name"]),
                    f"Area {area['name']!r} Z elevation lies outside story elevations.",
                )
    ordered = sorted(STATE.joints, key=lambda j: str(j["name"]))
    restrained = False
    for index, first in enumerate(ordered):
        if any(first.get("restraint", [])):
            restrained = True
        if first["name"] not in connected:
            _issue(
                "warning",
                "JOINT_UNCONNECTED",
                "joint",
                str(first["name"]),
                f"Joint {first['name']!r} is not connected to any element.",
            )
        for second in ordered[index + 1 :]:
            dist = math.dist((first["x"], first["y"], first["z"]), (second["x"], second["y"], second["z"]))
            if dist <= tol:
                _issue(
                    "error",
                    "JOINT_DUPLICATE",
                    "joint",
                    str(second["name"]),
                    f"Joint {second['name']!r} is a duplicate of joint {first['name']!r}.",
                )
            elif dist <= near and (first["name"] in endpoints or second["name"] in endpoints):
                target = second["name"] if second["name"] in endpoints else first["name"]
                _issue(
                    "warning",
                    "FRAME_END_NEAR_MISS",
                    "joint",
                    str(target),
                    f"Frame endpoint joint {target!r} is near another joint without matching it.",
                )
    has_objects = bool(STATE.joints or STATE.frames or STATE.areas)
    if not restrained:
        _issue(
            "error" if has_objects else "info",
            "STRUCTURE_WITHOUT_RESTRAINTS",
            "model",
            STATE.model_id or "",
            "Model has no joint restraints defined.",
        )
    valid_refs = (
        {p["name"] for p in STATE.load_patterns}
        | {c["name"] for c in STATE.load_cases}
        | {c["name"] for c in STATE.load_combos}
    )
    for combo in sorted(STATE.load_combos, key=lambda c: str(c["name"])):
        for comp in combo["items"]:
            if comp["name"] not in valid_refs:
                _issue(
                    "error",
                    "COMBINATION_MISSING_REFERENCE",
                    "load_combination",
                    str(combo["name"]),
                    f"Load combination {combo['name']!r} references missing {comp['kind']} {comp['name']!r}.",
                )
    if not STATE.mass_sources:
        _issue(
            "warning", "MASS_SOURCE_MISSING", "model", STATE.model_id or "", "No mass source is defined in the model."
        )
    for index, msg in enumerate(STATE.analysis_messages):
        severity = str(msg.get("severity", "")).strip().lower()
        text = str(msg.get("message", ""))
        if severity in {"error", "critical", "fatal"} or "unstable" in text.lower() or "instabil" in text.lower():
            _issue("error", "ANALYSIS_INSTABILITY", "analysis", str(index), text)
        elif severity in {"warning", "warn"}:
            _issue("warning", "ANALYSIS_WARNING", "analysis", str(index), text)
    if not STATE.units_verified:
        _issue(
            "error",
            "UNIT_STATE_UNKNOWN",
            "model",
            STATE.model_id or "",
            "Model unit state is unverified (unit_state_unknown).",
        )
    if STATE.model_path is not None and not STATE.model_path.isascii():
        _issue(
            "warning",
            "MODEL_PATH_NOT_ASCII",
            "model",
            STATE.model_id or "",
            f"Model path {STATE.model_path!r} contains non-ASCII characters.",
        )
    STATE.dirty = False
    errors = sum(1 for i in issues if i["severity"] == "error")
    warnings = sum(1 for i in issues if i["severity"] == "warning")
    infos = sum(1 for i in issues if i["severity"] == "info")
    return _success(
        "etabs_check_model",
        {"errors": errors, "warnings": warnings, "infos": infos, "clean": errors == 0 and warnings == 0},
        {"issues": issues},
    )


def _exists(kind: str, name: str) -> bool:
    """Name existence for reconcile and read-back, by planned-item kind."""
    if kind == "model":
        return STATE.model_open
    if kind in ("joint", "point"):
        return any(j["name"] == name for j in STATE.joints)
    if kind == "frame":
        return any(f["name"] == name for f in STATE.frames)
    if kind == "area":
        return any(a["name"] == name for a in STATE.areas)
    if kind == "material":
        return any(m["name"] == name for m in STATE.materials)
    if kind == "frame_section":
        return any(s["name"] == name for s in STATE.frame_sections)
    if kind == "area_section":
        return any(s["name"] == name for s in STATE.area_sections)
    if kind == "load_pattern":
        return any(p["name"] == name for p in STATE.load_patterns)
    if kind == "load_case":
        return any(c["name"] == name for c in STATE.load_cases)
    if kind == "load_combination":
        return any(c["name"] == name for c in STATE.load_combos)
    if kind == "design_combination":
        return any(name in combos for combos in STATE.design_combos.values())
    if kind == "group":
        return name in STATE.groups
    if kind == "diaphragm":
        return any(d["name"] == name for d in STATE.diaphragms)
    if kind == "pier":
        return name in STATE.piers
    if kind == "spandrel":
        return any(s["name"] == name for s in STATE.spandrels)
    if kind == "analysis":
        return STATE.has_results
    if kind == "analysis_results":
        return not STATE.locked
    if kind == "design":
        return name in STATE.designed
    if kind in ("joint_load", "frame_load", "area_load", "load"):
        return any(ld["object_name"] == name for ld in STATE.assigned_loads)
    return False


def _reconcile(args: dict[str, Any]) -> dict[str, Any]:
    """Compare an op_id's planned items against the model: applied, partial or not_applied."""
    op_id = str(args["op_id"])
    entry = STATE.journal.get(op_id)
    if entry is None:
        raise FakeError("NOT_FOUND", f"No operation journal entry found for op_id {op_id!r}.")
    present: list[str] = []
    missing: list[str] = []
    evidence: list[dict[str, Any]] = []
    for index, item in enumerate(entry["planned_items"]):
        kind = str(item.get("kind", ""))
        name = str(item.get("name", ""))
        action = str(item.get("action", "modify"))
        if kind == "group_assignment":
            group, _, rest = name.partition("/")
            _, _, obj_name = rest.partition("/")
            applied = (obj_name in STATE.group_members.get(group, [])) != (action == "remove")
            label = name
        else:
            found = _exists(kind, name)
            applied = (not found) if action in ("delete", "remove") else found
            label = name
        detail = (
            "absent as removed (name check)"
            if (applied and action in ("delete", "remove"))
            else ("present in host (name check)" if applied else "missing from host")
        )
        evidence.append(
            {"kind": kind, "name": label, "index": index, "action": action, "present": applied, "detail": detail}
        )
        (present if applied else missing).append(label)
    if not missing:
        status = "applied"
    elif not present:
        status = "not_applied"
    else:
        status = "partial"
    entry["status"] = "applied" if status == "applied" else "failed"
    entry["needs_reconcile"] = False
    return _success(
        "etabs_reconcile_operation",
        {
            "op_id": op_id,
            "status": status,
            "planned_count": len(entry["planned_items"]),
            "present_count": len(present),
            "missing_count": len(missing),
        },
        {
            "op_id": op_id,
            "status": status,
            "tool": entry["tool"],
            "planned_count": len(entry["planned_items"]),
            "present_items": present,
            "missing_items": missing,
            "evidence": evidence,
            "journal_status": entry["status"],
        },
    )


OPEN_SUFFIXES = (".edb", ".e2k", ".$et")


def _open_model(args: dict[str, Any]) -> dict[str, Any]:
    """Open a model file; refused on an attached host with a model already open."""
    _require_verified()
    if STATE.model_open and STATE.attached:
        raise FakeError(
            "PRECONDITION_FAILED",
            "Refusing to replace or close an attached ETABS instance model.",
            precondition="host_owned",
            hint="Relaunch with --host-mode launch or pass --allow-replace-model explicitly.",
        )
    path = str(args["path"])
    if Path(path).suffix.lower() not in OPEN_SUFFIXES:
        raise FakeError(
            "INVALID_ARGUMENT",
            f"Model file {path!r} has unsupported extension {Path(path).suffix.lower()!r}; use .EDB, .e2k or .$et.",
        )
    if args.get("save_as") is not None and not str(args["save_as"]).lower().endswith(".edb"):
        raise FakeError("INVALID_ARGUMENT", f"save_as {args['save_as']!r} must be a .EDB path.")
    if not args.get("dry_run") and not Path(path).is_file():
        raise FakeError("NOT_FOUND", f"Model file {path!r} does not exist on disk.")
    op_id = str(args.get("op_id") or f"op_open_{STATE.mint_id().replace('mdl_fake', '')}")
    planned = [{"kind": "model", "name": path, "index": 0, "action": "open"}]
    inputs = _canon_inputs(args)
    dry_run = bool(args.get("dry_run", False))
    if dry_run:
        return _dry_run_envelope("etabs_open_model", op_id, planned, _plan_counts(planned))
    replayed = _journal_begin(op_id, "etabs_open_model", inputs, planned)
    if replayed is not None:
        return replayed
    STATE.model_open = True
    STATE.model_path = path
    if args.get("save_as") is not None:
        Path(str(args["save_as"])).parent.mkdir(parents=True, exist_ok=True)
        Path(str(args["save_as"])).touch()
        STATE.model_path = str(args["save_as"])
    STATE.model_id = STATE.mint_id()
    STATE.model_revision = 0
    STATE.derived_from = None
    STATE.dirty = False
    STATE.locked = False
    STATE.has_results = False
    STATE.analysis_current = False
    entry = {"kind": "model", "path": STATE.model_path}
    change_set = {
        "created": [],
        "modified": [entry],
        "deleted": [],
        "added": [],
        "removed": [],
        "dry_run": False,
        "model_revision": STATE.model_revision,
        "read_back": [{"path": STATE.model_path}],
    }
    env = _write_envelope("etabs_open_model", op_id, change_set)
    _journal_complete(op_id, status="applied", result=env)
    return env


def _save_model(args: dict[str, Any]) -> dict[str, Any]:
    """Save with confirm and the externally changed file conflict."""
    if not args.get("confirm"):
        raise FakeError(
            "CONFIRMATION_REQUIRED",
            "Overwriting the model file on disk requires confirm=true.",
            hint="Pass confirm=true after reviewing (or dry_run=true to preview).",
        )
    _require_open()
    _require_saved()
    _require_verified()
    op_id = str(args["op_id"])
    inputs = _canon_inputs(args)
    dry_run = bool(args.get("dry_run", False))
    if dry_run:
        warns: list[dict[str, Any]] = []
        if STATE.has_results:
            warns.append(
                {
                    "code": "HOST_WARNING",
                    "message": "Saving after analysis may clear analysis results in ETABS.",
                }
            )
        return _success(
            "etabs_save_model",
            {"op_id": op_id, "dry_run": True, "saved_to": STATE.model_path, "has_results": STATE.has_results},
            {"op_id": op_id, "dry_run": True, "saved_to": STATE.model_path, "results_survived": STATE.has_results},
            warnings=warns,
        )
    replayed = _journal_begin(
        op_id,
        "etabs_save_model",
        inputs,
        [{"kind": "model", "name": STATE.model_path or "", "index": 0, "action": "save"}],
    )
    if replayed is not None:
        return replayed
    if STATE.pop_fault("etabs_save_model", {"conflict_on_save"}) is not None:
        _journal_complete(op_id, status="failed", result=None)
        raise FakeError(
            "CONFLICT",
            f"File {STATE.model_path!r} changed on disk since last server read or save.",
            hint="Re-open or use etabs_save_model_as to avoid overwriting external edits.",
        )
    saved = STATE.model_path or ""
    if Path(saved).is_file():
        with Path(saved).open("ab") as handle:
            handle.write(b"\n")
    STATE.model_revision += 1
    STATE.dirty = False
    survived = STATE.has_results
    env = _success(
        "etabs_save_model",
        {"op_id": op_id, "dry_run": False, "saved_to": saved, "results_survived": survived, "backup_path": None},
        {
            "op_id": op_id,
            "dry_run": False,
            "saved_to": saved,
            "results_survived": survived,
            "backup_path": None,
            "model_revision": STATE.model_revision,
        },
    )
    _journal_complete(op_id, status="applied", result=env)
    return env


def _save_model_as(args: dict[str, Any]) -> dict[str, Any]:
    """Save to a new path, minting a new model id with derived_from lineage."""
    dest = str(args["path"])
    if Path(dest).exists() and not args.get("confirm"):
        raise FakeError(
            "CONFIRMATION_REQUIRED",
            f"Destination {dest!r} already exists; overwriting requires confirm=true.",
            hint="Pass confirm=true or choose a new file path.",
        )
    _require_open()
    _require_verified()
    op_id = str(args.get("op_id") or f"op_saveas_{STATE.mint_id().replace('mdl_fake', '')}")
    inputs = _canon_inputs(args)
    dry_run = bool(args.get("dry_run", False))
    orig_id = STATE.model_id or f"mdl_fake{0:04d}"
    if dry_run:
        return _success(
            "etabs_save_model_as",
            {"op_id": op_id, "dry_run": True, "saved_to": dest},
            {"op_id": op_id, "dry_run": True, "saved_to": dest, "derived_from": orig_id},
        )
    replayed = _journal_begin(
        op_id, "etabs_save_model_as", inputs, [{"kind": "model", "name": dest, "index": 0, "action": "save_as"}]
    )
    if replayed is not None:
        return replayed
    Path(dest).parent.mkdir(parents=True, exist_ok=True)
    Path(dest).touch()
    survived = STATE.has_results
    new_id = STATE.mint_id()
    STATE.model_path = dest
    STATE.model_id = new_id
    STATE.model_revision = 0
    STATE.derived_from = orig_id
    STATE.dirty = False
    env = _success(
        "etabs_save_model_as",
        {
            "op_id": op_id,
            "dry_run": False,
            "saved_to": dest,
            "model_id": new_id,
            "derived_from": orig_id,
            "results_survived": survived,
        },
        {
            "op_id": op_id,
            "dry_run": False,
            "saved_to": dest,
            "model_id": new_id,
            "derived_from": orig_id,
            "results_survived": survived,
        },
    )
    _journal_complete(op_id, status="applied", result=env)
    return env


def _case_status_rows() -> list[dict[str, Any]]:
    """One status row per load case (Finished when analyzed, else NotRun)."""
    rows = []
    for case in STATE.load_cases:
        name = str(case["name"])
        if STATE.has_results and STATE.case_status.get(name) is None:
            rows.append({"case": name, "status_code": 4, "status_label": "Finished"})
        elif name in STATE.case_status:
            code, label = STATE.case_status[name]
            rows.append({"case": name, "status_code": code, "status_label": label})
        else:
            rows.append({"case": name, "status_code": 1, "status_label": "NotRun"})
    return rows


def _set_run_cases(args: dict[str, Any]) -> dict[str, Any]:
    """Set run flags on analysis load cases."""
    cases = list(args.get("cases", []))
    if not args.get("all_cases") and not cases:
        raise FakeError("INVALID_ARGUMENT", "Provide non-empty `cases` or set `all_cases=true`.")
    op_id = str(args.get("op_id") or f"op_an{STATE.mint_id().replace('mdl_fake', '')}")
    planned = [
        {"kind": "load_case", "name": ("*" if args.get("all_cases") else c), "index": i, "action": "modify"}
        for i, c in enumerate(cases if not args.get("all_cases") else ["*"])
    ]

    def _apply() -> list[dict[str, Any]]:
        known = {c["name"] for c in STATE.load_cases}
        targets = list(known) if args.get("all_cases") else cases
        for name in targets:
            if name not in known:
                raise FakeError("NOT_FOUND", f"No load case named {name}.")
            STATE.run_flags[name] = bool(args.get("run", True))
        return _case_status_rows()

    read_back_holder: list[dict[str, Any]] = []

    def _apply_and_capture() -> list[dict[str, Any]]:
        read_back_holder.extend(_apply())
        return [
            {"kind": "load_case", "name": ("*" if args.get("all_cases") else c), "run": bool(args.get("run", True))}
            for c in (["*"] if args.get("all_cases") else cases)
        ]

    env = _execute_write(
        "etabs_set_run_cases",
        args,
        op_id=op_id,
        planned=planned,
        preconditions=("open", "verified"),
        apply=_apply_and_capture,
    )
    if not args.get("dry_run"):
        env["data"]["change_set"]["read_back"] = read_back_holder
    return env


def _run_analysis(args: dict[str, Any]) -> dict[str, Any]:
    """Run analysis: save first (saved_to journaled), then lock the model."""
    _require_open()
    _require_saved()
    _require_ascii()
    _require_verified()
    if args.get("dry_run"):
        op_id = str(args.get("op_id") or "")
        return _success(
            "etabs_run_analysis",
            {
                "started": False,
                "completed": False,
                "wait": bool(args.get("wait", True)),
                "dry_run": True,
                "saved_to": STATE.model_path,
            },
            {
                "started": False,
                "completed": False,
                "wait": bool(args.get("wait", True)),
                "saved_to": STATE.model_path,
                "dry_run": True,
                "op_id": args.get("op_id"),
                "cases": [],
            },
        )
    if not args.get("confirm_save"):
        raise FakeError(
            "INVALID_ARGUMENT",
            "etabs_run_analysis saves the model file on disk (File.Save) before running; "
            "pass confirm_save=true to authorize saving the model.",
            hint="Pass confirm_save=true after authorizing saving the model file.",
        )
    op_id = str(args.get("op_id") or f"op_run_{STATE.mint_id().replace('mdl_fake', '')}")
    inputs = _canon_inputs(args)
    if not bool(args.get("wait", True)):
        return _success(
            "etabs_run_analysis",
            {"started": True, "completed": False, "wait": False, "saved_to": STATE.model_path},
            {
                "started": True,
                "completed": False,
                "wait": False,
                "saved_to": STATE.model_path,
                "dry_run": False,
                "op_id": args.get("op_id"),
                "cases": [],
            },
        )
    planned = [{"kind": "analysis", "name": "run", "index": 0, "action": "run"}]
    replayed = _journal_begin(op_id, "etabs_run_analysis", inputs, planned)
    if replayed is not None:
        return replayed
    STATE.locked = True
    STATE.has_results = True
    STATE.analysis_current = True
    STATE.dirty = False
    STATE.model_revision += 1
    cases = _case_status_rows()
    for row in cases:
        if row["status_code"] != 4:
            row["status_code"] = 4
            row["status_label"] = "Finished"
    unfinished = sorted({row["case"] for row in cases if row["status_code"] != 4})
    warns: list[dict[str, Any]] = []
    if unfinished:
        warns.append(
            {
                "code": "HOST_WARNING",
                "message": "Analysis finished with case(s) that did not finish: "
                + ", ".join(unfinished)
                + ". Results for those cases are unavailable; "
                "re-run them with etabs_run_analysis if needed.",
            }
        )
    change_set = {
        "created": [],
        "modified": [{"kind": "analysis", "name": "run", "saved_to": STATE.model_path}],
        "deleted": [],
        "added": [],
        "removed": [],
        "dry_run": False,
        "model_revision": STATE.model_revision,
        "read_back": cases,
    }
    env = _success(
        "etabs_run_analysis",
        {"started": True, "completed": True, "wait": True, "saved_to": STATE.model_path, "case_count": len(cases)},
        {
            "started": True,
            "completed": True,
            "wait": True,
            "saved_to": STATE.model_path,
            "dry_run": False,
            "op_id": args.get("op_id"),
            "cases": cases,
            "change_set": change_set,
        },
        warnings=warns,
    )
    _journal_complete(op_id, status="applied", result=env)
    return env


def _analysis_status(args: dict[str, Any]) -> dict[str, Any]:
    """Run status per load case with the lock and results flags."""
    _require_open()
    del args
    cases = _case_status_rows()
    return _success(
        "etabs_get_analysis_status",
        {"running": False, "has_results": STATE.has_results, "locked": STATE.locked, "case_count": len(cases)},
        {"running": False, "has_results": STATE.has_results, "locked": STATE.locked, "cases": cases},
    )


def _delete_analysis_results(args: dict[str, Any]) -> dict[str, Any]:
    """Delete results and unlock (confirm=true; the only unlock path)."""
    op_id = str(args.get("op_id") or f"op_an_{STATE.mint_id().replace('mdl_fake', '')}")
    target = "*" if args.get("all_cases", True) or not args.get("case") else str(args["case"])
    planned = [{"kind": "analysis_results", "name": target, "index": 0, "action": "delete"}]

    def _apply() -> list[dict[str, Any]]:
        STATE.locked = False
        STATE.has_results = False
        STATE.analysis_current = False
        return [{"case": target, "locked": STATE.locked, "has_results": STATE.has_results}]

    return _execute_write(
        "etabs_delete_analysis_results",
        args,
        op_id=op_id,
        planned=planned,
        preconditions=("open", "verified"),
        destructive=True,
        apply=_apply,
    )


def _results_base(tool: str, args: dict[str, Any]) -> dict[str, Any]:
    """The results reads: current analysis, a selected case or combo, paged rows."""
    _require_open()
    _require_current()
    offset, limit = _check_paging(args)
    if tool != "etabs_get_modal_results" and not args.get("cases") and not args.get("combos"):
        raise FakeError(
            "INVALID_ARGUMENT",
            f"{tool} requires at least one load case or load combination: pass cases=[...] and/or combos=[...].",
            hint="List load cases with etabs_list_load_cases and load combinations with etabs_list_load_combinations.",
        )
    rows = [dict(row) for row in STATE.results.get(tool, [])]
    if tool == "etabs_get_modal_results":
        wanted = set(args.get("cases", []))
        periods = [r for r in STATE.modal_periods if not wanted or r.get("load_case") in wanted]
        part = [r for r in STATE.modal_participation if not wanted or r.get("load_case") in wanted]
        p_page = periods[offset : offset + limit]
        m_page = part[offset : offset + limit]
        total = max(len(periods), len(part))
        return _success(
            tool,
            {
                "period_count": len(p_page),
                "participation_count": len(m_page),
                "offset": offset,
                "limit": limit,
                "total": total,
            },
            {"periods": p_page, "participation": m_page},
        )
    summary, page = _paged(rows, offset, limit)
    extra: dict[str, Any] = {}
    if tool == "etabs_get_base_reactions":
        extra = {"centroid": dict(STATE.base_centroid)}
    return _success(tool, summary, {"items": page, **extra})


def _run_design(args: dict[str, Any]) -> dict[str, Any]:
    """Run a host design kind on a locked or unlocked model with current results."""
    _require_open()
    _require_current()
    _require_verified()
    kind = str(args["kind"])
    if args.get("dry_run"):
        return _success(
            "etabs_run_design",
            {"kind": kind, "started": False, "completed": False, "wait": bool(args.get("wait", True)), "dry_run": True},
            {
                "kind": kind,
                "started": False,
                "completed": False,
                "wait": bool(args.get("wait", True)),
                "dry_run": True,
                "op_id": args.get("op_id"),
            },
        )
    op_id = str(args.get("op_id") or f"op_design_{STATE.mint_id().replace('mdl_fake', '')}")
    inputs = _canon_inputs(args)
    if not args.get("dry_run"):
        replayed = _journal_begin(
            op_id, "etabs_run_design", inputs, [{"kind": "design", "name": kind, "index": 0, "action": "run"}]
        )
        if replayed is not None:
            return replayed
    if not bool(args.get("wait", True)):
        return _success(
            "etabs_run_design",
            {"kind": kind, "started": True, "completed": False, "wait": False},
            {
                "kind": kind,
                "started": True,
                "completed": False,
                "wait": False,
                "dry_run": False,
                "op_id": args.get("op_id"),
            },
        )
    STATE.designed.add(kind)
    env = _success(
        "etabs_run_design",
        {"kind": kind, "started": True, "completed": True, "wait": bool(args.get("wait", True))},
        {
            "kind": kind,
            "started": True,
            "completed": True,
            "wait": bool(args.get("wait", True)),
            "dry_run": False,
            "op_id": args.get("op_id"),
        },
    )
    _journal_complete(op_id, status="applied", result=env)
    return env


def _design_results(tool: str, args: dict[str, Any]) -> dict[str, Any]:
    """Host design rows tagged source host, never a verdict (the sanitize rule)."""
    _require_open()
    _require_current()
    offset, limit = _check_paging(args)
    if tool == "etabs_get_design_results":
        kind = str(args["kind"])
        rows = [dict(row) for row in STATE.design_results.get(kind, [])]
        frame = args.get("frame")
        section = args.get("section")
        combo = args.get("combo")
        rows = [
            r
            for r in rows
            if (frame is None or r.get("frame") == frame or r.get("name") == frame)
            and (section is None or r.get("section") == section)
            and (
                combo is None
                or r.get("combo") == combo
                or r.get("top_combo") == combo
                or r.get("bot_combo") == combo
                or r.get("shear_combo") == combo
            )
        ]
        extra_summary: dict[str, Any] = {"kind": kind}
        extra_data: dict[str, Any] = {"kind": kind}
    elif tool == "etabs_get_shear_wall_design_results":
        rows = [dict(row) for row in STATE.design_results.get("shear_wall", [])]
        rows = [
            r
            for r in rows
            if (args.get("name") is None or r.get("name") == args.get("name") or r.get("pier") == args.get("name"))
            and (args.get("pier") is None or r.get("pier") == args.get("pier"))
            and (args.get("story") is None or r.get("story") == args.get("story"))
        ]
        extra_summary = {}
        extra_data = {}
    else:
        rows = [dict(row) for row in STATE.design_results.get("slab", [])]
        rows = [
            r
            for r in rows
            if (args.get("name") is None or r.get("name") == args.get("name") or r.get("strip") == args.get("name"))
            and (args.get("strip") is None or r.get("strip") == args.get("strip"))
            and (args.get("story") is None or r.get("story") == args.get("story"))
        ]
        extra_summary = {}
        extra_data = {}
    cleaned = []
    for row in rows:
        cleaned.append({k: v for k, v in row.items() if k.lower() not in _BANNED_VERDICT_KEYS} | {"source": "host"})
    summary, page = _paged(cleaned, offset, limit)
    summary = {**summary, "source": "host", **extra_summary}
    return _success(tool, summary, {"source": "host", "items": page, **extra_data}, complete=not summary["truncated"])


def _list_design_combinations(args: dict[str, Any]) -> dict[str, Any]:
    """Strength design combinations per kind (the fake serves both; EG-1 stays live-only)."""
    _require_open()
    kind = str(args["kind"])
    items = list(STATE.design_combos.get(kind, []))
    return _success(
        "etabs_list_design_combinations",
        {"kind": kind, "count": len(items)},
        {"kind": kind, "items": items, "combos": items},
    )


def _computed_tables() -> dict[str, dict[str, Any]]:
    """Database tables derived live from the model, beside the seeded raw tables."""
    patterns = {
        "columns": ["Name", "Type", "SelfWtMultpl"],
        "rows": [[p["name"], p["type"], str(p["self_weight"])] for p in STATE.load_patterns],
    }
    combos = {
        "columns": ["Name", "Type"],
        "rows": [[c["name"], c["type"]] for c in STATE.load_combos],
    }
    restraints = {
        "columns": ["Story", "Label", "UniqueName", "UX", "UY", "UZ", "RX", "RY", "RZ"],
        "rows": [
            [
                j.get("story", ""),
                j.get("label", ""),
                j["name"],
                *["Yes" if v else "" for v in j.get("restraint", [False] * 6)],
            ]
            for j in STATE.joints
        ],
    }
    return {
        "Load Pattern Definitions": {"title": "Load Pattern Definitions", "import_type": 1, **patterns},
        "Load Combination Definitions": {"title": "Load Combination Definitions", "import_type": 1, **combos},
        "Joint Assignments - Restraints": {"title": "Joint Assignments - Restraints", "import_type": 0, **restraints},
    }


def _all_tables() -> dict[str, dict[str, Any]]:
    return {**_computed_tables(), **STATE.tables}


def _list_tables(args: dict[str, Any]) -> dict[str, Any]:
    """List database tables with the documented filters and paging."""
    _require_open()
    offset, limit = _check_paging(args)
    items = [
        {
            "key": key,
            "title": table.get("title", key),
            "import_type": int(table.get("import_type", 0)),
            "importable": int(table.get("import_type", 0)) > 0,
            "is_empty": not table.get("rows"),
        }
        for key, table in sorted(_all_tables().items())
        if (args.get("name_prefix") is None or key.startswith(str(args["name_prefix"])))
        and (not args.get("importable_only") or int(table.get("import_type", 0)) > 0)
        and (not args.get("non_empty_only") or table.get("rows"))
    ]
    summary, page = _paged(items, offset, limit)
    return _success("etabs_list_tables", summary, {"items": page})


def _get_table_fields(args: dict[str, Any]) -> dict[str, Any]:
    """Field metadata for one database table (NOT_FOUND for an unknown key)."""
    _require_open()
    table_name = str(args["table"])
    table = _all_tables().get(table_name)
    if table is None:
        raise FakeError("NOT_FOUND", f"Unknown table {table_name!r}.")
    fields = table.get("fields")
    if fields is None:
        fields = [{"key": column, "units": ""} for column in table.get("columns", [])]
    return _success(
        "etabs_get_table_fields",
        {"table": table_name, "version": "1", "field_count": len(fields)},
        {"table": table_name, "version": "1", "fields": fields},
    )


_READ_TABLE_FILTERS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("load_case", "output case", ("outputcase", "case", "loadcase", "loadcasename")),
    ("load_combo", "output combination", ("outputcombo", "combo", "loadcombo", "combination", "loadcombination")),
    ("story", "story", ("story",)),
    ("object_label", "object label", ("label", "objectlabel", "objlabel", "object")),
)  # the real server's `_ROW_FILTER_COLUMNS` (tools/tables.py), mirrored for lane 9


def _read_table(args: dict[str, Any]) -> dict[str, Any]:
    """Read a database table with paging, projection and row filtering."""
    _require_open()
    offset, limit = _check_paging(args)
    table_name = str(args["table"])
    table = _all_tables().get(table_name)
    if table is None:
        raise FakeError("NOT_FOUND", f"Unknown table {table_name!r}.")
    columns = list(table.get("columns", []))
    rows = [list(row) for row in table.get("rows", [])]
    if args.get("fields"):
        wanted = [str(f) for f in args["fields"]]
        indexes = [columns.index(f) for f in wanted if f in columns]
        columns = [columns[i] for i in indexes]
        rows = [[row[i] if i < len(row) else "" for i in indexes] for row in rows]
    if args.get("row_filter"):
        want_map = {str(k): str(v) for k, v in dict(args["row_filter"]).items()}
        want_idx = {k: columns.index(k) for k in want_map if k in columns}
        rows = [
            row
            for row in rows
            if all(
                (row[i] if i < len(row) else "") == v for k, v in want_map.items() if (i := want_idx.get(k)) is not None
            )
        ]
    if args.get("group"):
        group = str(args["group"])
        if "Group" in columns:
            index = columns.index("Group")
            rows = [row for row in rows if (row[index] if index < len(row) else "") == group]
        else:
            rows = []
    # Lane 9 server-side filters (real `_ROW_FILTER_COLUMNS`): a named filter whose column the table lacks
    # is INVALID_ARGUMENT; matching is stripped and case-insensitive.
    for name, label, candidates in _READ_TABLE_FILTERS:
        filter_value = args.get(name)
        if filter_value is None:
            continue
        lowered = [c.strip().lower() for c in columns]
        filter_index = next((lowered.index(c) for c in candidates if c in lowered), None)
        if filter_index is None:
            raise FakeError(
                "INVALID_ARGUMENT",
                f"Table {table_name!r} has no {label} column to filter {name}={filter_value!r}; "
                f"available columns: {columns}.",
                hint="Omit the filter or request the full table without field projection.",
            )
        target = str(filter_value).strip().lower()
        rows = [
            row for row in rows if str(row[filter_index] if filter_index < len(row) else "").strip().lower() == target
        ]
    fields = table.get("fields")
    if fields is None:
        column_units: dict[str, str] | None = dict.fromkeys(columns, "")
    else:
        by_key = {str(f.get("key")): str(f.get("units", "")) for f in fields}
        column_units = {c: by_key.get(c, "") for c in columns}
    page = rows[offset : offset + limit]
    summary: dict[str, Any] = {
        "table": table_name,
        "count": len(page),
        "offset": offset,
        "limit": limit,
        "total": len(rows),
        "truncated": (offset + len(page)) < len(rows),
        "units": STATE.units,
    }
    payload: dict[str, Any] = {
        "table": table_name,
        "columns": columns,
        "rows": page,
        "record_count": len(rows),
        "units": STATE.units,
        "column_units": column_units,
    }
    if args.get("convert_to_si"):
        # The fake's cells are already stored in boundary units, so conversion is the identity here;
        # the markers match the real reply's converted shape.
        summary["converted_to_si"] = True
        payload["converted_to_si"] = True
    return _success("etabs_read_table", summary, payload)


def _define_frame_sections(args: dict[str, Any]) -> dict[str, Any]:
    """Define frame sections; only Rectangular and Circle are served (V-04)."""
    op_id = str(args["op_id"])
    items = list(args.get("items", []))
    for index, item in enumerate(items):
        shape = str(item.get("shape", ""))
        if shape == "Rectangular" and (item.get("d_mm") is None or item.get("b_mm") is None):
            raise FakeError("INVALID_ARGUMENT", f"Item[{index}]: Rectangular shape requires d_mm and b_mm.")
        if shape == "Circle" and item.get("diameter_mm") is None:
            raise FakeError("INVALID_ARGUMENT", f"Item[{index}]: Circle shape requires diameter_mm.")
        if shape == "Pipe" and (item.get("diameter_mm") is None or item.get("wall_thickness_mm") is None):
            raise FakeError(
                "INVALID_ARGUMENT", f"Item[{index}]: Pipe shape requires diameter_mm and wall_thickness_mm."
            )
        if shape not in ("Rectangular", "Circle"):
            raise FakeError(
                "NOT_SUPPORTED_BY_VERSION",
                f"Frame section shape {shape!r} has no verified setter yet (V-04).",
                hint="Use shape='Rectangular' or 'Circle' until V-04 is verified.",
            )
    planned = [
        {"kind": "frame_section", "name": str(it.get("name", "")), "index": i, "action": "create"}
        for i, it in enumerate(items)
    ]

    def _apply() -> list[dict[str, Any]]:
        for item in items:
            dims = {k[:-3]: from_b(float(v), "mm") for k, v in item.items() if k.endswith("_mm") and v is not None}
            row = {
                "name": str(item["name"]),
                "type": str(item["shape"]),
                "material": str(item.get("material", "")),
                "dims": dims,
            }
            STATE.frame_sections = [s for s in STATE.frame_sections if s["name"] != row["name"]]
            STATE.frame_sections.append(row)
        return [
            {
                "name": s["name"],
                "shape": s["type"],
                "material": s["material"],
                **{f"{k}_mm": to_b(float(v), "mm") for k, v in s["dims"].items()},
            }
            for s in STATE.frame_sections
            if s["name"] in {str(i["name"]) for i in items}
        ]

    return _execute_write("etabs_define_frame_sections", args, op_id=op_id, planned=planned, apply=_apply)


def _define_area_sections(args: dict[str, Any]) -> dict[str, Any]:
    """Define slab or wall area sections; Deck and ribbed geometry answer NOT_SUPPORTED."""
    op_id = str(args["op_id"])
    items = list(args.get("items", []))
    for item in items:
        if str(item.get("section_kind", "")) not in ("Slab", "Wall"):
            raise FakeError(
                "NOT_SUPPORTED_BY_VERSION",
                f"Area section type {item.get('section_kind')!r} has no verified setter yet (V-04/V-16).",
                hint="Use section_kind='Slab' or 'Wall' until V-04/V-16 is verified.",
            )
    planned = [
        {"kind": "area_section", "name": str(it.get("name", "")), "index": i, "action": "create"}
        for i, it in enumerate(items)
    ]

    def _apply() -> list[dict[str, Any]]:
        for item in items:
            row = {
                "name": str(item["name"]),
                "type": str(item["section_kind"]),
                "material": str(item.get("material", "")),
                "thickness": from_b(float(item.get("thickness_mm", 0.0)), "mm"),
                "shell_type": str(item.get("shell_type", "")),
            }
            STATE.area_sections = [s for s in STATE.area_sections if s["name"] != row["name"]]
            STATE.area_sections.append(row)
        return [
            {
                "name": s["name"],
                "type": s["type"],
                "material": s["material"],
                "thickness_mm": to_b(float(s["thickness"]), "mm"),
            }
            for s in STATE.area_sections
            if s["name"] in {str(i["name"]) for i in items}
        ]

    return _execute_write("etabs_define_area_sections", args, op_id=op_id, planned=planned, apply=_apply)


# N-1 required-explicit wire fields per material type (the real server's
# `host/port.py` MATERIAL_REQUIRED_PARAMS, named by their wire fields) plus the
# always-required thermal coefficient, checked after the per-type set.
_MATERIAL_REQUIRED: dict[str, tuple[str, ...]] = {
    "Concrete": (
        "fc_MPa",
        "is_lightweight",
        "fcs_factor",
        "ss_type",
        "sshys_type",
        "strain_at_fc_ratio",
        "strain_ultimate_ratio",
        "friction_angle_deg",
    ),
    "Steel": (
        "fy_MPa",
        "fu_MPa",
        "efy_MPa",
        "efu_MPa",
        "ss_type",
        "sshys_type",
        "strain_hardening_ratio",
        "strain_at_max_stress_ratio",
        "strain_rupture_ratio",
    ),
    "Rebar": (
        "fy_MPa",
        "fu_MPa",
        "efy_MPa",
        "efu_MPa",
        "ss_type",
        "sshys_type",
        "strain_hardening_ratio",
        "strain_ultimate_ratio",
        "use_caltrans_ss_defaults",
    ),
}


def _validate_materials(items: list[dict[str, Any]]) -> None:
    """Refuse an item missing an explicit engineering value, naming the first gap (N-1)."""
    for item in items:
        material_type = str(item.get("material_type", ""))
        for field in _MATERIAL_REQUIRED.get(material_type, ()):
            if item.get(field) is None:
                raise FakeError(
                    "INVALID_ARGUMENT",
                    f"Material {item.get('name')!r} ({material_type}) requires explicit "
                    f"{field!r}; refusing to invent it.",
                )
        if item.get("thermal_expansion") is None:
            raise FakeError(
                "INVALID_ARGUMENT",
                f"Material {item.get('name')!r} ({material_type}) requires explicit "
                "'thermal_expansion' (SetMPIsotropic A); refusing to invent it.",
            )


def _define_materials(args: dict[str, Any]) -> dict[str, Any]:
    """Define materials with typed stiffness and strength (R-1 omissions warn on read-back)."""
    op_id = str(args["op_id"])
    items = list(args.get("items", []))
    planned = [
        {"kind": "material", "name": str(it.get("name", "")), "index": i, "action": "create"}
        for i, it in enumerate(items)
    ]

    def _apply() -> None:
        for item in items:
            row: dict[str, Any] = {"name": str(item["name"]), "type": str(item.get("material_type", "Other"))}
            for boundary, canon, unit in (
                ("e_MPa", "e", "MPa"),
                ("poisson_ratio", "poisson", "ratio"),
                ("unit_weight_kN_m3", "unit_weight", "kN_m3"),
                ("fy_MPa", "fy", "MPa"),
                ("fu_MPa", "fu", "MPa"),
                ("fc_MPa", "fc", "MPa"),
            ):
                if item.get(boundary) is not None:
                    row[canon] = from_b(float(item[boundary]), unit)
            STATE.materials = [m for m in STATE.materials if m["name"] != row["name"]]
            STATE.materials.append(row)

    def _apply_and_read() -> list[dict[str, Any]]:
        _apply()
        wanted = {str(i["name"]) for i in items}
        return [_material_entry(m)[0] for m in STATE.materials if m["name"] in wanted]

    env = _execute_write(
        "etabs_define_materials",
        args,
        op_id=op_id,
        planned=planned,
        apply=_apply_and_read,
        validate=lambda: _validate_materials(items),
    )
    if not args.get("dry_run"):
        missing = [e.get("name", "?") for e in env["data"]["change_set"]["read_back"] if "e_MPa" not in e]
        if missing:
            env["warnings"].append(
                {
                    "code": "HOST_WARNING",
                    "message": f"{len(missing)} defined material(s) could not be read from "
                    "the host (a PropMaterial getter failed); omitting those "
                    "values from read_back instead of reporting an unread 0.",
                }
            )
    return env


def _define_reinforcement(args: dict[str, Any]) -> dict[str, Any]:
    """Define concrete beam/column reinforcement (missing values are never defaulted)."""
    op_id = str(args["op_id"])
    items = list(args.get("items", []))
    beam_fields = (
        "top_cover_mm",
        "bot_cover_mm",
        "top_i_area_mm2",
        "top_j_area_mm2",
        "bot_i_area_mm2",
        "bot_j_area_mm2",
        "rebar_mat_long",
        "rebar_mat_conf",
    )
    column_common = (
        "cover_mm",
        "reinf_config",
        "is_spiral",
        "is_designed",
        "bar_size_long",
        "bar_size_corn",
        "bar_size_conf",
        "spacing_conf_mm",
        "rebar_mat_long",
        "rebar_mat_conf",
    )
    for index, item in enumerate(items):
        if item.get("design_type") == "beam":
            fields: tuple[str, ...] = beam_fields
        elif item.get("reinf_config") == "Circular":
            fields = (*column_common, "num_bars_circ")
        else:
            fields = (*column_common, "num_bars_3dir", "num_bars_2dir")
        for field in fields:
            if item.get(field) is None:
                raise FakeError(
                    "INVALID_ARGUMENT",
                    f"Item[{index}] ({item.get('design_type')}) requires {field}.",
                    hint="Missing reinforcement values are never filled with defaults.",
                )
    planned = [
        {"kind": "frame_reinforcement", "name": str(it.get("section_name", "")), "index": i, "action": "create"}
        for i, it in enumerate(items)
    ]

    def _apply() -> list[dict[str, Any]]:
        for item in items:
            STATE.frame_reinforcement[str(item["section_name"])] = dict(item)
        return [dict(STATE.frame_reinforcement[str(it["section_name"])]) for it in items]

    return _execute_write("etabs_define_frame_section_reinforcement", args, op_id=op_id, planned=planned, apply=_apply)


def _define_load_patterns(args: dict[str, Any]) -> dict[str, Any]:
    """Create or update load patterns (full-row writes, OQ-G8)."""
    op_id = str(args["op_id"])
    items = list(args.get("items", []))
    planned = [
        {"kind": "load_pattern", "name": str(it.get("name", "")), "index": i, "action": "create"}
        for i, it in enumerate(items)
    ]

    def _apply() -> list[dict[str, Any]]:
        for item in items:
            row = {
                "name": str(item["name"]),
                "type": str(item.get("pattern_type", "")),
                "self_weight": float(item.get("self_weight_ratio", 0.0)),
            }
            STATE.load_patterns = [p for p in STATE.load_patterns if p["name"] != row["name"]]
            STATE.load_patterns.append(row)
        wanted = {str(i["name"]) for i in items}
        return [
            {"name": p["name"], "type": p["type"], "self_weight": p["self_weight"]}
            for p in STATE.load_patterns
            if p["name"] in wanted
        ]

    return _execute_write("etabs_define_load_patterns", args, op_id=op_id, planned=planned, apply=_apply)


def _define_load_combinations(args: dict[str, Any]) -> dict[str, Any]:
    """Add or replace load combinations (replace is not atomic)."""
    op_id = str(args["op_id"])
    items = list(args.get("items", []))
    planned = [
        {"kind": "load_combination", "name": str(it.get("name", "")), "index": i, "action": "create"}
        for i, it in enumerate(items)
    ]

    def _apply() -> list[dict[str, Any]]:
        for item in items:
            row = {
                "name": str(item["name"]),
                "type": str(item.get("combo_type", "")),
                "items": [dict(c) for c in item.get("components", [])],
            }
            STATE.load_combos = [c for c in STATE.load_combos if c["name"] != row["name"]]
            STATE.load_combos.append(row)
        return [dict(c) for c in STATE.load_combos if c["name"] in {str(i["name"]) for i in items}]

    return _execute_write("etabs_define_load_combinations", args, op_id=op_id, planned=planned, apply=_apply)


def _define_auto(args: dict[str, Any], tool: str, kind: str) -> dict[str, Any]:
    """Define auto seismic or wind patterns (full-row table writes)."""
    op_id = str(args["op_id"])
    items = list(args.get("items", []))
    planned = [
        {"kind": kind, "name": str(it.get("name", "")), "index": i, "action": "create"} for i, it in enumerate(items)
    ]

    def _apply() -> list[dict[str, Any]]:
        store = STATE.auto_seismic if kind == "auto_seismic" else STATE.auto_wind
        for item in items:
            store[str(item["name"])] = dict(item)
        return [dict(store[str(it["name"])]) for it in items]

    return _execute_write(tool, args, op_id=op_id, planned=planned, apply=_apply)


def _define_mass_source(args: dict[str, Any]) -> dict[str, Any]:
    """Define the mass source (an empty definition list leaves MASS_SOURCE_MISSING)."""
    op_id = str(args["op_id"])
    items = list(args.get("items", []))
    planned = [
        {"kind": "mass_source", "name": str(it.get("name", "")), "index": i, "action": "create"}
        for i, it in enumerate(items)
    ]

    def _apply() -> list[dict[str, Any]]:
        STATE.mass_sources = [str(it["name"]) for it in items]
        STATE.mass_source_defs = {str(it["name"]): dict(it) for it in items}
        return [dict(it) for it in items]

    return _execute_write("etabs_define_mass_source", args, op_id=op_id, planned=planned, apply=_apply)


def _resolve_target(object_type: str, item: dict[str, Any]) -> str:
    """Resolve an assign/move/delete item to a unique name (NOT_FOUND when unknown)."""
    name = item.get("name")
    label_ref = item.get("label_ref")
    if (name is None or not str(name).strip()) and label_ref is None:
        raise FakeError("INVALID_ARGUMENT", "Provide either 'name' or 'label_ref'.")
    if name is not None and label_ref is not None:
        raise FakeError("INVALID_ARGUMENT", f"Pass either unique name or {object_type} label reference, not both.")
    if label_ref is not None:
        label_ref = dict(label_ref)
        return _resolve_label(object_type, str(label_ref["label"]), str(label_ref["story"]))
    pool: list[dict[str, Any]] = []
    if object_type in ("point", "joint"):
        pool = STATE.joints
    elif object_type == "frame":
        pool = STATE.frames
    elif object_type == "area":
        pool = STATE.areas
    if not any(row["name"] == name for row in pool):
        raise FakeError("NOT_FOUND", f"No {object_type} named {name}.")
    return str(name)


def _assign_frame_sections(args: dict[str, Any]) -> dict[str, Any]:
    """Assign frame section properties (the section must exist)."""
    op_id = str(args["op_id"])
    items = list(args.get("items", []))
    planned = [
        {"kind": "frame", "name": str(it.get("name") or it.get("label_ref", "")), "index": i, "action": "modify"}
        for i, it in enumerate(items)
    ]

    def _apply() -> list[dict[str, Any]]:
        for item in items:
            name = _resolve_target("frame", item)
            section = str(item["section"])
            if not any(s["name"] == section for s in STATE.frame_sections):
                raise FakeError("NOT_FOUND", f"No frame section named {section}.")
            next(f for f in STATE.frames if f["name"] == name)["section"] = section
        return [{"name": _resolve_target("frame", it), "section": str(it["section"])} for it in items]

    return _execute_write("etabs_assign_frame_sections", args, op_id=op_id, planned=planned, apply=_apply)


def _assign_area_sections(args: dict[str, Any]) -> dict[str, Any]:
    """Assign area section properties (the section must exist)."""
    op_id = str(args["op_id"])
    items = list(args.get("items", []))
    planned = [
        {"kind": "area", "name": str(it.get("name") or it.get("label_ref", "")), "index": i, "action": "modify"}
        for i, it in enumerate(items)
    ]

    def _apply() -> list[dict[str, Any]]:
        for item in items:
            name = _resolve_target("area", item)
            section = str(item["section"])
            if not any(s["name"] == section for s in STATE.area_sections):
                raise FakeError("NOT_FOUND", f"No area section named {section}.")
            next(a for a in STATE.areas if a["name"] == name)["section"] = section
        return [{"name": _resolve_target("area", it), "section": str(it["section"])} for it in items]

    return _execute_write("etabs_assign_area_sections", args, op_id=op_id, planned=planned, apply=_apply)


def _assign_frame_loads(args: dict[str, Any]) -> dict[str, Any]:
    """Assign distributed or point frame loads with the explicit direction enum."""
    op_id = str(args["op_id"])
    items = list(args.get("items", []))
    for index, item in enumerate(items):
        if (item.get("name") is None or not str(item["name"]).strip()) and item.get("label_ref") is None:
            raise FakeError("INVALID_ARGUMENT", f"Item[{index}]: provide either 'name' or 'label_ref'.")
        if item.get("distance_mode", "relative") == "absolute" and item.get("dist1_mm") is None:
            raise FakeError("INVALID_ARGUMENT", f"Item[{index}]: absolute distance_mode requires dist1_mm.")
        if item.get("kind") == "distributed":
            if item.get("w1_kN_m") is None and item.get("w2_kN_m") is None:
                raise FakeError("INVALID_ARGUMENT", f"Item[{index}]: distributed frame load requires w1_kN_m.")
        elif (item.get("load_type", "force") == "force" and item.get("p_kN") is None) or (
            item.get("load_type") == "moment" and item.get("m_kNm") is None
        ):
            raise FakeError("INVALID_ARGUMENT", f"Item[{index}]: point load requires p_kN or m_kNm.")
    planned = [
        {"kind": "frame", "name": str(it.get("name") or it.get("label_ref", "")), "index": i, "action": "modify"}
        for i, it in enumerate(items)
    ]

    def _apply() -> list[dict[str, Any]]:
        read_back = []
        for item in items:
            name = _resolve_target("frame", item)
            row: dict[str, Any] = {
                "name": name,
                "load_pattern": str(item["load_pattern"]),
                "kind": str(item.get("kind", "distributed")),
                "load_type": str(item.get("load_type", "force")),
                "direction": str(item.get("direction", "gravity")),
                "distance_mode": str(item.get("distance_mode", "relative")),
            }
            values: list[float] = []
            if row["kind"] == "distributed":
                w1 = item.get("w1_kN_m", item.get("w2_kN_m"))
                w2 = item.get("w2_kN_m", w1)
                values = [float(w1), float(w2)]
                row["w1_kN_m"] = float(w1)
                row["w2_kN_m"] = float(w2)
            elif row["load_type"] == "moment":
                values = [float(item["m_kNm"])]
                row["m_kNm"] = float(item["m_kNm"])
            else:
                values = [float(item["p_kN"])]
                row["p_kN"] = float(item["p_kN"])
            if row["distance_mode"] == "absolute" and item.get("dist1_mm") is not None:
                row["dist1_mm"] = float(item["dist1_mm"])
            STATE.assigned_loads = [
                ld
                for ld in STATE.assigned_loads
                if not (
                    ld["object_type"] == "frame"
                    and ld["object_name"] == name
                    and ld["load_pattern"] == row["load_pattern"]
                )
            ]
            STATE.assigned_loads.append(
                {
                    "object_type": "frame",
                    "object_name": name,
                    "load_pattern": row["load_pattern"],
                    "direction": row["direction"],
                    "values": values,
                    "units": "kN_m",
                    "load_kind": "distributed",
                }
            )
            read_back.append(row)
        return read_back

    return _execute_write("etabs_assign_frame_loads", args, op_id=op_id, planned=planned, apply=_apply)


def _assign_area_loads(args: dict[str, Any]) -> dict[str, Any]:
    """Assign uniform area loads (default gravity, the documented API code 10)."""
    op_id = str(args["op_id"])
    items = list(args.get("items", []))
    for index, item in enumerate(items):
        if (item.get("name") is None or not str(item["name"]).strip()) and item.get("label_ref") is None:
            raise FakeError("INVALID_ARGUMENT", f"Item[{index}]: provide either 'name' or 'label_ref'.")
    planned = [
        {"kind": "area", "name": str(it.get("name") or it.get("label_ref", "")), "index": i, "action": "modify"}
        for i, it in enumerate(items)
    ]

    def _apply() -> list[dict[str, Any]]:
        read_back = []
        for item in items:
            name = _resolve_target("area", item)
            row = {
                "name": name,
                "load_pattern": str(item["load_pattern"]),
                "q_kPa": float(item["q_kPa"]),
                "direction": str(item.get("direction", "gravity")),
            }
            STATE.assigned_loads = [
                ld
                for ld in STATE.assigned_loads
                if not (
                    ld["object_type"] == "area"
                    and ld["object_name"] == name
                    and ld["load_pattern"] == row["load_pattern"]
                )
            ]
            STATE.assigned_loads.append(
                {
                    "object_type": "area",
                    "object_name": name,
                    "load_pattern": row["load_pattern"],
                    "direction": row["direction"],
                    "values": [row["q_kPa"]],
                    "units": "kPa",
                    "load_kind": "uniform",
                }
            )
            read_back.append(row)
        return read_back

    return _execute_write("etabs_assign_area_loads", args, op_id=op_id, planned=planned, apply=_apply)


def _assign_joint_loads(args: dict[str, Any]) -> dict[str, Any]:
    """Assign point force and moment loads to joints."""
    op_id = str(args["op_id"])
    items = list(args.get("items", []))
    for index, item in enumerate(items):
        if (item.get("name") is None or not str(item["name"]).strip()) and item.get("label_ref") is None:
            raise FakeError("INVALID_ARGUMENT", f"Item[{index}]: provide either 'name' or 'label_ref'.")
    planned = [
        {"kind": "joint", "name": str(it.get("name") or it.get("label_ref", "")), "index": i, "action": "modify"}
        for i, it in enumerate(items)
    ]

    def _apply() -> list[dict[str, Any]]:
        read_back = []
        for item in items:
            name = _resolve_target("point", item)
            row = {
                "name": name,
                "load_pattern": str(item["load_pattern"]),
                "fx_kN": float(item.get("fx_kN", 0.0)),
                "fy_kN": float(item.get("fy_kN", 0.0)),
                "fz_kN": float(item.get("fz_kN", 0.0)),
                "mx_kNm": float(item.get("mx_kNm", 0.0)),
                "my_kNm": float(item.get("my_kNm", 0.0)),
                "mz_kNm": float(item.get("mz_kNm", 0.0)),
            }
            STATE.assigned_loads = [
                ld
                for ld in STATE.assigned_loads
                if not (
                    ld["object_type"] == "point"
                    and ld["object_name"] == name
                    and ld["load_pattern"] == row["load_pattern"]
                )
            ]
            STATE.assigned_loads.append(
                {
                    "object_type": "point",
                    "object_name": name,
                    "load_pattern": row["load_pattern"],
                    "direction": str(item.get("direction", "Global")),
                    "values": [row["fx_kN"], row["fy_kN"], row["fz_kN"], row["mx_kNm"], row["my_kNm"], row["mz_kNm"]],
                    "units": "kN, kNm",
                    "load_kind": "force",
                }
            )
            read_back.append(row)
        return read_back

    return _execute_write("etabs_assign_joint_loads", args, op_id=op_id, planned=planned, apply=_apply)


def _assign_restraints(args: dict[str, Any]) -> dict[str, Any]:
    """Assign joint restraints by preset or six booleans."""
    op_id = str(args["op_id"])
    items = list(args.get("items", []))
    for index, item in enumerate(items):
        if (item.get("name") is None or not str(item["name"]).strip()) and item.get("label_ref") is None:
            raise FakeError("INVALID_ARGUMENT", f"Item[{index}]: provide either 'name' or 'label_ref'.")
        if item.get("preset") is None and item.get("values") is None:
            raise FakeError("INVALID_ARGUMENT", f"Item[{index}]: provide either 'preset' or 'values'.")
    planned = [
        {"kind": "joint", "name": str(it.get("name") or it.get("label_ref", "")), "index": i, "action": "modify"}
        for i, it in enumerate(items)
    ]

    def _apply() -> list[dict[str, Any]]:
        read_back = []
        for item in items:
            name = _resolve_target("point", item)
            if item.get("values") is not None:
                flags = [bool(v) for v in item["values"]]
            else:
                flags = list(RESTRAINT_PRESETS[str(item.get("preset") or "fixed")])
            next(j for j in STATE.joints if j["name"] == name)["restraint"] = flags
            read_back.append({"name": name, "restraint": flags})
        return read_back

    return _execute_write("etabs_assign_restraints", args, op_id=op_id, planned=planned, apply=_apply)


def _assign_frame_value(tool: str, args: dict[str, Any], kind: str) -> dict[str, Any]:
    """Assign a per-frame extra (axes, offsets, releases, insertion, modifiers)."""
    op_id = str(args["op_id"])
    items = list(args.get("items", []))
    planned = [
        {"kind": kind, "name": str(it.get("name") or it.get("label_ref", "")), "index": i, "action": "modify"}
        for i, it in enumerate(items)
    ]

    def _apply() -> list[dict[str, Any]]:
        read_back = []
        for item in items:
            name = _resolve_target("frame", item)
            extras = STATE.frame_extras.setdefault(name, {})
            stored = {k: v for k, v in item.items() if k not in ("name", "label_ref")}
            extras.update(stored)
            read_back.append({"name": name, **stored})
        return read_back

    return _execute_write(tool, args, op_id=op_id, planned=planned, apply=_apply)


def _assign_area_value(tool: str, args: dict[str, Any], kind: str) -> dict[str, Any]:
    """Assign a per-area extra (insertion points, modifiers)."""
    op_id = str(args["op_id"])
    items = list(args.get("items", []))
    planned = [
        {"kind": kind, "name": str(it.get("name") or it.get("label_ref", "")), "index": i, "action": "modify"}
        for i, it in enumerate(items)
    ]

    def _apply() -> list[dict[str, Any]]:
        read_back = []
        for item in items:
            name = _resolve_target("area", item)
            extras = STATE.area_extras.setdefault(name, {})
            stored = {k: v for k, v in item.items() if k not in ("name", "label_ref")}
            extras.update(stored)
            read_back.append({"name": name, **stored})
        return read_back

    return _execute_write(tool, args, op_id=op_id, planned=planned, apply=_apply)


def _assign_diaphragms(args: dict[str, Any]) -> dict[str, Any]:
    """Assign diaphragms to points or areas."""
    op_id = str(args["op_id"])
    items = list(args.get("items", []))
    planned = [
        {"kind": str(it.get("object_type", "")), "name": str(it.get("name") or ""), "index": i, "action": "modify"}
        for i, it in enumerate(items)
    ]

    def _apply() -> list[dict[str, Any]]:
        read_back = []
        for item in items:
            name = _resolve_target(str(item["object_type"]), item)
            STATE.diaphragm_assign[name] = str(item["diaphragm"])
            read_back.append({"name": name, "diaphragm": str(item["diaphragm"])})
        return read_back

    return _execute_write("etabs_assign_diaphragms", args, op_id=op_id, planned=planned, apply=_apply)


def _assign_groups(args: dict[str, Any]) -> dict[str, Any]:
    """Assign objects to groups ( reconciled by membership, not mere existence)."""
    op_id = str(args["op_id"])
    items = list(args.get("items", []))
    planned = []
    for i, item in enumerate(items):
        label = (
            str(item.get("name") or "")
            or f"{item.get('label_ref', {}).get('story', '')}:{item.get('label_ref', {}).get('label', '')}"
        )
        planned.append(
            {
                "kind": "group_assignment",
                "name": f"{item['group']}/{item['object_type']}/{label}",
                "index": i,
                "action": "remove" if item.get("remove") else "assign",
            }
        )

    def _apply() -> list[dict[str, Any]]:
        read_back = []
        for item in items:
            name = _resolve_target(str(item["object_type"]), item)
            group = str(item["group"])
            if group not in STATE.groups:
                STATE.groups.append(group)
                STATE.group_members[group] = []
            members = STATE.group_members.setdefault(group, [])
            if item.get("remove"):
                members[:] = [m for m in members if m != name]
            elif name not in members:
                members.append(name)
            read_back.append(
                {
                    "group": group,
                    "object_type": str(item["object_type"]),
                    "name": name,
                    "removed": bool(item.get("remove", False)),
                }
            )
        return read_back

    return _execute_write("etabs_assign_groups", args, op_id=op_id, planned=planned, apply=_apply)


def _assign_label(args: dict[str, Any], tool: str, key: str) -> dict[str, Any]:
    """Assign pier or spandrel labels to frames or areas."""
    op_id = str(args["op_id"])
    items = list(args.get("items", []))
    planned = [
        {"kind": str(it.get("object_type", "area")), "name": str(it.get("name") or ""), "index": i, "action": "modify"}
        for i, it in enumerate(items)
    ]

    def _apply() -> list[dict[str, Any]]:
        read_back = []
        for item in items:
            object_type = str(item.get("object_type", "area"))
            name = _resolve_target(object_type, item)
            extras = (STATE.frame_extras if object_type == "frame" else STATE.area_extras).setdefault(name, {})
            extras[key] = str(item[key])
            read_back.append({"name": name, key: str(item[key])})
        return read_back

    return _execute_write(tool, args, op_id=op_id, planned=planned, apply=_apply)


def _move_objects(args: dict[str, Any]) -> dict[str, Any]:
    """Move points, frames or areas; an area move re-applies springs and clears restraints."""
    op_id = str(args["op_id"])
    items = list(args.get("items", []))
    planned = [
        {"kind": str(it.get("object_type", "")), "name": str(it.get("name") or ""), "index": i, "action": "modify"}
        for i, it in enumerate(items)
    ]

    def _apply() -> list[dict[str, Any]]:
        results = []
        for item in items:
            object_type = str(item["object_type"])
            name = _resolve_target(object_type if object_type != "point" else "point", item)
            dx = from_b(float(item.get("dx_mm", 0.0)), "mm")
            dy = from_b(float(item.get("dy_mm", 0.0)), "mm")
            dz = from_b(float(item.get("dz_mm", 0.0)), "mm")
            by_joint = {j["name"]: j for j in STATE.joints}
            if object_type == "point":
                joint = by_joint[name]
                joint["x"] += dx
                joint["y"] += dy
                joint["z"] += dz
                results.append(
                    {
                        "object_type": object_type,
                        "name": name,
                        "reapplied_springs": [],
                        "cleared_auto_restraints": False,
                    }
                )
                continue
            if object_type == "frame":
                frame = next(f for f in STATE.frames if f["name"] == name)
                ends = [frame["point1"], frame["point2"]]
            else:
                area = next(a for a in STATE.areas if a["name"] == name)
                ends = list(area["points"])
            for end in ends:
                if end in by_joint:
                    by_joint[end]["x"] += dx
                    by_joint[end]["y"] += dy
                    by_joint[end]["z"] += dz
            reapplied: list[str] = []
            cleared = False
            if object_type == "area":
                base = min(float(s["elevation"]) for s in STATE.stories) if STATE.stories else 0.0
                for end in ends:
                    moved = by_joint.get(end)
                    if moved is not None and moved["z"] == base:
                        moved["restraint"] = [False] * 6
                        cleared = True
                spring = STATE.area_springs.get(name)
                if spring is not None:
                    reapplied.append(spring)
            results.append(
                {
                    "object_type": object_type,
                    "name": name,
                    "reapplied_springs": reapplied,
                    "cleared_auto_restraints": cleared,
                }
            )
        return results

    return _execute_write("etabs_move_objects", args, op_id=op_id, planned=planned, apply=_apply)


def _delete_objects(args: dict[str, Any]) -> dict[str, Any]:
    """Delete points, frames, areas, links or tendons (confirm=true; cascades joints)."""
    op_id = str(args["op_id"])
    items = list(args.get("items", []))
    planned = [
        {"kind": str(it.get("object_type", "")), "name": str(it.get("name") or ""), "index": i, "action": "delete"}
        for i, it in enumerate(items)
    ]

    def _apply() -> list[dict[str, Any]]:
        deleted = []
        for item in items:
            object_type = str(item["object_type"])
            if object_type == "point":
                name = _resolve_target("point", item)
                STATE.joints = [j for j in STATE.joints if j["name"] != name]
                STATE.frames = [f for f in STATE.frames if f["point1"] != name and f["point2"] != name]
                STATE.areas = [a for a in STATE.areas if name not in a["points"]]
            elif object_type == "frame":
                name = _resolve_target("frame", item)
                STATE.frames = [f for f in STATE.frames if f["name"] != name]
            elif object_type == "area":
                name = _resolve_target("area", item)
                STATE.areas = [a for a in STATE.areas if a["name"] != name]
            else:
                raise FakeError(
                    "NOT_FOUND", f"No {object_type} named {item.get('name')}: the fake models points, frames and areas."
                )
            for members in STATE.group_members.values():
                if name in members:
                    members.remove(name)
            deleted.append({"kind": object_type, "name": name, "deleted": True})
        return deleted

    return _execute_write("etabs_delete_objects", args, op_id=op_id, planned=planned, destructive=True, apply=_apply)


_DELETE_KINDS: dict[str, tuple[str, str]] = {
    # definition kind to (collection attribute, planned kind)
    "material": ("materials", "material"),
    "frame_section": ("frame_sections", "frame_section"),
    "area_section": ("area_sections", "area_section"),
    "load_pattern": ("load_patterns", "load_pattern"),
    "load_case": ("load_cases", "load_case"),
    "load_combination": ("load_combos", "load_combination"),
    "diaphragm": ("diaphragms", "diaphragm"),
    "group": ("groups", "group"),
    "pier_label": ("piers", "pier"),
    "spandrel_label": ("spandrels", "spandrel"),
}


def _delete_definitions(args: dict[str, Any]) -> dict[str, Any]:
    """Delete unused definitions (confirm=true)."""
    op_id = str(args["op_id"])
    items = list(args.get("items", []))
    planned = []
    for i, item in enumerate(items):
        kind = str(item["kind"])
        if kind not in _DELETE_KINDS:
            raise FakeError("NOT_SUPPORTED_BY_VERSION", f"Deleting {kind} definitions is not served by this fake.")
        planned.append({"kind": _DELETE_KINDS[kind][1], "name": str(item["name"]), "index": i, "action": "delete"})

    def _apply() -> list[dict[str, Any]]:
        deleted = []
        for item in items:
            attr, _ = _DELETE_KINDS[str(item["kind"])]
            name = str(item["name"])
            if attr in ("diaphragms", "spandrels"):
                pool = [d["name"] if isinstance(d, dict) else d for d in getattr(STATE, attr)]
            else:
                pool = [
                    str(getattr(row, "name", None) if not isinstance(row, dict) else row.get("name"))
                    for row in getattr(STATE, attr)
                ]
            if name not in pool:
                raise FakeError("NOT_FOUND", f"No {item['kind']} named {name}.")
            if attr == "diaphragms":
                STATE.diaphragms = [d for d in STATE.diaphragms if d["name"] != name]
            elif attr == "spandrels":
                STATE.spandrels = [d for d in STATE.spandrels if d["name"] != name]
            else:
                setattr(
                    STATE,
                    attr,
                    [r for r in getattr(STATE, attr) if (r.get("name") if isinstance(r, dict) else r) != name],
                )
            deleted.append({"kind": str(item["kind"]), "name": name, "deleted": True})
        return deleted

    return _execute_write(
        "etabs_delete_definitions", args, op_id=op_id, planned=planned, destructive=True, apply=_apply
    )


def _delete_loads(args: dict[str, Any]) -> dict[str, Any]:
    """Delete load assignments (confirm=true)."""
    op_id = str(args["op_id"])
    items = list(args.get("items", []))
    planned = []
    for i, item in enumerate(items):
        # The object the loads are deleted from (the real server plans the object, action modify).
        label = str(item.get("name") or item.get("label_ref", ""))
        planned.append({"kind": str(item["object_type"]), "name": label, "index": i, "action": "modify"})

    def _apply() -> list[dict[str, Any]]:
        deleted = []
        for item in items:
            name = item.get("name")
            if name is None and item.get("label_ref") is not None:
                ref = dict(item["label_ref"])
                name = _resolve_label(str(item["object_type"]), str(ref["label"]), str(ref["story"]))
            pattern = str(item["load_pattern"])
            load_kind = str(item.get("load_kind", "all"))
            before = len(STATE.assigned_loads)
            STATE.assigned_loads = [
                ld
                for ld in STATE.assigned_loads
                if not (
                    ld["object_type"] == item["object_type"]
                    and (name is None or ld["object_name"] == name)
                    and ld["load_pattern"] == pattern
                    and (load_kind == "all" or ld.get("load_kind") == load_kind)
                )
            ]
            if len(STATE.assigned_loads) == before:
                raise FakeError(
                    "NOT_FOUND", f"No {load_kind} load on {item['object_type']} {name or 'all'} for pattern {pattern}."
                )
            deleted.append({"kind": "load", "name": f"{item['object_type']}/{name or 'all'}", "deleted": True})
        return deleted

    return _execute_write("etabs_delete_loads", args, op_id=op_id, planned=planned, destructive=True, apply=_apply)


def _leave_units_changed(fault: dict[str, Any] | None) -> None:
    """Apply the units_left_changed fault: present units stay changed, unverified."""
    if fault is None:
        return
    STATE.units = str(fault.get("units", "kN_mm_C"))
    STATE.units_verified = False
    STATE.units_state = "unit_state_unknown"


def _call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    STATE.reload_if_edited()
    if name not in TOOLS:
        raise FakeError("INVALID_ARGUMENT", f"Unknown tool: {name}.")
    _check_args(name, args)
    if STATE.pop_fault(name, {"crash_during_call"}):
        os._exit(1)
    reads = name not in WRITE_TOOLS and name not in (
        "etabs_open_model",
        "etabs_save_model",
        "etabs_save_model_as",
        "etabs_set_run_cases",
        "etabs_run_analysis",
        "etabs_delete_analysis_results",
        "etabs_run_design",
    )
    if STATE.pop_fault(name, {"timeout_before_apply"}):
        STATE.persist_state()
        _leave_units_changed(STATE.pop_fault(name, {"units_left_changed"}))
        raise FakeError("TIMEOUT_NO_EFFECT", f"Fake host call {name!r} timed out before dispatch.", retryable=True)
    if reads:
        env = _dispatch(name, args)
        _leave_units_changed(STATE.pop_fault(name, {"units_left_changed"}))
        return env
    after = STATE.pop_fault(name, {"timeout_after_apply"})
    env = _dispatch(name, args)
    if after is not None:
        op_id = str(args.get("op_id", ""))
        entry = STATE.journal.get(op_id)
        if entry is not None:
            entry["status"] = "unknown_timeout"
            entry["needs_reconcile"] = True
        _leave_units_changed(STATE.pop_fault(name, {"units_left_changed"}))
        STATE.persist_state()
        raise FakeError(
            "TIMEOUT_UNKNOWN_OUTCOME",
            f"Write host call {name!r} timed out while executing; reconcile before retrying (op_id {op_id!r}).",
            hint=f"Call etabs_reconcile_operation(op_id={op_id!r}).",
        )
    _leave_units_changed(STATE.pop_fault(name, {"units_left_changed"}))
    return env


def _dispatch(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Run one tool against the in-memory model."""
    if name == "etabs_get_server_info":
        return _server_info(args)
    if name == "etabs_get_model_status":
        return _model_status(args)
    if name == "etabs_check_model":
        return _check_model(args)
    if name == "etabs_reconcile_operation":
        return _reconcile(args)
    if name in (
        "etabs_list_stories",
        "etabs_list_grids",
        "etabs_list_joints",
        "etabs_list_frames",
        "etabs_list_areas",
        "etabs_list_frame_sections",
        "etabs_list_area_sections",
        "etabs_list_materials",
        "etabs_list_load_patterns",
        "etabs_list_load_cases",
        "etabs_list_load_combinations",
    ):
        return _lists(name, args)
    if name in ("etabs_get_frame_details", "etabs_get_area_details"):
        return _details(name, args)
    if name == "etabs_get_assigned_loads":
        return _assigned_loads(args)
    if name == "etabs_open_model":
        return _open_model(args)
    if name == "etabs_save_model":
        return _save_model(args)
    if name == "etabs_save_model_as":
        return _save_model_as(args)
    if name == "etabs_set_run_cases":
        return _set_run_cases(args)
    if name == "etabs_run_analysis":
        return _run_analysis(args)
    if name == "etabs_get_analysis_status":
        return _analysis_status(args)
    if name == "etabs_delete_analysis_results":
        return _delete_analysis_results(args)
    if name in (
        "etabs_get_base_reactions",
        "etabs_get_joint_reactions",
        "etabs_get_joint_displacements",
        "etabs_get_frame_forces",
        "etabs_get_frame_joint_forces",
        "etabs_get_area_forces",
        "etabs_get_link_forces",
        "etabs_get_pier_forces",
        "etabs_get_spandrel_forces",
        "etabs_get_story_drifts",
        "etabs_get_story_forces",
        "etabs_get_modal_results",
    ):
        if name == "etabs_get_joint_reactions":
            return _joint_reactions(args)
        return _results_base(name, args)
    if name == "etabs_run_design":
        return _run_design(args)
    if name in ("etabs_get_design_results", "etabs_get_shear_wall_design_results", "etabs_get_slab_design_results"):
        return _design_results(name, args)
    if name == "etabs_list_design_combinations":
        return _list_design_combinations(args)
    if name == "etabs_list_tables":
        return _list_tables(args)
    if name == "etabs_get_table_fields":
        return _get_table_fields(args)
    if name == "etabs_read_table":
        return _read_table(args)
    if name == "etabs_define_frame_sections":
        return _define_frame_sections(args)
    if name == "etabs_define_area_sections":
        return _define_area_sections(args)
    if name == "etabs_define_materials":
        return _define_materials(args)
    if name == "etabs_define_frame_section_reinforcement":
        return _define_reinforcement(args)
    if name == "etabs_define_load_patterns":
        return _define_load_patterns(args)
    if name == "etabs_define_load_combinations":
        return _define_load_combinations(args)
    if name == "etabs_define_auto_seismic":
        return _define_auto(args, name, "auto_seismic")
    if name == "etabs_define_auto_wind":
        return _define_auto(args, name, "auto_wind")
    if name == "etabs_define_mass_source":
        return _define_mass_source(args)
    if name == "etabs_assign_frame_sections":
        return _assign_frame_sections(args)
    if name == "etabs_assign_area_sections":
        return _assign_area_sections(args)
    if name == "etabs_assign_frame_loads":
        return _assign_frame_loads(args)
    if name == "etabs_assign_area_loads":
        return _assign_area_loads(args)
    if name == "etabs_assign_joint_loads":
        return _assign_joint_loads(args)
    if name == "etabs_assign_restraints":
        return _assign_restraints(args)
    if name == "etabs_assign_frame_local_axes":
        return _assign_frame_value(name, args, "frame")
    if name == "etabs_assign_frame_end_offsets":
        return _assign_frame_value(name, args, "frame")
    if name == "etabs_assign_frame_releases":
        return _assign_frame_value(name, args, "frame")
    if name == "etabs_assign_frame_insertion_points":
        return _assign_frame_value(name, args, "frame")
    if name == "etabs_assign_frame_modifiers":
        return _assign_frame_value(name, args, "frame")
    if name == "etabs_assign_area_insertion_points":
        return _assign_area_value(name, args, "area")
    if name == "etabs_assign_area_modifiers":
        return _assign_area_value(name, args, "area")
    if name == "etabs_assign_diaphragms":
        return _assign_diaphragms(args)
    if name == "etabs_assign_groups":
        return _assign_groups(args)
    if name == "etabs_assign_pier_labels":
        return _assign_label(args, name, "pier")
    if name == "etabs_assign_spandrel_labels":
        return _assign_label(args, name, "spandrel")
    if name == "etabs_move_objects":
        return _move_objects(args)
    if name == "etabs_delete_objects":
        return _delete_objects(args)
    if name == "etabs_delete_definitions":
        return _delete_definitions(args)
    if name == "etabs_delete_loads":
        return _delete_loads(args)
    raise AssertionError(f"allowlisted tool {name} has no fake handler")


def _joint_reactions(args: dict[str, Any]) -> dict[str, Any]:
    """Joint reactions, keeping rows for restrained joints or non-zero rows (L-022)."""
    env = _results_base("etabs_get_joint_reactions", args)
    restrained = {j["name"] for j in STATE.joints if any(j.get("restraint", []))}
    kept = [
        r
        for r in env["data"]["items"]
        if r.get("joint") in restrained
        or any(
            v != 0.0
            for v in (
                r.get("f1_kN", 0.0),
                r.get("f2_kN", 0.0),
                r.get("f3_kN", 0.0),
                r.get("m1_kNm", 0.0),
                r.get("m2_kNm", 0.0),
                r.get("m3_kNm", 0.0),
            )
        )
    ]
    env["data"]["items"] = kept
    env["summary"]["count"] = len(kept)
    env["summary"]["total"] = len(kept)
    env["summary"]["truncated"] = False
    return env


def _reply(body: dict[str, Any], *, error: bool) -> types.CallToolResult:
    text = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=text)],
        structured_content=body,
        is_error=error,
    )


async def on_list_tools(
    ctx: ServerRequestContext[Any], params: types.PaginatedRequestParams | None
) -> types.ListToolsResult:
    """Serve the tool list generated from ``schemas.json``, core only without ``--include-unverified``."""
    del ctx, params
    listed = TOOLS.items() if INCLUDE_UNVERIFIED else ((n, s) for n, s in TOOLS.items() if n in CORE_TOOLS)
    return types.ListToolsResult(tools=[types.Tool(name=n, input_schema=s) for n, s in listed])


def _note(name: str, args: dict[str, Any]) -> None:
    """Record the call, without dropping faults already in the control file."""
    if not CONTROL:
        return
    path = Path(CONTROL)
    data = json.loads(path.read_text()) if path.is_file() else {}
    if not isinstance(data, dict):
        return
    entry: dict[str, Any] = {"tool": name, "pid": PID}
    if "path" in args:
        entry["path"] = args["path"]
    if "op_id" in args:
        entry["op_id"] = args["op_id"]
    calls = data.get("calls")
    data["calls"] = [*calls, entry] if isinstance(calls, list) else [entry]
    path.write_text(json.dumps(data))


async def on_call_tool(ctx: ServerRequestContext[Any], params: types.CallToolRequestParams) -> types.CallToolResult:
    """Run one tool and answer in the etabs-mcp envelope shape."""
    del ctx
    args = dict(params.arguments or {})
    try:
        return _reply(await _call_async(params.name, args), error=False)
    except FakeError as error:
        return _reply({"ok": False, "error": _error_dict(error)}, error=True)
    finally:
        STATE.persist_state()
        _note(params.name, args)  # os._exit on crash_during_call skips this


async def _call_async(name: str, args: dict[str, Any]) -> dict[str, Any]:
    return _call(name, args)


def _object_counts() -> dict[str, int]:
    return {
        "stories": len(STATE.stories),
        "grids": len(STATE.grids),
        "joints": len(STATE.joints),
        "frames": len(STATE.frames),
        "areas": len(STATE.areas),
        "materials": len(STATE.materials),
        "frame_sections": len(STATE.frame_sections),
        "area_sections": len(STATE.area_sections),
        "load_patterns": len(STATE.load_patterns),
        "load_cases": len(STATE.load_cases),
        "load_combinations": len(STATE.load_combos),
    }


def _status_data() -> dict[str, Any]:
    return {
        "model_open": STATE.model_open,
        "model_saved": STATE.model_path is not None and not STATE.dirty,
        "model_path": STATE.model_path,
        "model_path_ascii": STATE.model_path is None or STATE.model_path.isascii(),
        "model_id": STATE.model_id,
        "model_revision": STATE.model_revision,
        "derived_from": STATE.derived_from,
        "locked": STATE.locked,
        "has_results": STATE.has_results,
        "analysis_current": STATE.analysis_current,
        "dirty": STATE.dirty,
        "units_verified": STATE.units_verified,
        "units_state": STATE.units_state,
        "units": STATE.units,
        "object_counts": _object_counts(),
        "program": PROGRAM,
        "version": VERSION,
    }


async def main() -> None:
    """Serve over stdio until the client closes the pipe."""
    server: Server[Any] = Server(
        "etabs-mcp-fake", version=SERVER_VERSION, on_list_tools=on_list_tools, on_call_tool=on_call_tool
    )
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
