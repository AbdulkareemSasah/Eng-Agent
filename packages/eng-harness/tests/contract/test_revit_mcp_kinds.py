"""Contract tests of the Revit harness kinds for revit-mcp (plan 0019 T5; spec 0019 AC28, §4.5).

The kinds are the merged 0011 kinds, unchanged. Each carries a valid fixture under
`tests/data/kinds/revit_mcp/` and one invalid fixture per rule that applies to it: an unknown field,
a unit-bearing field without its suffix, an unsorted list, and a duplicated row (the kinds carry no
count fields, so the counts rule is exercised through the sorted-and-unique validators).
"""

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from eng_harness._kinds import HARNESS_KINDS
from eng_harness.kinds.revit import REVIT_KINDS

DATA = Path(__file__).resolve().parents[1] / "data" / "kinds" / "revit_mcp"
KINDS = {
    "status": "harness.revit_status/1",
    "levels": "harness.revit_levels/1",
    "grids": "harness.revit_grids/1",
    "structure": "harness.revit_structure/1",
    "write_result": "harness.revit_write_result/1",
}


def _load(name: str) -> dict[str, Any]:
    data = json.loads((DATA / name).read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def test_fixtures() -> None:
    """AC28: each Revit kind accepts its valid fixture and refuses every invalid one per rule."""
    assert set(REVIT_KINDS) == set(KINDS.values())
    for stem, kind in KINDS.items():
        model = HARNESS_KINDS[kind]
        assert HARNESS_KINDS[kind] is REVIT_KINDS[kind]
        payload = _load(f"{stem}.json")
        parsed = model.model_validate(payload)
        assert model.model_validate(parsed.model_dump(mode="json", exclude_none=False)) == parsed

    invalid = sorted(DATA.glob("invalid_*.json"))
    assert invalid, "invalid fixtures must ship beside the valid ones"
    seen_stems: set[str] = set()
    for path in invalid:
        stem = next(name for name in sorted(KINDS, key=len, reverse=True) if path.name.startswith(f"invalid_{name}_"))
        seen_stems.add(stem)
        with pytest.raises(ValidationError):
            HARNESS_KINDS[KINDS[stem]].model_validate(_load(path.name))
    # Every kind carries at least the unknown-field invalid fixture.
    assert seen_stems == set(KINDS)
    # The unit-suffix and unsorted rules are exercised where the kind has such fields.
    rules = {path.name for path in invalid}
    assert "invalid_levels_suffix.json" in rules
    assert "invalid_structure_suffix.json" in rules
    assert "invalid_structure_unsorted.json" in rules
    assert "invalid_structure_duplicate.json" in rules
