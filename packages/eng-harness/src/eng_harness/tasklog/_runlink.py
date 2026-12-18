"""The link between `run`/`resume` and the task log (spec 0015 sections 4.5.3, 4.6; AC28).

Purpose: `resolve_task_id` finds the task a run belongs to (`--task`, else `ENG_TASK_ID`, else the open task in
`current.json`), `refusal_text` is the `require_task` refusal of a run without one, and `attach_run_quietly`
attaches the run at start and at exit through the same derivation as `attach-run` (`_runfacts`, `_runneeds`),
writing an opening `run_attached` snapshot while the journal does not exist yet. Units: none besides the
record fields of spec 0015 4.3.
Errors: the quiet attach swallows every failure by design: a run's exit code is never changed by the log, and a
later `attach-run` retries the same incremental derivation. With no `[tasklog]` section nothing is resolved,
refused or attached (tests, CI and acceptance scripts are exempt, spec 0015 4.6).
"""

import contextlib
import datetime
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

from eng_contract.ids import Clock, IdSource
from eng_contract.store import LocationClass, ResultStore, Workspace
from pydantic import TypeAdapter

from eng_harness._kinds import HARNESS_KINDS
from eng_harness.cli._config import TasklogSection
from eng_harness.journal import JournalReader
from eng_harness.tasklog._guard import guard_record
from eng_harness.tasklog._records import SEQ_MIN, RunAttached, RunTimings, TaskClosed, TaskRecord
from eng_harness.tasklog._runfacts import derive_run_records
from eng_harness.tasklog._runneeds import derive_needs
from eng_harness.tasklog._store import append_record

__all__ = ["attach_run_quietly", "refusal_text", "resolve_task_id"]

_ZERO_SHA256 = "0" * 64
"""`prev_sha256` placeholder, and the chain of a run with no events yet (spec 0015 4.3)."""
_SCHEMA: Literal["harness.tasklog_record/1"] = "harness.tasklog_record/1"
"""Schema of a stored task record (spec 0015 4.3)."""
_BY = "harness"
"""The `by` of every harness-derived record (spec 0015 4.3)."""
_TASK_ENV = "ENG_TASK_ID"
"""The environment variable that names the open task without an option (spec 0015 4.5.1)."""
_RUNNING = "RUNNING"
"""The status of the opening snapshot, written before the journal exists (spec 0015 4.5.3)."""
_RECORDS = TypeAdapter(TaskRecord)
"""Validates stored task records (spec 0015 4.3)."""
_AT_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
"""Format of the `at` field of a record (spec 0015 4.3)."""


def _now_utc_str(clock: Clock) -> str:
    """Format the clock's time as `YYYY-MM-DDTHH:MM:SSZ` (spec 0015 4.3), without locale formats."""
    seconds = clock.now_ms() // 1000
    moment = datetime.datetime.fromtimestamp(seconds, tz=datetime.UTC)
    return (
        f"{moment.year:04d}-{moment.month:02d}-{moment.day:02d}"
        f"T{moment.hour:02d}:{moment.minute:02d}:{moment.second:02d}Z"
    )


def resolve_task_id(
    section: TasklogSection | None, explicit: str | None, environ: Mapping[str, str], workspace: Path
) -> str | None:
    """The task of a run: `--task`, else `ENG_TASK_ID`, else `current.json`; None without a `[tasklog]` section."""
    if section is None:
        return None
    if explicit:
        return explicit
    from_env = environ.get(_TASK_ENV)
    if from_env:
        return from_env
    current = workspace / ".eng" / "tasklog" / "current.json"
    if current.is_file():
        try:
            data = json.loads(current.read_text(encoding="utf-8"))
        except OSError, json.JSONDecodeError:
            return None
        if isinstance(data, dict) and isinstance(data.get("task_id"), str) and data["task_id"]:
            return str(data["task_id"])
    return None


