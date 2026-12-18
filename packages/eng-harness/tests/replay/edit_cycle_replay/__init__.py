"""Shared driver of the edit-cycle replay tests (plan 0007 T12; spec 0007 AC27, AC28).

The shipped `model_edit_cycle` runs over the real engine, the production CSI ports and the synthetic CSI fake server of
the edit-cycle stand (`workflow/edit_cycle/conftest.py`). Every pause is answered by one responder, so a run and a run
resumed in another process see the same answers: two cycles (more_edits after the first, accept after the second),
every request approved, the change set of each cycle (a different one in the second) and, for every
`engine.in_flight` request, the answer that the host's op ledger gives. Test code, never shipped.

`record_fixture` makes the recorded journal of tests/data/journals/edit_cycle/ from an uninterrupted run.
"""

import asyncio
import json
import os
import shutil
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from eng_contract.canonical import payload_sha256
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.store import LocationClass, ResultStore, Workspace
from pydantic import JsonValue
from workflow.edit_cycle.conftest import (
    ITEM_AREA,
    ITEM_SECTION,
    Stand,
    build_stand,
    cycle_responder,
    is_turn,
    shipped_cycle,
    unlock,
)

from eng_harness._calc._approvals import ApprovalsFile
from eng_harness._calc._port import CalcSettings, HarnessCalcPort
from eng_harness._kinds import HARNESS_KINDS
from eng_harness.basis import StoreBasisPort
from eng_harness.block import Registry
from eng_harness.calcs import REGISTRY
from eng_harness.calcs.design_summary import BASIS_FIELDS as DESIGN_FIELDS
from eng_harness.calcs.edit_cycle.analysis_summary import BASIS_FIELDS as ANALYSIS_FIELDS
from eng_harness.calcs.edit_cycle.change_set_check import BASIS_FIELDS as CHECK_FIELDS
from eng_harness.calcs.edit_cycle.host_design_verdicts import BASIS_FIELDS as VERDICT_FIELDS
from eng_harness.calcs.model_diff import BASIS_FIELDS as DIFF_FIELDS
from eng_harness.decisions import Cascade, LabelStore
from eng_harness.decisions._points import discover
from eng_harness.decisions._policy import DecisionSettings
from eng_harness.engine import (
    Engine,
    EnginePorts,
    EngineSettings,
    RunOutcome,
    RunStatus,
    rule_guard,
)
from eng_harness.journal import Event
from eng_harness.ports import ApprovalRequest, InputAnswer, InputRequest, RunClass

FIRST_CHANGE: dict[str, JsonValue] = {**ITEM_SECTION, "section": "C30"}
"""The change set of the first cycle: frame F1 (C40 in the fake's seed model) gets section C30, a real change."""
SECOND_CHANGE: dict[str, JsonValue] = {**ITEM_AREA, "section": "SL"}
"""The change set of the second cycle: area A1 (SL20 in the fake's seed model) gets section SL, another real change."""
CRASH_EXIT = 77
"""The exit code of a worker that reached its crash point."""
HOUR_MS = 3_600_000
LEDGER = "host-ledger.jsonl"
"""The ledger file of the tool calls of a run, one JSON line per call, across every process of the run."""
RUN_INFO = "run.json"
"""The run id and basis reference of the run in a workspace folder, so that another process can reopen it."""
OUTCOME = "outcome.json"
"""The status and the output of a resumed run, written by the process that resumed it."""
FIXTURE = Path(__file__).resolve().parents[2] / "data" / "journals" / "edit_cycle"
"""The recorded journal: `workspace/` (the run folder and the result store), `run.json`, `control.json` (the fake
server state at the end of the run) and `expected.json` (the recorded output)."""


@dataclass(frozen=True)
class Crash:
    """Where a worker dies: after the event `seq` is committed, or after tool call `call` has returned."""

    point: str
    seq: int | None = None
    call: int | None = None


class CrashSink:
    """A progress sink that ends the process when the event at the crash's sequence number is committed."""

    def __init__(self, crash: Crash | None) -> None:
        """Watch for `crash`; none never exits."""
        self._crash = crash

    def emit(self, event: Event) -> None:
        """Exit on the target event."""
        if self._crash is not None and self._crash.seq == event.seq:
            os._exit(CRASH_EXIT)


