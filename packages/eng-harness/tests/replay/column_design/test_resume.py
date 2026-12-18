"""The crash matrix of both column workflows: killed at every step boundary, then resumed (plan 0013 T15; AC29).

A worker process (`replay.column_design._worker`) runs one workflow and ends itself with `os._exit` when the journal
event at a crash sequence number is committed: before a step starts (on the event committed just before it), after
`step_started` and after `step_completed` or `step_failed` -- the three seq-based points of the generic crash matrix
(`tests/replay/test_crash_matrix.py`), one case per event sequence. This process then resumes the same run folder with
a new engine generation, the fake's persisted state and a fresh scripted engineer. The design run is the steel-only
review-only scenario over the etabs-mcp fake process; the Revit run persists its in-process stand host's model state
into a snapshot file at the crash, which the resume loads before continuing.

Each case must end as the uninterrupted run does: the same status, the same output (compared with result references
resolved to their payloads, model ids left out and the ids inside strings masked -- a resuming process draws its own
result and model ids), the same step identities (the `@` housekeeping steps of a resume and the units reads left out,
as in the edit-cycle matrix) and the same final fake state -- the etabs-mcp fake's persisted model for the design
run (without its per-session counters, and its journal as a multiset of applied calls with the resume's session
calls left out: opening the model and the engine's save/restore of the copy repeat legitimately at a resume, spec
0001 section 4.5.4), the Revit stand host's elements and the writes it applied for the Revit run, in which no op_id
repeats: no write was applied twice. An op_id is a function of its own run (spec 0001 AC6 and section 4.3.1), and
each case is a different run from the uninterrupted one, so the ledger op_ids are checked within the case's own run
-- against its journal and the engine's `op_id` -- and only the writes themselves (tool and normalized arguments,
`op_id` left out) are compared with the uninterrupted run's. The cases run four at a time, each worker in a process
of its own; nothing here is timed.
"""

from __future__ import annotations

import copy
import importlib
import json
import multiprocessing
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Literal

import pytest
from eng_contract.store import ResultStore

from eng_harness.engine import RunStatus
from eng_harness.engine._invariants import path_key
from eng_harness.engine._steps import op_id as _engine_op_id
from eng_harness.journal import EventType, JournalReader
from eng_harness.journal import _events as ev

worker: Any = importlib.import_module("replay.column_design._worker")
"""The worker module under its runtime name: a static import would give the file a second module name for mypy, and
the spawned worker finds `replay.column_design._worker` through the `tests` folder on the inherited path."""
T = EventType
POINTS = ("before_started", "after_started", "after_completed")
LANES = 4
"""The cases run this many at a time (one crash worker and one resume each)."""
WORKER_TIMEOUT = 600
"""Seconds a spawned worker may run before it is killed and the test fails, never a hang."""


def _process(target: Any, *args: Any) -> int | None:
    """Run `target` in a process of its own (started by `spawn`, so it shares nothing) and wait for it to end."""
    process = multiprocessing.get_context("spawn").Process(target=target, args=args)
    process.start()
    process.join(WORKER_TIMEOUT)
    if process.is_alive():
        process.kill()
        process.join(10)
        raise AssertionError(
            f"{target.__name__}{args} was killed after {WORKER_TIMEOUT} seconds: the spawned worker did not end in time"
        )
    return process.exitcode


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


def _matrix(root: Path) -> dict[tuple[str, int], int]:
    """The crash points of every step of the uninterrupted run in `root`, from its journal.

    A point is keyed by the sequence number of the event it follows, so two points at one event are one case; the
    first name of a point is kept.
    """
    _, events = _events(root)
    cases: dict[tuple[str, int], int] = {}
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
            "before_started": event.seq - 1,
            "after_started": event.seq,
            "after_completed": ended.seq,
        }
        for name, seq in points.items():
            cases.setdefault((name, seq), seq)
    return cases


