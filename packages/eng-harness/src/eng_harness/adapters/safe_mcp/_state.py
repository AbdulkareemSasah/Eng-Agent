"""SAFE model-state reader, status and fingerprint (plan 0017 T5; spec 0017 AC9, AC10, section 4.4).

Reads the section-4.4 lists through one role call, paging every list to the end at
the server maximum (5000, the documented `MAX_PAGE_LIMIT`), and maps the rows to the
neutral kinds. Sections, materials and soil supports reuse the T4 row readers; grids,
points, frames (always kind `other`), areas (always kind `slab`), the load set and the
point loads are mapped here from the documented `data.items` rows with the
unit-suffixed fields converted by `eng_contract.units`. Stories feed only the
fingerprint counts (a footing model has none, L9). Nothing is invented: an area or
frame missing from its details, or a missing or unusable value, is `HOST_ERROR`
(`UNEXPECTED_REPLY`) naming the tool; a combination with no neutral form is left out
with an `info` issue. The fingerprint is `sha256(canonical_json(...))` over the host
sections as read, the identity-free status (revision, flags and units, never the path or
model id, so working copies compare equal) and the object counts, lists ordered, so every
edit kind of section 4.4 changes it.
"""

import math
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import PureWindowsPath
from typing import Any, NoReturn

from eng_contract.canonical import canonical_json, payload_sha256
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import IdSource
from eng_contract.issues import ModelIssue, Severity
from eng_contract.kinds.model import (
    Area,
    AreaKind,
    AreaPlacements,
    Axis,
    Combination,
    CombinationType,
    Frame,
    FrameKind,
    FramePlacements,
    GridLine,
    GridSystem,
    GridSystem1,
    LoadPattern,
    LoadSet,
    PatternType,
)
from eng_contract.units import convert
from eng_contract.verdicts import Subject, SubjectKind
from pydantic import BaseModel

from eng_harness._kinds import JointLoad, JointLoads, ModelPoint, ModelPoints
from eng_harness.adapters.safe_mcp._errors import (
    SafeErrorMapper,
    page_items,
    parse_safe_error_reply,
    success_body,
)
from eng_harness.adapters.safe_mcp._reads import materials_from_rows, sections_from_rows, soil_supports_from_rows
from eng_harness.kinds.csi import CsiModelStatus
from eng_harness.servers import CallEffect

__all__ = ["SafeStateReader", "StateRead", "fingerprint"]

_INFO = Severity.INFO

_PAGE_LIMIT = 5000  # the server maximum page size (safe-mcp read_service MAX_PAGE_LIMIT)
_DETAILS_BATCH = 500  # the server cap on one detail batch (safe-mcp read_service)

_STORIES_TOOL = "safe_list_stories"
_GRIDS_TOOL = "safe_list_grids"
_JOINTS_TOOL = "safe_list_joints"
_FRAMES_TOOL = "safe_list_frames"
_FRAME_DETAILS_TOOL = "safe_get_frame_details"
_AREAS_TOOL = "safe_list_areas"
_AREA_DETAILS_TOOL = "safe_get_area_details"
_ASSIGNED_TOOL = "safe_get_assigned_loads"
_STATUS_TOOL = "safe_get_model_status"

_FINGERPRINT_STATUS_KEYS = (
    "model_revision",
    "dirty",
    "locked",
    "analysis_current",
    "units_verified",
    "present_units",
)
"""Status fields in the fingerprint: content only, never identity (path, model id)."""

HostCall = Callable[[str, dict[str, Any], CallEffect], Awaitable[Mapping[str, Any]]]
"""One role call returning the raw tool result (the `ServerManager.call` shape)."""

_PATTERN = {
    "dead": PatternType.DEAD,
    "superdead": PatternType.SUPERIMPOSED_DEAD,
    "live": PatternType.LIVE,
    "reducelive": PatternType.OTHER,  # native type with no neutral form
    "quake": PatternType.SEISMIC,
    "wind": PatternType.WIND,
    "snow": PatternType.SNOW,
    "temperature": PatternType.OTHER,  # native type with no neutral form
    "rooflive": PatternType.ROOF_LIVE,
    "notional": PatternType.OTHER,  # native type with no neutral form
}
"""Documented native pattern types (safe-mcp `define` docs, normalized lower case)."""