def reopen(root: Path, generation: int) -> Stand:
    """The stand of one process over the workspace in `root`, as a new process would open it.

    The ids and the clock are those of generation `generation`, so a resuming process does not draw the identifiers the
    dead one drew. The fake server keeps its state in the control file of `root`, which is not seeded again.
    """
    info = json.loads((root / RUN_INFO).read_text(encoding="utf-8"))
    clock = FixedClock(1_700_000_000_000 + generation * HOUR_MS, 1)
    ids = SeededIdSource(f"edit-cycle-generation-{generation}".encode(), clock)
    workspace = Workspace(root=root / "workspace", classification=LocationClass.LOCAL)
    store = ResultStore(workspace, HARNESS_KINDS, ids, clock)
    return Stand(
        root,
        root / "control.json",
        workspace,
        store,
        clock,
        ids,
        info["basis_ref"],
        root / "original.EDB",
        info["run_id"],
    )


def start_run(root: Path, crash: Crash | None) -> None:
    """Start the two-cycle run in `root` in this process: the body of the worker, and the recording of the fixture."""
    stand = build_stand(root)
    (root / RUN_INFO).write_text(json.dumps({"run_id": stand.run_id, "basis_ref": stand.basis_ref}), encoding="utf-8")
    outcome = asyncio.run(drive(stand, crash, resume=False))
    assert crash is None, "the worker passed its crash point"
    assert outcome.status is RunStatus.COMPLETED, outcome


def resume_run(root: Path) -> None:
    """Resume the run of `root` in this process, with a new engine, and write its outcome to `OUTCOME` in `root`."""
    outcome = asyncio.run(drive(reopen(root, generation=1), None, resume=True))
    output = None if outcome.output is None else outcome.output.model_dump(mode="json")
    (root / OUTCOME).write_text(json.dumps({"status": outcome.status.value, "output": output}), encoding="utf-8")


def instrument(ports: Any, root: Path, crash: Crash | None) -> None:
    """Note every tool call in the ledger file and, at the crash point, exit once the call has returned.

    The exit comes after the host applied the call and before the engine journals its result, as `crash_worker` of the
    CSI wiring does; the ledger file shows the call to the process that resumes the run.
    """
    call, describe = ports.tool_port.call, ports.tool_port.describe
    count = {"calls": 0}

    async def recorded(tool: str, args: Mapping[str, JsonValue], *, op_id: str, model: str | None) -> Any:
        result = await call(tool, args, op_id=op_id, model=model)
        effect = (await describe(tool)).effect
        entry = {"tool": tool, "args": dict(args), "op_id": op_id, "model": model, "effect": effect, "ok": result.ok}
        with (root / LEDGER).open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, sort_keys=True) + "\n")
        count["calls"] += 1
        if crash is not None and crash.call == count["calls"]:
            os._exit(CRASH_EXIT)
        return result

    ports.tool_port.call = recorded


def read_ledger(root: Path) -> list[dict[str, Any]]:
    """The tool calls that reached the host in `root`, in order; empty when none did."""
    path = root / LEDGER
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


_CYCLE_ANSWERS = cycle_responder()


def answer(stand: Stand, shown: ApprovalRequest | InputRequest) -> Any:
    """The engineer's answer to a pause: two cycles (more_edits after the first, accept after the second), the rest
    as the cycle stand answers it.

    The change set of the first cycle sets a frame section and that of the second an area section (both change the
    model), so a write that was lost and one that was reconciled as a no-op cannot look alike. The cycle count is the
    number of analyses the fake server served (step 11 runs once per cycle, and a write that the host applied is never
    sent again), so every process that answers counts the same cycles.
    """
    if isinstance(shown, InputRequest) and shown.kind == "block":
        item = FIRST_CHANGE if not stand.calls("csi_run_analysis") else SECOND_CHANGE
        return stand.give(shown, {"change_set": {"items": [item]}})
    if isinstance(shown, InputRequest) and is_turn(shown):
        if len(stand.calls("csi_run_analysis")) == 1:
            unlock(stand)
            return stand.choose(shown, "more_edits")
        return stand.choose(shown, "accept")
    return _CYCLE_ANSWERS(stand, shown)


def engine_for(stand: Stand, ports: Any, crash: Crash | None, settings: DecisionSettings, labels: LabelStore) -> Engine:
    """The engine of `Stand.engine` (the same calc, decision cascade and approvals) with the crashing progress sink."""
    calc = HarnessCalcPort(
        REGISTRY,
        ApprovalsFile.model_validate({"schema": 1, "approvals": [], "withdrawn": []}),
        stand.store,
        CalcSettings(max_items=10_000),
        RunClass.TRIAL,
        stand.clock,
        stand.ids,
        basis_fields={
            "harness.model_diff": DIFF_FIELDS,
            "harness.readback_check": DIFF_FIELDS,
            "harness.change_set_check": CHECK_FIELDS,
            "harness.analysis_summary": ANALYSIS_FIELDS,
            "harness.host_design_verdicts": VERDICT_FIELDS,
            "harness.design_summary": DESIGN_FIELDS,
        },
    )
    cascade = Cascade(discover(), settings, labels, clock=stand.clock, monotonic=time.monotonic, rule_guard=rule_guard)
    bound = EnginePorts(
        tool=ports.tool_port,
        host=ports.host_port,
        calc=calc,
        basis=StoreBasisPort(stand.store),
        approvals=stand.approvals,
        inputs=stand.inputs,
        decision=cascade,
        progress=CrashSink(crash),
    )
    registry = Registry([shipped_cycle()])
    return Engine(stand.workspace, registry, bound, stand.store, EngineSettings(), stand.clock, stand.ids)


