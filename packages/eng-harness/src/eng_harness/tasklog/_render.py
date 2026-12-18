"""Deterministic STORY.md rendering of one task (spec 0015 §4.9, AC20).

Purpose: `render_story` turns the records of one task into the seven-part STORY.md: header table, request, story in
seq order, what was not found, what was done instead, runs, and outcome. Owner words are written verbatim in a
backtick fence longer than any backtick run in the text, followed by the agent's gloss; nothing else is wrapped.
Units: none; the output is Markdown text with LF line endings and no byte-order mark.
Errors: `ValueError` when the records are empty, do not open with `task_opened`, or name more than one task.
"""

import re
from collections.abc import Sequence

from eng_harness.tasklog._records import (
    DidInstead,
    Handoff,
    Narration,
    NotFound,
    OwnerWords,
    Problem,
    RunAttached,
    RunFact,
    RunRefused,
    Searched,
    TaskClosed,
    TaskOpened,
    TaskRecord,
    WithheldAfter,
)

__all__ = ["render_story"]

_FENCE_MIN = 3
"""Shortest backtick fence of an owner-words block (CommonMark needs three or more)."""
_FENCE_STEP = 1
"""A fence is one backtick longer than the longest backtick run in the text."""
_EMPTY_RUN = 0
"""Length of the longest backtick run of a text with none."""
_FENCE_INFO = "text"
"""Info string of an owner-words fence (spec 0015 §4.9)."""
_CELL_EMPTY = "-"
"""Table cell for an absent value."""
_OPEN_STATUS = "OPEN"
"""Status shown while the task has no `task_closed` record."""
_BACKTICK_RUN = re.compile(r"`+")


def _sort_key(record: TaskRecord) -> int:
    """The sequence number that orders the story."""
    return record.seq


def _cell(value: str | int | None) -> str:
    """A table cell: an absent value becomes `-`, a pipe is escaped and a line break becomes a space."""
    if value is None or value == "":
        return _CELL_EMPTY
    return str(value).replace("\n", " ").replace("|", "\\|")


def _fence(text: str) -> str:
    """A backtick fence longer than any backtick run in `text` (spec 0015 §4.9)."""
    longest = max((len(run) for run in _BACKTICK_RUN.findall(text)), default=_EMPTY_RUN)
    return "`" * max(_FENCE_MIN, longest + _FENCE_STEP)


def _owner_block(record: OwnerWords) -> str:
    """The owner words verbatim in a fenced block, then the labelled gloss (spec 0015 §4.9)."""
    fence = _fence(record.text)
    gloss = record.gloss_en if record.gloss_en else "none recorded"
    return f"{fence}{_FENCE_INFO}\n{record.text}\n{fence}\n\nAgent's gloss: {gloss}"


def _sentence(record: TaskRecord) -> str:
    """The one English sentence of a non-owner-words record (spec 0015 §4.9 (3))."""
    match record:
        case TaskOpened():
            return f"The task was opened: {record.title_en}"
        case Narration():
            return record.text_en
        case Searched():
            return f"Searched {record.where} for {record.for_en}: {record.result}. {record.detail_en}"
        case NotFound():
            return f"Not found: {record.need_en} (need {record.need_id}, category {record.category})."
        case DidInstead():
            return f"Did instead ({record.way}): {record.text_en}"
        case Problem():
            return f"Problem: {record.text_en}"
        case Handoff():
            return f"Handed off to {record.to}. Done: {record.done_en} Left: {record.left_en} Why: {record.why_en}"
        case RunRefused():
            return f"Run {record.workflow} was refused: {record.message_en} (code {record.code})."
        case RunAttached():
            return f"Run {record.run_id} ({record.workflow}) is attached with status {record.status}."
        case RunFact():
            return f"Run {record.run_id} journal event {record.event}: {record.summary_en}"
        case TaskClosed():
            return f"The task was closed as {record.status}: {record.summary_en}"
        case WithheldAfter():
            return (
                f"A span of record {record.target_seq} ({record.field}) was withheld after the push: {record.reason_en}"
            )
        case _:
            return f"Owner words ({record.kind}) are shown below."


def _entry(record: TaskRecord) -> str:
    """One story entry: its seq, time and kind, then the sentence, then owner words in place if any."""
    head = f"**{record.seq}** `{record.at}` `{record.kind}`: "
    if isinstance(record, OwnerWords):
        return (
            f"{head}The owner's {record.role} follows, verbatim, in language {record.lang}.\n\n{_owner_block(record)}"
        )
    return head + _sentence(record)


