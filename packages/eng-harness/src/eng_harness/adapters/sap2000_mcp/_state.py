"""SAP2000 model-state reader with declared absences, fingerprint and check model (plan 0018 T4).

Reads the lists of spec 0018 section 4.3 through the single role, paging every list to the
end at the server maximum (`limit` 5000: the server has no truncation flag, so a short page
ends the read), and maps them to the neutral kinds of AC9. Differences from the spec
assumptions, each left out with an `info` issue: the server lists no stories, grid lines are
definable but not listable, materials list no moduli or strengths, frame sections list no
dimensions (recorded as `other` with the host type name), and area sections carry no neutral
slab/wall/deck kind (Shell covers slabs and walls, so every area section stays out and every
area placement is `other`). Units: every quantity converts to the canonical unit by
`eng_contract.units`, never by hand: suffixed fields (`_mm`, `_kPa`, ...) name their unit
and load values use the server-documented boundary unit. The
fingerprint covers every host section as read plus the per-section counts. Errors:
`ContractError` `HOST_ERROR` (`UNEXPECTED_REPLY`) for a reply without its rows, and the
session-path error mapping of `_errors` for failure replies (a `LIMIT_EXCEEDED` keeps the
received count). `sap_check_model` diagnostics become `harness.model_check/1`: a finding
list, never a verdict.
"""

import math
from collections.abc import Awaitable, Callable, Mapping
from functools import wraps
from pathlib import PureWindowsPath
from typing import Any, NoReturn

from eng_contract.canonical import canonical_json, payload_sha256
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import IdSource
from eng_contract.issues import ModelIssue, Severity
from eng_contract.kinds.model import (
    Area,
    AreaKind,
    AreaLoad,
    AreaPlacements,
    Combination,
    CombinationType,
    Frame,
    FrameKind,
    FrameLoad,
    FramePlacements,
    FrameSection,
    LoadDirection,
    LoadPattern,
    LoadSet,
    Materials,
    OtherShape,
    PatternType,
    Sections,
)
from eng_contract.mcp import extract_raw_reply
from eng_contract.units import UnitError, convert
from eng_contract.verdicts import Subject, SubjectKind
from pydantic import BaseModel, ConfigDict

from eng_harness._kinds import ModelPoint, ModelPoints
from eng_harness.adapters._errors import ErrorReply
from eng_harness.adapters.sap2000_mcp._errors import SapErrorMapper, parse_sap_error_reply
from eng_harness.servers import CallEffect

__all__ = ["ModelCheck", "SapMcpStateReader", "SapStatus", "StateRead", "fingerprint"]

_PAGE_LIMIT = 5000  # the server maximum (service/read.py MAX_LIMIT): page to the end with short pages

_INFO = Severity.INFO

HostCall = Callable[[str, dict[str, Any], CallEffect], Awaitable[Mapping[str, Any]]]
"""One tool call returning the raw MCP result in JSON mode (`model_dump(by_alias=True, mode="json")`)."""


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

    The sections are the host rows as read; the file's save time is not part of it (spec 4.5).
    """
    return payload_sha256({"sections": _ordered(sections), "object_counts": dict(object_counts)})


class SapStatus(BaseModel):
    """The harness status of section 4.4: identity and revision from the server, never a harness store."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    model_id: str | None
    model_revision: int
    dirty: bool
    locked: bool
    analysis_current: bool
    units_verified: bool
    units: str
    file_name: str


class ModelCheck(BaseModel):
    """`harness.model_check/1`: the `sap_check_model` diagnostics as a finding list, never a verdict."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    model_id: str | None
    issues: list[ModelIssue]


class StateRead(BaseModel):
    """One model-state read: the seven neutral payloads by kind, the host status and the fingerprint."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    payloads: dict[str, BaseModel]
    status: SapStatus
    fingerprint: str
    issues: tuple[ModelIssue, ...]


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


def _line_load(value: object, *, field: str) -> float:
    return convert(_num(value, field=field), "kN/m", "kN/m")


def _pressure(value: object, *, field: str) -> float:
    return convert(_num(value, field=field), "kPa", "kPa")


def _ratio(value: object, *, field: str) -> float:
    return convert(_num(value, field=field), "1", "1")


def _normalize(text: object) -> str:
    """A host type name without case, spaces or underscores (the server mixes `LinearAdd` and `linear_add`)."""
    return str(text).lower().replace(" ", "").replace("_", "")


