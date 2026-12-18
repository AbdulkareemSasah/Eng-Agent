"""Kill the cycle at each write step and resume through reconcile (plan 0022 T4; spec 0022 AC8).

The fake crashes mid-call (`crash_during_call`, persisted model and journal): the write raises
`TIMEOUT_UNKNOWN_OUTCOME`, so the `pytest.raises` sits inside the manager block. The next call restarts only the
lost role against the persisted snapshot; the reconcile of the cut `op_id` answers never-applied, the write is sent
once more, and its reconcile answers applied with the report as evidence. The adapter import is at the top so a
missing module fails the test.
"""

import json
from pathlib import Path
from typing import Any, cast

import anyio
import pytest
from eng_contract.errors import ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.store import ResultStore
from workflow.adapters.test_generic_port import Rig, _config, _open

from eng_harness.errors import ToolFailed
from eng_harness.ports import Reconciliation
from eng_harness.servers import CallEffect, ServerManager

_CUTS = ("test_add_entities", "test_import_drawing")


def _persisted_control(tmp_path: Path) -> Path:
    """A control file whose fake persists its model and journal for crash-matrix restarts."""
    path = tmp_path / "resume-control.json"
    path.write_text(json.dumps({"faults": [], "seed": {}, "persist_model": True}))
    return path


def _arm(control: Path, fault: str, tool: str) -> None:
    """Arm one fake fault, keeping the persisted model (tests/fakes/generic_mcp/server.py)."""
    data = json.loads(control.read_text(encoding="utf-8"))
    data.setdefault("faults", []).append({"fault": fault, "tool": tool})
    control.write_text(json.dumps(data), encoding="utf-8")


def _cut_args(cut: str, drawing_id: str, op_id: str, run_dir: Path) -> dict[str, Any]:
    """The cut write with its explicit `op_id` and approval: the same call is sent again after the crash."""
    if cut == "test_add_entities":
        return {
            "drawing_id": drawing_id,
            "items": [{"entity_type": "LINE", "x_mm": 1.0}],
            "op_id": op_id,
            "confirm": True,
        }
    assert cut == "test_import_drawing"
    return {"path": str(run_dir / "resume.dxf"), "source_format": "dxf", "op_id": op_id, "confirm": True}


@pytest.mark.parametrize("cut", list(_CUTS))
def test_crash_matrix(
    cut: str,
    tmp_path: Path,
    store: ResultStore,
    run_dir: Path,
    ids: SeededIdSource,
    clock: FixedClock,
) -> None:
    """AC8: killed at each write step, the cut reconciles never-applied, the resend applies, nothing repeats."""

    async def body() -> None:
        control = _persisted_control(tmp_path)
        config = _config(tmp_path, control)
        manager = ServerManager(config, tmp_path / "run")
        async with manager:
            rig = Rig(config, manager, store, run_dir, ids, clock)
            drawing_id = await _open(rig)
            op = "op-cut-1"
            args = _cut_args(cut, drawing_id, op, run_dir)
            _arm(control, "crash_during_call", cut)
            # The cut goes through the spy so the never-resent proof below sees every write.
            with pytest.raises(ToolFailed) as lost:
                await rig.caller.call("test", "main", cut, args, CallEffect.WRITE)
            assert lost.value.detail.code is ErrorCode.TIMEOUT_UNKNOWN_OUTCOME
            # The role restarts on the next call against the persisted snapshot; the cut crashed
            # before dispatch, so its reconcile answers never-applied.
            found = await rig.port.reconcile(cut, args, op)
            assert isinstance(found, Reconciliation)
            assert found.outcome == "not_applied"
            report = cast(dict[str, Any], rig.store.payload(found.evidence[0].ref)["value"])
            assert "no journal entry for op_id 'op-cut-1'" in report["reason"]
            resent = await rig.caller.call("test", "main", cut, args, CallEffect.WRITE)
            assert resent.is_error is False
            again = await rig.port.reconcile(cut, args, op)
            assert again.outcome == "applied"
            assert cast(dict[str, Any], rig.store.payload(again.evidence[0].ref)["value"])["status"] == "applied"
            # The write went out exactly twice: the crashed attempt and the one resend.
            assert [call[2] for call in rig.caller.calls].count(cut) == 2
            closed = await rig.port.call("test_close_drawing", {"drawing_id": drawing_id}, op_id="op-close", model=None)
            assert closed.ok is True

    anyio.run(body)
