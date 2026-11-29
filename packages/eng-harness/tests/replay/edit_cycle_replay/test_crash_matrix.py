"""The crash matrix of the model edit cycle: a two-cycle run killed at each step boundary, then resumed (plan 0007 T12;
spec 0007 AC27, A6).

A worker process runs the shipped `model_edit_cycle` (two cycles, `replay.edit_cycle_replay`) and ends itself with
`os._exit` at each crash point of the uninterrupted run: before `step_started` (on the event committed just before it),
after `step_started`, after the call of a tool has returned (before its result is journaled, as `crash_worker` of the
CSI wiring does) and after `step_completed` or `step_failed`. A second process resumes the run with a new engine and the
same answers. Each case must end with the outcome, the step identities, the fake model, the revision chain and every
write of the uninterrupted run, and no write may be applied twice under one op_id. Crash points that are the same event
are one case. The cases run four at a time, each in processes of its own; nothing here is timed.

The scripted answers (`replay.edit_cycle_replay.answer`) set a different change set in each cycle, so a write that the
host reconciles as a no-op cannot hide a lost one, and answer every `engine.in_flight` request `applied` when its op_id
is in the host's op ledger and `not_applied` otherwise. A run cut off after a call stops as NEEDS_ENGINEER, and the
driver finds the request, answers it and resumes. Spec 0007 AC27 as amended by B-662 fixes what is compared:

- The fake model is compared without `model_path`, since each case has a folder of its own.
- The step identities are compared without the housekeeping reads of units (`kind == "read"` and `name == "units"`,
  engine section 4.6 invariant 9(b)): the resume of the engine adds them where it finds a stop, so their number and
  paths follow the crash point. The `@resume` steps are left out as before.

Two exceptions to the comparison with the uninterrupted run, both named in the amendment:

1. The unreconciled tool save (spec 0002 section 4.5.9, B-536). A `csi_save_model` cut off after the host applied it
   and before its record was journaled has no reconciler, so the engineer's answer `applied` leaves the save without
   its record, and the host-state check that follows is answered `accept`, which saves the model as the `baseline`.
   For the step-10 save of each cycle (path `.../3/14`) at `after_effect` the run must complete with that `baseline`
   in place of the save's record. Such a case checks only the status COMPLETED, the output without its revision
   fields (`accepted_revision` and every `revision`), and that no write was applied twice.
2. The step-6 snapshot save (path `.../3/6`, `as_new_revision`) at `after_effect` is left out of the matrix until the
   follow-up B-663 makes the workflow read `saved_file` after an engineer-`applied` save: today that is a
   `KeyError('saved_file')` at `workflows/model_edit_cycle/_cycle.py:369` that escapes `resume` (B-662).
"""

from __future__ import annotations

import importlib
import json
import multiprocessing
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from eng_harness.engine import RunStatus
from eng_harness.engine._steps import op_id
from eng_harness.journal import EventType, JournalReader
from eng_harness.journal import _events as ev

cycle: Any = importlib.import_module("replay.edit_cycle_replay")
"""The package under its runtime name: a static import of it would give the file a second module name for mypy."""
T = EventType
POINTS = ("before_started", "after_started", "after_effect", "after_completed")
LANES = 4
"""The cases run this many at a time (one crash worker and one resume process each)."""


def _process(target: Any, *args: Any) -> int | None:
    """Run `target` in a process of its own (started by `spawn`, so it shares nothing) and wait for it to end."""
    process = multiprocessing.get_context("spawn").Process(target=target, args=args)
    process.start()
    process.join()
    return process.exitcode


def _resume(root: Path) -> dict[str, Any]:
    """Resume the run of `root` in a new process and return the status and the output it wrote."""
    assert _process(cycle.resume_run, root) == 0, f"the resumed run of {root.name} failed"
    outcome: dict[str, Any] = json.loads((root / cycle.OUTCOME).read_text(encoding="utf-8"))
    return outcome


def _events(root: Path) -> tuple[str, list[ev.Event]]:
    """The run id and the events of the run in `root`."""
    run_dir = next((root / "workspace" / "runs").glob("run_*"))
    reader = JournalReader(run_dir)
    try:
        return run_dir.name, reader.events()
    finally:
        reader.close()


