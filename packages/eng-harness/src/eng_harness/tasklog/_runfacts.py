"""Run facts derived read-only from a journal (spec 0015 sections 4.3, 4.8; AC21, AC23).

Purpose: `derive_run_records` folds a run's journal through `JournalReader` and `fold_report` (with the result
store) into the `run_attached` and `run_fact` records of one attachment: a snapshot `run_attached` for a run not
attached yet, one `run_fact` per mappable journal event after the stored `last_seq`, and on a later attachment
an updated `run_attached` after its facts, so `last_seq` always advances over the events just covered (the
terminal refresh of spec 0015 4.8 included). No journal event is written (spec 0015 4.8).
Units: journal seq numbers count from 1; durations stay in the report model and are never copied as text.
Errors: `JournalIntegrityError` from the reader and `ContractError` from the store propagate to the caller.
Values are held by reference only (run ids, journal seqs, codes, result refs, base file names); harness messages
are truncated to 500 characters here and guarded again by the caller before writing.
"""

from collections.abc import Sequence
from typing import Literal, TypedDict

from eng_contract.store import ResultStore

from eng_harness._text import truncate
from eng_harness.journal import Event, EventType, JournalReader
from eng_harness.journal import _events as ev
from eng_harness.report._model import fold_report
from eng_harness.tasklog._records import (
    SEQ_MIN,
    Redaction,
    RunAttached,
    RunFact,
    RunTimings,
    TaskRecord,
)

__all__ = [
    "FAILURE_CAP",
    "MESSAGE_CAP",
    "attached_snapshot",
    "derive_facts",
    "derive_run_records",
    "stored_last_seq",
]

_ZERO_SHA256 = "0" * 64
"""`prev_sha256` placeholder: the store assigns the real seq and chain value at append (spec 0015 4.2)."""
_BY = "harness"
"""The `by` of every harness-derived record (spec 0015 4.3)."""
_SCHEMA: Literal["harness.tasklog_record/1"] = "harness.tasklog_record/1"
"""Schema of a stored task record (spec 0015 4.3)."""
MESSAGE_CAP = 500
"""A derived message is capped at this many characters (spec 0015 4.8)."""
FAILURE_CAP = 50
"""At most this many step failures become facts per attachment; the rest are counted (spec 0015 4.8)."""
_EXIT_BY_STATUS = {"COMPLETED": 0, "FAILED": 1, "PAUSED": 10, "NEEDS_ENGINEER": 11}
"""The command-line exit code a run status stands for, by reference to the exit table (spec 0015 12.2)."""
_FULL_POLICY = "full"
"""The only policy under which model file names and owner text are copied (spec 0015 4.3, 4.8)."""


def stored_last_seq(records: Sequence[TaskRecord], run_id: str) -> int:
    """The highest `last_seq` stored for `run_id`, or 0 when the run was never attached (spec 0015 4.8)."""
    last = 0
    for record in records:
        if isinstance(record, RunAttached) and record.run_id == run_id:
            last = max(last, record.last_seq)
    return last


class _Common(TypedDict):
    """The common fields of a derived record, with their model types (spec 0015 4.3)."""

    schema: Literal["harness.tasklog_record/1"]
    task_id: str
    seq: int
    at: str
    by: str
    policy: Literal["full", "sanitized"]
    redactions: list[Redaction]
    prev_sha256: str


def _common(task_id: str, at: str, policy: Literal["full", "sanitized"]) -> _Common:
    """The common fields of a derived record; `seq` and `prev_sha256` are assigned at append (spec 0015 4.3)."""
    return {
        "schema": _SCHEMA,
        "task_id": task_id,
        "seq": SEQ_MIN,
        "at": at,
        "by": _BY,
        "policy": policy,
        "redactions": [],
        "prev_sha256": _ZERO_SHA256,
    }


def attached_snapshot(
    task_id: str, at: str, policy: Literal["full", "sanitized"], reader: JournalReader, store: ResultStore
) -> RunAttached:
    """The current `run_attached` snapshot of the reader's run, folded from the journal and the store (4.8).

    Raises:
        JournalIntegrityError: the journal fails verification.
        ContractError: a result the journal references is not in the store.
    """
    model = fold_report(reader, store)
    view = model.run
    files = [saved.saved.file_name for saved in reader.models()] if policy == _FULL_POLICY else []
    return RunAttached(
        **_common(task_id, at, policy),
        kind="run_attached",
        run_id=view.run_id,
        workflow=view.workflow,
        status=view.status,
        exit_code=_EXIT_BY_STATUS.get(view.status),
        event_count=model.event_count,
        last_seq=model.event_count,
        chain_sha256=model.chain_sha256,
        report=f"runs/{view.run_id}/report/report.html",
        unreleased_tools=dict(view.unreleased_tools),
        timings=RunTimings(
            machine_ms=model.timings.machine_ms,
            waiting_ms=model.timings.waiting_ms,
            resumes=model.timings.resumes,
        ),
        model_files=files,
    )


def _code_of(payload: object) -> str | None:
    """The error code of a `step_failed` payload, by reference to its envelope (spec 0015 4.8)."""
    error = getattr(payload, "error", None)
    code = getattr(error, "code", None)
    if code is not None:
        return str(code)
    harness_code = getattr(error, "harness_code", None)
    return str(harness_code) if harness_code is not None else None


