"""attach-run core: idempotent and incremental attachment, values by reference (spec 0015 AC21, AC23, 4.8)."""

import hashlib
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import pytest
from eng_contract.envelope import Provenance
from eng_contract.ids import FixedClock, IdSource, SeededIdSource
from eng_contract.store import LocationClass, ResultStore, Workspace
from pydantic import TypeAdapter

from eng_harness._kinds import HARNESS_KINDS
from eng_harness.cli._exit import ExitCode
from eng_harness.journal import EventType, JournalWriter
from eng_harness.tasklog._records import RunAttached, RunFact, TaskRecord
from eng_harness.tasklog._store import append_record

_AT = "2026-11-14T10:00:00Z"
_SHA = "a" * 64
_ZERO_SHA = "0" * 64
_TASK = "task_01KDVDNA00EEHMW00B9ZA4ZDSH"
_TASK_B = "task_01KDVDNA00EEHMW00B9ZA4ZDSJ"
_RUN = "run_01KDVDNA00EEHMW00B9ZA4ZDSH"
_RUN_OTHER = "run_01KDVDNA00EEHMW00B9ZA4ZDSJ"
_PRODUCER = Provenance(
    tool="harness", tool_version="1", inputs={}, started_at="2026-01-01T00:00:00.000Z", duration_ms=0
)
_RECORDS = TypeAdapter(TaskRecord)
_START_MS = 1_767_225_600_000  # 2026-01-01T00:00:00.000Z


class _ScriptedClock:
    """A clock that returns the time last set (the writer reads it once per event)."""

    def __init__(self) -> None:
        """Start at the fixture epoch."""
        self.ms = _START_MS

    def now_ms(self) -> int:
        """The time last set."""
        return self.ms

    def now(self) -> str:
        """The time last set as a contract timestamp."""
        return FixedClock(self.ms).now()


def _setup(tmp_path: Path) -> tuple[Path, Path, Path]:
    """A repository with `[tasklog]` in harness.toml; the log worktree and the lock folder (spec 0015 4.6)."""
    repo = tmp_path / "repo"
    worktree = repo / ".eng" / "tasklog" / "worktree"
    worktree.mkdir(parents=True)
    (repo / "harness.toml").write_text(
        f'[tasklog]\nworktree = "{worktree.as_posix()}"\n'
        'integration_branch = "build/v1"\n'
        'policy = "full"\n'
        "require_task = true\n",
        encoding="utf-8",
    )
    return repo, worktree, repo / ".eng" / "tasklog" / "locks"


def _payload(task_id: str, kind: str, **fields: Any) -> dict[str, Any]:
    """One record payload with the common fields of spec 0015 4.3; the store assigns seq and prev_sha256."""
    return {
        "schema": "harness.tasklog_record/1",
        "task_id": task_id,
        "seq": 1,
        "at": _AT,
        "kind": kind,
        "by": "agent:test-tool",
        "policy": "full",
        "redactions": [],
        "prev_sha256": _ZERO_SHA,
        **fields,
    }


def _open_task(records: Path, locks: Path, task_id: str, *, closed: bool = False) -> None:
    """A task opened with the owner's Arabic request, closed on request (spec 0015 4.3)."""
    rows = [
        _payload(
            task_id,
            "task_opened",
            title_en="Build the model.",
            agent={"tool": "test-tool"},
            session={"place": "local"},
            repo_commit="a" * 40,
            integration_branch="build/v1",
            harness_version="0.1.0",
        ),
        _payload(
            task_id,
            "owner_words",
            role="request",
            lang="ar",
            text="من فضلك نفذ المطلوب",
            text_sha256=hashlib.sha256("من فضلك نفذ المطلوب".encode()).hexdigest(),
        ),
    ]
    if closed:
        rows.append(_payload(task_id, "task_closed", status="DONE", summary_en="Finished.", open_needs=[]))
    _write(records, locks, rows)


def _write(records: Path, locks: Path, payloads: Iterable[dict[str, Any]]) -> None:
    """Append each payload through the store, so seq and prev_sha256 are chained as in production."""
    for payload in payloads:
        append_record(records, locks, _RECORDS.validate_python(payload))


def _records_file(worktree: Path, task_id: str) -> Path:
    """The records file of `task_id` under the log worktree (spec 0015 4.2)."""
    return worktree / "tasklog" / "tasks" / "2026" / "11" / task_id / "records.jsonl"