_PATTERN = {
    "dead": PatternType.DEAD,
    "superdead": PatternType.SUPERIMPOSED_DEAD,
    "live": PatternType.LIVE,
    "rooflive": PatternType.ROOF_LIVE,
    "snow": PatternType.SNOW,
    "wind": PatternType.WIND,
    "quake": PatternType.SEISMIC,
    "other": PatternType.OTHER,
}
"""Pattern names with a neutral form; anything else (Move, Temperature, ReduceLive, ...) is other."""

_COMBO = {
    "linearadd": CombinationType.LINEAR_ADD,
    "envelope": CombinationType.ENVELOPE,
    "absadd": CombinationType.ABSOLUTE_ADD,
    "srss": CombinationType.SRSS,
    "rangeadd": CombinationType.RANGE,
}
"""Combination names of the server vocabulary (host/fake.py `_COMBO_TYPE_NAMES`)."""

_COMBO_ITEM = {"case": "load_case", "combo": "load_combination"}  # `CaseType` is not a public export; validated on load

_FRAME_DIRECTION = {
    1: LoadDirection.LOCAL_1,
    2: LoadDirection.LOCAL_2,
    3: LoadDirection.LOCAL_3,
    4: LoadDirection.GLOBAL_X,
    5: LoadDirection.GLOBAL_Y,
    6: LoadDirection.GLOBAL_Z,
    10: LoadDirection.GRAVITY,
}
"""SAP2000 API direction codes; 11 (`projected_gravity`, areas only) acts in the gravity direction."""

_AREA_DIRECTION = {**_FRAME_DIRECTION, 11: LoadDirection.GRAVITY}

_SKIPPED_LOADS = frozenset(
    {
        ("joint", "force"),  # joint loads have no neutral field (spec 4.5)
        ("frame", "point"),  # point loads have no neutral field
        ("joint", "temperature"),
        ("frame", "temperature"),
        ("area", "temperature"),
    }
)
"""Load kinds the server returns that no neutral kind can carry; left out silently."""


@_mapped
def _item_rows(data: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The `items` of a paged list reply; `UNEXPECTED_REPLY` for any other shape."""
    return [dict(row) for row in data["items"]]


@_mapped
def _names(rows: list[dict[str, Any]]) -> list[str]:
    """The `name` of every row; `UNEXPECTED_REPLY` when one is missing."""
    return [row["name"] for row in rows]


def _point(raw: object, *, field: str) -> dict[str, float]:
    """A host joint as a plain dict; the placements coerce it through `model_validate`."""
    if not isinstance(raw, Mapping):
        _bad_reply(field, raw)
    return {
        "x_mm": _mm(raw["x_mm"], field=f"{field}.x_mm"),
        "y_mm": _mm(raw["y_mm"], field=f"{field}.y_mm"),
        "z_mm": _mm(raw["z_mm"], field=f"{field}.z_mm"),
    }


@_mapped
def _sap_status(data: Mapping[str, Any]) -> SapStatus:
    """The section 4.4 status: identity and revision are the server's counter, never a harness store."""
    revision = data["model_revision"]
    if isinstance(revision, bool) or not isinstance(revision, int):
        _bad_reply("model_revision", revision)
    path = data["model_path"]
    return SapStatus(
        model_id=data["model_id"],
        model_revision=revision,
        dirty=data["dirty"],
        locked=data["locked"],
        analysis_current=data["analysis_current"],
        units_verified=data["units_verified"],
        units=data["current_units"],
        file_name=PureWindowsPath(path).name if isinstance(path, str) and path else "",
    )


@_mapped
def _points(rows: list[dict[str, Any]]) -> ModelPoints:
    """`harness.model_points/1` from the joint list (restraints have no neutral kind in AC9)."""
    return ModelPoints(
        points=[
            ModelPoint(
                name=row["name"],
                x_mm=_mm(row["x_mm"], field="x_mm"),
                y_mm=_mm(row["y_mm"], field="y_mm"),
                z_mm=_mm(row["z_mm"], field="z_mm"),
            )
            for row in rows
        ]
    )


@_mapped
def _frame_placements(rows: list[dict[str, Any]], details: list[dict[str, Any]]) -> FramePlacements:
    """Frames joined with their details: kind `other` and no story until SP-5 closes (AC9)."""
    by_name = {row["name"]: row for row in details}
    placements = []
    for row in rows:
        name = row["name"]
        detail = by_name.get(name)
        if detail is None:
            _bad_reply("rows", name, f"frame {name!r} is missing from the frame details")
        placements.append(
            Frame.model_validate(
                {
                    "id": name,
                    "kind": FrameKind.OTHER,
                    "section": row["section"],
                    "i_joint": detail["point1"]["name"],
                    "j_joint": detail["point2"]["name"],
                    "i": _point(detail["point1"], field="point1"),
                    "j": _point(detail["point2"], field="point2"),
                    "story": None,
                    "rotation_deg": _num(detail["local_axes_angle_deg"], field="local_axes_angle_deg"),
                }
            )
        )
    return FramePlacements(frames=placements)


@_mapped
def _area_placements(rows: list[dict[str, Any]], details: list[dict[str, Any]]) -> AreaPlacements:
    """Areas joined with their details: kind `other` (no section carries a neutral kind, see below)."""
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
                    "kind": AreaKind.OTHER,
                    "section": row["section"],
                    "points": points,
                    "joints": [point["name"] for point in detail["points"]],
                    "story": None,
                }
            )
        )
    return AreaPlacements(areas=placements)


