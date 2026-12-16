"""ETABS replies mapped to neutral kinds and the harness status (plan 0016 T4; spec 0016 §§4.5, 4.9).

Units: every boundary field names its unit (`_mm`, `_deg`, `_MPa`, `_kN_m3`, `_kN`, `_kN_m`, `_kPa`);
converted to the canonical unit by `eng_contract.units`, never by hand. `poisson` and
`self_weight_ratio` are dimensionless. Errors: `ContractError` `HOST_ERROR` (`UNEXPECTED_REPLY`) from
every mapper for a missing or unusable reply value — never a bare `KeyError` or a pydantic
`ValidationError`. A material with an R-1-omitted type-expected value and a non-Cartesian grid system
are left out with an `info` issue instead (AC12), as are the non-uniform frame and area loads, which
the neutral load kinds cannot carry; joint loads have no neutral field and are left out silently.
"""

import math
from collections.abc import Callable, Mapping
from functools import wraps
from pathlib import PureWindowsPath
from typing import Any, NoReturn

from eng_contract.errors import ContractError, ErrorCode
from eng_contract.issues import ModelIssue, Severity
from eng_contract.kinds.model import (
    Area,
    AreaLoad,
    AreaPlacements,
    AreaSection,
    AreaSectionKind,
    Axis,
    Circular,
    Combination,
    CombinationType,
    Frame,
    FrameKind,
    FrameLoad,
    FramePlacements,
    FrameSection,
    GridLine,
    GridSystem,
    GridSystem1,
    JointRestraint,
    JointRestraints,
    LoadDirection,
    LoadPattern,
    LoadSet,
    Material,
    Materials,
    MaterialType,
    OtherShape,
    PatternType,
    Rectangular,
    Sections,
    Stories,
    Story,
)
from eng_contract.mcp import extract_raw_reply
from eng_contract.units import UnitError, convert
from eng_contract.verdicts import Subject, SubjectKind
from pydantic import BaseModel, ConfigDict, JsonValue

__all__ = [
    "EtabsStatus",
    "ParsedEtabsReply",
    "area_placements",
    "data_of",
    "detail_items",
    "etabs_status",
    "frame_placements",
    "grids",
    "joint_restraints",
    "load_set",
    "materials",
    "names_of",
    "page_items",
    "parse_etabs_reply",
    "sections",
    "stories",
]

_INFO = Severity.INFO


class EtabsStatus(BaseModel):
    """The harness status of §4.5: identity and revision from the server, never a harness store."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    model_id: str | None
    model_revision: int
    dirty: bool
    locked: bool
    analysis_current: bool
    units_verified: bool
    units: str
    object_counts: dict[str, int]
    program_version: str
    file_name: str


class ParsedEtabsReply(BaseModel):
    """A success reply body and whether its list is complete (paged lists say so in `summary`)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    body: dict[str, JsonValue]
    complete: bool


def parse_etabs_reply(result: Mapping[str, Any]) -> ParsedEtabsReply:
    """Parse an etabs-mcp tool result: one JSON success object, or raise.

    Raises:
        ContractError: `HOST_ERROR` with host code `UNEXPECTED_REPLY` for an error reply or any
            other non-success shape.
    """
    raw = extract_raw_reply(result)
    if raw.is_error:
        raise ContractError(
            ErrorCode.HOST_ERROR,
            f"the host reply is not a success: {' / '.join(raw.texts)[:1990]}",
            retryable=False,
            host_code="UNEXPECTED_REPLY",
        )
    body = raw.json_texts[0] if len(raw.json_texts) == 1 else None
    if len(raw.texts) != 1 or raw.other_blocks or not isinstance(body, dict):
        raise ContractError(
            ErrorCode.HOST_ERROR,
            "the host reply is not a success",
            retryable=False,
            host_code="UNEXPECTED_REPLY",
        )
    summary = body.get("summary")
    if summary is None:
        summary = {}
    if not isinstance(summary, dict):
        raise ContractError(
            ErrorCode.HOST_ERROR,
            "the host reply summary is not an object",
            retryable=False,
            host_code="UNEXPECTED_REPLY",
        )
    return ParsedEtabsReply(body=body, complete=summary.get("truncated") is not True)


