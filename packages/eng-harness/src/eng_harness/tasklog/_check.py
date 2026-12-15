"""Task-log completeness checks TLC001 to TLC011 and warnings TLW001 to TLW004 (spec 0015 section 4.10, AC24, AC39).

Purpose: `check_task_file` runs the task-level rules over one `records.jsonl` (chain and seq, the request, missing
capabilities, closed tasks, STORY.md, the guard re-run, the number and encoding warnings and the open-task age),
`check_session` runs TLC005 over the tasks opened since a date, `check_staged` runs TLC008 over the staged paths,
`check_unpushed` runs TLC011 and TLW004 over the unpushed commits of the log worktree, and `close_refusals` gives
the TLC002 and TLC004 refusals that `close` applies to the records it is about to close.
Checks are read-only and return `Finding`s; a finding names a rule, a task and a short reason, never the text of a
record.
Units: `seq` counts from `SEQ_MIN`; times are timezone-aware UTC datetimes.
Errors: none raised for a failed check; an unreadable line is a TLC001 finding.
Limit: the append-only comparison with the worktree's HEAD is not implemented here. `_worktree._git` returns text
decoded with the locale encoding, so Arabic lines cannot be compared byte-exact on Windows.
"""

import contextlib
import datetime
import hashlib
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

from pydantic import TypeAdapter, ValidationError

from eng_harness.errors import JournalIntegrityError
from eng_harness.journal import JournalReader
from eng_harness.tasklog._git import LOG_EMAIL, LOG_NAME, CommitError, commit_meta, unpushed_commits
from eng_harness.tasklog._guard import GuardRefusalError, guard_record, guard_triage_line
from eng_harness.tasklog._records import (
    SEQ_MIN,
    DidInstead,
    Handoff,
    NotFound,
    OwnerWords,
    RunAttached,
    Searched,
    TaskClosed,
    TaskOpened,
    TaskRecord,
    TriageLine,
    TriageWithheldAfter,
    WithheldAfter,
)
from eng_harness.tasklog._render import render_story
from eng_harness.tasklog._scope import inspect_commit_scope
from eng_harness.tasklog._worktree import _git

__all__ = [
    "Finding",
    "check_orphan_runs",
    "check_session",
    "check_staged",
    "check_stale_runs",
    "check_task_file",
    "check_triage_file",
    "check_unpushed",
    "close_refusals",
    "task_files",
    "triage_files",
    "unattached_run_ids",
]

