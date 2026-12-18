"""Revit-MCP state fingerprint properties (plan 0019 T6; spec 0019 AC9, §4.9).

The fingerprint is over the read set (mapped parameter values, locations, levels, grids, types,
section types, worksets), order-independent by `unique_id`/`element_id`, edit-sensitive, and
excludes the file save time.
"""

from __future__ import annotations

import copy
from typing import Any

from hypothesis import assume, given, settings
from hypothesis import strategies as st

_coord = st.floats(min_value=-1e6, max_value=1e6, allow_nan=False, allow_infinity=False).map(lambda v: v + 0.0)
_label = st.text("ABCDEFGHJ0123456789", min_size=1, max_size=4)


@st.composite
def _element_row(draw: st.DrawFn) -> dict[str, Any]:
    """One element slice of the MCP fingerprint read set (spec 0019 §4.9)."""
    uid = draw(_label) + draw(_label)
    return {
        "unique_id": uid,
        "element_id": draw(st.integers(1, 10_000)),
        "category": draw(st.sampled_from(["column", "framing"])),
        "family": draw(_label),
        "type_id": draw(st.integers(1, 10_000)),
        "type_name": draw(_label),
        "level_id": draw(st.integers(1, 100)),
        "level_name": draw(_label),
        "location": {
            "kind": draw(st.sampled_from(["point", "curve"])),
            "i": {"x_mm": draw(_coord), "y_mm": draw(_coord), "z_mm": draw(_coord)},
            "j": {"x_mm": draw(_coord), "y_mm": draw(_coord), "z_mm": draw(_coord)},
            "rotation_deg": draw(_coord),
        },
        "parameters": {
            "section_b": {"value": draw(_coord), "unit": "mm"},
            "rotation": {"value": draw(_coord), "unit": "deg"},
        },
    }


@st.composite
def _type_row(draw: st.DrawFn) -> dict[str, Any]:
    return {
        "type_id": draw(st.integers(1, 10_000)),
        "family": draw(_label),
        "name": draw(_label),
        "instance_ids": [],
        "parameters": {"section_b": {"value": draw(_coord), "unit": "mm"}},
    }


@st.composite
def revit_mcp_read_sets(draw: st.DrawFn) -> dict[str, Any]:
    """Synthetic read set for the Revit-MCP fingerprint (no project value; no save time or revision)."""
    return {
        "levels": draw(
            st.lists(
                st.fixed_dictionaries(
                    {
                        "unique_id": st.text("L", min_size=1, max_size=3),
                        "element_id": st.integers(1, 10_000),
                        "name": _label,
                        "elevation_mm": _coord,
                    }
                ),
                min_size=1,
                max_size=3,
                unique_by=lambda row: row["element_id"],
            )
        ),
        "grids": draw(
            st.lists(
                st.fixed_dictionaries(
                    {
                        "unique_id": st.text("G", min_size=1, max_size=3),
                        "element_id": st.integers(1, 10_000),
                        "name": _label,
                    }
                ),
                min_size=1,
                max_size=3,
                unique_by=lambda row: row["element_id"],
            )
        ),
        "elements": draw(st.lists(_element_row(), min_size=1, max_size=4, unique_by=lambda row: row["unique_id"])),
        "types": draw(st.lists(_type_row(), min_size=1, max_size=3, unique_by=lambda row: row["type_id"])),
        "section_types": draw(
            st.lists(
                st.fixed_dictionaries(
                    {
                        "unique_id": st.text("T", min_size=1, max_size=3),
                        "element_id": st.integers(1, 10_000),
                        "family": _label,
                        "name": _label,
                        "shape": st.sampled_from(["rectangular", "round"]),
                        "dimensions": st.dictionaries(
                            st.sampled_from(["b_mm", "d_mm"]), _coord, min_size=1, max_size=2
                        ),
                    }
                ),
                min_size=0,
                max_size=3,
                unique_by=lambda row: row["unique_id"],
            )
        ),
        "worksets": draw(
            st.lists(
                st.fixed_dictionaries(
                    {"name": _label, "kind": st.sampled_from(["shared", "user"]), "id": st.integers(1, 100)}
                ),
                min_size=0,
                max_size=3,
                unique_by=lambda row: row["id"],
            )
        ),
    }


def _mixed(data: st.DataObject, value: Any) -> Any:
    """Reorder object keys and lists of objects; keep list-of-number order."""
    if isinstance(value, dict):
        return {k: _mixed(data, v) for k, v in data.draw(st.permutations(list(value.items())))}
    if isinstance(value, list):
        items = [_mixed(data, item) for item in value]
        if items and all(isinstance(item, dict) for item in items):
            return list(data.draw(st.permutations(items)))
        return items
    return value


EDITS = (
    "type_name",
    "parameter",
    "location",
    "level_elevation",
    "grid_name",
    "section_dimension",
    "add_element",
    "drop_element",
)


@settings(derandomize=True, max_examples=80, deadline=None)
@given(revit_mcp_read_sets(), st.sampled_from(EDITS), st.data())
def test_order_independent_and_edit_sensitive(read: dict[str, Any], edit: str, data: st.DataObject) -> None:
    """AC9: same fingerprint under any element order; any read-set edit changes it; save time excluded."""
    from eng_harness.adapters.revit._state_mcp import fingerprint

    base = fingerprint(read)
    assert len(base) == 64
    assert fingerprint(_mixed(data, read)) == base

    with_noise = copy.deepcopy(read)
    with_noise["save_time"] = "2026-01-01T00:00:00Z"
    assert fingerprint(with_noise) == base

    changed = copy.deepcopy(read)
    if edit == "type_name":
        changed["elements"][0]["type_name"] += "x"
    elif edit == "parameter":
        row = changed["elements"][0]["parameters"]["section_b"]
        row["value"] = data.draw(_coord.filter(lambda v: v != row["value"]))
    elif edit == "location":
        point = changed["elements"][0]["location"]["i"]
        key = data.draw(st.sampled_from(["x_mm", "y_mm", "z_mm"]))
        point[key] = data.draw(_coord.filter(lambda v: v != point[key]))
    elif edit == "level_elevation":
        level = changed["levels"][0]
        level["elevation_mm"] = data.draw(_coord.filter(lambda v: v != level["elevation_mm"]))
    elif edit == "grid_name":
        changed["grids"][0]["name"] += "x"
    elif edit == "section_dimension":
        assume(changed["section_types"])
        dims = changed["section_types"][0]["dimensions"]
        key = next(iter(dims))
        dims[key] = data.draw(_coord.filter(lambda v: v != dims[key]))
    elif edit == "add_element":
        extra = data.draw(_element_row())
        assume(extra["unique_id"] not in {row["unique_id"] for row in changed["elements"]})
        changed["elements"].append(extra)
    else:
        assume(len(changed["elements"]) > 1)
        changed["elements"].pop()
    assert fingerprint(changed) != base