_COMBO = {
    0: CombinationType.LINEAR_ADD,
    1: CombinationType.ENVELOPE,
    2: CombinationType.ABSOLUTE_ADD,
    3: CombinationType.SRSS,
    4: CombinationType.RANGE,
}
"""Documented combination type codes (safe-mcp `read_service._COMBO_TYPE_NAMES`)."""

_COMBO_ITEM = {"case": "load_case", "combo": "load_combination"}
"""The documented component kinds of a combination (the contract coerces them)."""


def _ordered(value: object) -> object:
    """`value` with each list of objects sorted by canonical text; other lists keep order."""
    if isinstance(value, dict):
        return {key: _ordered(item) for key, item in value.items()}
    if isinstance(value, list):
        items = [_ordered(item) for item in value]
        if items and all(isinstance(item, dict) for item in items):
            return sorted(items, key=canonical_json)
        return items
    return value


def fingerprint(sections: Mapping[str, object], object_counts: Mapping[str, int]) -> str:
    """SHA-256 of the canonical JSON of the host `sections` as read, lists ordered, plus `object_counts`.

    The sections are the host rows as read; the file's save time is not part of it (spec 0017 4.4).
    """
    return payload_sha256({"sections": _ordered(sections), "object_counts": dict(object_counts)})


@dataclass(frozen=True)
class StateRead:
    """One model-state read: the nine neutral payloads by kind, the host status and the fingerprint."""

    payloads: dict[str, BaseModel]
    status: CsiModelStatus
    fingerprint: str
    issues: tuple[ModelIssue, ...] = field(default_factory=tuple)


def _bad(tool: str, field: str, message: str, *, received: Any = None) -> NoReturn:
    """Raise `HOST_ERROR` (`UNEXPECTED_REPLY`) for a missing or unusable reply value."""
    raise ContractError(
        ErrorCode.HOST_ERROR,
        f"{tool}: {message}",
        retryable=False,
        host_code="UNEXPECTED_REPLY",
        host_method=tool,
        field=field,
        received=received,
    )