_LF = b"\n"
"""Line terminator of the log files (spec 0015 4.2)."""
_ZERO_SHA256 = "0" * 64
"""`prev_sha256` of the first line of a file (spec 0015 4.3)."""
_TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
"""Format of the `at` field (spec 0015 4.3)."""
_STORY_NAME = "STORY.md"
"""The derived rendering next to `records.jsonl` (spec 0015 4.2, 4.9)."""
_EN_SUFFIX = "_en"
"""Suffix of the English free-text fields (spec 0015 4.3)."""
_WITHHELD_MARKER = "<withheld:"
"""Start of the marker that replaces a withheld span (spec 0015 4.4)."""
_MARKER_FINGERPRINT = 12
"""Hex digits of the span SHA-256 in a withheld marker (spec 0015 4.4)."""
_OPEN_WARNING_HOURS = 24
"""Age in hours after which an open task is warned (TLW003, spec 0015 4.10)."""
_OPEN_WARNING_AGE = datetime.timedelta(hours=_OPEN_WARNING_HOURS)
"""The age after which TLW003 fires."""
_QUESTION_RUN = "?" * 3
"""A run of question marks, the sign of suspect encoding (TLW002, spec 0015 4.5.2)."""
_ENGLISH = "en"
"""The language whose owner words may legitimately be Latin text (TLW002)."""
_EVIDENCE_REF = re.compile(r"#(\d+)")
"""An evidence item that cites a record by its seq (spec 0015 4.3, TLC003)."""
_EVIDENCE_CATEGORIES = frozenset({"no_workflow", "no_calc", "no_code_pack_check", "tool_not_on_allowlist"})
"""Categories whose `not_found` must cite a `searched` record (TLC003)."""
_NUMBER_IN_TEXT = re.compile(r"\b\d+(?:\.\d+)?\s?(?:%|[A-Za-z]+)|\b\d+\.\d+\b")
"""A digit followed by a unit token, or a decimal number (TLW001, spec 0015 4.3 numbers rule)."""
_RECORDS = TypeAdapter(TaskRecord)
"""Validates task-record lines (spec 0015 4.3)."""
_TRIAGE = TypeAdapter(TriageLine)
"""Validates triage lines (spec 0015 4.3.1)."""
_STAGED_TRIAGE_PATH = re.compile(r"tasklog/triage/(need_[0-9A-Za-z_]+)\.jsonl", re.ASCII)
"""A staged triage file: the named need's file only (TLC008, spec 0015 4.10)."""
_STAGED_TASK_PATH = re.compile(
    r"tasklog/tasks/[0-9]{4}/[0-9]{2}/(task_[0-9A-Z]+)/(?:records\.jsonl|STORY\.md)", re.ASCII
)
"""A staged path of one named task folder: its `records.jsonl` or `STORY.md` only (TLC008, spec 0015 4.10)."""
_STAGED_ANY_TASK = re.compile(r"tasklog/tasks/[0-9]{4}/[0-9]{2}/(task_[0-9A-Z]+)/", re.ASCII)
"""The task folder a staged path belongs to, when it sits under `tasklog/tasks/` (TLC008, spec 0015 4.10)."""
_GIT_OK = 0
"""Exit code of a successful git invocation."""
_LOG_SUBJECT = re.compile(
    r"docs\(tasklog\): (?:task_[0-9A-Z]+ (?:OPEN|DONE|DONE_WITH_CONCERNS|BLOCKED|NEEDS_CONTEXT|WITHDRAWN)"
    r"|withhold task_[0-9A-Z]+|triage need_[0-9A-Za-z_]+)"
)
"""The subject form of a log-only commit (spec 0015 4.7, TLC011); group 1 is the task when the form names one."""
_LOG_SUBJECT_TASK = re.compile(r"docs\(tasklog\): (?:withhold )?(task_[0-9A-Z]+)")
"""The task a log subject names, when it names one (TLC011 findings)."""
_UNPUSHED_WARNING_DAYS = 7
"""Age in days after which an unpushed log-only commit is warned (TLW004, spec 0015 4.10)."""
_UNPUSHED_WARNING_AGE = datetime.timedelta(days=_UNPUSHED_WARNING_DAYS)
"""The age after which TLW004 fires."""


@dataclass(frozen=True)
class Finding:
    """One check result: the rule code, the task folder and a reason that never repeats record text."""

    code: str
    task_id: str
    detail: str

    @property
    def is_error(self) -> bool:
        """True for TLC codes, False for TLW warnings."""
        return self.code.startswith("TLC")


def task_files(worktree: Path) -> list[Path]:
    """Every `records.jsonl` of the log worktree, in path order (spec 0015 4.2)."""
    return sorted((worktree / "tasklog" / "tasks").glob("*/*/*/records.jsonl"))


def triage_files(worktree: Path) -> list[Path]:
    """Every triage file of the log worktree, in path order (spec 0015 4.2, 4.3.1)."""
    return sorted((worktree / "tasklog" / "triage").glob("need_*.jsonl"))


def _lines(records_file: Path) -> list[bytes]:
    """The non-empty lines of `records_file`; a missing file has none (spec 0015 4.2)."""
    if not records_file.is_file():
        return []
    return [line for line in records_file.read_bytes().split(_LF) if line]


