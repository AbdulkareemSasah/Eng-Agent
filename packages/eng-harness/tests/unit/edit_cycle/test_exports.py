"""Edit-cycle child block exports and reference input for spec 0013 AC31."""

from typing import Any

from eng_contract.refs import Ref

from eng_harness.workflows import model_edit_cycle
from eng_harness.workflows.model_edit_cycle._cycle import ApplyInput


def test_child_blocks_exported() -> None:
    """AC31: the reusable child blocks are exported and apply_change_set accepts a reference."""
    assert {"read_state", "apply_change_set", "run_and_summarize", "finish"} <= set(model_edit_cycle.__all__)

    change_set = Ref.model_validate({"$ref": "res_01KCC000000000000000000061"})
    applied = ApplyInput.model_validate(
        {
            "model": "m1",
            "state": dict.fromkeys(
                ("status", "stories", "frames", "areas", "loads", "restraints", "names"), change_set
            ),
            "diff": change_set,
            "change_set": change_set,
        }
    )
    applied_body: Any = applied
    assert applied_body.change_set == change_set