def _num(value: object, *, field: str, tool: str) -> float:
    """A host quantity as a finite float: bools and non-numbers are not quantities, never coerced."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        _bad(tool, field, f"{field}: the host value is not a number", received=value)
    if not math.isfinite(value):
        _bad(tool, field, f"{field}: the host value is not finite", received=value)
    return float(value)


def _mm(value: object, *, field: str, tool: str) -> float:
    """Millimetres from the boundary `mm` field."""
    return convert(_num(value, field=field, tool=tool), "mm", "mm")


def _kn(value: object, *, field: str, tool: str) -> float:
    """Kilonewtons from the boundary `kN` field."""
    return convert(_num(value, field=field, tool=tool), "kN", "kN")


def _knm(value: object, *, field: str, tool: str) -> float:
    """Kilonewton-metres from the boundary `kN.m` field."""
    return convert(_num(value, field=field, tool=tool), "kN.m", "kN.m")


def _ratio(value: object, *, field: str, tool: str) -> float:
    """A dimensionless ratio from the boundary ratio field."""
    return convert(_num(value, field=field, tool=tool), "1", "1")


def _deg(value: object, *, field: str, tool: str) -> float:
    """Degrees from the boundary `deg` field."""
    return convert(_num(value, field=field, tool=tool), "deg", "deg")


def _point(raw: object, *, field: str, tool: str) -> dict[str, float]:
    """A host point as a plain dict; frames and areas coerce it through `model_validate`."""
    if not isinstance(raw, Mapping):
        _bad(tool, field, f"{field}: the host point is not an object", received=raw)
    return {
        "x_mm": _mm(raw["x_mm"], field=f"{field}.x_mm", tool=tool),
        "y_mm": _mm(raw["y_mm"], field=f"{field}.y_mm", tool=tool),
        "z_mm": _mm(raw["z_mm"], field=f"{field}.z_mm", tool=tool),
    }


def _grid_lines(lines: object, axis: Axis, *, tool: str) -> list[GridLine]:
    """Grid lines along one axis; a missing list is empty (the server default)."""
    if lines is None:
        return []
    if not isinstance(lines, list):
        _bad(tool, "lines", "the host grid lines are not a list", received=lines)
    return [
        GridLine(
            id=line["id"],
            axis=axis,
            coordinate_mm=_mm(line["ordinate_mm"], field="ordinate_mm", tool=tool),
            visible=line.get("visible", True),
        )
        for line in lines
    ]


def grids(items: list[dict[str, Any]]) -> tuple[GridSystem, list[ModelIssue]]:
    """Cartesian grid systems; any other grid type has no neutral form and is left out (AC9)."""
    try:
        systems: list[GridSystem1] = []
        issues: list[ModelIssue] = []
        for row in items:
            name = row["name"]
            if str(row["type"]).lower() != "cartesian":
                issues.append(
                    ModelIssue(
                        severity=_INFO,
                        code="GRID_TYPE_NOT_MAPPED",
                        subject=Subject(kind=SubjectKind.GRID_LINE, id=name),
                        message=f"grid system {name!r} is not Cartesian and has no neutral form; left out",
                    )
                )
                continue
            systems.append(
                GridSystem1(
                    name=name,
                    origin_x_mm=_mm(row.get("origin_x_mm", 0.0), field="origin_x_mm", tool=_GRIDS_TOOL),
                    origin_y_mm=_mm(row.get("origin_y_mm", 0.0), field="origin_y_mm", tool=_GRIDS_TOOL),
                    rotation_deg=_deg(row.get("rotation_deg", 0.0), field="rotation_deg", tool=_GRIDS_TOOL),
                    lines=_grid_lines(row.get("x_lines"), Axis.X, tool=_GRIDS_TOOL)
                    + _grid_lines(row.get("y_lines"), Axis.Y, tool=_GRIDS_TOOL),
                )
            )
        return GridSystem(systems=systems), issues
    except (KeyError, AttributeError, TypeError, ValueError) as error:
        _bad(_GRIDS_TOOL, "rows", f"a grid row cannot be mapped ({error})")


def points(items: list[dict[str, Any]]) -> ModelPoints:
    """Every listed joint as a model point in boundary mm (restraints feed no v1 kind)."""
    try:
        return ModelPoints(
            points=[
                ModelPoint(
                    name=row["name"],
                    x_mm=_mm(row["x_mm"], field="x_mm", tool=_JOINTS_TOOL),
                    y_mm=_mm(row["y_mm"], field="y_mm", tool=_JOINTS_TOOL),
                    z_mm=_mm(row["z_mm"], field="z_mm", tool=_JOINTS_TOOL),
                )
                for row in items
            ]
        )
    except (KeyError, AttributeError, TypeError, ValueError) as error:
        _bad(_JOINTS_TOOL, "rows", f"a joint row cannot be mapped ({error})")


def frame_placements(rows: list[dict[str, Any]], details: list[dict[str, Any]]) -> FramePlacements:
    """Frames joined with their details; every frame is kind `other` (spec 0017 AC9)."""
    try:
        by_name = {row["name"]: row for row in details}
        frames = []
        for row in rows:
            name = row["name"]
            detail = by_name.get(name)
            if detail is None:
                _bad(_FRAME_DETAILS_TOOL, "rows", f"frame {name!r} is missing from the frame details")
            frames.append(
                Frame.model_validate(
                    {
                        "id": name,
                        "kind": FrameKind.OTHER,
                        "section": row["section"],
                        "i_joint": detail["point1"]["point"],
                        "j_joint": detail["point2"]["point"],
                        "i": _point(detail["point1"], field="point1", tool=_FRAME_DETAILS_TOOL),
                        "j": _point(detail["point2"], field="point2", tool=_FRAME_DETAILS_TOOL),
                        "story": row.get("story") or None,
                        "rotation_deg": _num(
                            detail["local_angle_deg"], field="local_angle_deg", tool=_FRAME_DETAILS_TOOL
                        ),
                    }
                )
            )
        return FramePlacements(frames=frames)
    except (KeyError, AttributeError, TypeError, ValueError) as error:
        _bad(_FRAMES_TOOL, "rows", f"a frame row cannot be mapped ({error})")


def area_placements(rows: list[dict[str, Any]], details: list[dict[str, Any]]) -> AreaPlacements:
    """Areas joined with their details; every area is kind `slab` (spec 0017 section 4.4)."""
    try:
        by_name = {row["name"]: row for row in details}
        areas = []
        for row in rows:
            name = row["name"]
            detail = by_name.get(name)
            if detail is None:
                _bad(_AREA_DETAILS_TOOL, "rows", f"area {name!r} is missing from the area details")
            names = detail["points"]
            if not isinstance(names, list) or any(not isinstance(item, str) for item in names):
                _bad(_AREA_DETAILS_TOOL, "points", f"area {name!r} names no joints", received=names)
            areas.append(
                Area.model_validate(
                    {
                        "id": name,
                        "kind": AreaKind.SLAB,
                        "section": row["section"],
                        "points": [
                            _point(vertex, field="vertices", tool=_AREA_DETAILS_TOOL) for vertex in detail["vertices"]
                        ],
                        "joints": names,
                        "story": row.get("story") or None,
                    }
                )
            )
        return AreaPlacements(areas=areas)
    except (KeyError, AttributeError, TypeError, ValueError) as error:
        _bad(_AREAS_TOOL, "rows", f"an area row cannot be mapped ({error})")


def load_set(patterns: list[dict[str, Any]], combos: list[dict[str, Any]]) -> tuple[LoadSet, list[ModelIssue]]:
    """Patterns and combinations; frame and area loads are not read in v1 (spec 0017 section 4.4)."""
    try:
        issues: list[ModelIssue] = []
        kept: list[Combination] = []
        for row in combos:
            name = row["name"]
            kind = _COMBO.get(row["combo_type"])
            parts = row["components"]
            if kind is None or not isinstance(parts, list):
                issues.append(
                    ModelIssue(
                        severity=_INFO,
                        code="COMBINATION_NOT_MAPPED",
                        subject=Subject(kind=SubjectKind.MODEL, id=name),
                        message=f"combination {name!r} has no neutral form; left out",
                    )
                )
                continue
            if not parts:
                issues.append(
                    ModelIssue(
                        severity=_INFO,
                        code="COMBINATION_EMPTY_OMITTED",
                        subject=Subject(kind=SubjectKind.MODEL, id=name),
                        message=f"combination {name!r} has no components; left out",
                    )
                )
                continue
            items = []
            for part in parts:
                item_kind = _COMBO_ITEM.get(part["kind"]) if isinstance(part, dict) else None
                if item_kind is None:
                    kind = None
                    break
                items.append(
                    {
                        "case": {"case": part["name"], "case_type": item_kind},
                        "scale_ratio": _num(part["factor"], field="factor", tool="safe_list_load_combinations"),
                    }
                )
            if kind is None:
                issues.append(
                    ModelIssue(
                        severity=_INFO,
                        code="COMBINATION_NOT_MAPPED",
                        subject=Subject(kind=SubjectKind.MODEL, id=name),
                        message=f"combination {name!r} has no neutral form; left out",
                    )
                )
                continue
            kept.append(Combination.model_validate({"name": name, "type": kind, "items": items}))
        return (
            LoadSet.model_validate(
                {
                    "patterns": [
                        LoadPattern(
                            name=row["name"],
                            type=_PATTERN.get(str(row["pattern_type"]).lower(), PatternType.OTHER),
                            self_weight_ratio=_ratio(
                                row["self_weight_ratio"],
                                field="self_weight_ratio",
                                tool="safe_list_load_patterns",
                            ),
                        )
                        for row in patterns
                    ],
                    "combinations": kept,
                    "frame_loads": [],
                    "area_loads": [],
                }
            ),
            issues,
        )
    except (KeyError, AttributeError, TypeError, ValueError) as error:
        _bad("safe_list_load_combinations", "rows", f"a load row cannot be mapped ({error})")


def joint_loads(items: list[dict[str, Any]]) -> JointLoads:
    """Point loads with the six components in kN and kN.m; punch dimensions ride no read (T7)."""
    try:
        return JointLoads(
            loads=[
                JointLoad(
                    joint=row["object_name"],
                    pattern=row["load_pattern"],
                    fx_kn=_kn(row["fx_kN"], field="fx_kN", tool=_ASSIGNED_TOOL),
                    fy_kn=_kn(row["fy_kN"], field="fy_kN", tool=_ASSIGNED_TOOL),
                    fz_kn=_kn(row["fz_kN"], field="fz_kN", tool=_ASSIGNED_TOOL),
                    mx_knm=_knm(row["mx_kNm"], field="mx_kNm", tool=_ASSIGNED_TOOL),
                    my_knm=_knm(row["my_kNm"], field="my_kNm", tool=_ASSIGNED_TOOL),
                    mz_knm=_knm(row["mz_kNm"], field="mz_kNm", tool=_ASSIGNED_TOOL),
                )
                for row in items
            ]
        )
    except (KeyError, AttributeError, TypeError, ValueError) as error:
        _bad(_ASSIGNED_TOOL, "rows", f"a joint load row cannot be mapped ({error})")


def status_of(body: Mapping[str, Any], counts: Mapping[str, int]) -> CsiModelStatus:
    """The model status: units, lock, object counts, server version and the file base name (AC9)."""
    data = body["data"]
    units = data.get("present_units")
    if not isinstance(units, str) or not units:
        _bad(_STATUS_TOOL, "present_units", "the host status names no present units", received=units)
    provenance = body.get("provenance")
    host = provenance.get("host") if isinstance(provenance, dict) else None
    version = host.get("version", "") if isinstance(host, dict) else ""
    path = data.get("model_path") or ""
    try:
        return CsiModelStatus(
            units=units,
            locked=bool(data.get("locked", False)),
            object_counts=dict(counts),
            program_version=str(version),
            file_name=PureWindowsPath(path).name,
        )
    except (KeyError, AttributeError, TypeError, ValueError) as error:
        _bad(_STATUS_TOOL, "status", f"the host status cannot be mapped ({error})")


class SafeStateReader:
    """Reads the model-state set through `call` on the single role of the safe-mcp server."""

    def __init__(self, *, call: HostCall, ids: IdSource) -> None:
        """`call` is one role call returning the raw tool result; `ids` mints incident ids."""
        self._call = call
        self._ids = ids

    async def read(self) -> StateRead:
        """Read the bound instance: every list to the end, details, then the status and the mapping."""
        story_rows = await self._paged(_STORIES_TOOL, {})
        grid_rows = await self._paged(_GRIDS_TOOL, {})
        joint_rows = await self._paged(_JOINTS_TOOL, {})
        frame_rows = await self._paged(_FRAMES_TOOL, {})
        area_rows = await self._paged(_AREAS_TOOL, {})
        area_section_rows = await self._paged("safe_list_area_sections", {})
        material_rows = await self._paged("safe_list_materials", {})
        spring_rows = await self._paged("safe_list_spring_properties", {})
        pattern_rows = await self._paged("safe_list_load_patterns", {})
        case_rows = await self._paged("safe_list_load_cases", {})
        combo_rows = await self._paged("safe_list_load_combinations", {})
        assigned_rows = await self._paged(_ASSIGNED_TOOL, {"object_type": "point"})
        frame_details = await self._details(_FRAME_DETAILS_TOOL, frame_rows)
        area_details = await self._details(_AREA_DETAILS_TOOL, area_rows)
        status_body = await self._invoke(_STATUS_TOOL, {})

        issues: list[ModelIssue] = []
        grid_system, grid_issues = grids(grid_rows)
        found_sections, section_issues = sections_from_rows(area_section_rows)
        found_materials, material_issues = materials_from_rows(material_rows)
        found_soil, soil_issues = soil_supports_from_rows(spring_rows, area_rows, area_details)
        found_loads, load_issues = load_set(pattern_rows, combo_rows)
        issues.extend(grid_issues)
        issues.extend(section_issues)
        issues.extend(material_issues)
        issues.extend(soil_issues)
        issues.extend(load_issues)
        counts = {
            "stories": len(story_rows),
            "grids": len(grid_rows),
            "joints": len(joint_rows),
            "frames": len(frame_rows),
            "areas": len(area_rows),
            "area_sections": len(area_section_rows),
            "materials": len(material_rows),
            "springs": len(spring_rows),
            "patterns": len(pattern_rows),
            "cases": len(case_rows),
            "combos": len(combo_rows),
            "assigned": len(assigned_rows),
        }
        payloads: dict[str, BaseModel] = {
            "model.grid_system/1": grid_system,
            "model.area_placements/1": area_placements(area_rows, area_details),
            "model.frame_placements/1": frame_placements(frame_rows, frame_details),
            "harness.model_points/1": points(joint_rows),
            "model.sections/1": found_sections,
            "model.materials/1": found_materials,
            "model.load_set/1": found_loads,
            "harness.joint_loads/1": joint_loads(assigned_rows),
            "harness.safe_soil_supports/1": found_soil,
        }
        host = {
            "stories": story_rows,
            "grids": grid_rows,
            "joints": joint_rows,
            "frames": frame_rows,
            "frame_details": frame_details,
            "areas": area_rows,
            "area_details": area_details,
            "area_sections": area_section_rows,
            "materials": material_rows,
            "springs": spring_rows,
            "patterns": pattern_rows,
            "cases": case_rows,
            "combos": combo_rows,
            "assigned": assigned_rows,
            "status": {key: status_body["data"].get(key) for key in _FINGERPRINT_STATUS_KEYS},
        }
        return StateRead(payloads, status_of(status_body, counts), fingerprint(host, counts), tuple(issues))

    async def _invoke(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """The success envelope body of `tool`; an error reply raises the mapped `ContractError`."""
        raw = dict(await self._call(tool, arguments, CallEffect.READ))
        if (reply := parse_safe_error_reply(raw)) is not None:
            detail = SafeErrorMapper(self._ids).map(reply, effect=CallEffect.READ, tool=tool, op_id="")
            extra = {
                name: getattr(detail, name)
                for name in (
                    "incident_id",
                    "host_code",
                    "host_method",
                    "precondition",
                    "hint",
                    "field",
                    "op_id",
                    "expected",
                    "received",
                )
                if getattr(detail, name) is not None
            }
            raise ContractError(detail.code, detail.message, retryable=detail.retryable, **extra)
        return success_body(raw, tool=tool)

    async def _paged(self, tool: str, arguments: dict[str, Any]) -> list[dict[str, Any]]:
        """Every item of a paged list, in order; `LIMIT_EXCEEDED` on the first incomplete page."""
        rows: list[dict[str, Any]] = []
        offset = 0
        while True:
            page = await self._invoke(tool, {**arguments, "offset": offset, "limit": _PAGE_LIMIT})
            items, truncated = page_items(page, tool=tool)
            rows.extend(items)
            if not truncated:
                return rows
            if not items:
                raise ContractError(
                    ErrorCode.HOST_ERROR,
                    f"{tool}: the host truncated a page without rows",
                    retryable=False,
                    host_code="UNEXPECTED_REPLY",
                    host_method=tool,
                )
            offset += len(items)

    async def _details(self, tool: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The detail items of `rows` by name, chunked at the server's 500-name cap; no call when empty."""
        if not rows:
            return []
        try:
            names = [row["name"] for row in rows]
        except (KeyError, AttributeError, TypeError, ValueError) as error:
            _bad(tool, "rows", f"a list row names nothing to detail ({error})")
        found: list[dict[str, Any]] = []
        for start in range(0, len(names), _DETAILS_BATCH):
            items, _truncated = page_items(
                await self._invoke(tool, {"names": names[start : start + _DETAILS_BATCH]}), tool=tool
            )
            found.extend(items)
        return found