def _header(opened: TaskOpened, closed: TaskClosed | None) -> list[str]:
    """Section 1: the header table (spec 0015 §4.9 (1))."""
    return [
        "## 1. Header",
        "",
        "| Field | Value |",
        "|---|---|",
        f"| Task id | {_cell(opened.task_id)} |",
        f"| Opened (UTC) | {_cell(opened.at)} |",
        f"| Closed (UTC) | {_cell(closed.at if closed else None)} |",
        f"| Status | {_cell(closed.status if closed else _OPEN_STATUS)} |",
        f"| Agent | {_cell(opened.agent.tool)} |",
        f"| Policy | {_cell(opened.policy)} |",
        f"| Label | {_cell(opened.project_label)} |",
        "",
    ]


def _request(request: OwnerWords | None) -> list[str]:
    """Section 2: the request, verbatim and fenced, with its gloss (spec 0015 §4.9 (2))."""
    lines = ["## 2. The request", ""]
    if request is None:
        return [*lines, "No request was recorded.", ""]
    return [*lines, f"Language: {request.lang}", "", _owner_block(request), ""]


def _not_found_table(records: Sequence[NotFound]) -> list[str]:
    """Section 4: the missing capabilities (spec 0015 §4.9 (4))."""
    lines = [
        "## 4. What was not found",
        "",
        "| need id | category | target or gap | evidence | triage state |",
        "|---|---|---|---|---|",
    ]
    for record in records:
        target = record.gap_id if record.gap_id else record.target
        evidence = ", ".join(record.evidence)
        lines.append(
            f"| {_cell(record.need_id)} | {_cell(record.category)} | {_cell(target)} | {_cell(evidence)} "
            "| see triage file |"
        )
    if not records:
        lines.append("| - | - | - | - | - |")
    return [*lines, ""]


def _did_instead(records: Sequence[DidInstead]) -> list[str]:
    """Section 5: what was done instead (spec 0015 §4.9 (5))."""
    lines = ["## 5. What was done instead", ""]
    if not records:
        return [*lines, "Nothing was recorded.", ""]
    lines.extend(f"- ({record.way}) {record.text_en}" for record in records)
    return [*lines, ""]


def _runs(records: Sequence[RunAttached]) -> list[str]:
    """Section 6: the runs attached to the task (spec 0015 §4.9 (6))."""
    lines = [
        "## 6. Runs",
        "",
        "| run id | workflow | status | exit code | report (workspace-relative) |",
        "|---|---|---|---|---|",
    ]
    for record in records:
        lines.append(
            f"| {_cell(record.run_id)} | {_cell(record.workflow)} | {_cell(record.status)} "
            f"| {_cell(record.exit_code)} | {_cell(record.report)} |"
        )
    if not records:
        lines.append("| - | - | - | - | - |")
    return [*lines, ""]


def _outcome(closed: TaskClosed | None) -> list[str]:
    """Section 7: the outcome and what is left (spec 0015 §4.9 (7))."""
    lines = ["## 7. Outcome and what is left", ""]
    if closed is None:
        return [*lines, f"Status: {_OPEN_STATUS}. The task is not closed.", ""]
    open_needs = ", ".join(closed.open_needs) if closed.open_needs else "none"
    lines.extend(
        [
            f"Status: {closed.status}. {closed.summary_en}",
            "",
            f"Open needs: {open_needs}",
        ]
    )
    if closed.next_en:
        lines.append(f"Next: {closed.next_en}")
    return [*lines, ""]


def render_story(records: Sequence[TaskRecord]) -> str:
    """Render the STORY.md of one task from its records, deterministically (spec 0015 §4.9, AC20).

    The same records always give the same text: records are ordered by `seq`, nothing depends on the clock,
    and the output has LF line endings.
    """
    if not records:
        raise ValueError("a task log has no records to render")
    ordered = sorted(records, key=_sort_key)
    first = ordered[0]
    if not isinstance(first, TaskOpened):
        raise ValueError("a task log opens with task_opened")
    if len({record.task_id for record in ordered}) != 1:
        raise ValueError("one rendering covers one task")

    closes = [record for record in ordered if isinstance(record, TaskClosed)]
    closed = closes[-1] if closes else None
    requests = [record for record in ordered if isinstance(record, OwnerWords) and record.role == "request"]
    request = requests[0] if requests else None

    lines: list[str] = [f"# Task log {first.task_id}", ""]
    lines.extend(_header(first, closed))
    lines.extend(_request(request))
    lines.extend(["## 3. Story", ""])
    lines.extend(f"{_entry(record)}\n" for record in ordered)
    lines.append("")
    lines.extend(_not_found_table([record for record in ordered if isinstance(record, NotFound)]))
    lines.extend(_did_instead([record for record in ordered if isinstance(record, DidInstead)]))
    lines.extend(_runs([record for record in ordered if isinstance(record, RunAttached)]))
    lines.extend(_outcome(closed))
    return "\n".join(lines) + "\n"
