"""Step 7 without `saved_file` escalates (plan 0007 T18; spec 0007 AC44).

After an engineer-applied `csi_save_model` the step result is empty (spec 0002 4.5.9: no read-back), so the block must
escalate on both paths that read the snapshot, the empty change set and the apply path, and never raise a `KeyError`,
guess a snapshot or take a second one. The fake ctx answers the calls before step 7 with synthetic results; the
references are synthetic too.
"""

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from eng_contract.refs import Ref

from eng_harness.errors import Escalation
from eng_harness.workflows.model_edit_cycle._change_set import ChangeSetDraft
from eng_harness.workflows.model_edit_cycle._cycle import (
    ApplyInput,
    ChangeSetOutput,
    StateRefs,
    apply_change_set,
)

_STATE_KEYS = ("stories", "frames", "areas", "loads", "restraints", "names")


def _ref(n: int) -> Ref:
    return Ref.model_validate({"$ref": f"res_01KCC{n:021d}"})


class _FakeCtx:
    """Answers steps 3 to 6 with empty or synthetic results and returns a `csi_save_model` result with no
    `saved_file`; `escalate` records the reason and stops the block as the real ctx does."""

    def __init__(self) -> None:
        self.basis = SimpleNamespace(record_ref=lambda: _ref(9))
        self.tools: list[str] = []
        self.escalated: list[str] = []

    async def tool(self, name: str, args: Any, under: Any = None, item: Any = None) -> Any:
        self.tools.append(name)
        if name == "csi_read_model_state":
            summary = {key: f"res_01KCC{i:021d}" for i, key in enumerate(_STATE_KEYS)}
            return SimpleNamespace(ref=_ref(1), summary=summary)
        return SimpleNamespace(ref=_ref(5), summary={})  # csi_save_model: no saved_file

    async def read(self, ref: Ref, pointer: str = "") -> Any:
        return SimpleNamespace(data=[])  # no resolved rows and no changes after the re-read

    async def calc(self, name: str, inputs: Any) -> Any:
        return SimpleNamespace(ref=_ref(3))

    async def approve(self, title: str, shown: Any, kind: Any) -> Any:
        return SimpleNamespace(accepts=lambda item_id: True)

    async def escalate(self, reason: str, evidence: Any) -> None:
        self.escalated.append(reason)
        raise Escalation(reason, evidence=())


def _state() -> StateRefs:
    return StateRefs(**{key: _ref(i) for i, key in enumerate(_STATE_KEYS)}, status=_ref(0))


def test_missing_saved_file_escalates() -> None:
    """AC44: with no `saved_file` in step 7's result, the empty change set and the apply path both escalate with a
    detail naming the missing snapshot; no second save is taken and nothing is guessed."""
    draft = ChangeSetDraft.model_validate(
        {"items": [{"id": "a1", "kind": "frame_section", "frames": ["B1"], "section": "R300x600"}]}
    )
    cases = {
        "empty change set": ApplyInput(model="m", state=_state(), diff=_ref(2), change_set=None),
        "apply": ApplyInput(
            model="m",
            state=_state(),
            diff=_ref(2),
            change_set=ChangeSetOutput(answered=_ref(4), draft=draft, check=_ref(6)),
        ),
    }
    for label, inp in cases.items():
        ctx = _FakeCtx()
        with pytest.raises(Escalation):
            asyncio.run(apply_change_set.fn(ctx, inp))
        assert len(ctx.escalated) == 1, label
        assert "snapshot" in ctx.escalated[0], label
        assert "saved_file" in ctx.escalated[0], label
        assert ctx.tools.count("csi_save_model") == 1, label  # no second save as a guess or a re-take
        assert "csi_assign_frame_section" not in ctx.tools, label  # nothing is written past the missing snapshot
