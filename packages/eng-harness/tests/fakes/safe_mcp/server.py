"""Synthetic safe-mcp server: a test double, never packaged (spec 0017 section 4.8, Q2).

Run as a script over stdio. The tool list is generated from ``schemas.json`` (the documented input
and output schemas of the allowlisted core and file tools at the pinned commit). Replies follow the
safe-mcp envelope shape: a success envelope (``ok``, ``kind``, ``summary``, ``data``, ``complete``,
``warnings``, ``provenance`` with ``host`` carrying program, version, pid, path, ``model_id`` and
``model_revision``) as both ``structuredContent`` and one JSON text block, and ``isError`` with the
failure envelope on failure. The in-memory model holds the open state, the file path, ``model_id``,
``model_revision``, the present units, unit verification, the derived-from lineage and the op
journal, plus the footing-model state the plan 0017 T5 reads serve (grids, joints, frames, areas
with details, sections, materials, springs, patterns, cases, combinations and point loads). The
core and file tools carry no engineering quantities, so values are stored as given. The reads
(T5) and the loads and define writes (T6) are served but not listed (``tools/list`` stays the
pinned core+file surface until the allowlist pins them): the dispatch checks their documented
input shapes the same way. The analysis run, status and messages and the soil-pressure, base
and joint reaction reads (T8) are served the same way: an explicit case list is required, pages
join only when every page is ``complete``, soil pressures compute ``pressure_kPa`` from the
seeded ``ks`` and ``u3`` by the server formula, and the run locks the model with current results.

Second bind: the first process holds ``<control-dir>/safe-mcp-fake.lock`` with its pid; a second
process whose owner pid is still alive answers every call with ``HOST_LOCKED``. Faults come from the
JSON control file named by the environment variable ``SAFE_MCP_FAKE_CONTROL``::

    {"faults": [{"fault": "timeout_before_apply", "tool": "safe_save_model"}], "seed": {...}}

A fault fires once and is removed from the file. Faults: ``timeout_before_apply``,
``timeout_after_apply``, ``crash_during_call``, ``units_left_changed`` (with optional ``units``),
``conflict_on_save`` (the next save reports the externally changed file), ``reconcile_partial``
(the next ``safe_reconcile_operation`` on a completed entry answers ``partial`` for read-back
testing), ``check_issues`` (the next ``safe_check_model`` answers the armed ``issues`` rows),
``partial_page`` (the
next read of the aimed list tool answers ``complete: false``). The ``attached`` flag
marks the instance as attached (never launched by this server), so a file write that replaces the
model is refused with ``host_owned``. The ``seed`` object may carry ``model`` with any state
section replaced whole (stories, grids, joints, frames, frame_details, areas, area_details,
area_sections, materials, springs, patterns, cases, combos, assigned). The fake never touches the
host program and imports no ``safe-mcp`` code: every reply shape above is written fresh from the
documented replies. Documented deviations from the live server: ``safe_open_model`` requires a
``.FDB`` suffix and an existing file (the live server refuses ``.f2k``/``.$sf`` explicitly and
opens through the host); the fake reports its own fixed version ``0.1.0`` for the pinned commit;
``capabilities`` is empty (the live server reports its version profile); model ids are
``mdl_fakeNNNN`` (the live server stamps ``mdl_<ULID>``); physical-range bounds from the input
schemas are not re-checked (the documented semantic rules are); assigned point rows carry no
punch dimensions (the live server keeps them only in the joint-loads table served by
``safe_read_table``, and so does this double, lane 12); provenance reports the live ``com`` adapter value (the double
stands in for the live server, so the harness offline-stub refusal of spec 0017 AC13 does not
fire on it; that path is unit-tested).
"""

import asyncio
import contextlib
import copy
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any

from mcp import types
from mcp.server import Server, ServerRequestContext
from mcp.server.stdio import stdio_server

SCHEMAS = json.loads((Path(__file__).resolve().parent / "schemas.json").read_text())
TOOLS: dict[str, dict[str, Any]] = {
    t["name"]: {"input_schema": t["input_schema"], "output_schema": t["output_schema"]} for t in SCHEMAS["tools"]
}
CONTROL = os.environ.get("SAFE_MCP_FAKE_CONTROL")
PID = 4242  # the bound instance; the fake serves one instance with no target (spec 0017 section 4.2)
PROGRAM = "SAFE"
VERSION = "22.0.0"  # the fake host version reported in provenance and status
SERVER_VERSION = "0.1.0"  # the server version at the pinned commit (spec 0017 section 4.1)
PRESENT_UNITS = "kN_m_C"  # the only units the fake models besides kN_mm_C (FileUnitsChoice)
UNIT_CHOICES = ("kN_m_C", "kN_mm_C")
STARTED_AT = "2026-01-01T00:00:00.000Z"  # the fake reports a fixed envelope timestamp
TOOLSETS = (
    "core",
    "read",
    "file",
    "define",
    "edit",
    "loads",
    "analysis",
    "results",
    "tables",
)  # the v1 toolsets of the allowlist (spec 0017 section 4.2 rule 3)

# Documented output kinds per allowlisted core and file tool (the `kind` of each success envelope).
KINDS: dict[str, str] = {
    "safe_get_server_info": "safe.server_info/1",
    "safe_get_model_status": "safe.model_status/1",
    "safe_check_model": "safe.model_check/1",
    "safe_reconcile_operation": "safe.operation_reconciliation/1",
    "safe_create_model": "safe.file_write/1",
    "safe_open_model": "safe.file_write/1",
    "safe_save_model": "safe.file_write/1",
    "safe_save_model_as": "safe.file_write/1",
    "safe_close_model": "safe.file_write/1",
    "safe_export_model": "safe.file_write/1",
}

# Documented output kinds per served-but-unlisted read tool (plan 0017 T5; the kinds of the
# server's read data payloads). These tools answer `tools/call` but stay out of `tools/list`
# until the allowlist pins them.
READ_KINDS: dict[str, str] = {
    "safe_list_stories": "safe.stories/1",
    "safe_list_grids": "safe.grids/1",
    "safe_list_joints": "safe.joints/1",
    "safe_list_frames": "safe.frames/1",
    "safe_get_frame_details": "safe.frame_details/1",
    "safe_list_areas": "safe.areas/1",
    "safe_get_area_details": "safe.area_details/1",
    "safe_list_area_sections": "safe.area_sections/1",
    "safe_list_materials": "safe.materials/1",
    "safe_list_spring_properties": "safe.spring_properties/1",
    "safe_list_load_patterns": "safe.load_patterns/1",
    "safe_list_load_cases": "safe.load_cases/1",
    "safe_list_load_combinations": "safe.load_combinations/1",
    "safe_get_assigned_loads": "safe.assigned_loads/1",
    "safe_read_table": "safe.table_read/1",
}
KINDS.update(READ_KINDS)

# Documented output kinds of the served-but-unlisted write tools (plan 0017 T6; the kinds of
# the server's loads and define write payloads).
WRITE_KINDS: dict[str, str] = {
    "safe_assign_joint_loads": "safe.loads_write/1",
    "safe_define_load_patterns": "safe.define_write/1",
    "safe_define_load_combinations": "safe.define_write/1",
}
KINDS.update(WRITE_KINDS)

# Documented output kinds of the served-but-unlisted analysis and results tools (plan 0017
# T8; the kinds of the server's analysis and results payloads).
RESULT_KINDS: dict[str, str] = {
    "safe_run_analysis": "safe.analysis_run/1",
    "safe_get_analysis_status": "safe.analysis_status/1",
    "safe_get_analysis_messages": "safe.analysis_messages/1",
    "safe_get_soil_pressures": "safe.soil_pressures/1",
    "safe_get_base_reactions": "safe.base_reactions/1",
    "safe_get_joint_reactions": "safe.joint_reactions/1",
}
KINDS.update(RESULT_KINDS)

# Documented input shapes of the served-but-unlisted reads (written fresh from the server's
# documented inputs: every list pages with `offset` and `limit`; assigned loads filter by
# `object_type` with optional `name` and `load_pattern`; details take optional `names`).
_PAGED_INPUT: dict[str, Any] = {
    "type": "object",
    "properties": {
        "offset": {"type": "integer", "minimum": 0},
        "limit": {"type": "integer", "minimum": 1},
    },
    "additionalProperties": False,
}
READ_SCHEMAS: dict[str, dict[str, Any]] = {
    "safe_list_stories": _PAGED_INPUT,
    "safe_list_grids": _PAGED_INPUT,
    "safe_list_joints": _PAGED_INPUT,
    "safe_list_frames": _PAGED_INPUT,
    "safe_list_areas": _PAGED_INPUT,
    "safe_list_area_sections": _PAGED_INPUT,
    "safe_list_materials": _PAGED_INPUT,
    "safe_list_spring_properties": _PAGED_INPUT,
    "safe_list_load_patterns": _PAGED_INPUT,
    "safe_list_load_cases": _PAGED_INPUT,
    "safe_list_load_combinations": _PAGED_INPUT,
    "safe_get_frame_details": {
        "type": "object",
        "properties": {"names": {"type": "array", "items": {"type": "string"}}},
        "additionalProperties": False,
    },
    "safe_get_area_details": {
        "type": "object",
        "properties": {"names": {"type": "array", "items": {"type": "string"}}},
        "additionalProperties": False,
    },
    "safe_get_assigned_loads": {
        "type": "object",
        "properties": {
            "object_type": {"type": "string", "enum": ["point", "frame", "area"]},
            "name": {"type": "string"},
            "load_pattern": {"type": "string"},
            "offset": {"type": "integer", "minimum": 0},
            "limit": {"type": "integer", "minimum": 1},
        },
        "required": ["object_type"],
        "additionalProperties": False,
    },
    # Lane 12: the joint-loads table is the only place the punch dimensions can be read back
    # (the real server's AssignedLoadItem has no dimension fields).
    "safe_read_table": {
        "type": "object",
        "properties": {
            "table_key": {"type": "string", "minLength": 1, "maxLength": 300},
            "fields": {"type": "array", "items": {"type": "string"}, "maxItems": 200},
            "filters": {"type": "object"},
            "group": {"type": "string"},
            "load_cases": {"type": "array", "items": {"type": "string"}},
            "load_combinations": {"type": "array", "items": {"type": "string"}},
            "offset": {"type": "integer", "minimum": 0},
            "limit": {"type": "integer", "minimum": 1},
        },
        "required": ["table_key"],
        "additionalProperties": False,
    },
}

