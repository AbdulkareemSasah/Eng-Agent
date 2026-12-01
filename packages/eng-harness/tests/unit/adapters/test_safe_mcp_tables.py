"""SAFE read-table descriptors: sections, materials and soil supports (plan 0017 T4; spec 0017 AC11, AC12).

Every row dict below follows the documented safe-mcp reply shapes at the pinned commit
(`AreaSectionItem`, `MaterialItem`, `SpringPropertyItem`, `AreaItem`, `AreaDetailItem`; boundary
units `mm`, `MPa`, `kN/m3`), written fresh from the documented shapes. Three documented gaps shape
these tests (all need local test L5): the server returns no strengths, so concrete rows carry no
`fc_MPa` and are left out; the server has no stiffness option, so `stiffness_option` carries the
spring `kind`; per-area spring assignments come from the area details, not the area list.
"""

from __future__ import annotations

from typing import Any

import pytest
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.issues import Severity
from eng_contract.kinds.model import AreaSectionKind, Materials, MaterialType, Sections
from eng_contract.verdicts import SubjectKind

from eng_harness._kinds import SafeSoilSupports
from eng_harness.adapters.safe_mcp._reads import (
    materials_from_rows,
    sections_from_rows,
    soil_supports_from_rows,
)


def _area_section_rows() -> list[dict[str, Any]]:
    # Documented `safe_list_area_sections` fields; boundary unit mm (server converts from kN_mm_C).
    return [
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
    ]


def _material_rows() -> list[dict[str, Any]]:
    # Documented `safe_list_materials` fields; no strengths at the pinned commit (L5).
    return [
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
    ]


def test_sections_and_materials() -> None:
    """AC11: slab/wall/deck map to their kinds with thickness_mm; concrete without fc is left out."""
    sections, section_issues = sections_from_rows(_area_section_rows())
    assert isinstance(sections, Sections)
    assert sections.frame_sections == []  # T4 reads no frame sections; the state reader adds them in T5
    by_name = {row.name: row for row in sections.area_sections}
    assert set(by_name) == {"S250", "W250", "D200"}
    assert by_name["S250"].kind is AreaSectionKind.SLAB
    assert by_name["W250"].kind is AreaSectionKind.WALL
    assert by_name["D200"].kind is AreaSectionKind.DECK
    assert by_name["S250"].thickness_mm == pytest.approx(250.0)  # boundary mm carried as mm
    assert by_name["S250"].material == "C30"
    assert [(issue.code, issue.subject.id) for issue in section_issues] == [("SECTION_TYPE_NOT_MAPPED", "X1")]
    assert all(issue.severity is Severity.INFO for issue in section_issues)
    assert all(issue.subject.kind is SubjectKind.SECTION for issue in section_issues)

    materials, material_issues = materials_from_rows(_material_rows())
    assert isinstance(materials, Materials)
    by_mat = {row.name: row for row in materials.materials}
    # Non-concrete server types are kind other (spec 0017 AC11); concrete needs fc the server
    # never returns (L5), and zero-modulus rebar cannot validate, so both are left out.
    assert set(by_mat) == {"A992", "ALU1"}
    assert by_mat["A992"].type is MaterialType.OTHER
    assert by_mat["A992"].E_MPa == pytest.approx(200000.0)
    assert by_mat["A992"].gamma_kN_m3 == pytest.approx(77.0)
    assert by_mat["A992"].nu_ratio == pytest.approx(0.3)
    assert by_mat["ALU1"].type is MaterialType.OTHER
    assert {issue.subject.id for issue in material_issues} == {"C30", "S420"}
    assert {issue.code for issue in material_issues} == {"MATERIAL_VALUE_OMITTED"}
    assert all(issue.severity is Severity.INFO for issue in material_issues)
    assert all(issue.subject.kind is SubjectKind.MATERIAL for issue in material_issues)

    with pytest.raises(ContractError) as caught:
        sections_from_rows([{"name": "S250", "section_type": "Slab"}])  # thickness_mm missing
    assert caught.value.detail.code is ErrorCode.HOST_ERROR
    assert caught.value.detail.host_code == "UNEXPECTED_REPLY"
    assert caught.value.detail.host_method == "safe_list_area_sections"
    with pytest.raises(ContractError):
        sections_from_rows(
            [
                {
                    "name": "S250",
                    "section_type": "Slab",
                    "slab_type": "Slab",
                    "shell_type": "ShellThin",
                    "material": "C30",
                    "thickness_mm": 0.0,
                }
            ]
        )
    with pytest.raises(ContractError):
        materials_from_rows([{"name": "C30", "material_type": 5}])  # not a type name
    for bad in (True, "250.0", float("inf")):  # bools, strings and non-finite are not quantities
        with pytest.raises(ContractError):
            sections_from_rows(
                [
                    {
                        "name": "S250",
                        "section_type": "Slab",
                        "slab_type": "Slab",
                        "shell_type": "ShellThin",
                        "material": "C30",
                        "thickness_mm": bad,
                    }
                ]
            )