def _parse(lines: Sequence[bytes]) -> list[TaskRecord] | None:
    """The validated records, or `None` when one line is not a valid task record (TLC001)."""
    try:
        return [_RECORDS.validate_json(line) for line in lines]
    except ValidationError:
        return None


def _parse_triage(lines: Sequence[bytes]) -> list[TriageLine] | None:
    """The validated triage lines, or `None` when one line is not a valid triage line (TLC001, spec 0015 4.3.1)."""
    try:
        return [_TRIAGE.validate_json(line) for line in lines]
    except ValidationError:
        return None


def _sha(data: bytes) -> str:
    """The SHA-256 of `data` as lowercase hex."""
    return hashlib.sha256(data).hexdigest()


def _chain(task_id: str, lines: Sequence[bytes], records: Sequence[TaskRecord | TriageLine]) -> list[Finding]:
    """TLC001 for seq and the hash chain; a line named by a later `withheld_after` may chain from its original hash."""
    findings: list[Finding] = []
    named: dict[int, set[str]] = {}
    for record in records:
        if isinstance(record, WithheldAfter | TriageWithheldAfter):
            named.setdefault(record.target_seq, set()).add(record.line_sha256_before)
    accepted = {_ZERO_SHA256}
    for index, (line, record) in enumerate(zip(lines, records, strict=True)):
        seq = index + SEQ_MIN
        if record.seq != seq:
            findings.append(Finding("TLC001", task_id, f"seq {record.seq} where {seq} is expected"))
        if record.prev_sha256 not in accepted:
            findings.append(Finding("TLC001", task_id, f"seq {seq} does not chain from the line before"))
        accepted = {_sha(line + _LF)} | named.get(seq, set())
    return findings


def _field_text(dump: object, dotted: str) -> str | None:
    """The string at the dotted `field` of a dumped record, or `None` when absent."""
    node = dump
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node if isinstance(node, str) else None


def _withheld_findings(task_id: str, records: Sequence[TaskRecord | TriageLine]) -> list[Finding]:
    """TLC001 for each `withheld_after`: its line must exist and hold its marker in the named field (spec 0015 4.4).

    The marker is the exact `<withheld:<rule>:<12 hex of span_sha256>>` of that record, and the target must
    precede it; the chain half of the check (against `line_sha256_before`) is `_chain`'s. Runs over task
    records and triage lines alike (spec 0015 4.3.1, 4.10).
    """
    findings: list[Finding] = []
    for record in records:
        if not isinstance(record, WithheldAfter | TriageWithheldAfter):
            continue
        index = record.target_seq - SEQ_MIN
        if record.target_seq >= record.seq or not 0 <= index < len(records):
            findings.append(Finding("TLC001", task_id, f"withheld_after names missing seq {record.target_seq}"))
            continue
        marker = f"{_WITHHELD_MARKER}{record.rule}:{record.span_sha256[:_MARKER_FINGERPRINT]}>"
        text = _field_text(records[index].model_dump(mode="json"), record.field)
        if text is None or marker not in text:
            findings.append(Finding("TLC001", task_id, f"seq {record.target_seq} lacks its withheld marker"))
    return findings


def _story_findings(task_id: str, records_file: Path, records: Sequence[TaskRecord]) -> list[Finding]:
    """TLC007: STORY.md equals the rendering of the records (spec 0015 4.9)."""
    try:
        rendered = render_story(records).encode("utf-8")
    except ValueError:
        return [Finding("TLC007", task_id, "STORY.md cannot be rendered from the records")]
    story = records_file.parent / _STORY_NAME
    if not story.is_file() or story.read_bytes() != rendered:
        return [Finding("TLC007", task_id, "STORY.md is missing or differs from its rendering")]
    return []


