"""Synthetic sap2000-mcp server: a test double, never packaged (spec 0018 section 4.11).

Run as a script over stdio. The tool list is generated from ``schemas.json`` (the documented input
schemas of the 63 allowlisted ``sap_*`` tools at the pinned commit, with the toolset, timeout class,
output kind and annotations each tool is listed with). Replies follow the sap2000-mcp envelope shape:
a success envelope (``ok``, ``kind``, ``summary``, ``data``, ``complete``, ``warnings``, ``provenance``
with ``host`` carrying program, version, pid, path, ``model_id`` and ``model_revision``) as both
``structuredContent`` and one JSON text block, and ``isError`` with the failure envelope on failure.
The in-memory model holds the open state, the file path, ``model_id``, ``model_revision``, the present
units, unit verification, the derived-from lineage and the op journal. Boundary quantities pass through
unchanged: the fake stores and returns the suffixed values it is given and converts nothing (the live
host works in kN/mm/C, so the documented suffixes name the values as given).

Second bind: the first process holds ``<control-dir>/sap2000-mcp-fake.lock`` with its pid; a second
process whose owner pid is still alive answers every call with ``HOST_LOCKED``. At startup it also
writes the real server's per-instance lock record (`instance-<pid>.lock.json` under the
``--workspace`` in its argv) naming its own pid as ``server_pid``. Faults come from the
JSON control file named by the environment variable ``SAP2000_MCP_FAKE_CONTROL``::

    {"faults": [{"fault": "timeout_before_apply", "tool": "sap_save_model"}], "seed": {...}}

A fault fires once and is removed from the file. Faults: ``timeout_before_apply``,
``timeout_after_apply``, ``crash_during_call``, ``units_left_changed`` (with optional ``units``),
``conflict_on_save`` (the next save reports the externally changed file). The ``attached`` flag
marks the instance as attached (never launched by this server), so a file write that replaces or
closes the model is refused with ``host_owned``. The fake never touches the host program and imports
no ``sap2000-mcp`` code: every reply shape above is written fresh from the documented replies.
Documented deviations from the live server: ``sap_open_model`` requires a ``.SDB`` suffix and an
existing file (the live server opens through the host); the fake reports its own fixed version
``0.1.0`` for the pinned commit and host version ``26.0.0`` (pending owner acceptance);
``capabilities`` is the fixed launch-mode set; model ids are ``mdl_fakeNNNN`` (the live server
stamps ``mdl_<ULID>``); added ``by_coords`` frames and areas mint host joints ``J_fakeNNNN``
(the live host names them); area ``auto_select`` is always ``False``; physical-range bounds from the
input schemas are not re-checked (the documented semantic rules are); table rows are served only for
the Joint Coordinates, Material and Base Reactions tables while the other documented tables read
back empty.
"""

import asyncio
import hashlib
import json
import math
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

from mcp import types
from mcp.server import Server, ServerRequestContext
from mcp.server.stdio import stdio_server

SCHEMAS = json.loads((Path(__file__).resolve().parent / "schemas.json").read_text())
TOOLS: dict[str, dict[str, Any]] = {t["name"]: t["input_schema"] for t in SCHEMAS["tools"]}
META: dict[str, dict[str, Any]] = {
    t["name"]: {
        "timeoutClass": t["timeout_class"],
        "toolset": t["toolset"],
        "outputKind": t["output_kind"],
    }
    for t in SCHEMAS["tools"]
}
DESCRIPTIONS: dict[str, str] = {t["name"]: t["description"] for t in SCHEMAS["tools"]}
ANNOTATIONS: dict[str, dict[str, bool]] = {t["name"]: t["annotations"] for t in SCHEMAS["tools"]}
CONTROL = os.environ.get("SAP2000_MCP_FAKE_CONTROL")
EXPORT_BASE = os.environ.get("SAP2000_MCP_FAKE_EXPORT_DIR") or os.path.join(
    tempfile.gettempdir(), "sap2000-mcp-fake-exports"
)
PID = 4242  # the bound instance; the fake serves one instance with no target (spec 0018 section 4.2)
PROGRAM = "SAP2000"
VERSION = "26.0.0"  # the fake host version reported in provenance and status
SERVER_VERSION = "0.1.0"  # the server version at the pinned commit (spec 0018 section 4.1)
PRESENT_UNITS = "kN_mm_C"  # the fake's host working units (the server's WORKING_UNITS)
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
)  # the v1 toolsets of the allowlist (spec 0018 section 4.3)
# Lane 9b: the `capabilities` map of `sap_get_server_info` is the real server's per-operation support map
# (230 keys observed on the real server at the pinned commit, fake host mode; eight are False), not three
# invented flags.
_CAPABILITIES: dict[str, bool] = json.loads(
    (Path(__file__).resolve().parent / "capabilities.json").read_text(encoding="utf-8")
)
DEFAULT_LIMIT = 200  # every list tool defaults to 200 rows
MAX_LIMIT = 5000  # every list tool refuses a larger limit with LIMIT_EXCEEDED
MAX_WRITE_BATCH = 500  # every item-based write refuses a larger batch with LIMIT_EXCEEDED
OPEN_SUFFIX = ".sdb"  # sap_open_model serves only SAP2000 model files

# Documented output kinds per allowlisted tool (the `kind` of each success envelope).
KINDS: dict[str, str] = {name: META[name]["outputKind"] for name in TOOLS}

# Supported host-units labels (the server's HostUnits vocabulary, spec 0018 section 4.5).
HOST_UNITS = frozenset(
    {
        "lb_in_F",
        "lb_ft_F",
        "kip_in_F",
        "kip_ft_F",
        "kN_mm_C",
        "kN_m_C",
        "kgf_mm_C",
        "kgf_m_C",
        "N_mm_C",
        "N_m_C",
        "ton_mm_C",
        "ton_m_C",
        "kN_cm_C",
        "kgf_cm_C",
        "N_cm_C",
        "ton_cm_C",
    }
)

# Restraint presets to six booleans (the server's documented RestraintPreset mapping).
RESTRAINT_PRESETS: dict[str, tuple[bool, ...]] = {
    "fixed": (True, True, True, True, True, True),
    "pinned": (True, True, True, False, False, False),
    "roller_z": (False, False, True, False, False, False),
    "free": (False, False, False, False, False, False),
}
# Frame load direction names to host direction codes (the server's documented mapping).
_FRAME_DIRECTIONS: dict[str, int] = {
    "x": 4,
    "y": 5,
    "z": 6,
    "local1": 1,
    "local2": 2,
    "local3": 3,
    "gravity": 10,
}
# Area load direction names to host direction codes (the server's documented mapping).
_AREA_DIRECTIONS: dict[str, int] = {
    "gravity": 10,
    "projected_gravity": 11,
    "x": 4,
    "y": 5,
    "z": 6,
    "local1": 1,
    "local2": 2,
    "local3": 3,
}
# Verdict keys the design readers strip before tagging a row `source: host`.
_BANNED_VERDICT_KEYS = frozenset({"pass", "fail", "status_ok", "verdict", "ok_ratio"})

# Writes that run without the model lock (their preconditions name no model_unlocked).
LOCK_EXEMPT = frozenset(
    {
        "sap_create_model",
        "sap_open_model",
        "sap_close_model",
        "sap_save_model",
        "sap_save_model_as",
        "sap_set_run_cases",
        "sap_run_analysis",
        "sap_delete_analysis_results",
        "sap_run_design",
    }
)
# Every item-based write refuses more items with LIMIT_EXCEEDED.
WRITE_TOOLS = frozenset(
    {
        "sap_add_frames",
        "sap_add_areas",
        "sap_assign_frame_sections",
        "sap_assign_area_sections",
        "sap_assign_restraints",
        "sap_assign_joint_loads",
        "sap_assign_frame_loads",
        "sap_assign_area_loads",
        "sap_assign_frame_local_axes",
        "sap_assign_area_local_axes",
        "sap_define_materials",
        "sap_define_frame_sections",
        "sap_define_area_sections",
        "sap_define_load_patterns",
        "sap_define_load_cases",
        "sap_define_load_combinations",
        "sap_define_constraints",
        "sap_define_groups",
        "sap_define_coordinate_systems",
        "sap_define_mass_source",
        "sap_define_functions",
        "sap_delete_definitions",
        "sap_set_run_cases",
    }
)
# Destructive writes: confirm=true is required (CONFIRMATION_REQUIRED without it).
DESTRUCTIVE = frozenset(
    {
        "sap_create_model",
        "sap_open_model",
        "sap_close_model",
        "sap_delete_analysis_results",
        "sap_delete_definitions",
    }
)
# Lane 9b: at the pinned real commit every write's op_id is optional (the server generates a ULID);
# only sap_reconcile_operation requires one. This set names the tools that carry an op_id through
# the write pipeline (op log and idempotency).
REQUIRED_OP_ID = WRITE_TOOLS | {"sap_delete_analysis_results", "sap_reconcile_operation"}
# Preconditions that differ from the family default (spec 0018 section 4.8; the
# server's write pipeline). Reads need the model open; item-based writes need the
# model open, unlocked and units-verified.
_PRECONDITIONS: dict[str, tuple[str, ...]] = {
    "sap_create_model": (),
    "sap_open_model": (),
    "sap_close_model": ("open",),
    "sap_save_model": ("open", "saved", "verified"),
    "sap_save_model_as": ("open", "verified"),
    "sap_export_joint": ("open", "verified"),
    "sap_run_analysis": ("open", "saved", "ascii", "verified"),
    "sap_delete_analysis_results": ("open", "verified"),
    "sap_run_design": ("open", "current", "verified"),
    "sap_get_server_info": (),
    "sap_reconcile_operation": (),
    "sap_check_model": (),
    "sap_get_model_status": (),
}


def _preconditions(tool: str) -> tuple[str, ...]:
    """The fake's precondition names for one tool."""
    if tool in _PRECONDITIONS:
        return _PRECONDITIONS[tool]
    if tool in WRITE_TOOLS or tool in DESTRUCTIVE:
        return ("open", "unlocked", "verified")
    return ("open",)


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
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable
        self.precondition = precondition
        self.hint = hint
        self.host_code = host_code
        self.host_method = host_method
        self.details = details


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
    if error.details is not None:
        payload["details"] = error.details
    return payload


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
    }
    return summary, page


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
            "No SAP2000 model is currently open.",
            precondition="model_open",
            hint="Call sap_create_model or sap_open_model first.",
        )


def _require_saved() -> None:
    """Raise PRECONDITION_FAILED (model_saved) with no saved file path."""
    if STATE.model_path is None:
        raise FakeError(
            "PRECONDITION_FAILED",
            "The model has no saved file path on disk.",
            precondition="model_saved",
            hint="Call sap_save_model_as first.",
        )


def _require_current() -> None:
    """Raise PRECONDITION_FAILED (analysis_current) without current results."""
    if not STATE.analysis_current:
        raise FakeError(
            "PRECONDITION_FAILED",
            "Current analysis results are missing or stale for this model revision.",
            precondition="analysis_current",
            hint="Run sap_run_analysis before reading design results.",
        )


def _require_verified() -> None:
    """Raise PRECONDITION_FAILED (units_verified) for unverified unit state."""
    if not STATE.units_verified:
        raise FakeError(
            "PRECONDITION_FAILED",
            f"Model unit state is {STATE.units_state!r} and must be verified before writing.",
            precondition="units_verified",
            hint="Verify the model units, then write again.",
        )


def _require_unlocked(tool: str) -> None:
    """Raise PRECONDITION_FAILED (model_unlocked) for a locked write outside the exempt set."""
    if STATE.locked and tool not in LOCK_EXEMPT:
        raise FakeError(
            "PRECONDITION_FAILED",
            "The model is locked by analysis results.",
            precondition="model_unlocked",
            hint="Call sap_delete_analysis_results (confirm:true). This deletes all analysis results.",
        )


def _require_owned(tool: str) -> None:
    """Raise PRECONDITION_FAILED (host_owned) when an attached instance owns the model."""
    if STATE.attached and tool in ("sap_create_model", "sap_open_model", "sap_close_model"):
        raise FakeError(
            "PRECONDITION_FAILED",
            "Refusing to replace or close an attached SAP2000 instance model.",
            precondition="host_owned",
            hint="Relaunch with --host-mode launch; runs never use --host-mode attach.",
        )


def _require_ascii_path() -> None:
    """Raise PRECONDITION_FAILED (model_path_ascii) with no path or a non-ASCII path (lane 9b: the
    real server requires an ASCII model path before running analysis)."""
    if STATE.model_path is None or not STATE.model_path.isascii():
        raise FakeError(
            "PRECONDITION_FAILED",
            "Required precondition 'model_path_ascii' is not satisfied.",
            precondition="model_path_ascii",
            hint="Save a copy of the model in an ASCII-only path before running analysis.",
        )


def _check_precondition(pre: str, tool: str) -> None:
    if pre == "open":
        _require_open()
    elif pre == "saved":
        _require_saved()
    elif pre == "ascii":
        _require_ascii_path()
    elif pre == "current":
        _require_current()
    elif pre == "verified":
        _require_verified()
    elif pre == "unlocked":
        _require_unlocked(tool)
    else:  # the table above names every precondition the fake checks
        raise AssertionError(f"unknown precondition {pre}")