def _spring_rows() -> list[dict[str, Any]]:
    # Documented `safe_list_spring_properties` fields; stiffnesses in canonical kN/m3, kPa, kN/m, kNm.
    return [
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
    ]


def _area_rows() -> list[dict[str, Any]]:
    # Documented `safe_list_areas` fields; only the name feeds the assignments (the spring lives
    # in the area details).
    return [
        {"name": "A1", "label": "F1", "story": "Base", "points": ["P1", "P2"], "section": "S250"},
        {"name": "A2", "label": "F2", "story": "Base", "points": ["P3", "P4"], "section": "S250"},
    ]


def _area_detail_rows() -> list[dict[str, Any]]:
    # Documented `safe_get_area_details` fields; `spring` is the assignment source (AC12).
    return [
        {"name": "A1", "spring": "SOIL"},
        {"name": "A2", "spring": None},
    ]


def test_soil_supports() -> None:
    """AC12: area springs carry the stiffness triple and nonlinearity; areas map by spring or null."""
    supports, issues = soil_supports_from_rows(_spring_rows(), _area_rows(), _area_detail_rows())
    assert isinstance(supports, SafeSoilSupports)
    assert len(supports.properties) == 1
    prop = supports.properties[0]
    assert prop.name == "SOIL"
    assert prop.stiffness_option == "area"  # the server names the stiffness family, not an option
    assert prop.nonlinear_u3 == "compression_only"
    wire = prop.model_dump(by_alias=True)
    assert wire["u1_kN_m3"] == pytest.approx(2000.0)
    assert wire["u2_kN_m3"] == pytest.approx(2000.0)
    assert wire["u3_kN_m3"] == pytest.approx(20000.0)
    assert {issue.subject.id for issue in issues} == {"LN1", "PT1"}
    assert {issue.code for issue in issues} == {"SPRING_KIND_NOT_MAPPED"}
    assert all(issue.severity is Severity.INFO for issue in issues)
    by_area = {row.area: row.property for row in supports.assignments}
    assert by_area == {"A1": "SOIL", "A2": None}

    with pytest.raises(ContractError) as caught:
        soil_supports_from_rows(_spring_rows(), _area_rows(), [{"name": "A1", "spring": "SOIL"}])
    assert caught.value.detail.code is ErrorCode.HOST_ERROR
    assert caught.value.detail.host_code == "UNEXPECTED_REPLY"
    assert caught.value.detail.host_method == "safe_get_area_details"
    for bad in (None, [2000.0, 20000.0]):  # the host stiffness is always a triple, never absent
        with pytest.raises(ContractError):
            soil_supports_from_rows(
                [
                    {
                        "name": "SOIL",
                        "kind": "area",
                        "nonlinearity": "compression_only",
                        "area_stiffness_kN_m3": bad,
                        "line_stiffness_kPa": None,
                        "point_translation_stiffness_kN_m": None,
                        "point_rotation_stiffness_kNm": None,
                    }
                ],
                _area_rows(),
                _area_detail_rows(),
            )