def _opening(task_id: str, records: Sequence[TaskRecord]) -> list[Finding]:
    """TLC002: `task_opened` first, then the owner's request (spec 0015 4.3)."""
    if len(records) > SEQ_MIN and isinstance(records[0], TaskOpened):
        second = records[1]
        if isinstance(second, OwnerWords) and second.role == "request":
            return []
    return [Finding("TLC002", task_id, "task_opened must be followed by the owner's request")]


def _searched_cites(task_id: str, records: Sequence[TaskRecord]) -> list[Finding]:
    """TLC003: a no_workflow, no_calc, no_code_pack_check or tool_not_on_allowlist need cites a searched record."""
    by_seq = {record.seq: record for record in records}
    findings: list[Finding] = []
    for record in records:
        if not isinstance(record, NotFound) or record.category not in _EVIDENCE_CATEGORIES:
            continue
        cited = [
            by_seq.get(int(match.group(1)))
            for item in record.evidence
            if (match := _EVIDENCE_REF.fullmatch(item)) is not None
        ]
        if not any(isinstance(target, Searched) for target in cited):
            findings.append(Finding("TLC003", task_id, f"seq {record.seq} cites no searched record"))
    return findings


def _closing(task_id: str, records: Sequence[TaskRecord]) -> list[Finding]:
    """TLC004: a closed task with a not_found has did_instead or a status other than DONE, and lists open_needs."""
    closed = [record for record in records if isinstance(record, TaskClosed)]
    needs = [record for record in records if isinstance(record, NotFound)]
    if not closed or not needs:
        return []
    close = closed[-1]
    findings: list[Finding] = []
    if close.status == "DONE" and not any(isinstance(record, DidInstead) for record in records):
        findings.append(Finding("TLC004", task_id, "DONE with a missing capability and no did_instead"))
    unlisted = [need.need_id for need in needs if need.need_id not in close.open_needs]
    if unlisted:
        findings.append(Finding("TLC004", task_id, f"open_needs does not list {len(unlisted)} need(s)"))
    return findings


def _guard_findings(task_id: str, records: Sequence[TaskRecord]) -> list[Finding]:
    """TLC009: the guard re-run over stored records refuses nothing and would withhold nothing new (spec 0015 4.4)."""
    findings: list[Finding] = []
    for record in records:
        try:
            guarded = guard_record(record)
        except GuardRefusalError as err:
            findings.append(Finding("TLC009", task_id, str(err)))
            continue
        if guarded != record:
            findings.append(Finding("TLC009", task_id, f"seq {record.seq} holds a span that is not withheld"))
    return findings


def _triage_guard_findings(need_id: str, lines: Sequence[TriageLine]) -> list[Finding]:
    """TLC009 over triage lines: the guard re-run refuses nothing and would withhold nothing new (4.3.1, 4.10)."""
    findings: list[Finding] = []
    for line in lines:
        try:
            guarded = guard_triage_line(line)
        except GuardRefusalError as err:
            findings.append(Finding("TLC009", need_id, str(err)))
            continue
        if guarded != line:
            findings.append(Finding("TLC009", need_id, f"seq {line.seq} holds a span that is not withheld"))
    return findings


