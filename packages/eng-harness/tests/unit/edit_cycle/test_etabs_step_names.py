"""Steps 11 to 13 on etabs-mcp (plan 0016 T11; spec 0016 Q9, AC25, §4.10).

The stub ctx answers with synthetic results; the block must call the map's etabs-mcp names in
order and read the step 13 combinations from `model.load_set/1` (no name-lists kind is stored
on etabs-mcp runs). Imports are inside the test, so a missing module fails the test and not
the collection.
"""

import asyncio
from types import SimpleNamespace
from typing import Any

from eng_contract.refs import Ref


def test_etabs_run_and_summarize_names_and_combos() -> None:
    """AC25: steps 11 to 13 call the etabs-mcp names with the combinations of `model.load_set/1`."""
    from eng_harness.workflows.model_edit_cycle._cycle import DesignRun, SummarizeInput, run_and_summarize
    from eng_harness.workflows.model_edit_cycle._points import AnalysisAction, TurnAction

    state_ref = Ref.model_validate({"$ref": "res_01KCC000000000000000000061"})
    analysis_ref = Ref.model_validate({"$ref": "res_01KCC000000000000000000062"})
    design_ref = Ref.model_validate({"$ref": "res_01KCC000000000000000000063"})
    keys = ("status", "stories", "frames", "areas", "loads", "restraints", "names")
    inp = SummarizeInput.model_validate(
        {
            "model": "m1",
            "state": dict.fromkeys(keys, state_ref),
            "diff": state_ref,
            "readback": None,
            "adapter": "etabs-mcp",
        }
    )
    calls: list[tuple[str, dict[str, Any]]] = []

    async def tool(name: str, args: Any = None, **kwargs: Any) -> Any:
        calls.append((name, dict(args or {})))
        if name == "etabs_read_model_state":
            parts = ("stories", "frames", "areas", "loads", "restraints")
            return SimpleNamespace(ref=state_ref, summary=dict.fromkeys(parts, state_ref.ref))
        return SimpleNamespace(ref=state_ref, summary={})

    async def read(ref: Ref, pointer: str = "") -> Any:
        if pointer == "/combinations":
            return SimpleNamespace(data=[{"name": "C1"}, {"name": "C2"}])
        if pointer == "/status":
            return SimpleNamespace(data="PASS")
        return SimpleNamespace(data=[])

    from unittest.mock import AsyncMock

    ctx = SimpleNamespace(
        basis=SimpleNamespace(choice=lambda *_: DesignRun.STEEL, record_ref=lambda: state_ref),
        tool=tool,
        parallel=asyncio.gather,
        calc=AsyncMock(
            side_effect=[
                SimpleNamespace(ref=analysis_ref),
                SimpleNamespace(ref=state_ref),
                SimpleNamespace(ref=design_ref),
            ]
        ),
        read=read,
        decide=AsyncMock(
            side_effect=[
                SimpleNamespace(choice=AnalysisAction.CONTINUE),
                SimpleNamespace(choice=TurnAction.ACCEPT),
            ]
        ),
    )

    result = asyncio.run(run_and_summarize.fn(ctx, inp))

    assert [name for name, _ in calls] == [
        "etabs_run_analysis",
        "etabs_run_design",
        "etabs_read_analysis_messages",
        "etabs_get_story_drifts",
        "etabs_get_design_results",
        "etabs_read_model_state",
    ]
    assert calls[0][1] == {"model": "m1"}
    assert calls[1][1] == {"model": "m1", "kind": "steel"}
    assert calls[3][1] == {"model": "m1", "cases": [], "combos": ["C1", "C2"]}
    assert calls[4][1] == {"model": "m1", "kind": "steel"}
    assert result.designs == (("steel", design_ref),)
    assert result.turn == TurnAction.ACCEPT