def _identities(root: Path) -> set[tuple[str, str, str]]:
    """The identities (path, kind, name) of the workflow's steps of the run in `root`.

    The housekeeping steps of a resume (paths that start with `@`) belong to the resume, not to the workflow, and the
    reads of units are housekeeping too (engine section 4.6 invariant 9(b)): every step with `kind == "read"` and
    `name == "units"` is left out, wherever it stands.
    """
    run_dir = next((root / "workspace" / "runs").glob("run_*"))
    reader = JournalReader(run_dir)
    try:
        return {
            (s.path, s.kind, s.name)
            for s in reader.steps()
            if not s.path.startswith("@") and not (s.kind == "read" and s.name == "units")
        }
    finally:
        reader.close()


def _writes(root: Path) -> list[tuple[str, str, str | None]]:
    """The writes that the host applied, as (tool, arguments, model), sorted; an op_id may not repeat among them.

    A write counts once when the ledger file has it, and once when the adapter reconciled its step `applied` without a
    call (spec 0002 section 4.5.7): a worker that dies while its call is on the way to the host leaves no ledger line
    for a write that the host went on to apply, and the resumed run finds it applied and sends nothing.
    """
    done = [e for e in cycle.read_ledger(root) if e["effect"] == "write" and e["ok"]]
    assert len({e["op_id"] for e in done}) == len(done), "a write was applied twice under one op_id"
    sent = {e["op_id"]: (e["tool"], str(sorted(e["args"].items())), e["model"]) for e in done}
    events = _events(root)[1]
    for event in events:
        if not (isinstance(event.payload, ev.StepReconciled) and event.payload.outcome == "applied"):
            continue
        if event.payload.decided_by != "adapter" or event.payload.op_id in sent:
            continue
        started = next(
            e.payload
            for e in events
            if e.type is T.STEP_STARTED and e.path == event.path and e.attempt == event.attempt
        )
        assert isinstance(started, ev.StepStarted)
        assert started.args is not None, "the arguments of a reconciled write are in its journal"
        sent[event.payload.op_id] = (started.name, str(sorted(started.args.items())), started.model_key)
    return sorted(sent.values())


def _model(root: Path) -> dict[str, Any]:
    """The fake model of the run in `root`, as its control file holds it, without `model_path` (each case has a folder
    of its own, and the path is that of its copy of the model file)."""
    model: dict[str, Any] = json.loads((root / "control.json").read_text(encoding="utf-8"))["model"]
    return {key: value for key, value in model.items() if key != "model_path"}


def _chain(events: list[ev.Event]) -> list[tuple[str, int, str]]:
    """The revision chain: every model save of the run, in journal order, as (model key, revision, role)."""
    saves = [e.payload for e in events if isinstance(e.payload, ev.ModelSaved)]
    return [(s.model_key, s.revision, s.role) for s in saves]


def _matrix(root: Path) -> tuple[dict[tuple[str, int], cycle.Crash], set[tuple[str, int]]]:
    """The crash points of every step of the uninterrupted run in `root`, from its journal and its ledger file, and
    the keys of those that are the unreconciled save of exception 1 (see the module docstring).

    A point is keyed by where it kills the worker (the sequence number of the event it follows, or the number of the
    tool call), so two points at one event are one case; the first name of a point is kept. The `after_effect` point of
    the step-6 snapshot save (exception 2, B-662, follow-up B-663) is not a case. The cases are found by the name of the
    tool and the path of the step, not by their numbers.
    """
    run_id, events = _events(root)
    calls = {e["op_id"]: n for n, e in enumerate(cycle.read_ledger(root), start=1)}
    cases: dict[tuple[str, int], cycle.Crash] = {}
    cut_saves: set[tuple[str, int]] = set()
    for event in events:
        if event.type is not T.STEP_STARTED:
            continue
        assert event.path is not None
        assert event.attempt is not None
        ended = next(
            e
            for e in events
            if e.path == event.path and e.attempt == event.attempt and e.type in (T.STEP_COMPLETED, T.STEP_FAILED)
        )
        points = {
            "before_started": cycle.Crash("before_started", seq=event.seq - 1),
            "after_started": cycle.Crash("after_started", seq=event.seq),
            "after_completed": cycle.Crash("after_completed", seq=ended.seq),
        }
        call = calls.get(op_id(run_id, event.path, event.attempt))
        assert isinstance(event.payload, ev.StepStarted)
        is_save = event.payload.kind == "tool" and event.payload.name == "csi_save_model"
        if call is not None and not (is_save and event.path.endswith("/3/6")):  # exception 2: B-662, follow-up B-663
            points["after_effect"] = cycle.Crash("after_effect", call=call)
            if is_save and event.path.endswith("/3/14"):  # exception 1: the save of step 10
                cut_saves.add(("after_effect", -call))
        for crash in points.values():
            site = ("seq", crash.seq) if crash.seq is not None else ("call", crash.call or 0)
            cases.setdefault(site, crash)
    return {(crash.point, crash.seq or -(crash.call or 0)): crash for crash in cases.values()}, cut_saves