def _en_texts(node: object) -> Iterator[tuple[str, str]]:
    """Every `*_en` string of a dumped record, with its field name."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key.endswith(_EN_SUFFIX) and isinstance(value, str):
                yield key, value
            else:
                yield from _en_texts(value)
    elif isinstance(node, list):
        for item in node:
            yield from _en_texts(item)


def _text_warnings(task_id: str, records: Sequence[TaskRecord]) -> list[Finding]:
    """TLW001 numbers in `*_en` fields and TLW002 suspect encoding in owner words (spec 0015 4.3, 4.5.2)."""
    findings: list[Finding] = []
    for record in records:
        for field, text in _en_texts(record.model_dump(mode="json")):
            if _NUMBER_IN_TEXT.search(text):
                findings.append(Finding("TLW001", task_id, f"seq {record.seq} holds a number in {field}"))
        if isinstance(record, OwnerWords) and record.lang != _ENGLISH and _QUESTION_RUN in record.text:
            findings.append(Finding("TLW002", task_id, f"seq {record.seq} owner words may be lost to encoding"))
    return findings


def _triage_text_warnings(need_id: str, lines: Sequence[TriageLine]) -> list[Finding]:
    """TLW001 over triage lines: a number in a `*_en` field (spec 0015 4.3.1 numbers rule)."""
    findings: list[Finding] = []
    for line in lines:
        for field, text in _en_texts(line.model_dump(mode="json")):
            if _NUMBER_IN_TEXT.search(text):
                findings.append(Finding("TLW001", need_id, f"seq {line.seq} holds a number in {field}"))
    return findings


def _open_age_findings(task_id: str, records: Sequence[TaskRecord], now: datetime.datetime) -> list[Finding]:
    """TLW003: a task open for more than 24 hours (spec 0015 4.10)."""
    if not records or not isinstance(records[0], TaskOpened):
        return []
    if any(isinstance(record, TaskClosed) for record in records):
        return []
    opened = datetime.datetime.strptime(records[0].at, _TIME_FORMAT).replace(tzinfo=datetime.UTC)
    if now - opened > _OPEN_WARNING_AGE:
        return [Finding("TLW003", task_id, f"open for more than {_OPEN_WARNING_HOURS} hours")]
    return []


def check_task_file(worktree: Path, records_file: Path, *, now: datetime.datetime) -> tuple[Finding, ...]:
    """Run the task-level checks over one `records.jsonl` (spec 0015 4.10); `now` is the time of the check."""
    task_id = records_file.parent.name
    lines = _lines(records_file)
    records = _parse(lines)
    if records is None:
        where = records_file.relative_to(worktree).as_posix()
        return (Finding("TLC001", task_id, f"{where}: a line is not a valid task record"),)
    findings = [
        *_chain(task_id, lines, records),
        *_withheld_findings(task_id, records),
        *_story_findings(task_id, records_file, records),
        *_opening(task_id, records),
        *_searched_cites(task_id, records),
        *_closing(task_id, records),
        *_guard_findings(task_id, records),
        *_text_warnings(task_id, records),
        *_open_age_findings(task_id, records, now),
    ]
    return tuple(findings)


def check_triage_file(worktree: Path, triage_file: Path) -> tuple[Finding, ...]:
    """Run TLC001 and TLC009 over one triage file, as over `records.jsonl` (spec 0015 4.3.1, 4.10)."""
    need_id = triage_file.stem
    lines = _lines(triage_file)
    parsed = _parse_triage(lines)
    if parsed is None:
        where = triage_file.relative_to(worktree).as_posix()
        return (Finding("TLC001", need_id, f"{where}: a line is not a valid triage line"),)
    findings = [
        *_chain(need_id, lines, parsed),
        *_withheld_findings(need_id, parsed),
        *_triage_guard_findings(need_id, parsed),
        *_triage_text_warnings(need_id, parsed),
    ]
    return tuple(findings)


def check_session(worktree: Path, since: str) -> tuple[Finding, ...]:
    """TLC005: every task opened at or after `since` is closed or handed off (spec 0015 4.10)."""
    findings: list[Finding] = []
    for records_file in task_files(worktree):
        task_id = records_file.parent.name
        records = _parse(_lines(records_file))
        if records is None:
            findings.append(Finding("TLC001", task_id, "a line is not a valid task record"))
            continue
        if not records or not isinstance(records[0], TaskOpened) or records[0].at < since:
            continue
        if any(isinstance(record, TaskClosed | Handoff) for record in records):
            continue
        findings.append(Finding("TLC005", task_id, "opened in the session, neither closed nor handed off"))
    return tuple(findings)


def _staged_task_id(path: str, named: Sequence[str], named_needs: Sequence[str] = ()) -> str:
    """The task a staged `path` belongs to: its folder's task, else the first named task, else empty (TLC008)."""
    match = _STAGED_ANY_TASK.match(path)
    if match is not None:
        return match.group(1)
    triage_match = _STAGED_TRIAGE_PATH.fullmatch(path)
    if triage_match is not None:
        return triage_match.group(1)
    if named:
        return named[0]
    return named_needs[0] if named_needs else ""