def _bad_reply(field: str, received: object, message: str = "") -> NoReturn:
    raise ContractError(
        ErrorCode.HOST_ERROR,
        message or f"the host reply field {field} is not usable",
        retryable=False,
        host_code="UNEXPECTED_REPLY",
        field=field,
        received=received,
    )


def _mapped[**P, R](mapper: Callable[P, R]) -> Callable[P, R]:
    """`mapper` with a missing or unusable reply value raised as `UNEXPECTED_REPLY`, no bare error."""

    @wraps(mapper)
    def run(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return mapper(*args, **kwargs)
        except ContractError as error:
            if isinstance(error, UnitError):
                _bad_reply("rows", None, f"{mapper.__name__}: a host value is not a finite number")
            raise
        except KeyError as error:
            _bad_reply("rows", None, f"{mapper.__name__}: the host reply has no field {error.args[0]}")
        except AttributeError, TypeError, ValueError:  # a row that is no object; pydantic's error is a ValueError
            _bad_reply("rows", None, f"{mapper.__name__}: a value of the host reply cannot be mapped")

    return run


def _num(value: object, *, field: str) -> float:
    """A host quantity as a finite float: bools and non-numbers are not quantities, never coerced."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        _bad_reply(field, value)
    if not math.isfinite(value):
        _bad_reply(field, value)
    return float(value)


def _mm(value: object, *, field: str) -> float:
    return convert(_num(value, field=field), "mm", "mm")


def _deg(value: object, *, field: str) -> float:
    return convert(_num(value, field=field), "deg", "deg")


def _mpa(value: object, *, field: str) -> float:
    return convert(_num(value, field=field), "MPa", "MPa")


def _unit_weight(value: object, *, field: str) -> float:
    return convert(_num(value, field=field), "kN/m3", "kN/m3")


def _ratio(value: object, *, field: str) -> float:
    return convert(_num(value, field=field), "1", "1")


def _force(value: object, *, field: str) -> float:
    return convert(_num(value, field=field), "kN", "kN")


def _line_load(value: object, *, field: str) -> float:
    return convert(_num(value, field=field), "kN/m", "kN/m")


def _pressure(value: object, *, field: str) -> float:
    return convert(_num(value, field=field), "kPa", "kPa")


@_mapped
def data_of(body: Mapping[str, Any]) -> dict[str, Any]:
    """The `data` object of a success envelope; `UNEXPECTED_REPLY` for any other shape."""
    return dict(body["data"])


@_mapped
def page_items(body: Mapping[str, Any]) -> tuple[list[dict[str, Any]], bool]:
    """The `(items, truncated)` of a paged list reply; `UNEXPECTED_REPLY` for any other shape."""
    rows = [dict(row) for row in dict(body["data"])["items"]]
    return rows, bool(body["summary"].get("truncated"))


@_mapped
def detail_items(body: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The `items` of a detail reply; `UNEXPECTED_REPLY` for any other shape."""
    return [dict(row) for row in dict(body["data"])["items"]]


@_mapped
def names_of(rows: list[dict[str, Any]]) -> list[str]:
    """The `name` of every row; `UNEXPECTED_REPLY` when one is missing."""
    return [row["name"] for row in rows]


def _point(raw: object, *, field: str) -> dict[str, float]:
    """A host point as a plain dict; `Frame`/`Area` coerce it through `model_validate` (revit pattern)."""
    if not isinstance(raw, Mapping):
        _bad_reply(field, raw)
    return {
        "x_mm": _mm(raw["x_mm"], field=f"{field}.x_mm"),
        "y_mm": _mm(raw["y_mm"], field=f"{field}.y_mm"),
        "z_mm": _mm(raw["z_mm"], field=f"{field}.z_mm"),
    }


@_mapped
def etabs_status(data: Mapping[str, Any]) -> EtabsStatus:
    """The §4.5 status: identity and revision are the server's counter, never a harness store."""
    counts = {str(key): int(value) for key, value in data["object_counts"].items()}
    path = data["model_path"]
    return EtabsStatus(
        model_id=data["model_id"],
        model_revision=data["model_revision"],
        dirty=data["dirty"],
        locked=data["locked"],
        analysis_current=data["analysis_current"],
        units_verified=data["units_verified"],
        units=data["units"],
        object_counts=counts,
        program_version=data["version"],
        file_name=PureWindowsPath(path).name if isinstance(path, str) and path else "",
    )


@_mapped
def stories(items: list[dict[str, Any]]) -> Stories:
    """Stories from the bottom up; a story without a positive height cannot validate and is unexpected.

    The one exception is the datum row every real ETABS model carries: the lowest row, named
    `Base`, with height zero. It is not a story (the neutral kind requires a positive height);
    the base elevation is its elevation, and the row itself stays out.
    """
    if not items:
        return Stories(base_elevation_mm=0.0, stories=[])
    ordered = sorted(items, key=lambda row: _num(row["elevation_mm"], field="elevation_mm"))
    base = _mm(ordered[0]["elevation_mm"], field="elevation_mm") - _mm(ordered[0]["height_mm"], field="height_mm")
    if str(ordered[0]["name"]).casefold() == "base" and _num(ordered[0]["height_mm"], field="height_mm") == 0.0:
        ordered = ordered[1:]
    return Stories(
        base_elevation_mm=base,
        stories=[
            Story(
                name=row["name"],
                elevation_mm=_mm(row["elevation_mm"], field="elevation_mm"),
                height_mm=_mm(row["height_mm"], field="height_mm"),
                master_story=row["is_master"],
                similar_to=None if row.get("similar_to") in ("", "None", None) else row["similar_to"],
            )
            for row in ordered
        ],
    )


def _grid_lines(lines: object, axis: Axis) -> list[GridLine]:
    if not isinstance(lines, list):
        _bad_reply("lines", lines)
    return [
        GridLine(
            id=row["id"],
            axis=axis,
            coordinate_mm=_mm(row["ordinate_mm"], field="ordinate_mm"),
            visible=row["visible"],
        )
        for row in lines
    ]


@_mapped
def grids(items: list[dict[str, Any]]) -> tuple[GridSystem, list[ModelIssue]]:
    """Cartesian systems; any other grid type is skipped and listed as an `info` issue (AC12)."""
    systems: list[GridSystem1] = []
    issues: list[ModelIssue] = []
    for row in items:
        name = row["name"]
        if str(row["type"]).lower() != "cartesian":
            issues.append(
                ModelIssue(
                    severity=_INFO,
                    code="GRID_TYPE_SKIPPED",
                    subject=Subject(kind=SubjectKind.GRID_LINE, id=name),
                    message=f"grid system {name!r} is not Cartesian and has no neutral form; left out",
                )
            )
            continue
        systems.append(
            GridSystem1(
                name=name,
                origin_x_mm=_mm(row["origin_x_mm"], field="origin_x_mm"),
                origin_y_mm=_mm(row["origin_y_mm"], field="origin_y_mm"),
                rotation_deg=_deg(row["rotation_deg"], field="rotation_deg"),
                lines=_grid_lines(row["x_lines"], Axis.X) + _grid_lines(row["y_lines"], Axis.Y),
            )
        )
    return GridSystem(systems=systems), issues


_FRAME_KIND = ("column", "beam", "brace")  # design orientations with a neutral kind; anything else is other


@_mapped
def frame_placements(rows: list[dict[str, Any]], details: list[dict[str, Any]]) -> FramePlacements:
    """Frames joined with their details: kind from the design orientation, end joints and rotation (AC11)."""
    by_name = {row["name"]: row for row in details}
    placements = []
    for row in rows:
        name = row["name"]
        detail = by_name.get(name)
        if detail is None:
            _bad_reply("rows", name, f"frame {name!r} is missing from the frame details")
        orientation = str(detail["design_orientation"]).lower()
        placements.append(
            Frame.model_validate(
                {
                    "id": name,
                    "kind": orientation if orientation in _FRAME_KIND else FrameKind.OTHER,
                    "section": row["section"],
                    "i_joint": detail["point1"]["name"],
                    "j_joint": detail["point2"]["name"],
                    "i": _point(detail["point1"], field="point1"),
                    "j": _point(detail["point2"], field="point2"),
                    "story": row.get("story") or None,
                    "rotation_deg": _num(detail["angle_deg"], field="angle_deg"),
                }
            )
        )
    return FramePlacements(frames=placements)


def _frame_shape(host_type: object, dims: object, *, field: str) -> Rectangular | Circular | OtherShape:
    """A rectangular, circular or other frame shape; anything unmappable is unexpected, never guessed."""
    lowered = str(host_type).lower()
    if not isinstance(dims, Mapping):
        _bad_reply(field, dims)
    if lowered == "rectangular":
        return Rectangular(
            type="rectangular",
            b_mm=_mm(dims["b"], field=f"{field}.b"),
            h_mm=_mm(dims["d"], field=f"{field}.d"),
        )
    if lowered == "circular":
        return Circular(type="circular", D_mm=_mm(dims["D"], field=f"{field}.D"))
    if not isinstance(host_type, str):
        _bad_reply(field, host_type, f"{field}: the host section type is not a string")
    return OtherShape(type="other", host_shape=host_type)


@_mapped
def sections(
    frame_rows: list[dict[str, Any]],
    area_rows: list[dict[str, Any]],
    frame_details: list[dict[str, Any]],
) -> Sections:
    """Every listed section: frame shapes with `dims_mm`, area `thickness_mm` and material (AC11).

    Each frame detail's section block must agree with its list row; a section the list does not name,
    or a detail that disagrees with it, is `UNEXPECTED_REPLY` (spec 0002 §4.6.4 amendment B-648).
    """
    listed = {row["name"]: row for row in frame_rows}
    for detail in frame_details:
        section = detail["section"]
        row = listed.get(section["name"])
        if row is None or (row.get("type"), row.get("material"), row.get("dims_mm")) != (
            section.get("type"),
            section.get("material"),
            section.get("dims_mm"),
        ):
            _bad_reply("rows", section.get("name"), f"section {section.get('name')!r} disagrees with its list row")
    return Sections(
        frame_sections=[
            FrameSection(
                name=row["name"],
                material=row["material"],
                shape=_frame_shape(row["type"], row["dims_mm"], field=f"frame_sections.{row['name']}"),
            )
            for row in frame_rows
        ],
        area_sections=[
            AreaSection(
                name=row["name"],
                material=row["material"],
                kind=AreaSectionKind(str(row["type"]).lower()),
                thickness_mm=_mm(row["thickness_mm"], field="thickness_mm"),
            )
            for row in area_rows
        ],
    )


@_mapped
def materials(items: list[dict[str, Any]]) -> tuple[Materials, list[ModelIssue]]:
    """Materials typed per material kind (AC11); an R-1-omitted type-expected value leaves the row out (AC12)."""
    kept: list[Material] = []
    issues: list[ModelIssue] = []
    for row in items:
        name = row["name"]
        try:
            kind = MaterialType(str(row["type"]).lower())
        except ValueError:
            kind = MaterialType.OTHER
        expected = _EXPECTED_MATERIAL_FIELDS.get(kind, ())
        if any(key not in row or row[key] is None for key in expected):
            issues.append(
                ModelIssue(
                    severity=_INFO,
                    code="MATERIAL_VALUE_OMITTED",
                    subject=Subject(kind=SubjectKind.MATERIAL, id=name),
                    message=f"material {name!r} omits a value the host never returned; left out",
                )
            )
            continue
        entry: dict[str, Any] = {"name": name, "type": kind}
        for boundary, canonical, convert_one in _MATERIAL_FIELDS:
            value = row.get(boundary)
            if value is None:
                continue
            entry[canonical] = convert_one(value, field=boundary)
        kept.append(Material.model_validate(entry))
    return Materials(materials=kept), issues


_EXPECTED_MATERIAL_FIELDS = {
    MaterialType.CONCRETE: ("e_MPa", "poisson", "unit_weight_kN_m3", "fc_MPa"),
    MaterialType.STEEL: ("e_MPa", "poisson", "unit_weight_kN_m3", "fy_MPa", "fu_MPa"),
    MaterialType.REBAR: ("e_MPa", "poisson", "unit_weight_kN_m3", "fy_MPa", "fu_MPa"),
}

_MATERIAL_FIELDS = (
    ("e_MPa", "E_MPa", _mpa),
    ("poisson", "nu_ratio", _ratio),
    ("unit_weight_kN_m3", "gamma_kN_m3", _unit_weight),
    ("fy_MPa", "fy_MPa", _mpa),
    ("fu_MPa", "fu_MPa", _mpa),
    ("fc_MPa", "fc_MPa", _mpa),
)


@_mapped
def area_placements(
    rows: list[dict[str, Any]], details: list[dict[str, Any]], area_sections: list[AreaSection]
) -> AreaPlacements:
    """Areas joined with their details; the kind follows the area section (slab, wall, deck, other)."""
    kinds = {section.name: section.kind for section in area_sections}
    by_name = {row["name"]: row for row in details}
    placements = []
    for row in rows:
        name = row["name"]
        detail = by_name.get(name)
        if detail is None:
            _bad_reply("rows", name, f"area {name!r} is missing from the area details")
        points = [_point(point, field="points") for point in detail["points"]]
        placements.append(
            Area.model_validate(
                {
                    "id": name,
                    "kind": kinds[row["section"]].value,
                    "section": row["section"],
                    "points": points,
                    "joints": [point["name"] for point in detail["points"]],
                    "story": row.get("story") or None,
                }
            )
        )
    return AreaPlacements(areas=placements)


def _normalize(text: object) -> str:
    return str(text).lower().replace(" ", "_")


_PATTERN = {
    "dead": PatternType.DEAD,
    "superdead": PatternType.SUPERIMPOSED_DEAD,
    "superimposed_dead": PatternType.SUPERIMPOSED_DEAD,
    "live": PatternType.LIVE,
    "roof_live": PatternType.ROOF_LIVE,
    "snow": PatternType.SNOW,
    "wind": PatternType.WIND,
    "quake": PatternType.SEISMIC,
    "seismic": PatternType.SEISMIC,
}

_COMBO = {
    "linear_add": CombinationType.LINEAR_ADD,
    "envelope": CombinationType.ENVELOPE,
    "absolute_add": CombinationType.ABSOLUTE_ADD,
    "srss": CombinationType.SRSS,
}

_COMBO_ITEM = {"case": "load_case", "combo": "load_combination"}  # the documented component kinds

_DIRECTION = {
    "gravity": LoadDirection.GRAVITY,
    "global_x": LoadDirection.GLOBAL_X,
    "global_y": LoadDirection.GLOBAL_Y,
    "global_z": LoadDirection.GLOBAL_Z,
    "local_1": LoadDirection.LOCAL_1,
    "local_2": LoadDirection.LOCAL_2,
    "local_3": LoadDirection.LOCAL_3,
}


def _assigned_loads(rows: list[dict[str, Any]], issues: list[ModelIssue]) -> tuple[list[FrameLoad], list[AreaLoad]]:
    """Frame and area assigned loads; point loads have no neutral field and stay out (spec §4.5)."""
    frames: list[FrameLoad] = []
    areas: list[AreaLoad] = []
    for row in rows:
        kind = row["object_type"]
        if kind == "point":
            continue
        values = [_num(value, field="values") for value in row["values"]]
        if kind == "frame" and (len(values) != 2 or values[0] != values[1]):
            issues.append(
                ModelIssue(
                    severity=_INFO,
                    code="FRAME_LOAD_NOT_UNIFORM",
                    subject=Subject(kind=SubjectKind.FRAME, id=row["object_name"]),
                    message=f"frame load on {row['object_name']!r} is not uniform; left out",
                )
            )
            continue
        if kind == "area" and len(values) != 1:
            issues.append(
                ModelIssue(
                    severity=_INFO,
                    code="AREA_LOAD_NOT_UNIFORM",
                    subject=Subject(kind=SubjectKind.AREA, id=row["object_name"]),
                    message=f"area load on {row['object_name']!r} is not uniform; left out",
                )
            )
            continue
        direction = _DIRECTION[_normalize(row["direction"])]
        if kind == "frame":
            frames.append(
                FrameLoad(
                    frame=row["object_name"],
                    pattern=row["load_pattern"],
                    direction=direction,
                    w_kN_m=_line_load(values[0], field="values"),
                )
            )
        elif kind == "area":
            areas.append(
                AreaLoad(
                    area=row["object_name"],
                    pattern=row["load_pattern"],
                    direction=direction,
                    q_kPa=_pressure(values[0], field="values"),
                )
            )
        else:
            _bad_reply("rows", kind, f"assigned loads on {kind!r} have no neutral form")
    return frames, areas


@_mapped
def load_set(
    patterns: list[dict[str, Any]],
    combos: list[dict[str, Any]],
    assigned: Mapping[str, list[dict[str, Any]]],
) -> tuple[LoadSet, list[ModelIssue]]:
    """The load set: full pattern-type enum, combinations, and the uniform frame and area loads (AC11)."""
    issues: list[ModelIssue] = []
    frames: list[FrameLoad] = []
    areas: list[AreaLoad] = []
    for rows in assigned.values():
        more_frames, more_areas = _assigned_loads(rows, issues)
        frames.extend(more_frames)
        areas.extend(more_areas)
    return (
        LoadSet.model_validate(
            {
                "patterns": [
                    LoadPattern(
                        name=row["name"],
                        type=_PATTERN.get(_normalize(row["type"]), PatternType.OTHER),
                        self_weight_ratio=_ratio(row["self_weight"], field="self_weight"),
                    )
                    for row in patterns
                ],
                "combinations": [
                    Combination.model_validate(
                        {
                            "name": row["name"],
                            "type": _COMBO[_normalize(row["type"])],
                            "items": [
                                {
                                    "case": {
                                        "case": part["name"],
                                        "case_type": _COMBO_ITEM[part["kind"]],
                                    },
                                    "scale_ratio": _num(part["factor"], field="factor"),
                                }
                                for part in row["items"]
                            ],
                        }
                    )
                    for row in combos
                ],
                "frame_loads": frames,
                "area_loads": areas,
            }
        ),
        issues,
    )


@_mapped
def joint_restraints(rows: list[dict[str, Any]]) -> JointRestraints:
    """Every listed joint with its six restraints; a short restraint row is unexpected."""
    joints = []
    for row in rows:
        restraint = row["restraint"]
        if not isinstance(restraint, list) or len(restraint) != 6:
            _bad_reply("restraint", restraint)
        joints.append(
            JointRestraint(
                joint=row["name"],
                ux=restraint[0],
                uy=restraint[1],
                uz=restraint[2],
                rx=restraint[3],
                ry=restraint[4],
                rz=restraint[5],
            )
        )
    return JointRestraints(joints=joints)
