"""Revit-MCP model-state reader, fingerprint and neutral kinds (plan 0019 T6; spec 0019 §4.5, §4.9).

Covers AC8, AC9, AC11 and AC12.

Reads, in the order of §4.9: server info; model status; levels; grids; structural columns and framing;
element details in chunks (`revit_get_elements`); role parameters for instances (`revit_get_element_parameters`,
one call per element) and types (`revit_get_type_parameters`); family types; section types; worksets once;
model warnings. Paged lists page `offset`/`limit` to completion. The revision is the server's
`model_revision`; a revision jump with no adapter write since the last read is reported as
`MODEL_CHANGED_OUTSIDE`. The fingerprint is the SHA-256 of the canonical JSON of the read set (levels,
grids, each element's unique id, type, level, location and mapped parameters, each type's id, name and
mapped parameters, section types, worksets), sorted by `unique_id`/`element_id`; the file save time is
excluded. Neutral `model.frame_placements/1` and `model.sections/1` rows are emitted only for complete
elements: a column without a readable rotation is left out with a `ROTATION_UNAVAILABLE` info issue and a
section whose roles are not all mapped with a `SECTION_ROLES_UNMAPPED` info issue; framing `kind` stays
`other` until the live check confirms the `usage` mapping (Q7).

Server-vs-spec shapes observed at the pinned commit (fake-mode replies): grids carry no curve data and no
`length_mm`, so a grid without a length stays out of `harness.revit_grids/1` with a
`GRID_GEOMETRY_UNAVAILABLE` info issue (a zero length would be invented) while staying in the fingerprint
read set; columns carry no type or level ids,
so those come from the details and the levels list; a column top point is read only when `top_level` is
set. Failure replies map through `RevitMcpErrorMapper` (plan 0019 T4, spec 0019 section 4.7). Units:
suffixed wire fields are already SI (`_mm`, `_deg`); parameter
values convert through `eng_contract.units` from their reported unit. No engineering number is invented:
dimensions come from replies and tolerances stay in the design basis (T9).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import PureWindowsPath
from typing import Any, Literal, NoReturn, cast

from eng_contract.errors import ContractError, ContractWarning, ErrorCode, ErrorDetail
from eng_contract.ids import IdSource, SystemClock, SystemIdSource
from eng_contract.issues import ModelIssue, Severity
from eng_contract.kinds.model import (
    Circular,
    Frame,
    FrameKind,
    FramePlacements,
    FrameSection,
    Rectangular,
    Sections,
)
from eng_contract.quantity import Quantity
from eng_contract.units import UnitError, convert
from eng_contract.verdicts import Subject, SubjectKind
from pydantic import BaseModel

from eng_harness.adapters._errors import ErrorReply
from eng_harness.adapters.revit._errors_mcp import RevitMcpErrorMapper
from eng_harness.adapters.revit._parameters import ROLE_NAMES, RoleMap
from eng_harness.adapters.revit._parameters_mcp import match_role_parameter, role_subject, unmapped_role_issue
from eng_harness.adapters.revit._replies_mcp import parse_revit_mcp_reply
from eng_harness.adapters.revit._state import fingerprint as _fingerprint_of
from eng_harness.kinds.revit import (
    ElementRow,
    GridRow,
    LevelRow,
    Point3,
    RevitGrids,
    RevitLevels,
    RevitStatus,
    RevitStructure,
    TypeRow,
)
from eng_harness.servers import CallEffect

__all__ = [
    "McpStateReader",
    "StateRead",
    "check_active_document",
    "fingerprint",
]

HostCall = Callable[[str, dict[str, Any], CallEffect], Awaitable[Mapping[str, Any]]]
"""One tool call returning the raw MCP result mapping (`model_dump(by_alias=True)`)."""

_PAGE_CEILING = 5000  # the server list ceiling (service/paging.py PAGE_MAX_LIMIT)
_DETAIL_CHUNK = 100
_SECTION_ROLES = ("section_b", "section_h", "section_D")
_LENGTH_ROLES = ("section_b", "section_h", "section_D")


def fingerprint(read_set: Mapping[str, Any]) -> str:
    """SHA-256 of the canonical JSON of the read set (spec 0019 §4.9 / AC9).

    Lists of objects are ordered by their canonical text (effectively `unique_id`/`element_id`);
    `save_time` and `element_count` keys are dropped, so the file save time never enters.
    """
    return _fingerprint_of(read_set)


def _bad_reply(message: str, *, field: str) -> NoReturn:
    raise ContractError(ErrorCode.HOST_ERROR, message, retryable=False, host_code="UNEXPECTED_REPLY", field=field)


def _contract_error(detail: ErrorDetail) -> ContractError:
    """The `ContractError` for a mapped detail, carrying every optional field it sets."""
    extra: dict[str, Any] = {}
    for name in (
        "incident_id",
        "host_code",
        "host_method",
        "precondition",
        "hint",
        "op_id",
        "field",
        "expected",
        "received",
    ):
        value = getattr(detail, name)
        if value is not None:
            extra[name] = value
    return ContractError(detail.code, detail.message, retryable=detail.retryable, **extra)


def _raise_mapped(error: Mapping[str, Any], tool: str, ids: IdSource) -> NoReturn:
    """Raise the `RevitMcpErrorMapper` contract error for one failure reply (spec 0019 section 4.7)."""
    code = error.get("code")
    message = error.get("message")
    reply = ErrorReply(
        code=code if isinstance(code, str) else None,
        message=message if isinstance(message, str) and message else f"{tool} failed",
        data={key: value for key, value in error.items() if key not in ("code", "message")},
    )
    raise _contract_error(RevitMcpErrorMapper(ids).map(reply, effect=CallEffect.READ, tool=tool, op_id=""))


async def _invoke(
    call: HostCall, tool: str, arguments: dict[str, Any], ids: IdSource | None = None
) -> tuple[dict[str, Any], tuple[ContractWarning, ...]]:
    """Call one read tool and return its `data` object plus the envelope warnings."""
    raw = await call(tool, arguments, CallEffect.READ)
    parsed = parse_revit_mcp_reply(dict(raw))
    if parsed.raw_error is not None:
        _raise_mapped(parsed.raw_error, tool, ids if ids is not None else SystemIdSource(SystemClock()))
    if parsed.data is None:  # pragma: no cover - a success reply always carries data
        _bad_reply(f"the {tool} reply carries no data object", field="data")
    return dict(parsed.data), parsed.warnings


async def check_active_document(call: HostCall, bound_model_id: str, ids: IdSource | None = None) -> dict[str, Any]:
    """Read `revit_get_model_status` and require its `model_id` to equal the bound document's (AC11).

    Exposed for the write path: a mismatch is `CONFLICT` (`model_open`) and nothing else is sent.
    Returns the model-status data on a match.
    """
    data, _ = await _invoke(call, "revit_get_model_status", {}, ids)
    reported = data.get("model_id")
    if not isinstance(reported, str) or reported != bound_model_id:
        raise ContractError(
            ErrorCode.CONFLICT,
            f"the active document model_id {reported!r} is not the bound document {bound_model_id!r}",
            retryable=False,
            field="model_open",
            received=reported if isinstance(reported, str) else None,
        )
    return data


@dataclass(frozen=True)
class StateRead:
    """One Revit-MCP model-state read: payloads by kind, status, revision, fingerprint and issues."""

    payloads: dict[str, BaseModel]
    status: RevitStatus
    fingerprint: str
    issues: tuple[ModelIssue, ...] = field(default_factory=tuple)
    model_id: str | None = None
    revision: int | None = None
    warnings: tuple[ContractWarning, ...] = field(default_factory=tuple)
    model_warnings: tuple[Mapping[str, Any], ...] = field(default_factory=tuple)


class McpStateReader:
    """Reads the Revit model state through `call` on the main role (spec 0019 §4.9)."""

    def __init__(
        self,
        *,
        call: HostCall,
        role_map: RoleMap,
        page_limit: int = 200,
        detail_chunk: int = _DETAIL_CHUNK,
        ids: IdSource | None = None,
    ) -> None:
        self._call = call
        self._ids = ids if ids is not None else SystemIdSource(SystemClock())
        self._roles = role_map
        self._page_limit = max(1, min(page_limit, _PAGE_CEILING))
        self._detail_chunk = max(1, detail_chunk)
        self._last_revision: int | None = None
        self._wrote_since_read = False
        self._envelope_warnings: list[ContractWarning] = []

    def note_adapter_write(self) -> None:
        """Record an adapter write since the last read, so the next revision move is not outside change."""
        self._wrote_since_read = True

    async def check_active_document(self, bound_model_id: str) -> dict[str, Any]:
        """The write-path check of AC11 over this reader's call."""
        return await check_active_document(self._call, bound_model_id, self._ids)

    async def read(self, *, bound_model_id: str | None = None) -> StateRead:
        """Read the bound document (or the active one when `bound_model_id` is None), in §4.9 order."""
        self._envelope_warnings = []
        server_info, _ = await self._invoke("revit_get_server_info", {})
        status_data, _ = await self._invoke("revit_get_model_status", {})
        model_id = status_data.get("model_id") if isinstance(status_data.get("model_id"), str) else None
        if bound_model_id is not None and model_id != bound_model_id:
            raise ContractError(
                ErrorCode.CONFLICT,
                f"the active document model_id {model_id!r} is not the bound document {bound_model_id!r}",
                retryable=False,
                field="model_open",
                received=model_id,
            )
        revision = status_data.get("model_revision")
        revision = revision if isinstance(revision, int) and not isinstance(revision, bool) else None

        level_rows = await self._paged("revit_list_levels")
        grid_rows = await self._paged("revit_list_grids")
        column_rows = await self._paged("revit_list_structural_columns")
        framing_rows = await self._paged("revit_list_structural_framing")
        listed: list[tuple[dict[str, Any], str]] = [(row, "column") for row in column_rows] + [
            (row, "framing") for row in framing_rows
        ]
        details = await self._details([str(row["unique_id"]) for row, _ in listed])
        instance_params: dict[str, list[dict[str, Any]]] = {}
        for row, _ in listed:
            uid = str(row["unique_id"])
            body, _ = await self._invoke("revit_get_element_parameters", {"element": {"unique_id": uid}})
            instance_params[uid] = _as_dicts(body.get("parameters"))
        type_uids = sorted(
            {str(cast(Mapping[str, Any], details[uid].get("type") or {}).get("unique_id")) for uid in details}
        )
        type_params: dict[str, list[dict[str, Any]]] = {}
        for type_uid in type_uids:
            body, _ = await self._invoke("revit_get_type_parameters", {"type": {"unique_id": type_uid}})
            type_params[type_uid] = _as_dicts(body.get("parameters"))
        family_types = await self._paged("revit_list_family_types")
        section_types = await self._paged("revit_list_structural_section_types")
        worksets_body, _ = await self._invoke("revit_list_worksets", {})
        warnings_body, _ = await self._invoke("revit_get_model_warnings", {})

        issues: list[ModelIssue] = []
        if (
            revision is not None
            and self._last_revision is not None
            and revision != self._last_revision
            and not self._wrote_since_read
        ):
            issues.append(
                ModelIssue(
                    severity=Severity.WARNING,
                    code="MODEL_CHANGED_OUTSIDE",
                    subject=Subject(
                        kind=SubjectKind.MODEL, id=model_id or str(status_data.get("document") or "unknown")
                    ),
                    message=(
                        f"model_revision moved from {self._last_revision} to {revision} "
                        "with no adapter write since the last read"
                    ),
                )
            )
        if revision is not None:
            self._last_revision = revision
        self._wrote_since_read = False

        levels = _levels(level_rows)
        grids = _grids(grid_rows, issues)
        elements, types = self._structure_rows(
            listed, details, instance_params, type_params, family_types, section_types, level_rows, issues
        )
        structure = RevitStructure(elements=elements, types=types)
        frames, sections = _neutral(structure, issues)
        status = _status(server_info, status_data, active_is_bound=model_id is not None)
        payloads: dict[str, BaseModel] = {
            "harness.revit_status/1": status,
            "harness.revit_levels/1": levels,
            "harness.revit_grids/1": grids,
            "harness.revit_structure/1": structure,
            "model.frame_placements/1": frames,
            "model.sections/1": sections,
        }
        read_set = _read_set(level_rows, grid_rows, elements, types, section_types, worksets_body)
        return StateRead(
            payloads,
            status,
            fingerprint(read_set),
            tuple(_dedup_issues(issues)),
            model_id=model_id,
            revision=revision,
            warnings=tuple(self._envelope_warnings),
            model_warnings=tuple(_as_dicts(warnings_body.get("warnings"))),
        )

    async def _invoke(self, tool: str, arguments: dict[str, Any]) -> tuple[dict[str, Any], tuple[ContractWarning, ...]]:
        data, warnings = await _invoke(self._call, tool, arguments, self._ids)
        self._envelope_warnings.extend(warnings)
        return data, warnings

    async def _paged(self, tool: str, arguments: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
        """One paged list read to completion (`offset`/`limit`; a short page or `total` ends it)."""
        collected: list[dict[str, Any]] = []
        offset = 0
        while True:
            body, _ = await self._invoke(tool, {**(arguments or {}), "offset": offset, "limit": self._page_limit})
            page = _as_dicts(body.get("items"))
            collected.extend(page)
            total = body.get("total")
            offset += len(page)
            if (
                not page
                or (isinstance(total, int) and offset >= total)
                or (not isinstance(total, int) and len(page) < self._page_limit)
            ):
                return collected

    async def _details(self, unique_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
        by_uid: dict[str, dict[str, Any]] = {}
        for start in range(0, len(unique_ids), self._detail_chunk):
            chunk = unique_ids[start : start + self._detail_chunk]
            body, _ = await self._invoke("revit_get_elements", {"elements": [{"unique_id": uid} for uid in chunk]})
            for row in _as_dicts(body.get("items")):
                uid = row.get("unique_id")
                if isinstance(uid, str):
                    by_uid[uid] = row
        return by_uid

    def _structure_rows(
        self,
        listed: Sequence[tuple[Mapping[str, Any], str]],
        details: Mapping[str, Mapping[str, Any]],
        instance_params: Mapping[str, Sequence[Mapping[str, Any]]],
        type_params: Mapping[str, Sequence[Mapping[str, Any]]],
        family_types: Sequence[Mapping[str, Any]],
        section_types: Sequence[Mapping[str, Any]],
        level_rows: Sequence[Mapping[str, Any]],
        issues: list[ModelIssue],
    ) -> tuple[list[ElementRow], list[TypeRow]]:
        level_by_uid = {str(row.get("unique_id")): row for row in level_rows if row.get("unique_id")}
        level_by_name = {str(row.get("name")): row for row in level_rows if row.get("name")}
        elevation_by_uid = {
            str(row["unique_id"]): float(row["elevation_mm"])
            for row in level_rows
            if isinstance(row.get("unique_id"), str) and isinstance(row.get("elevation_mm"), (int, float))
        }
        type_by_uid: dict[str, Mapping[str, Any]] = {
            str(row["unique_id"]): row for row in family_types if isinstance(row.get("unique_id"), str)
        }
        section_by_uid = {str(row["unique_id"]): row for row in section_types if isinstance(row.get("unique_id"), str)}
        section_by_name = {
            (str(row.get("family")), str(row.get("name"))): row
            for row in section_types
            if isinstance(row.get("family"), str) and isinstance(row.get("name"), str)
        }
        unmapped_seen: set[tuple[str, str]] = set()

        def unmapped(family: str, role_name: str) -> None:
            key = (family, role_name)
            if key not in unmapped_seen:
                unmapped_seen.add(key)
                issues.append(unmapped_role_issue(family, role_name, role_subject(family, role_name)))

        elements: list[ElementRow] = []
        for row, category_text in listed:
            uid = str(row["unique_id"])
            detail = details.get(uid)
            if detail is None:
                _bad_reply(f"revit_get_elements returned no detail for element {uid!r}", field="elements")
            raw_type = detail.get("type")
            type_ref: Mapping[str, Any] = raw_type if isinstance(raw_type, Mapping) else {}
            type_uid = str(type_ref.get("unique_id") or "")
            family = str(type_ref.get("family") or "")
            type_name = str(type_ref.get("name") or detail.get("type_name") or "")
            type_row = type_by_uid.get(type_uid)
            if type_row is None:
                _bad_reply(f"no family type row for element {uid!r} type {type_uid!r}", field="type_id")
            type_id = type_row.get("element_id")
            if not isinstance(type_id, int) or isinstance(type_id, bool):
                _bad_reply(f"family type {type_uid!r} carries no integer element_id", field="type_id")
            level_ref = _level_ref(detail, row)
            level_row = level_by_uid.get(str(level_ref.get("unique_id") or "")) or level_by_name.get(
                str(level_ref.get("name") or "")
            )
            if level_row is None:
                _bad_reply(f"no level row for element {uid!r}", field="level_id")
            level_id = level_row.get("element_id")
            if not isinstance(level_id, int) or isinstance(level_id, bool):
                _bad_reply("the level row carries no integer element_id", field="level_id")
            params, rotation = self._map_params(
                family,
                instance_params.get(uid, ()),
                Subject(kind=SubjectKind.FRAME, id=uid),
                issues,
                unmapped,
            )
            i_point, j_point = _endpoints(row, detail, category_text, elevation_by_uid)
            if rotation is None:
                rotation = _rotation_of(row, detail)
            elements.append(
                ElementRow(
                    unique_id=uid,
                    element_id=_int_id(row.get("element_id"), field="element_id"),
                    category=cast(Literal["column", "framing"], category_text),
                    family=family,
                    type_id=type_id,
                    type_name=type_name,
                    level_id=level_id,
                    level_name=str(level_ref.get("name") or level_row.get("name") or ""),
                    location_kind="point" if category_text == "column" else "curve",
                    i=i_point,
                    j=j_point,
                    rotation_deg=rotation,
                    parameters=params,
                )
            )
        elements.sort(key=lambda item: item.unique_id)

        instances_by_type: dict[int, list[int]] = {}
        for element in elements:
            instances_by_type.setdefault(element.type_id, []).append(element.element_id)
        types: list[TypeRow] = []
        for type_uid, type_row in sorted(
            type_by_uid.items(), key=lambda pair: _int_id(pair[1].get("element_id"), field="type_id")
        ):
            tid = _int_id(type_row.get("element_id"), field="type_id")
            family = str(type_row.get("family") or "")
            name = str(type_row.get("name") or "")
            section_row = section_by_uid.get(type_uid) or section_by_name.get((family, name))
            dims = section_row.get("dimensions") if isinstance(section_row, Mapping) else None
            params, _ = self._map_params(
                family,
                type_params.get(type_uid, ()),
                Subject(kind=SubjectKind.SECTION, id=str(tid)),
                issues,
                unmapped,
                section_dims=dims if isinstance(dims, Mapping) else None,
            )
            types.append(
                TypeRow(
                    type_id=tid,
                    family=family,
                    name=name,
                    instance_ids=sorted(set(instances_by_type.get(tid, ()))),
                    parameters=params,
                )
            )
        types.sort(key=lambda item: item.type_id)
        return elements, types

    def _map_params(
        self,
        family: str,
        parameters: Sequence[Mapping[str, Any]],
        subject: Subject,
        issues: list[ModelIssue],
        unmapped: Callable[[str, str], None],
        *,
        section_dims: Mapping[str, Any] | None = None,
    ) -> tuple[dict[str, Quantity | str | int], float | None]:
        """Map one target's parameters to roles (spec 0019 §4.8); unmapped roles leave their outputs out."""
        roles = self._roles.get(family, {})
        mapped: dict[str, Quantity | str | int] = {}
        rotation: float | None = None
        for role_name in ROLE_NAMES:
            role = roles.get(role_name)
            if role is None:
                unmapped(family, role_name)
                continue
            record = match_role_parameter(role, parameters)
            if record is None:
                filled = _section_dim_value(role_name, section_dims) if section_dims else None
                if filled is not None:
                    mapped[role_name] = Quantity(value=filled, unit="mm")
                    continue
                unmapped(family, role_name)
                continue
            value = record.get("value")
            if role_name in ("material", "etabs_link"):
                if (isinstance(value, str) and value) or (isinstance(value, int) and not isinstance(value, bool)):
                    mapped[role_name] = value
                continue
            if isinstance(value, bool) or not isinstance(value, int | float):
                unmapped(family, role_name)
                continue
            canonical = "deg" if role_name == "rotation" else "mm"
            unit = record.get("unit")
            try:
                converted = convert(
                    float(value), unit if isinstance(unit, str) and unit not in ("", "none") else canonical, canonical
                )
            except UnitError:
                issues.append(
                    ModelIssue(
                        severity=Severity.INFO,
                        code="PARAMETER_UNIT_UNMAPPED",
                        subject=subject,
                        message=f"parameter {role_name!r} value unit {unit!r} has no mapping; left out",
                    )
                )
                continue
            mapped[role_name] = Quantity(value=converted, unit=canonical)
            if role_name == "rotation":
                rotation = converted
        return mapped, rotation


def _as_dicts(value: object) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _int_id(value: object, *, field: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        _bad_reply(f"the host reply field {field} is not an integer id", field=field)
    return value


def _num(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _point_from(value: object) -> Point3 | None:
    """A Point3 from an `_mm` list triple or an `{x_mm, y_mm, z_mm}` object."""
    if isinstance(value, (list, tuple)) and len(value) == 3:
        numbers = [_num(item) for item in value]
        if all(item is not None for item in numbers):
            return Point3(x_mm=cast(float, numbers[0]), y_mm=cast(float, numbers[1]), z_mm=cast(float, numbers[2]))
        return None
    if isinstance(value, Mapping):
        try:
            return Point3(x_mm=float(value["x_mm"]), y_mm=float(value["y_mm"]), z_mm=float(value["z_mm"]))
        except KeyError, TypeError, ValueError:
            return None
    return None


def _level_ref(detail: Mapping[str, Any], row: Mapping[str, Any]) -> Mapping[str, Any]:
    for candidate in (detail.get("level"), row.get("base_level"), row.get("level")):
        if isinstance(candidate, Mapping) and candidate:
            return candidate
    return {}


def _endpoints(
    row: Mapping[str, Any],
    detail: Mapping[str, Any],
    category: str,
    elevation_by_uid: Mapping[str, float],
) -> tuple[Point3 | None, Point3 | None]:
    """Element endpoints: detail location first, then the structural list row."""
    raw_location = detail.get("location")
    location: Mapping[str, Any] = raw_location if isinstance(raw_location, Mapping) else {}
    if category == "framing":
        start = _point_from(location.get("start_mm")) or _point_from(row.get("start"))
        end = _point_from(location.get("end_mm")) or _point_from(row.get("end"))
        return start, end
    point = _point_from(location.get("point_mm"))
    if point is None:
        raw_position = row.get("position")
        position: Mapping[str, Any] = raw_position if isinstance(raw_position, Mapping) else {}
        level = _level_ref(detail, row)
        base = elevation_by_uid.get(str(level.get("unique_id") or ""))
        x_value = _num(position.get("x_mm"))
        y_value = _num(position.get("y_mm"))
        offset = _num(row.get("base_offset_mm"))
        if x_value is not None and y_value is not None and base is not None and offset is not None:
            point = Point3(x_mm=x_value, y_mm=y_value, z_mm=base + offset)
    top = row.get("top_level") if isinstance(row.get("top_level"), Mapping) else None
    j_point: Point3 | None = None
    if point is not None and top is not None and row.get("slanted") is not True:
        top_elevation = elevation_by_uid.get(str(top.get("unique_id") or ""))
        top_offset = _num(row.get("top_offset_mm"))
        if top_elevation is not None and top_offset is not None:
            j_point = Point3(x_mm=point.x_mm, y_mm=point.y_mm, z_mm=top_elevation + top_offset)
    return point, j_point


def _rotation_of(row: Mapping[str, Any], detail: Mapping[str, Any]) -> float | None:
    """The readable rotation outside the role map: the list field, then the detail location."""
    listed = _num(row.get("rotation_deg"))
    if listed is not None:
        return listed
    raw_location = detail.get("location")
    location: Mapping[str, Any] = raw_location if isinstance(raw_location, Mapping) else {}
    return _num(location.get("rotation_deg"))


def _section_dim_value(role_name: str, dims: Mapping[str, Any]) -> float | None:
    """One section dimension from a section-types record, in mm (`d_mm` is the depth for rectangular)."""
    if role_name == "section_b":
        return _num(dims.get("b_mm"))
    if role_name == "section_h":
        return _num(dims.get("d_mm"))
    if role_name == "section_D":
        return _num(dims.get("d_mm")) or _num(dims.get("diameter_mm")) or _num(dims.get("D_mm"))
    return None


def _levels(rows: Sequence[Mapping[str, Any]]) -> RevitLevels:
    built: list[LevelRow] = []
    for row in rows:
        elevation = _num(row.get("elevation_mm"))
        if elevation is None:
            _bad_reply("a level row carries no numeric elevation_mm", field="elevation_mm")
        built.append(
            LevelRow(
                element_id=_int_id(row.get("element_id"), field="element_id"),
                name=str(row.get("name") or ""),
                elevation_mm=elevation,
            )
        )
    return RevitLevels(levels=sorted(built, key=lambda item: (item.elevation_mm, item.element_id)))


def _grids(rows: Sequence[Mapping[str, Any]], issues: list[ModelIssue]) -> RevitGrids:
    """Grid rows with curve data; a grid whose reply has no `length_mm` is left out with an info issue.

    The server sends no curve data for grids, and a zero length would be an invented number, so such a
    grid stays out of `harness.revit_grids/1` (it remains in the fingerprint read set) and is listed as
    `GRID_GEOMETRY_UNAVAILABLE`, naming the grid.
    """
    built: list[GridRow] = []
    for row in rows:
        name = str(row.get("name") or "")
        length = _num(row.get("length_mm"))
        if length is None:
            subject_id = str(row.get("unique_id") or name or row.get("element_id") or "unknown")
            issues.append(
                ModelIssue(
                    severity=Severity.INFO,
                    code="GRID_GEOMETRY_UNAVAILABLE",
                    subject=Subject(kind=SubjectKind.GRID_LINE, id=subject_id),
                    message=f"grid {name!r} carries no length_mm in the reply; left out of harness.revit_grids/1",
                )
            )
            continue
        built.append(
            GridRow(
                element_id=_int_id(row.get("element_id"), field="element_id"),
                name=name,
                start=_point_from(row.get("start")),
                end=_point_from(row.get("end")),
                length_mm=length,
            )
        )
    return RevitGrids(grids=sorted(built, key=lambda item: item.element_id))


def _status(server_info: Mapping[str, Any], status_data: Mapping[str, Any], *, active_is_bound: bool) -> RevitStatus:
    raw_document = status_data.get("document")
    document = raw_document if isinstance(raw_document, str) else ""
    raw_path = status_data.get("path")
    path = raw_path if isinstance(raw_path, str) else ""
    base_name = PureWindowsPath(path).name if path else PureWindowsPath(document).name
    instances = server_info.get("instances") if isinstance(server_info.get("instances"), list) else []
    year = instances[0].get("revit_year") if instances and isinstance(instances[0], Mapping) else None
    connected = status_data.get("connected") is True or server_info.get("connected") is True
    return RevitStatus(
        title=PureWindowsPath(base_name).stem or base_name or "unknown",
        file_base_name=base_name or "unknown",
        revit_version=str(year) if year is not None else "unknown",
        is_workshared=status_data.get("workshared") is True,
        active_is_bound=active_is_bound,
        catalog_version=str(server_info.get("server_version") or "unknown"),
        ping_status="ok" if connected else "disconnected",
    )


def _neutral(structure: RevitStructure, issues: list[ModelIssue]) -> tuple[FramePlacements, Sections]:
    """Neutral rows for complete elements only (AC12); framing kind stays `other` (Q7)."""
    type_by_id = {row.type_id: row for row in structure.types}
    frames: list[Frame] = []
    frame_sections: dict[str, FrameSection] = {}
    for element in structure.elements:
        type_row = type_by_id.get(element.type_id)
        section_name = f"{element.family}: {element.type_name}"
        section_complete = type_row is not None and _section_shape(type_row.parameters) is not None
        if type_row is not None:
            shape = _section_shape(type_row.parameters)
            if shape is None:
                issues.append(
                    ModelIssue(
                        severity=Severity.INFO,
                        code="SECTION_ROLES_UNMAPPED",
                        subject=Subject(kind=SubjectKind.SECTION, id=str(element.type_id)),
                        message=f"type {element.type_id} lacks a complete section role map",
                    )
                )
            else:
                material = type_row.parameters.get("material")
                frame_sections.setdefault(
                    section_name,
                    FrameSection(
                        name=section_name,
                        material=material if isinstance(material, str) and material else "unknown",
                        shape=shape,
                    ),
                )
        if not section_complete or element.i is None or element.j is None or element.rotation_deg is None:
            if element.rotation_deg is None and element.category == "column":
                issues.append(
                    ModelIssue(
                        severity=Severity.INFO,
                        code="ROTATION_UNAVAILABLE",
                        subject=Subject(kind=SubjectKind.FRAME, id=element.unique_id),
                        message=f"element {element.unique_id} has no readable rotation",
                    )
                )
            continue
        if element.i == element.j:
            continue
        kind = FrameKind.COLUMN if element.category == "column" else FrameKind.OTHER
        frames.append(
            Frame.model_validate(
                {
                    "id": element.unique_id,
                    "kind": kind,
                    "section": section_name,
                    "i_joint": None,
                    "j_joint": None,
                    "i": _contract_point(element.i),
                    "j": _contract_point(element.j),
                    "story": element.level_name,
                    "rotation_deg": element.rotation_deg,
                }
            )
        )
    # Types with no instances still report SECTION_ROLES_UNMAPPED when partly mapped (AC12).
    for type_row in structure.types:
        section_name = f"{type_row.family}: {type_row.name}"
        if section_name in frame_sections:
            continue
        if _section_shape(type_row.parameters) is None and any(role in type_row.parameters for role in _SECTION_ROLES):
            issues.append(
                ModelIssue(
                    severity=Severity.INFO,
                    code="SECTION_ROLES_UNMAPPED",
                    subject=Subject(kind=SubjectKind.SECTION, id=str(type_row.type_id)),
                    message=f"type {type_row.type_id} lacks a complete section role map",
                )
            )
    frames.sort(key=lambda row: row.id)
    return (
        FramePlacements(frames=frames),
        Sections(frame_sections=sorted(frame_sections.values(), key=lambda row: row.name), area_sections=[]),
    )


def _contract_point(point: Point3) -> dict[str, float]:
    """Contract `Point3` as a dict so Frame coercion does not import a non-exported module."""
    return {"x_mm": point.x_mm, "y_mm": point.y_mm, "z_mm": point.z_mm}


def _section_shape(parameters: Mapping[str, Quantity | str | int]) -> Rectangular | Circular | None:
    b = parameters.get("section_b")
    h = parameters.get("section_h")
    diameter = parameters.get("section_D")
    if isinstance(b, Quantity) and isinstance(h, Quantity):
        return Rectangular(type="rectangular", b_mm=b.value, h_mm=h.value)
    if isinstance(diameter, Quantity):
        return Circular(type="circular", D_mm=diameter.value)
    return None


def _param_json(parameters: Mapping[str, Quantity | str | int]) -> dict[str, Any]:
    return {
        role: {"value": value.value, "unit": value.unit} if isinstance(value, Quantity) else value
        for role, value in sorted(parameters.items())
    }


def _read_set(
    level_rows: Sequence[Mapping[str, Any]],
    grid_rows: Sequence[Mapping[str, Any]],
    elements: Sequence[ElementRow],
    types: Sequence[TypeRow],
    section_types: Sequence[Mapping[str, Any]],
    worksets_body: Mapping[str, Any],
) -> dict[str, Any]:
    """The fingerprint read set (§4.9): mapped values, locations, levels, grids, section types, worksets."""
    return {
        "levels": [
            {
                "unique_id": row.get("unique_id"),
                "element_id": row.get("element_id"),
                "name": row.get("name"),
                "elevation_mm": row.get("elevation_mm"),
            }
            for row in level_rows
        ],
        "grids": [
            {"unique_id": row.get("unique_id"), "element_id": row.get("element_id"), "name": row.get("name")}
            for row in grid_rows
        ],
        "elements": [
            {
                "unique_id": element.unique_id,
                "element_id": element.element_id,
                "category": element.category,
                "family": element.family,
                "type_id": element.type_id,
                "type_name": element.type_name,
                "level_id": element.level_id,
                "level_name": element.level_name,
                "location": {
                    "kind": element.location_kind,
                    "i": element.i.model_dump(mode="json") if element.i else None,
                    "j": element.j.model_dump(mode="json") if element.j else None,
                    "rotation_deg": element.rotation_deg,
                },
                "parameters": _param_json(element.parameters),
            }
            for element in elements
        ],
        "types": [
            {
                "type_id": type_row.type_id,
                "family": type_row.family,
                "name": type_row.name,
                "instance_ids": list(type_row.instance_ids),
                "parameters": _param_json(type_row.parameters),
            }
            for type_row in types
        ],
        "section_types": [
            {
                "unique_id": row.get("unique_id"),
                "element_id": row.get("element_id"),
                "family": row.get("family"),
                "name": row.get("name"),
                "shape": row.get("shape"),
                "dimensions": row.get("dimensions"),
            }
            for row in section_types
        ],
        "worksets": [
            {"name": row.get("name"), "kind": row.get("kind"), "id": row.get("id")}
            for row in _as_dicts(worksets_body.get("items"))
        ],
    }


def _dedup_issues(issues: Sequence[ModelIssue]) -> list[ModelIssue]:
    seen: set[tuple[str, str, str]] = set()
    result: list[ModelIssue] = []
    for issue in issues:
        key = (
            issue.code,
            issue.subject.kind.value if hasattr(issue.subject.kind, "value") else str(issue.subject.kind),
            issue.subject.id,
        )
        if key not in seen:
            seen.add(key)
            result.append(issue)
    return result
