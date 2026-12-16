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
0001 section 4.5.4), the Revit stand host's elements and ledger op_ids for the Revit run, in which no op_id repeats:
no write was applied twice. The cases run four at a time, each worker in a process of its own; nothing here is timed.
"""

from __future__ import annotations

import importlib
import json
import multiprocessing
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from eng_contract.store import ResultStore

from eng_harness.engine import RunStatus
from eng_harness.journal import EventType, JournalReader
from eng_harness.journal import _events as ev

worker: Any = importlib.import_module("replay.column_design._worker")
"""The worker module under its runtime name: a static import would give the file a second module name for mypy, and
the spawned worker finds `replay.column_design._worker` through the `tests` folder on the inherited path."""
T = EventType
POINTS = ("before_started", "after_started", "after_completed")
LANES = 4
"""The cases run this many at a time (one crash worker and one resume each)."""


def _process(target: Any, *args: Any) -> int | None:
    """Run `target` in a process of its own (started by `spawn`, so it shares nothing) and wait for it to end."""
    process = multiprocessing.get_context("spawn").Process(target=target, args=args)
    process.start()
    process.join()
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


def test_journal_counter_catches_a_duplicated_write(tmp_path: Path) -> None:
    """The journal comparison is a multiset: one write applied twice (a second entry with the same tool, status
    and inputs under another op_id) must differ from one application, and a repeated session call must not."""
    root = tmp_path / "case"
    write = {
        "tool": "etabs_assign_frame_sections",
        "status": "applied",
        "inputs": {"items": [{"name": "C1", "section": "60x60"}], "op_id": "op-1"},
    }
    once = {"op-1": write}
    twice = {"op-1": write, "op-2": {**write, "inputs": {**write["inputs"], "op_id": "op-2"}}}
    assert _journal_counter(twice, root) != _journal_counter(once, root)
    opened = {"tool": "etabs_open_model", "status": "applied", "inputs": {"path": str(root / "original.EDB")}}
    assert _journal_counter({**once, "op-3": opened}, root) == _journal_counter(once, root)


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
    assert _view(outcome.output.model_dump(mode="json"), store) == expected, f"{key}: the resumed run ended differently"
    assert _identities(root) == identities, key
    assert _design_model(root) == model, key


def _case_revit(
    root: Path,
    key: tuple[str, int],
    seq: int,
    expected: Any,
    identities: set[tuple[str, str, str]],
    elements: dict[str, str],
    ledger: list[str],
) -> None:
    """One Revit case: the worker dies at `seq` (snapshotting its stand host), this process resumes the run with the
    snapshot loaded, and it ends as the uninterrupted run, with no op_id applied twice."""
    assert _process(worker.run_revit_worker, str(root), seq) == worker.CRASH_EXIT, f"the worker did not reach {key}"
    outcome, host = worker.resume_revit(root)
    assert outcome.status is RunStatus.COMPLETED, key
    assert outcome.output is not None, key
    store = worker._existing_revit_stand(root).store
    assert _view(outcome.output.model_dump(mode="json"), store) == expected, f"{key}: the resumed run ended differently"
    assert _identities(root) == identities, key
    assert {row["unique_id"]: row["type_name"] for row in host._elements} == elements, key
    op_ids = [call.op_id for call in host.ledger]
    assert len(op_ids) == len(set(op_ids)), f"{key}: an op_id was applied twice"
    assert op_ids == ledger, key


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
    same outcome and step identities, the same final stand-host elements, and every op_id applied exactly once."""
    base = tmp_path / "uninterrupted"
    assert _process(worker.run_revit_worker, str(base), None) == 0
    recorded = json.loads((base / worker.OUTCOME).read_text(encoding="utf-8"))
    assert recorded["status"] == RunStatus.COMPLETED.value
    expected = _view(recorded["output"], worker._existing_revit_stand(base).store)
    identities, elements, ledger = _identities(base), recorded["elements"], recorded["ledger"]
    cases = _matrix(base)
    assert {point for point, _ in cases} == set(POINTS)  # every point of every step is exercised
    assert len(cases) >= 10
    roots = {key: tmp_path / f"case-{number}" for number, key in enumerate(sorted(cases))}
    with ThreadPoolExecutor(max_workers=LANES) as lanes:
        pending = [
            lanes.submit(_case_revit, roots[key], key, cases[key], expected, identities, elements, ledger)
            for key in sorted(cases)
        ]
        for case in pending:
            case.result()  # re-raises the first failed assertion of a case