def _view(value: Any, store: ResultStore) -> Any:
    """A JSON value of a run as its outcome is compared: every result reference is replaced by the payload it names,
    model ids are left out and the ids in strings are masked.

    The ids of a process come from its own id source (`_worker._fresh_generation`), so a model or result minted after
    a resume has another id than in the uninterrupted run. The outcome itself must agree.
    """
    if isinstance(value, dict):
        if set(value) == {"$ref"}:
            return _view(store.payload(str(value["$ref"])), store)
        return {k: _view(v, store) for k, v in value.items() if k != "model_id"}
    if isinstance(value, list):
        return [_view(v, store) for v in value]
    if isinstance(value, str):  # an id inside a string (a reference's result id, a model id): its pointer is kept
        return re.sub(r"(res|mdl)_[0-9A-Z]{26}", r"\1_<id>", value)
    return value


_SESSION_FIELDS = ("model_path", "model_id", "id_counter", "derived_from", "model_revision")
"""The fake model's per-session counters and paths, each changed by a re-open: `model_path` is the case folder's
copy, `model_id` is minted at every open (`etabs_open_model` in the fake, tests/fakes/etabs_mcp/server.py:1951)
from `id_counter` (server.py:675), and `derived_from` is reset to `None` by that open (server.py:1953; a
save-as sets it to the copied-from id, server.py:2074). `model_revision` is reset to 0 by the open (server.py:1952)
and by a save-as (server.py:2073), so after a resume it counts the writes of the new session from there, not the
run's: a resumed run's counters are its own, as `_view` already treats the outcome's model ids."""


def _norm(value: Any, root: Path) -> Any:
    """A journal input as it is compared across cases: the case folder, run id and minted ids masked, `op_id` left
    out (a resuming process draws its own, as in `_view`)."""
    if isinstance(value, dict):
        return {k: _norm(v, root) for k, v in value.items() if k != "op_id"}
    if isinstance(value, list):
        return [_norm(v, root) for v in value]
    if isinstance(value, str):
        masked = value.replace(str(root), "<root>")
        masked = re.sub(r"run_[0-9A-Z]{26}", "run_<id>", masked)
        masked = re.sub(r"mdl_fake[0-9]+", "mdl_<id>", masked)
        return re.sub(r"(res|mdl)_[0-9A-Z]{26}", r"\1_<id>", masked)
    return value


_SESSION_TOOLS = frozenset({"etabs_open_model", "etabs_save_model", "etabs_save_model_as"})
"""The fake's session tools, whose repeat at a resume is the resume's own doing, not a write applied twice:
`etabs_open_model` opens the model (`EtabsHostPort.open_original` in the resume ports, `_worker._ResumePorts`)
and reopens the saved copy on a restore (`EtabsHostPort.restore`, adapters/etabs_mcp/_session_ops.py:785), the
engine's save of the copy is `etabs_save_model` (`EtabsHostPort.save`, _session_ops.py:766; the baseline save of
spec 0001 section 4.5.4's `accept` and the working-copy saves of its last paragraph) and `etabs_save_model_as`
mints the working copy's lineage (`EtabsHostPort.working_copy`, _session_ops.py:757). Spec 0001 section 4.5.4
(docs/specs/0001-engine.md:1079) has the restore reopen the last saved working copy before any live step, so
these calls recur at every resume that restores or accepts."""


def _journal_counter(journal: dict[str, Any], root: Path) -> Counter[tuple[str, str, str]]:
    """The fake journal of a model as a multiset of (tool, status, normalized inputs), session tools left out.

    A `Counter`, not a set: a set would hide a write applied twice under two op_ids with the same inputs, which
    is what AC29's crash matrix must catch. The edit-cycle matrix does the same with its host ledger -- unique
    op_ids asserted, then the writes compared as a sorted list that keeps duplicates
    (tests/replay/edit_cycle_replay/test_crash_matrix.py:110 and :126; its fake model is likewise compared
    without `model_path` at :129), as does the generic matrix (tests/replay/test_crash_matrix.py:67).
    """
    return Counter(
        (
            str(entry.get("tool")),
            str(entry.get("status")),
            json.dumps(_norm(entry.get("inputs", {}), root), sort_keys=True),
        )
        for entry in journal.values()
        if isinstance(entry, dict) and str(entry.get("tool")) not in _SESSION_TOOLS
    )


