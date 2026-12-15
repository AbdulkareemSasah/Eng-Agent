"""IDEA StatiCa load plan and builder (plan 0020 T7a; spec 0020 AC7, section 4.7).

Purpose: build `idea_set_load_effects` items from a load plan whose entries carry `$ref`s to
`forces.member_end/1` rows. Member references resolve to host member ids through the explicit
member map the caller supplies (an unmapped member is refused); forces go unchanged in the
server boundary units kN and kN.m (`n_kN`, `qy_kN`, `qz_kN`, `mx_kNm`, `my_kNm`, `mz_kNm` - the
server converts them to N and N.m with the exact section 4.6 factors and stores them as given,
`idea-statica-mcp@5c154b5:tools/edit.py`); `position` is 0 or 1 only (the server
`LoadEffectItem` rule). Literal forces, stale refs and wrong-kind refs are refused before
sending, and only force fields are taken from a row - the plan's connection, effect name,
member and position pass through untouched.

No sign or axis conversion between ETABS member-end forces and IDEA member-local internal
forces is invented here: the component correspondence of `_load_map.toml` is the documented
one (spec 0014 section 4.7 field list, server boundary field descriptions) and values are sent
unchanged. A load map asking for any other `sign_convention` is refused with the explicit
`NOT_IMPLEMENTED` gap IG-2S (`_gaps.raise_sign_conversion_gap`).

Units: kN and kN.m throughout (boundary units, section 4.6). Errors: `ContractError`
`INVALID_ARGUMENT` / `OUT_OF_RANGE` / `REF_STALE` / `REF_KIND_MISMATCH` (from ref resolution),
and `NotImplementedGap` for a conversion request. Nothing is sent by the builder.
"""

from __future__ import annotations

import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Any

from eng_contract.envelope import RefInput
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.kinds.forces import MemberEndForce
from eng_contract.params import ParamModel
from eng_contract.refs import RecordSource, Ref, RefRule, resolve_ref
from pydantic import Field, ValidationError

from eng_harness.adapters.idea_statica_mcp import _gaps as gaps
from eng_harness.adapters.idea_statica_mcp._tools import LoadEffectItem

__all__ = [
    "COMPONENT_FIELDS",
    "FORCE_COMPONENTS",
    "LoadEffectPlan",
    "LoadEntryPlan",
    "LoadMap",
    "LoadMapComponent",
    "LoadPlan",
    "build_items",
    "build_items_from_raw",
    "load_map_file",
    "load_shipped_map",
    "require_server_documented_map",
]

# Spec 0014 section 4.7 component list: IDEA component -> forces.member_end/1 CSI field.
COMPONENT_FIELDS: Mapping[str, str] = {
    "n": "P_kN",
    "qy": "V2_kN",
    "qz": "V3_kN",
    "mx": "T_kNm",
    "my": "M2_kNm",
    "mz": "M3_kNm",
}
FORCE_COMPONENTS: tuple[str, ...] = ("n", "qy", "qz", "mx", "my", "mz")
_BOUNDARY_FIELDS: Mapping[str, str] = {
    "n": "n_kN",
    "qy": "qy_kN",
    "qz": "qz_kN",
    "mx": "mx_kNm",
    "my": "my_kNm",
    "mz": "mz_kNm",
}
_LITERAL_FORCE_KEYS = frozenset(COMPONENT_FIELDS.values()) | frozenset(_BOUNDARY_FIELDS.values())
_MEMBER_END_KIND = "forces.member_end/1"
_GUID = r"^[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$"


@dataclass(frozen=True, slots=True)
class LoadMapComponent:
    """One force component: the `forces.member_end/1` field and its server boundary field."""

    csi_field: str
    boundary_field: str


@dataclass(frozen=True, slots=True)
class LoadMap:
    """Parsed `_load_map.toml` (spec 0020 section 4.7): status, server commit, components."""

    status: str
    server_commit: str
    sign_convention: str
    components: Mapping[str, LoadMapComponent]
    source: str


class LoadEntryPlan(ParamModel):
    """One plan entry: an ETABS member name, a host position (0 or 1) and a `$ref` row."""

    member: str = Field(min_length=1)
    position: float = Field(ge=0, le=1)
    row: Ref


