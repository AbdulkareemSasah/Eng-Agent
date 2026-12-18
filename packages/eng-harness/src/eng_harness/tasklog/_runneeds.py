"""Needs derived from a run's journal (spec 0015 sections 4.3, 4.8; AC22, AC40).

Purpose: `derive_needs` turns the `not_found` rows of the run-fact mapping into `not_found` records: step failures
by code (`NOT_IMPLEMENTED` with the gap its message names, `INVALID_ARGUMENT` on the tool field, `HOST_LOCKED` and
`TIMEOUT_NO_EFFECT`, `CALC_NOT_APPROVED` and `CALC_WITHDRAWN`), the issues of a completed
`harness.change_set_check/1` step (each `NOT_IMPLEMENTED` and `SOURCE_MISSING` issue), and the two escalations
that name a missing capability (`unhandled_error`, `host_state_mismatch`). Values stay by reference: the need
cites the journal event and, for a check issue, the stored result and score position.
Units: messages are capped at 500 characters; a need's ordinal follows the task's stored needs (spec 0015 4.2).
Errors: `ContractError` from the store (a referenced check result that is not stored) propagates to the caller.
Limit: a `NOT_IMPLEMENTED` failure whose message names no gap yields no need, because a gap id is never invented
(the journal carries no gap field on a failure envelope); its `run_fact` is still recorded by `_runfacts`.
"""

import re
from collections.abc import Sequence
from typing import Literal

from eng_contract.refs import parse_ref
from eng_contract.store import ResultStore

from eng_harness._text import truncate
from eng_harness.journal import Event, JournalReader
from eng_harness.journal import _events as ev
from eng_harness.kinds.edit_cycle import ChangeSetCheck
from eng_harness.tasklog._ids import new_need_id
from eng_harness.tasklog._records import SEQ_MIN, NotFound, NotFoundDetail, TaskRecord
from eng_harness.tasklog._runfacts import FAILURE_CAP, MESSAGE_CAP, stored_last_seq

__all__ = ["derive_needs", "fresh_events"]

_ZERO_SHA256 = "0" * 64
"""`prev_sha256` placeholder: the store assigns the real seq and chain value at append (spec 0015 4.2)."""
_BY = "harness"
"""The `by` of every harness-derived record (spec 0015 4.3)."""
_SCHEMA: Literal["harness.tasklog_record/1"] = "harness.tasklog_record/1"
"""Schema of a stored task record (spec 0015 4.3)."""
_FULL_POLICY = "full"
"""The only policy under which an escalation detail is copied into a need (spec 0015 4.8)."""
_GAP_TOKEN = re.compile(r"\b[A-Z]{1,3}-G?\d+\b")
"""A gap id as failure messages name it (`SG-7`, `SP-4`, `H-G1`, `EC-G2`); never invented when absent."""
_CHANGE_SET_KIND = "harness.change_set_check/1"
"""The stored kind whose issues become needs (spec 0015 4.8)."""
_FIRST_NEED = 1
"""The ordinal of a task's first need (spec 0015 4.2)."""
_ORDINAL_STEP = 1
"""Step between consecutive need ordinals (spec 0015 4.2)."""
_HOST_CODES = frozenset({"HOST_LOCKED", "TIMEOUT_NO_EFFECT"})
"""Failure codes that map to `host_limitation` (spec 0015 4.8)."""
_CALC_CODES = frozenset({"CALC_NOT_APPROVED", "CALC_WITHDRAWN"})
"""Failure codes that map to `calc_not_approved` (spec 0015 4.8)."""
_TOOL_FIELD = "tool"
"""The failure field that maps `INVALID_ARGUMENT` to `tool_not_on_allowlist` (spec 0002 section 6)."""
_Category = Literal[
    "no_workflow",
    "tool_not_on_allowlist",
    "no_edit_kind",
    "not_implemented",
    "no_calc",
    "calc_not_approved",
    "no_code_pack_check",
    "host_limitation",
    "server_limitation",
    "value_without_source",
    "harness_unavailable",
    "harness_defect",
    "other",
]
"""A `not_found` category of the record model (spec 0015 4.3); callers pass only these values."""
_ESCALATION_CATEGORIES: dict[str, _Category] = {
    "unhandled_error": "harness_defect",
    "host_state_mismatch": "host_limitation",
}
"""Escalation reasons that map to a need category (spec 0015 4.8)."""