@_mapped
def _frame_sections(rows: list[dict[str, Any]]) -> tuple[list[FrameSection], tuple[ModelIssue, ...]]:
    """Frame sections as `other` with the host type name: the server lists no dimensions.

    Returns the sections and one `info` issue per listed section naming the left-out dimensions.
    """
    kept = []
    issues = []
    for row in rows:
        name = row["name"]
        host_shape = row["property_type_name"]
        kept.append(
            FrameSection(
                name=name,
                material=row["material"],
                shape=OtherShape(type="other", host_shape=host_shape),
            )
        )
        issues.append(
            ModelIssue(
                severity=_INFO,
                code="SECTION_TYPE_NOT_MAPPED",
                subject=Subject(kind=SubjectKind.SECTION, id=name),
                message=f"frame section {name!r} lists no dimensions (type {host_shape!r}); recorded as other",
            )
        )
    return kept, tuple(issues)


@_mapped
def _area_sections(rows: list[dict[str, Any]]) -> tuple[list[FrameSection], tuple[ModelIssue, ...]]:
    """Area sections: every `Shell`, `Plane` and `ASolid` type stays out (no neutral slab/wall/deck kind).

    The thickness the server returns has no neutral home without the kind, so the sections are
    left out with an `info` issue each; the placements still name their section.
    """
    issues = []
    for row in rows:
        name = row["name"]
        host_type = row["section_type_name"]
        issues.append(
            ModelIssue(
                severity=_INFO,
                code="SECTION_TYPE_NOT_MAPPED",
                subject=Subject(kind=SubjectKind.SECTION, id=name),
                message=f"area section {name!r} is type {host_type!r} with no neutral slab/wall/deck kind; left out",
            )
        )
    return [], tuple(issues)


@_mapped
def _materials(rows: list[dict[str, Any]]) -> tuple[Materials, tuple[ModelIssue, ...]]:
    """Materials: the server lists names and types only, so every row stays out with an `info` issue."""
    issues = []
    for row in rows:
        name = row["name"]
        issues.append(
            ModelIssue(
                severity=_INFO,
                code="MATERIAL_VALUE_OMITTED",
                subject=Subject(kind=SubjectKind.MATERIAL, id=name),
                message=f"material {name!r} lists no moduli or strengths; the server returns names and types only; "
                "left out",
            )
        )
    return Materials(materials=[]), tuple(issues)


