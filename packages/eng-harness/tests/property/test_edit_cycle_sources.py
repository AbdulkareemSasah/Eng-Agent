"""A3 over generated change sets (plan 0007 T11; spec 0007 AC25, generated part).

Each example runs the shipped workflow over the synthetic CSI fake with a generated change set and audits its journal
with the engineering parameter names of the CSI adapter (spec AC35). Synthetic values only.
"""

import tempfile
from pathlib import Path
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import JsonValue
from workflow.edit_cycle.conftest import (
    ITEM_AREA,
    ITEM_LOAD,
    ITEM_SECTION,
    build_stand,
    cycle_responder,
    seed_clean,
    shipped_cycle,
)

from eng_harness.adapters.csi._tools import engineering_params
from eng_harness.engine import RunStatus
from eng_harness.journal import JournalReader
from eng_harness.report._edit_cycle import audit_value_sources


@st.composite
def _change_sets(draw: st.DrawFn) -> dict[str, JsonValue]:
    load: dict[str, Any] = {**ITEM_LOAD, "w": {"source": "input", "value": draw(st.integers(1, 90)), "unit": "kN/m"}}
    items: list[JsonValue] = draw(st.permutations([ITEM_SECTION, load, ITEM_AREA]))
    return {"change_set": {"items": items[: draw(st.integers(1, 3))]}}


@settings(max_examples=5, deadline=None)
@given(change_set=_change_sets())
def test_generated_change_sets_all_sourced(change_set: dict[str, JsonValue]) -> None:
    """AC25: no write step of a generated change set holds a literal at an engineering parameter."""
    with tempfile.TemporaryDirectory() as folder:
        stand = build_stand(Path(folder))
        seed_clean(stand)
        outcome = stand.play(shipped_cycle(), cycle_responder(change_set=change_set), workflow="model_edit_cycle")
        assert outcome.status is RunStatus.COMPLETED, outcome
        reader = JournalReader(stand.run_dir)
        try:
            assert audit_value_sources(reader, stand.store, engineering_params()) == []
            assert any(s.effect == "write" for s in stand.steps("tool"))
        finally:
            reader.close()
