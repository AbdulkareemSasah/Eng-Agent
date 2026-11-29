"""Generated change-set input for spec 0013 AC31 and plan 0013 T10."""

import copy
import json
from pathlib import Path
from typing import Any

from eng_contract.refs import parse_ref

from eng_harness.calc import InputMeta, RefMeta, TraceBuilder
from eng_harness.calcs.edit_cycle.change_set_check import CheckInput, change_set_check


def test_accepts_generated_set() -> None:
    """AC31/Q4: version 2 checks a generated change-set record like an answer and records its source."""
    case_path = Path(__file__).resolve().parents[2] / "data" / "golden" / "edit_cycle" / "check-resolve-select.json"
    case = json.loads(case_path.read_text(encoding="utf-8"))
    raw = copy.deepcopy(case["input"])
    raw["change_set"] = {
        "source": "harness.column_change_set",
        "items": [{"id": "c1", "kind": "frame_section", "frames": ["C1"], "section": "C400"}],
        "issues": [],
    }
    kinds = {
        "change_set": "harness.generated_change_set/1",
        "frames": "model.frame_placements/1",
        "areas": "model.area_placements/1",
        "sections": "model.sections/1",
        "restraints": "model.joint_restraints/1",
        "names": "harness.csi_name_lists/1",
        "diff": "harness.model_diff/1",
        "basis": "basis.design_basis/1",
    }
    meta = InputMeta(
        refs={
            name: RefMeta(
                result_id=parse_ref(result_id)[0],
                ref=result_id,
                kind=kinds[name],
                complete=True,
                model_id=None,
                model_revision=None,
                parents=(),
                producer_tool="fixture_tool",
            )
            for name, result_id in case["refs"].items()
        }
    )

    result = change_set_check(CheckInput.model_validate(raw), meta, TraceBuilder())

    result_body: Any = result
    assert result_body.status == "PASS"