class LoadEffectPlan(ParamModel):
    """One named load effect of the plan (one `idea_set_load_effects` effect name)."""

    name: str = Field(min_length=1)
    entries: list[LoadEntryPlan] = Field(min_length=1)


class LoadPlan(ParamModel):
    """Argument model of the IDEA load step (spec 0020 section 4.7, AC7).

    `member_map` is the explicit caller-supplied map from ETABS member names (as in
    `forces.member_end/1` rows) to host member ids; an entry whose member is absent is refused.
    """

    connection_id: str = Field(pattern=_GUID)
    member_map: dict[str, int] = Field(min_length=1)
    effects: list[LoadEffectPlan] = Field(min_length=1)


def load_map_file(path: Path) -> LoadMap:
    """Parse a load-map TOML file; `TOMLDecodeError` / `KeyError` / `ValueError` on a bad shape."""
    return _parse_map(tomllib.loads(path.read_text(encoding="utf-8")), source=str(path))


def load_shipped_map() -> LoadMap:
    """The packaged `_load_map.toml` (`server-documented`, pinned server commit)."""
    resource = files("eng_harness.adapters.idea_statica_mcp").joinpath("_load_map.toml")
    return _parse_map(tomllib.loads(resource.read_text(encoding="utf-8")), source="idea_statica_mcp/_load_map.toml")


def require_server_documented_map(load_map: LoadMap) -> None:
    """Refuse any map that is not the adopted server rule (AC7).

    A `sign_convention` other than `unchanged` asks for a conversion no document states for
    `idea_set_load_effects`: the explicit `NOT_IMPLEMENTED` gap IG-2S names it, nothing sent.
    """
    if load_map.sign_convention != "unchanged":
        gaps.raise_sign_conversion_gap()
    if load_map.status != "server-documented":
        raise ContractError(
            ErrorCode.INVALID_ARGUMENT,
            "load map status must be server-documented",
            field="load_map",
            received=load_map.status,
        )
    if not load_map.server_commit:
        raise ContractError(
            ErrorCode.INVALID_ARGUMENT,
            "load map must record the server commit",
            field="load_map",
        )


def build_items_from_raw(
    plan: Mapping[str, Any],
    *,
    load_map: LoadMap,
    source: RecordSource,
    current_revision: Callable[[str], int | None],
) -> tuple[list[LoadEffectItem], dict[str, RefInput]]:
    """Build items from a raw plan mapping; refuse literal forces first (AC7)."""
    _refuse_literal_rows(plan)
    try:
        validated = LoadPlan.model_validate(plan)
    except ValidationError as error:
        raise ContractError(
            ErrorCode.INVALID_ARGUMENT,
            "load plan is not valid",
            field="row",
            received=str(error.errors()[:1])[:200],
        ) from error
    return build_items(plan=validated, load_map=load_map, source=source, current_revision=current_revision)


def build_items(
    *,
    plan: LoadPlan,
    load_map: LoadMap,
    source: RecordSource,
    current_revision: Callable[[str], int | None],
) -> tuple[list[LoadEffectItem], dict[str, RefInput]]:
    """Resolve every entry's `$ref` to a host item; forces unchanged in kN / kN.m (AC7).

    Raises:
        ContractError: `REF_STALE` / `REF_KIND_MISMATCH` from ref resolution, `INVALID_ARGUMENT`
            for an unmapped member, a malformed row or a duplicate effect name, and
            `OUT_OF_RANGE` for a `position` other than 0 or 1 (the server rule, before sending).
        NotImplementedGap: a load map requesting a sign/axis conversion (gap IG-2S).
    """
    require_server_documented_map(load_map)
    items: list[LoadEffectItem] = []
    provenance: dict[str, RefInput] = {}
    seen_names: set[str] = set()
    for effect in plan.effects:
        if effect.name in seen_names:
            raise ContractError(
                ErrorCode.INVALID_ARGUMENT,
                f"effect name {effect.name!r} appears more than once",
                field="name",
                received=effect.name,
            )
        seen_names.add(effect.name)
        for index, entry in enumerate(effect.entries):
            field_path = f"effects.{effect.name}.entries.{index}.row"
            resolved = resolve_ref(
                entry.row,
                RefRule(kinds=frozenset({_MEMBER_END_KIND}), unit=None, stale_ok=False, field="row"),
                source,
                current_revision,
            )
            provenance[field_path] = RefInput(ref=resolved.ref)
            row = _row_of(resolved.value)
            member_id = plan.member_map.get(row.member)
            if member_id is None:
                raise ContractError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"member {row.member!r} is not in the plan member map",
                    field="member_map",
                    received=row.member,
                )
            if member_id <= 0:
                raise ContractError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"host member id for {row.member!r} must be positive",
                    field="member_map",
                    received=row.member,
                )
            position = _position_of(entry.position)
            forces = {
                load_map.components[component].boundary_field: float(
                    getattr(row, load_map.components[component].csi_field)
                )
                for component in FORCE_COMPONENTS
            }
            items.append(
                LoadEffectItem(
                    connection_id=plan.connection_id,
                    load_effect_name=effect.name,
                    member_id=member_id,
                    position=position,
                    **forces,  # type: ignore[arg-type]
                )
            )
    return items, provenance


