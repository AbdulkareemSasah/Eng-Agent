"""The A7 prompt count over the shipped workflow's scenarios (plan 0007 T11; spec 0007 AC26, section 4.9).

Normal paths in `work_on_copy`, the fake returning no analysis messages and drifts under the limit: at most one counted
request per cycle. Synthetic model and basis values only.
"""

from pathlib import Path
from typing import Any

from pydantic import JsonValue

from eng_harness.engine import RunStatus
from eng_harness.journal import JournalReader
from eng_harness.ports import ApprovalRequest, InputRequest
from eng_harness.report._edit_cycle import PromptCount, count_prompts

from .conftest import (
    ITEM_LOAD,
    ITEM_SECTION,
    Stand,
    build_stand,
    cycle_responder,
    seed_clean,
    shipped_cycle,
    unlock,
)


def _counts(stand: Stand, responder: Any) -> tuple[PromptCount, ...]:
    outcome = stand.play(shipped_cycle(), responder, workflow="model_edit_cycle")
    assert outcome.status is RunStatus.COMPLETED, outcome
    reader = JournalReader(stand.run_dir)
    try:
        return count_prompts(reader)
    finally:
        reader.close()


def test_scenarios_within_one_prompt(tmp_path: Path) -> None:
    """AC26: a clean accept, an approval with a rejected item and `more_edits` then accept each count at most one
    request per cycle."""

    def reject_one(stand: Stand, shown: ApprovalRequest) -> Any:
        rejected = ("a1",) if shown.kind == "change_set" else ()
        return stand.approve(shown, rejected=rejected)

    def more_then_accept(stand: Stand, shown: InputRequest, n: int) -> Any:
        unlock(stand)
        return stand.choose(shown, "more_edits" if n == 1 else "accept")

    both: dict[str, JsonValue] = {"change_set": {"items": [ITEM_SECTION, ITEM_LOAD]}}
    scenarios: dict[str, Any] = {
        "accept": cycle_responder(),
        "rejected_item": cycle_responder(change_set=both, on_approval=reject_one),
        "more_edits": cycle_responder(on_turn=more_then_accept),
    }
    cycles = {"accept": 1, "rejected_item": 1, "more_edits": 2}
    for name, responder in scenarios.items():
        stand = build_stand(tmp_path / name)
        seed_clean(stand)
        counts = _counts(stand, responder)
        assert len(counts) == cycles[name], name
        assert all(c.count <= 1 for c in counts), (name, counts)