def _read(records: Path) -> list[TaskRecord]:
    """The stored records of a task file, validated (spec 0015 4.3)."""
    return [_RECORDS.validate_json(line) for line in records.read_bytes().split(b"\n") if line]


def _store(repo: Path, clock: Any, ids: IdSource) -> ResultStore:
    """The result store over the test workspace, as the report and attach-run build it."""
    return ResultStore(Workspace(root=repo, classification=LocationClass.LOCAL), HARNESS_KINDS, ids, clock)


def _header(run_id: str, base: str) -> dict[str, Any]:
    """A run_started payload naming the stored base result by reference."""
    return {
        "run_id": run_id,
        "workflow": "w",
        "block": {"name": "b", "version": "1", "code_sha256": _SHA},
        "input_ref": base,
        "input_sha256": _SHA,
        "basis_ref": base,
        "mode": "work_on_copy",
        "run_class": "trial",
        "engine_version": "1",
        "contract_version": "eng-contract/1",
        "settings_sha256": _SHA,
        "servers": [],
        "always_ask": [],
    }


def _phase_one(repo: Path, run_id: str, store: ResultStore, clock: _ScriptedClock, ids: IdSource) -> Path:
    """A run folder with a header, one started step and its failure (journal seqs 1 to 3)."""
    base = store.put("harness.journal_blob/1", {"value": 1}, _PRODUCER).result_id
    run_dir = repo / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    writer = JournalWriter(run_dir, store, clock, ids)
    clock.ms = _START_MS
    writer.append(EventType.RUN_STARTED, _header(run_id, base))
    clock.ms += 1_000
    writer.append(
        EventType.STEP_STARTED,
        {"kind": "tool", "name": "t", "args": {}, "args_sha256": _SHA, "effect": "read"},
        path="0",
        attempt=1,
    )
    clock.ms += 1_000
    writer.append(
        EventType.STEP_FAILED,
        {
            "error": {"harness_code": "NOT_IMPLEMENTED", "message": "missing piece after 1500 ms for 42 slabs"},
            "retryable": False,
            "duration_ms": 1500,
        },
        path="0",
        attempt=1,
    )
    writer.close()
    return run_dir


def _phase_two(run_dir: Path, store: ResultStore, clock: _ScriptedClock, ids: IdSource) -> None:
    """More events on the same journal: an approval, an escalation and the completion (seqs 4 to 6)."""
    base = store.put("harness.journal_blob/1", {"value": 2}, _PRODUCER).result_id
    writer = JournalWriter(run_dir, store, clock, ids)
    clock.ms += 1_000
    writer.append(
        EventType.APPROVAL_RESOLVED,
        {
            "request_id": "ap1",
            "shown_sha256": _SHA,
            "decision": "approve",
            "rejected_items": [],
            "item_reasons": {},
            "reason": "looks fine C:\\Users\\alice\\notes",
            "by": "engineer:x",
        },
    )
    clock.ms += 1_000
    writer.append(
        EventType.RUN_ESCALATED,
        {"reason": "needs_reconciliation", "detail": "x" * 600, "evidence": [], "request_id": None},
    )
    clock.ms += 1_000
    writer.append(
        EventType.RUN_COMPLETED,
        {"output_ref": base, "output_sha256": _SHA, "draft": False},
    )
    writer.close()


def _attach(repo: Path, task_id: str, run_id: str) -> int:
    """Run `attach-run` for one task and run through the module entry point (spec 0015 4.5.1)."""
    from eng_harness.tasklog._cli import main

    clock = FixedClock(1_700_000_000_000, 1_000)
    return main(
        ["attach-run", "--task", task_id, "--run", run_id],
        workspace=repo,
        clock=clock,
        ids=SeededIdSource(b"attach", clock),
    )


def _kinds(records: list[TaskRecord]) -> list[str]:
    """The kinds of stored records, in seq order."""
    return [record.kind for record in records]