def _view(root: Path, value: Any) -> Any:
    """A JSON value of the run in `root` as its outcome is compared: model ids are left out, every result reference is
    replaced by the payload it names, and the ids in strings are masked.

    The ids of a process come from its own id source (`cycle.reopen`), so a model or result minted after a resume has
    another id than in the uninterrupted run. The outcome itself (the revisions, fingerprints and hashes) must agree.
    """
    store = cycle.reopen(root, generation=2).store
    if isinstance(value, dict):
        if set(value) == {"$ref"}:
            return _view(root, store.payload(str(value["$ref"])))
        return {k: _view(root, v) for k, v in value.items() if k != "model_id"}
    if isinstance(value, list):
        return [_view(root, v) for v in value]
    if isinstance(value, str):  # an id inside a string (a reference's result id, a model id): its pointer is kept
        return re.sub(r"(res|mdl)_[0-9A-Z]{26}", r"\1_<id>", value)
    return value


def _without_revisions(view: Any) -> Any:
    """A viewed output without its revision fields: `accepted_revision` and every `revision` (exception 1)."""
    if isinstance(view, dict):
        return {k: _without_revisions(v) for k, v in view.items() if k not in ("accepted_revision", "revision")}
    if isinstance(view, list):
        return [_without_revisions(v) for v in view]
    return view


def _case(root: Path, key: tuple[str, int], crash: cycle.Crash, expected: Any, cut_save: bool) -> None:
    """One case: the worker dies at `crash`, a new process resumes the run, and it ends as the uninterrupted run.

    A run cut off after an unreconciled save (`cut_save`, exception 1) ends with the `baseline` record in place of the
    save's: its status, its output without the revision fields and the single application of each write are checked.
    """
    assert _process(cycle.start_run, root, crash) == cycle.CRASH_EXIT, f"the worker did not reach {key}"
    outcome = _resume(root)
    assert outcome["status"] == RunStatus.COMPLETED.value, key
    viewed = _view(root, outcome["output"])
    if cut_save:
        assert _without_revisions(viewed) == _without_revisions(expected), f"{key}: the resumed run ended differently"
        _writes(root)  # no write was applied twice
    else:
        assert viewed == expected, f"{key}: the resumed run ended differently"


def test_every_step(tmp_path: Path) -> None:
    """AC27 as amended by B-662: the two-cycle run killed at every crash point and resumed ends as the uninterrupted
    run does: the same outcome, identities (without the units reads), fake model (without its file path), revision
    chain and writes, each write applied once.

    Two exceptions, named in the module docstring: a step-10 `csi_save_model` cut off after its effect (unreconciled:
    the run completes with the engineer-accepted `baseline` in place of its record, and only the status, the output
    without revision fields and the single application of each write are checked), and the step-6 snapshot save cut
    off after its effect (not a case: B-662, follow-up B-663).
    """
    base = tmp_path / "uninterrupted"
    assert _process(cycle.start_run, base, None) == 0
    expected = _resume(base)
    assert expected["status"] == RunStatus.COMPLETED.value
    _, events = _events(base)
    expected_view = _view(base, expected["output"])
    identities = _identities(base)
    writes = _writes(base)
    model, chain = _model(base), _chain(events)
    assert len(writes) > 0  # the run writes, so the matrix has writes to kill
    assert len(chain) > 0  # and saves a model
    cases, cut_saves = _matrix(base)
    assert {point for point, _ in cases} == set(POINTS)  # every point is exercised, writes included
    assert len(cut_saves) == 2  # the step-10 save of each cycle
    roots = {key: tmp_path / f"case-{number}" for number, key in enumerate(sorted(cases))}
    with ThreadPoolExecutor(max_workers=LANES) as lanes:
        pending = [
            lanes.submit(_case, roots[key], key, cases[key], expected_view, key in cut_saves) for key in sorted(cases)
        ]
        for case in pending:
            case.result()  # re-raises the first failed assertion of a case
    for key, root in roots.items():
        if key in cut_saves:
            continue  # exception 1: its revision chain, writes and model follow the baseline, and were checked above
        assert _identities(root) == identities, key
        assert _writes(root) == writes, key
        assert _model(root) == model, key
        assert _chain(_events(root)[1]) == chain, key