def _seeded_state() -> dict[str, Any]:
    """The default model: two frames on four joints, one area, typed definitions."""
    joints = [
        {"name": "J1", "label": "J1", "x_mm": 0.0, "y_mm": 0.0, "z_mm": 0.0, "csys": "Global", "restraint": [True] * 6},
        {
            "name": "J2",
            "label": "J2",
            "x_mm": 6000.0,
            "y_mm": 0.0,
            "z_mm": 0.0,
            "csys": "Global",
            "restraint": [True] * 6,
        },
        {
            "name": "J3",
            "label": "J3",
            "x_mm": 0.0,
            "y_mm": 0.0,
            "z_mm": 3500.0,
            "csys": "Global",
            "restraint": [False] * 6,
        },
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
    return {
        "units": PRESENT_UNITS,
        "units_verified": True,
        "model_open": True,
        "model_path": None,
        "model_id": "mdl_fake0001",
        "model_revision": 0,
        "derived_from": None,
        "dirty": False,
        "locked": False,
        "has_results": False,
        "analysis_current": False,
        "run_flags": {"Dead": True, "Live": True},
        "case_status": {
            "Dead": {"case_name": "Dead", "status_code": 1, "status_name": "Not Run"},
            "Live": {"case_name": "Live", "status_code": 1, "status_name": "Not Run"},
        },
        "designed": [],
        "joints": joints,
        "frames": [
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
        ],
        "areas": [
            {
                "name": "A1",
                "points": ["J1", "J2", "J4", "J3"],
                "section": "SLAB-200",
                "local_axes_angle_deg": 0.0,
                "local_axes_advanced": False,
            },
        ],
        "frame_sections": [
            {"name": "FSEC-R", "material": "C30", "shape": {"kind": "rectangle", "depth_mm": 400.0, "width_mm": 400.0}},
        ],
        "area_sections": [
            {"name": "SLAB-200", "material": "C30", "section_type": "shell", "membrane_thickness_mm": 200.0},
        ],
        "materials": [
            {
                "name": "C30",
                "material_type": "concrete",
                "elastic_modulus_MPa": 30000.0,
                "poisson_ratio": 0.2,
                "thermal_coeff_per_C": 0.00001,
                "unit_weight_kN_m3": 25.0,
                "fc_MPa": 30.0,
            },
        ],
        "load_patterns": [
            {"name": "Dead", "pattern_type": "dead", "self_weight_multiplier_ratio": 1.0},
            {"name": "Live", "pattern_type": "live", "self_weight_multiplier_ratio": 0.0},
        ],
        "load_cases": [
            {
                "name": "Dead",
                "case_type": "linear_static",
                "initial_case": "",
                "loads": [{"load_type": "load_pattern", "load_name": "Dead", "scale_factor_ratio": 1.0}],
            },
            {
                "name": "Live",
                "case_type": "linear_static",
                "initial_case": "",
                "loads": [{"load_type": "load_pattern", "load_name": "Live", "scale_factor_ratio": 1.0}],
            },
        ],
        "load_combinations": [
            {
                "name": "ULS",
                "combo_type": "linear_add",
                "components": [
                    {"kind": "case", "name": "Dead", "scale_factor": 1.2},
                    {"kind": "case", "name": "Live", "scale_factor": 1.6},
                ],
            },
        ],
        "groups": [
            {
                "name": "ALL",
                "color": 0,
                "for_selection": True,
                "for_section_cut": True,
                "for_steel_design": True,
                "for_concrete_design": True,
                "for_static_nl_active_stage": False,
                "for_auto_seismic_output": False,
                "for_auto_wind_output": False,
                "for_mass_and_weight": True,
            },
        ],
        "coordinate_systems": [
            {
                "name": "Global",
                "origin_x_mm": 0.0,
                "origin_y_mm": 0.0,
                "origin_z_mm": 0.0,
                "rz_deg": 0.0,
                "ry_deg": 0.0,
                "rx_deg": 0.0,
            },
        ],
        "constraints": [],
        "functions": [],
        "mass_sources": [],
        "section_cuts": [
            {"name": "SC1", "group": "ALL", "cut_type": 1, "cut_type_name": "SAP2000 default"},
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
        ],
        "design_combinations": {
            "steel": [
                {
                    "name": "DSTL1",
                    "strength_selected": True,
                    "deflection_selected": False,
                    "supports_deflection": True,
                    "design_kind": "steel",
                }
            ],
            "concrete": [
                {
                    "name": "DCON1",
                    "strength_selected": True,
                    "deflection_selected": False,
                    "supports_deflection": False,
                    "design_kind": "concrete",
                }
            ],
        },
        "design_results": {"steel": [], "concrete": []},
        "journal": {},
        "id_counter": 2,
        "joint_counter": 100,
    }


class State:
    """The in-memory model, session and journal of the fake (boundary units pass through)."""

    def __init__(self) -> None:
        control = json.loads(Path(CONTROL).read_text()) if CONTROL else {}
        self.attached = bool(control.get("attached", False))
        self.persist = bool(control.get("persist_model", False))
        seed: dict[str, Any] = control.get("seed", {})
        state = _seeded_state()
        state.update(seed)
        self.units: str = state["units"]
        self.units_verified = bool(state["units_verified"])
        self.units_state = "verified" if self.units_verified else "unit_state_unknown"
        self.model_open = bool(state["model_open"])
        self.model_path: str | None = state["model_path"]
        self.model_id: str | None = state["model_id"]
        self.model_revision = int(state["model_revision"])
        self.derived_from: str | None = state["derived_from"]
        self.dirty = bool(state["dirty"])
        self.locked = bool(state["locked"])
        self.has_results = bool(state["has_results"])
        self.analysis_current = bool(state["analysis_current"])
        self.run_flags: dict[str, bool] = dict(state["run_flags"])
        self.case_status: dict[str, dict[str, Any]] = dict(state["case_status"])
        self.designed: list[str] = list(state["designed"])
        self._id_counter = int(state["id_counter"])
        self._joint_counter = int(state["joint_counter"])
        self.joints: list[dict[str, Any]] = state["joints"]
        self.frames: list[dict[str, Any]] = state["frames"]
        self.areas: list[dict[str, Any]] = state["areas"]
        self.frame_sections: list[dict[str, Any]] = state["frame_sections"]
        self.area_sections: list[dict[str, Any]] = state["area_sections"]
        self.materials: list[dict[str, Any]] = state["materials"]
        self.load_patterns: list[dict[str, Any]] = state["load_patterns"]
        self.load_cases: list[dict[str, Any]] = state["load_cases"]
        self.load_combinations: list[dict[str, Any]] = state["load_combinations"]
        self.groups: list[dict[str, Any]] = state["groups"]
        self.coordinate_systems: list[dict[str, Any]] = state["coordinate_systems"]
        self.constraints: list[dict[str, Any]] = state["constraints"]
        self.functions: list[dict[str, Any]] = state["functions"]
        self.mass_sources: list[dict[str, Any]] = state["mass_sources"]
        self.section_cuts: list[dict[str, Any]] = state["section_cuts"]
        self.assigned_loads: list[dict[str, Any]] = state["assigned_loads"]
        self.design_combinations: dict[str, list[dict[str, Any]]] = state["design_combinations"]
        self.design_results: dict[str, list[dict[str, Any]]] = state["design_results"]
        self.journal: dict[str, dict[str, Any]] = dict(state["journal"])
        if control.get("model") is not None:
            self._load_snapshot(dict(control["model"]))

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

    def mint_joint(self) -> str:
        """Mint the next deterministic host joint name for by-coords creation."""
        name = f"J_fake{self._joint_counter:04d}"
        self._joint_counter += 1
        return name

    def _snapshot(self) -> dict[str, Any]:
        """The seed-shaped model, flags and journal for crash-matrix restarts."""
        return {
            "units": self.units,
            "units_verified": self.units_verified,
            "units_state": self.units_state,
            "model_open": self.model_open,
            "model_path": self.model_path,
            "model_id": self.model_id,
            "model_revision": self.model_revision,
            "derived_from": self.derived_from,
            "dirty": self.dirty,
            "locked": self.locked,
            "has_results": self.has_results,
            "analysis_current": self.analysis_current,
            "run_flags": self.run_flags,
            "case_status": self.case_status,
            "designed": self.designed,
            "id_counter": self._id_counter,
            "joint_counter": self._joint_counter,
            "joints": self.joints,
            "frames": self.frames,
            "areas": self.areas,
            "frame_sections": self.frame_sections,
            "area_sections": self.area_sections,
            "materials": self.materials,
            "load_patterns": self.load_patterns,
            "load_cases": self.load_cases,
            "load_combinations": self.load_combinations,
            "groups": self.groups,
            "coordinate_systems": self.coordinate_systems,
            "constraints": self.constraints,
            "functions": self.functions,
            "mass_sources": self.mass_sources,
            "section_cuts": self.section_cuts,
            "assigned_loads": self.assigned_loads,
            "design_combinations": self.design_combinations,
            "design_results": self.design_results,
            "journal": self.journal,
        }

    def _load_snapshot(self, saved: dict[str, Any]) -> None:
        """Restore storage from a persisted snapshot (no conversion)."""
        for key, value in saved.items():
            if hasattr(self, key):
                setattr(self, key, value)
        self.units_state = "verified" if self.units_verified else "unit_state_unknown"

    def persist_state(self) -> None:
        """Write the model, flags and journal back to the control file (crash-matrix runs)."""
        if not CONTROL or not self.persist:
            return
        path = Path(CONTROL)
        data = json.loads(path.read_text())
        data["model"] = self._snapshot()
        path.write_text(json.dumps(data))


STATE = State()


def _provenance(tool: str, summary: dict[str, Any] | None = None) -> dict[str, Any]:
    host: dict[str, Any] = {
        "program": PROGRAM,
        "version": VERSION,
        "pid": PID,
        "model_path": STATE.model_path,
        "model_id": STATE.model_id,
    }
    # Lane 9b: the real server stamps host.model_revision only on writes and on the status and
    # check reads; plain reads and reconcile omit it (the envelope field is None and excluded).
    if (summary is not None and "model_revision" in summary) or tool in (
        "sap_get_model_status",
        "sap_check_model",
    ):
        host["model_revision"] = STATE.model_revision
    return {
        "tool": f"sap2000-mcp/{tool}",
        "tool_version": SERVER_VERSION,
        "host": host,
        "adapter": "com",
        "started_at": STARTED_AT,
        "duration_ms": 0,
    }


def _success(
    tool: str,
    summary: dict[str, Any],
    data: dict[str, Any],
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
        "provenance": _provenance(tool, summary),
    }


def _det_name(op_id: str, index: int, prefix: str, explicit: str | None) -> str:
    """The deterministic host name for one created object (the server's oplog rule)."""
    if explicit:
        return explicit
    digest = hashlib.sha256(f"{op_id}:{index}".encode()).hexdigest()[:12]
    return f"{prefix}_{digest}"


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
    if entry["status"] in ("unknown_timeout", "pending") or entry.get("needs_reconcile"):
        raise FakeError(
            "CONFLICT",
            f"op_id {op_id!r} is in {entry['status']!r} state; call sap_reconcile_operation first.",
            hint=f"Call sap_reconcile_operation(op_id={op_id!r}).",
        )
    stored = dict(entry["result"])
    stored_warnings = list(stored.get("warnings", []))
    stored_warnings.append(
        {
            "code": "HOST_WARNING",
            "message": (
                f"Replayed the stored result of op_id {op_id!r}; no host call was "
                "made. Use a new op_id to run it again."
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


def _journal_complete(op_id: str, *, status: str, result: dict[str, Any] | None) -> None:
    entry = STATE.journal[op_id]
    entry["status"] = status
    entry["result"] = result
    entry["needs_reconcile"] = status in ("unknown_timeout", "failed")
    entry["revision_after"] = STATE.model_revision


def _precheck(
    tool: str, args: dict[str, Any], *, batch: bool
) -> tuple[str, dict[str, Any], dict[str, Any] | None, bool]:
    """The pipeline head: shape checks, confirm, and the journal replay check.

    Write handlers run this before any state-dependent validation so a repeated
    op_id replays before validation can refuse the already-applied state, like
    the server's idempotency check runs before its plan step. Returns the op_id,
    the journaled inputs, a replayed envelope (or None) and the dry_run flag.
    """
    if batch:
        items = args.get("items", [])
        if not isinstance(items, list) or not items:
            raise FakeError(
                "INVALID_ARGUMENT",
                f"Batch 'items' for {tool} must contain at least one element.",
            )
        if len(items) > MAX_WRITE_BATCH:
            raise FakeError(
                "LIMIT_EXCEEDED",
                f"Write batch size {len(items)} exceeds maximum {MAX_WRITE_BATCH}.",
                hint=f"Split the batch into chunks of at most {MAX_WRITE_BATCH} items.",
            )
    if tool in DESTRUCTIVE and not args.get("confirm"):
        raise FakeError(
            "CONFIRMATION_REQUIRED",
            f"Destructive operation {tool!r} requires confirm=true.",
            hint="Pass confirm=true after reviewing (or run with dry_run=true).",
        )
    op_id = args.get("op_id")
    if not op_id:
        if tool == "sap_reconcile_operation":
            raise FakeError(
                "INVALID_ARGUMENT",
                "Required argument 'op_id' is missing or blank for sap_reconcile_operation.",
                hint="Pass the op_id of the write to reconcile.",
            )
        if batch:
            # Lane 9b: the real server generates a ULID when a write omits op_id ("Omit to let the
            # server generate a ULID"); the harness keeps sending its own journaled op_id. Minting
            # into `args` keeps the handler's planning precheck and the pipeline precheck on one id.
            op_id = _mint_op_id(tool)
            args["op_id"] = op_id
        else:
            return "", {}, None, bool(args.get("dry_run", False))
    op_id = str(op_id)
    inputs = _canon_inputs(args)
    if bool(args.get("dry_run", False)):
        if op_id in STATE.journal:
            raise FakeError(
                "CONFLICT",
                f"Operation id {op_id!r} was already used.",
                hint="Generate a fresh op_id for different inputs.",
            )
        return op_id, inputs, None, True
    return op_id, inputs, _journal_check(op_id, tool, inputs), False


def _dry_run_envelope(tool: str, op_id: str, planned: list[dict[str, Any]]) -> dict[str, Any]:
    """The dry_run envelope: the planned change set, nothing mutated."""
    created = [p for p in planned if p["action"] == "create"]
    deleted = [p for p in planned if p["action"] in ("delete", "remove")]
    modified = [p for p in planned if p not in created and p not in deleted]
    change_set = {
        "created": created,
        "modified": modified,
        "deleted": deleted,
        "model_revision": STATE.model_revision,
    }
    summary = {
        "created": len(created),
        "modified": len(modified),
        "deleted": len(deleted),
        "model_revision": STATE.model_revision,
        "dry_run": True,
    }
    data: dict[str, Any] = {
        "op_id": op_id,
        "model_id": STATE.model_id,
        "dry_run": True,
        "change_set": change_set,
    }
    return _success(tool, summary, data)


def _write_envelope(
    tool: str,
    op_id: str,
    change_set: dict[str, Any],
    *,
    details_fn: Any = None,
    warnings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """The applied-write envelope with counts over the change set."""
    summary = {
        "created": len(change_set.get("created", [])),
        "modified": len(change_set.get("modified", [])),
        "deleted": len(change_set.get("deleted", [])),
        "model_revision": STATE.model_revision,
        "dry_run": False,
    }
    data: dict[str, Any] = {
        "op_id": op_id,
        "model_id": STATE.model_id,
        "dry_run": False,
        "change_set": change_set,
    }
    if details_fn is not None:
        data.update(details_fn())
    return _success(tool, summary, data, warnings=warnings)


def _mint_op_id(tool: str) -> str:
    """An op_id for tools where the caller may omit it (file, analysis, design)."""
    return f"op_{tool[4:]}_{STATE.mint_id()}"


def _execute_write(
    tool: str,
    args: dict[str, Any],
    *,
    plan: list[dict[str, Any]],
    apply: Any = None,
    details_fn: Any = None,
) -> dict[str, Any]:
    """The generic write pipeline: limits, confirm, journal, preconditions, apply.

    ``plan`` holds the planned items (kind/name/action) validated by the caller;
    the caller runs ``_precheck`` first so a repeated op_id replays before any
    state-dependent validation, like the server's idempotency check runs before
    its plan step. ``apply`` mutates the model and returns the read-back
    change-set lists; the revision bump and journaling happen here.
    """
    op_id, inputs, replayed, dry_run = _precheck(tool, args, batch=True)
    if dry_run:
        for pre in _preconditions(tool):
            _check_precondition(pre, tool)
        return _dry_run_envelope(tool, op_id, plan)
    if replayed is not None:
        return replayed
    for pre in _preconditions(tool):
        _check_precondition(pre, tool)
    _require_owned(tool)
    planned = plan
    _journal_begin(op_id, tool, inputs, planned)
    try:
        read_back = apply() if apply is not None else {"created": [], "modified": [], "deleted": []}
    except FakeError:
        _journal_complete(op_id, status="failed", result=None)
        raise
    STATE.model_revision += 1
    STATE.dirty = True
    STATE.analysis_current = False
    change_set = {
        "created": list(read_back.get("created", [])),
        "modified": list(read_back.get("modified", [])),
        "deleted": list(read_back.get("deleted", [])),
        "model_revision": STATE.model_revision,
    }
    env = _write_envelope(tool, op_id, change_set, details_fn=details_fn)
    _journal_complete(op_id, status="completed", result=env)
    return env


def _find_joint(name: str) -> dict[str, Any] | None:
    for joint in STATE.joints:
        if joint["name"] == name:
            return joint
    return None


def _must_joint(name: str) -> dict[str, Any]:
    """Return one joint by name; the caller resolved it a moment earlier."""
    joint = _find_joint(name)
    assert joint is not None
    return joint


def _resolve_joint(ref: Any, *, host_method: str) -> str:
    """Resolve a joint reference (unique name or explicit label) to a unique name."""
    if not isinstance(ref, dict):
        raise FakeError(
            "INVALID_ARGUMENT",
            "A joint reference names 'name' or 'label'.",
            host_method=host_method,
        )
    name = ref.get("name")
    label = ref.get("label")
    if name:
        if _find_joint(str(name)) is None:
            raise FakeError(
                "NOT_FOUND",
                f"Joint {name!r} was not found.",
                host_method=host_method,
            )
        return str(name)
    if label:
        for joint in STATE.joints:
            if joint.get("label") == label:
                return str(joint["name"])
        raise FakeError(
            "NOT_FOUND",
            f"Joint label {label!r} was not found.",
            host_method=host_method,
        )
    raise FakeError(
        "INVALID_ARGUMENT",
        "A joint reference names 'name' or 'label'.",
        host_method=host_method,
    )


# Stable type numbers the fake reports in list rows (the SAP2000 API numbering,
# service/define.py LoadPatternType: super_dead and reduce_live carry underscores).
_PATTERN_TYPE_NUM = {
    "dead": 1,
    "super_dead": 2,
    "live": 3,
    "reduce_live": 4,
    "quake": 5,
    "wind": 6,
    "snow": 7,
    "other": 8,
    "move": 9,
    "temperature": 10,
    "roof_live": 11,
    "notional": 12,
    "pattern_live": 13,
    "wave": 14,
    "braking": 15,
    "centrifugal": 16,
    "friction": 17,
    "ice": 18,
    "wind_on_live": 19,
    "horizontal_earth_pressure": 20,
    "vertical_earth_pressure": 21,
    "earth_surcharge": 22,
    "temperature_gradient": 26,
    "settlement": 27,
    "shrinkage": 28,
    "creep": 29,
    "water_load_pressure": 30,
    "prestress": 34,
    "construction": 39,
    "quake_drift": 61,
    "quake_vertical_only": 62,
}
_CASE_TYPE_NUM = {
    "linear_static": 1,
    "nonlinear_static": 2,
    "modal_eigen": 3,
    "modal_ritz": 3,
    "response_spectrum": 4,
    "buckling": 10,
}
_CASE_TYPE_NAME = {
    "linear_static": "Linear Static",
    "nonlinear_static": "Nonlinear Static",
    "modal_eigen": "Modal Eigen",
    "modal_ritz": "Modal Ritz",
    "response_spectrum": "Response Spectrum",
    "buckling": "Buckling",
}
_MATERIAL_TYPE_NUM = {"steel": 1, "concrete": 2, "aluminum": 3, "coldformed": 4}
_MATERIAL_TYPE_NAME = {"steel": "Steel", "concrete": "Concrete", "aluminum": "Aluminum"}
_CONSTRAINT_TYPE_NUM = {
    "body": 1,
    "diaphragm": 2,
    "plate": 3,
    "rod": 4,
    "beam": 5,
    "equal": 6,
    "local": 7,
    "weld": 8,
    "line": 13,
}
_SHAPE_TYPE_NUM = {
    "rectangle": 8,
    "circle": 9,
    "pipe": 7,
    "tube": 6,
    "i_section": 1,
    "channel": 2,
    "tee": 3,
    "angle": 4,
    "general": 10,
    "sd_section": 13,
}


def _joint_item(joint: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": joint["name"],
        "label": joint.get("label"),
        "x_mm": joint["x_mm"],
        "y_mm": joint["y_mm"],
        "z_mm": joint["z_mm"],
        "csys": joint.get("csys", "Global"),
        "restraint": list(joint["restraint"]),
    }


def _frame_item(frame: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": frame["name"],
        "label": frame.get("label"),
        "point1": frame["point1"],
        "point2": frame["point2"],
        "section": frame["section"],
        "auto_select": bool(frame.get("auto_select", False)),
    }


def _lists(tool: str, args: dict[str, Any]) -> dict[str, Any]:
    """The paged list readers over the in-memory model."""
    offset, limit = _check_paging(args)
    names = args.get("names")
    if tool == "sap_list_joints":
        items = [_joint_item(j) for j in STATE.joints]
        if names:
            items = [i for i in items if i["name"] in names]
        labels = args.get("labels")
        if labels:
            items = [i for i in items if (i.get("label") or "") in labels]
        for key, field in (
            ("x_min_mm", "x_mm"),
            ("x_max_mm", "x_mm"),
            ("y_min_mm", "y_mm"),
            ("y_max_mm", "y_mm"),
            ("z_min_mm", "z_mm"),
            ("z_max_mm", "z_mm"),
        ):
            bound = args.get(key)
            if bound is not None:
                below = key.endswith("_min_mm")
                items = [i for i in items if (i[field] >= bound if below else i[field] <= bound)]
        if args.get("has_restraint") is not None:
            wanted = bool(args["has_restraint"])
            items = [i for i in items if any(i["restraint"]) == wanted]
    elif tool == "sap_list_frames":
        items = [_frame_item(f) for f in STATE.frames]
        if names:
            items = [i for i in items if i["name"] in names]
        for key in ("section", "point1", "point2"):
            if args.get(key) is not None:
                items = [i for i in items if i[key] == args[key]]
    elif tool == "sap_list_areas":
        items = [{"name": a["name"], "points": list(a["points"]), "section": a["section"]} for a in STATE.areas]
        if names:
            items = [i for i in items if i["name"] in names]
        if args.get("section") is not None:
            items = [i for i in items if i["section"] == args["section"]]
    elif tool == "sap_list_materials":
        items = [
            {
                "name": m["name"],
                "material_type": _MATERIAL_TYPE_NUM.get(str(m.get("material_type", "")).lower(), 0),
                "material_type_name": _MATERIAL_TYPE_NAME.get(
                    str(m.get("material_type", "")).lower(), str(m.get("material_type", ""))
                ),
                "is_user_defined": True,
                "isotropic": True,
            }
            for m in STATE.materials
        ]
        if names:
            items = [i for i in items if i["name"] in names]
        if args.get("material_type") is not None:
            items = [i for i in items if i["material_type"] == args["material_type"]]
    elif tool == "sap_list_frame_sections":
        items = [
            {
                "name": s["name"],
                "property_type": _SHAPE_TYPE_NUM.get(s["shape"]["kind"], 0),
                "property_type_name": s["shape"]["kind"],
                "material": s["material"],
                "shape": s["shape"].get("name_in_file", ""),
            }
            for s in STATE.frame_sections
        ]
        if names:
            items = [i for i in items if i["name"] in names]
        if args.get("material") is not None:
            items = [i for i in items if i["material"] == args["material"]]
        if args.get("property_type") is not None:
            items = [i for i in items if i["property_type"] == args["property_type"]]
    elif tool == "sap_list_area_sections":
        items = [
            {
                "name": s["name"],
                "section_type": 1 if s.get("section_type", "shell") == "shell" else 2,
                "section_type_name": "Shell" if s.get("section_type", "shell") == "shell" else "Plane",
                "material": s["material"],
                "thickness_mm": s.get("membrane_thickness_mm", s.get("thickness_mm", 0.0)),
            }
            for s in STATE.area_sections
        ]
        if names:
            items = [i for i in items if i["name"] in names]
        if args.get("material") is not None:
            items = [i for i in items if i["material"] == args["material"]]
        if args.get("section_type") is not None:
            items = [i for i in items if i["section_type"] == args["section_type"]]
    elif tool == "sap_list_load_patterns":
        items = [
            {
                "name": p["name"],
                "pattern_type": _PATTERN_TYPE_NUM.get(str(p["pattern_type"]).lower(), 8),
                "pattern_type_name": p["pattern_type"],
                "self_weight_multiplier": p["self_weight_multiplier_ratio"],
            }
            for p in STATE.load_patterns
        ]
        if names:
            items = [i for i in items if i["name"] in names]
        if args.get("pattern_type") is not None:
            items = [i for i in items if i["pattern_type"] == args["pattern_type"]]
    elif tool == "sap_list_load_cases":
        items = [
            {
                "name": c["name"],
                "case_type": _CASE_TYPE_NUM.get(c["case_type"], 0),
                "case_type_name": _CASE_TYPE_NAME.get(c["case_type"], c["case_type"]),
                "status": 4 if STATE.analysis_current else 1,
                "status_name": "Finished" if STATE.analysis_current else "Not Run",
                "run_flag": STATE.run_flags.get(c["name"], False),
                "status_code": 4 if STATE.analysis_current else 1,
            }
            for c in STATE.load_cases
        ]
        if names:
            items = [i for i in items if i["name"] in names]
        if args.get("case_type") is not None:
            items = [i for i in items if i["case_type"] == args["case_type"]]
    elif tool == "sap_list_load_combinations":
        items = [
            {
                "name": c["name"],
                "combo_type": 0,
                "combo_type_name": c.get("combo_type", "linear_add"),
                # The list view carries `scale_factor` (service/read.py); stored rows from the
                # define echo carry `scale_factor_ratio` (service/define.py `_load_combo_readback`).
                "components": [
                    {
                        "kind": comp["kind"],
                        "name": comp["name"],
                        "scale_factor": comp.get("scale_factor", comp.get("scale_factor_ratio", 0.0)),
                    }
                    for comp in c["components"]
                ],
            }
            for c in STATE.load_combinations
        ]
        if names:
            items = [i for i in items if i["name"] in names]
        if args.get("combo_type") is not None:
            items = [i for i in items if i["combo_type"] == args["combo_type"]]
    elif tool == "sap_list_groups":
        items = [{"name": g["name"], "count": None} for g in STATE.groups]
        if names:
            items = [i for i in items if i["name"] in names]
    elif tool == "sap_list_constraints":
        items = [
            {
                "name": c["name"],
                "constraint_type": _CONSTRAINT_TYPE_NUM.get(str(c.get("constraint_type", "body")).lower(), 0),
                "constraint_type_name": c.get("constraint_type", "body"),
            }
            for c in STATE.constraints
        ]
        if names:
            items = [i for i in items if i["name"] in names]
        if args.get("constraint_type") is not None:
            items = [i for i in items if i["constraint_type"] == args["constraint_type"]]
    elif tool == "sap_list_coordinate_systems":
        items = [
            {
                "name": c["name"],
                "is_global": c["name"].upper() == "GLOBAL",
                "origin_x_mm": c["origin_x_mm"],
                "origin_y_mm": c["origin_y_mm"],
                "origin_z_mm": c["origin_z_mm"],
            }
            for c in STATE.coordinate_systems
        ]
        if args.get("csys_type") is not None and args["csys_type"] != 0:
            items = []
    elif tool == "sap_list_section_cuts":
        items = [dict(s) for s in STATE.section_cuts]
        if names:
            items = [i for i in items if i["name"] in names]
        if args.get("group") is not None:
            items = [i for i in items if i.get("group") == args["group"]]
    else:  # dispatch names every allowlisted list tool
        raise AssertionError(f"no list handler for {tool}")
    summary, page = _paged(items, offset, limit)
    return _success(tool, summary, {"items": page})


def _details(tool: str, args: dict[str, Any]) -> dict[str, Any]:
    """Frame, area and joint-connectivity details (label lookup only for joints)."""
    name = args.get("name")
    label = args.get("label")
    if not name and not label:
        raise FakeError("INVALID_ARGUMENT", "Provide 'name' or 'label'.")
    if tool == "sap_get_frame_details":
        if label and not name:
            raise FakeError(
                "NOT_SUPPORTED_BY_VERSION",
                "Frame label lookup is not supported by this SAP2000 version.",
                hint="Provide the unique frame 'name'.",
            )
        frame = next((f for f in STATE.frames if f["name"] == name), None)
        if frame is None:
            raise FakeError("NOT_FOUND", f"Frame {name!r} was not found.")
        point1 = _must_joint(frame["point1"])
        point2 = _must_joint(frame["point2"])
        data = {
            "name": frame["name"],
            "point1": _joint_item(point1),
            "point2": _joint_item(point2),
            "section": frame["section"],
            "auto_select": bool(frame.get("auto_select", False)),
            "local_axes_angle_deg": frame.get("local_axes_angle_deg", 0.0),
            "local_axes_advanced": bool(frame.get("local_axes_advanced", False)),
            "transformation_matrix": ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)),
            "insertion_point": {
                "cardinal_point": 10,
                "mirror2": False,
                "stiffness_transform": False,
                "offset1_mm": (0.0, 0.0, 0.0),
                "offset2_mm": (0.0, 0.0, 0.0),
                "csys": "Global",
            },
            "releases": {
                "i_end": [False] * 6,
                "j_end": [False] * 6,
                "start_value": [0.0] * 6,
                "end_value": [0.0] * 6,
            },
            "end_length_offset": None,
            "modifiers": [1.0] * 8,
        }
        return _success(tool, {"name": data["name"]}, data)
    if tool == "sap_get_area_details":
        if label and not name:
            raise FakeError(
                "NOT_SUPPORTED_BY_VERSION",
                "Area label lookup is not supported by this SAP2000 version.",
                hint="Provide the unique area 'name'.",
            )
        area = next((a for a in STATE.areas if a["name"] == name), None)
        if area is None:
            raise FakeError("NOT_FOUND", f"Area {name!r} was not found.")
        points = [_joint_item(_must_joint(p)) for p in area["points"]]
        assert all(p is not None for p in points)
        data = {
            "name": area["name"],
            "points": points,
            "section": area["section"],
            "local_axes_angle_deg": area.get("local_axes_angle_deg", 0.0),
            "local_axes_advanced": bool(area.get("local_axes_advanced", False)),
            "modifiers": [1.0] * 10,
        }
        return _success(tool, {"name": data["name"], "point_count": len(points)}, data)
    resolved = str(name) if name else _resolve_joint({"label": label}, host_method="PointObj.GetNameFromLabel")
    joint = _find_joint(resolved)
    if joint is None:  # _resolve_joint already refused unknown names
        raise FakeError("NOT_FOUND", f"Joint {resolved!r} was not found.")
    items: list[dict[str, Any]] = []
    for frame in STATE.frames:
        if frame["point1"] == resolved:
            items.append(
                {
                    "object_type": "frame",
                    "type_name": "Frame",
                    "object_name": frame["name"],
                    "point_number": 1,
                    "end": "I",
                }
            )
        if frame["point2"] == resolved:
            items.append(
                {
                    "object_type": "frame",
                    "type_name": "Frame",
                    "object_name": frame["name"],
                    "point_number": 2,
                    "end": "J",
                }
            )
    for area in STATE.areas:
        for index, point in enumerate(area["points"]):
            if point == resolved:
                items.append(
                    {
                        "object_type": "area",
                        "type_name": "Area",
                        "object_name": area["name"],
                        "point_number": index + 1,
                        "end": "",
                    }
                )
    return _success(
        tool,
        {"joint": resolved, "count": len(items)},
        {"joint": resolved, "items": items},
    )


def _assigned_loads(args: dict[str, Any]) -> dict[str, Any]:
    """Assigned loads for one object, optionally filtered by pattern, with paging."""
    object_type = str(args["object_type"])
    if object_type not in ("joint", "frame", "area", "cable", "solid", "tendon"):
        raise FakeError(
            "INVALID_ARGUMENT",
            f"Unknown object_type {object_type!r}.",
        )
    name = args.get("name")
    label = args.get("label")
    resolved = name
    if resolved is None and label:
        if object_type != "joint":
            raise FakeError(
                "NOT_SUPPORTED_BY_VERSION",
                f"Label lookup is not supported for {object_type} assigned loads.",
                hint="Provide the unique object 'name'.",
            )
        resolved = _resolve_joint({"label": label}, host_method="PointObj.GetNameFromLabel")
    items = [
        dict(record)
        for record in STATE.assigned_loads
        if record["object_type"] == object_type
        and (resolved is None or record["object_name"] == resolved)
        and (args.get("load_pattern") is None or record["load_pattern"] == args["load_pattern"])
    ]
    offset, limit = _check_paging(args)
    summary, page = _paged(items, offset, limit)
    return _success("sap_get_assigned_loads", summary, {"items": page})


def _selection(args: dict[str, Any]) -> dict[str, Any]:
    """The current selection (the fake selects nothing; no select tool is served)."""
    del args
    data: dict[str, Any] = {
        "points": [],
        "frames": [],
        "cables": [],
        "tendons": [],
        "areas": [],
        "solids": [],
        "links": [],
        "other": [],
    }
    return _success("sap_get_selection", {"count": 0}, data)


def _issue(severity: str, code: str, kind: str, subject_id: str, message: str) -> dict[str, Any]:
    return {"severity": severity, "code": code, "subject": {"kind": kind, "id": subject_id}, "message": message}


def _check_model(args: dict[str, Any]) -> dict[str, Any]:
    """Deterministic model-integrity findings over the in-memory model."""
    del args
    issues: list[dict[str, Any]] = []
    joints = {j["name"]: j for j in STATE.joints}
    frames = {f["name"]: f for f in STATE.frames}
    sections = {s["name"] for s in STATE.frame_sections}
    for frame in frames.values():
        if not frame["section"].strip():
            issues.append(
                _issue(
                    "error",
                    "FRAME_WITHOUT_SECTION",
                    "frame",
                    frame["name"],
                    f"Frame {frame['name']!r} has no section assignment.",
                )
            )
        elif frame["section"] not in sections:
            issues.append(
                _issue(
                    "error",
                    "FRAME_WITHOUT_SECTION",
                    "frame",
                    frame["name"],
                    f"Frame {frame['name']!r} references missing section {frame['section']!r}.",
                )
            )
        if frame["point1"] == frame["point2"]:
            issues.append(
                _issue(
                    "error",
                    "FRAME_ZERO_LENGTH",
                    "frame",
                    frame["name"],
                    f"Frame {frame['name']!r} connects point {frame['point1']!r} to itself.",
                )
            )
    for area in STATE.areas:
        if not area["section"].strip():
            issues.append(
                _issue(
                    "error",
                    "AREA_WITHOUT_SECTION",
                    "area",
                    area["name"],
                    f"Area {area['name']!r} has no section assignment.",
                )
            )
    connected: set[str] = set()
    for frame in frames.values():
        connected.update((frame["point1"], frame["point2"]))
    for area in STATE.areas:
        connected.update(area["points"])
    for name in sorted(joints):
        if name not in connected:
            issues.append(
                _issue("warning", "JOINT_UNCONNECTED", "joint", name, f"Joint {name!r} is not connected to any object.")
            )
    coordinates: dict[tuple[float, float, float], list[str]] = {}
    for name, joint in joints.items():
        key = (joint["x_mm"], joint["y_mm"], joint["z_mm"])
        coordinates.setdefault(key, []).append(name)
    for coord_names in coordinates.values():
        if len(coord_names) > 1:
            for name in sorted(coord_names):
                others = ", ".join(sorted(set(coord_names) - {name}))
                issues.append(
                    _issue(
                        "error", "JOINT_DUPLICATE", "joint", name, f"Joint {name!r} shares coordinates with {others}."
                    )
                )
    endpoints: dict[tuple[str, str], list[str]] = {}
    for name, frame in frames.items():
        endpoints.setdefault(tuple(sorted((frame["point1"], frame["point2"]))), []).append(name)
    for dup in endpoints.values():
        if len(dup) > 1:
            for name in sorted(dup):
                issues.append(
                    _issue(
                        "error",
                        "FRAME_DUPLICATE",
                        "frame",
                        name,
                        f"Frame {name!r} duplicates another frame between the same points.",
                    )
                )
    restraints = [j["restraint"] for j in joints.values()]
    if restraints and not any(any(r) for r in restraints):
        issues.append(
            _issue(
                "error",
                "STRUCTURE_WITHOUT_RESTRAINTS",
                "model",
                "model",
                "No joint in the model has an active restraint.",
            )
        )
    elif restraints and not any(all(r) for r in restraints):
        issues.append(
            _issue(
                "warning",
                "ACTIVE_DOF_UNRESTRAINED",
                "model",
                "model",
                "No joint restrains all active degrees of freedom.",
            )
        )
    combos = STATE.load_combinations
    known = {c["name"] for c in STATE.load_cases} | {c["name"] for c in combos}
    for combo in combos:
        for comp in combo["components"]:
            if comp["kind"] in ("case", "combo") and comp["name"] not in known:
                issues.append(
                    _issue(
                        "error",
                        "COMBINATION_MISSING_REFERENCE",
                        "load_combination",
                        combo["name"],
                        f"Combination {combo['name']!r} references missing {comp['kind']} {comp['name']!r}.",
                    )
                )
    has_modal = any(c["case_type"] in ("modal_eigen", "modal_ritz") for c in STATE.load_cases)
    if has_modal and not STATE.mass_sources:
        issues.append(
            _issue(
                "warning", "MASS_SOURCE_MISSING", "model", "model", "A modal case exists but no mass source is defined."
            )
        )
    if not STATE.units_verified:
        issues.append(
            _issue(
                "error", "UNIT_STATE_UNKNOWN", "model", "model", "Units could not be verified in their original state."
            )
        )
    if STATE.model_path is not None and not STATE.model_path.isascii():
        issues.append(
            _issue(
                "warning",
                "MODEL_PATH_NOT_ASCII",
                "model",
                "model",
                "The model file path contains non-ASCII characters.",
            )
        )
    issues.sort(key=lambda item: (item["code"], item["subject"]["id"]))
    errors = sum(1 for item in issues if item["severity"] == "error")
    warnings = sum(1 for item in issues if item["severity"] == "warning")
    infos = sum(1 for item in issues if item["severity"] == "info")
    return _success(
        "sap_check_model",
        {"errors": errors, "warnings": warnings, "infos": infos, "clean": not issues},
        {"model_id": STATE.model_id, "issues": issues},
    )


def _exists(kind: str, name: str) -> bool:
    """Name existence for reconcile and read-back, by planned-item kind."""
    if kind == "model":
        return STATE.model_open
    if kind == "joint":
        return _find_joint(name) is not None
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
        return any(c["name"] == name for c in STATE.load_combinations)
    if kind == "constraint":
        return any(c["name"] == name for c in STATE.constraints)
    if kind == "function":
        return any(f["name"] == name for f in STATE.functions)
    if kind == "mass_source":
        return any(m["name"] == name for m in STATE.mass_sources)
    if kind == "group":
        return any(g["name"] == name for g in STATE.groups)
    if kind == "coordinate_system":
        return any(c["name"] == name for c in STATE.coordinate_systems)
    if kind == "section_cut":
        return any(s["name"] == name for s in STATE.section_cuts)
    if kind == "design":
        return name in STATE.designed
    if kind == "design_run":
        return name in STATE.designed
    if kind == "analysis":
        return STATE.has_results
    if kind == "analysis_results":
        return not STATE.locked
    if kind in ("joint_load", "frame_load", "area_load", "load"):
        return any(ld["object_name"] == name for ld in STATE.assigned_loads)
    if kind == "model_file":
        return STATE.model_path == name or STATE.model_open
    if kind == "joint_package":
        return Path(name).is_dir()
    return False


def _reconcile(args: dict[str, Any]) -> dict[str, Any]:
    """Compare an op_id's planned items against the model: applied, partial or not_applied."""
    op_id = str(args["op_id"])
    entry = STATE.journal.get(op_id)
    if entry is None:
        raise FakeError("NOT_FOUND", f"No operation log entry for op_id {op_id!r}.", details={"op_id": op_id})
    applied: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    evidence: list[dict[str, Any]] = []
    for item in entry["planned_items"]:
        kind = str(item.get("kind", ""))
        name = str(item.get("name", ""))
        action = str(item.get("action", "modify"))
        found = _exists(kind, name)
        done = (not found) if action in ("delete", "remove") else found
        evidence.append({"kind": kind, "name": name, "action": action, "present": done})
        (applied if done else missing).append({"kind": kind, "name": name, "action": action})
    if not missing:
        status = "applied"
    elif not applied:
        status = "not_applied"
    else:
        status = "partial"
    entry["status"] = "completed" if status == "applied" else "failed"
    entry["needs_reconcile"] = False
    return _success(
        "sap_reconcile_operation",
        {
            "op_id": op_id,
            "status": status,
            "applied_count": len(applied),
            "missing_count": len(missing),
        },
        {
            "op_id": op_id,
            "status": status,
            "applied_items": applied,
            "missing_items": missing,
            "evidence": evidence,
        },
    )


_CREATE_TEMPLATES = frozenset({"blank", "beam", "2d_frame", "3d_frame", "solid_block", "wall"})
_CREATE_LENGTH_PARAMS = frozenset(
    {
        "span_length_mm",
        "story_height_mm",
        "bay_width_mm",
        "bay_width_x_mm",
        "bay_width_y_mm",
        "x_width_mm",
        "y_width_mm",
        "height_mm",
        "division_width_x_mm",
        "division_width_z_mm",
    }
)
_CREATE_PASSTHROUGH_PARAMS = frozenset(
    {
        "temp_type",
        "number_spans",
        "number_storys",
        "number_bays",
        "number_bays_x",
        "number_bays_y",
        "number_x_divisions",
        "number_y_divisions",
        "number_z_divisions",
        "restraint",
        "beam",
        "column",
        "brace",
        "area",
        "solid",
    }
)


def _model_info() -> dict[str, Any]:
    return {
        "model_path": STATE.model_path,
        "is_saved": STATE.model_path is not None and not STATE.dirty,
        "locked": STATE.locked,
        "present_units": STATE.units,
        "version": VERSION,
        "version_number": 26.0,
        "joint_count": len(STATE.joints),
        "frame_count": len(STATE.frames),
        "cable_count": 0,
        "tendon_count": 0,
        "area_count": len(STATE.areas),
        "solid_count": 0,
        "link_count": 0,
    }


def _reset_model(*, path: str | None, derived_from: str | None) -> None:
    """Open a fresh in-memory model: new id, revision zero, unlocked, no results."""
    STATE.model_open = True
    STATE.model_path = path
    STATE.model_id = STATE.mint_id()
    STATE.model_revision = 0
    STATE.derived_from = derived_from
    STATE.dirty = False
    STATE.locked = False
    STATE.has_results = False
    STATE.analysis_current = False
    STATE.units_verified = True
    STATE.units_state = "verified"


def _create_model(args: dict[str, Any]) -> dict[str, Any]:
    """Create a blank or template model in explicit caller units."""
    _, _, replayed, _ = _precheck("sap_create_model", args, batch=False)
    if replayed is not None:
        return replayed
    template = str(args.get("template", "blank"))
    if template == "grid_only":
        raise FakeError(
            "NOT_SUPPORTED_BY_VERSION",
            "SAP2000 v26 does not expose a grid-only model creation.",
            host_method="File.NewGridOnly",
        )
    if template not in _CREATE_TEMPLATES:
        raise FakeError(
            "INVALID_ARGUMENT",
            f"Unsupported model template {template!r}.",
            details={"template": template, "supported": sorted(_CREATE_TEMPLATES)},
        )
    units = str(args.get("units", "kN_m_C"))
    if units not in HOST_UNITS:
        raise FakeError(
            "INVALID_ARGUMENT",
            f"Unsupported model units {units!r}.",
            details={"units": units, "supported": sorted(HOST_UNITS)},
        )
    for key in args.get("template_params") or {}:
        if key in _CREATE_LENGTH_PARAMS:
            value = (args["template_params"])[key]
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                raise FakeError(
                    "INVALID_ARGUMENT",
                    f"Template length parameter {key!r} must be a finite positive number.",
                )
            numeric = float(value)
            if not math.isfinite(numeric) or numeric <= 0.0:
                raise FakeError(
                    "OUT_OF_RANGE",
                    f"Template length parameter {key!r} must be positive and finite.",
                )
        elif key not in _CREATE_PASSTHROUGH_PARAMS:
            raise FakeError("INVALID_ARGUMENT", f"Unknown template parameter {key!r}.")

    def apply() -> dict[str, list[dict[str, Any]]]:
        _reset_model(path=None, derived_from=None)
        STATE.units = units
        STATE.joints = []
        STATE.frames = []
        STATE.areas = []
        STATE.frame_sections = []
        STATE.area_sections = []
        STATE.materials = []
        STATE.load_patterns = []
        STATE.load_cases = []
        STATE.load_combinations = []
        STATE.constraints = []
        STATE.functions = []
        STATE.mass_sources = []
        STATE.assigned_loads = []
        STATE.design_results = {"steel": [], "concrete": []}
        return {"created": [], "modified": [{"kind": "model", "name": "new"}], "deleted": []}

    return _execute_simple_write(
        "sap_create_model",
        args,
        plan=[{"kind": "model", "name": "new", "action": "create"}],
        apply=apply,
        details_fn=lambda: {"notice": "Empty models have no default frame sections.", "model_info": _model_info()},
    )


def _open_model(args: dict[str, Any]) -> dict[str, Any]:
    """Open a .SDB model file; refused on an attached host."""
    _, _, replayed, _ = _precheck("sap_open_model", args, batch=False)
    if replayed is not None:
        return replayed
    path = str(args["path"])
    if not path.lower().endswith(OPEN_SUFFIX):
        raise FakeError(
            "INVALID_ARGUMENT",
            f"Model file {path!r} has unsupported extension; use .SDB.",
        )
    if not args.get("dry_run") and not Path(path).is_file():
        raise FakeError("NOT_FOUND", f"Model file {path!r} was not found.")

    def apply() -> dict[str, list[dict[str, Any]]]:
        _reset_model(path=path, derived_from=None)
        return {
            "created": [],
            "modified": [{"kind": "model_file", "name": path}],
            "deleted": [],
        }

    env = _execute_simple_write(
        "sap_open_model",
        args,
        plan=[{"kind": "model_file", "name": path, "action": "open"}],
        apply=apply,
        details_fn=lambda: {"path": path, "model_info": _model_info(), "notice": f"Opened model file {path!r}."},
    )
    return env


def _save_model(args: dict[str, Any]) -> dict[str, Any]:
    """Save the open model; a save keeps analysis results."""
    _, _, replayed, _ = _precheck("sap_save_model", args, batch=False)
    if replayed is not None:
        return replayed
    if STATE.pop_fault("sap_save_model", {"conflict_on_save"}) is not None:
        raise FakeError(
            "CONFLICT",
            f"File {STATE.model_path!r} changed on disk since the last server read or save.",
            hint="Re-open or use sap_save_model_as to avoid overwriting external edits.",
        )

    def apply() -> dict[str, list[dict[str, Any]]]:
        STATE.dirty = False
        return {
            "created": [],
            "modified": [{"kind": "model_file", "name": STATE.model_path or ""}],
            "deleted": [],
        }

    env = _execute_simple_write(
        "sap_save_model",
        args,
        plan=[{"kind": "model_file", "name": STATE.model_path or "current", "action": "save"}],
        apply=apply,
        details_fn=lambda: {
            "saved_to": STATE.model_path,
            "path": STATE.model_path,
            "analysis_results_preserved": STATE.has_results,
            "notice": ("Saving changes the model file on disk; analysis results survive a save."),
        },
        clear_currency=False,
    )
    return env


def _save_model_as(args: dict[str, Any]) -> dict[str, Any]:
    """Save to a new path, minting a new model id with derived_from lineage."""
    _, _, replayed, _ = _precheck("sap_save_model_as", args, batch=False)
    if replayed is not None:
        return replayed
    dest = str(args["path"])
    if Path(dest).exists() and not args.get("confirm"):
        raise FakeError(
            "CONFLICT",
            f"Target model file {dest!r} already exists.",
            details={"path": dest},
        )

    def apply() -> dict[str, list[dict[str, Any]]]:
        STATE.derived_from = STATE.model_id
        STATE.model_path = dest
        STATE.model_id = STATE.mint_id()
        STATE.dirty = False
        return {
            "created": [],
            "modified": [{"kind": "model_file", "name": dest}],
            "deleted": [],
        }

    return _execute_simple_write(
        "sap_save_model_as",
        args,
        plan=[{"kind": "model_file", "name": dest, "action": "save_as"}],
        apply=apply,
        details_fn=lambda: {
            "saved_to": dest,
            "path": dest,
            "analysis_results_preserved": STATE.has_results,
            "notice": ("Saving changes the model file on disk; analysis results survive a save."),
        },
        clear_currency=False,
    )


def _close_model(args: dict[str, Any]) -> dict[str, Any]:
    """Close the open model (optionally saving first)."""

    def apply() -> dict[str, list[dict[str, Any]]]:
        if args.get("save"):
            STATE.dirty = False
        STATE.model_open = False
        return {"created": [], "modified": [{"kind": "model", "name": "closed"}], "deleted": []}

    return _execute_simple_write(
        "sap_close_model",
        args,
        plan=[{"kind": "model", "name": "current", "action": "close"}],
        apply=apply,
        details_fn=lambda: {"notice": "The current model was closed.", "model_info": _model_info()},
    )


def _export_joint(args: dict[str, Any]) -> dict[str, Any]:
    """Write a deterministic sasaah.joint/1 exchange package for one joint."""
    _, _, replayed, _ = _precheck("sap_export_joint", args, batch=False)
    if replayed is not None:
        return replayed
    joint = str(args["joint"])
    if _find_joint(joint) is None:
        raise FakeError("NOT_FOUND", f"Joint {joint!r} was not found.")
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", joint).strip(".") or "joint"
    package = Path(EXPORT_BASE) / "sasaah.joint" / "1" / safe

    def apply() -> dict[str, list[dict[str, Any]]]:
        point = _find_joint(joint)
        assert point is not None
        package.mkdir(parents=True, exist_ok=True)
        (package / "manifest.json").write_text(
            json.dumps(
                {"format": "sasaah.joint/1", "joint": joint, "files": ["joint.json"]},
                sort_keys=True,
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        (package / "joint.json").write_text(
            json.dumps(
                {"name": joint, "x_mm": point["x_mm"], "y_mm": point["y_mm"], "z_mm": point["z_mm"]},
                sort_keys=True,
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        return {
            "created": [],
            "modified": [{"kind": "joint_package", "name": str(package)}],
            "deleted": [],
        }

    return _execute_simple_write(
        "sap_export_joint",
        args,
        plan=[{"kind": "joint_package", "name": str(package), "action": "export"}],
        apply=apply,
        details_fn=lambda: {
            "package_path": str(package),
            "joint": joint,
            "files": ["joint.json"],
            "saved_to": str(package),
        },
        clear_currency=False,
    )


def _server_info(args: dict[str, Any]) -> dict[str, Any]:
    """The connected server-info shape with the v1 toolsets."""
    del args
    data = {
        "server_name": "sap2000-mcp",
        "server_version": SERVER_VERSION,
        "enabled_toolsets": list(TOOLSETS),
        "host_mode": "launch" if not STATE.attached else "attach",
        "connected": True,
        "host_version": VERSION,
        "adapter": "com",
        "capabilities": dict(_CAPABILITIES),
        "running_instances": [{"pid": PID, "model_path": STATE.model_path, "version": VERSION}],
        "saved_plans_count": 0,
    }
    return _success(
        "sap_get_server_info",
        {
            "server_version": SERVER_VERSION,
            "connected": True,
            "host_version": VERSION,
            "adapter": "com",
            "enabled_toolsets": list(TOOLSETS),
            "running_instances_count": 1,
            "saved_plans_count": 0,
        },
        data,
    )


def _case_status_items() -> list[dict[str, Any]]:
    """One status row per load case (finished once an analysis ran)."""
    return [
        {
            "case_name": case["name"],
            "status_code": 4 if STATE.analysis_current else 1,
            "status_name": "Finished" if STATE.analysis_current else "Not Run",
        }
        for case in STATE.load_cases
    ]


def _set_run_cases(args: dict[str, Any]) -> dict[str, Any]:
    """Set per-case run flags through the write pipeline."""
    _, _, replayed, _ = _precheck("sap_set_run_cases", args, batch=True)
    if replayed is not None:
        return replayed
    items = args["items"]
    known = {case["name"] for case in STATE.load_cases}
    seen: set[str] = set()
    planned: list[dict[str, Any]] = []
    preview: list[dict[str, Any]] = []
    for item in items:
        case = item["case"]
        if case in seen:
            raise FakeError(
                "CONFLICT",
                f"Duplicate load case {case!r} in batch request.",
                host_method="Analyze.SetRunCaseFlag",
            )
        seen.add(case)
        if case not in known:
            raise FakeError(
                "NOT_FOUND",
                f"Load case {case!r} was not found.",
                host_method="Analyze.SetRunCaseFlag",
            )
        planned.append({"kind": "analysis", "name": f"run_case:{case}", "action": "write", "run": bool(item["run"])})
        preview.append({"case": case, "run": bool(item["run"])})

    def apply() -> dict[str, list[dict[str, Any]]]:
        for item in items:
            STATE.run_flags[item["case"]] = bool(item["run"])
        modified = [{"case": item["case"], "run": bool(item["run"])} for item in items]
        return {"created": [], "modified": modified, "deleted": []}

    return _execute_write("sap_set_run_cases", args, plan=planned, apply=apply)


def _analysis_status(args: dict[str, Any]) -> dict[str, Any]:
    """Per-case analysis status with the model lock state."""
    del args
    items = _case_status_items()
    finished = bool(items) and all(item["status_code"] == 4 for item in items)
    return _success(
        "sap_get_analysis_status",
        {"count": len(items), "all_finished": finished},
        {
            "all_finished": finished,
            "items": items,
            "locked": STATE.locked,
            "saved_to": STATE.model_path,
        },
    )


def _run_analysis(args: dict[str, Any]) -> dict[str, Any]:
    """Run the solver synchronously, or report started for wait:false."""
    _, _, replayed, _ = _precheck("sap_run_analysis", args, batch=False)
    if replayed is not None:
        return replayed
    cases = list(args.get("cases") or [])
    known = {case["name"] for case in STATE.load_cases}
    for case in cases:
        if case not in known:
            raise FakeError(
                "NOT_FOUND",
                f"Load case {case!r} was not found.",
                host_method="Analyze.SetRunCaseFlag",
            )
    wait = bool(args.get("wait", True))
    planned = [{"kind": "analysis", "name": "run", "action": "run"}]

    def apply() -> dict[str, list[dict[str, Any]]]:
        if cases:
            selected = set(cases)
            for case in STATE.run_flags:
                STATE.run_flags[case] = case in selected
        if not wait:
            return {"created": [], "modified": _case_status_items(), "deleted": []}
        STATE.has_results = True
        STATE.analysis_current = True
        STATE.locked = True
        return {"created": [], "modified": _case_status_items(), "deleted": []}

    return _execute_simple_write(
        "sap_run_analysis",
        args,
        plan=planned,
        apply=apply,
        details_fn=lambda: {
            "saved_to": STATE.model_path,
            "wait": wait,
            "status": "finished" if wait else "started",
            "items": _case_status_items(),
            "all_finished": STATE.analysis_current,
            "locked": STATE.locked,
        },
        clear_currency=False,
    )


def _delete_analysis_results(args: dict[str, Any]) -> dict[str, Any]:
    """Delete analysis results: the unlock step."""
    case_name = args.get("case_name")

    def apply() -> dict[str, list[dict[str, Any]]]:
        if case_name is not None and case_name not in {case["name"] for case in STATE.load_cases}:
            raise FakeError(
                "NOT_FOUND",
                f"Load case {case_name!r} was not found.",
                host_method="Analyze.DeleteResults",
            )
        STATE.has_results = False
        STATE.analysis_current = False
        STATE.locked = False
        return {
            "created": [],
            "modified": [],
            "deleted": [{"case_name": case_name or "ALL"}],
        }

    return _execute_simple_write(
        "sap_delete_analysis_results",
        args,
        plan=[{"kind": "analysis_results", "name": f"results:{case_name or 'ALL'}", "action": "delete"}],
        apply=apply,
        details_fn=lambda: {
            "all_cases": case_name is None,
            "case_name": case_name,
            "locked": False,
            "status": _case_status_items(),
        },
    )


def _model_status(args: dict[str, Any]) -> dict[str, Any]:
    """The model-status shape; model_open false with no model open."""
    del args
    return _success(
        "sap_get_model_status",
        {
            "model_id": STATE.model_id,
            "model_revision": STATE.model_revision,
            "dirty": STATE.dirty,
            "units_verified": STATE.units_verified,
        },
        {
            "model_id": STATE.model_id,
            "model_path": STATE.model_path,
            "model_revision": STATE.model_revision,
            "model_open": STATE.model_open,
            "model_saved": STATE.model_path is not None and not STATE.dirty,
            "locked": STATE.locked,
            "analysis_current": STATE.analysis_current,
            "dirty": STATE.dirty,
            "units_verified": STATE.units_verified,
            "current_units": STATE.units,
        },
    )


def _filter_rows(rows: list[dict[str, Any]], args: dict[str, Any]) -> list[dict[str, Any]]:
    """Keep rows matching the requested cases/combos, objects and steps."""
    wanted_cases = set(args.get("cases") or []) | set(args.get("combos") or [])
    wanted_objects = set(args.get("objects") or []) | set(args.get("names") or [])
    wanted_steps = set(args.get("steps") or [])
    wanted_types = set(args.get("step_types") or [])
    kept = []
    for row in rows:
        if wanted_cases and row.get("load_case") not in wanted_cases:
            continue
        if wanted_objects and row.get("obj") not in wanted_objects:
            continue
        if wanted_steps and row.get("step_num") not in wanted_steps:
            continue
        if wanted_types and row.get("step_type") not in wanted_types:
            continue
        kept.append(row)
    return kept


def _governing(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The extreme row per converted field, like the server's governing summary."""
    skip = {"obj", "elm", "point_elm", "load_case", "step_type", "step_num", "section_cut", "mode"}
    best: dict[str, dict[str, Any]] = {}
    for row in rows:
        for key, value in row.items():
            if key in skip or "angle" in key or isinstance(value, bool):
                continue
            if not isinstance(value, (int, float)):
                continue
            if key not in best or abs(float(value)) > abs(float(best[key]["value"])):
                best[key] = {
                    "object": row.get("obj") or row.get("section_cut"),
                    "case": row.get("load_case"),
                    "step_type": row.get("step_type"),
                    "step_num": row.get("step_num"),
                    "value": value,
                }
    return best


def _results_envelope(
    tool: str, args: dict[str, Any], rows: list[dict[str, Any]], *, extra: dict[str, Any] | None = None
) -> dict[str, Any]:
    """The paged result envelope with selection echo and units, like the server."""
    filtered = _filter_rows(rows, args)
    offset, limit = _check_paging(args)
    summary, page = _paged(filtered, offset, limit)
    summary["governing"] = _governing(page)
    summary.update(extra or {})
    selected_cases = list(args.get("cases") or [])
    selected_combos = list(args.get("combos") or [])
    units = {"present_units": STATE.units}
    for row in page:
        for key in row:
            if key.endswith("_kN"):
                units[key] = "kN"
            elif key.endswith("_kNm"):
                units[key] = "kNm"
            elif key.endswith("_mm"):
                units[key] = "mm"
            elif key.endswith("_MPa"):
                units[key] = "MPa"
            elif key.endswith("_deg"):
                units[key] = "deg"
            elif key.endswith("_kPa"):
                units[key] = "kPa"
    return _success(
        tool,
        summary,
        {"items": page, "units": units, "selected_cases": selected_cases, "selected_combos": selected_combos},
    )


def _joint_reaction_rows() -> list[dict[str, Any]]:
    """One reaction row per restrained joint and load case (zero fixtures)."""
    rows = []
    for joint in STATE.joints:
        if not any(joint["restraint"]):
            continue
        for case in STATE.load_cases:
            rows.append(
                {
                    "obj": joint["name"],
                    "elm": joint["name"],
                    "load_case": case["name"],
                    "step_type": "Max",
                    "step_num": 0.0,
                    "f1_kN": 0.0,
                    "f2_kN": 0.0,
                    "f3_kN": 12.5,
                    "m1_kNm": 0.0,
                    "m2_kNm": 0.0,
                    "m3_kNm": 0.0,
                }
            )
    return rows


def _frame_force_rows() -> list[dict[str, Any]]:
    """One midspan force row per frame, case and station (zero fixtures)."""
    rows = []
    for frame in STATE.frames:
        for case in STATE.load_cases:
            for station in (0.0, 0.5, 1.0):
                rows.append(
                    {
                        "obj": frame["name"],
                        "obj_sta_mm": 3000.0 * station,
                        "elm": frame["name"],
                        "elm_sta_mm": 3000.0 * station,
                        "load_case": case["name"],
                        "step_type": "Max",
                        "step_num": 0.0,
                        "p_kN": -12.5,
                        "v2_kN": 0.0,
                        "v3_kN": 0.0,
                        "t_kNm": 0.0,
                        "m2_kNm": 0.0,
                        "m3_kNm": 0.0,
                    }
                )
    return rows


def _base_reaction_rows() -> tuple[list[dict[str, Any]], dict[str, float]]:
    """Base reaction rows plus the reaction centroid, like the server."""
    rows = []
    for case in STATE.load_cases:
        rows.append(
            {
                "load_case": case["name"],
                "step_type": "Max",
                "step_num": 0.0,
                "fx_kN": 0.0,
                "fy_kN": 0.0,
                "fz_kN": 25.0,
                "mx_kNm": 0.0,
                "my_kNm": 0.0,
                "mz_kNm": 0.0,
            }
        )
    centroid = {"gx_mm": 3000.0, "gy_mm": 0.0, "gz_mm": 0.0}
    return rows, centroid


def _get_joint_reactions(args: dict[str, Any]) -> dict[str, Any]:
    return _results_envelope("sap_get_joint_reactions", args, _joint_reaction_rows())


def _get_frame_forces(args: dict[str, Any]) -> dict[str, Any]:
    return _results_envelope("sap_get_frame_forces", args, _frame_force_rows())


def _get_base_reactions(args: dict[str, Any]) -> dict[str, Any]:
    rows, centroid = _base_reaction_rows()
    return _results_envelope("sap_get_base_reactions", args, rows, extra={"centroid": centroid})


_DESIGN_KINDS = ("steel", "concrete", "aluminum", "cold_formed", "concrete_shell")


def _design_ratio(frame_name: str, combo_name: str) -> float:
    """A deterministic raw demand/capacity ratio (never a verdict)."""
    digest = hashlib.sha256(f"{frame_name}:{combo_name}".encode()).hexdigest()
    return round(0.2 + (int(digest[:8], 16) % 700) / 1000.0, 3)


def _run_design(args: dict[str, Any]) -> dict[str, Any]:
    """Run the design for one family synchronously, or report started for wait:false."""
    _, _, replayed, _ = _precheck("sap_run_design", args, batch=False)
    if replayed is not None:
        return replayed
    design_kind = str(args["design_kind"])
    if design_kind not in _DESIGN_KINDS:
        raise FakeError(
            "INVALID_ARGUMENT",
            f"Unknown design kind {design_kind!r}.",
        )
    wait = bool(args.get("wait", True))

    def apply() -> dict[str, list[dict[str, Any]]]:
        if not wait:
            return {"created": [], "modified": [{"design_kind": design_kind}], "deleted": []}
        if design_kind not in STATE.designed:
            STATE.designed.append(design_kind)
        STATE.design_results.setdefault(design_kind, [])
        return {"created": [], "modified": [{"design_kind": design_kind}], "deleted": []}

    return _execute_simple_write(
        "sap_run_design",
        args,
        plan=[{"kind": "design", "name": design_kind, "action": "design_run"}],
        apply=apply,
        details_fn=lambda: {
            "saved_to": STATE.model_path,
            "wait": wait,
            "status": "finished" if wait else "started",
            "design_kind": design_kind,
            "locked": STATE.locked,
        },
        clear_currency=False,
    )


def _design_results_rows(design_kind: str) -> list[dict[str, Any]]:
    """Raw program rows for every frame and design combination (never a verdict)."""
    combos = STATE.design_combinations.get(design_kind, [])
    rows = []
    for frame in STATE.frames:
        for combo in combos:
            ratio = _design_ratio(frame["name"], combo["name"])
            row = {
                "frame_name": frame["name"],
                "combo_name": combo["name"],
                "ratio": ratio,
                # The real server returns both summaries in host_values on every row (lane 16).
                "host_values": {"ratio": ratio, "error_summary": "", "warning_summary": ""},
                "design_kind": design_kind,
            }
            assert not (_BANNED_VERDICT_KEYS & set(row))
            rows.append(row)
    return rows


def _get_design_results(args: dict[str, Any]) -> dict[str, Any]:
    """Raw design rows for one family, optionally filtered to frames or a group."""
    design_kind = str(args["design_kind"])
    if design_kind not in _DESIGN_KINDS:
        raise FakeError(
            "INVALID_ARGUMENT",
            f"Unknown design kind {design_kind!r}.",
        )
    names = args.get("names")
    target = str(args.get("target", "object"))
    if target not in ("object", "group"):
        raise FakeError("INVALID_ARGUMENT", f"Unknown design target {target!r}.")
    rows = _design_results_rows(design_kind)
    if names:
        rows = [row for row in rows if row["frame_name"] in names]
    offset, limit = _check_paging(args)
    summary, page = _paged(rows, offset, limit)
    return _success("sap_get_design_results", summary, {"items": page})


def _table_catalog() -> dict[str, tuple[str, int, list[dict[str, Any]]]]:
    """The documented database tables with their field declarations."""

    def fields(names: list[tuple[str, str, str]]) -> list[dict[str, Any]]:
        return [
            {"key": key, "name": key, "description": "", "units": units, "is_importable": True}
            for key, _label, units in names
        ]

    return {
        "Base Reactions": (
            "Base Reactions",
            0,
            fields(
                [
                    ("OutputCase", "Output Case", ""),
                    ("CaseType", "Case Type", ""),
                    ("GlobalFX", "Global FX", "F"),
                    ("GlobalFY", "Global FY", "F"),
                    ("GlobalFZ", "Global FZ", "F"),
                ]
            ),
        ),
        "Joint Coordinates": (
            "Joint Coordinates",
            2,
            fields(
                [
                    ("Joint", "Joint", ""),
                    ("CoordSys", "CoordSys", ""),
                    ("XorR", "X or R", "L"),
                    ("Y", "Y", "L"),
                    ("Z", "Z", "L"),
                ]
            ),
        ),
        "Material Properties 01 - General": (
            "Material Properties 01 - General",
            2,
            fields(
                [
                    ("Material", "Material", ""),
                    ("Type", "Type", ""),
                    ("Grade", "Grade", ""),
                    ("SymType", "SymType", ""),
                    ("TempDepend", "TempDepend", ""),
                    ("Color", "Color", ""),
                    ("GUID", "GUID", ""),
                    ("Notes", "Notes", ""),
                ]
            ),
        ),
        "Grid Lines": (
            "Grid Lines",
            2,
            fields(
                [
                    ("CoordSys", "CoordSys", ""),
                    ("AxisDir", "AxisDir", ""),
                    ("GridID", "GridID", ""),
                    ("XRYZCoord", "XRYZCoord", "L"),
                    ("LineType", "LineType", ""),
                    ("LineColor", "LineColor", ""),
                    ("Visible", "Visible", ""),
                    ("BubbleLoc", "BubbleLoc", ""),
                ]
            ),
        ),
        "Frame Section Properties 02 - Concrete Column": (
            "Frame Section Properties 02 - Concrete Column",
            2,
            fields(
                [
                    ("SectionName", "SectionName", ""),
                    ("RebarMatL", "RebarMatL", ""),
                    ("RebarMatC", "RebarMatC", ""),
                    ("ReinfConfig", "ReinfConfig", ""),
                    ("LatReinf", "LatReinf", ""),
                    ("Cover", "Cover", "L"),
                    ("NumBars3Dir", "NumBars3Dir", ""),
                    ("NumBars2Dir", "NumBars2Dir", ""),
                    ("NumBarsCirc", "NumBarsCirc", ""),
                    ("BarSizeL", "BarSizeL", "L"),
                    ("BarSizeC", "BarSizeC", "L"),
                    ("SpacingC", "SpacingC", "L"),
                    ("NumCBars2", "NumCBars2", ""),
                    ("NumCBars3", "NumCBars3", ""),
                    ("ReinfType", "ReinfType", ""),
                ]
            ),
        ),
        "Frame Section Properties 03 - Concrete Beam": (
            "Frame Section Properties 03 - Concrete Beam",
            2,
            fields(
                [
                    ("SectionName", "SectionName", ""),
                    ("RebarMatL", "RebarMatL", ""),
                    ("RebarMatC", "RebarMatC", ""),
                    ("TopCover", "TopCover", "L"),
                    ("BotCover", "BotCover", "L"),
                    ("TopLeftArea", "TopLeftArea", "L2"),
                    ("TopRghtArea", "TopRghtArea", "L2"),
                    ("BotLeftArea", "BotLeftArea", "L2"),
                    ("BotRghtArea", "BotRghtArea", "L2"),
                ]
            ),
        ),
    }


def _list_tables(args: dict[str, Any]) -> dict[str, Any]:
    """The paged catalog of available database tables."""
    catalog = _table_catalog()
    items = []
    for key in sorted(catalog):
        title, import_type, _fields = catalog[key]
        if key == "Base Reactions":
            empty = not STATE.has_results
        elif key == "Joint Coordinates":
            empty = not STATE.joints
        else:
            empty = True
        items.append({"key": key, "title": title, "import_type": import_type, "is_empty": empty})
    offset, limit = _check_paging(args)
    summary, page = _paged(items, offset, limit)
    return _success("sap_list_tables", summary, {"items": page})


def _table_row_values(table_key: str) -> tuple[list[str], list[list[str]]]:
    """Column names and string rows for one table from the in-memory model."""
    if table_key == "Joint Coordinates":
        return (
            ["Joint", "CoordSys", "XorR", "Y", "Z"],
            [
                [j["name"], j.get("csys", "Global"), repr(j["x_mm"]), repr(j["y_mm"]), repr(j["z_mm"])]
                for j in STATE.joints
            ],
        )
    if table_key == "Material Properties 01 - General":
        return (
            ["Material", "Type", "Grade", "SymType", "TempDepend", "Color", "GUID", "Notes"],
            [
                [
                    m["name"],
                    "Concrete" if m.get("material_type") == "concrete" else "Steel",
                    "",
                    "Isotropic",
                    "No",
                    "0",
                    "",
                    "",
                ]
                for m in STATE.materials
            ],
        )
    if table_key == "Base Reactions":
        if not STATE.has_results:
            return (["OutputCase", "CaseType", "GlobalFX", "GlobalFY", "GlobalFZ"], [])
        return (
            ["OutputCase", "CaseType", "GlobalFX", "GlobalFY", "GlobalFZ"],
            [[c["name"], "Static", "0", "0", "25.0"] for c in STATE.load_cases],
        )
    columns = [f["key"] for f in _table_catalog()[table_key][2]]
    return (columns, [])


def _get_table_fields(args: dict[str, Any]) -> dict[str, Any]:
    """The declared field schema for one database table."""
    table_key = str(args["table_key"])
    catalog = _table_catalog()
    if table_key not in catalog:
        raise FakeError(
            "HOST_ERROR",
            f"Unknown database table {table_key!r}.",
            host_code=1,
            host_method="DatabaseTables.GetAllFieldsInTable",
        )
    _title, _import_type, declared = catalog[table_key]
    offset, limit = _check_paging(args)
    summary, page = _paged([dict(f) for f in declared], offset, limit)
    return _success(
        "sap_get_table_fields",
        summary,
        {"table_key": table_key, "items": page},
    )


_FIELD_ALIASES = {"Case": "OutputCase", "CaseName": "OutputCase", "LoadCase": "OutputCase"}


# The real server's table name columns and declared-unit conversion codes (service/tables.py).
_NAME_COLUMNS = frozenset(
    {"Joint", "Frame", "Area", "Link", "Cable", "Tendon", "Solid", "Object", "ObjectName", "Point", "Elm"}
)
_TABLE_UNIT_CODES: dict[str, tuple[str, str, float]] = {
    "L": ("mm", "m", 0.001),
    "L2": ("mm2", "m2", 1.0e-6),
    "L3": ("mm3", "m3", 1.0e-9),
    "F": ("kN", "kN", 1.0),
    "F/L": ("kN/mm", "kN/m", 1000.0),
    "F/L2": ("kN/mm2", "kPa", 1.0e6),
    "F*L": ("kN*mm", "kNm", 0.001),
    "T": ("C", "C", 1.0),
}


def _read_table(args: dict[str, Any]) -> dict[str, Any]:
    """Paged rows from one database table, restoring the hidden display selection."""
    table_key = str(args["table_key"])
    catalog = _table_catalog()
    if table_key not in catalog:
        raise FakeError(
            "HOST_ERROR",
            f"DatabaseTables.GetTableForDisplayArray returned code 1 for {table_key!r}.",
            host_code=1,
            host_method="DatabaseTables.GetTableForDisplayArray",
        )
    columns, all_rows = _table_row_values(table_key)
    requested = [str(k) for k in (args.get("field_keys") or [])]
    resolved: dict[str, str] = {}
    for key in requested:
        if key in columns:
            resolved[key] = key
        elif _FIELD_ALIASES.get(key) in columns:
            resolved[key] = _FIELD_ALIASES[key]
        else:
            raise FakeError(
                "INVALID_ARGUMENT",
                f"Unknown field {key!r} for table {table_key!r}.",
                details={"table_key": table_key, "field_key": key},
            )
    if resolved:
        out_columns = list(resolved)
        rows = [[row[columns.index(host)] for host in resolved.values()] for row in all_rows]
    else:
        out_columns = columns
        rows = [list(row) for row in all_rows]
    # Lane 9b: the group, objects and si_units arguments of the real sap_read_table (the harness
    # sends none today; the fake accepts and applies them like the real server does).
    group = str(args.get("group") or "")
    objects = [str(item) for item in (args.get("objects") or [])]
    si_units = bool(args.get("si_units", False))
    group_members: set[str] | None = None
    if group:
        known = {item["name"]: item for item in STATE.groups}
        if group not in known:
            raise FakeError(
                "NOT_FOUND",
                f"Group {group!r} was not found.",
                host_method="GroupDef.GetNameList",
                details={"group": group},
            )
        group_members = {str(name) for name in known[group].get("members", [])}
    name_columns = [c for c in out_columns if c in _NAME_COLUMNS or c.endswith("Name")]
    if objects and not name_columns:
        raise FakeError(
            "INVALID_ARGUMENT",
            f"Table {table_key!r} has no object-name column ({', '.join(out_columns)}); "
            "the objects filter cannot be applied.",
            details={"table_key": table_key, "objects": objects},
        )
    output_filter = {str(c) for c in (args.get("cases") or [])} | {str(c) for c in (args.get("combos") or [])}
    host_columns = list(resolved.values()) if resolved else out_columns
    field_units = {field["key"]: field["units"] for field in catalog[table_key][2]}
    items: list[dict[str, Any]] = []
    for row in rows:
        item: dict[str, Any] = dict(zip(out_columns, row, strict=True))
        if output_filter and "OutputCase" in out_columns and item.get("OutputCase") not in output_filter:
            continue
        if objects and not any(item.get(c) in objects for c in name_columns):
            continue
        if group_members is not None and name_columns and not any(item.get(c) in group_members for c in name_columns):
            continue
        if si_units:
            for host_key, out_key in zip(host_columns, out_columns, strict=True):
                spec = _TABLE_UNIT_CODES.get(field_units.get(host_key, ""))
                if spec is None:
                    continue
                value = item.get(out_key)
                if isinstance(value, str):
                    try:
                        numeric = float(value)
                    except ValueError:
                        continue
                    item[out_key] = format(numeric * spec[2], ".10g")
        items.append(item)
    offset, limit = _check_paging(args)
    summary, page = _paged(items, offset, limit)
    summary["table_key"] = table_key
    summary["table_version"] = 1
    summary["record_count"] = len(rows)
    if output_filter and "OutputCase" in out_columns:
        summary["output_case_filter"] = sorted(output_filter)
    if group:
        summary["group_filter"] = group
    if objects:
        summary["object_filter"] = objects
    column_units: dict[str, str] = {}
    for host_key, out_key in zip(host_columns, out_columns, strict=True):
        spec = _TABLE_UNIT_CODES.get(field_units.get(host_key, ""))
        column_units[out_key] = "" if spec is None else (spec[1] if si_units else spec[0])
    data = {
        "items": page,
        "table_key": table_key,
        "selected_cases": list(args.get("cases") or []),
        "selected_combos": list(args.get("combos") or []),
        "column_units": column_units,
        "total_count": summary["total"],
        "units": (
            {
                "system": "si",
                "force": "kN",
                "length": "m",
                "temperature": "C",
                "note": (
                    "Numeric values converted on the server from host working "
                    "units to SI using each column's declared unit; see column_units."
                ),
            }
            if si_units
            else {
                "system": "host_working_units",
                "force": "kN",
                "length": "mm",
                "temperature": "C",
                "note": (
                    "Database table values are reported in host working units "
                    "under the units guard and are not converted."
                ),
            }
        ),
    }
    return _success("sap_read_table", summary, data)


def _add_frames(args: dict[str, Any]) -> dict[str, Any]:
    """Add frame objects by joints or coordinates with deterministic names."""
    _, _, replayed, _ = _precheck("sap_add_frames", args, batch=True)
    if replayed is not None:
        return replayed
    items = args["items"]
    op_id = str(args["op_id"])
    names = [_det_name(op_id, index, "F", item.get("name")) for index, item in enumerate(items)]
    if len(set(names)) != len(names):
        raise FakeError(
            "CONFLICT",
            "Duplicate frame name in batch request.",
            host_method="FrameObj.AddByPoint",
        )
    known_sections = {s["name"] for s in STATE.frame_sections}
    known_csys = {c["name"] for c in STATE.coordinate_systems}
    planned: list[dict[str, Any]] = []
    for item, name in zip(items, names, strict=True):
        if any(f["name"] == name for f in STATE.frames):
            raise FakeError(
                "CONFLICT",
                f"Frame {name!r} already exists.",
                host_method="FrameObj.AddByPoint",
            )
        if item.get("section") not in known_sections:
            raise FakeError(
                "NOT_FOUND",
                f"Frame section {item.get('section')!r} was not found.",
                host_method="FrameObj.AddByPoint",
            )
        by = item.get("by", "points")
        if by == "coords":
            csys = item.get("csys", "Global")
            if csys not in known_csys:
                raise FakeError(
                    "NOT_FOUND",
                    f"Coordinate system {csys!r} was not found.",
                    host_method="FrameObj.AddByCoord",
                )
            start, end = item["start"], item["end"]
            dist = math.dist((start["x_mm"], start["y_mm"], start["z_mm"]), (end["x_mm"], end["y_mm"], end["z_mm"]))
            if dist <= 1.0e-9:
                raise FakeError(
                    "INVALID_ARGUMENT",
                    f"Frame {name!r} has zero length (coincident start and end).",
                    host_method="FrameObj.AddByCoord",
                )
            planned.append({"kind": "frame", "name": name, "action": "create", "section": item["section"]})
        else:
            p1 = _resolve_joint(item["point1"], host_method="FrameObj.AddByPoint")
            p2 = _resolve_joint(item["point2"], host_method="FrameObj.AddByPoint")
            if p1 == p2:
                raise FakeError(
                    "INVALID_ARGUMENT",
                    f"Frame {name!r} has zero length between joints {p1!r} and {p2!r}.",
                    host_method="FrameObj.AddByPoint",
                )
            planned.append(
                {
                    "kind": "frame",
                    "name": name,
                    "action": "create",
                    "section": item["section"],
                    "point1": p1,
                    "point2": p2,
                }
            )

    def apply() -> dict[str, list[dict[str, Any]]]:
        created = []
        for index, (item, name) in enumerate(zip(items, names, strict=True)):
            by = item.get("by", "points")
            if by == "coords":
                start, end = item["start"], item["end"]
                j1 = STATE.mint_joint()
                STATE.joints.append(
                    {
                        "name": j1,
                        "label": j1,
                        "x_mm": start["x_mm"],
                        "y_mm": start["y_mm"],
                        "z_mm": start["z_mm"],
                        "csys": item.get("csys", "Global"),
                        "restraint": [False] * 6,
                    }
                )
                j2 = STATE.mint_joint()
                STATE.joints.append(
                    {
                        "name": j2,
                        "label": j2,
                        "x_mm": end["x_mm"],
                        "y_mm": end["y_mm"],
                        "z_mm": end["z_mm"],
                        "csys": item.get("csys", "Global"),
                        "restraint": [False] * 6,
                    }
                )
                p1, p2 = j1, j2
            else:
                p1 = planned[index]["point1"]
                p2 = planned[index]["point2"]
            STATE.frames.append(
                {
                    "name": name,
                    "label": item.get("name") or name,
                    "point1": p1,
                    "point2": p2,
                    "section": item["section"],
                    "auto_select": False,
                    "local_axes_angle_deg": 0.0,
                    "local_axes_advanced": False,
                }
            )
            created.append(
                {
                    "kind": "frame",
                    "name": name,
                    "point1": p1,
                    "point2": p2,
                    "section": item["section"],
                    "point1_coords_mm": _joint_item(_must_joint(p1)),
                    "point2_coords_mm": _joint_item(_must_joint(p2)),
                }
            )
        return {"created": created, "modified": [], "deleted": []}

    return _execute_write("sap_add_frames", args, plan=planned, apply=apply)


def _add_areas(args: dict[str, Any]) -> dict[str, Any]:
    """Add area objects by corner joints or coordinates with deterministic names."""
    _, _, replayed, _ = _precheck("sap_add_areas", args, batch=True)
    if replayed is not None:
        return replayed
    items = args["items"]
    op_id = str(args["op_id"])
    names = [_det_name(op_id, index, "A", item.get("name")) for index, item in enumerate(items)]
    if len(set(names)) != len(names):
        raise FakeError(
            "CONFLICT",
            "Duplicate area name in batch request.",
            host_method="AreaObj.AddByPoint",
        )
    known_sections = {s["name"] for s in STATE.area_sections}
    known_csys = {c["name"] for c in STATE.coordinate_systems}
    planned: list[dict[str, Any]] = []
    for item, name in zip(items, names, strict=True):
        if any(a["name"] == name for a in STATE.areas):
            raise FakeError(
                "CONFLICT",
                f"Area {name!r} already exists.",
                host_method="AreaObj.AddByPoint",
            )
        if item.get("section") not in known_sections:
            raise FakeError(
                "NOT_FOUND",
                f"Area section {item.get('section')!r} was not found.",
                host_method="AreaObj.AddByPoint",
            )
        by = item.get("by", "points")
        if by == "coords":
            csys = item.get("csys", "Global")
            if csys not in known_csys:
                raise FakeError(
                    "NOT_FOUND",
                    f"Coordinate system {csys!r} was not found.",
                    host_method="AreaObj.AddByCoord",
                )
            distinct = {(round(p["x_mm"], 6), round(p["y_mm"], 6), round(p["z_mm"], 6)) for p in item["points"]}
            if len(distinct) < 3:
                raise FakeError(
                    "INVALID_ARGUMENT",
                    f"Area {name!r} requires at least 3 distinct corner coordinates.",
                    host_method="AreaObj.AddByCoord",
                )
            planned.append({"kind": "area", "name": name, "action": "create", "section": item["section"]})
        else:
            pts = tuple(_resolve_joint(p, host_method="AreaObj.AddByPoint") for p in item["points"])
            if len(set(pts)) < 3:
                raise FakeError(
                    "INVALID_ARGUMENT",
                    f"Area {name!r} requires at least 3 distinct corner joints.",
                    host_method="AreaObj.AddByPoint",
                )
            planned.append(
                {"kind": "area", "name": name, "action": "create", "section": item["section"], "points": list(pts)}
            )

    def apply() -> dict[str, list[dict[str, Any]]]:
        created = []
        for index, (item, name) in enumerate(zip(items, names, strict=True)):
            by = item.get("by", "points")
            if by == "coords":
                pts = []
                for point in item["points"]:
                    joint = STATE.mint_joint()
                    STATE.joints.append(
                        {
                            "name": joint,
                            "label": joint,
                            "x_mm": point["x_mm"],
                            "y_mm": point["y_mm"],
                            "z_mm": point["z_mm"],
                            "csys": item.get("csys", "Global"),
                            "restraint": [False] * 6,
                        }
                    )
                    pts.append(joint)
            else:
                pts = planned[index]["points"]
            STATE.areas.append(
                {
                    "name": name,
                    "points": list(pts),
                    "section": item["section"],
                    "local_axes_angle_deg": 0.0,
                    "local_axes_advanced": False,
                }
            )
            created.append(
                {
                    "kind": "area",
                    "name": name,
                    "points": list(pts),
                    "section": item["section"],
                    "points_coords_mm": [_joint_item(_must_joint(p)) for p in pts],
                }
            )
        return {"created": created, "modified": [], "deleted": []}

    return _execute_write("sap_add_areas", args, plan=planned, apply=apply)


def _assign_restraints(args: dict[str, Any]) -> dict[str, Any]:
    """Assign 6-DOF restraints to joints addressed by unique name or explicit label."""
    _, _, replayed, _ = _precheck("sap_assign_restraints", args, batch=True)
    if replayed is not None:
        return replayed
    items = args["items"]
    planned: list[dict[str, Any]] = []
    targets: list[tuple[str, list[bool]]] = []
    seen: set[str] = set()
    for item in items:
        unique = _resolve_joint(item["joint"], host_method="PointObj.SetRestraint")
        if unique in seen:
            raise FakeError(
                "CONFLICT",
                f"Duplicate joint restraint {unique!r} in batch request.",
                host_method="PointObj.SetRestraint",
            )
        seen.add(unique)
        preset = item.get("preset")
        dofs = item.get("dofs")
        if preset is not None:
            if preset not in RESTRAINT_PRESETS:
                raise FakeError(
                    "INVALID_ARGUMENT",
                    f"Unknown restraint preset {preset!r}.",
                    host_method="PointObj.SetRestraint",
                )
            restraint = list(RESTRAINT_PRESETS[preset])
        elif dofs is not None:
            restraint = [bool(dofs[k]) for k in ("u1", "u2", "u3", "r1", "r2", "r3")]
        else:
            raise FakeError(
                "INVALID_ARGUMENT",
                "A restraint item names a preset or explicit dofs.",
                host_method="PointObj.SetRestraint",
            )
        targets.append((unique, restraint))
        planned.append({"kind": "joint", "name": unique, "action": "assign_restraint", "restraint": list(restraint)})

    def apply() -> dict[str, list[dict[str, Any]]]:
        modified = []
        for unique, restraint in targets:
            joint = _find_joint(unique)
            assert joint is not None
            joint["restraint"] = restraint
            modified.append(
                {
                    "kind": "joint",
                    "name": unique,
                    "u1": restraint[0],
                    "u2": restraint[1],
                    "u3": restraint[2],
                    "r1": restraint[3],
                    "r2": restraint[4],
                    "r3": restraint[5],
                    "restraint": list(restraint),
                }
            )
        return {"created": [], "modified": modified, "deleted": []}

    return _execute_write("sap_assign_restraints", args, plan=planned, apply=apply)


def _assign_frame_sections(args: dict[str, Any]) -> dict[str, Any]:
    """Assign existing frame sections to frame objects."""
    _, _, replayed, _ = _precheck("sap_assign_frame_sections", args, batch=True)
    if replayed is not None:
        return replayed
    items = args["items"]
    known_frames = {f["name"] for f in STATE.frames}
    known_sections = {s["name"] for s in STATE.frame_sections}
    seen: set[str] = set()
    planned: list[dict[str, Any]] = []
    for item in items:
        if item["name"] in seen:
            raise FakeError(
                "CONFLICT",
                f"Duplicate frame {item['name']!r} in batch request.",
                host_method="FrameObj.SetSection",
            )
        seen.add(item["name"])
        if item["name"] not in known_frames:
            raise FakeError(
                "NOT_FOUND",
                f"Frame {item['name']!r} was not found.",
                host_method="FrameObj.SetSection",
            )
        if item["section"] not in known_sections:
            raise FakeError(
                "NOT_FOUND",
                f"Frame section {item['section']!r} was not found.",
                host_method="FrameObj.SetSection",
            )
        planned.append(
            {"kind": "frame", "name": item["name"], "action": "assign_frame_section", "section": item["section"]}
        )

    def apply() -> dict[str, list[dict[str, Any]]]:
        modified = []
        for item in items:
            frame = next(f for f in STATE.frames if f["name"] == item["name"])
            frame["section"] = item["section"]
            modified.append(
                {
                    "kind": "frame",
                    "name": frame["name"],
                    "section": frame["section"],
                    "auto_select": bool(frame.get("auto_select", False)),
                }
            )
        return {"created": [], "modified": modified, "deleted": []}

    return _execute_write("sap_assign_frame_sections", args, plan=planned, apply=apply)


def _assign_area_sections(args: dict[str, Any]) -> dict[str, Any]:
    """Assign existing area sections to area objects."""
    _, _, replayed, _ = _precheck("sap_assign_area_sections", args, batch=True)
    if replayed is not None:
        return replayed
    items = args["items"]
    known_areas = {a["name"] for a in STATE.areas}
    known_sections = {s["name"] for s in STATE.area_sections}
    seen: set[str] = set()
    planned: list[dict[str, Any]] = []
    for item in items:
        if item["name"] in seen:
            raise FakeError(
                "CONFLICT",
                f"Duplicate area {item['name']!r} in batch request.",
                host_method="AreaObj.SetProperty",
            )
        seen.add(item["name"])
        if item["name"] not in known_areas:
            raise FakeError(
                "NOT_FOUND",
                f"Area {item['name']!r} was not found.",
                host_method="AreaObj.SetProperty",
            )
        if item["section"] not in known_sections:
            raise FakeError(
                "NOT_FOUND",
                f"Area section {item['section']!r} was not found.",
                host_method="AreaObj.SetProperty",
            )
        planned.append(
            {"kind": "area", "name": item["name"], "action": "assign_area_section", "section": item["section"]}
        )

    def apply() -> dict[str, list[dict[str, Any]]]:
        modified = []
        for item in items:
            area = next(a for a in STATE.areas if a["name"] == item["name"])
            area["section"] = item["section"]
            modified.append({"kind": "area", "name": area["name"], "section": area["section"]})
        return {"created": [], "modified": modified, "deleted": []}

    return _execute_write("sap_assign_area_sections", args, plan=planned, apply=apply)


def _assign_local_axes(tool: str, kind: str, args: dict[str, Any]) -> dict[str, Any]:
    """Assign local axes rotation angles to frame or area objects."""
    _, _, replayed, _ = _precheck(tool, args, batch=True)
    if replayed is not None:
        return replayed
    items = args["items"]
    host_method = "FrameObj.SetLocalAxes" if kind == "frame" else "AreaObj.SetLocalAxes"
    store = STATE.frames if kind == "frame" else STATE.areas
    known = {o["name"] for o in store}
    seen: set[str] = set()
    planned: list[dict[str, Any]] = []
    for item in items:
        if item["name"] in seen:
            raise FakeError(
                "CONFLICT",
                f"Duplicate {kind} {item['name']!r} in batch request.",
                host_method=host_method,
            )
        seen.add(item["name"])
        if item["name"] not in known:
            raise FakeError(
                "NOT_FOUND",
                f"{kind.capitalize()} {item['name']!r} was not found.",
                host_method=host_method,
            )
        planned.append(
            {"kind": kind, "name": item["name"], "action": f"assign_{kind}_local_axes", "angle_deg": item["angle_deg"]}
        )

    def apply() -> dict[str, list[dict[str, Any]]]:
        modified = []
        for item in items:
            target = next(o for o in store if o["name"] == item["name"])
            target["local_axes_angle_deg"] = float(item["angle_deg"])
            target["local_axes_advanced"] = False
            modified.append(
                {
                    "kind": kind,
                    "name": target["name"],
                    "angle_deg": target["local_axes_angle_deg"],
                    "local_axes_advanced": False,
                }
            )
        return {"created": [], "modified": modified, "deleted": []}

    return _execute_write(tool, args, plan=planned, apply=apply)


def _direction_code(mapping: dict[str, int], kind: str, direction: Any) -> int:
    """Map a load direction name to its host code, refusing unknown names."""
    if direction not in mapping:
        raise FakeError(
            "INVALID_ARGUMENT",
            f"Unknown {kind} load direction {direction!r}.",
            host_method="Object.SetLoad",
        )
    return mapping[direction]


def _load_values(kind: str, load_kind: str, item: dict[str, Any]) -> dict[str, Any]:
    """The boundary values the server stores for one load item (documented mapping)."""
    if kind == "joint":
        return {
            "f1": item.get("f1_kN", 0.0),
            "f2": item.get("f2_kN", 0.0),
            "f3": item.get("f3_kN", 0.0),
            "m1": item.get("m1_kNm", 0.0),
            "m2": item.get("m2_kNm", 0.0),
            "m3": item.get("m3_kNm", 0.0),
        }
    if kind == "frame":
        direction = _direction_code(_FRAME_DIRECTIONS, "frame", item.get("direction"))
        if load_kind == "point":
            if "distance_mm" in item:
                return {
                    "dir": direction,
                    "value": item["value_kN"],
                    "rel_dist": 0.0,
                    "dist": item["distance_mm"],
                    "relative": 0,
                }
            if "distance_ratio" in item:
                return {
                    "dir": direction,
                    "value": item["value_kN"],
                    "rel_dist": item["distance_ratio"],
                    "dist": 0.0,
                    "relative": 1,
                }
            raise FakeError(
                "INVALID_ARGUMENT",
                "A frame point load names 'distance_mm' or 'distance_ratio'.",
                host_method="Object.SetLoad",
            )
        return {
            "dir": direction,
            "val1": item["value1_kN_m"],
            "val2": item["value2_kN_m"],
            "rd1": item.get("start_ratio", 0.0),
            "rd2": item.get("end_ratio", 0.0),
            "dist1": item.get("start_mm", 0.0),
            "dist2": item.get("end_mm", 0.0),
            "relative": 1 if "start_ratio" in item else 0,
        }
    direction = _direction_code(_AREA_DIRECTIONS, "area", item.get("direction"))
    return {"dir": direction, "value": item["value_kPa"]}


def _load_item_value_keys(kind: str, load_kind: str) -> tuple[str, ...]:
    """Required value fields of one load item, for the missing-field check.

    Joint components default to zero on the server (kinds/loads.py `JointForceSpec`),
    so no joint field is required.
    """
    if kind == "joint":
        return ()
    if kind == "frame":
        if load_kind == "point":
            return ("value_kN",)
        return ("value1_kN_m", "value2_kN_m")
    return ("value_kPa",)


def _assign_loads(tool: str, kind: str, object_key: str, args: dict[str, Any]) -> dict[str, Any]:
    """Assign one family of object loads with read-back through the matching list."""
    _, _, replayed, _ = _precheck(tool, args, batch=True)
    if replayed is not None:
        return replayed
    items = args["items"]
    store = STATE.joints if kind == "joint" else STATE.frames if kind == "frame" else STATE.areas
    known_objects = {o["name"] for o in store}
    known_patterns = {p["name"] for p in STATE.load_patterns}
    known_csys = {c["name"] for c in STATE.coordinate_systems}
    planned: list[dict[str, Any]] = []
    targets: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        ref = item[object_key]
        name = ref["name"] if isinstance(ref, dict) else str(ref)
        if kind == "joint" and isinstance(ref, dict) and ref.get("name") is None:
            name = _resolve_joint(ref, host_method="Object.LoadAssignment")
        if name not in known_objects:
            raise FakeError(
                "NOT_FOUND",
                f"{kind.capitalize()} {name!r} was not found.",
                host_method="Object.LoadAssignment",
            )
        pattern = item.get("load_pattern")
        if pattern not in known_patterns:
            raise FakeError(
                "NOT_FOUND",
                f"Load pattern {pattern!r} was not found.",
                host_method="LoadPatterns.GetNameList",
            )
        csys = item.get("csys", "Global")
        if csys not in known_csys:
            raise FakeError(
                "NOT_FOUND",
                f"Coordinate system {csys!r} was not found.",
                host_method="CoordSys.GetNameList",
            )
        load_kind = str(item.get("kind", "force"))
        missing = [key for key in _load_item_value_keys(kind, load_kind) if key not in item]
        if missing:
            raise FakeError(
                "INVALID_ARGUMENT",
                f"A {kind} {load_kind} load names {', '.join(missing)}.",
                host_method="Object.SetLoad",
            )
        key = f"{kind}:{name}:{pattern}:{load_kind}"
        if key in seen:
            raise FakeError(
                "CONFLICT",
                f"Duplicate load assignment {key!r} in batch request.",
                host_method="Object.SetLoad",
            )
        seen.add(key)
        targets.append(
            {
                "object_name": name,
                "load_pattern": pattern,
                "load_kind": load_kind,
                "csys": csys,
                "values": _load_values(kind, load_kind, item),
            }
        )
        planned.append(
            {"kind": "load", "name": name, "action": "write", "load_kind": load_kind, "load_pattern": pattern}
        )

    def apply() -> dict[str, list[dict[str, Any]]]:
        STATE.assigned_loads = [
            record
            for record in STATE.assigned_loads
            if not any(
                record["object_type"] == kind
                and record["object_name"] == t["object_name"]
                and record["load_pattern"] == t["load_pattern"]
                and record["load_kind"] == t["load_kind"]
                for t in targets
            )
        ]
        modified = []
        for target in targets:
            record = {"object_type": kind, **target}
            STATE.assigned_loads.append(record)
            modified.append(
                {
                    "object_type": kind,
                    "object_name": target["object_name"],
                    "load_pattern": target["load_pattern"],
                    "load_kind": target["load_kind"],
                    "csys": target["csys"],
                    "values": dict(target["values"]),
                }
            )
        return {"created": [], "modified": modified, "deleted": []}

    return _execute_write(tool, args, plan=planned, apply=apply)


def _define_batch(
    tool: str,
    kind: str,
    args: dict[str, Any],
    *,
    store: list[dict[str, Any]],
    host_method: str,
    validate: Any = None,
    readback: Any = None,
) -> dict[str, Any]:
    """The shared define flow: replace/CONFLICT rule, partitioned change set, read-back."""
    _, _, replayed, _ = _precheck(tool, args, batch=True)
    if replayed is not None:
        return replayed
    items = args["items"]
    replace = bool(args.get("replace", False))
    existing = {entry["name"] for entry in store}
    seen: set[str] = set()
    planned: list[dict[str, Any]] = []
    created_names: set[str] = set()
    modified_names: set[str] = set()
    for item in items:
        name = item["name"]
        if name in seen:
            raise FakeError(
                "CONFLICT",
                f"Duplicate {kind} {name!r} in batch request.",
                host_method=host_method,
            )
        seen.add(name)
        if name in existing:
            if not replace:
                raise FakeError(
                    "CONFLICT",
                    f"{kind.capitalize()} {name!r} already exists.",
                    host_method=host_method,
                )
            modified_names.add(name)
            action = "modify"
        else:
            created_names.add(name)
            action = "create"
        if validate is not None:
            validate(item)
        planned.append({"kind": kind, "name": name, "action": action, **item})

    def apply() -> dict[str, list[dict[str, Any]]]:
        created_rows: list[dict[str, Any]] = []
        modified_rows: list[dict[str, Any]] = []
        for item in items:
            entry = next((e for e in store if e["name"] == item["name"]), None)
            if entry is None:
                entry = {"name": item["name"]}
                store.append(entry)
            stored = readback(item)
            entry.clear()
            entry.update(stored)
            if item["name"] in modified_names:
                modified_rows.append(dict(stored))
            else:
                created_rows.append(dict(stored))
        return {"created": created_rows, "modified": modified_rows, "deleted": []}

    return _execute_write(tool, args, plan=planned, apply=apply)


def _material_readback(item: dict[str, Any]) -> dict[str, Any]:
    """The typed material row: echo plus the derived shear modulus."""
    payload: dict[str, Any] = {
        "kind": "material",
        "name": item["name"],
        "material_type": item.get("material_type", "concrete"),
        "elastic_modulus_MPa": item.get("elastic_modulus_MPa", 0.0),
        "poisson_ratio": item.get("poisson_ratio", 0.0),
        "thermal_coeff_per_C": item.get("thermal_coeff_per_C", 0.0),
        "unit_weight_kN_m3": item.get("unit_weight_kN_m3", 0.0),
        "color": item.get("color", 0),
        "notes": item.get("notes", ""),
    }
    elastic = float(item.get("elastic_modulus_MPa", 0.0))
    poisson = float(item.get("poisson_ratio", 0.0))
    payload["shear_modulus_MPa"] = elastic / (2.0 * (1.0 + poisson)) if poisson != -1.0 else 0.0
    for key in ("fc_MPa", "fy_MPa", "fu_MPa", "efy_MPa", "efu_MPa"):
        if item.get(key) is not None:
            payload[key] = item[key]
    return payload


def _define_materials(args: dict[str, Any]) -> dict[str, Any]:
    return _define_batch(
        "sap_define_materials",
        "material",
        args,
        store=STATE.materials,
        host_method="PropMaterial.SetMaterial",
        readback=_material_readback,
    )


def _frame_section_area(shape: dict[str, Any]) -> float:
    """A deterministic area for the fake's frame-section read-back."""
    kind = shape.get("kind")
    get = shape.get
    if kind == "rectangle":
        return float(get("depth_mm", 0.0)) * float(get("width_mm", 0.0))
    if kind == "circle":
        return math.pi * float(get("diameter_mm", 0.0)) ** 2 / 4.0
    if kind == "pipe":
        outer = float(get("outside_diameter_mm", 0.0))
        inner = outer - 2.0 * float(get("wall_thickness_mm", 0.0))
        return math.pi * (outer**2 - max(inner, 0.0) ** 2) / 4.0
    if kind in ("tube", "i_section", "channel", "tee"):
        return (
            2.0
            * float(get("flange_thickness_mm", get("web_thickness_mm", 0.0)))
            * float(get("width_mm", get("top_flange_width_mm", 0.0)))
        ) + 0.0
    if kind == "angle":
        return float(get("horizontal_leg_thickness_mm", 0.0)) * float(get("width_mm", 0.0)) + float(
            get("vertical_leg_thickness_mm", 0.0)
        ) * float(get("depth_mm", 0.0))
    if kind == "general":
        return float(get("area_mm2", 0.0))
    return 0.0


def _frame_section_readback(item: dict[str, Any]) -> dict[str, Any]:
    shape = dict(item.get("shape", {}))
    return {
        "kind": "frame_section",
        "name": item["name"],
        "material": item.get("material", ""),
        "shape": shape,
        "area_mm2": _frame_section_area(shape),
        "color": item.get("color", 0),
        "notes": item.get("notes", ""),
    }


def _define_frame_sections(args: dict[str, Any]) -> dict[str, Any]:
    known_materials = {m["name"] for m in STATE.materials}

    def validate(item: dict[str, Any]) -> None:
        if item.get("material") not in known_materials:
            raise FakeError(
                "NOT_FOUND",
                f"Material {item.get('material')!r} was not found.",
                host_method="PropFrame.SetSection",
            )
        if not isinstance(item.get("shape"), dict) or "kind" not in item["shape"]:
            raise FakeError(
                "INVALID_ARGUMENT",
                "A frame section names a typed 'shape'.",
                host_method="PropFrame.SetSection",
            )

    return _define_batch(
        "sap_define_frame_sections",
        "frame_section",
        args,
        store=STATE.frame_sections,
        host_method="PropFrame.SetSection",
        validate=validate,
        readback=_frame_section_readback,
    )


def _area_section_readback(item: dict[str, Any]) -> dict[str, Any]:
    section_type = str(item.get("kind", item.get("section_type", "shell")))
    if section_type == "plane":
        return {
            "kind": "plane",
            "name": item["name"],
            "material": item.get("material", ""),
            "plane_type": item.get("plane_type", "plane_stress"),
            "thickness_mm": item.get("thickness_mm", 0.0),
            "material_angle_deg": item.get("material_angle_deg", 0.0),
            "incompatible_modes": bool(item.get("incompatible_modes", False)),
            "color": item.get("color", 0),
            "notes": item.get("notes", ""),
        }
    if section_type == "asolid":
        return {
            "kind": "asolid",
            "name": item["name"],
            "material": item.get("material", ""),
            "material_angle_deg": item.get("material_angle_deg", 0.0),
            "arc_angle_deg": item.get("arc_angle_deg", 0.0),
            "incompatible_modes": bool(item.get("incompatible_modes", False)),
            "csys": item.get("csys", "Global"),
            "color": item.get("color", 0),
            "notes": item.get("notes", ""),
        }
    return {
        "kind": "shell",
        "name": item["name"],
        "material": item.get("material", ""),
        "shell_type": item.get("shell_type", "shell_thin"),
        "membrane_thickness_mm": item.get("membrane_thickness_mm", 0.0),
        "bending_thickness_mm": item.get("bending_thickness_mm", 0.0),
        "material_angle_deg": item.get("material_angle_deg", 0.0),
        "include_drilling_dof": bool(item.get("include_drilling_dof", True)),
        "color": item.get("color", 0),
        "notes": item.get("notes", ""),
    }


def _define_area_sections(args: dict[str, Any]) -> dict[str, Any]:
    known_materials = {m["name"] for m in STATE.materials}
    known_csys = {c["name"] for c in STATE.coordinate_systems}

    def validate(item: dict[str, Any]) -> None:
        if item.get("material") not in known_materials:
            raise FakeError(
                "NOT_FOUND",
                f"Material {item.get('material')!r} was not found.",
                host_method="PropArea.SetShell_1",
            )
        if str(item.get("kind", "shell")) == "asolid" and item.get("csys") not in known_csys:
            raise FakeError(
                "NOT_FOUND",
                f"Coordinate system {item.get('csys')!r} was not found.",
                host_method="PropArea.SetAsolid",
            )

    return _define_batch(
        "sap_define_area_sections",
        "area_section",
        args,
        store=STATE.area_sections,
        host_method="PropArea.SetShell_1",
        validate=validate,
        readback=_area_section_readback,
    )


def _load_pattern_readback(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "kind": "load_pattern",
        "name": item["name"],
        "pattern_type": item.get("pattern_type", "other"),
        "self_weight_multiplier_ratio": item.get("self_weight_multiplier_ratio", 0.0),
    }


def _define_load_patterns(args: dict[str, Any]) -> dict[str, Any]:
    result = _define_batch(
        "sap_define_load_patterns",
        "load_pattern",
        args,
        store=STATE.load_patterns,
        host_method="LoadPatterns.Add",
        readback=_load_pattern_readback,
    )
    # An analysis case rides with the pattern when requested (documented behavior).
    for item in args["items"]:
        if item.get("add_analysis_case") and not any(c["name"] == item["name"] for c in STATE.load_cases):
            STATE.load_cases.append(
                {
                    "name": item["name"],
                    "case_type": "linear_static",
                    "initial_case": "",
                    "loads": [{"load_type": "load_pattern", "load_name": item["name"], "scale_factor_ratio": 1.0}],
                }
            )
            STATE.run_flags[item["name"]] = True
    return result


def _load_case_readback(item: dict[str, Any]) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "kind": "load_case",
        "name": item["name"],
        "case_type": item.get("case_type", "linear_static"),
    }
    case_type = item.get("case_type")
    if item.get("initial_case"):
        payload["initial_case"] = item["initial_case"]
    if case_type in ("linear_static", "nonlinear_static", "buckling"):
        payload["loads"] = [
            {
                "load_type": ld.get("load_type", "load_pattern"),
                "load_name": ld.get("load_name"),
                "scale_factor_ratio": ld.get("scale_factor_ratio", 0.0),
            }
            for ld in item.get("loads", [])
        ]
    if case_type == "nonlinear_static":
        payload["geometric_nonlinearity"] = item.get("geometric_nonlinearity", "none")
    if case_type in ("modal_eigen", "modal_ritz"):
        payload["max_modes"] = item.get("max_modes", 0)
        payload["min_modes"] = item.get("min_modes", 0)
    if case_type == "buckling":
        payload["num_modes"] = item.get("max_modes", item.get("num_modes", 0))
    if case_type == "response_spectrum":
        payload["modal_case"] = item.get("modal_case", "")
        payload["modal_combination"] = item.get("modal_combination", "cqc")
        payload["directional_combination"] = item.get("directional_combination", "srss")
        payload["damping_ratio"] = item.get("damping_ratio", 0.05)
        payload["loads"] = [
            {
                "direction": ld.get("direction"),
                "function_name": ld.get("function_name"),
                "scale_factor_ratio": ld.get("scale_factor_ratio", 0.0),
                "csys": ld.get("csys", "Global"),
                "angle_deg": ld.get("angle_deg", 0.0),
            }
            for ld in item.get("loads", [])
        ]
    return payload


def _define_load_cases(args: dict[str, Any]) -> dict[str, Any]:
    known_patterns = {p["name"] for p in STATE.load_patterns}
    known_csys = {c["name"] for c in STATE.coordinate_systems}

    def validate(item: dict[str, Any]) -> None:
        available = {c["name"] for c in STATE.load_cases}
        if (
            item.get("case_type") != "response_spectrum"
            and item.get("initial_case")
            and item["initial_case"] not in available
        ):
            raise FakeError(
                "NOT_FOUND",
                f"Initial load case {item['initial_case']!r} was not found.",
                host_method="LoadCases.SetCase",
            )
        if item.get("case_type") in ("linear_static", "nonlinear_static", "buckling"):
            for load in item.get("loads", []):
                if load.get("load_type") == "load_pattern" and load.get("load_name") not in known_patterns:
                    raise FakeError(
                        "NOT_FOUND",
                        f"Load pattern {load.get('load_name')!r} was not found.",
                        host_method="LoadCases.SetLoads",
                    )
        if item.get("case_type") == "response_spectrum":
            if item.get("modal_case") not in available:
                raise FakeError(
                    "NOT_FOUND",
                    f"Modal load case {item.get('modal_case')!r} was not found.",
                    host_method="LoadCases.ResponseSpectrum.SetModalCase",
                )
            for load in item.get("loads", []):
                if load.get("csys") not in known_csys:
                    raise FakeError(
                        "NOT_FOUND",
                        f"Coordinate system {load.get('csys')!r} was not found.",
                        host_method="LoadCases.ResponseSpectrum.SetLoads",
                    )
        available.add(item["name"])

    result = _define_batch(
        "sap_define_load_cases",
        "load_case",
        args,
        store=STATE.load_cases,
        host_method="LoadCases.SetCase",
        validate=validate,
        readback=_load_case_readback,
    )
    for item in args["items"]:
        STATE.run_flags.setdefault(item["name"], True)
        STATE.case_status.setdefault(
            item["name"],
            {"case_name": item["name"], "status_code": 1, "status_name": "Not Run"},
        )
    return result


def _load_combo_readback(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "kind": "load_combination",
        "name": item["name"],
        "combo_type": item.get("combo_type", "linear_add"),
        "components": [
            {
                "kind": comp.get("kind"),
                "name": comp.get("name"),
                "scale_factor_ratio": comp.get("scale_factor_ratio", 0.0),
            }
            for comp in item.get("components", [])
        ],
    }


def _define_load_combinations(args: dict[str, Any]) -> dict[str, Any]:
    def validate(item: dict[str, Any]) -> None:
        known_cases = {c["name"] for c in STATE.load_cases}
        available = {c["name"] for c in STATE.load_combinations}
        for comp in item.get("components", []):
            if comp.get("kind") == "case":
                if comp.get("name") not in known_cases:
                    raise FakeError(
                        "NOT_FOUND",
                        f"Load case {comp.get('name')!r} was not found.",
                        host_method="RespCombo.SetCaseList",
                    )
            else:
                if comp.get("name") == item["name"]:
                    raise FakeError(
                        "CONFLICT",
                        f"Load combination {item['name']!r} cannot reference itself.",
                        host_method="RespCombo.SetCaseList",
                    )
                if comp.get("name") not in available:
                    raise FakeError(
                        "NOT_FOUND",
                        f"Load combination {comp.get('name')!r} was not found.",
                        host_method="RespCombo.SetCaseList",
                    )
        available.add(item["name"])

    return _define_batch(
        "sap_define_load_combinations",
        "load_combination",
        args,
        store=STATE.load_combinations,
        host_method="RespCombo.Add",
        validate=validate,
        readback=_load_combo_readback,
    )


def _mass_source_readback(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "kind": "mass_source",
        "name": item["name"],
        "from_elements": bool(item.get("from_elements", False)),
        "from_additional_masses": bool(item.get("from_additional_masses", False)),
        "from_loads": bool(item.get("from_loads", False)),
        "is_default": bool(item.get("is_default", False)),
        "loads": [
            {"load_pattern": load.get("load_pattern"), "multiplier_ratio": load.get("multiplier_ratio", 0.0)}
            for load in item.get("loads", [])
        ],
    }


def _define_mass_source(args: dict[str, Any]) -> dict[str, Any]:
    known_patterns = {p["name"] for p in STATE.load_patterns}

    def validate(item: dict[str, Any]) -> None:
        for load in item.get("loads", []):
            if load.get("load_pattern") not in known_patterns:
                raise FakeError(
                    "NOT_FOUND",
                    f"Load pattern {load.get('load_pattern')!r} was not found.",
                    host_method="MassSource.SetMassSource",
                )

    return _define_batch(
        "sap_define_mass_source",
        "mass_source",
        args,
        store=STATE.mass_sources,
        host_method="MassSource.SetMassSource",
        validate=validate,
        readback=_mass_source_readback,
    )


def _group_readback(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "kind": "group",
        "name": item["name"],
        "color": item.get("color", 0),
        "for_selection": bool(item.get("for_selection", False)),
        "for_section_cut": bool(item.get("for_section_cut", False)),
        "for_steel_design": bool(item.get("for_steel_design", False)),
        "for_concrete_design": bool(item.get("for_concrete_design", False)),
        "for_static_nl_active_stage": bool(item.get("for_static_nl_active_stage", False)),
        "for_auto_seismic_output": bool(item.get("for_auto_seismic_output", False)),
        "for_auto_wind_output": bool(item.get("for_auto_wind_output", False)),
        "for_mass_and_weight": bool(item.get("for_mass_and_weight", False)),
    }


def _define_groups(args: dict[str, Any]) -> dict[str, Any]:
    def validate(item: dict[str, Any]) -> None:
        if item["name"].strip().upper() == "ALL":
            raise FakeError(
                "CONFLICT",
                "Built-in group 'ALL' cannot be overwritten.",
                host_method="GroupDef.SetGroup",
            )

    return _define_batch(
        "sap_define_groups",
        "group",
        args,
        store=STATE.groups,
        host_method="GroupDef.SetGroup",
        validate=validate,
        readback=_group_readback,
    )


def _coord_sys_readback(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "kind": "coordinate_system",
        "name": item["name"],
        "origin_x_mm": item.get("origin_x_mm", 0.0),
        "origin_y_mm": item.get("origin_y_mm", 0.0),
        "origin_z_mm": item.get("origin_z_mm", 0.0),
        "rz_deg": item.get("rz_deg", 0.0),
        "ry_deg": item.get("ry_deg", 0.0),
        "rx_deg": item.get("rx_deg", 0.0),
    }


def _define_coordinate_systems(args: dict[str, Any]) -> dict[str, Any]:
    def validate(item: dict[str, Any]) -> None:
        if item["name"].strip().upper() == "GLOBAL":
            raise FakeError(
                "CONFLICT",
                "Built-in coordinate system 'Global' cannot be overwritten.",
                host_method="CoordSys.SetCoordSys",
            )

    return _define_batch(
        "sap_define_coordinate_systems",
        "coordinate_system",
        args,
        store=STATE.coordinate_systems,
        host_method="CoordSys.SetCoordSys",
        validate=validate,
        readback=_coord_sys_readback,
    )


_AXIS_CONSTRAINTS = frozenset({"diaphragm", "plate", "rod", "beam"})


def _constraint_readback(item: dict[str, Any]) -> dict[str, Any]:
    constraint_type = str(item.get("constraint_type", "body"))
    out: dict[str, Any] = {"kind": "constraint", "constraint_type": constraint_type, "name": item["name"]}
    if constraint_type in _AXIS_CONSTRAINTS:
        out["axis"] = item.get("axis", "z")
        out["csys"] = item.get("csys", "Global")
    else:
        dofs = item.get("dofs", {})
        out["dofs"] = {key: bool(dofs.get(key, False)) for key in ("ux", "uy", "uz", "rx", "ry", "rz")}
        if constraint_type != "local":
            out["csys"] = item.get("csys", "Global")
        if constraint_type == "weld":
            out["tolerance_mm"] = item.get("tolerance_mm", 0.0)
    return out


def _define_constraints(args: dict[str, Any]) -> dict[str, Any]:
    known_csys = {c["name"] for c in STATE.coordinate_systems}

    def validate(item: dict[str, Any]) -> None:
        if str(item.get("constraint_type", "body")) != "local" and item.get("csys") not in known_csys:
            raise FakeError(
                "NOT_FOUND",
                f"Coordinate system {item.get('csys')!r} was not found.",
                host_method="ConstraintDef.SetDiaphragm",
            )

    return _define_batch(
        "sap_define_constraints",
        "constraint",
        args,
        store=STATE.constraints,
        host_method="ConstraintDef.SetDiaphragm",
        validate=validate,
        readback=_constraint_readback,
    )


_FUNCTION_KINDS = frozenset(
    {
        "rs_user",
        "rs_from_file",
        "rs_eurocode8_2004",
        "rs_ibc_2012",
        "th_user",
        "th_user_periodic",
        "th_sine",
        "th_cosine",
        "th_ramp",
        "th_sawtooth",
        "th_triangular",
        "th_from_file",
        "psd_user",
        "ss_user",
    }
)


def _function_readback(item: dict[str, Any]) -> dict[str, Any]:
    kind = str(item.get("function_kind", ""))
    out: dict[str, Any] = {"kind": "function", "function_kind": kind, "name": item["name"]}
    if kind == "rs_user":
        out["damping_ratio"] = item.get("damping_ratio", 0.05)
        out["points"] = [
            {"period_s": p.get("period_s", 0.0), "value_ratio": p.get("value_ratio", 0.0)}
            for p in item.get("points", [])
        ]
    elif kind == "rs_from_file":
        out.update(
            {
                "file_path": item.get("file_path", ""),
                "header_lines": item.get("header_lines", 0),
                "damping_ratio": item.get("damping_ratio", 0.05),
                "abscissa_type": item.get("abscissa_type", "period"),
            }
        )
    elif kind == "rs_eurocode8_2004":
        for key in ("country", "direction", "spectrum_type", "ground_type", "ag_ratio", "q_ratio", "damping_ratio"):
            out[key] = item.get(key)
    elif kind == "rs_ibc_2012":
        for key in ("coeff_source", "ss_ratio", "s1_ratio", "tl_s", "site_class", "damping_ratio"):
            out[key] = item.get(key)
    elif kind in ("th_sine", "th_cosine"):
        out.update(
            {
                "period_s": item.get("period_s", 0.0),
                "steps_per_cycle": item.get("steps_per_cycle", 0),
                "cycles": item.get("cycles", 0),
                "amplitude_ratio": item.get("amplitude_ratio", 0.0),
            }
        )
    elif kind == "th_ramp":
        out.update(
            {
                "ramp_time_s": item.get("ramp_time_s", 0.0),
                "amplitude_ratio": item.get("amplitude_ratio", 0.0),
                "max_time_s": item.get("max_time_s", 0.0),
            }
        )
    elif kind == "th_sawtooth":
        out.update(
            {
                "period_s": item.get("period_s", 0.0),
                "ramp_time_s": item.get("ramp_time_s", 0.0),
                "cycles": item.get("cycles", 0),
                "amplitude_ratio": item.get("amplitude_ratio", 0.0),
            }
        )
    elif kind == "th_triangular":
        out.update(
            {
                "period_s": item.get("period_s", 0.0),
                "cycles": item.get("cycles", 0),
                "amplitude_ratio": item.get("amplitude_ratio", 0.0),
            }
        )
    elif kind == "th_from_file":
        out.update(
            {
                "file_path": item.get("file_path", ""),
                "header_lines": item.get("header_lines", 0),
                "value_type": item.get("value_type", "time_and_value"),
                "dt_s": item.get("dt_s", 0.0),
            }
        )
    elif kind in ("th_user", "th_user_periodic"):
        out["points"] = [
            {"time_s": p.get("time_s", 0.0), "value_ratio": p.get("value_ratio", 0.0)} for p in item.get("points", [])
        ]
        if kind == "th_user_periodic":
            out["cycles"] = item.get("cycles", 0)
    elif kind in ("psd_user", "ss_user"):
        out["points"] = [
            {"frequency_Hz": p.get("frequency_Hz", 0.0), "value_ratio": p.get("value_ratio", 0.0)}
            for p in item.get("points", [])
        ]
    return out


def _define_functions(args: dict[str, Any]) -> dict[str, Any]:
    def validate(item: dict[str, Any]) -> None:
        if item.get("function_kind") not in _FUNCTION_KINDS:
            raise FakeError(
                "INVALID_ARGUMENT",
                f"Unknown function kind {item.get('function_kind')!r}.",
                host_method="Func.SetFunction",
            )

    return _define_batch(
        "sap_define_functions",
        "function",
        args,
        store=STATE.functions,
        host_method="Func.SetFunction",
        validate=validate,
        readback=_function_readback,
    )


_DELETE_KIND_STORES = (
    "coordinate_system",
    "material",
    "frame_section",
    "area_section",
    "load_pattern",
    "function",
    "load_case",
    "load_combination",
    "mass_source",
    "constraint",
    "group",
    "section_cut",
)


def _delete_definitions(args: dict[str, Any]) -> dict[str, Any]:
    """Delete named model definitions (destructive; requires confirm=true)."""
    _, _, replayed, _ = _precheck("sap_delete_definitions", args, batch=True)
    if replayed is not None:
        return replayed
    items = args["items"]
    seen: set[tuple[str, str]] = set()
    planned: list[dict[str, Any]] = []
    for item in items:
        kind = str(item["kind"])
        name = str(item["name"])
        if (kind, name) in seen:
            raise FakeError(
                "CONFLICT",
                f"Duplicate definition deletion target {kind} {name!r} in batch request.",
                host_method="sap_delete_definitions",
            )
        seen.add((kind, name))
        if kind not in _DELETE_KIND_STORES:
            raise FakeError(
                "INVALID_ARGUMENT",
                f"Unknown definition kind {kind!r}.",
                host_method="sap_delete_definitions",
            )
        if kind == "coordinate_system" and name.strip().upper() == "GLOBAL":
            raise FakeError(
                "CONFLICT",
                "Built-in coordinate system 'Global' cannot be deleted.",
                host_method="CoordSys.Delete",
            )
        if kind == "group" and name.strip().upper() == "ALL":
            raise FakeError(
                "CONFLICT",
                "Built-in group 'ALL' cannot be deleted.",
                host_method="GroupDef.Delete",
            )
        store = {
            "coordinate_system": STATE.coordinate_systems,
            "material": STATE.materials,
            "frame_section": STATE.frame_sections,
            "area_section": STATE.area_sections,
            "load_pattern": STATE.load_patterns,
            "function": STATE.functions,
            "load_case": STATE.load_cases,
            "load_combination": STATE.load_combinations,
            "mass_source": STATE.mass_sources,
            "constraint": STATE.constraints,
            "group": STATE.groups,
            "section_cut": STATE.section_cuts,
        }[kind]
        if not any(entry["name"] == name for entry in store):
            raise FakeError(
                "NOT_FOUND",
                f"{kind} {name!r} was not found.",
                host_method="sap_delete_definitions",
            )
        planned.append({"kind": kind, "name": name, "action": "delete"})

    def apply() -> dict[str, list[dict[str, Any]]]:
        deleted = []
        for item in items:
            kind = str(item["kind"])
            name = str(item["name"])
            store = {
                "coordinate_system": STATE.coordinate_systems,
                "material": STATE.materials,
                "frame_section": STATE.frame_sections,
                "area_section": STATE.area_sections,
                "load_pattern": STATE.load_patterns,
                "function": STATE.functions,
                "load_case": STATE.load_cases,
                "load_combination": STATE.load_combinations,
                "mass_source": STATE.mass_sources,
                "constraint": STATE.constraints,
                "group": STATE.groups,
                "section_cut": STATE.section_cuts,
            }[kind]
            store[:] = [entry for entry in store if entry["name"] != name]
            if kind == "load_case":
                STATE.run_flags.pop(name, None)
                STATE.case_status.pop(name, None)
            deleted.append({"kind": kind, "name": name})
        return {"created": [], "modified": [], "deleted": deleted}

    return _execute_write("sap_delete_definitions", args, plan=planned, apply=apply)


def _list_design_combinations(args: dict[str, Any]) -> dict[str, Any]:
    """Design combination names and selection state for one family."""
    design_kind = str(args["design_kind"])
    if design_kind not in _DESIGN_KINDS:
        raise FakeError(
            "INVALID_ARGUMENT",
            f"Unknown design kind {design_kind!r}.",
        )
    offset, limit = _check_paging(args)
    rows = [dict(row) for row in STATE.design_combinations.get(design_kind, [])]
    summary, page = _paged(rows, offset, limit)
    return _success("sap_list_design_combinations", summary, {"items": page})


def _execute_simple_write(
    tool: str,
    args: dict[str, Any],
    *,
    plan: list[dict[str, Any]],
    apply: Any = None,
    details_fn: Any = None,
    bump_revision: bool = True,
    clear_currency: bool = True,
) -> dict[str, Any]:
    """The write pipeline for tools without an item batch (file, analysis, design)."""
    op_id, inputs, replayed, dry_run = _precheck(tool, args, batch=False)
    if not op_id:
        op_id = _mint_op_id(tool)
    if dry_run:
        for pre in _preconditions(tool):
            _check_precondition(pre, tool)
        return _dry_run_envelope(tool, op_id, plan)
    if replayed is not None:
        return replayed
    for pre in _preconditions(tool):
        _check_precondition(pre, tool)
    _require_owned(tool)
    planned = plan
    _journal_begin(op_id, tool, inputs, planned)
    try:
        read_back = apply() if apply is not None else {"created": [], "modified": [], "deleted": []}
    except FakeError:
        _journal_complete(op_id, status="failed", result=None)
        raise
    if bump_revision:
        STATE.model_revision += 1
        STATE.dirty = True
    if clear_currency:
        STATE.analysis_current = False
    change_set = {
        "created": list(read_back.get("created", [])),
        "modified": list(read_back.get("modified", [])),
        "deleted": list(read_back.get("deleted", [])),
        "model_revision": STATE.model_revision,
    }
    env = _write_envelope(tool, op_id, change_set, details_fn=details_fn)
    _journal_complete(op_id, status="completed", result=env)
    return env


def _owned_lock() -> str | None:
    """The pid holding the fake lock, when its owner process is still alive."""
    if not CONTROL:
        return None
    path = Path(CONTROL).parent / "sap2000-mcp-fake.lock"
    if not path.is_file():
        try:
            path.write_text(str(os.getpid()))
        except OSError:
            return None
        return None
    try:
        owner = int(path.read_text().strip())
    except OSError, ValueError:
        return None
    if owner == os.getpid():
        return None
    try:
        os.kill(owner, 0)
    except OSError:
        try:
            path.write_text(str(os.getpid()))
        except OSError:
            return None
        return None
    return str(owner)


def _leave_units_changed(fault: dict[str, Any] | None) -> None:
    """Apply the units_left_changed fault: present units stay changed, unverified."""
    if fault is None:
        return
    STATE.units = str(fault.get("units", "kN_m_C"))
    STATE.units_verified = False
    STATE.units_state = "unit_state_unknown"


def _call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    if name not in TOOLS:
        raise FakeError("INVALID_ARGUMENT", f"Unknown tool: {name}.")
    if _owned_lock() is not None:
        raise FakeError(
            "HOST_LOCKED",
            "Another sap2000-mcp fake process holds the model lock.",
            hint="Stop the other fake process before calling this one.",
        )
    _check_args(name, args)
    if STATE.pop_fault(name, {"crash_during_call"}):
        os._exit(1)
    reads = name not in WRITE_TOOLS and name not in (
        "sap_create_model",
        "sap_open_model",
        "sap_save_model",
        "sap_save_model_as",
        "sap_close_model",
        "sap_export_joint",
        "sap_set_run_cases",
        "sap_run_analysis",
        "sap_delete_analysis_results",
        "sap_run_design",
    )
    if STATE.pop_fault(name, {"timeout_before_apply"}):
        STATE.persist_state()
        _leave_units_changed(STATE.pop_fault(name, {"units_left_changed"}))
        raise FakeError(
            "TIMEOUT_NO_EFFECT",
            f"Fake host call {name!r} timed out before dispatch.",
            retryable=True,
        )
    if reads:
        for pre in _preconditions(name):
            _check_precondition(pre, name)
        env = _dispatch(name, args)
        _leave_units_changed(STATE.pop_fault(name, {"units_left_changed"}))
        return env
    # A dry_run never mutates, so losing its reply has no effect: the fault stays
    # armed for the apply (the server journals nothing for a dry_run).
    after = None if args.get("dry_run") else STATE.pop_fault(name, {"timeout_after_apply"})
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
            f"Write host call {name!r} timed out while executing; reconcile before retrying.",
            hint=f"Call sap_reconcile_operation(op_id={op_id!r}).",
        )
    _leave_units_changed(STATE.pop_fault(name, {"units_left_changed"}))
    return env


def _dispatch(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Run one tool against the in-memory model."""
    if name == "sap_get_server_info":
        return _server_info(args)
    if name == "sap_get_model_status":
        return _model_status(args)
    if name == "sap_check_model":
        return _check_model(args)
    if name == "sap_reconcile_operation":
        return _reconcile(args)
    if name in (
        "sap_list_joints",
        "sap_list_frames",
        "sap_list_areas",
        "sap_list_materials",
        "sap_list_frame_sections",
        "sap_list_area_sections",
        "sap_list_load_patterns",
        "sap_list_load_cases",
        "sap_list_load_combinations",
        "sap_list_groups",
        "sap_list_constraints",
        "sap_list_coordinate_systems",
        "sap_list_section_cuts",
    ):
        return _lists(name, args)
    if name in ("sap_get_frame_details", "sap_get_area_details", "sap_get_joint_connectivity"):
        return _details(name, args)
    if name == "sap_get_assigned_loads":
        return _assigned_loads(args)
    if name == "sap_get_selection":
        return _selection(args)
    if name == "sap_create_model":
        return _create_model(args)
    if name == "sap_open_model":
        return _open_model(args)
    if name == "sap_save_model":
        return _save_model(args)
    if name == "sap_save_model_as":
        return _save_model_as(args)
    if name == "sap_close_model":
        return _close_model(args)
    if name == "sap_export_joint":
        return _export_joint(args)
    if name == "sap_set_run_cases":
        return _set_run_cases(args)
    if name == "sap_run_analysis":
        return _run_analysis(args)
    if name == "sap_get_analysis_status":
        return _analysis_status(args)
    if name == "sap_delete_analysis_results":
        return _delete_analysis_results(args)
    if name == "sap_get_joint_reactions":
        return _get_joint_reactions(args)
    if name == "sap_get_frame_forces":
        return _get_frame_forces(args)
    if name == "sap_get_base_reactions":
        return _get_base_reactions(args)
    if name == "sap_run_design":
        return _run_design(args)
    if name == "sap_get_design_results":
        return _get_design_results(args)
    if name == "sap_list_design_combinations":
        return _list_design_combinations(args)
    if name == "sap_list_tables":
        return _list_tables(args)
    if name == "sap_get_table_fields":
        return _get_table_fields(args)
    if name == "sap_read_table":
        return _read_table(args)
    if name == "sap_add_frames":
        return _add_frames(args)
    if name == "sap_add_areas":
        return _add_areas(args)
    if name == "sap_assign_frame_sections":
        return _assign_frame_sections(args)
    if name == "sap_assign_area_sections":
        return _assign_area_sections(args)
    if name == "sap_assign_restraints":
        return _assign_restraints(args)
    if name == "sap_assign_joint_loads":
        return _assign_loads("sap_assign_joint_loads", "joint", "joint", args)
    if name == "sap_assign_frame_loads":
        return _assign_loads("sap_assign_frame_loads", "frame", "frame", args)
    if name == "sap_assign_area_loads":
        return _assign_loads("sap_assign_area_loads", "area", "area", args)
    if name == "sap_assign_frame_local_axes":
        return _assign_local_axes("sap_assign_frame_local_axes", "frame", args)
    if name == "sap_assign_area_local_axes":
        return _assign_local_axes("sap_assign_area_local_axes", "area", args)
    if name == "sap_define_materials":
        return _define_materials(args)
    if name == "sap_define_frame_sections":
        return _define_frame_sections(args)
    if name == "sap_define_area_sections":
        return _define_area_sections(args)
    if name == "sap_define_load_patterns":
        return _define_load_patterns(args)
    if name == "sap_define_load_cases":
        return _define_load_cases(args)
    if name == "sap_define_load_combinations":
        return _define_load_combinations(args)
    if name == "sap_define_constraints":
        return _define_constraints(args)
    if name == "sap_define_groups":
        return _define_groups(args)
    if name == "sap_define_coordinate_systems":
        return _define_coordinate_systems(args)
    if name == "sap_define_mass_source":
        return _define_mass_source(args)
    if name == "sap_define_functions":
        return _define_functions(args)
    if name == "sap_delete_definitions":
        return _delete_definitions(args)
    raise AssertionError(f"allowlisted tool {name} has no fake handler")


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
            types.Tool(
                name=name,
                description=DESCRIPTIONS[name],
                input_schema=TOOLS[name],
                annotations=types.ToolAnnotations(
                    read_only_hint=ANNOTATIONS[name]["read_only_hint"],
                    destructive_hint=ANNOTATIONS[name]["destructive_hint"],
                    idempotent_hint=ANNOTATIONS[name]["idempotent_hint"],
                    open_world_hint=ANNOTATIONS[name]["open_world_hint"],
                ),
                _meta=META[name],
            )
            for name in TOOLS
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
    """Run one tool and answer in the sap2000-mcp envelope shape."""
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


def _workspace_arg() -> str | None:
    """The `--workspace` value in this process's argv (both spellings), or `None`."""
    argv = sys.argv[1:]
    for index, arg in enumerate(argv):
        if arg == "--workspace" and index + 1 < len(argv):
            return argv[index + 1]
        if arg.startswith("--workspace="):
            return arg.partition("=")[2]
    return None


def _write_instance_lock() -> None:
    """Write the per-instance lock record the real server writes at bind (`safety/lock.py`).

    `<workspace>/.eng/state/locks/instance-<pid>.lock.json` with `host_pid`, this server's
    `server_pid`, `acquired_at` and `host_mode`; nothing is written without a `--workspace`.
    """
    workspace = _workspace_arg()
    if workspace is None:
        return
    path = Path(workspace) / ".eng" / "state" / "locks" / f"instance-{PID}.lock.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "host_pid": PID,
        "server_pid": os.getpid(),
        "acquired_at": STARTED_AT,
        "host_mode": "launch",
    }
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")


async def main() -> None:
    """Serve over stdio until the client closes the pipe."""
    # Lane 9b: the real serverInfo is name "sap2000-mcp" at the pinned server version; the build
    # check compares the version, so the fake must report the same pair or no preflight can pass.
    server: Server[Any] = Server(
        "sap2000-mcp", version=SERVER_VERSION, on_list_tools=on_list_tools, on_call_tool=on_call_tool
    )
    _write_instance_lock()  # the real server takes its instance lock at bind, before serving
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
