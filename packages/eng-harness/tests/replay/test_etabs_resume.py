"""The etabs crash matrix: a worker process killed at each write step, then resumed (plan 0016 T7; AC17).

A worker process runs the cycle and hangs after a real host write of the cut step has returned,
before the engine journals its completion; the parent kills it there. The resume runs with a new
engine and the same production ports: the unrestorable working copy is restored on the engineer's
answer and the cut step reruns under a new op_id (reconciliation is skipped on the lost model,
spec 4.5.4; no write is applied twice under one op_id). The run completes with no `StepReconciled`.
The T6 result tools land in the feat commit; missing names fail at base.
"""

import json
import multiprocessing
import time
from pathlib import Path
from typing import Any, cast

import anyio
import pytest
from fakes.ports import FakeInputPort
from workflow.test_etabs_cycle import Rig, run_crash_worker

from eng_harness.adapters.etabs_mcp._tools import RESULT_TOOLS
from eng_harness.engine import RunStatus
from eng_harness.journal import _events as ev
from eng_harness.ports import InputAnswer, InputRequest

assert "etabs_run_design" in RESULT_TOOLS  # the T6 readers this matrix reconciles

# Write steps of the etabs cycle (AC17): a setter (adapter-decided), analysis and design (unknown).
_CUTS = ("etabs_assign_frame_sections", "etabs_run_analysis", "etabs_run_design")


class AppliedInput(FakeInputPort):
    """Explicit synthetic engineer confirmation; never a production decision or adapter proof of end.

    The resume restores the unrestorable working copy and reruns the cut step: the only question
    is the host-state restore (reconciliation is skipped on the lost model, spec 4.5.4; the T5
    tests cover the reconciler itself).
    """

    async def present(self, request: InputRequest) -> None:
        await super().present(request)
        fields = cast(dict[str, Any], request.fields_schema["properties"])
        assert request.kind == "engine.host_state", request
        assert request.title == "A model changed while the run was stopped (m@copy)", request
        assert fields["why"]["default"] == "m@copy is not loaded in its host", request
        assert set(fields["state"]["enum"]) == {"restore", "abandon"}, request
        self.script(
            request.request_id,
            InputAnswer(
                request_id=request.request_id,
                shown_sha256=request.fields_schema_sha256,
                choices={"state": "restore"},
                by="engineer:test",
            ),
        )


@pytest.mark.parametrize("cut", list(_CUTS))
def test_crash_matrix(tmp_path: Path, cut: str) -> None:
    """AC17: kill at each write step; resume restores the copy and reruns the cut step.

    The setter and the analysis rerun to completion. The design rerun is refused: the restore
    reopen drops the analysis currency the design needs, so the run stops needing the engineer
    with the server's stale-analysis `PRECONDITION_FAILED` (spec 0016 AC16, §4.7).
    """
    rig = Rig(tmp_path)
    worker = multiprocessing.get_context("spawn").Process(target=run_crash_worker, args=(str(tmp_path), cut))
    worker.start()
    try:
        # Hang guard for the whole pre-cut sequence, including process startup and disk syncs.
        deadline = time.monotonic() + 120
        while not (tmp_path / "cut.json").exists() and worker.is_alive() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert (tmp_path / "cut.json").exists(), (tmp_path / "worker.log").read_text()
        worker.kill()
        worker.join(timeout=10)
        assert not worker.is_alive()
    finally:
        if worker.is_alive():
            worker.kill()
            worker.join(timeout=10)
        worker.close()
    data = json.loads((tmp_path / "cut.json").read_text())
    rig.run_id, rig.basis_ref = data["run_id"], data["basis_ref"]

    async def body() -> None:
        ports = rig.ports()
        async with ports:
            inputs = AppliedInput()
            result = await rig.engine(ports, inputs=inputs).resume(rig.run_id)
            journal = rig.events()
            assert not [e for e in journal if isinstance(e.payload, ev.StepReconciled)]
            started = next(e for e in journal if isinstance(e.payload, ev.StepStarted) and e.payload.name == cut)
            assert isinstance(started.payload, ev.StepStarted)
            attempts = [e for e in journal if e.path == started.path and isinstance(e.payload, ev.StepStarted)]
            assert len(attempts) == 2  # the killed attempt and its restore rerun under a new op_id
            assert [request.kind for request in inputs.presented] == ["engine.host_state"]
            if cut == "etabs_run_design":
                assert result.status is RunStatus.NEEDS_ENGINEER, result
                assert result.escalation is not None
                assert "PRECONDITION_FAILED" in result.escalation.detail
                assert "stale" in result.escalation.detail
                return
            assert result.status is RunStatus.COMPLETED, result
            rerun = next(
                e.payload for e in journal if isinstance(e.payload, ev.StepCompleted) and e.path == started.path
            )
            assert isinstance(rerun, ev.StepCompleted)
            checked = [
                e.payload.model_key
                for e in journal
                if isinstance(e.payload, ev.StepStarted) and e.payload.name == "check_model"
            ]
            assert set(checked) == {"m@copy"}
            assert rig.original.read_bytes() == b"synthetic etabs model"

    anyio.run(body)