def _field_of(payload: object) -> str | None:
    """The `field` of a failure envelope, when it carries one (spec 0015 4.8)."""
    field = getattr(getattr(payload, "error", None), "field", None)
    return str(field) if field is not None else None


def _owner_text(payload: ev.ApprovalResolved, policy: Literal["full", "sanitized"]) -> str | None:
    """The engineer's own reasons, under the full policy only, capped (spec 0015 4.3, 4.8)."""
    if policy != _FULL_POLICY:
        return None
    parts = [payload.reason] if payload.reason else []
    parts += [f"{item}: {text}" for item, text in sorted(payload.item_reasons.items())]
    if not parts:
        return None
    return truncate(" ".join(parts), MESSAGE_CAP)


def fact_for(task_id: str, at: str, policy: Literal["full", "sanitized"], run_id: str, event: Event) -> RunFact | None:
    """The `run_fact` of one journal event, or None when the event maps to no fact (spec 0015 4.8).

    A `step_completed` of the change-set check maps to needs, not to a fact (`_runneeds`), so it is left to the
    caller here; every other `step_completed` maps to nothing either.
    """
    payload = event.payload
    where = f" at step {event.path}" if event.path else ""
    code: str | None = None
    field: str | None = None
    reason: str | None = None
    owner_text: str | None = None
    if isinstance(payload, ev.StepFailed):
        code = _code_of(payload)
        field = _field_of(payload)
        summary = f"Step failed{where} with code {code}."
    elif isinstance(payload, ev.RunEscalated):
        reason = payload.reason
        summary = f"Run escalated ({payload.reason})."
        if policy == _FULL_POLICY:
            summary = f"{summary} {truncate(payload.detail, MESSAGE_CAP)}"
    elif isinstance(payload, ev.StepReconciled):
        summary = f"Step reconciled{where} ({payload.outcome})."
    elif isinstance(payload, ev.ApprovalResolved):
        rejected = ", ".join(payload.rejected_items)
        summary = f"Approval {payload.decision} recorded."
        if rejected:
            summary = f"{summary} Rejected items: {rejected}."
        owner_text = _owner_text(payload, policy)
    elif isinstance(payload, ev.RunCompleted):
        summary = "Run completed."
    elif isinstance(payload, ev.RunFailed):
        reason = payload.reason
        summary = f"Run failed ({payload.reason})."
    elif isinstance(payload, ev.SignedOff):
        summary = "Run signed off."
    else:
        return None
    return RunFact(
        **_common(task_id, at, policy),
        kind="run_fact",
        run_id=run_id,
        journal_seq=event.seq,
        event=event.type.value,
        summary_en=truncate(summary, MESSAGE_CAP),
        code=code,
        field=field,
        reason=reason,
        owner_text=owner_text,
    )


def derive_facts(
    task_id: str, at: str, policy: Literal["full", "sanitized"], run_id: str, events: Sequence[Event]
) -> list[RunFact]:
    """The facts of `events` in seq order, with step failures capped per attachment (spec 0015 4.8).

    Past `FAILURE_CAP` failures, one counting fact stands for the rest: it names no value, only that more
    failures followed in the same attachment range, so the count stays in the journal by reference.
    """
    facts: list[RunFact] = []
    failures = 0
    overflow_at: int | None = None
    for event in events:
        if isinstance(event.payload, ev.StepFailed):
            failures += 1
            if failures > FAILURE_CAP:
                overflow_at = overflow_at if overflow_at is not None else event.seq
                continue
        fact = fact_for(task_id, at, policy, run_id, event)
        if fact is not None:
            facts.append(fact)
    if overflow_at is not None:
        facts.append(
            RunFact(
                **_common(task_id, at, policy),
                kind="run_fact",
                run_id=run_id,
                journal_seq=overflow_at,
                event=EventType.STEP_FAILED.value,
                summary_en="Further failed steps in this attachment were not recorded one by one.",
            )
        )
    return facts


def derive_run_records(
    task_id: str,
    at: str,
    policy: Literal["full", "sanitized"],
    reader: JournalReader,
    store: ResultStore,
    existing: Sequence[TaskRecord],
) -> list[TaskRecord]:
    """The records one attachment appends now: incremental by the stored `last_seq` (spec 0015 4.8, AC21).

    Nothing is returned when the stored records already cover the journal. A first attachment opens with the
    `run_attached` snapshot; a later one refreshes it after its facts, advancing `last_seq` over every new event.

    Raises:
        JournalIntegrityError: the journal fails verification.
        ContractError: a result the journal references is not in the store.
    """
    header = reader.header()
    last = stored_last_seq(existing, header.run_id)
    fresh = [event for event in reader.events() if event.seq > last]
    if not fresh:
        return []
    prior = any(isinstance(record, RunAttached) and record.run_id == header.run_id for record in existing)
    facts: list[TaskRecord] = list(derive_facts(task_id, at, policy, header.run_id, fresh))
    if not prior:
        return [attached_snapshot(task_id, at, policy, reader, store), *facts]
    return [*facts, attached_snapshot(task_id, at, policy, reader, store)]
