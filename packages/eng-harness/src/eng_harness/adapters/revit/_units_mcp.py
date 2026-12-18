"""Suffix based Revit-MCP units (plan 0019 T3; spec 0019 §§4.6, AC7, AC17)."""

from collections.abc import Mapping
from typing import Any

from eng_contract.issues import ModelIssue, Severity
from eng_contract.units import convert
from eng_contract.verdicts import Subject, SubjectKind

from eng_harness.errors import NotImplementedGap

__all__ = ["convert_read_fields", "encode_write_value"]

# Contract symbols are used verbatim; the contract spells moment ``kN.m`` (not ``kN·m``).
_UNIT_BY_SUFFIX = {
    "_kN_m": "kN/m",
    "_kNm": "kN.m",
    "_kPa": "kPa",
    "_mm": "mm",
    "_m2": "m2",
    "_m3": "m3",
    "_deg": "deg",
    "_kN": "kN",
}
_UNSUPPORTED_SUFFIXES = ("_kN_m3", "_MPa", "_kg")
_SORTED_SUFFIXES = tuple(sorted(_UNIT_BY_SUFFIX, key=len, reverse=True))
_GAP_ID = "R-MCP-UNIT-SUFFIX"


def _unit_for_field(name: str) -> str | None:
    for suffix in _SORTED_SUFFIXES:
        if name.endswith(suffix):
            return _UNIT_BY_SUFFIX[suffix]
    return None


def _is_unsupported(name: str) -> bool:
    return any(name.endswith(suffix) for suffix in _UNSUPPORTED_SUFFIXES)


def _issue(field: str) -> ModelIssue:
    return ModelIssue(
        severity=Severity.INFO,
        code="PARAMETER_UNIT_UNMAPPED",
        subject=Subject(kind=SubjectKind.MODEL, id=field[:200] or "unknown"),
        message=f"field {field!r} has no supported Revit-MCP unit suffix; left out of the payload",
    )


def _convert_tree(value: object, prefix: str, issues: list[ModelIssue]) -> object:
    if isinstance(value, Mapping):
        result: dict[str, object] = {}
        for name, item in value.items():
            field = f"{prefix}.{name}" if prefix else str(name)
            unit = _unit_for_field(str(name))
            if _is_unsupported(str(name)) and isinstance(item, int | float) and not isinstance(item, bool):
                issues.append(_issue(field))
            elif unit is not None and isinstance(item, int | float) and not isinstance(item, bool):
                result[str(name)] = convert(float(item), unit, unit)
            else:
                result[str(name)] = _convert_tree(item, field, issues)
        return result
    if isinstance(value, list):
        return [_convert_tree(item, prefix, issues) for item in value]
    return value


def convert_read_fields(fields: Mapping[str, Any]) -> tuple[dict[str, Any], tuple[ModelIssue, ...]]:
    """Convert supported numeric suffix fields to contract SI units; omit unsupported unit fields."""
    issues: list[ModelIssue] = []
    converted = _convert_tree(fields, "", issues)
    if not isinstance(converted, dict):
        raise TypeError("fields must be a mapping")
    return converted, tuple(issues)


def encode_write_value(field: str, value: float, source_unit: str) -> dict[str, float]:
    """Convert one write value from the caller's unit to the supported metric suffix unit."""
    # An unsupported suffix wins over a shorter supported one it ends with
    # (``_kN_m3`` over ``_m3``), as on the read path.
    suffix = next((item for item in _UNSUPPORTED_SUFFIXES if field.endswith(item)), None)
    unit = _unit_for_field(field)
    if suffix is not None or unit is None:
        detail = f"suffix {suffix} on field {field!r}" if suffix else f"field {field!r}"
        raise NotImplementedGap(
            f"Revit-MCP write unit mapping is not implemented for {detail}", evidence=(_GAP_ID, field)
        )
    return {field: convert(value, source_unit, unit)}
