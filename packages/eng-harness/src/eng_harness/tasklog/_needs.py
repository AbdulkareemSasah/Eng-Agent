"""The needs inventory: `not_found` records joined with their triage files (spec 0015 sections 4.3.1, 4.5.1).

Purpose: `needs_inventory` reads every task's `not_found` records and the matching
`tasklog/triage/<need_id>.jsonl` file, and reports each need's state (`untriaged`, `triaged` or `answered`)
without ever exposing the unreleased `public_en` or the `need_en`: callers print only ids, categories,
targets or gap ids, counts, outcomes, releases and a `public_en` the owner released. A later `triaged`
line replaces the earlier one, so a `public_en` is released only when the latest `triaged` line's hash is
named by a later `public_released` line. Lines that do not validate are skipped here; TLC001 reports them.
Errors: none for a missing folder; `read_triage_lines` raises `ValidationError` for a strict read.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import TypeAdapter, ValidationError

from eng_harness.tasklog._records import (
    Answered,
    NotFound,
    PublicReleased,
    RunAttached,
    TaskOpened,
    TaskRecord,
    Triaged,
    TriageLine,
)

__all__ = [
    "NeedSummary",
    "find_need",
    "forbidden_terms",
    "needs_inventory",
    "read_triage_lines",
    "released_public_en",
    "state_of",
    "task_records_for_need",
    "triage_file_for",
]

NeedState = Literal["untriaged", "triaged", "answered"]
"""The triage state of a need (spec 0015 4.5.1): no triage line, triaged only, or answered."""

_LF = b"\n"
"""Line terminator of the log files (spec 0015 4.2)."""
_RECORDS = TypeAdapter(TaskRecord)
"""Validates task-record lines (spec 0015 4.3)."""
_TRIAGE = TypeAdapter(TriageLine)
"""Validates triage lines (spec 0015 4.3.1)."""


@dataclass(frozen=True)
class NeedSummary:
    """One need of the inventory: identifiers and state only, never the need's or an unreleased text."""

    need_id: str
    task_id: str
    category: str
    target: str | None
    gap_id: str | None
    at: str
    state: NeedState
    outcome: str | None = None
    release: str | None = None
    released_public_en: str | None = None

    @property
    def key(self) -> str:
        """The grouping key of the need: its target, else its gap id, else `-` (spec 0015 4.5.1)."""
        return self.target or self.gap_id or "-"


def triage_file_for(worktree: Path, need_id: str) -> Path:
    """The triage file of `need_id` in the log worktree (spec 0015 4.2)."""
    return worktree / "tasklog" / "triage" / f"{need_id}.jsonl"


def _blobs(path: Path) -> list[bytes]:
    """The non-empty lines of `path`; a missing file has none."""
    if not path.is_file():
        return []
    return [blob for blob in path.read_bytes().split(_LF) if blob.strip()]


def read_triage_lines(triage_file: Path) -> list[TriageLine]:
    """Every line of `triage_file` as a triage line, strictly (spec 0015 4.3.1).

    Raises:
        ValidationError: a stored line is not a valid triage line (TLC001).
    """
    return [_TRIAGE.validate_json(blob) for blob in _blobs(triage_file)]


def _lenient_triage(triage_file: Path) -> list[TriageLine]:
    """The valid lines of `triage_file`; an invalid line is skipped (TLC001 reports it)."""
    lines: list[TriageLine] = []
    for blob in _blobs(triage_file):
        try:
            lines.append(_TRIAGE.validate_json(blob))
        except ValidationError:
            continue
    return lines


def released_public_en(lines: Sequence[TriageLine]) -> str | None:
    """The latest `public_en` when a later `public_released` line releases its exact hash, else None (4.3.1)."""
    latest: Triaged | None = None
    latest_index = -1
    for index, line in enumerate(lines):
        if isinstance(line, Triaged):
            latest, latest_index = line, index
    if latest is None:
        return None
    for line in lines[latest_index + 1 :]:
        if isinstance(line, PublicReleased) and line.public_en_sha256 == latest.public_en_sha256:
            return latest.public_en
    return None


def state_of(lines: Sequence[TriageLine]) -> NeedState:
    """The state of a need from its triage lines: answered, else triaged, else untriaged (spec 0015 4.5.1)."""
    if any(isinstance(line, Answered) for line in lines):
        return "answered"
    if any(isinstance(line, Triaged) for line in lines):
        return "triaged"
    return "untriaged"


def _summary(record: NotFound, worktree: Path) -> NeedSummary:
    """The inventory entry of one `not_found` record, joined with its triage file when one exists."""
    lines = _lenient_triage(triage_file_for(worktree, record.need_id))
    outcome: str | None = None
    release: str | None = None
    for line in lines:
        if isinstance(line, Triaged):
            outcome = line.outcome
        elif isinstance(line, Answered):
            release = line.release
    return NeedSummary(
        need_id=record.need_id,
        task_id=record.task_id,
        category=record.category,
        target=record.target,
        gap_id=record.gap_id,
        at=record.at,
        state=state_of(lines),
        outcome=outcome,
        release=release,
        released_public_en=released_public_en(lines),
    )


def needs_inventory(worktree: Path) -> list[NeedSummary]:
    """Every need of the log worktree, ordered by the `not_found` time then the need id (spec 0015 4.5.1).

    A need id recorded twice keeps its first record. A line that does not validate is skipped; `check`
    reports it as TLC001.
    """
    tasks_dir = worktree / "tasklog" / "tasks"
    if not tasks_dir.is_dir():
        return []
    found: dict[str, NeedSummary] = {}
    for records_file in sorted(tasks_dir.glob("*/*/*/records.jsonl")):
        for blob in _blobs(records_file):
            try:
                record = _RECORDS.validate_json(blob)
            except ValidationError:
                continue
            if isinstance(record, NotFound) and record.need_id not in found:
                found[record.need_id] = _summary(record, worktree)
    return sorted(found.values(), key=lambda need: (need.at, need.need_id))


def find_need(worktree: Path, need_id: str) -> NeedSummary | None:
    """The inventory entry of `need_id`, or None when no task recorded it (spec 0015 6)."""
    for need in needs_inventory(worktree):
        if need.need_id == need_id:
            return need
    return None


def task_records_for_need(worktree: Path, need_id: str) -> list[TaskRecord] | None:
    """The records of the task that recorded `need_id`, or None when no task did (spec 0015 AC29).

    Raises:
        ValidationError: a line of that task's file is not a valid task record (TLC001).
    """
    tasks_dir = worktree / "tasklog" / "tasks"
    if not tasks_dir.is_dir():
        return None
    for records_file in sorted(tasks_dir.glob("*/*/*/records.jsonl")):
        records = [_RECORDS.validate_json(blob) for blob in _blobs(records_file)]
        if any(isinstance(record, NotFound) and record.need_id == need_id for record in records):
            return records
    return None


def forbidden_terms(records: Sequence[TaskRecord]) -> tuple[str, ...]:
    """The project label and model base names known from a need's task (spec 0015 AC29).

    A `public_en` holding one of these terms may not be stored: it would name the client, the project or
    a model file outside `tasklog/`.
    """
    terms: list[str] = []
    for record in records:
        if isinstance(record, TaskOpened) and record.project_label:
            terms.append(record.project_label)
        elif isinstance(record, RunAttached):
            terms.extend(name for name in record.model_files if name)
    return tuple(dict.fromkeys(terms))
