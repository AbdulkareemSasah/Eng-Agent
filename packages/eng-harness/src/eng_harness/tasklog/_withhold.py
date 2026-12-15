"""Post-push withholding of one span in a stored task line (spec 0015 4.4, AC27).

Purpose: `withhold_span` replaces the first span matching `rule` in the named field of the stored line `seq`
by `<withheld:<rule>:<12 hex of the span SHA-256>>` and nothing else in that line changes, so the line keeps
its own `prev_sha256` and an owner-words line keeps the original's `text_sha256`; `apply_withhold` then
appends the `withheld_after` record naming that line and `line_sha256_before` (the SHA-256 of the original
line bytes with their LF, the hash the next line chains from) and re-renders STORY.md, all under the task lock.
The one log-only commit is the caller's, through `_git.py`.
Errors: `WithholdError` names the task, seq, field and rule, never the span text.
Limit: a second span in the same line needs a second `withhold`; each appends its own `withheld_after`.
"""

import hashlib
import os
from pathlib import Path
from typing import Literal

from eng_contract.canonical import canonical_json
from pydantic import TypeAdapter

from eng_harness._runlock import RunLock
from eng_harness.tasklog._guard import _RULES, FINGERPRINT_DIGITS, guard_record, guard_triage_line
from eng_harness.tasklog._records import SEQ_MIN, TaskRecord, TriageLine, TriageWithheldAfter, WithheldAfter
from eng_harness.tasklog._render import render_story
from eng_harness.tasklog._store import MAX_FILE_BYTES

__all__ = ["WithholdError", "apply_withhold", "apply_withhold_need", "marker_for", "withhold_span"]

_LF = b"\n"
"""Line terminator of the log files (spec 0015 4.2)."""
_SEQ_STEP = 1
"""Step to the seq of the appended `withheld_after` (spec 0015 4.3)."""
_HARNESS_BY = "harness"
"""The `by` value of a `withheld_after` record (spec 0015 4.3)."""
_RULE_PATTERNS = dict(_RULES)
"""Guard rule name to its pattern, for locating the span to withhold (spec 0015 4.4)."""


class WithholdError(Exception):
    """A withhold refused before any write; names task, seq, field and rule, never the text (spec 0015 4.4, 6)."""

    def __init__(self, task_id: str, seq: int, field: str, rule: str, reason: str) -> None:
        """Build the refusal naming `task_id`, `seq`, `field` and `rule` and the short `reason`."""
        super().__init__(f"withhold task {task_id} seq {seq} field {field!r} rule {rule!r}: {reason}")
        self.task_id = task_id
        self.seq = seq
        self.field = field
        self.rule = rule


def marker_for(rule: str, span_sha256: str) -> str:
    """The withholding marker of one span: `<withheld:<rule>:<12 hex of its SHA-256>>` (spec 0015 4.4)."""
    return f"<withheld:{rule}:{span_sha256[:FINGERPRINT_DIGITS]}>"


def withhold_span(task_id: str, seq: int, field: str, rule: str, text: str) -> tuple[str, str]:
    """`text` with its first `rule` span replaced by the marker, plus the span's SHA-256 (spec 0015 4.4).

    Raises:
        WithholdError: `rule` is not a guard rule, or no span of it occurs in `text`.
    """
    pattern = _RULE_PATTERNS.get(rule)
    if pattern is None:
        raise WithholdError(task_id, seq, field, rule, "unknown rule")
    found = pattern.search(text)
    if found is None:
        raise WithholdError(task_id, seq, field, rule, "no matching span in the field")
    span_sha256 = hashlib.sha256(text[found.start() : found.end()].encode("utf-8")).hexdigest()
    return text[: found.start()] + marker_for(rule, span_sha256) + text[found.end() :], span_sha256


def _field_parent(payload: dict[str, object], field: str) -> tuple[dict[str, object], str] | None:
    """The dict holding the last part of the dotted `field`, and that part; None when the path is absent."""
    node: object = payload
    parts = field.split(".")
    for part in parts[:-1]:
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    if not isinstance(node, dict):
        return None
    return node, parts[-1]


