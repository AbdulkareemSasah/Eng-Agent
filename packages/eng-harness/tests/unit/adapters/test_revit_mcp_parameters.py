"""Revit-MCP typed parameter references and the family role map (plan 0019 T5; spec 0019 AC16, AC28, §4.8)."""

from typing import Any

import pytest
from eng_contract.errors import ContractError, ErrorCode, WarningCode

from eng_harness.adapters.revit._parameters_mcp import (
    match_role_parameter,
    parameter_ref_for_role,
    resolve_parameter_ref,
    typed_parameter_ref,
)
from eng_harness.servers import ConfigError

_FAMILY = "Concrete-Rectangular-Column"


def _role_map() -> dict[str, dict[str, dict[str, object]]]:
    return {
        _FAMILY: {
            "section_b": {
                "name": "b",
                "guid": None,
                "builtin": "STRUCTURAL_SECTION_COMMON_WIDTH",
                "status": "reference",
            },
            "section_h": {
                "name": "h",
                "guid": "11111111-1111-1111-1111-111111111111",
                "builtin": None,
                "status": "candidate",
            },
            "rotation": {"name": "Cross-Section Rotation", "guid": None, "builtin": None, "status": "candidate"},
            "material": {"name": "Material", "guid": None, "builtin": None, "status": "reference"},
        }
    }


def _param(name: str, value: Any = 400.0, **extra: Any) -> dict[str, Any]:
    record: dict[str, Any] = {"key": name, "name": name, "storage": "double", "value": value, "unit": "mm"}
    record.update(extra)
    return record


def test_role_map_rules() -> None:
    """AC16/AC28: the 0011 role-map load rules hold for revit-mcp; typed refs resolve per §4.8."""
    from eng_harness.adapters.revit._parameters import ROLE_NAMES, load_role_map

    assert ROLE_NAMES == ("section_b", "section_h", "section_D", "material", "rotation", "etabs_link")
    loaded = load_role_map(_role_map())
    roles = loaded[_FAMILY]
    # A role becomes a typed reference: builtin when set, guid when set, else the display name.
    assert parameter_ref_for_role(roles["section_b"]) == {"builtin": "STRUCTURAL_SECTION_COMMON_WIDTH"}
    assert parameter_ref_for_role(roles["section_h"]) == {"guid": "11111111-1111-1111-1111-111111111111"}
    assert parameter_ref_for_role(roles["rotation"]) == {"name": "Cross-Section Rotation"}
    assert roles["section_h"].status == "candidate"
    assert roles["material"].status == "reference"

    # Load-time rules (spec 0011 AC33, reused unchanged).
    with pytest.raises(ConfigError, match="name"):
        load_role_map({_FAMILY: {"section_b": {"guid": None, "builtin": None, "status": "candidate"}}})
    with pytest.raises(ConfigError, match="status"):
        load_role_map({_FAMILY: {"section_b": {"name": "b", "guid": None, "builtin": None, "status": "approved"}}})
    with pytest.raises(ConfigError, match="unknown parameter role"):
        load_role_map({_FAMILY: {"not_a_role": {"name": "x", "guid": None, "builtin": None, "status": "candidate"}}})
    shared = "22222222-2222-2222-2222-222222222222"
    with pytest.raises(ConfigError, match="GUID"):
        load_role_map(
            {
                _FAMILY: {
                    "section_b": {"name": "b", "guid": shared, "builtin": None, "status": "candidate"},
                    "section_h": {"name": "h", "guid": shared, "builtin": None, "status": "candidate"},
                }
            }
        )

    # guid / builtin references resolve directly, with no target check and no warning.
    for ref in ({"guid": "11111111-1111-1111-1111-111111111111"}, {"builtin": "STRUCTURAL_SECTION_COMMON_WIDTH"}):
        resolved = resolve_parameter_ref(ref, [])
        assert resolved.ref == ref
        assert resolved.warning is None
        assert resolved.matched == ()

    # A name reference matching exactly one writable parameter on each target resolves, with a warning.
    targets = [
        [_param("b"), _param("Cross-Section Rotation", 0.0, unit="deg")],
        [_param("b"), _param("h")],
    ]
    resolved = resolve_parameter_ref({"name": "b"}, targets)
    assert resolved.ref == {"name": "b"}
    assert [record["name"] for record in resolved.matched] == ["b", "b"]
    assert resolved.warning is not None
    assert resolved.warning.code is WarningCode.HOST_WARNING
    assert resolved.warning.field == "parameter"
    assert "UI language" in resolved.warning.message

    # Zero matches on a target, several matches, and a read-only match are INVALID_ARGUMENT (field: parameter).
    refused_cases: list[tuple[list[list[dict[str, Any]]], str]] = [
        ([[_param("h")]], "matches no parameter"),
        ([[_param("b"), _param("b")]], "matches 2 parameters"),
        ([[_param("b", is_read_only=True)]], "read-only"),
        ([[_param("b", is_writable=False)]], "read-only"),
    ]
    for case_targets, fragment in refused_cases:
        with pytest.raises(ContractError, match=fragment) as refused:
            resolve_parameter_ref({"name": "b"}, case_targets)
        assert refused.value.detail.code is ErrorCode.INVALID_ARGUMENT
        assert refused.value.detail.field == "parameter"

    # Malformed references are INVALID_ARGUMENT (field: parameter) before any resolution.
    for bad in ({"name": "b", "guid": "g"}, {"element_id": 1}, {"name": ""}, {"name": 3}, "b", {}):
        with pytest.raises(ContractError) as refused:
            typed_parameter_ref(bad)
        assert refused.value.detail.code is ErrorCode.INVALID_ARGUMENT
        assert refused.value.detail.field == "parameter"

    # Role matching on a read: by builtin/guid id fields, else by unique display name; else unmapped (None).
    params = [
        _param("Width", builtin="STRUCTURAL_SECTION_COMMON_WIDTH"),
        _param("h", guid="11111111-1111-1111-1111-111111111111"),
        _param("Cross-Section Rotation", 0.0, unit="deg"),
    ]
    assert match_role_parameter(roles["section_b"], params) is params[0]
    assert match_role_parameter(roles["section_h"], params) is params[1]
    assert match_role_parameter(roles["rotation"], params) is params[2]
    assert match_role_parameter(roles["material"], params) is None
    assert match_role_parameter(roles["rotation"], [_param("x"), _param("x")]) is None
