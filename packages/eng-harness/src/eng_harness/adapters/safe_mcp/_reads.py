"""SAFE read-table descriptors: sections, materials and soil supports (plan 0017 T4; spec 0017 4.3, AC11, AC12).

Each function maps the documented `data.items` rows of one safe-mcp read reply to its harness kind,
converting the unit-suffixed fields with `eng_contract.units`. Nothing is invented: a slab type with
no neutral form, a concrete row without the strength the server never returns, and a non-area spring
are left out with an `info` issue; a missing or unusable value is `HOST_ERROR` (`UNEXPECTED_REPLY`)
naming the tool. Spring assignments come from the area details, the only reply carrying them.
"""

import math
from collections.abc import Callable
from functools import wraps
from typing import Any, NoReturn

from eng_contract.errors import ContractError, ErrorCode
from eng_contract.issues import ModelIssue, Severity
from eng_contract.kinds.model import (
    AreaSection,
    AreaSectionKind,
    Material,
    Materials,
    MaterialType,
    Sections,
)
from eng_contract.units import convert
from eng_contract.verdicts import Subject, SubjectKind

from eng_harness._kinds import SafeSoilAssignment, SafeSoilProperty, SafeSoilSupports

__all__ = ["materials_from_rows", "sections_from_rows", "soil_supports_from_rows"]

_INFO = Severity.INFO

_SECTIONS_TOOL = "safe_list_area_sections"
_MATERIALS_TOOL = "safe_list_materials"
_SPRINGS_TOOL = "safe_list_spring_properties"
_DETAILS_TOOL = "safe_get_area_details"

_SECTION_KINDS = {"Slab": AreaSectionKind.SLAB, "Wall": AreaSectionKind.WALL, "Deck": AreaSectionKind.DECK}
"""Documented `section_type` values with a neutral form (spec 0017 section 4.3)."""

_MATERIAL_TYPES = {"Concrete": MaterialType.CONCRETE}
"""Server types with a named contract type; every other server type is kind other (spec 0017 AC11)."""


def _bad_reply(field: str, message: str, *, tool: str, received: Any = None) -> NoReturn:
    """Raise `HOST_ERROR` (`UNEXPECTED_REPLY`) for a missing or unusable reply value."""
    raise ContractError(
        ErrorCode.HOST_ERROR,
        message,
        retryable=False,
        host_code="UNEXPECTED_REPLY",
        host_method=tool,
        field=field,
        received=received,
    )


def _mapped[**P, R](*, tool: str) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Make a missing or unusable reply value `UNEXPECTED_REPLY`, never a bare error."""

    def decorate(mapper: Callable[P, R]) -> Callable[P, R]:
        @wraps(mapper)
        def run(*args: P.args, **kwargs: P.kwargs) -> R:
            try:
                return mapper(*args, **kwargs)
            except (KeyError, AttributeError, TypeError, ValueError) as error:
                _bad_reply(
                    "rows", f"{mapper.__name__}: a value of the host reply cannot be mapped ({error})", tool=tool
                )

        return run

    return decorate


def _num(value: object, *, field: str, tool: str) -> float:
    """A host quantity as a finite float: bools and non-numbers are not quantities, never coerced."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        _bad_reply(field, f"{field}: the host value is not a number", tool=tool, received=value)
    if not math.isfinite(value):
        _bad_reply(field, f"{field}: the host value is not finite", tool=tool, received=value)
    return float(value)


def _mm(value: object, *, field: str, tool: str) -> float:
    """Millimetres from the boundary `mm` field."""
    return convert(_num(value, field=field, tool=tool), "mm", "mm")


def _mpa(value: object, *, field: str, tool: str) -> float:
    """Megapascals from the boundary `MPa` field."""
    return convert(_num(value, field=field, tool=tool), "MPa", "MPa")


def _kn_m3(value: object, *, field: str, tool: str) -> float:
    """Unit weights and subgrade moduli from the boundary `kN/m3` field."""
    return convert(_num(value, field=field, tool=tool), "kN/m3", "kN/m3")


def _ratio(value: object, *, field: str, tool: str) -> float:
    """A dimensionless ratio from the boundary ratio field."""
    return convert(_num(value, field=field, tool=tool), "1", "1")


@_mapped(tool=_SECTIONS_TOOL)
def sections_from_rows(rows: list[dict[str, Any]]) -> tuple[Sections, tuple[ModelIssue, ...]]:
    """Area sections to `model.sections/1`.

    Units: thickness in mm. Frame sections are always empty: T4 reads no frame sections.
    Errors: `HOST_ERROR` (`UNEXPECTED_REPLY`) for a missing or unusable value.
    """
    kept: list[AreaSection] = []
    issues: list[ModelIssue] = []
    for row in rows:
        name = row["name"]
        host_type = row["section_type"]
        if host_type not in _SECTION_KINDS:
            issues.append(
                ModelIssue(
                    severity=_INFO,
                    code="SECTION_TYPE_NOT_MAPPED",
                    subject=Subject(kind=SubjectKind.SECTION, id=name),
                    message=f"section {name!r} has type {host_type!r} with no neutral form; left out",
                )
            )
            continue
        kept.append(
            AreaSection(
                name=name,
                material=row["material"],
                kind=_SECTION_KINDS[host_type],
                thickness_mm=_mm(row["thickness_mm"], field="thickness_mm", tool=_SECTIONS_TOOL),
            )
        )
    return Sections(frame_sections=[], area_sections=kept), tuple(issues)