def _assigned_loads(rows: list[dict[str, Any]], issues: list[ModelIssue]) -> tuple[list[FrameLoad], list[AreaLoad]]:
    """Uniform full-length frame loads and uniform area loads; anything else stays out (see `_SKIPPED_LOADS`)."""
    frames: list[FrameLoad] = []
    areas: list[AreaLoad] = []
    for row in rows:
        kind = row["object_type"]
        load_kind = row["load_kind"]
        if (kind, load_kind) == ("frame", "distributed"):
            values = row["values"]
            if (
                values["val1"] == values["val2"]
                and values["rd1"] == 0
                and values["rd2"] == 1
                and values["dist1"] == 0
                and values["dist2"] == 0
            ):
                frames.append(
                    FrameLoad(
                        frame=row["object_name"],
                        pattern=row["load_pattern"],
                        direction=_FRAME_DIRECTION[values["dir"]],
                        w_kN_m=_line_load(values["val1"], field="val1"),
                    )
                )
            else:
                issues.append(
                    ModelIssue(
                        severity=_INFO,
                        code="FRAME_LOAD_NOT_UNIFORM",
                        subject=Subject(kind=SubjectKind.FRAME, id=row["object_name"]),
                        message=f"frame load on {row['object_name']!r} is not uniform full-length; left out",
                    )
                )
            continue
        if (kind, load_kind) == ("area", "uniform"):
            values = row["values"]
            areas.append(
                AreaLoad(
                    area=row["object_name"],
                    pattern=row["load_pattern"],
                    direction=_AREA_DIRECTION[values["dir"]],
                    q_kPa=_pressure(values["value"], field="value"),
                )
            )
            continue
        if (kind, load_kind) in _SKIPPED_LOADS:
            continue
        _bad_reply("rows", load_kind, f"assigned loads of kind {load_kind!r} on {kind!r} have no neutral form")
    return frames, areas


