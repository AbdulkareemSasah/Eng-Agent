"""Revit-MCP suffix conversion (plan 0019 T3; spec 0019 AC7, AC17)."""

import pytest
from eng_contract.units import convert

from eng_harness.errors import HarnessCode, NotImplementedGap


def test_suffix_to_si() -> None:
    from eng_harness.adapters.revit._units_mcp import convert_read_fields

    fields = {
        "length_mm": 12.5,
        "area_m2": 2.0,
        "volume_m3": 3.0,
        "rotation_deg": 90.0,
        "force_kN": 4.0,
        "moment_kNm": 5.0,
        "line_load_kN_m": 6.0,
        "pressure_kPa": 7.0,
    }
    converted, issues = convert_read_fields(fields)

    assert converted == {
        "length_mm": convert(12.5, "mm", "mm"),
        "area_m2": convert(2.0, "m2", "m2"),
        "volume_m3": convert(3.0, "m3", "m3"),
        "rotation_deg": convert(90.0, "deg", "deg"),
        "force_kN": convert(4.0, "kN", "kN"),
        "moment_kNm": convert(5.0, "kN.m", "kN.m"),
        "line_load_kN_m": convert(6.0, "kN/m", "kN/m"),
        "pressure_kPa": convert(7.0, "kPa", "kPa"),
    }
    assert issues == ()


def test_unmapped_suffix_listed() -> None:
    from eng_harness.adapters.revit._units_mcp import convert_read_fields

    converted, issues = convert_read_fields(
        {"strength_MPa": 35.0, "weight_kN_m3": 24.0, "mass_kg": 100.0, "label": "C30"}
    )

    assert converted == {"label": "C30"}
    assert [issue.severity.value for issue in issues] == ["info", "info", "info"]
    assert [issue.code for issue in issues] == [
        "PARAMETER_UNIT_UNMAPPED",
        "PARAMETER_UNIT_UNMAPPED",
        "PARAMETER_UNIT_UNMAPPED",
    ]
    assert [issue.subject.id for issue in issues] == ["strength_MPa", "weight_kN_m3", "mass_kg"]
    assert all("has no supported Revit-MCP unit suffix; left out of the payload" in i.message for i in issues)


def test_read_preserves_nested_non_numeric_and_boolean_values() -> None:
    from eng_harness.adapters.revit._units_mcp import convert_read_fields

    converted, issues = convert_read_fields(
        {"elements": [{"width_mm": 250, "enabled": True, "name": "beam"}], "metadata": None}
    )

    assert converted == {
        "elements": [{"width_mm": convert(250.0, "mm", "mm"), "enabled": True, "name": "beam"}],
        "metadata": None,
    }
    assert issues == ()


def test_write_encoding() -> None:
    from eng_harness.adapters.revit._units_mcp import encode_write_value

    assert encode_write_value("offset_mm", 1.0, "m") == {"offset_mm": convert(1.0, "m", "mm")}

    with pytest.raises(NotImplementedGap) as raised:
        encode_write_value("strength_MPa", 35.0, "MPa")
    assert raised.value.code is HarnessCode.NOT_IMPLEMENTED
    assert raised.value.message == (
        "Revit-MCP write unit mapping is not implemented for suffix _MPa on field 'strength_MPa'"
    )
    assert raised.value.evidence == ("R-MCP-UNIT-SUFFIX", "strength_MPa")


def test_write_rejects_unmapped_suffix_and_converts_each_metric_unit() -> None:
    from eng_harness.adapters.revit._units_mcp import encode_write_value

    assert encode_write_value("moment_kNm", 2.0, "N.m") == {"moment_kNm": convert(2.0, "N.m", "kN.m")}
    assert encode_write_value("line_load_kN_m", 3.0, "N/m") == {"line_load_kN_m": convert(3.0, "N/m", "kN/m")}

    with pytest.raises(NotImplementedGap) as raised:
        encode_write_value("mystery_unmapped", 1.0, "mm")
    assert raised.value.message == "Revit-MCP write unit mapping is not implemented for field 'mystery_unmapped'"
    assert raised.value.evidence == ("R-MCP-UNIT-SUFFIX", "mystery_unmapped")
