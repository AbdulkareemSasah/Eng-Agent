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

The component correspondence of `_load_map.toml` (ETABS `forces.member_end/1` fields onto IDEA
boundary fields, values unchanged) is an unconfirmed engineering assumption: no document states
it (the server stores IDEA member-local forces as given and converts only in
`idea_apply_joint_loads`), so the packaged map is `owner-unconfirmed` and the builder refuses to
map with it, raising the explicit `NOT_IMPLEMENTED` gap IG-2 naming section 12 L4
(`_gaps.raise_load_map_gap`, spec 0020 IG-2). Only a map marked `confirmed` may be mapped with; in
production that confirmation is the owner's L4 live check, in tests it is test-only data named as
such. No sign or axis conversion is invented here either: a load map asking for any other
`sign_convention` is refused with the explicit `NOT_IMPLEMENTED` gap IG-2S
(`_gaps.raise_sign_conversion_gap`).

Units: kN and kN.m throughout (boundary units, section 4.6). Errors: `ContractError`
`INVALID_ARGUMENT` / `OUT_OF_RANGE` / `REF_STALE` / `REF_KIND_MISMATCH` (from ref resolution),
and `NotImplementedGap` for a conversion request. Nothing is sent by the builder.
"""

from __future__ import annotations

import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import TYPE_CHECKING, Any

from eng_contract.envelope import RefInput
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.issues import ModelIssue, Severity
from eng_contract.kinds.basis import DesignBasis
from eng_contract.kinds.forces import MemberEndForce
from eng_contract.params import ParamModel
from eng_contract.refs import RecordSource, Ref, RefRule, resolve_ref
from eng_contract.verdicts import Subject, SubjectKind
from pydantic import Field, ValidationError

from eng_harness.adapters.idea_statica_mcp import _gaps as gaps
from eng_harness.adapters.idea_statica_mcp._replies import (
    StaticaLoadEffect,
    StaticaLoadPage,
    StaticaLoadSegment,
    parse_loads,
)
from eng_harness.adapters.idea_statica_mcp._tools import LoadEffectItem
from eng_harness.servers import CallEffect

if TYPE_CHECKING:
    from eng_harness.adapters.idea_statica_mcp._session_ops import IdeaHostPort

__all__ = [
    "COMPONENT_FIELDS",
    "FORCE_COMPONENTS",
    "TOLERANCE_FIELD",
    "LoadEffectPlan",
    "LoadEntryPlan",
    "LoadMap",
    "LoadMapComponent",
    "LoadPlan",
    "SetLoadEffectsResult",
    "apply_joint_loads",
    "build_items",
    "build_items_from_raw",
    "canonical_effects",
    "canonical_segment",
    "compare_readback",
    "get_joint_link",
    "link_sources",
    "load_map_file",
    "load_shipped_map",
    "readback_tolerance",
    "require_confirmed_map",
    "require_server_documented_map",
    "set_load_effects",
    "verify_bundle_fingerprints",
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
# The `LoadEffectItem` attribute behind each boundary (wire) field: snake_case names, aliases aside.
_ATTRIBUTE_FIELDS: Mapping[str, str] = {
    "n": "n_kn",
    "qy": "qy_kn",
    "qz": "qz_kn",
    "mx": "mx_knm",
    "my": "my_knm",
    "mz": "mz_knm",
}
_LITERAL_FORCE_KEYS = (
    frozenset(COMPONENT_FIELDS.values()) | frozenset(_BOUNDARY_FIELDS.values()) | frozenset(_ATTRIBUTE_FIELDS.values())
)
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
    """The packaged `_load_map.toml` (`owner-unconfirmed`, pinned server commit): the builder refuses it."""
    resource = files("eng_harness.adapters.idea_statica_mcp").joinpath("_load_map.toml")
    return _parse_map(tomllib.loads(resource.read_text(encoding="utf-8")), source="idea_statica_mcp/_load_map.toml")


def require_confirmed_map(load_map: LoadMap) -> None:
    """Refuse any load map that may not map `forces.member_end/1` components in production (AC7, IG-2).

    The ETABS-to-IDEA component correspondence is owner-unconfirmed (spec 0020 IG-2, section 12
    L4): a map whose status is not `confirmed` raises the explicit `NOT_IMPLEMENTED` gap IG-2
    naming L4, and nothing is sent. A `sign_convention` other than `unchanged` asks for a
    conversion no document states for `idea_set_load_effects`: the explicit `NOT_IMPLEMENTED` gap
    IG-2S names it, nothing sent.
    """
    if load_map.sign_convention != "unchanged":
        gaps.raise_sign_conversion_gap()
    if load_map.status != "confirmed":
        gaps.raise_load_map_gap()
    if not load_map.server_commit:
        raise ContractError(
            ErrorCode.INVALID_ARGUMENT,
            "load map must record the server commit",
            field="load_map",
        )


def require_server_documented_map(load_map: LoadMap) -> None:
    """The former name of `require_confirmed_map` (the packaged map is no longer server-documented)."""
    require_confirmed_map(load_map)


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
        NotImplementedGap: a load map requesting a sign/axis conversion (gap IG-2S), or an
            unconfirmed map that would map `forces.member_end/1` components (gap IG-2, L4).
    """
    require_confirmed_map(load_map)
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
            components = load_map.components
            items.append(
                LoadEffectItem(
                    connection_id=plan.connection_id,
                    load_effect_name=effect.name,
                    member_id=member_id,
                    position=position,
                    n_kN=_mapped_force(row, components["n"]),
                    qy_kN=_mapped_force(row, components["qy"]),
                    qz_kN=_mapped_force(row, components["qz"]),
                    mx_kNm=_mapped_force(row, components["mx"]),
                    my_kNm=_mapped_force(row, components["my"]),
                    mz_kNm=_mapped_force(row, components["mz"]),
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


def _mapped_force(row: MemberEndForce, component: LoadMapComponent) -> float:
    """One mapped force component: the row's CSI field value, unchanged in boundary units."""
    return float(getattr(row, component.csi_field))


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


# --- set_load_effects with read-back (plan 0020 T7b; spec 0020 AC8, AC13) ---

TOLERANCE_FIELD = "checks.readback_relative_tolerance_ratio"
"""The frozen basis field carrying the read-back tolerance ratio; no default number exists."""


@dataclass(frozen=True, slots=True)
class SetLoadEffectsResult:
    """Outcome of one `idea_set_load_effects` write and its read-back (AC8).

    `issues` carries the read-back issues (empty on a clean read-back, `READBACK_MISMATCH` /
    `READBACK_UNAVAILABLE` otherwise); the write's server `model_revision` is kept verbatim.
    """

    op_id: str
    items: tuple[LoadEffectItem, ...]
    read_back: tuple[dict[str, Any], ...]
    issues: tuple[ModelIssue, ...]
    tolerance_ratio: float | None
    model_revision: int | None
    provenance: Mapping[str, RefInput]


def readback_tolerance(basis: DesignBasis) -> float | None:
    """The confirmed `checks.readback_relative_tolerance_ratio` of `basis`, else `None` (no default)."""
    field = basis.fields.get(TOLERANCE_FIELD)
    if field is None or not field.confirmed:
        return None
    value = field.value
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def canonical_segment(segment: StaticaLoadSegment) -> dict[str, Any]:
    """One read-back segment in the requested boundary vocabulary (kN / kN.m, AC13)."""
    return {
        "member_id": segment.member_id,
        "position": segment.position,
        "n_kN": segment.nx_kn,
        "qy_kN": segment.vy_kn,
        "qz_kN": segment.vz_kn,
        "mx_kNm": segment.mx_knm,
        "my_kNm": segment.my_knm,
        "mz_kNm": segment.mz_knm,
    }


def canonical_effects(page: StaticaLoadPage) -> tuple[dict[str, Any], ...]:
    """Every effect of a load page in canonical boundary units (AC13)."""
    return tuple(
        {
            "name": effect.name,
            "connection_id": effect.connection_id,
            "segments": [canonical_segment(segment) for segment in effect.segments],
        }
        for effect in page.items
    )


def compare_readback(
    requested: Sequence[LoadEffectItem],
    page: StaticaLoadPage,
    *,
    tolerance_ratio: float | None,
    connection_id: str,
) -> list[ModelIssue]:
    """Read-back issues for the written items (AC8); `READBACK_UNAVAILABLE` without a tolerance.

    The first read-back effect of each name governs (the server replaces same-name effects, so
    a name reads back once). A field differs when its absolute error exceeds the relative
    tolerance times the requested magnitude; a requested zero differs unless it reads back
    exactly zero, because the specs define only a relative tolerance (no absolute scale).
    """
    subject = Subject(kind=SubjectKind.JOINT, id=connection_id, station_mm=None, case=None)
    if tolerance_ratio is None or tolerance_ratio <= 0:
        return [
            ModelIssue(
                severity=Severity.ERROR,
                code="READBACK_UNAVAILABLE",
                subject=subject,
                message=f"no read-back tolerance ({TOLERANCE_FIELD})",
            )
        ]
    got_by_name: dict[str, StaticaLoadEffect] = {}
    for effect in page.items:
        got_by_name.setdefault(effect.name, effect)
    issues: list[ModelIssue] = []
    for item in requested:
        seen = got_by_name.get(item.load_effect_name)
        segment = None
        if seen is not None:
            segment = next(
                (
                    row
                    for row in seen.segments
                    if row.member_id == item.member_id and float(row.position) == float(item.position)
                ),
                None,
            )
        if seen is None or segment is None:
            issues.append(
                ModelIssue(
                    severity=Severity.ERROR,
                    code="READBACK_MISMATCH",
                    subject=subject,
                    message=(
                        f"effect {item.load_effect_name!r} member {item.member_id} "
                        f"position {item.position} is absent on read-back"
                    ),
                )
            )
            continue
        got = canonical_segment(segment)
        for component in FORCE_COMPONENTS:
            boundary = _BOUNDARY_FIELDS[component]
            wanted = float(getattr(item, _ATTRIBUTE_FIELDS[component]))
            actual = float(got[boundary])
            differs = actual != 0.0 if wanted == 0.0 else abs(actual - wanted) > tolerance_ratio * abs(wanted)
            if differs:
                issues.append(
                    ModelIssue(
                        severity=Severity.ERROR,
                        code="READBACK_MISMATCH",
                        subject=subject,
                        message=(
                            f"effect {item.load_effect_name!r} member {item.member_id} "
                            f"position {item.position} field {boundary} reads {actual}, requested {wanted}"
                        ),
                    )
                )
    return issues


async def set_load_effects(
    *,
    port: IdeaHostPort,
    plan: LoadPlan,
    load_map: LoadMap,
    source: RecordSource,
    current_revision: Callable[[str], int | None],
    basis: DesignBasis,
    op_id: str,
) -> SetLoadEffectsResult:
    """Write the plan's loads with `op_id`, then read them back and compare (AC8).

    The write goes to `idea_set_load_effects`; the read-back through
    `idea_list_load_effects` (all pages) is compared within the basis tolerance
    `checks.readback_relative_tolerance_ratio` read from `basis` - no default number is
    invented. A mismatch does not hide the write: it is returned as read-back issues for
    `check_model` to surface, and the engine reconciles the write rather than keeping it
    silently (spec 0020 section 4.8).
    """
    items, provenance = build_items(plan=plan, load_map=load_map, source=source, current_revision=current_revision)
    payload = {
        "items": [_item_payload(item) for item in items],
        "op_id": op_id,
    }
    data = await port.call_tool("idea_set_load_effects", payload, CallEffect.WRITE, op_id=op_id)
    revision = data.get("model_revision")
    page = await _read_all_loads(port, plan.connection_id)
    tolerance = readback_tolerance(basis)
    issues = compare_readback(items, page, tolerance_ratio=tolerance, connection_id=plan.connection_id)
    return SetLoadEffectsResult(
        op_id=op_id,
        items=tuple(items),
        read_back=canonical_effects(page),
        issues=tuple(issues),
        tolerance_ratio=tolerance,
        model_revision=revision if isinstance(revision, int) and not isinstance(revision, bool) else None,
        provenance=provenance,
    )


def _item_payload(item: LoadEffectItem) -> dict[str, Any]:
    """One item's wire payload; an integral position goes as a JSON integer (server writes int)."""
    payload = item.model_dump(mode="json", by_alias=True)
    if float(item.position).is_integer():
        payload["position"] = int(item.position)
    return payload


async def _read_all_loads(port: IdeaHostPort, connection_id: str) -> StaticaLoadPage:
    """Every `idea_list_load_effects` page for one connection, merged in page order."""
    merged: list[StaticaLoadEffect] = []
    offset = 0
    total = 0
    while True:
        data = await port.call_tool(
            "idea_list_load_effects",
            {"connection_id": connection_id, "limit": 500, "offset": offset},
            CallEffect.READ,
        )
        page = parse_loads(data)
        merged.extend(page.items)
        total = page.total
        if not page.has_more or len(merged) >= total:
            return StaticaLoadPage(items=merged, total=total, offset=0, limit=max(1, len(merged)), has_more=False)
        offset += page.limit


# --- Joint loads (plan 0020 T7c; spec 0020 AC9, section 4.7) ---


def link_sources(link: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The effective bundle sources of a stored joint link (server `effective_sources` rule).

    A link with `sources` lists each joint's bundle; a single-joint link without `sources`
    resolves to one source carrying the top-level `member_map` and no recorded fingerprint.
    """
    sources = link.get("sources")
    if isinstance(sources, list) and sources:
        return [dict(source) for source in sources if isinstance(source, Mapping)]
    raw_source = link.get("source")
    source: Mapping[str, Any] = raw_source if isinstance(raw_source, Mapping) else {}
    return [
        {
            "bundle_path": "",
            "joint": str(source.get("joint") or "unknown"),
            "member_map": link.get("member_map", []),
            "bundle_sha256": None,
        }
    ]


def verify_bundle_fingerprints(link: Mapping[str, Any], bundle_paths: Sequence[str | Path] = ()) -> None:
    """Refuse a bundle whose SHA-256 differs from the link's recorded fingerprint (AC9).

    Bundles are matched to sources by index (the server's own order); a source without a
    recorded fingerprint has nothing to compare. A mismatch is `CONFLICT` before anything is
    sent - the server records a fresh fingerprint on apply and reports a stale one only in
    `idea_check_model`, so this harness check is the only pre-send guard (B-783).
    """
    from eng_harness.adapters.idea_statica_mcp._session_ops import file_sha256

    for index, source in enumerate(link_sources(link)):
        recorded = source.get("bundle_sha256")
        if not recorded:
            continue
        raw_path = bundle_paths[index] if index < len(bundle_paths) else source.get("bundle_path", "")
        path = Path(str(raw_path))
        if not str(raw_path):
            continue  # no bundle to compare for this source; the server refuses or applies
        actual = file_sha256(path)
        if actual.lower() != str(recorded).lower():
            raise ContractError(
                ErrorCode.CONFLICT,
                f"bundle {path.name} SHA-256 differs from the joint link fingerprint",
                field="bundle_paths",
                received=path.name,
            )


async def get_joint_link(port: IdeaHostPort, connection_id: str) -> dict[str, Any]:
    """The stored joint link of one connection (`idea_get_joint_link` data)."""
    return await port.call_tool("idea_get_joint_link", {"connection_id": connection_id}, CallEffect.READ)


async def apply_joint_loads(
    *,
    port: IdeaHostPort,
    connection_id: str,
    bundle_paths: Sequence[str | Path] | None = None,
    combos: Sequence[str] | None = None,
    member_rules: Sequence[Any] | None = None,
    screening: bool | None = None,
    op_id: str,
) -> dict[str, Any]:
    """Apply linked joint bundle loads (`idea_apply_joint_loads`) with the stored link (AC9).

    The stored link is read first (`idea_get_joint_link`) and every bundle fingerprint is
    verified against it before sending; a mismatch is `CONFLICT` and nothing is sent. With
    no stored link the call is still sent and the server's `NOT_FOUND` names the missing
    link (B-783). A single-joint update against a typical connection is refused by the
    server (`service/member_rules.py` rule, mirrored by the fake).
    """
    link_data = await get_joint_link(port, connection_id)
    link = link_data.get("link")
    if link_data.get("linked") is True and isinstance(link, Mapping):
        verify_bundle_fingerprints(link, tuple(bundle_paths or ()))
    arguments: dict[str, Any] = {"connection_id": connection_id, "op_id": op_id}
    if bundle_paths is not None:
        arguments["bundle_paths"] = [str(path) for path in bundle_paths]
    if combos is not None:
        arguments["combos"] = list(combos)
    if member_rules is not None:
        arguments["member_rules"] = [
            rule.model_dump(mode="json", by_alias=True) if hasattr(rule, "model_dump") else dict(rule)
            for rule in member_rules
        ]
    if screening is not None:
        arguments["screening"] = screening
    return await port.call_tool("idea_apply_joint_loads", arguments, CallEffect.WRITE, op_id=op_id)