def _design_model(root: Path) -> dict[str, Any]:
    """The etabs-mcp fake's persisted model of the run in `root`, as its final state is compared.

    Left out are `model_path` (each case has a folder of its own) and the session counters above. The fake
    journal is compared as the multiset of `_journal_counter` (with ids and paths masked), so a write applied
    twice -- two entries with the same tool, status and inputs under different op_ids -- differs from the
    uninterrupted run's one application, while the resume's own session calls (`_SESSION_TOOLS`) do not.
    """
    model: dict[str, Any] = json.loads((root / "control.json").read_text(encoding="utf-8"))["model"]
    view = {key: value for key, value in model.items() if key not in _SESSION_FIELDS and key != "journal"}
    view["journal"] = sorted(_journal_counter(model.get("journal", {}), root).items())
    return view


def _restore_cuts(events: list[ev.Event]) -> list[tuple[int, int]]:
    """The dead-host restore cuts of a case journal: (restored save seq, restore cut seq) per restore."""
    return [
        (int(p.restored_to_seq), e.seq)
        for e in events
        if isinstance(p := e.payload, ev.RunResumed) and p.restored_to_seq is not None
    ]


def _discarded_counter(events: list[ev.Event], journal: dict[str, Any], root: Path) -> Counter[tuple[str, str, str]]:
    """The fake-journal entries a restore discarded: an applied write attempt whose step ran again after the cut.

    The entry stays in the fake's persisted journal although the restore put the saved file back (or, for the
    sibling analysis a design rerun needs, the reopen dropped its live results), and the rerun applies the write
    a second time, so a restored case legitimately holds both entries where the uninterrupted run holds one.
    """
    cuts = _restore_cuts(events)
    if not cuts:
        return Counter()
    starts: dict[tuple[str, int], tuple[int, str | None]] = {}  # (path, attempt) -> (seq, op_id)
    closed: dict[tuple[str, int], int] = {}
    for e in events:
        if e.path is None or e.attempt is None:
            continue
        if isinstance(p := e.payload, ev.StepStarted) and p.kind == "tool" and p.effect == "write":
            starts[(e.path, e.attempt)] = (e.seq, p.op_id)
        elif isinstance(p, ev.StepCompleted) or (isinstance(p, ev.StepReconciled) and p.outcome == "applied"):
            closed[(e.path, e.attempt)] = e.seq
    discarded: set[str] = set()
    for _a, b in cuts:
        for (path, attempt), (_seq, op) in starts.items():
            if op is None or (path, attempt) not in closed or closed[(path, attempt)] >= b:
                continue
            if any(p == path and att != attempt and s > b for (p, att), (s, _o) in starts.items()):
                discarded.add(op)
    return Counter(
        (
            str(entry.get("tool")),
            str(entry.get("status")),
            json.dumps(_norm(entry.get("inputs", {}), root), sort_keys=True),
        )
        for op, entry in journal.items()
        if op in discarded and isinstance(entry, dict) and str(entry.get("tool")) not in _SESSION_TOOLS
    )


def _reopen_revision_offset(events: list[ev.Event]) -> int:
    """How far a restore's reopen moved the model's revision: the re-baseline save at the restore, less the save's."""
    offset = 0
    for a, b in _restore_cuts(events):
        saved = next((e.payload for e in events if e.seq == a and isinstance(e.payload, ev.ModelSaved)), None)
        bound = next(
            (
                e.payload
                for e in events
                if e.seq > b and isinstance(e.payload, ev.ModelBound) and e.payload.reason == "restored"
            ),
            None,
        )
        if saved is None or bound is None:
            continue
        rebased = next(
            (
                e.payload
                for e in events
                if e.seq > b
                and isinstance(e.payload, ev.ModelSaved)
                and e.payload.role == "revision"
                and e.payload.model_key == bound.model_key
                and e.payload.file_sha256 == saved.file_sha256
            ),
            None,
        )
        if rebased is not None:
            offset += rebased.revision - saved.revision
    return offset