def _parse_map(data: Mapping[str, Any], *, source: str) -> LoadMap:
    status = str(data.get("status") or "")
    server_commit = str(data.get("server_commit") or "")
    convention = str(data.get("sign_convention") or "")
    raw_components = data.get("components")
    if not isinstance(raw_components, Mapping):
        raise ValueError(f"{source}: missing components table")
    components: dict[str, LoadMapComponent] = {}
    for name, expected_field in COMPONENT_FIELDS.items():
        entry = raw_components.get(name)
        if not isinstance(entry, Mapping):
            raise ValueError(f"{source}: missing component {name}")
        field = str(entry.get("csi_field") or "")
        if field != expected_field:
            raise ValueError(f"{source}: component {name} csi_field must be {expected_field}")
        boundary = str(entry.get("boundary_field") or "")
        if boundary != _BOUNDARY_FIELDS[name]:
            raise ValueError(f"{source}: component {name} boundary_field must be {_BOUNDARY_FIELDS[name]}")
        components[name] = LoadMapComponent(csi_field=field, boundary_field=boundary)
    return LoadMap(
        status=status,
        server_commit=server_commit,
        sign_convention=convention,
        components=components,
        source=source,
    )


def _row_of(value: object) -> MemberEndForce:
    if not isinstance(value, Mapping):
        raise ContractError(
            ErrorCode.INVALID_ARGUMENT,
            "row reference must point at a row object",
            field="row",
        )
    try:
        return MemberEndForce.model_validate(value)
    except ValidationError as error:
        raise ContractError(
            ErrorCode.INVALID_ARGUMENT,
            "row reference must point at a forces.member_end/1 row",
            field="row",
            received=str(error.errors()[:1])[:200],
        ) from error


def _position_of(position: float) -> float:
    """The server `LoadEffectItem` rule: position 0 or 1 only, refused here before sending."""
    value = float(position)
    if value not in (0.0, 1.0):
        raise ContractError(
            ErrorCode.OUT_OF_RANGE,
            f"Load effect position must be 0 or 1, got {position}",
            field="position",
            received=str(position),
        )
    return value


def _refuse_literal_rows(plan: Mapping[str, Any]) -> None:
    effects = plan.get("effects")
    if not isinstance(effects, list):
        return
    for effect in effects:
        if not isinstance(effect, Mapping):
            continue
        for entry in effect.get("entries") or []:
            if not isinstance(entry, Mapping):
                continue
            row = entry.get("row")
            if isinstance(row, Mapping) and "$ref" not in row:
                raise ContractError(
                    ErrorCode.INVALID_ARGUMENT,
                    "row is an engineering quantity and must be given as a reference",
                    field="row",
                    hint="give row as a reference to a forces.member_end/1 row",
                )
            if row is not None and not isinstance(row, Mapping):
                raise ContractError(
                    ErrorCode.INVALID_ARGUMENT,
                    "row is an engineering quantity and must be given as a reference",
                    field="row",
                )
            if any(key in entry for key in _LITERAL_FORCE_KEYS):
                raise ContractError(
                    ErrorCode.INVALID_ARGUMENT,
                    "literal force fields on a load entry are refused",
                    field="row",
                )