def check_staged(worktree: Path, task_ids: Sequence[str], need_ids: Sequence[str] = ()) -> tuple[Finding, ...]:
    """TLC008: only the named tasks' log files, or the named needs' triage files, are staged (spec 0015 4.10).

    An empty index passes. A staged path outside a named task folder, a file of a named task folder that is
    neither `records.jsonl` nor `STORY.md`, or a triage file of a need that was not named, is one finding
    naming the path, never its contents.
    """
    result = _git(worktree, "diff", "--cached", "--name-only", "-z")
    if result.returncode != _GIT_OK:
        first = task_ids[0] if task_ids else (need_ids[0] if need_ids else "")
        return (Finding("TLC008", first, "staged changes cannot be read"),)
    findings: list[Finding] = []
    named = set(task_ids)
    named_needs = set(need_ids)
    for path in result.stdout.split("\0"):
        if not path:
            continue
        triage_match = _STAGED_TRIAGE_PATH.fullmatch(path)
        if triage_match is not None:
            if triage_match.group(1) not in named_needs:
                findings.append(
                    Finding(
                        "TLC008",
                        triage_match.group(1),
                        f"staged path is not a named need triage file: {path}",
                    )
                )
            continue
        match = _STAGED_TASK_PATH.fullmatch(path)
        if match is None or match.group(1) not in named:
            findings.append(
                Finding(
                    "TLC008",
                    _staged_task_id(path, task_ids, need_ids),
                    f"staged path is not a named task log: {path}",
                )
            )
    return tuple(findings)


def check_unpushed(worktree: Path, integration_branch: str, *, now: datetime.datetime) -> tuple[Finding, ...]:
    """TLC011 and TLW004 over `origin/<integration_branch>..HEAD` of the log worktree (spec 0015 4.10, AC24).

    Every unpushed commit must be log-only by `_scope.py` and carry the form of section 4.7: the log identity
    as author and committer and an allowed subject. A commit unpushed for more than seven days warns TLW004.
    A missing remote-tracking ref is one TLC011 finding.
    """
    try:
        commits = unpushed_commits(worktree, integration_branch)
    except CommitError:
        return (Finding("TLC011", "", f"origin/{integration_branch} cannot be read"),)
    findings: list[Finding] = []
    for commit in commits:
        meta = commit_meta(worktree, commit)
        subject = meta[4] if meta is not None else ""
        named = _LOG_SUBJECT_TASK.match(subject)
        task_id = named.group(1) if named is not None else ""
        violation = inspect_commit_scope(worktree, commit)
        if violation is not None:
            path_part = f" path {violation.path}" if violation.path else ""
            findings.append(
                Finding("TLC011", task_id, f"commit {commit} is not log-only ({violation.reason}{path_part})")
            )
            continue
        if meta is None:
            findings.append(Finding("TLC011", task_id, f"commit {commit} cannot be read"))
            continue
        author_name, author_email, committer_name, committer_email, _subject, epoch = meta
        if (author_name, author_email) != (LOG_NAME, LOG_EMAIL):
            findings.append(Finding("TLC011", task_id, f"commit {commit} author is not the log identity"))
        if (committer_name, committer_email) != (LOG_NAME, LOG_EMAIL):
            findings.append(Finding("TLC011", task_id, f"commit {commit} committer is not the log identity"))
        if _LOG_SUBJECT.fullmatch(subject) is None:
            findings.append(Finding("TLC011", task_id, f"commit {commit} subject is not a log subject"))
        committed_at = datetime.datetime.fromtimestamp(epoch, tz=datetime.UTC)
        if now - committed_at > _UNPUSHED_WARNING_AGE:
            findings.append(
                Finding("TLW004", task_id, f"commit {commit} unpushed for more than {_UNPUSHED_WARNING_DAYS} days")
            )
    return tuple(findings)