@_mapped
def _load_set(
    patterns: list[dict[str, Any]],
    combos: list[dict[str, Any]],
    assigned: Mapping[str, list[dict[str, Any]]],
) -> tuple[LoadSet, list[ModelIssue]]:
    """The load set: full pattern-type enum, typed combinations, and the uniform frame and area loads."""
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
                        type=_PATTERN.get(_normalize(row["pattern_type_name"]), PatternType.OTHER),
                        self_weight_ratio=_ratio(row["self_weight_multiplier"], field="self_weight_multiplier"),
                    )
                    for row in patterns
                ],
                "combinations": [
                    Combination.model_validate(
                        {
                            "name": row["name"],
                            "type": _COMBO[_normalize(row["combo_type_name"])],
                            "items": [
                                {
                                    "case": {
                                        "case": part["name"],
                                        "case_type": _COMBO_ITEM[part["kind"]],
                                    },
                                    "scale_ratio": _num(part["scale_factor"], field="scale_factor"),
                                }
                                for part in row["components"]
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
def _model_check(data: Mapping[str, Any]) -> ModelCheck:
    """`harness.model_check/1`: severities, codes, subjects and messages as the server reports them."""
    return ModelCheck(
        model_id=data["model_id"],
        issues=[
            ModelIssue(
                severity=Severity(row["severity"]),
                code=row["code"],
                subject=Subject(kind=SubjectKind(row["subject"]["kind"]), id=row["subject"]["id"]),
                message=row["message"],
            )
            for row in data["issues"]
        ],
    )


_DETAIL_FIELDS = ("incident_id", "host_code", "host_method", "precondition", "hint", "field", "op_id")
"""ErrorDetail fields carried onto the raised `ContractError`, as in `_session_ops`."""


class SapMcpStateReader:
    """Reads the model-state set through `call` on the single role of the sap2000-mcp server."""

    def __init__(self, *, call: HostCall, ids: IdSource) -> None:
        self._call = call
        self._ids = ids

    async def read(self) -> StateRead:
        """Read the bound instance: status, every list to the end, details, then the neutral mapping."""
        status = _sap_status(await self._data("sap_get_model_status", {}))
        joints = await self._paged("sap_list_joints", {})
        frames = await self._paged("sap_list_frames", {})
        frame_details = [await self._detail("sap_get_frame_details", name) for name in _names(frames)]
        areas = await self._paged("sap_list_areas", {})
        area_details = [await self._detail("sap_get_area_details", name) for name in _names(areas)]
        materials = await self._paged("sap_list_materials", {})
        frame_section_rows = await self._paged("sap_list_frame_sections", {})
        area_section_rows = await self._paged("sap_list_area_sections", {})
        patterns = await self._paged("sap_list_load_patterns", {})
        cases = await self._paged("sap_list_load_cases", {})
        combos = await self._paged("sap_list_load_combinations", {})
        groups = await self._paged("sap_list_groups", {})
        constraints = await self._paged("sap_list_constraints", {})
        coordinate_systems = await self._paged("sap_list_coordinate_systems", {})
        section_cuts = await self._paged("sap_list_section_cuts", {})
        assigned = {
            kind: await self._paged("sap_get_assigned_loads", {"object_type": kind})
            for kind in ("joint", "frame", "area")
        }
        check = _model_check(await self._data("sap_check_model", {}))

        issues: list[ModelIssue] = [
            ModelIssue(
                severity=_INFO,
                code="LEVELS_NOT_AVAILABLE",
                subject=Subject(kind=SubjectKind.MODEL, id="model"),
                message="levels are not available on SAP2000: the server lists no stories; stories stay absent",
            ),
            ModelIssue(
                severity=_INFO,
                code="GRID_NOT_AVAILABLE",
                subject=Subject(kind=SubjectKind.MODEL, id="model"),
                message="grid lines are definable but not listable (SP-7); grids stay absent",
            ),
        ]
        found_sections, section_issues = _frame_sections(frame_section_rows)
        _, area_section_issues = _area_sections(area_section_rows)
        found_materials, material_issues = _materials(materials)
        found_loads, load_issues = _load_set(patterns, combos, assigned)
        issues.extend(section_issues)
        issues.extend(area_section_issues)
        issues.extend(material_issues)
        issues.extend(load_issues)
        payloads: dict[str, BaseModel] = {
            "model.frame_placements/1": _frame_placements(frames, frame_details),
            "model.area_placements/1": _area_placements(areas, area_details),
            "harness.model_points/1": _points(joints),
            "model.sections/1": Sections(frame_sections=found_sections, area_sections=[]),
            "model.materials/1": found_materials,
            "model.load_set/1": found_loads,
            "harness.model_check/1": check,
        }
        host = {
            "joints": joints,
            "frames": frames,
            "frame_details": frame_details,
            "areas": areas,
            "area_details": area_details,
            "materials": materials,
            "frame_sections": frame_section_rows,
            "area_sections": area_section_rows,
            "patterns": patterns,
            "cases": cases,
            "combos": combos,
            "assigned_joint": assigned["joint"],
            "assigned_frame": assigned["frame"],
            "assigned_area": assigned["area"],
            "groups": groups,
            "constraints": constraints,
            "coordinate_systems": coordinate_systems,
            "section_cuts": section_cuts,
        }
        counts = {key: len(value) for key, value in host.items()}
        return StateRead(payloads=payloads, status=status, fingerprint=fingerprint(host, counts), issues=tuple(issues))

    async def _data(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """The `data` section of a success reply; errors raise through the session-path mapping."""
        raw = await self._call(tool, arguments, CallEffect.READ)
        reply: ErrorReply | None = parse_sap_error_reply(raw)
        if reply is not None:
            detail = SapErrorMapper(self._ids).map(reply, effect=CallEffect.READ, tool=tool, op_id="")
            extra = {name: getattr(detail, name) for name in _DETAIL_FIELDS if getattr(detail, name) is not None}
            raise ContractError(detail.code, detail.message, retryable=detail.retryable, **extra)
        body = extract_raw_reply(raw)
        data = body.json_texts[0] if len(body.json_texts) == 1 else None
        if len(body.texts) != 1 or body.other_blocks or not isinstance(data, dict):
            _bad_reply(tool, None, f"{tool}: the host reply is not a success")
        if data.get("ok") is not True:
            _bad_reply(tool, data.get("ok"), f"{tool}: the host reply is not a success")
        sections = data.get("data")
        summary = data.get("summary")
        if not isinstance(sections, dict) or not isinstance(summary, dict):
            _bad_reply(tool, None, f"{tool}: the host reply has no data section")
        return sections

    async def _paged(self, tool: str, arguments: dict[str, Any]) -> list[dict[str, Any]]:
        """Every page to a short one; a `LIMIT_EXCEEDED` keeps the count received so far."""
        rows: list[dict[str, Any]] = []
        offset = 0
        while True:
            try:
                items = _item_rows(await self._data(tool, {**arguments, "offset": offset, "limit": _PAGE_LIMIT}))
            except ContractError as error:
                if error.detail.code is not ErrorCode.LIMIT_EXCEEDED:
                    raise
                raise ContractError(
                    ErrorCode.LIMIT_EXCEEDED,
                    f"{tool} exceeded its page limit after {len(rows)} received rows",
                    received=len(rows),
                ) from error
            rows.extend(items)
            if len(items) < _PAGE_LIMIT:
                return rows
            offset += len(items)

    async def _detail(self, tool: str, name: str) -> dict[str, Any]:
        """The `data` of one detail reply for the listed `name`."""
        return await self._data(tool, {"name": name})