@_mapped(tool=_MATERIALS_TOOL)
def materials_from_rows(rows: list[dict[str, Any]]) -> tuple[Materials, tuple[ModelIssue, ...]]:
    """Materials to `model.materials/1`.

    Units: moduli in MPa, unit weight in kN/m3, ratios dimensionless. Concrete needs an `fc_MPa`
    the server never returns (L5), so concrete rows are left out; zero moduli the host reports as
    0.0 cannot validate and are left out too. Errors: `HOST_ERROR` (`UNEXPECTED_REPLY`) for a
    missing or unusable value.
    """
    kept: list[Material] = []
    issues: list[ModelIssue] = []
    for row in rows:
        name = row["name"]
        host_type = row["material_type"]
        if not isinstance(host_type, str):
            _bad_reply(
                "material_type",
                f"material {name!r}: the host material type is not a string",
                tool=_MATERIALS_TOOL,
                received=host_type,
            )
        if _MATERIAL_TYPES.get(host_type, MaterialType.OTHER) is MaterialType.CONCRETE:
            issues.append(
                ModelIssue(
                    severity=_INFO,
                    code="MATERIAL_VALUE_OMITTED",
                    subject=Subject(kind=SubjectKind.MATERIAL, id=name),
                    message=f"material {name!r} is concrete but the server returns no fc_MPa (L5); left out",
                )
            )
            continue
        modulus = _mpa(row["e_modulus_MPa"], field="e_modulus_MPa", tool=_MATERIALS_TOOL)
        if modulus <= 0.0:
            issues.append(
                ModelIssue(
                    severity=_INFO,
                    code="MATERIAL_VALUE_OMITTED",
                    subject=Subject(kind=SubjectKind.MATERIAL, id=name),
                    message=f"material {name!r} reports zero moduli the host never returned; left out",
                )
            )
            continue
        kept.append(
            Material(
                name=name,
                type=MaterialType.OTHER,
                E_MPa=modulus,
                nu_ratio=_ratio(row["poisson_ratio"], field="poisson_ratio", tool=_MATERIALS_TOOL),
                gamma_kN_m3=_kn_m3(row["unit_weight_kN_m3"], field="unit_weight_kN_m3", tool=_MATERIALS_TOOL),
            )
        )
    return Materials(materials=kept), tuple(issues)


@_mapped(tool=_SPRINGS_TOOL)
def soil_supports_from_rows(
    spring_rows: list[dict[str, Any]],
    area_rows: list[dict[str, Any]],
    area_detail_rows: list[dict[str, Any]],
) -> tuple[SafeSoilSupports, tuple[ModelIssue, ...]]:
    """Area springs and their per-area assignments to `harness.safe_soil_supports/1`.

    Units: stiffnesses in kN/m3. Only area springs fit the kind: point and line springs are left
    out, and `stiffness_option` carries the server spring kind. Assignments come from the area
    details (`spring`, null for none); an area with no detail row is `UNEXPECTED_REPLY`.
    Errors: `HOST_ERROR` (`UNEXPECTED_REPLY`) for a missing or unusable value.
    """
    kept: list[SafeSoilProperty] = []
    issues: list[ModelIssue] = []
    for row in spring_rows:
        name = row["name"]
        kind = row["kind"]
        if kind != "area":
            issues.append(
                ModelIssue(
                    severity=_INFO,
                    code="SPRING_KIND_NOT_MAPPED",
                    subject=Subject(kind=SubjectKind.MODEL, id=name),
                    message=f"spring {name!r} is kind {kind!r} with no soil-support form; left out",
                )
            )
            continue
        stiffness = row["area_stiffness_kN_m3"]
        if not isinstance(stiffness, list) or len(stiffness) != 3:
            _bad_reply(
                "area_stiffness_kN_m3",
                f"spring {name!r}: the host stiffness is not a triple",
                tool=_SPRINGS_TOOL,
                received=stiffness,
            )
        kept.append(
            SafeSoilProperty(
                name=name,
                stiffness_option=kind,
                u1_kn_m3=_kn_m3(stiffness[0], field="area_stiffness_kN_m3", tool=_SPRINGS_TOOL),
                u2_kn_m3=_kn_m3(stiffness[1], field="area_stiffness_kN_m3", tool=_SPRINGS_TOOL),
                u3_kn_m3=_kn_m3(stiffness[2], field="area_stiffness_kN_m3", tool=_SPRINGS_TOOL),
                nonlinear_u3=row["nonlinearity"],
            )
        )
    springs = {detail["name"]: detail["spring"] for detail in area_detail_rows}
    assignments: list[SafeSoilAssignment] = []
    for area in area_rows:
        area_name = area["name"]
        if area_name not in springs:
            _bad_reply("name", f"area {area_name!r} is missing from the host area details", tool=_DETAILS_TOOL)
        assignments.append(SafeSoilAssignment(area=area_name, property=springs[area_name]))
    return SafeSoilSupports(properties=kept, assignments=assignments), tuple(issues)