def in_flight_answer(stand: Stand, root: Path, request: InputRequest) -> InputAnswer:
    """The engineer's answer to an `engine.in_flight` request (spec 0001 4.5.3): `applied` when the op_id of the cut
    call is in the host's op ledger, else `not_applied`.

    The request id is `inf_` and the first 32 hex digits of the hash of [run id, op_id].
    """
    seen = {payload_sha256([stand.run_id, e["op_id"]])[:32] for e in read_ledger(root)}
    return stand.choose(request, "applied" if request.request_id.removeprefix("inf_") in seen else "not_applied")


async def drive(stand: Stand, crash: Crash | None, *, resume: bool) -> RunOutcome:
    """Start the shipped run, or resume it, and answer every pause until the run ends or stops.

    A run that stops as NEEDS_ENGINEER at an `engine.in_flight` request (a call cut off after its effect) is not
    paused: the request is found among those presented, answered and the run resumed.
    """
    settings = DecisionSettings()
    labels = LabelStore(stand.workspace.root.parent, settings, stand.clock, stand.ids)
    try:
        async with stand.ports() as ports:
            instrument(ports, stand.root, crash)
            present = stand.inputs.present

            async def accept_host_state(request: InputRequest) -> None:
                await present(request)
                if request.kind == "engine.host_state":  # a host state check during resume is answered in the same call
                    stand.inputs.script(request.request_id, stand.choose(request, "accept"))

            attr = "present"  # a variable name, as Stand.play sets it
            setattr(stand.inputs, attr, accept_host_state)
            engine = engine_for(stand, ports, crash, settings, labels)
            settled: set[str] = set()
            if resume:
                outcome = await engine.resume(stand.run_id)
            else:
                outcome = await engine.start(stand.request(workflow="model_edit_cycle"))
            for _ in range(40):  # a bound, never reached by a run that behaves
                if outcome.status is RunStatus.NEEDS_ENGINEER:
                    open_requests = [
                        r
                        for r in stand.inputs.presented
                        if isinstance(r, InputRequest) and r.kind == "engine.in_flight" and r.request_id not in settled
                    ]
                    if not open_requests:
                        return outcome
                    stand.inputs.script(
                        open_requests[-1].request_id, in_flight_answer(stand, stand.root, open_requests[-1])
                    )
                    settled.add(open_requests[-1].request_id)
                    outcome = await engine.resume(stand.run_id)
                    continue
                if outcome.status is not RunStatus.PAUSED:
                    return outcome
                shown = stand.shown(outcome.pending[0])
                answered = answer(stand, shown)
                (stand.approvals if isinstance(shown, ApprovalRequest) else stand.inputs).script(
                    shown.request_id, answered
                )
                outcome = await engine.resume(outcome.run_id)
            raise AssertionError(f"the run did not end: {outcome}")
    finally:
        labels.close()


def record_fixture(scratch: Path) -> None:
    """Record the fixture: one uninterrupted run in `scratch`, copied to FIXTURE with its expected output.

    Run as `uv run --package eng-harness python -I` from `packages/eng-harness` with `tests` and `tests/replay` on the
    path (see the docstring of test_replay.py). The fixture is never regenerated by a test.
    """
    start_run(scratch, None)
    stand = reopen(scratch, generation=1)
    outcome = asyncio.run(drive(stand, None, resume=True))
    assert outcome.status is RunStatus.COMPLETED, outcome
    assert outcome.output is not None
    if FIXTURE.exists():
        shutil.rmtree(FIXTURE)
    FIXTURE.mkdir(parents=True)
    shutil.copytree(scratch / "workspace", FIXTURE / "workspace")
    shutil.copy(scratch / RUN_INFO, FIXTURE / RUN_INFO)
    shutil.copy(scratch / "control.json", FIXTURE / "control.json")
    expected = json.dumps(outcome.output.model_dump(mode="json"), indent=2, sort_keys=True)
    (FIXTURE / "expected.json").write_text(expected + "\n", encoding="utf-8")