def close_refusals(records: Sequence[TaskRecord]) -> tuple[Finding, ...]:
    """The TLC002 and TLC004 findings that refuse `close` (spec 0015 AC39); `records` ends with the close record."""
    task_id = records[0].task_id
    return (*_opening(task_id, records), *_closing(task_id, records))


def _attached_runs(worktree: Path) -> list[tuple[str, str, int]]:
    """Every attachment stored in the worktree as (task, run, last_seq); an unreadable file is skipped (TLC001)."""
    attached: list[tuple[str, str, int]] = []
    for records_file in task_files(worktree):
        records = _parse(_lines(records_file))
        if records is None:
            continue
        task_id = records_file.parent.name
        for record in records:
            if isinstance(record, RunAttached):
                attached.append((task_id, record.run_id, record.last_seq))
    return attached


def _run_created_at(run_dir: Path) -> str:
    """When the run was created: its journal's first event time, else the folder's modified date (§4.10)."""
    try:
        with contextlib.closing(JournalReader(run_dir)) as reader:
            events = reader.events()
        if events:
            return events[0].at
    except JournalIntegrityError:
        pass
    stamp = datetime.datetime.fromtimestamp(run_dir.stat().st_mtime, tz=datetime.UTC)
    return f"{stamp.year:04d}-{stamp.month:02d}-{stamp.day:02d}T{stamp.hour:02d}:{stamp.minute:02d}:{stamp.second:02d}Z"


def unattached_run_ids(worktree: Path, runs_dir: Path, since: str | None) -> list[str]:
    """Runs created after `since` that no task has attached, in name order (TLC006, AC40); none without `since`."""
    if since is None or not runs_dir.is_dir():
        return []
    attached = {run_id for _, run_id, _ in _attached_runs(worktree)}
    orphans: list[str] = []
    for run_dir in sorted(path for path in runs_dir.glob("run_*") if path.is_dir()):
        if run_dir.name in attached:
            continue
        created = _run_created_at(run_dir)
        key = created if "T" in since else created[:10]
        if key > since:
            orphans.append(run_dir.name)
    return orphans


def check_orphan_runs(worktree: Path, runs_dir: Path, since: str | None) -> tuple[Finding, ...]:
    """TLC006: every run created after `since` is attached to some task (spec 0015 4.10)."""
    return tuple(
        Finding("TLC006", "", f"run {run_id} is not attached to any task")
        for run_id in unattached_run_ids(worktree, runs_dir, since)
    )


def check_stale_runs(worktree: Path, runs_dir: Path, task_id: str | None = None) -> tuple[Finding, ...]:
    """TLC010: an attached run whose journal now has more events than the stored `last_seq` (spec 0015 4.10)."""
    findings: list[Finding] = []
    latest: dict[tuple[str, str], int] = {}
    for task, run_id, last_seq in _attached_runs(worktree):
        if task_id is not None and task != task_id:
            continue
        latest[(task, run_id)] = max(last_seq, latest.get((task, run_id), last_seq))
    for (task, run_id), last_seq in sorted(latest.items()):
        run_dir = runs_dir / run_id
        if not (run_dir / "journal.sqlite").is_file():
            continue
        try:
            with contextlib.closing(JournalReader(run_dir)) as reader:
                count = len(reader.events())
        except JournalIntegrityError:
            findings.append(Finding("TLC010", task, f"run {run_id} journal cannot be read"))
            continue
        if count > last_seq:
            findings.append(
                Finding("TLC010", task, f"run {run_id} has events after last_seq {last_seq}; re-attach needed")
            )
    return tuple(findings)