def _write_fsynced(path: Path, data: bytes) -> None:
    """Replace `path` with `data` and fsync it (spec 0015 4.2)."""
    with path.open("wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def apply_withhold(
    records_file: Path,
    locks: Path,
    *,
    seq: int,
    field: str,
    rule: str,
    reason_en: str,
    at: str,
    policy: Literal["full", "sanitized"],
) -> TaskRecord:
    """Withhold one span of line `seq` of `records_file`, append `withheld_after`, re-render STORY.md.

    Everything happens under the task lock: the target line bytes change only in the named span, the appended
    record chains from the last line as rewritten, and a refusal writes nothing.

    Raises:
        RunLocked: another writer holds the task's lock.
        WithholdError: the line, field or span named does not exist, the file would pass the cap, or a stored
            line is not a valid task record.
    """
    adapter = TypeAdapter(TaskRecord)
    raw = records_file.read_bytes()
    lines = [line for line in raw.split(_LF) if line]
    records = [adapter.validate_json(line) for line in lines]
    task_id = records[0].task_id if records else ""
    index = seq - SEQ_MIN
    if not 0 <= index < len(records):
        raise WithholdError(task_id, seq, field, rule, "no such seq")
    target = records[index]
    payload = adapter.dump_python(target, mode="json")
    located = _field_parent(payload, field)
    if located is None:
        raise WithholdError(task_id, seq, field, rule, "no such field")
    parent, key = located
    current = parent.get(key)
    if not isinstance(current, str):
        raise WithholdError(task_id, seq, field, rule, "the field holds no text")
    cleaned, span_sha256 = withhold_span(task_id, seq, field, rule, current)
    parent[key] = cleaned
    rewritten = adapter.validate_python(payload)
    line_sha256_before = hashlib.sha256(lines[index] + _LF).hexdigest()
    lock_dir = locks / task_id
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock = RunLock(lock_dir)
    lock.acquire()
    try:
        current_raw = records_file.read_bytes()
        current_lines = [line for line in current_raw.split(_LF) if line]
        if len(current_lines) != len(lines) or current_lines[index] != lines[index]:
            raise WithholdError(task_id, seq, field, rule, "the file changed while reading it")
        new_lines = [*lines]
        new_lines[index] = canonical_json(adapter.dump_python(rewritten, mode="json"))
        draft = WithheldAfter(
            schema="harness.tasklog_record/1",
            task_id=task_id,
            seq=len(records) + _SEQ_STEP,
            at=at,
            by=_HARNESS_BY,
            policy=policy,
            redactions=[],
            prev_sha256=hashlib.sha256(new_lines[-1] + _LF).hexdigest(),
            kind="withheld_after",
            target_seq=seq,
            field=field,
            rule=rule,
            span_sha256=span_sha256,
            line_sha256_before=line_sha256_before,
            reason_en=reason_en,
        )
        guarded = guard_record(draft)
        if not isinstance(guarded, WithheldAfter):
            raise WithholdError(task_id, seq, field, rule, "the guard changed the record kind")
        stored = guarded
        appended = canonical_json(adapter.dump_python(stored, mode="json"))
        new_raw = _LF.join([*new_lines, appended]) + _LF
        story = render_story([*records[:index], rewritten, *records[index + 1 :], stored]).encode("utf-8")
        if len(new_raw) > MAX_FILE_BYTES or len(story) > MAX_FILE_BYTES:
            raise WithholdError(task_id, seq, field, rule, "task log file is full")
        _write_fsynced(records_file, new_raw)
        _write_fsynced(records_file.parent / "STORY.md", story)
        return stored
    finally:
        lock.release()


def apply_withhold_need(
    triage_file: Path,
    locks: Path,
    *,
    seq: int,
    field: str,
    rule: str,
    reason_en: str,
    at: str,
) -> TriageWithheldAfter:
    """Withhold one span of line `seq` of `triage_file`, append `withheld_after` (spec 0015 4.3.1, 4.4).

    The triage twin of `apply_withhold`: everything happens under the need's lock, the target line changes
    only in the named span, the appended line chains from the last line as rewritten, and a refusal writes
    nothing. A triage file has no STORY.md to re-render. The one log-only commit is the caller's, through
    `_git.py` with the triage subject (ADR D5 has no withhold form for a need).

    Raises:
        RunLocked: another writer holds the need's lock.
        WithholdError: the line, field or span named does not exist, the file would pass the cap, or a stored
            line is not a valid triage line (the identifier named is the need id).
    """
    adapter = TypeAdapter(TriageLine)
    raw = triage_file.read_bytes()
    lines = [line for line in raw.split(_LF) if line]
    parsed = [adapter.validate_json(line) for line in lines]
    need_id = parsed[0].need_id if parsed else ""
    index = seq - SEQ_MIN
    if not 0 <= index < len(parsed):
        raise WithholdError(need_id, seq, field, rule, "no such seq")
    target = parsed[index]
    payload = adapter.dump_python(target, mode="json")
    located = _field_parent(payload, field)
    if located is None:
        raise WithholdError(need_id, seq, field, rule, "no such field")
    parent, key = located
    current = parent.get(key)
    if not isinstance(current, str):
        raise WithholdError(need_id, seq, field, rule, "the field holds no text")
    cleaned, span_sha256 = withhold_span(need_id, seq, field, rule, current)
    parent[key] = cleaned
    rewritten = adapter.validate_python(payload)
    line_sha256_before = hashlib.sha256(lines[index] + _LF).hexdigest()
    lock_dir = locks / need_id
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock = RunLock(lock_dir)
    lock.acquire()
    try:
        current_raw = triage_file.read_bytes()
        current_lines = [line for line in current_raw.split(_LF) if line]
        if len(current_lines) != len(lines) or current_lines[index] != lines[index]:
            raise WithholdError(need_id, seq, field, rule, "the file changed while reading it")
        new_lines = [*lines]
        new_lines[index] = canonical_json(adapter.dump_python(rewritten, mode="json"))
        draft = TriageWithheldAfter(
            schema="harness.tasklog_triage/1",
            need_id=need_id,
            seq=len(parsed) + _SEQ_STEP,
            at=at,
            by=_HARNESS_BY,
            redactions=[],
            prev_sha256=hashlib.sha256(new_lines[-1] + _LF).hexdigest(),
            kind="withheld_after",
            target_seq=seq,
            field=field,
            rule=rule,
            span_sha256=span_sha256,
            line_sha256_before=line_sha256_before,
            reason_en=reason_en,
        )
        guarded = guard_triage_line(draft)
        if not isinstance(guarded, TriageWithheldAfter):
            raise WithholdError(need_id, seq, field, rule, "the guard changed the record kind")
        appended = canonical_json(adapter.dump_python(guarded, mode="json"))
        new_raw = _LF.join([*new_lines, appended]) + _LF
        if len(new_raw) > MAX_FILE_BYTES:
            raise WithholdError(need_id, seq, field, rule, "task log file is full")
        _write_fsynced(triage_file, new_raw)
        return guarded
    finally:
        lock.release()