def fresh_events(reader: JournalReader, existing: Sequence[TaskRecord]) -> list[Event]:
    """The journal events after the stored `last_seq` of the reader's run (spec 0015 4.8, AC21)."""
    last = stored_last_seq(existing, reader.header().run_id)
    return [event for event in reader.events() if event.seq > last]


def _code_of(payload: ev.StepFailed) -> str | None:
    """The failure code of a `step_failed` payload (spec 0015 4.8)."""
    code = getattr(payload.error, "code", None)
    if code is not None:
        return str(code)
    harness_code = getattr(payload.error, "harness_code", None)
    return str(harness_code) if harness_code is not None else None


def _field_of(payload: ev.StepFailed) -> str | None:
    """The `field` of a failure envelope, when it carries one (spec 0015 4.8)."""
    field = getattr(payload.error, "field", None)
    return str(field) if field is not None else None


def _message_of(payload: ev.StepFailed) -> str:
    """The failure message of a `step_failed` payload (the gap token, when named, lives in it)."""
    return str(getattr(payload.error, "message", ""))


class _Needs:
    """Builds `not_found` records for one task, numbering needs after the ones already stored."""

    def __init__(
        self, task_id: str, at: str, policy: Literal["full", "sanitized"], existing: Sequence[TaskRecord]
    ) -> None:
        """Start after the task's stored needs, so a re-attachment never reuses a need id (spec 0015 4.2)."""
        self._task_id, self._at, self._policy = task_id, at, policy
        self._ordinal = sum(1 for record in existing if isinstance(record, NotFound)) + _FIRST_NEED
        self.records: list[NotFound] = []

    def add(
        self,
        category: _Category,
        need_en: str,
        *,
        run_id: str,
        journal_seq: int,
        target: str | None = None,
        gap_id: str | None = None,
        code: str | None = None,
        extra_evidence: Sequence[str] = (),
        detail: NotFoundDetail | None = None,
        blocking: bool = True,
    ) -> None:
        """Append one need citing its journal event by reference (spec 0015 4.3, 4.8)."""
        self.records.append(
            NotFound(
                schema=_SCHEMA,
                task_id=self._task_id,
                seq=SEQ_MIN,
                at=self._at,
                by=_BY,
                policy=self._policy,
                redactions=[],
                prev_sha256=_ZERO_SHA256,
                kind="not_found",
                need_id=new_need_id(self._task_id, self._ordinal),
                category=category,
                need_en=truncate(need_en, MESSAGE_CAP),
                target=target,
                gap_id=gap_id,
                code=code,
                evidence=[f"run:{run_id}#seq={journal_seq}", *extra_evidence],
                detail=detail,
                blocking=blocking,
            )
        )
        self._ordinal += _ORDINAL_STEP


def _step_names(events: Sequence[Event], earlier: Sequence[Event]) -> dict[tuple[str | None, int | None], str]:
    """Step names by (path, attempt) from every `step_started` known, earlier events included (4.8 targets)."""
    names: dict[tuple[str | None, int | None], str] = {}
    for event in [*earlier, *events]:
        if isinstance(event.payload, ev.StepStarted):
            names[(event.path, event.attempt)] = event.payload.name
    return names


def _from_failure(needs: _Needs, event: Event, run_id: str, names: dict[tuple[str | None, int | None], str]) -> None:
    """The need of one `step_failed` event, when its code maps to one (spec 0015 4.8)."""
    payload = event.payload
    if not isinstance(payload, ev.StepFailed):
        return
    code = _code_of(payload)
    target = names.get((event.path, event.attempt))
    if code == "NOT_IMPLEMENTED":
        match = _GAP_TOKEN.search(_message_of(payload))
        if match is None:
            return
        needs.add(
            "not_implemented",
            "A step failed because a needed capability is not implemented.",
            run_id=run_id,
            journal_seq=event.seq,
            target=target,
            gap_id=match.group(0),
            code=code,
            detail=NotFoundDetail(step_path=event.path),
        )
    elif code == "INVALID_ARGUMENT" and _field_of(payload) == _TOOL_FIELD:
        needs.add(
            "tool_not_on_allowlist",
            "A tool this run called is not on the allowlist.",
            run_id=run_id,
            journal_seq=event.seq,
            target=target,
            code=code,
            detail=NotFoundDetail(field=_TOOL_FIELD, step_path=event.path),
        )
    elif code in _HOST_CODES:
        needs.add(
            "host_limitation",
            "The host program limited the run.",
            run_id=run_id,
            journal_seq=event.seq,
            target=target,
            code=code,
            detail=NotFoundDetail(step_path=event.path),
        )
    elif code in _CALC_CODES:
        needs.add(
            "calc_not_approved",
            "A calc this run needed is not approved for this use.",
            run_id=run_id,
            journal_seq=event.seq,
            target=target,
            code=code,
            detail=NotFoundDetail(step_path=event.path),
        )