# Documented input shapes of the served-but-unlisted write tools (plan 0017 T6; written fresh
# from the server's documented inputs: every write carries an `op_id`, and the joint loads
# carry a required replace/add `mode` with optional punch dimensions).
WRITE_SCHEMAS: dict[str, dict[str, Any]] = {
    "safe_assign_joint_loads": {
        "type": "object",
        "properties": {
            "op_id": {"type": "string", "minLength": 1, "maxLength": 200},
            "dry_run": {"type": "boolean"},
            "items": {
                "type": "array",
                "minItems": 1,
                "maxItems": 500,
                "items": {
                    "type": "object",
                    "properties": {
                        "joint": {"type": "string"},
                        "pattern": {"type": "string"},
                        "fx_kN": {"type": "number"},
                        "fy_kN": {"type": "number"},
                        "fz_kN": {"type": "number"},
                        "mx_kNm": {"type": "number"},
                        "my_kNm": {"type": "number"},
                        "mz_kNm": {"type": "number"},
                        "x_dim_mm": {"type": "number"},
                        "y_dim_mm": {"type": "number"},
                        "mode": {"type": "string", "enum": ["replace", "add"]},
                    },
                    "required": [
                        "joint",
                        "pattern",
                        "fx_kN",
                        "fy_kN",
                        "fz_kN",
                        "mx_kNm",
                        "my_kNm",
                        "mz_kNm",
                        "mode",
                    ],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["op_id", "items"],
        "additionalProperties": False,
    },
    "safe_define_load_patterns": {
        "type": "object",
        "properties": {
            "op_id": {"type": "string", "minLength": 1, "maxLength": 200},
            "dry_run": {"type": "boolean"},
            "items": {
                "type": "array",
                "minItems": 1,
                "maxItems": 500,
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "pattern_type": {"type": "string"},
                        "self_weight_ratio": {"type": "number"},
                        "add_analysis_case": {"type": "boolean"},
                    },
                    "required": ["pattern_type", "self_weight_ratio"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["op_id", "items"],
        "additionalProperties": False,
    },
    "safe_define_load_combinations": {
        "type": "object",
        "properties": {
            "op_id": {"type": "string", "minLength": 1, "maxLength": 200},
            "dry_run": {"type": "boolean"},
            "items": {
                "type": "array",
                "minItems": 1,
                "maxItems": 500,
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "combo_type": {"type": "string"},
                        "components": {
                            "type": "array",
                            "minItems": 1,
                            "items": {
                                "type": "object",
                                "properties": {
                                    "kind": {"type": "string", "enum": ["case", "combo"]},
                                    "name": {"type": "string"},
                                    "factor": {"type": "number"},
                                },
                                "required": ["kind", "name", "factor"],
                                "additionalProperties": False,
                            },
                        },
                    },
                    "required": ["combo_type", "components"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["op_id", "items"],
        "additionalProperties": False,
    },
    "safe_run_analysis": {
        "type": "object",
        "properties": {
            "op_id": {"type": "string", "minLength": 1, "maxLength": 200},
            "wait": {"type": "boolean"},
        },
        "additionalProperties": False,
    },
}

_CASE_LIST_INPUT: dict[str, Any] = {
    "type": "object",
    "properties": {
        "load_cases": {"type": "array", "items": {"type": "string"}},
        "load_combinations": {"type": "array", "items": {"type": "string"}},
        "offset": {"type": "integer", "minimum": 0},
        "limit": {"type": "integer", "minimum": 1},
    },
    "additionalProperties": False,
}
"""Documented input shapes of the served-but-unlisted analysis status and results reads (plan
0017 T8; written fresh from the server's documented inputs: every read takes the explicit
case lists with paging, plus the documented filters)."""

RESULT_SCHEMAS: dict[str, dict[str, Any]] = {
    "safe_get_analysis_status": {"type": "object", "properties": {}, "additionalProperties": False},
    "safe_get_analysis_messages": {"type": "object", "properties": {}, "additionalProperties": False},
    "safe_get_base_reactions": dict(_CASE_LIST_INPUT),
    "safe_get_soil_pressures": {
        "type": "object",
        "properties": {
            **_CASE_LIST_INPUT["properties"],
            "area": {"type": "string"},
            "group": {"type": "string"},
        },
        "additionalProperties": False,
    },
    "safe_get_joint_reactions": {
        "type": "object",
        "properties": {
            **_CASE_LIST_INPUT["properties"],
            "joint": {"type": "string"},
            "group": {"type": "string"},
        },
        "additionalProperties": False,
    },
}

# The footing-model state the T5 reads serve (boundary units mm, MPa, kN/m3; written fresh from
# the documented reply shapes). The `seed.model` control key replaces any section whole.
DEFAULT_MODEL: dict[str, Any] = {
    "stories": [],
    "grids": [
        {
            "name": "G1",
            "type": "Cartesian",
            "origin_x_mm": 0.0,
            "origin_y_mm": 0.0,
            "rotation_deg": 0.0,
            "x_lines": [
                {"id": "GX1", "ordinate_mm": 0.0, "visible": True, "bubble_loc": "End"},
                {"id": "GX2", "ordinate_mm": 6000.0, "visible": True, "bubble_loc": "End"},
            ],
            "y_lines": [
                {"id": "GY1", "ordinate_mm": 0.0, "visible": True, "bubble_loc": "End"},
                {"id": "GY2", "ordinate_mm": 6000.0, "visible": True, "bubble_loc": "End"},
            ],
        }
    ],
    "joints": [
        {
            "name": name,
            "label": name,
            "story": "Base",
            "x_mm": x,
            "y_mm": y,
            "z_mm": 0.0,
            "restraint": {"ux": False, "uy": False, "uz": False, "rx": False, "ry": False, "rz": False},
            "spring": None,
        }
        for name, x, y in (("P1", 0.0, 0.0), ("P2", 6000.0, 0.0), ("P3", 6000.0, 6000.0), ("P4", 0.0, 6000.0))
    ],
    "frames": [
        {
            "name": "F1",
            "label": "F1",
            "story": "Base",
            "point1": "P1",
            "point2": "P2",
            "section": "GB300",
            "design_orientation": "Beam",
        }
    ],
    "frame_details": [
        {
            "name": "F1",
            "label": "F1",
            "story": "Base",
            "point1": {"point": "P1", "x_mm": 0.0, "y_mm": 0.0, "z_mm": 0.0},
            "point2": {"point": "P2", "x_mm": 6000.0, "y_mm": 0.0, "z_mm": 0.0},
            "length_mm": 6000.0,
            "section": "GB300",
            "section_shape": "Rectangular",
            "material": "A992",
            "local_angle_deg": 0.0,
            "local_advanced": False,
            "cardinal_point": 8,
            "offsets_i_mm": [0.0, 0.0, 0.0],
            "offsets_j_mm": [0.0, 0.0, 0.0],
            "releases_i": [False] * 6,
            "releases_j": [False] * 6,
            "design_orientation": "Beam",
        }
    ],
    "areas": [
        {
            "name": "A1",
            "label": "F1",
            "story": "Base",
            "points": ["P1", "P2", "P3", "P4"],
            "section": "S250",
            "is_opening": False,
        }
    ],
    "area_details": [
        {
            "name": "A1",
            "label": "F1",
            "story": "Base",
            "points": ["P1", "P2", "P3", "P4"],
            "vertices": [
                {"point": "P1", "x_mm": 0.0, "y_mm": 0.0, "z_mm": 0.0},
                {"point": "P2", "x_mm": 6000.0, "y_mm": 0.0, "z_mm": 0.0},
                {"point": "P3", "x_mm": 6000.0, "y_mm": 6000.0, "z_mm": 0.0},
                {"point": "P4", "x_mm": 0.0, "y_mm": 6000.0, "z_mm": 0.0},
            ],
            "section": "S250",
            "is_opening": False,
            "local_angle_deg": 0.0,
            "local_advanced": False,
            "spring": "SOIL",
            "modifiers_ratio": [1.0] * 6,
        }
    ],
    "area_sections": [
        {
            "name": "S250",
            "section_type": "Slab",
            "slab_type": "Slab",
            "shell_type": "ShellThin",
            "material": "C30",
            "thickness_mm": 250.0,
        },
        {
            "name": "W250",
            "section_type": "Wall",
            "slab_type": "Wall",
            "shell_type": "ShellThin",
            "material": "C30",
            "thickness_mm": 250.0,
        },
        {
            "name": "D200",
            "section_type": "Deck",
            "slab_type": "Deck",
            "shell_type": "ShellThin",
            "material": "C30",
            "thickness_mm": 200.0,
        },
        {
            "name": "X1",
            "section_type": "Unknown",
            "slab_type": "SlabType9",
            "shell_type": "ShellThin",
            "material": "C30",
            "thickness_mm": 100.0,
        },
    ],
    "materials": [
        {
            "name": "C30",
            "material_type": "Concrete",
            "e_modulus_MPa": 30000.0,
            "poisson_ratio": 0.2,
            "shear_modulus_MPa": 12500.0,
            "unit_weight_kN_m3": 24.0,
            "thermal_coeff": 1e-5,
        },
        {
            "name": "A992",
            "material_type": "Steel",
            "e_modulus_MPa": 200000.0,
            "poisson_ratio": 0.3,
            "shear_modulus_MPa": 76923.0,
            "unit_weight_kN_m3": 77.0,
            "thermal_coeff": 1.2e-5,
        },
        {
            "name": "ALU1",
            "material_type": "Aluminum",
            "e_modulus_MPa": 70000.0,
            "poisson_ratio": 0.33,
            "shear_modulus_MPa": 26000.0,
            "unit_weight_kN_m3": 27.0,
            "thermal_coeff": 2.3e-5,
        },
        {
            "name": "S420",
            "material_type": "Rebar",
            "e_modulus_MPa": 0.0,
            "poisson_ratio": 0.0,
            "shear_modulus_MPa": 0.0,
            "unit_weight_kN_m3": 77.0,
            "thermal_coeff": 0.0,
        },
    ],
    "springs": [
        {
            "name": "SOIL",
            "kind": "area",
            "nonlinearity": "compression_only",
            "area_stiffness_kN_m3": [2000.0, 2000.0, 20000.0],
            "line_stiffness_kPa": None,
            "point_translation_stiffness_kN_m": None,
            "point_rotation_stiffness_kNm": None,
        },
        {
            "name": "LN1",
            "kind": "line",
            "nonlinearity": "linear",
            "area_stiffness_kN_m3": None,
            "line_stiffness_kPa": [500.0, 500.0, 2500.0],
            "point_translation_stiffness_kN_m": None,
            "point_rotation_stiffness_kNm": None,
        },
        {
            "name": "PT1",
            "kind": "point",
            "nonlinearity": "linear",
            "area_stiffness_kN_m3": None,
            "line_stiffness_kPa": None,
            "point_translation_stiffness_kN_m": [1000.0, 1000.0, 5000.0],
            "point_rotation_stiffness_kNm": [200.0, 200.0, 100.0],
        },
    ],
    "patterns": [
        {"name": "Dead", "pattern_type": "Dead", "self_weight_ratio": 0.0},
        {"name": "Live", "pattern_type": "Live", "self_weight_ratio": 0.0},
    ],
    "cases": [{"name": "CASE1", "case_type": "LinearStatic", "sub_type": 1, "design_type": 1, "auto": False}],
    "combos": [
        {
            "name": "COMB1",
            "combo_type": 1,
            "combo_type_name": "Envelope",
            "components": [{"kind": "case", "name": "CASE1", "factor": 1.0}],
        }
    ],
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
            "fz_kN": -150.0,
            "mx_kNm": 1.0,
            "my_kNm": 2.0,
            "mz_kNm": 3.0,
            "val1_kN_m": None,
            "val2_kN_m": None,
            "value_kPa": None,
            "start_distance_ratio": None,
            "end_distance_ratio": None,
            "start_distance_mm": None,
            "end_distance_mm": None,
        }
    ],
    "soil_pressures": [],
    "base_reactions": {
        "centroid_x_mm": 0.0,
        "centroid_y_mm": 0.0,
        "centroid_z_mm": 0.0,
        "items": [],
    },
    "joint_reactions": {"items": []},
    "groups": [],
}

# Every file, loads and define tool carries an op_id through the write pipeline (op log and
# idempotency, spec 0017 section 4.2); the reads never take one.
WRITE_TOOLS = frozenset(
    {
        "safe_create_model",
        "safe_open_model",
        "safe_save_model",
        "safe_save_model_as",
        "safe_close_model",
        "safe_export_model",
        "safe_assign_joint_loads",
        "safe_define_load_patterns",
        "safe_define_load_combinations",
        "safe_run_analysis",
    }
)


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
        field: str | None = None,
        expected: Any | None = None,
        received: Any | None = None,
        host_code: str | int | None = None,
        host_method: str | None = None,
        op_id: str | None = None,
        incident_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable
        self.precondition = precondition
        self.hint = hint
        self.field = field
        self.expected = expected
        self.received = received
        self.host_code = host_code
        self.host_method = host_method
        self.op_id = op_id
        self.incident_id = incident_id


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
    if error.field is not None:
        payload["field"] = error.field
    if error.expected is not None:
        payload["expected"] = error.expected
    if error.received is not None:
        payload["received"] = error.received
    if error.host_code is not None:
        payload["host_code"] = error.host_code
    if error.host_method is not None:
        payload["host_method"] = error.host_method
    if error.op_id is not None:
        payload["op_id"] = error.op_id
    if error.incident_id is not None:
        payload["incident_id"] = error.incident_id
    return payload


def _lock_path() -> Path | None:
    """The second-bind lock file next to the control file, if a control file is configured."""
    if not CONTROL:
        return None
    return Path(CONTROL).parent / "safe-mcp-fake.lock"


def _pid_alive(pid: int) -> bool:
    """Whether a pid still names a live process (a permission refusal means it is alive)."""
    if pid == os.getpid():
        return True
    if sys.platform == "win32":
        # `os.kill(pid, 0)` raises a generic OSError (WinError 87) for a dead pid on Windows, not
        # ProcessLookupError, so it cannot tell dead from alive there; ask the kernel instead.
        import ctypes

        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.restype = ctypes.c_void_p
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if handle:
            kernel32.CloseHandle(handle)
            return True
        return kernel32.GetLastError() != 87  # ERROR_INVALID_PARAMETER: no such process; anything else: alive
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return True
    return True


def _claim_bind() -> bool:
    """Take the bind lock, or report a live other owner (the second bind, spec 0017 AC5)."""
    path = _lock_path()
    if path is None:
        return False
    try:
        raw = json.loads(path.read_text())
        owner = raw.get("server_pid")
    except OSError, ValueError:
        owner = None
    if isinstance(owner, int) and owner != os.getpid() and _pid_alive(owner):
        return True
    try:
        path.write_text(json.dumps({"server_pid": os.getpid()}))
    except OSError:
        return False
    return False


def _release_bind() -> None:
    """Release the bind lock when this process still owns it."""
    path = _lock_path()
    if path is None:
        return
    try:
        owner = json.loads(path.read_text()).get("server_pid")
    except OSError, ValueError:
        return
    if owner == os.getpid():
        with contextlib.suppress(OSError):
            path.unlink()


SECOND_BOUND = _claim_bind()


def _note_launch() -> None:
    """Record the bound host pid for the harness inspector (the launch record of the fake).

    The harness confirms the launched instance by before/after snapshot (spec 0017 section 4.2):
    before the first call the control file names no launch; starting the server to answer it
    records the bound pid here. A second process bound to the same live instance records
    nothing (it is refused with ``HOST_LOCKED`` on every call).
    """
    if not CONTROL or SECOND_BOUND:
        return
    path = Path(CONTROL)
    try:
        data = json.loads(path.read_text()) if path.is_file() else {}
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        return
    data["launched"] = [PID]
    path.write_text(json.dumps(data))


_note_launch()


class State:
    """The in-memory model, session and journal of the fake."""

    def __init__(self) -> None:
        control = json.loads(Path(CONTROL).read_text()) if CONTROL else {}
        self.attached = bool(control.get("attached", False))
        self.persist = bool(control.get("persist_model", False))
        seed: dict[str, Any] = control.get("seed", {})
        self.present_units = str(seed.get("present_units", PRESENT_UNITS))
        self.units_verified = bool(seed.get("units_verified", True))
        self.model_open = bool(seed.get("model_open", False))
        self.model_path: str | None = seed.get("model_path")
        self.model_id: str | None = seed.get("model_id")
        self.model_revision = int(seed.get("model_revision", 0))
        self.derived_from: str | None = seed.get("derived_from")
        self.dirty = bool(seed.get("dirty", False))
        self.locked = bool(seed.get("locked", False))
        self.analysis_current = bool(seed.get("analysis_current", False))
        self.analysis_cases: list[dict[str, Any]] = list(seed.get("analysis_cases", []))
        self.analysis_messages: list[dict[str, Any]] = list(seed.get("analysis_messages", []))
        self.disk_mtime_ns: int | None = seed.get("disk_mtime_ns")
        self._id_counter = int(seed.get("id_counter", 1))
        self.journal: dict[str, Any] = seed.get("journal", {})
        model_seed = seed.get("model")
        self.model: dict[str, Any] = copy.deepcopy(DEFAULT_MODEL)
        if isinstance(model_seed, dict):
            self.model.update(model_seed)
        saved = control.get("model")
        if self.persist and isinstance(saved, dict):
            self._load_snapshot(saved)

    def mint_id(self) -> str:
        """Mint the next deterministic fake model id."""
        model_id = f"mdl_fake{self._id_counter:04d}"
        self._id_counter += 1
        return model_id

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

    def _snapshot(self) -> dict[str, Any]:
        """The seed-shaped model and journal for crash-matrix restarts."""
        return {
            "present_units": self.present_units,
            "units_verified": self.units_verified,
            "model_open": self.model_open,
            "model_path": self.model_path,
            "model_id": self.model_id,
            "model_revision": self.model_revision,
            "derived_from": self.derived_from,
            "dirty": self.dirty,
            "locked": self.locked,
            "analysis_current": self.analysis_current,
            "analysis_cases": self.analysis_cases,
            "analysis_messages": self.analysis_messages,
            "disk_mtime_ns": self.disk_mtime_ns,
            "id_counter": self._id_counter,
            "journal": self.journal,
            "model": copy.deepcopy(self.model),
        }

    def _load_snapshot(self, saved: dict[str, Any]) -> None:
        """Restore the model and journal from a persisted snapshot."""
        for key, value in saved.items():
            if key == "model":
                if isinstance(value, dict):
                    self.model = copy.deepcopy(value)
            elif key == "id_counter":
                self._id_counter = int(value)
            elif hasattr(self, key):
                setattr(self, key, value)

    def persist_state(self) -> None:
        """Write the model and journal back to the control file (crash-matrix runs)."""
        if not CONTROL or not self.persist:
            return
        path = Path(CONTROL)
        data = json.loads(path.read_text())
        data["model"] = self._snapshot()
        path.write_text(json.dumps(data))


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
        "tool": f"safe-mcp/{tool}",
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


def _check_args(tool: str, args: dict[str, Any]) -> None:
    """Reject unknown or missing top-level arguments (extra is forbidden, like the server)."""
    if tool in TOOLS:
        schema = TOOLS[tool]["input_schema"]
    elif tool in READ_SCHEMAS:
        schema = READ_SCHEMAS[tool]
    elif tool in RESULT_SCHEMAS:
        schema = RESULT_SCHEMAS[tool]
    else:
        schema = WRITE_SCHEMAS[tool]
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


def _require_open() -> None:
    """Raise PRECONDITION_FAILED (model_open) with no model open."""
    if not STATE.model_open:
        raise FakeError(
            "PRECONDITION_FAILED",
            "No model is currently open in SAFE.",
            precondition="model_open",
            hint="Call safe_create_model or safe_open_model first.",
        )


def _require_saved() -> None:
    """Raise PRECONDITION_FAILED (model_saved) with no saved file path."""
    if STATE.model_path is None:
        raise FakeError(
            "PRECONDITION_FAILED",
            "The model has no saved file path on disk.",
            precondition="model_saved",
            hint="Call safe_save_model_as first.",
        )


def _require_verified() -> None:
    """Raise PRECONDITION_FAILED (units_verified) for unverified present units."""
    if not STATE.units_verified:
        raise FakeError(
            "PRECONDITION_FAILED",
            "Model present units are unverified and must be confirmed before writing.",
            precondition="units_verified",
            hint="Confirm the present units in SAFE and verify them explicitly.",
        )


_LOCKED_REFUSED = frozenset(
    {
        "safe_assign_joint_loads",
        "safe_define_load_patterns",
        "safe_define_load_combinations",
    }
)
"""Model edits the server refuses on a locked model (the write pipeline `require_unlocked`)."""


def _require_unlocked(tool: str) -> None:
    """Raise PRECONDITION_FAILED (model_unlocked) for an edit on a locked model."""
    if STATE.locked and tool in _LOCKED_REFUSED:
        raise FakeError(
            "PRECONDITION_FAILED",
            f"{tool} requires an unlocked model; delete the analysis results first.",
            precondition="model_unlocked",
            hint="Call safe_delete_analysis_results with confirm=true to unlock.",
        )


def _require_owned(tool: str) -> None:
    """Raise PRECONDITION_FAILED (host_owned) for a replacing write on an attached instance."""
    if STATE.attached:
        raise FakeError(
            "PRECONDITION_FAILED",
            f"Refusing to replace the model of an attached SAFE instance with {tool}.",
            precondition="host_owned",
            hint="Relaunch with --host-mode launch; the harness never attaches for runs.",
        )


def _check_units(units: str) -> None:
    """Reject a present-units value outside the documented FileUnitsChoice."""
    if units not in UNIT_CHOICES:
        raise FakeError(
            "INVALID_ARGUMENT",
            f"Unknown present units {units!r}; use 'kN_m_C' or 'kN_mm_C'.",
            field="units",
            received=units,
        )


def _check_op_id(op_id: str) -> None:
    """Reject an empty op_id (the schema requires a non-empty idempotency key)."""
    if not op_id:
        raise FakeError(
            "INVALID_ARGUMENT",
            "op_id must be a non-empty string.",
            field="op_id",
            received=op_id,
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
            op_id=op_id,
            hint="Generate a fresh op_id for different inputs.",
        )
    if entry["status"] in ("in_progress", "timed_out") or entry.get("needs_reconcile"):
        raise FakeError(
            "CONFLICT",
            f"op_id {op_id!r} is in {entry['status']!r} state; call safe_reconcile_operation before retrying.",
            op_id=op_id,
            hint=f"Call safe_reconcile_operation(op_id={op_id!r}).",
        )
    if entry["status"] != "completed" or entry["result"] is None:
        return None
    stored = dict(entry["result"])
    stored_warnings = list(stored.get("warnings", []))
    stored_warnings.append(
        {
            "code": "HOST_WARNING",
            "message": (
                f"Replayed the stored result of op_id {op_id!r}; no SAFE call was "
                "made. Use a new op_id (or omit it where optional) to run it again."
            ),
        }
    )
    stored["warnings"] = stored_warnings
    return stored


def _journal_begin(op_id: str, tool: str, inputs: dict[str, Any], planned: list[dict[str, Any]]) -> None:
    """Record intent before the apply."""
    STATE.journal[op_id] = {
        "op_id": op_id,
        "tool": tool,
        "inputs": inputs,
        "planned_items": planned,
        "status": "in_progress",
        "result": None,
        "needs_reconcile": False,
        "revision_before": STATE.model_revision,
        "revision_after": None,
    }


def _journal_complete(op_id: str, *, result: dict[str, Any]) -> None:
    entry = STATE.journal[op_id]
    entry["status"] = "completed"
    entry["result"] = result
    entry["needs_reconcile"] = False
    entry["revision_after"] = STATE.model_revision


def _change_set(
    created: list[dict[str, Any]],
    modified: list[dict[str, Any]],
    deleted: list[dict[str, Any]],
    *,
    dry_run: bool,
) -> dict[str, Any]:
    """The WriteChangeSet payload: created, modified and deleted items with the revision."""
    return {
        "dry_run": dry_run,
        "model_revision": STATE.model_revision,
        "created": created,
        "modified": modified,
        "deleted": deleted,
    }


def _write_summary(op_id: str, change_set: dict[str, Any], updates: dict[str, Any]) -> dict[str, Any]:
    """The applied or dry-run summary: op_id, counts, revision and the tool's updates."""
    summary: dict[str, Any] = {
        "op_id": op_id,
        "dry_run": change_set["dry_run"],
        "created_count": len(change_set["created"]),
        "modified_count": len(change_set["modified"]),
        "deleted_count": len(change_set["deleted"]),
        "model_revision": change_set["model_revision"],
    }
    summary.update(updates)
    return summary


def _dry_run_envelope(tool: str, op_id: str, change_set: dict[str, Any], updates: dict[str, Any]) -> dict[str, Any]:
    """The dry_run envelope: the planned change set, nothing mutated."""
    return _success(tool, _write_summary(op_id, change_set, updates), dict(change_set))


def _write_envelope(
    tool: str,
    op_id: str,
    change_set: dict[str, Any],
    updates: dict[str, Any],
    *,
    warnings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """The applied-write envelope with counts over the change set."""
    return _success(
        tool,
        _write_summary(op_id, change_set, updates),
        dict(change_set),
        warnings=warnings,
    )


def _execute_write(
    tool: str,
    args: dict[str, Any],
    *,
    op_id: str,
    planned: list[dict[str, Any]],
    needs_open: bool,
    needs_saved: bool,
    needs_owned: bool,
    destructive: bool,
    dry_updates: dict[str, Any],
    dry_items: tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]],
    apply: Any,
) -> dict[str, Any]:
    """The generic write pipeline: confirm, journal, preconditions, apply.

    ``apply`` mutates the model and returns ``(created, modified, deleted, updates)``; the
    revision is bumped here before the change set is stamped. ``dry_items`` holds the planned
    ``(created, modified, deleted)`` ChangeItems for the dry-run envelope.
    """
    confirm = bool(args.get("confirm", False))
    if destructive and not confirm and not args.get("dry_run"):
        raise FakeError(
            "CONFIRMATION_REQUIRED",
            f"{tool} is destructive and requires explicit confirm=true.",
            field="confirm",
            expected=True,
            received=confirm,
            op_id=op_id,
            hint=f"Re-invoke {tool} with confirm=true after verifying the target.",
        )
    dry_run = bool(args.get("dry_run", False))
    inputs = _canon_inputs(args)
    if dry_run:
        if needs_open:
            _require_open()
        if needs_saved:
            _require_saved()
        if needs_owned:
            _require_owned(tool)
        _require_unlocked(tool)
        _require_verified()
        created, modified, deleted = dry_items
        change_set = _change_set(created, modified, deleted, dry_run=True)
        return _dry_run_envelope(tool, op_id, change_set, dry_updates)
    replayed = _journal_check(op_id, tool, inputs)
    if replayed is not None:
        return replayed
    if needs_open:
        _require_open()
    if needs_saved:
        _require_saved()
    if needs_owned:
        _require_owned(tool)
    _require_unlocked(tool)
    _require_verified()
    _journal_begin(op_id, tool, inputs, planned)
    try:
        created, modified, deleted, updates = apply()
    except FakeError:
        entry = STATE.journal[op_id]
        entry["needs_reconcile"] = True
        entry["status"] = "failed"
        raise
    STATE.model_revision += 1
    change_set = _change_set(created, modified, deleted, dry_run=False)
    env = _write_envelope(tool, op_id, change_set, updates)
    _journal_complete(op_id, result=env)
    return env


def _server_info(args: dict[str, Any]) -> dict[str, Any]:
    """The connected server-info shape with the v1 toolsets and no hidden tools."""
    del args
    data = {
        "server_name": "safe-mcp",
        "server_version": SERVER_VERSION,
        "enabled_toolsets": list(TOOLSETS),
        "connected": True,
        "adapter": "com",
        "host": {
            "program": PROGRAM,
            "version": VERSION,
            "pid": PID,
            "model_path": STATE.model_path,
            "model_id": STATE.model_id,
            "model_revision": STATE.model_revision,
        },
        "capabilities": {},
        "running_instances": [{"pid": PID, "version": VERSION, "model_path": STATE.model_path}],
        "saved_plans_count": 0,
    }
    return _success(
        "safe_get_server_info",
        {
            "server_version": SERVER_VERSION,
            "connected": True,
            "adapter": "com",
            "program_version": VERSION,
            "enabled_toolsets": list(TOOLSETS),
            "running_instances_count": 1,
            "saved_plans_count": 0,
            "warnings_count": 0,
        },
        data,
    )


def _model_status(args: dict[str, Any]) -> dict[str, Any]:
    """The model-status shape; the no-model shape with no model open."""
    del args
    data: dict[str, Any]
    if not STATE.model_open:
        data = {
            "model_open": False,
            "model_id": None,
            "model_path": None,
            "model_revision": None,
            "model_saved": False,
            "locked": False,
            "analysis_current": False,
            "dirty": False,
            "units_verified": True,
            "present_units": STATE.present_units,
        }
    else:
        data = {
            "model_open": True,
            "model_id": STATE.model_id,
            "model_path": STATE.model_path,
            "model_revision": STATE.model_revision,
            "model_saved": STATE.model_path is not None and not STATE.dirty,
            "locked": STATE.locked,
            "analysis_current": STATE.analysis_current,
            "dirty": STATE.dirty,
            "units_verified": STATE.units_verified,
            "present_units": STATE.present_units,
        }
    return _success(
        "safe_get_model_status",
        {
            "model_open": data["model_open"],
            "model_id": data["model_id"],
            "model_revision": data["model_revision"],
            "model_saved": data["model_saved"],
            "locked": data["locked"],
            "analysis_current": data["analysis_current"],
            "dirty": data["dirty"],
            "units_verified": data["units_verified"],
            "present_units": data["present_units"],
        },
        data,
    )


def _check_model(args: dict[str, Any]) -> dict[str, Any]:
    """The model-check shape; the fake holds no areas or frames, so the model is clean."""
    del args
    _require_open()
    armed = STATE.pop_fault("safe_check_model", {"check_issues"})
    if armed is not None:
        rows = armed.get("issues", [])
        tally = {"errors": 0, "warnings": 0, "infos": 0}
        for row in rows:
            if isinstance(row, dict) and row.get("severity") in tally:
                tally[row["severity"]] += 1
        return _success(
            "safe_check_model",
            {**tally, "clean": tally["errors"] == 0},
            {"issues": rows},
        )
    data: dict[str, Any] = {"issues": []}
    return _success(
        "safe_check_model",
        {"errors": 0, "warnings": 0, "infos": 0, "clean": True},
        data,
    )


def _reconcile(args: dict[str, Any]) -> dict[str, Any]:
    """Compare an op_id's planned items against the journal: applied, partial or not_applied."""
    op_id = str(args["op_id"])
    entry = STATE.journal.get(op_id)
    if entry is None:
        raise FakeError(
            "NOT_FOUND",
            f"No operation log entry found for op_id {op_id!r}.",
            op_id=op_id,
            hint="Verify the op_id matches a previously dispatched write operation.",
        )
    names = [str(item.get("name", "")) for item in entry["planned_items"]]
    if entry["status"] == "completed" and not entry.get("needs_reconcile"):
        status, present, missing = "applied", names, []
        evidence = [f"{name}: present in host (name check)" for name in names]
    elif entry["status"] in ("in_progress", "timed_out") or entry.get("needs_reconcile"):
        status, present, missing = "undetermined", [], names
        evidence = [f"{name}: no host evidence for the interrupted write" for name in names]
    else:
        status, present, missing = "not_applied", [], names
        evidence = [f"{name}: missing from host" for name in names]
    forced = STATE.pop_fault("safe_reconcile_operation", {"reconcile_partial"})
    if forced is not None and names and status == "applied":
        status, present, missing = "partial", names[:-1], names[-1:]
        evidence.append("reconcile_partial fault: the applied answer is reported as partial for read-back testing.")
    entry["needs_reconcile"] = False
    return _success(
        "safe_reconcile_operation",
        {
            "op_id": op_id,
            "status": status,
            "applied_count": len(present),
            "missing_count": len(missing),
        },
        {
            "op_id": op_id,
            "status": status,
            "applied_items": present,
            "missing_items": missing,
            "evidence": evidence,
            "calls": [],
        },
    )


def _create_model(args: dict[str, Any]) -> dict[str, Any]:
    """Create a blank model; refused on an attached instance without replacement."""
    units = str(args.get("units", PRESENT_UNITS))
    _check_units(units)
    op_id = str(args["op_id"])
    _check_op_id(op_id)
    planned = [{"kind": "model", "name": "new_blank", "index": 0, "action": "create"}]

    def _apply() -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
        model_id = STATE.mint_id()
        STATE.model_open = True
        STATE.model_path = None
        STATE.model_id = model_id
        STATE.model_revision = -1  # the pipeline bump below stamps revision 0
        STATE.derived_from = None
        STATE.dirty = False
        STATE.present_units = units
        STATE.units_verified = True
        created = [
            {
                "id": model_id,
                "kind": "model",
                "values": {"model_id": model_id, "present_units": units, "model_open": True, "locked": False},
            }
        ]
        updates = {"action": "create_model", "model_id": model_id, "present_units": units}
        return created, [], [], updates

    return _execute_write(
        "safe_create_model",
        args,
        op_id=op_id,
        planned=planned,
        needs_open=False,
        needs_saved=False,
        needs_owned=True,
        destructive=False,
        dry_updates={"action": "create_model", "present_units": units},
        dry_items=(
            [{"id": "new_blank", "kind": "model", "values": {"present_units": units}}],
            [],
            [],
        ),
        apply=_apply,
    )


def _open_model(args: dict[str, Any]) -> dict[str, Any]:
    """Open an existing native SAFE .FDB model file; refused on an attached host with a model open."""
    path = str(args["path"])
    op_id = str(args["op_id"])
    _check_op_id(op_id)
    if STATE.model_open and STATE.attached:
        raise FakeError(
            "PRECONDITION_FAILED",
            "Refusing to replace the model of an attached SAFE instance.",
            precondition="host_owned",
            hint="Relaunch with --host-mode launch.",
        )
    if Path(path).suffix.lower() in (".f2k", ".$sf"):
        raise FakeError(
            "INVALID_ARGUMENT",
            f"Cannot open {path!r}: SAFE File.OpenFile does not import F2K text files.",
            field="path",
            received=path,
            op_id=op_id,
            hint="Open a native SAFE .FDB model file instead.",
        )
    if Path(path).suffix.lower() != ".fdb":
        raise FakeError(
            "INVALID_ARGUMENT",
            f"Model file {path!r} is not a native SAFE .FDB model.",
            field="path",
            received=path,
            op_id=op_id,
            hint="Open a native SAFE .FDB model file instead.",
        )
    if not Path(path).is_file():
        raise FakeError(
            "NOT_FOUND",
            f"Model file not found on disk: {path!r}.",
            field="path",
            received=path,
            op_id=op_id,
            hint="Verify the file path exists on the local machine before calling safe_open_model.",
        )
    planned = [{"kind": "model", "name": path, "index": 0, "action": "modify"}]

    def _apply() -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
        model_id = STATE.mint_id()
        STATE.model_open = True
        STATE.model_path = path
        STATE.model_id = model_id
        STATE.model_revision = -1  # the pipeline bump below stamps revision 0
        STATE.derived_from = None
        STATE.dirty = False
        try:
            STATE.disk_mtime_ns = Path(path).stat().st_mtime_ns
        except OSError:
            STATE.disk_mtime_ns = None
        modified = [
            {
                "id": model_id,
                "kind": "model",
                "values": {
                    "path": path,
                    "model_id": model_id,
                    "present_units": STATE.present_units,
                    "locked": False,
                },
            }
        ]
        updates = {"action": "open_model", "opened_path": path, "model_id": model_id}
        return [], modified, [], updates

    return _execute_write(
        "safe_open_model",
        args,
        op_id=op_id,
        planned=planned,
        needs_open=False,
        needs_saved=False,
        needs_owned=False,
        destructive=False,
        dry_updates={"action": "open_model", "opened_path": path},
        dry_items=(
            [],
            [{"id": path, "kind": "model", "values": {"path": path}}],
            [],
        ),
        apply=_apply,
    )


def _disk_changed(path: str) -> bool:
    """Whether the model file changed on disk since the last open, save or save_as."""
    if STATE.disk_mtime_ns is None:
        return False
    try:
        current = Path(path).stat().st_mtime_ns
    except OSError:
        return False
    return current != STATE.disk_mtime_ns


def _touch_disk(path: str) -> None:
    """Record the model file's current disk state after a save."""
    try:
        STATE.disk_mtime_ns = Path(path).stat().st_mtime_ns
    except OSError:
        STATE.disk_mtime_ns = None


def _save_model(args: dict[str, Any]) -> dict[str, Any]:
    """Save with confirm and the externally changed file conflict."""
    op_id = str(args["op_id"])
    _check_op_id(op_id)
    if STATE.pop_fault("safe_save_model", {"conflict_on_save"}):
        changed = STATE.model_path if STATE.model_path is not None else "active_model"
        raise FakeError(
            "CONFLICT",
            f"Model file {changed!r} changed on disk since the last save.",
            field="path",
            received=changed,
            op_id=op_id,
            hint="Re-open the model and re-apply the write with a fresh op_id.",
        )
    if STATE.model_path is not None and _disk_changed(STATE.model_path):
        raise FakeError(
            "CONFLICT",
            f"Model file {STATE.model_path!r} changed on disk since the last save.",
            field="path",
            received=STATE.model_path,
            op_id=op_id,
            hint="Re-open the model and re-apply the write with a fresh op_id.",
        )
    destructive = STATE.model_path is not None and Path(STATE.model_path).is_file()
    planned = [{"kind": "file", "name": "active_model", "index": 0, "action": "modify"}]

    def _apply() -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
        assert STATE.model_path is not None
        STATE.dirty = False
        Path(STATE.model_path).touch()  # the live server rewrites the file on save (lane 12)
        _touch_disk(STATE.model_path)
        modified = [
            {
                "id": STATE.model_path,
                "kind": "file",
                "values": {
                    "saved_to": STATE.model_path,
                    "had_analysis_results_before": False,
                    "analysis_results_survived": False,
                    "locked_after": False,
                },
            }
        ]
        updates = {
            "action": "save_model",
            "saved_to": STATE.model_path,
            "had_analysis_results_before": False,
            "analysis_results_survived": False,
        }
        return [], modified, [], updates

    return _execute_write(
        "safe_save_model",
        args,
        op_id=op_id,
        planned=planned,
        needs_open=True,
        needs_saved=True,
        needs_owned=False,
        destructive=destructive,
        dry_updates={"action": "save_model"},
        dry_items=(
            [],
            [{"id": "active_model", "kind": "file", "values": {"action": "save_model"}}],
            [],
        ),
        apply=_apply,
    )


def _save_model_as(args: dict[str, Any]) -> dict[str, Any]:
    """Save to a path, minting a derived id for a working copy, with confirm on overwrite."""
    path = str(args["path"])
    as_working_copy = bool(args.get("as_working_copy", False))
    op_id = str(args["op_id"])
    _check_op_id(op_id)
    dest = Path(path)
    existed_before = dest.is_file()
    planned = [{"kind": "file", "name": path, "index": 0, "action": "modify" if existed_before else "create"}]

    def _apply() -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
        old_id = STATE.model_id
        effective_id = STATE.mint_id() if as_working_copy else old_id
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.touch()  # the live server rewrites the file on save-as too (lane 12)
        STATE.model_path = path
        STATE.model_id = effective_id
        STATE.derived_from = old_id if as_working_copy else STATE.derived_from
        STATE.dirty = False
        _touch_disk(path)
        item = {
            "id": path,
            "kind": "file",
            "values": {
                "saved_to": path,
                "model_id": effective_id,
                "derived_from": old_id if as_working_copy else None,
                "had_analysis_results_before": False,
                "analysis_results_survived": False,
                "locked_after": False,
            },
        }
        updates = {
            "action": "save_model_as",
            "saved_to": path,
            "model_id": effective_id,
            "had_analysis_results_before": False,
            "analysis_results_survived": False,
        }
        if existed_before:
            return [], [item], [], updates
        return [item], [], [], updates

    return _execute_write(
        "safe_save_model_as",
        args,
        op_id=op_id,
        planned=planned,
        needs_open=True,
        needs_saved=False,
        needs_owned=False,
        destructive=existed_before,
        dry_updates={"action": "save_model_as", "saved_to": path},
        dry_items=(
            [] if existed_before else [{"id": path, "kind": "file", "values": {"saved_to": path}}],
            [{"id": path, "kind": "file", "values": {"saved_to": path}}] if existed_before else [],
            [],
        ),
        apply=_apply,
    )


def _close_model(args: dict[str, Any]) -> dict[str, Any]:
    """Close the model; SAFE replaces it by a blank untitled open model."""
    op_id = str(args["op_id"])
    _check_op_id(op_id)
    planned = [{"kind": "model", "name": "active_model", "index": 0, "action": "delete"}]

    def _apply() -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
        closed_id = STATE.model_id
        closed_path = STATE.model_path
        STATE.model_path = None
        STATE.dirty = False
        STATE.disk_mtime_ns = None
        deleted = [
            {
                "id": closed_id or "active_model",
                "kind": "model",
                "values": {"closed_model_id": closed_id, "closed_path": closed_path},
            }
        ]
        updates = {"action": "close_model", "closed_model_id": closed_id, "closed_path": closed_path}
        return [], [], deleted, updates

    return _execute_write(
        "safe_close_model",
        args,
        op_id=op_id,
        planned=planned,
        needs_open=True,
        needs_saved=False,
        needs_owned=True,
        destructive=False,
        dry_updates={"action": "close_model"},
        dry_items=(
            [],
            [],
            [{"id": "active_model", "kind": "model", "values": {"action": "close_model"}}],
        ),
        apply=_apply,
    )


def _export_model(args: dict[str, Any]) -> dict[str, Any]:
    """Export the model to F2K text; the export never saves the model."""
    export_format = str(args.get("format", "f2k"))
    if export_format != "f2k":
        raise FakeError(
            "INVALID_ARGUMENT",
            f"Unknown export format {export_format!r}; SAFE exports 'f2k' text only.",
            field="format",
            received=export_format,
        )
    units = str(args.get("units", PRESENT_UNITS))
    _check_units(units)
    op_id = str(args["op_id"])
    _check_op_id(op_id)
    if args.get("path") is not None:
        dest = Path(str(args["path"]))
    elif STATE.model_path is not None:
        dest = Path(STATE.model_path).with_suffix(".f2k")
    elif CONTROL:
        dest = Path(CONTROL).parent / "model.f2k"
    else:
        dest = Path("model.f2k")
    planned = [{"kind": "export", "name": str(dest), "index": 0, "action": "create"}]

    def _apply() -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
        dest.parent.mkdir(parents=True, exist_ok=True)
        existed = dest.is_file()
        dest.write_text(f"SAFE F2K export (synthetic fake)\nmodel: {STATE.model_id}\n")
        digest = hashlib.sha256(dest.read_bytes()).hexdigest()
        size_bytes = dest.stat().st_size
        item = {
            "id": str(dest),
            "kind": "export",
            "values": {
                "exported_to": str(dest),
                "format": export_format,
                "units": units,
                "size_bytes": size_bytes,
                "sha256": digest,
            },
        }
        updates = {
            "action": "export_model",
            "exported_to": str(dest),
            "format": export_format,
            "units": units,
            "size_bytes": size_bytes,
        }
        if existed:
            return [], [item], [], updates
        return [item], [], [], updates

    return _execute_write(
        "safe_export_model",
        args,
        op_id=op_id,
        planned=planned,
        needs_open=True,
        needs_saved=True,
        needs_owned=False,
        destructive=dest.is_file(),
        dry_updates={
            "action": "export_model",
            "exported_to": str(dest),
            "format": export_format,
            "units": units,
        },
        dry_items=(
            [
                {
                    "id": str(dest),
                    "kind": "export",
                    "values": {"format": export_format, "units": units},
                }
            ],
            [],
            [],
        ),
        apply=_apply,
    )


def _leave_units_changed(fault: dict[str, Any] | None) -> None:
    """Apply the units_left_changed fault: present units stay changed, unverified."""
    if fault is None:
        return
    STATE.present_units = str(fault.get("units", "kN_mm_C"))
    STATE.units_verified = False


def _validate_paging(args: dict[str, Any]) -> tuple[int, int]:
    """The `offset` and `limit` of a read, mirroring the server's page validation."""
    offset = args.get("offset", 0)
    limit = args.get("limit", 200)
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise FakeError(
            "OUT_OF_RANGE",
            f"offset must be >= 0 (got {offset!r}).",
            retryable=False,
            field="offset",
            received=offset,
        )
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
        raise FakeError(
            "OUT_OF_RANGE",
            f"limit must be >= 1 (got {limit!r}).",
            retryable=False,
            field="limit",
            received=limit,
        )
    if limit > 5000:
        raise FakeError(
            "LIMIT_EXCEEDED",
            f"limit {limit} exceeds maximum page size of 5000.",
            retryable=False,
            field="limit",
            expected=5000,
            received=limit,
            hint="Use offset and limit <= 5000 to page through results.",
        )
    return offset, limit


def _paged_list(name: str, args: dict[str, Any], items: list[dict[str, Any]]) -> dict[str, Any]:
    """One page of a state list with the server's `truncated` summary; reads need an open model."""
    _require_open()
    offset, limit = _validate_paging(args)
    total = len(items)
    sliced = items[offset : offset + limit]
    summary = {
        "count": len(sliced),
        "offset": offset,
        "limit": limit,
        "total": total,
        "truncated": (offset + len(sliced)) < total,
    }
    if STATE.pop_fault(name, {"partial_page"}):
        return _success(name, summary, {"items": sliced}, complete=False)
    return _success(name, summary, {"items": sliced})


def _read_list(name: str, key: str, args: dict[str, Any]) -> dict[str, Any]:
    """Serve one state section of the in-memory model, paged."""
    return _paged_list(name, args, list(STATE.model.get(key, [])))


def _read_details(name: str, key: str, args: dict[str, Any]) -> dict[str, Any]:
    """Serve the detail rows of `names`; an unnamed call is refused, as the live server refuses it."""
    _require_open()
    names = args.get("names")
    labels = args.get("labels")
    if not (isinstance(names, list) and names) and not (isinstance(labels, list) and labels):
        noun = "frame" if key == "frame_details" else "area"
        raise FakeError(
            "INVALID_ARGUMENT",
            f"At least one {noun} unique name or label is required.",
            field="names",
            received=names,
        )
    total_named = (len(names) if isinstance(names, list) else 0) + (len(labels) if isinstance(labels, list) else 0)
    if total_named > 500:
        raise FakeError(
            "INVALID_ARGUMENT",
            f"At most 500 names and labels may be requested in one call (got {total_named}).",
            field="names",
            received=total_named,
        )
    wanted = set(names) if isinstance(names, list) else None
    items = [row for row in STATE.model.get(key, []) if wanted is None or row.get("name") in wanted]
    return _success(name, {"count": len(items)}, {"items": items})


def _read_assigned(args: dict[str, Any]) -> dict[str, Any]:
    """Serve the assigned loads of one object category, filtered and paged.

    Lane 12: the punch dimensions are stripped here, as on the real server (its
    `AssignedLoadItem` has no dimension fields); they are read back through `_read_table`.
    """
    _require_open()
    rows = [
        {key: value for key, value in row.items() if key not in ("x_dim_mm", "y_dim_mm")}
        for row in STATE.model.get("assigned", [])
        if row.get("object_type") == args["object_type"]
        and (args.get("name") is None or row.get("object_name") == args["name"])
        and (args.get("load_pattern") is None or row.get("load_pattern") == args["load_pattern"])
    ]
    return _paged_list("safe_get_assigned_loads", args, rows)


_JOINT_LOADS_TABLE = "Joint Loads Assignments - Force"
_JOINT_LOAD_COLUMNS = ("UniqueName", "LoadPattern", "FX", "FY", "FZ", "MX", "MY", "MZ", "XDim", "YDim")
_JOINT_LOAD_UNITS = {
    "UniqueName": "",
    "LoadPattern": "",
    "FX": "kN",
    "FY": "kN",
    "FZ": "kN",
    "MX": "kN-m",
    "MY": "kN-m",
    "MZ": "kN-m",
    "XDim": "m",
    "YDim": "m",
}


def _dim_cell(mm: Any) -> str:
    """One stored punch dimension (mm) as the table's metre string; blank when unset."""
    return "" if mm is None else f"{float(mm) / 1000:g}"


def _read_table(args: dict[str, Any]) -> dict[str, Any]:
    """Serve the joint-loads table rows as string cells, paged; any other table is `NOT_FOUND`.

    Lane 12: mirrors the real server's `safe_read_table` reply for the one table the adapter
    reads back (`TableReadData`: rows of `dict[str, str]`, XDim/YDim in metres).
    """
    _require_open()
    table_key = args["table_key"]
    if table_key != _JOINT_LOADS_TABLE:
        raise FakeError(
            "NOT_FOUND",
            f"Database table {table_key!r} was not found in the active model.",
            field="table_key",
            received=table_key,
            hint="Call safe_list_tables to inspect available SAFE table keys.",
        )
    fields = args.get("fields") or list(_JOINT_LOAD_COLUMNS)
    unknown = [field for field in fields if field not in _JOINT_LOAD_COLUMNS]
    if unknown:
        raise FakeError(
            "INVALID_ARGUMENT",
            f"Unknown field(s) for table {table_key!r}: {unknown}.",
            field="fields",
            received=unknown,
        )
    source = {
        "UniqueName": "object_name",
        "LoadPattern": "load_pattern",
        "FX": "fx_kN",
        "FY": "fy_kN",
        "FZ": "fz_kN",
        "MX": "mx_kNm",
        "MY": "my_kNm",
        "MZ": "mz_kNm",
    }
    full_rows: list[dict[str, str]] = []
    for row in STATE.model.get("assigned", []):
        if row.get("object_type") != "point" or row.get("load_type", "Force") != "Force":
            continue
        cells = {column: str(row.get(source[column], "")) for column in source}
        cells["XDim"] = _dim_cell(row.get("x_dim_mm"))
        cells["YDim"] = _dim_cell(row.get("y_dim_mm"))
        full_rows.append(cells)
    filters = args.get("filters") or {}
    for field, allowed in filters.items():
        wanted = {str(item) for item in allowed} if isinstance(allowed, list) else {str(allowed)}
        full_rows = [row for row in full_rows if row.get(field, "") in wanted]
    offset, limit = _validate_paging(args)
    total = len(full_rows)
    page = [{field: row.get(field, "") for field in fields} for row in full_rows[offset : offset + limit]]
    summary = {
        "count": len(page),
        "offset": offset,
        "limit": limit,
        "total": total,
        "truncated": (offset + len(page)) < total,
        "table_key": table_key,
        "units": STATE.present_units,
        "column_count": len(fields),
    }
    data = {
        "table_key": table_key,
        "version": 1,
        "units": STATE.present_units,
        "columns": list(fields),
        "column_units": {field: _JOINT_LOAD_UNITS[field] for field in fields},
        "rows": page,
    }
    return _success("safe_read_table", summary, data)


_COMBO_CODES: dict[str, int] = {
    "linear_add": 0,
    "envelope": 1,
    "abs_add": 2,
    "srss": 3,
    "range_add": 4,
}
"""Documented combination type codes of the served-but-unlisted define writes (plan 0017 T6)."""

_PATTERN_TYPES = (
    "Dead",
    "SuperDead",
    "Live",
    "ReduceLive",
    "Quake",
    "Wind",
    "Snow",
    "Other",
    "Temperature",
    "RoofLive",
    "Notional",
)
"""Documented load pattern types of the served-but-unlisted define writes (plan 0017 T6)."""


def _assigned_match(joint: Any, pattern: Any) -> Any:
    """Whether an assigned point Force row is the load of `joint` under `pattern`."""

    def matches(load: dict[str, Any]) -> bool:
        return (
            load.get("object_type") == "point"
            and load.get("object_name") == joint
            and load.get("load_pattern") == pattern
            and load.get("load_type") == "Force"
        )

    return matches


def _assign_joint_loads(args: dict[str, Any]) -> dict[str, Any]:
    """Replace or add point loads by (joint, pattern); an all-zero row clears the assignment.

    Punch dimensions ride on the assigned row (a documented deviation of the module
    docstring: the live server keeps them in the joint-loads table).
    """
    op_id = str(args["op_id"])
    _check_op_id(op_id)
    items = args["items"]
    joints = {row.get("name") for row in STATE.model.get("joints", [])}
    patterns = {row.get("name") for row in STATE.model.get("patterns", [])}
    seen: set[tuple[Any, Any]] = set()
    for index, item in enumerate(items):
        if item.get("mode") not in ("replace", "add"):
            raise FakeError(
                "INVALID_ARGUMENT",
                f"items[{index}].mode must be 'replace' or 'add'.",
                field=f"items[{index}].mode",
                received=item.get("mode"),
            )
        key = (item.get("joint"), item.get("pattern"))
        if key in seen:
            raise FakeError(
                "CONFLICT",
                "A joint and load pattern may appear only once per batch.",
                field="items",
                received=[item.get("joint"), item.get("pattern")],
            )
        seen.add(key)
        if item.get("joint") not in joints:
            raise FakeError(
                "NOT_FOUND",
                f"Joint {item.get('joint')!r} was not found.",
                field="joint",
                received=item.get("joint"),
            )
        if item.get("pattern") not in patterns:
            raise FakeError(
                "NOT_FOUND",
                f"Load pattern {item.get('pattern')!r} was not found.",
                field="pattern",
                received=item.get("pattern"),
            )
    planned = [
        {"kind": "joint_load", "name": f"{item.get('joint')}:{item.get('pattern')}", "index": index, "action": "assign"}
        for index, item in enumerate(items)
    ]

    def _apply() -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
        changed: list[dict[str, Any]] = []
        for item in items:
            joint, pattern = item.get("joint"), item.get("pattern")
            current = next((load for load in STATE.model["assigned"] if _assigned_match(joint, pattern)(load)), None)
            forces = [float(item[key]) for key in ("fx_kN", "fy_kN", "fz_kN")]
            moments = [float(item[key]) for key in ("mx_kNm", "my_kNm", "mz_kNm")]
            if item.get("mode") == "add" and current is not None:
                forces = [
                    mine + float(current.get(key, 0.0))
                    for mine, key in zip(forces, ("fx_kN", "fy_kN", "fz_kN"), strict=True)
                ]
                moments = [
                    mine + float(current.get(key, 0.0))
                    for mine, key in zip(moments, ("mx_kNm", "my_kNm", "mz_kNm"), strict=True)
                ]
            if all(value == 0.0 for value in (*forces, *moments)):
                STATE.model["assigned"] = [
                    load for load in STATE.model["assigned"] if not _assigned_match(joint, pattern)(load)
                ]
            else:
                row = {
                    "object_type": "point",
                    "object_name": joint,
                    "load_pattern": pattern,
                    "load_type": "Force",
                    "direction": 10,
                    "direction_name": "Gravity",
                    "csys": "Global",
                    "fx_kN": forces[0],
                    "fy_kN": forces[1],
                    "fz_kN": forces[2],
                    "mx_kNm": moments[0],
                    "my_kNm": moments[1],
                    "mz_kNm": moments[2],
                    "x_dim_mm": item.get("x_dim_mm"),
                    "y_dim_mm": item.get("y_dim_mm"),
                }
                if current is None:
                    STATE.model["assigned"].append(row)
                else:
                    STATE.model["assigned"][STATE.model["assigned"].index(current)] = row
            changed.append(
                {
                    "id": joint,
                    "kind": "joint_load",
                    "values": {
                        "pattern": pattern,
                        "forces_kN": forces,
                        "moments_kNm": moments,
                        "mode": item.get("mode"),
                    },
                }
            )
        return [], changed, [], {"action": "assign_joint_loads"}

    return _execute_write(
        "safe_assign_joint_loads",
        args,
        op_id=op_id,
        planned=planned,
        needs_open=True,
        needs_saved=False,
        needs_owned=False,
        destructive=False,
        dry_updates={"action": "assign_joint_loads"},
        dry_items=(
            [],
            [
                {"id": f"{item.get('joint')}", "kind": "joint_load", "values": {"pattern": item.get("pattern")}}
                for item in items
            ],
            [],
        ),
        apply=_apply,
    )


def _define_load_patterns(args: dict[str, Any]) -> dict[str, Any]:
    """Define load patterns; an identical pattern is a no-op, a differing one is CONFLICT.

    A defined pattern gains its matching analysis case (the server creates one when
    `add_analysis_case` is true, the default), so a combination can reference it as a case.
    """
    op_id = str(args["op_id"])
    _check_op_id(op_id)
    items = args["items"]
    for index, item in enumerate(items):
        if item.get("pattern_type") not in _PATTERN_TYPES:
            raise FakeError(
                "INVALID_ARGUMENT",
                f"Unknown load pattern type {item.get('pattern_type')!r}.",
                field=f"items[{index}].pattern_type",
                received=item.get("pattern_type"),
            )
    known = {str(row.get("name", "")).lower(): row for row in STATE.model.get("patterns", [])}
    for index, item in enumerate(items):
        name = str(item.get("name") or f"load_pattern-{op_id}-{index}")
        prev = known.get(name.lower())
        if prev is None:
            continue
        if str(prev.get("pattern_type")).lower() != str(item.get("pattern_type")).lower() or float(
            prev.get("self_weight_ratio", 0.0)
        ) != float(item.get("self_weight_ratio", 0.0)):
            raise FakeError(
                "CONFLICT",
                f"Load pattern {prev.get('name')!r} already exists with different settings.",
                field=f"items[{index}].name",
                received=name,
                hint=f"Use a different pattern name, or request the existing settings of {prev.get('name')!r}.",
            )
    planned = [
        {
            "kind": "load_pattern",
            "name": str(item.get("name") or f"load_pattern-{op_id}-{index}"),
            "index": index,
            "action": "create",
        }
        for index, item in enumerate(items)
    ]

    def _apply() -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
        created: list[dict[str, Any]] = []
        modified: list[dict[str, Any]] = []
        names = {str(row.get("name")) for row in STATE.model.get("patterns", [])}
        cases = {str(row.get("name")) for row in STATE.model.get("cases", [])}
        for index, item in enumerate(items):
            name = str(item.get("name") or f"load_pattern-{op_id}-{index}")
            row = {
                "name": name,
                "pattern_type": item.get("pattern_type"),
                "self_weight_ratio": item.get("self_weight_ratio", 0.0),
            }
            change = {"id": name, "kind": "load_pattern", "values": dict(row)}
            if name in names:
                STATE.model["patterns"] = [
                    row if str(entry.get("name")) == name else entry for entry in STATE.model["patterns"]
                ]
                modified.append(change)
            else:
                STATE.model["patterns"].append(row)
                names.add(name)
                created.append(change)
            if item.get("add_analysis_case", True) and name not in cases:
                STATE.model["cases"].append(
                    {"name": name, "case_type": "LinearStatic", "sub_type": 1, "design_type": 1, "auto": True}
                )
                cases.add(name)
        return created, modified, [], {"action": "define_load_patterns"}

    return _execute_write(
        "safe_define_load_patterns",
        args,
        op_id=op_id,
        planned=planned,
        needs_open=True,
        needs_saved=False,
        needs_owned=False,
        destructive=False,
        dry_updates={"action": "define_load_patterns"},
        dry_items=(
            [
                {
                    "id": str(item.get("name")),
                    "kind": "load_pattern",
                    "values": {"pattern_type": item.get("pattern_type")},
                }
                for item in items
            ],
            [],
            [],
        ),
        apply=_apply,
    )


def _define_load_combinations(args: dict[str, Any]) -> dict[str, Any]:
    """Define or replace load combinations; an unknown referenced case or combo is NOT_FOUND."""
    op_id = str(args["op_id"])
    _check_op_id(op_id)
    items = args["items"]
    for index, item in enumerate(items):
        if item.get("combo_type") not in _COMBO_CODES:
            raise FakeError(
                "INVALID_ARGUMENT",
                f"Unknown combination type {item.get('combo_type')!r}.",
                field=f"items[{index}].combo_type",
                received=item.get("combo_type"),
            )
    cases = {str(row.get("name")) for row in STATE.model.get("cases", [])}
    combos = {str(row.get("name")) for row in STATE.model.get("combos", [])}
    for index, item in enumerate(items):
        name = str(item.get("name") or f"load_combination-{op_id}-{index}")
        for component in item.get("components", []):
            if component.get("kind") == "case" and component.get("name") not in cases:
                raise FakeError(
                    "NOT_FOUND",
                    f"Load case {component.get('name')!r} referenced by combination {name!r} was not found.",
                    field="components.name",
                    received=component.get("name"),
                    hint="Define the load case first or inspect safe_list_load_cases.",
                )
            if component.get("kind") == "combo" and component.get("name") not in combos:
                raise FakeError(
                    "NOT_FOUND",
                    f"Nested load combination {component.get('name')!r} referenced by {name!r} was not found.",
                    field="components.name",
                    received=component.get("name"),
                    hint="Define referenced combinations earlier in the batch or before calling.",
                )
            if component.get("kind") not in ("case", "combo"):
                raise FakeError(
                    "INVALID_ARGUMENT",
                    f"Unknown combination component kind {component.get('kind')!r}.",
                    field="components.kind",
                    received=component.get("kind"),
                )
        combos.add(name)
    planned = [
        {
            "kind": "load_combination",
            "name": str(item.get("name") or f"load_combination-{op_id}-{index}"),
            "index": index,
            "action": "create",
        }
        for index, item in enumerate(items)
    ]

    def _apply() -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
        created: list[dict[str, Any]] = []
        modified: list[dict[str, Any]] = []
        names = {str(row.get("name")) for row in STATE.model.get("combos", [])}
        for index, item in enumerate(items):
            name = str(item.get("name") or f"load_combination-{op_id}-{index}")
            combo_type = str(item.get("combo_type"))
            row = {
                "name": name,
                "combo_type": _COMBO_CODES[combo_type],
                "combo_type_name": combo_type,
                "components": [
                    {"kind": component.get("kind"), "name": component.get("name"), "factor": component.get("factor")}
                    for component in item.get("components", [])
                ],
            }
            change = {"id": name, "kind": "load_combination", "values": dict(row)}
            if name in names:
                STATE.model["combos"] = [
                    row if str(entry.get("name")) == name else entry for entry in STATE.model["combos"]
                ]
                modified.append(change)
            else:
                STATE.model["combos"].append(row)
                names.add(name)
                created.append(change)
        return created, modified, [], {"action": "define_load_combinations"}

    return _execute_write(
        "safe_define_load_combinations",
        args,
        op_id=op_id,
        planned=planned,
        needs_open=True,
        needs_saved=False,
        needs_owned=False,
        destructive=False,
        dry_updates={"action": "define_load_combinations"},
        dry_items=(
            [
                {
                    "id": str(item.get("name")),
                    "kind": "load_combination",
                    "values": {"combo_type": item.get("combo_type")},
                }
                for item in items
            ],
            [],
            [],
        ),
        apply=_apply,
    )


_STATUS_LABELS = {1: "Not Run", 2: "Could Not Start", 3: "Not Finished", 4: "Finished"}
"""Documented per-case analysis status labels (the server's `safe_get_analysis_status` text)."""


def _run_analysis(args: dict[str, Any]) -> dict[str, Any]:
    """Run the analysis with `wait`, locking the model with current results.

    A model with no saved path is refused with `model_saved`, a non-ASCII path with
    `model_path_ascii` (the documented `safe_run_analysis` preconditions). A repeated
    `op_id` with the same inputs replays the stored result, with different inputs it is
    `CONFLICT` (the oplog rule of the other writes).
    """
    _require_open()
    _require_saved()
    path = str(STATE.model_path or "")
    if any(ord(char) > 127 for char in path):
        raise FakeError(
            "PRECONDITION_FAILED",
            f"Model path {path!r} is not ASCII; save to an ASCII path first.",
            precondition="model_path_ascii",
            field="path",
            received=path,
            hint="Save the model under an ASCII path (spec 0017 L11).",
        )
    _require_verified()
    op_id = str(args.get("op_id") or f"run_{STATE.mint_id()}")
    _check_op_id(op_id)
    wait = bool(args.get("wait", True))
    inputs = _canon_inputs({"op_id": op_id, "wait": wait})
    replayed = _journal_check(op_id, "safe_run_analysis", inputs)
    if replayed is not None:
        return replayed
    planned = [{"kind": "analysis", "name": "run", "index": 0, "action": "run"}]
    _journal_begin(op_id, "safe_run_analysis", inputs, planned)
    STATE.model_revision += 1
    if wait:
        STATE.locked = True
        STATE.analysis_current = True
        case_names = [str(row.get("name")) for row in STATE.model.get("cases", [])]
        combo_names = [str(row.get("name")) for row in STATE.model.get("combos", [])]
        STATE.analysis_cases = [
            {"case": name, "status_code": 4, "status_label": _STATUS_LABELS[4]} for name in (*case_names, *combo_names)
        ]
    data = {
        "started": True,
        "completed": wait,
        "saved_to": STATE.model_path,
        "locked": STATE.locked,
        "analysis_current": STATE.analysis_current,
        "cases": list(STATE.analysis_cases),
    }
    env = _success(
        "safe_run_analysis",
        {
            "op_id": op_id,
            "saved_to": STATE.model_path,
            "locked": STATE.locked,
            "analysis_current": STATE.analysis_current,
        },
        data,
    )
    _journal_complete(op_id, result=env)
    return env


def _analysis_status(args: dict[str, Any]) -> dict[str, Any]:
    """The raw per-case status codes with the lock and currency flags."""
    del args
    _require_open()
    finished = all(item.get("status_code") == 4 for item in STATE.analysis_cases)
    return _success(
        "safe_get_analysis_status",
        {
            "locked": STATE.locked,
            "analysis_current": STATE.analysis_current,
            "all_finished": finished,
            "case_count": len(STATE.analysis_cases),
        },
        {
            "locked": STATE.locked,
            "analysis_current": STATE.analysis_current,
            "all_finished": finished,
            "cases": list(STATE.analysis_cases),
        },
    )


def _analysis_messages(args: dict[str, Any]) -> dict[str, Any]:
    """The raw host messages of the last analysis run."""
    del args
    _require_open()
    return _success(
        "safe_get_analysis_messages",
        {"count": len(STATE.analysis_messages)},
        {"messages": list(STATE.analysis_messages)},
    )


def _results_selection(args: dict[str, Any]) -> tuple[list[str], list[str]]:
    """The stripped explicit case lists; `INVALID_ARGUMENT` when both are empty.

    A name the model never defined is `NOT_FOUND` (the server validates the selection
    against its load cases and combinations first).
    """
    cases = list(dict.fromkeys(str(name).strip() for name in (args.get("load_cases") or []) if str(name).strip()))
    combos = list(
        dict.fromkeys(str(name).strip() for name in (args.get("load_combinations") or []) if str(name).strip())
    )
    if not cases and not combos:
        raise FakeError(
            "INVALID_ARGUMENT",
            "At least one load case or load combination must be specified explicitly.",
            field="load_cases",
            hint="Provide load_cases and/or load_combinations "
            "(inspect with safe_list_load_cases / safe_list_load_combinations).",
        )
    known_cases = {str(row.get("name")) for row in STATE.model.get("cases", [])}
    missing_cases = [name for name in cases if name not in known_cases]
    if missing_cases:
        raise FakeError(
            "NOT_FOUND",
            f"Unknown load case(s): {', '.join(missing_cases)}.",
            field="load_cases",
            received=missing_cases,
            hint="Call safe_list_load_cases to inspect defined load cases.",
        )
    known_combos = {str(row.get("name")) for row in STATE.model.get("combos", [])}
    missing_combos = [name for name in combos if name not in known_combos]
    if missing_combos:
        raise FakeError(
            "NOT_FOUND",
            f"Unknown load combination(s): {', '.join(missing_combos)}.",
            field="load_combinations",
            received=missing_combos,
            hint="Call safe_list_load_combinations to inspect defined load combinations.",
        )
    return cases, combos


def _resolve_group(args: dict[str, Any]) -> tuple[set[str], set[str]] | None:
    """The `(points, areas)` of the requested group, or `None` with no group filter."""
    name = args.get("group")
    if name is None:
        return None
    for group in STATE.model.get("groups", []):
        if group.get("name") == name:
            return set(group.get("points", [])), set(group.get("areas", []))
    raise FakeError(
        "NOT_FOUND",
        f"Group {name!r} was not found in the active model.",
        field="group",
        received=name,
        hint="Call safe_list_groups to inspect defined group names.",
    )


def _soil_pressures(args: dict[str, Any]) -> dict[str, Any]:
    """Soil pressures for the selected cases, computing `pressure_kPa` from `ks` and `u3`."""
    _require_open()
    cases, combos = _results_selection(args)
    wanted = set(cases) | set(combos)
    members = _resolve_group(args)
    area = args.get("area")
    rows = []
    for row in STATE.model.get("soil_pressures", []):
        if row.get("load_case") not in wanted:
            continue
        if area is not None and row.get("area") != area:
            continue
        if members is not None and row.get("area") not in members[1] and row.get("joint") not in members[0]:
            continue
        rows.append({**row, "pressure_kPa": -float(row["ks_kN_m3"]) * (float(row["u3_mm"]) / 1000.0)})
    return _paged_list("safe_get_soil_pressures", args, rows)


def _base_reactions(args: dict[str, Any]) -> dict[str, Any]:
    """Base reactions for the selected cases with the host centroid."""
    _require_open()
    cases, combos = _results_selection(args)
    wanted = set(cases) | set(combos)
    stored = STATE.model.get("base_reactions", {})
    offset, limit = _validate_paging(args)
    items = [row for row in stored.get("items", []) if row.get("load_case") in wanted]
    total = len(items)
    sliced = items[offset : offset + limit]
    summary = {
        "count": len(sliced),
        "offset": offset,
        "limit": limit,
        "total": total,
        "truncated": (offset + len(sliced)) < total,
        "load_cases": cases,
        "load_combinations": combos,
    }
    if STATE.pop_fault("safe_get_base_reactions", {"partial_page"}):
        return _success(
            "safe_get_base_reactions",
            summary,
            {
                "centroid_x_mm": stored.get("centroid_x_mm", 0.0),
                "centroid_y_mm": stored.get("centroid_y_mm", 0.0),
                "centroid_z_mm": stored.get("centroid_z_mm", 0.0),
                "items": sliced,
            },
            complete=False,
        )
    return _success(
        "safe_get_base_reactions",
        summary,
        {
            "centroid_x_mm": stored.get("centroid_x_mm", 0.0),
            "centroid_y_mm": stored.get("centroid_y_mm", 0.0),
            "centroid_z_mm": stored.get("centroid_z_mm", 0.0),
            "items": sliced,
        },
    )


def _joint_reactions(args: dict[str, Any]) -> dict[str, Any]:
    """Joint reactions for the selected cases, with the joint and group filters."""
    _require_open()
    cases, combos = _results_selection(args)
    wanted = set(cases) | set(combos)
    members = _resolve_group(args)
    joint = args.get("joint")
    rows = []
    for row in STATE.model.get("joint_reactions", {}).get("items", []):
        if row.get("load_case") not in wanted:
            continue
        if joint is not None and row.get("joint") != joint:
            continue
        if members is not None and row.get("joint") not in members[0]:
            continue
        rows.append(row)
    return _paged_list("safe_get_joint_reactions", args, rows)


_READ_HANDLERS: dict[str, tuple[str, str]] = {
    "safe_list_stories": ("list", "stories"),
    "safe_list_grids": ("list", "grids"),
    "safe_list_joints": ("list", "joints"),
    "safe_list_frames": ("list", "frames"),
    "safe_get_frame_details": ("details", "frame_details"),
    "safe_list_areas": ("list", "areas"),
    "safe_get_area_details": ("details", "area_details"),
    "safe_list_area_sections": ("list", "area_sections"),
    "safe_list_materials": ("list", "materials"),
    "safe_list_spring_properties": ("list", "springs"),
    "safe_list_load_patterns": ("list", "patterns"),
    "safe_list_load_cases": ("list", "cases"),
    "safe_list_load_combinations": ("list", "combos"),
}
"""Served-but-unlisted read tool to (handler kind, model section)."""


def _dispatch(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Run one tool against the in-memory model."""
    if name == "safe_get_server_info":
        return _server_info(args)
    if name == "safe_get_model_status":
        return _model_status(args)
    if name == "safe_check_model":
        return _check_model(args)
    if name == "safe_reconcile_operation":
        return _reconcile(args)
    if name == "safe_create_model":
        return _create_model(args)
    if name == "safe_open_model":
        return _open_model(args)
    if name == "safe_save_model":
        return _save_model(args)
    if name == "safe_save_model_as":
        return _save_model_as(args)
    if name == "safe_close_model":
        return _close_model(args)
    if name == "safe_export_model":
        return _export_model(args)
    if name == "safe_get_assigned_loads":
        return _read_assigned(args)
    if name == "safe_read_table":
        return _read_table(args)
    if name == "safe_run_analysis":
        return _run_analysis(args)
    if name == "safe_get_analysis_status":
        return _analysis_status(args)
    if name == "safe_get_analysis_messages":
        return _analysis_messages(args)
    if name == "safe_get_soil_pressures":
        return _soil_pressures(args)
    if name == "safe_get_base_reactions":
        return _base_reactions(args)
    if name == "safe_get_joint_reactions":
        return _joint_reactions(args)
    if name == "safe_assign_joint_loads":
        return _assign_joint_loads(args)
    if name == "safe_define_load_patterns":
        return _define_load_patterns(args)
    if name == "safe_define_load_combinations":
        return _define_load_combinations(args)
    if name in _READ_HANDLERS:
        kind, key = _READ_HANDLERS[name]
        if kind == "details":
            return _read_details(name, key, args)
        return _read_list(name, key, args)
    raise AssertionError(f"allowlisted tool {name} has no fake handler")


def _call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    if SECOND_BOUND:
        raise FakeError(
            "HOST_LOCKED",
            f"SAFE instance (PID {PID}) is already locked by a live safe-mcp server.",
            hint="Stop the other safe-mcp server or bind to a different SAFE instance.",
        )
    if name not in TOOLS and name not in READ_SCHEMAS and name not in WRITE_SCHEMAS and name not in RESULT_SCHEMAS:
        raise FakeError("INVALID_ARGUMENT", f"Unknown tool: {name}.")
    _check_args(name, args)
    if STATE.pop_fault(name, {"crash_during_call"}):
        os._exit(1)
    if STATE.pop_fault(name, {"timeout_before_apply"}):
        STATE.persist_state()
        _leave_units_changed(STATE.pop_fault(name, {"units_left_changed"}))
        raise FakeError(
            "TIMEOUT_NO_EFFECT",
            f"Fake host call {name!r} timed out before dispatch.",
            retryable=True,
        )
    if name in WRITE_TOOLS:
        after = STATE.pop_fault(name, {"timeout_after_apply"})
        env = _dispatch(name, args)
        if after is not None:
            op_id = str(args.get("op_id", ""))
            entry = STATE.journal.get(op_id)
            if entry is not None:
                entry["status"] = "timed_out"
                entry["needs_reconcile"] = True
            _leave_units_changed(STATE.pop_fault(name, {"units_left_changed"}))
            STATE.persist_state()
            raise FakeError(
                "TIMEOUT_UNKNOWN_OUTCOME",
                f"Write host call {name!r} timed out while executing; reconcile before retrying (op_id {op_id!r}).",
                retryable=True,
                op_id=op_id or None,
                hint=f"Call safe_reconcile_operation(op_id={op_id!r}).",
            )
        _leave_units_changed(STATE.pop_fault(name, {"units_left_changed"}))
        STATE.persist_state()
        return env
    env = _dispatch(name, args)
    _leave_units_changed(STATE.pop_fault(name, {"units_left_changed"}))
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
    """Serve the tool list generated from ``schemas.json``."""
    del ctx, params
    return types.ListToolsResult(
        tools=[
            types.Tool(name=n, input_schema=s["input_schema"], output_schema=s["output_schema"])
            for n, s in TOOLS.items()
        ]
    )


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
    """Run one tool and answer in the safe-mcp envelope shape."""
    del ctx
    args = dict(params.arguments or {})
    try:
        return _reply(_call(params.name, args), error=False)
    except FakeError as error:
        return _reply({"ok": False, "error": _error_dict(error)}, error=True)
    finally:
        STATE.persist_state()
        _note(params.name, args)  # os._exit on crash_during_call skips this


async def main() -> None:
    """Serve over stdio until the client closes the pipe."""
    # Lane 12: the initialize version is the pinned server version, as the live server reports it,
    # so a preflight against the real pin passes (the library's own version did not).
    server: Server[Any] = Server(
        "safe-mcp-fake", version=SERVER_VERSION, on_list_tools=on_list_tools, on_call_tool=on_call_tool
    )
    try:
        async with stdio_server() as (read_stream, write_stream):
            await server.run(read_stream, write_stream, server.create_initialization_options())
    finally:
        _release_bind()


if __name__ == "__main__":
    asyncio.run(main())