def _restored_expectation(
    events: list[ev.Event], view: Any, model: dict[str, Any], journal: dict[str, Any], root: Path
) -> tuple[Any, dict[str, Any]]:
    """The uninterrupted expectation as a restored case legitimately differs from it (lane 7r (a)).

    Only a case whose resume took a dead-host restore is adjusted: its fake journal gains the discarded writes
    the restore threw away and the reruns applied again, and its outcome revisions count from the reopen, so
    they carry the reopen's offset. A cut that is not a restore keeps exactly-once and the plain revision.
    """
    if not _restore_cuts(events):
        return view, model
    expected_model = dict(model)
    counter = Counter({tuple(key): count for key, count in model["journal"]}) + _discarded_counter(
        events, journal, root
    )
    expected_model["journal"] = sorted(counter.items())
    expected_view = copy.deepcopy(view)
    if (offset := _reopen_revision_offset(events)) != 0:
        for section in ("accepted_revision", "promoted"):
            if isinstance(expected_view, dict) and isinstance(expected_view.get(section), dict):
                revision = expected_view[section].get("revision")
                if isinstance(revision, int):
                    expected_view[section]["revision"] = revision + offset
    return expected_view, expected_model


def test_journal_counter_catches_a_duplicated_write(tmp_path: Path) -> None:
    """The journal comparison is a multiset: one write applied twice (a second entry with the same tool, status
    and inputs under another op_id) must differ from one application, and a repeated session call must not."""
    root = tmp_path / "case"
    write: dict[str, Any] = {
        "tool": "etabs_assign_frame_sections",
        "status": "applied",
        "inputs": {"items": [{"name": "C1", "section": "60x60"}], "op_id": "op-1"},
    }
    once = {"op-1": write}
    twice = {"op-1": write, "op-2": {**write, "inputs": {**write["inputs"], "op_id": "op-2"}}}
    assert _journal_counter(twice, root) != _journal_counter(once, root)
    opened = {"tool": "etabs_open_model", "status": "applied", "inputs": {"path": str(root / "original.EDB")}}
    assert _journal_counter({**once, "op-3": opened}, root) == _journal_counter(once, root)


def test_restored_expectation_only_adjusts_a_restored_case(tmp_path: Path) -> None:
    """Lane 7r (a): a case whose resume restored a dead host expects the discarded writes again in the fake
    journal and its outcome revisions moved by the reopen's offset; a case with no restore is unchanged."""
    root = tmp_path / "case"
    at = "2026-01-01T00:00:00.000Z"
    ref = "res_" + "1" * 26

    def event(seq: int, kind: EventType, path: str | None, attempt: int | None, payload: Any) -> ev.Event:
        return ev.Event(seq=seq, type=kind, path=path, attempt=attempt, at=at, payload=payload)

    def tool(name: str, action: Literal["analysis", "design"], op: str) -> ev.StepStarted:
        return ev.StepStarted(
            kind="tool", name=name, args={"model": "m@copy"}, args_sha256="a" * 64, effect="write",
            action=action, model_key="m@copy", op_id=op,
        )  # fmt: skip

    def done(seq: int, path: str, attempt: int, summary: dict[str, Any] | None = None) -> ev.Event:
        body = ev.StepResult(ref=ref, summary=summary or {}, warnings=[], complete=True)
        return event(seq, T.STEP_COMPLETED, path, attempt, ev.StepCompleted(duration_ms=1, result=body))

    note_path = f"@resume1.model_state.{path_key('m@copy')}"
    restored = [
        event(1, T.STEP_STARTED, "4/0", 1, tool("etabs_run_analysis", "analysis", "op-a")),
        done(2, "4/0", 1),
        event(
            3,
            T.MODEL_SAVED,
            None,
            None,
            ev.ModelSaved(
                model_key="m@copy",
                model_id="mdl_" + "1" * 26,
                revision=0,
                fingerprint="fp",
                file_sha256="b" * 64,
                file_name="m.EDB",
                role="pre_analysis",
            ),
        ),
        event(4, T.STEP_STARTED, "4/1", 1, tool("etabs_run_design", "design", "op-b")),
        done(5, "4/1", 1),
        event(
            6,
            T.RUN_RESUMED,
            None,
            None,
            ev.RunResumed(
                resume_no=1,
                code_hash_changed=False,
                servers=[],
                restored_to_seq=3,
            ),
        ),
        event(
            7,
            T.MODEL_BOUND,
            None,
            None,
            ev.ModelBound(
                model_key="m@copy",
                host_key="etabs",
                instance_id="i-2",
                reason="restored",
                file_names=["m.EDB"],
            ),
        ),
        event(
            8,
            T.MODEL_SAVED,
            None,
            None,
            ev.ModelSaved(
                model_key="m@copy",
                model_id="mdl_" + "1" * 26,
                revision=2,
                fingerprint="fp",
                file_sha256="b" * 64,
                file_name="m.EDB",
                role="revision",
            ),
        ),
        done(9, note_path, 1, {"loaded": True, "revision": 2}),
        event(10, T.STEP_STARTED, "4/0", 2, tool("etabs_run_analysis", "analysis", "op-c")),
        event(11, T.STEP_STARTED, "4/1", 2, tool("etabs_run_design", "design", "op-d")),
    ]
    journal = {
        op: {"tool": name, "status": "applied", "inputs": {}}
        for op, name in (
            ("op-a", "etabs_run_analysis"),
            ("op-b", "etabs_run_design"),
            ("op-c", "etabs_run_analysis"),
            ("op-d", "etabs_run_design"),
        )
    }
    view = {"accepted_revision": {"revision": 3}, "promoted": {"revision": 3}}
    model = {"journal": [(("etabs_run_analysis", "applied", "{}"), 1), (("etabs_run_design", "applied", "{}"), 1)]}
    got_view, got_model = _restored_expectation(restored, view, model, journal, root)
    assert got_view == {"accepted_revision": {"revision": 5}, "promoted": {"revision": 5}}
    assert got_model["journal"] == [
        (("etabs_run_analysis", "applied", "{}"), 2),
        (("etabs_run_design", "applied", "{}"), 2),
    ]
    plain = [e for e in restored if not (isinstance(e.payload, ev.RunResumed) and e.payload.restored_to_seq)]
    assert _restored_expectation(plain, view, model, journal, root) == (view, model)


