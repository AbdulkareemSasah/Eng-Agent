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


@pytest.mark.parametrize(
    ("field", "value", "source_unit", "target_unit"),
    [
        ("offset_mm", 1.0, "m", "mm"),
        ("area_m2", 2.0, "cm2", "m2"),
        ("volume_m3", 2.0, "cm3", "m3"),
        ("rotation_deg", 1.0, "rad", "deg"),
        ("force_kN", 2.0, "N", "kN"),
        ("moment_kNm", 2.0, "N.m", "kN.m"),
        ("line_load_kN_m", 3.0, "N/m", "kN/m"),
        ("pressure_kPa", 2.0, "Pa", "kPa"),
    ],
)
def test_write_encoding_every_supported_suffix(field: str, value: float, source_unit: str, target_unit: str) -> None:
    """Each suffix maps to its own contract unit; a swapped mapping changes the converted value."""
    from eng_harness.adapters.revit._units_mcp import encode_write_value

    assert encode_write_value(field, value, source_unit) == {field: convert(value, source_unit, target_unit)}


@pytest.mark.parametrize(
    ("field", "source_unit"),
    [
        ("strength_MPa", "MPa"),
        ("mass_kg", "kg"),
        ("weight_kN_m3", "kN/m3"),
    ],
)
def test_write_encoding_each_unsupported_suffix_raises_gap(field: str, source_unit: str) -> None:
    from eng_harness.adapters.revit._units_mcp import encode_write_value

    suffix = field[field.index("_") :]
    with pytest.raises(NotImplementedGap) as raised:
        encode_write_value(field, 1.0, source_unit)
    assert raised.value.code is HarnessCode.NOT_IMPLEMENTED
    expected = f"Revit-MCP write unit mapping is not implemented for suffix {suffix} on field {field!r}"
    assert raised.value.message == expected
    assert raised.value.evidence == ("R-MCP-UNIT-SUFFIX", field)


def test_write_encoding_kn_m3_never_treated_as_m3() -> None:
    """The longest suffix wins: ``_kN_m3`` is unsupported even though it ends with ``_m3``."""
    from eng_harness.adapters.revit._units_mcp import encode_write_value

    for source_unit in ("kN/m3", "m3"):
        with pytest.raises(NotImplementedGap) as raised:
            encode_write_value("weight_kN_m3", 24.0, source_unit)
        assert raised.value.message == (
            "Revit-MCP write unit mapping is not implemented for suffix _kN_m3 on field 'weight_kN_m3'"
        )


@pytest.mark.parametrize("field", ["mm", "_MM", "length_mm_extra", "lengthmm"])
def test_write_encoding_requires_the_exact_suffix(field: str) -> None:
    from eng_harness.adapters.revit._units_mcp import encode_write_value

    with pytest.raises(NotImplementedGap):
        encode_write_value(field, 1.0, "mm")


def test_read_boolean_and_non_numeric_values_are_preserved_not_converted() -> None:
    from eng_harness.adapters.revit._units_mcp import convert_read_fields

    converted, issues = convert_read_fields(
        {"force_kN": True, "label_kN": "heavy", "empty_mm": None, "strength_MPa": "35", "mass_kg": False}
    )
    assert converted["force_kN"] is True
    assert converted["mass_kg"] is False
    assert converted == {
        "force_kN": True,
        "label_kN": "heavy",
        "empty_mm": None,
        "strength_MPa": "35",
        "mass_kg": False,
    }
    assert issues == ()


def test_read_unsupported_zero_and_nested_paths_are_listed() -> None:
    from eng_harness.adapters.revit._units_mcp import convert_read_fields

    converted, issues = convert_read_fields(
        {"mass_kg": 0, "outer": {"density_kN_m3": 1.5}, "rows": [{"strength_MPa": 35}]}
    )
    assert converted == {"outer": {}, "rows": [{}]}
    assert [issue.subject.id for issue in issues] == ["mass_kg", "outer.density_kN_m3", "rows.strength_MPa"]
    assert [issue.code for issue in issues] == ["PARAMETER_UNIT_UNMAPPED"] * 3
    assert issues[0].message == "field 'mass_kg' has no supported Revit-MCP unit suffix; left out of the payload"


def test_read_longest_suffix_wins() -> None:
    """``_kN_m`` is a line load (not a force), ``_kNm`` a moment, and ``_kN_m3`` stays unsupported."""
    from eng_harness.adapters.revit._units_mcp import convert_read_fields

    converted, issues = convert_read_fields(
        {"spring_kN_m": 5.0, "moment_kNm": 6.0, "force_kN": 7.0, "density_kN_m3": 8.0}
    )
    assert converted == {"spring_kN_m": 5.0, "moment_kNm": 6.0, "force_kN": 7.0}
    assert [issue.subject.id for issue in issues] == ["density_kN_m3"]


def test_read_issue_subject_id_truncated_to_200_chars() -> None:
    from eng_harness.adapters.revit._units_mcp import convert_read_fields

    field = "x" * 250 + "_MPa"
    converted, issues = convert_read_fields({field: 35.0})
    assert converted == {}
    assert len(issues) == 1
    assert issues[0].subject.id == field[:200]
    assert len(issues[0].subject.id) == 200
    assert issues[0].message.startswith(f"field {field!r} has no supported")