def _from_check(needs: _Needs, event: Event, run_id: str, store: ResultStore) -> None:
    """The needs of one completed change-set check step: its `NOT_IMPLEMENTED` and `SOURCE_MISSING` issues."""
    payload = event.payload
    if not isinstance(payload, ev.StepCompleted):
        return
    ref = payload.result.ref if payload.result is not None else payload.output_ref
    if ref is None:
        return
    result_id = parse_ref(ref)[0]
    record = store.get(result_id)
    if record.kind != _CHANGE_SET_KIND:
        return
    check = ChangeSetCheck.model_validate(store.payload(result_id))
    kinds = {item.item_id: item.kind for item in check.resolved}
    for index, issue in enumerate(check.issues):
        if issue.code not in ("NOT_IMPLEMENTED", "SOURCE_MISSING"):
            continue
        kind = kinds.get(issue.item_id)
        category: _Category = "not_implemented" if issue.code == "NOT_IMPLEMENTED" else "value_without_source"
        need_en = (
            "A change-set item is not implemented."
            if category == "not_implemented"
            else "A change-set item has no source value."
        )
        needs.add(
            category,
            need_en,
            run_id=run_id,
            journal_seq=event.seq,
            target=kind if kind is not None else issue.item_id,
            gap_id=issue.gap,
            code=issue.code,
            extra_evidence=[f"{result_id}#/issues/{index}"],
            detail=NotFoundDetail(
                kind=kind,
                step_path=event.path,
                message_en=truncate(issue.detail, MESSAGE_CAP),
            ),
            blocking=issue.severity == "error",
        )


def _from_escalation(needs: _Needs, event: Event, run_id: str, policy: Literal["full", "sanitized"]) -> None:
    """The need of one `run_escalated` event, when its reason maps to one (spec 0015 4.8)."""
    payload = event.payload
    if not isinstance(payload, ev.RunEscalated):
        return
    category = _ESCALATION_CATEGORIES.get(payload.reason)
    if category is None:
        return
    detail = NotFoundDetail(message_en=truncate(payload.detail, MESSAGE_CAP)) if policy == _FULL_POLICY else None
    needs.add(
        category,
        f"The run escalated ({payload.reason}).",
        run_id=run_id,
        journal_seq=event.seq,
        code=payload.reason,
        detail=detail,
    )


def derive_needs(
    task_id: str,
    at: str,
    policy: Literal["full", "sanitized"],
    reader: JournalReader,
    store: ResultStore,
    existing: Sequence[TaskRecord],
) -> list[NotFound]:
    """The `not_found` records of the run's fresh events (spec 0015 4.8, AC22).

    Only events after the stored `last_seq` are read, so a re-attachment derives nothing twice (AC21);
    step failures past the per-attachment cap of `_runfacts` yield no need here either.

    Raises:
        ContractError: a referenced check result is not in the store.
    """
    run_id = reader.header().run_id
    all_events = reader.events()
    last = stored_last_seq(existing, run_id)
    fresh = [event for event in all_events if event.seq > last]
    names = _step_names(fresh, [event for event in all_events if event.seq <= last])
    needs = _Needs(task_id, at, policy, existing)
    failures = 0
    for event in fresh:
        if isinstance(event.payload, ev.StepFailed):
            failures += 1
            if failures > FAILURE_CAP:
                continue
            _from_failure(needs, event, run_id, names)
        elif isinstance(event.payload, ev.StepCompleted):
            _from_check(needs, event, run_id, store)
        elif isinstance(event.payload, ev.RunEscalated):
            _from_escalation(needs, event, run_id, policy)
    return needs.records