_REVIT_WRITE_TOOLS = frozenset(tool.name for tool in worker._revit_stand.TOOLS if tool.effect == "write")
"""The stand tools whose effect is a write (their `step_started` carries an `op_id`)."""


def _revit_writes(calls: Any, root: Path) -> Counter[tuple[str, str]]:
    """The writes of a Revit host ledger as a multiset of (tool, normalized arguments), `op_id` left out.

    A `Counter`, not a set: a write applied twice under two op_ids with the same arguments must differ from the
    uninterrupted run's one application, as in `_journal_counter`. The arguments are normalized with `_norm`
    (the case folder, run id and minted ids masked, `op_id` dropped), so the writes of two different runs --
    whose `op_id`s and minted ids differ by construction -- compare by what was written.
    """
    return Counter(
        (str(call.tool), json.dumps(_norm(dict(call.args), root), sort_keys=True))
        for call in calls
        if str(call.tool) in _REVIT_WRITE_TOOLS
    )


def _check_revit_ledger(
    calls: Any,
    run_id: str,
    events: list[ev.Event],
    root: Path,
    expected: Counter[tuple[str, str]],
    key: tuple[str, int],
) -> None:
    """One Revit case's ledger against its own run: no `op_id` repeats, every write's `op_id` is the one its own
    journal recorded (`step_started` carries it) and equals the engine's `op_id(run_id, path, attempt)` (spec 0001
    AC6, section 4.3.1; a step rerun after a restore gets a new attempt and a new `op_id`, section 4.5.4), and the
    writes are the uninterrupted run's, as a multiset with `op_id` left out.
    """
    op_ids = [str(call.op_id) for call in calls]
    assert len(op_ids) == len(set(op_ids)), f"{key}: an op_id was applied twice"
    journal_writes: dict[str, tuple[str, int]] = {}
    for event in events:
        if event.type is not T.STEP_STARTED or not isinstance(event.payload, ev.StepStarted):
            continue
        if event.payload.kind != "tool" or event.payload.effect != "write":
            continue
        assert event.path is not None, key
        assert event.attempt is not None, key
        assert event.payload.op_id is not None, key
        journal_writes[event.payload.op_id] = (event.path, event.attempt)
    for call in calls:
        if str(call.tool) not in _REVIT_WRITE_TOOLS:
            continue
        step = journal_writes.get(str(call.op_id))
        assert step is not None, f"{key}: ledger write {call.op_id} is not in the run's journal"
        assert str(call.op_id) == _engine_op_id(run_id, step[0], step[1]), (
            f"{key}: ledger op_id {call.op_id} is not the engine op_id of step {step}"
        )
    assert _revit_writes(calls, root) == expected, f"{key}: the resumed run applied different writes"