def refusal_text(section: TasklogSection | None, task_id: str | None) -> str | None:
    """The `require_task` refusal of a run without a task, else None (spec 0015 4.5.3, AC28)."""
    if section is None or not section.require_task or task_id is not None:
        return None
    return "run refused: require_task is true and no open task (pass --task, set ENG_TASK_ID, or open a task)"


def _records_file(section: TasklogSection, workspace: Path, task_id: str) -> Path | None:
    """The records file of `task_id` in the log worktree, when it exists (spec 0015 4.2)."""
    worktree = Path(section.worktree) if section.worktree else workspace / ".eng" / "tasklog" / "worktree"
    matches = sorted((worktree / "tasklog" / "tasks").glob(f"*/*/{task_id}/records.jsonl"))
    return matches[0] if matches else None


def _read_records(records_file: Path) -> list[TaskRecord]:
    """The stored records of a task file (spec 0015 4.3)."""
    return [_RECORDS.validate_json(line) for line in records_file.read_bytes().split(b"\n") if line]


def _locks_dir(workspace: Path) -> Path:
    """The lock folder of the log worktree's tasks (spec 0015 4.2)."""
    return workspace / ".eng" / "tasklog" / "locks"


def _opening_record(section: TasklogSection, task_id: str, run_id: str, clock: Clock, workflow: str) -> RunAttached:
    """The opening snapshot of a run whose journal does not exist yet: no events covered (spec 0015 4.5.3)."""
    return RunAttached(
        schema=_SCHEMA,
        task_id=task_id,
        seq=SEQ_MIN,
        at=_now_utc_str(clock),
        by=_BY,
        policy=section.policy,
        redactions=[],
        prev_sha256=_ZERO_SHA256,
        kind="run_attached",
        run_id=run_id,
        workflow=workflow,
        status=_RUNNING,
        exit_code=None,
        event_count=0,
        last_seq=0,
        chain_sha256=_ZERO_SHA256,
        report=f"runs/{run_id}/report/report.html",
        unreleased_tools={},
        timings=RunTimings(machine_ms=0, waiting_ms=0, resumes=0),
        model_files=[],
    )


def _attach(
    workspace: Path,
    section: TasklogSection,
    task_id: str,
    run_id: str,
    clock: Clock,
    ids: IdSource,
    *,
    opening: bool,
    workflow: str,
) -> None:
    """Attach `run_id` to `task_id` now: the opening snapshot, else the incremental derivation (4.8)."""
    records_file = _records_file(section, workspace, task_id)
    if records_file is None:
        return
    locks = _locks_dir(workspace)
    run_dir = workspace / "runs" / run_id
    if not (run_dir / "journal.sqlite").is_file():
        if opening:
            append_record(records_file, locks, guard_record(_opening_record(section, task_id, run_id, clock, workflow)))
        return
    existing = _read_records(records_file)
    store = ResultStore(Workspace(root=workspace, classification=LocationClass.LOCAL), HARNESS_KINDS, ids, clock)
    at = _now_utc_str(clock)
    with contextlib.closing(JournalReader(run_dir)) as reader:
        derived = derive_run_records(task_id, at, section.policy, reader, store, existing)
        needs = (
            []
            if any(isinstance(record, TaskClosed) for record in existing)
            else derive_needs(task_id, at, section.policy, reader, store, existing)
        )
    for record in [*derived, *needs]:
        append_record(records_file, locks, guard_record(record))


def attach_run_quietly(
    workspace: Path,
    section: TasklogSection,
    task_id: str,
    run_id: str,
    clock: Clock,
    ids: IdSource,
    *,
    opening: bool = False,
    workflow: str = "",
) -> None:
    """Attach a run without ever failing the run itself: every failure stays for a later `attach-run` (4.5.3)."""
    try:
        _attach(workspace, section, task_id, run_id, clock, ids, opening=opening, workflow=workflow)
    except Exception:  # plan 0015 T11: the log must never change a run's outcome
        return