def test_attach_idempotent_incremental(tmp_path: Path) -> None:
    """Attaching twice appends nothing the second time; later events append only the new facts (AC21)."""
    repo, worktree, locks = _setup(tmp_path)
    records = _records_file(worktree, _TASK)
    _open_task(records, locks, _TASK)
    clock = _ScriptedClock()
    ids = SeededIdSource(b"journal", clock)
    store = _store(repo, clock, ids)
    run_dir = _phase_one(repo, _RUN, store, clock, ids)

    assert _attach(repo, _TASK, _RUN) == ExitCode.OK
    stored = _read(records)
    assert _kinds(stored) == ["task_opened", "owner_words", "run_attached", "run_fact"]
    attached, fact = stored[2], stored[3]
    assert isinstance(attached, RunAttached)
    assert isinstance(fact, RunFact)
    assert attached.run_id == _RUN
    assert attached.workflow == "w"
    assert attached.last_seq == 3
    assert attached.event_count == 3
    assert attached.status == "INTERRUPTED"
    assert attached.exit_code is None
    assert fact.event == "step_failed"
    assert fact.journal_seq == 3
    assert fact.code == "NOT_IMPLEMENTED"

    before = records.read_bytes()
    assert _attach(repo, _TASK, _RUN) == ExitCode.OK
    assert records.read_bytes() == before

    _phase_two(run_dir, store, clock, ids)
    assert _attach(repo, _TASK, _RUN) == ExitCode.OK
    stored = _read(records)
    assert _kinds(stored[4:]) == ["run_fact", "run_fact", "run_fact", "run_attached"]
    assert all(isinstance(record, RunFact) for record in stored[4:7])
    assert [record.event for record in stored[4:7] if isinstance(record, RunFact)] == [
        "approval_resolved",
        "run_escalated",
        "run_completed",
    ]
    refreshed = stored[7]
    assert isinstance(refreshed, RunAttached)
    assert refreshed.status == "COMPLETED"
    assert refreshed.exit_code == 0
    assert refreshed.last_seq == 6
    assert refreshed.event_count == 6

    before = records.read_bytes()
    assert _attach(repo, _TASK, _RUN) == ExitCode.OK
    assert records.read_bytes() == before


def test_runfacts_values_by_reference(tmp_path: Path) -> None:
    """Derived records hold paths, ids and codes only; messages are capped and guarded (AC23, 4.8)."""
    repo, worktree, locks = _setup(tmp_path)
    records = _records_file(worktree, _TASK)
    _open_task(records, locks, _TASK)
    clock = _ScriptedClock()
    ids = SeededIdSource(b"journal", clock)
    store = _store(repo, clock, ids)
    run_dir = _phase_one(repo, _RUN, store, clock, ids)
    _phase_two(run_dir, store, clock, ids)

    assert _attach(repo, _TASK, _RUN) == ExitCode.OK
    stored = _read(records)
    attached = stored[2]
    assert isinstance(attached, RunAttached)
    assert attached.report == f"runs/{_RUN}/report/report.html"
    assert len(attached.chain_sha256) == 64
    assert attached.timings.machine_ms == 0
    assert attached.timings.resumes == 0
    assert attached.model_files == []

    facts = [record for record in stored if isinstance(record, RunFact)]
    for fact in facts:
        assert len(fact.summary_en) <= 500
        assert "1500" not in fact.summary_en
        assert "42 slabs" not in fact.summary_en
    failed = facts[0]
    assert "missing piece" not in failed.summary_en
    approved = facts[1]
    assert approved.owner_text is not None
    assert "alice" not in approved.owner_text
    assert "<withheld:personal-path:" in approved.owner_text
    escalated = facts[2]
    assert "x" * 501 not in escalated.summary_en


def test_attach_run_refusals(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Unknown task or run is exit 6; a new run on a closed task is refused, an attached one still updates."""
    repo, worktree, locks = _setup(tmp_path)
    records = _records_file(worktree, _TASK)
    _open_task(records, locks, _TASK)
    clock = _ScriptedClock()
    ids = SeededIdSource(b"journal", clock)
    store = _store(repo, clock, ids)

    assert _attach(repo, _TASK, _RUN) == ExitCode.NOT_FOUND
    assert "not found: run" in capsys.readouterr().err
    assert _attach(repo, _TASK_B, _RUN) == ExitCode.NOT_FOUND

    run_dir = _phase_one(repo, _RUN, store, clock, ids)
    assert _attach(repo, _TASK, _RUN) == ExitCode.OK
    _write(records, locks, [_payload(_TASK, "task_closed", status="DONE", summary_en="Finished.", open_needs=[])])
    before = records.read_bytes()

    _phase_one(repo, _RUN_OTHER, store, clock, ids)
    assert _attach(repo, _TASK, _RUN_OTHER) == ExitCode.REFUSED
    assert records.read_bytes() == before

    _phase_two(run_dir, store, clock, ids)
    assert _attach(repo, _TASK, _RUN) == ExitCode.OK
    assert _kinds(_read(records))[-1] == "run_attached"