def test_revit_ledger_check_catches_a_duplicated_write(tmp_path: Path) -> None:
    """The Revit ledger comparison is a multiset within the run: one write applied twice (a second call with the
    same tool and arguments under the rerun attempt's `op_id`, both journaled) must fail it."""
    root = tmp_path / "case"
    run_id = "run_case"
    args: dict[str, Any] = {"model": "revit-synthetic.rvt", "values": [{"value_mm": 500.0}]}
    op_ids = [_engine_op_id(run_id, "1", attempt) for attempt in (1, 2)]
    events = [
        ev.Event(
            seq=number,
            type=T.STEP_STARTED,
            path="1",
            attempt=number,
            at="2026-01-01T00:00:00.000Z",
            payload=ev.StepStarted(
                kind="tool",
                name="revit_set_type_parameter_values",
                args=dict(args),
                args_sha256="0" * 64,
                effect="write",
                op_id=op_ids[number - 1],
            ),
        )
        for number in (1, 2)
    ]
    call_type = worker._revit_stand.LedgerCall
    once = [call_type("revit_set_type_parameter_values", dict(args), op_ids[0], "revit-synthetic.rvt")]
    twice = [*once, call_type("revit_set_type_parameter_values", dict(args), op_ids[1], "revit-synthetic.rvt")]
    expected = _revit_writes(once, root)
    _check_revit_ledger(once, run_id, events[:1], root, expected, ("after_completed", 3))
    with pytest.raises(AssertionError, match="applied different writes"):
        _check_revit_ledger(twice, run_id, events, root, expected, ("after_completed", 3))


def test_revit_host_snapshot_keeps_session_identities(tmp_path: Path) -> None:
    """The crash snapshot carries the identities a Revit session keeps across an engine crash (spec 0011
    section 4.12, AC24): loading it into a rebuilt stand restores the dead host's bound instances, model
    states (model id, revision, fingerprint), units and epochs, not the rebuilt stand's fresh ones."""
    first = worker._revit_stand.build_stand(tmp_path / "first")
    first.host._bump(worker._revit_stand.REVIT_NAME)
    resume_root = tmp_path / "second"
    resume_root.mkdir()
    (resume_root / worker.SNAPSHOT).write_text(json.dumps(worker._host_snapshot(first.host)), encoding="utf-8")
    second = worker._revit_stand.build_stand(resume_root)
    assert second.host._states[worker._revit_stand.REVIT_NAME] != first.host._states[worker._revit_stand.REVIT_NAME]
    worker._load_host_snapshot(second.host, resume_root)
    assert second.host._states == first.host._states
    assert second.host._bound == first.host._bound
    assert second.host._instances == first.host._instances
    assert second.host._units == first.host._units
    assert second.host._epochs == first.host._epochs
    assert (
        second.host._revisions
        == first.host._revisions
        == {worker._revit_stand.ETABS_NAME: 0, worker._revit_stand.REVIT_NAME: 1}
    )
    state = second.host._states[worker._revit_stand.REVIT_NAME]
    assert (state.revision, state.fingerprint) == (1, "fp1")


def _case_design(
    root: Path,
    key: tuple[str, int],
    seq: int,
    expected: Any,
    identities: set[tuple[str, str, str]],
    model: dict[str, Any],
) -> None:
    """One design case: the worker dies at `seq`, this process resumes the run, and it ends as the uninterrupted run."""
    assert _process(worker.run_design_worker, str(root), seq) == worker.CRASH_EXIT, f"the worker did not reach {key}"
    outcome, store = worker.resume_design(root)
    assert outcome.status is RunStatus.COMPLETED, key
    assert outcome.output is not None, key
    _run_id, events = _events(root)
    journal = json.loads((root / "control.json").read_text(encoding="utf-8"))["model"].get("journal", {})
    expected_view, expected_model = _restored_expectation(events, expected, model, journal, root)
    assert _view(outcome.output.model_dump(mode="json"), store) == expected_view, (
        f"{key}: the resumed run ended differently"
    )
    assert _identities(root) == identities, key
    assert _design_model(root) == expected_model, key


