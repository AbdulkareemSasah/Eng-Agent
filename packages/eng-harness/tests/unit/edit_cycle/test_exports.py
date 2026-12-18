"""Edit-cycle child block exports and reference input for spec 0013 AC31."""

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

from eng_contract.refs import Ref

from eng_harness.workflows import model_edit_cycle
from eng_harness.workflows.model_edit_cycle._cycle import ApplyInput, DesignRun, SummarizeInput
from eng_harness.workflows.model_edit_cycle._points import AnalysisAction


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


def test_run_and_summarize_defaults_to_engineer_turn() -> None:
    """Spec 0013 Q18 keeps step 15 enabled for existing callers."""
    assert SummarizeInput.model_fields["engineer_turn"].default is True


def test_run_and_summarize_without_engineer_turn() -> None:
    """Spec 0013 Q18 preserves D-3 and both summaries while omitting step 15."""
    state_ref = Ref.model_validate({"$ref": "res_01KCC000000000000000000061"})
    analysis_ref = Ref.model_validate({"$ref": "res_01KCC000000000000000000062"})
    design_ref = Ref.model_validate({"$ref": "res_01KCC000000000000000000063"})
    state_refs = ("stories", "frames", "areas", "loads", "restraints", "names")
    inp = SummarizeInput.model_validate(
        {
            "model": "m1",
            "state": dict.fromkeys(("status", *state_refs), state_ref),
            "diff": state_ref,
            "readback": None,
            "engineer_turn": False,
        }
    )
    ctx = SimpleNamespace(
        basis=SimpleNamespace(choice=lambda *_: DesignRun.STEEL, record_ref=lambda: state_ref),
        tool=AsyncMock(return_value=SimpleNamespace(ref=state_ref, summary=dict.fromkeys(state_refs, state_ref.ref))),
        parallel=asyncio.gather,
        calc=AsyncMock(
            side_effect=[
                SimpleNamespace(ref=analysis_ref),
                SimpleNamespace(ref=state_ref),
                SimpleNamespace(ref=design_ref),
            ]
        ),
        read=AsyncMock(side_effect=[SimpleNamespace(data=data) for data in ((), (), False, False)]),
        decide=AsyncMock(return_value=SimpleNamespace(choice=AnalysisAction.CONTINUE)),
    )

    result = asyncio.run(model_edit_cycle.run_and_summarize.fn(ctx, inp))

    assert result.analysis == analysis_ref
    assert result.designs == (("steel", design_ref),)
    assert result.turn is None
    assert [call.args[0] for call in ctx.decide.await_args_list] == ["edit_cycle_analysis_messages"]