def _case_revit(
    root: Path,
    key: tuple[str, int],
    seq: int,
    expected: Any,
    identities: set[tuple[str, str, str]],
    elements: dict[str, str],
    writes: Counter[tuple[str, str]],
) -> None:
    """One Revit case: the worker dies at `seq` (snapshotting its stand host), this process resumes the run with the
    snapshot loaded, and it ends as the uninterrupted run, with no op_id applied twice and the same writes."""
    assert _process(worker.run_revit_worker, str(root), seq) == worker.CRASH_EXIT, f"the worker did not reach {key}"
    outcome, host = worker.resume_revit(root)
    assert outcome.status is RunStatus.COMPLETED, key
    assert outcome.output is not None, key
    store = worker._existing_revit_stand(root).store
    assert _view(outcome.output.model_dump(mode="json"), store) == expected, f"{key}: the resumed run ended differently"
    assert _identities(root) == identities, key
    assert {row["unique_id"]: row["type_name"] for row in host._elements} == elements, key
    run_id, events = _events(root)
    _check_revit_ledger(host.ledger, run_id, events, root, writes, key)


def test_crash_matrix_design(tmp_path: Path) -> None:
    """AC29: `column_design` killed at every step boundary and resumed ends as the uninterrupted steel-only run does:
    the same outcome, step identities and persisted fake model."""
    base = tmp_path / "uninterrupted"
    assert _process(worker.run_design_worker, str(base), None) == 0
    recorded = json.loads((base / worker.OUTCOME).read_text(encoding="utf-8"))
    assert recorded["status"] == RunStatus.COMPLETED.value
    expected = _view(recorded["output"], worker._existing_design_stand(base).store)
    identities, model = _identities(base), _design_model(base)
    cases = _matrix(base)
    assert {point for point, _ in cases} == set(POINTS)  # every point of every step is exercised
    assert len(cases) >= 10
    roots = {key: tmp_path / f"case-{number}" for number, key in enumerate(sorted(cases))}
    with ThreadPoolExecutor(max_workers=LANES) as lanes:
        pending = [
            lanes.submit(_case_design, roots[key], key, cases[key], expected, identities, model)
            for key in sorted(cases)
        ]
        for case in pending:
            case.result()  # re-raises the first failed assertion of a case


def test_crash_matrix_revit(tmp_path: Path) -> None:
    """AC29: `column_revit_update` killed at every step boundary and resumed ends as the uninterrupted run does: the
    same outcome and step identities, the same final stand-host elements, and the same writes applied exactly once
    (each under its own run's journaled `op_id`; see `_check_revit_ledger`)."""
    base = tmp_path / "uninterrupted"
    assert _process(worker.run_revit_worker, str(base), None) == 0
    recorded = json.loads((base / worker.OUTCOME).read_text(encoding="utf-8"))
    assert recorded["status"] == RunStatus.COMPLETED.value
    expected = _view(recorded["output"], worker._existing_revit_stand(base).store)
    identities, elements = _identities(base), recorded["elements"]
    call_type = worker._revit_stand.LedgerCall
    writes = _revit_writes(
        [
            call_type(str(row["tool"]), dict(row["args"]), str(row["op_id"]), row["model"])
            for row in recorded["ledger_calls"]
        ],
        base,
    )
    cases = _matrix(base)
    assert {point for point, _ in cases} == set(POINTS)  # every point of every step is exercised
    assert len(cases) >= 10
    roots = {key: tmp_path / f"case-{number}" for number, key in enumerate(sorted(cases))}
    with ThreadPoolExecutor(max_workers=LANES) as lanes:
        pending = [
            lanes.submit(_case_revit, roots[key], key, cases[key], expected, identities, elements, writes)
            for key in sorted(cases)
        ]
        for case in pending:
            case.result()  # re-raises the first failed assertion of a case
