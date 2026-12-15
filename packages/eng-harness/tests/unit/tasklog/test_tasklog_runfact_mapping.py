"""Need derivation from runs and the TLC006/TLC010 checks (spec 0015 AC22, AC24, AC40, 4.8, 4.10)."""

import hashlib
import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from eng_contract.envelope import Provenance
from eng_contract.ids import FixedClock, IdSource, SeededIdSource
from eng_contract.store import LocationClass, ResultStore, Workspace
from pydantic import TypeAdapter

from eng_harness._kinds import HARNESS_KINDS
from eng_harness.cli._exit import ExitCode
from eng_harness.journal import EventType, JournalWriter
from eng_harness.tasklog._records import NotFound, RunAttached, TaskRecord
from eng_harness.tasklog._store import append_record

_AT = "2026-11-14T10:00:00Z"
_SHA = "a" * 64
_ZERO_SHA = "0" * 64
_TASK = "task_01KDVDNA00EEHMW00B9ZA4ZDSH"
_RUN = "run_01KDVDNA00EEHMW00B9ZA4ZDSH"
_RUN_B = "run_01KDVDNA00EEHMW00B9ZA4ZDSJ"
_RUN_OLD = "run_01KDVDNA00EEHMW00B9ZA4ZDSK"
_PRODUCER = Provenance(
    tool="harness", tool_version="1", inputs={}, started_at="2026-01-01T00:00:00.000Z", duration_ms=0
)
_RECORDS = TypeAdapter(TaskRecord)
_START_MS = 1_767_225_600_000  # 2026-01-01T00:00:00.000Z
_OLD_MS = 1_704_067_200_000  # 2024-01-01T00:00:00.000Z


class _ScriptedClock:
    """A clock that returns the time last set (the writer reads it once per event)."""

    def __init__(self, ms: int = _START_MS) -> None:
        """Start at `ms`."""
        self.ms = ms

    def now_ms(self) -> int:
        """The time last set."""
        return self.ms

    def now(self) -> str:
        """The time last set as a contract timestamp."""
        return FixedClock(self.ms).now()


def _setup(tmp_path: Path) -> tuple[Path, Path, Path]:
    """A repository with `[tasklog]` (since 2025-06-01); the log worktree and the lock folder (spec 0015 4.6)."""
    repo = tmp_path / "repo"
    worktree = repo / ".eng" / "tasklog" / "worktree"
    worktree.mkdir(parents=True)
    (repo / "harness.toml").write_text(
        f'[tasklog]\nworktree = "{worktree.as_posix()}"\n'
        'integration_branch = "build/v1"\n'
        'policy = "full"\n'
        "require_task = true\n"
        'since = "2025-06-01"\n',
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


def _open_task(records: Path, locks: Path, task_id: str) -> None:
    """A task opened with the owner's Arabic request (spec 0015 4.3)."""
    _write(
        records,
        locks,
        [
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
        ],
    )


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


def _check_payload() -> dict[str, Any]:
    """A FAIL `harness.change_set_check/1` payload: one NOT_IMPLEMENTED and one SOURCE_MISSING issue."""
    meta = {"id": "harness.model_diff", "version": 1, "content_sha256": _SHA, "status": "verified"}
    trace = {
        "calc_id": "harness.model_diff",
        "calc_version": "1",
        "content_sha256": _SHA,
        "inputs": [],
        "constants": [],
        "steps": [],
        "outputs": [],
    }
    return {
        "calc": meta,
        "draft": False,
        "trace": trace,
        "status": "FAIL",
        "resolved": [
            {"item_id": "i1", "kind": "slab_section", "targets": [], "values": []},
            {"item_id": "i2", "kind": "beam_load", "targets": [], "values": []},
        ],
        "issues": [
            {
                "item_id": "i1",
                "severity": "error",
                "code": "NOT_IMPLEMENTED",
                "detail": "slab edit missing",
                "gap": "H-G1",
            },
            {"item_id": "i2", "severity": "error", "code": "SOURCE_MISSING", "detail": "beam load unsourced"},
        ],
        "complete": False,
    }


def _mapping_run(repo: Path, store: ResultStore, clock: _ScriptedClock, ids: IdSource) -> tuple[Path, str]:
    """A run journal holding one fixture per row of the 4.8 mapping; returns its folder and check result id."""
    base = store.put("harness.journal_blob/1", {"value": 1}, _PRODUCER).result_id
    check_ref = store.put("harness.change_set_check/1", _check_payload(), _PRODUCER).result_id
    run_dir = repo / "runs" / _RUN
    run_dir.mkdir(parents=True, exist_ok=True)
    writer = JournalWriter(run_dir, store, clock, ids)

    def at(type_: EventType, payload: dict[str, Any], path: str | None = None, name: str | None = None) -> None:
        clock.ms += 1_000
        if name is not None:
            writer.append(
                EventType.STEP_STARTED,
                {"kind": "tool", "name": name, "args": {}, "args_sha256": _SHA, "effect": "read"},
                path=path,
                attempt=1,
            )
            clock.ms += 1_000
        writer.append(type_, payload, path=path, attempt=1 if path else None)

    at(EventType.RUN_STARTED, _header(_RUN, base))
    at(
        EventType.STEP_FAILED,
        {
            "error": {"code": "INVALID_ARGUMENT", "message": "tool not allowed", "field": "tool", "retryable": False},
            "retryable": False,
            "duration_ms": 10,
        },
        "0",
        "bad_tool",
    )
    at(
        EventType.STEP_FAILED,
        {
            "error": {"code": "HOST_LOCKED", "message": "host locked", "retryable": False},
            "retryable": False,
            "duration_ms": 10,
        },
        "1",
        "host_tool",
    )
    at(
        EventType.STEP_FAILED,
        {
            "error": {"code": "TIMEOUT_NO_EFFECT", "message": "timed out", "retryable": True},
            "retryable": True,
            "duration_ms": 10,
        },
        "2",
        "slow_tool",
    )
    at(
        EventType.STEP_FAILED,
        {
            "error": {"harness_code": "CALC_NOT_APPROVED", "message": "calc refused"},
            "retryable": False,
            "duration_ms": 10,
        },
        "3",
        "calc_step",
    )
    at(
        EventType.STEP_FAILED,
        {
            "error": {"harness_code": "NOT_IMPLEMENTED", "message": "gap SG-7 blocks this edit"},
            "retryable": False,
            "duration_ms": 10,
        },
        "4",
        "edit_step",
    )
    at(
        EventType.STEP_COMPLETED,
        {"result": {"ref": check_ref, "summary": {}, "warnings": [], "complete": True}, "duration_ms": 10},
        "5",
        "check_step",
    )
    at(EventType.RUN_ESCALATED, {"reason": "unhandled_error", "detail": "boom", "evidence": [], "request_id": None})
    at(
        EventType.RUN_ESCALATED,
        {"reason": "host_state_mismatch", "detail": "state differs", "evidence": [], "request_id": None},
    )
    writer.close()
    return run_dir, check_ref


def _simple_run(
    repo: Path, run_id: str, store: ResultStore, clock: _ScriptedClock, ids: IdSource, *, events: int = 3
) -> Path:
    """A run folder with a header and `events - 1` step starts (no failure), at the clock's time."""
    base = store.put("harness.journal_blob/1", {"value": 1}, _PRODUCER).result_id
    run_dir = repo / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    writer = JournalWriter(run_dir, store, clock, ids)
    writer.append(EventType.RUN_STARTED, _header(run_id, base))
    for number in range(events - 1):
        clock.ms += 1_000
        writer.append(
            EventType.STEP_STARTED,
            {"kind": "tool", "name": "t", "args": {}, "args_sha256": _SHA, "effect": "read"},
            path=str(number),
            attempt=1,
        )
    writer.close()
    return run_dir


def _needs(records: Path) -> list[NotFound]:
    """The stored `not_found` records of a task, in order."""
    return [record for record in _read(records) if isinstance(record, NotFound)]


def test_runfact_mapping(tmp_path: Path) -> None:
    """One fixture per 4.8 row derives exactly the row's need; re-attaching derives nothing twice (AC22)."""
    repo, worktree, locks = _setup(tmp_path)
    records = _records_file(worktree, _TASK)
    _open_task(records, locks, _TASK)
    clock = _ScriptedClock()
    ids = SeededIdSource(b"journal", clock)
    store = _store(repo, clock, ids)
    _, check_ref = _mapping_run(repo, store, clock, ids)

    assert _attach(repo, _TASK, _RUN) == ExitCode.OK
    needs = _needs(records)
    assert [(need.category, need.gap_id, need.target) for need in needs] == [
        ("tool_not_on_allowlist", None, "bad_tool"),
        ("host_limitation", None, "host_tool"),
        ("host_limitation", None, "slow_tool"),
        ("calc_not_approved", None, "calc_step"),
        ("not_implemented", "SG-7", "edit_step"),
        ("not_implemented", "H-G1", "slab_section"),
        ("value_without_source", None, "beam_load"),
        ("harness_defect", None, None),
        ("host_limitation", None, None),
    ]
    assert needs[5].detail is not None
    assert needs[5].detail.kind == "slab_section"
    assert needs[5].detail.step_path == "5"
    assert needs[5].evidence[0].startswith(f"run:{_RUN}#seq=")
    assert f"{check_ref}#/issues/0" in needs[5].evidence
    assert f"{check_ref}#/issues/1" in needs[6].evidence
    assert [need.code for need in needs[7:]] == ["unhandled_error", "host_state_mismatch"]
    assert all(need.evidence[0].startswith(f"run:{_RUN}#seq=") for need in needs)
    assert len({need.need_id for need in needs}) == len(needs)

    before = records.read_bytes()
    assert _attach(repo, _TASK, _RUN) == ExitCode.OK
    assert records.read_bytes() == before


def test_check_tlc006(tmp_path: Path) -> None:
    """TLC006 names runs created after `since` that no task attached, and passes once attached (AC24, AC40)."""
    from eng_harness.tasklog._check import check_orphan_runs

    repo, worktree, locks = _setup(tmp_path)
    records = _records_file(worktree, _TASK)
    _open_task(records, locks, _TASK)
    clock = _ScriptedClock()
    ids = SeededIdSource(b"journal", clock)
    store = _store(repo, clock, ids)
    _simple_run(repo, _RUN, store, clock, ids)
    _simple_run(repo, _RUN_B, store, clock, ids)
    _simple_run(repo, _RUN_OLD, store, _ScriptedClock(_OLD_MS), ids)

    findings = check_orphan_runs(worktree, repo / "runs", "2025-06-01")
    assert [(finding.code, finding.detail) for finding in findings] == [
        ("TLC006", f"run {_RUN} is not attached to any task"),
        ("TLC006", f"run {_RUN_B} is not attached to any task"),
    ]

    assert _attach(repo, _TASK, _RUN) == ExitCode.OK
    findings = check_orphan_runs(worktree, repo / "runs", "2025-06-01")
    assert [finding.detail for finding in findings] == [f"run {_RUN_B} is not attached to any task"]
    assert check_orphan_runs(worktree, repo / "runs", None) == ()


def test_check_tlc010(tmp_path: Path, capsys: Any) -> None:
    """TLC010 fires when an attached run's journal grows past `last_seq`, and clears on re-attach (AC24)."""
    from eng_harness.tasklog._check import check_stale_runs
    from eng_harness.tasklog._cli import main

    repo, worktree, locks = _setup(tmp_path)
    records = _records_file(worktree, _TASK)
    _open_task(records, locks, _TASK)
    clock = _ScriptedClock()
    ids = SeededIdSource(b"journal", clock)
    store = _store(repo, clock, ids)
    run_dir = _simple_run(repo, _RUN, store, clock, ids, events=3)

    assert _attach(repo, _TASK, _RUN) == ExitCode.OK
    assert check_stale_runs(worktree, repo / "runs") == ()

    writer = JournalWriter(run_dir, store, clock, ids)
    clock.ms += 1_000
    writer.append(EventType.RUN_PAUSED, {"reason": "stop_requested", "request_ids": []})
    writer.close()

    findings = check_stale_runs(worktree, repo / "runs")
    assert [(finding.code, finding.task_id) for finding in findings] == [("TLC010", _TASK)]
    assert _RUN in findings[0].detail

    clock2 = FixedClock(1_700_000_000_000, 1_000)
    code = main(["check", "--task", _TASK], workspace=repo, clock=clock2, ids=SeededIdSource(b"check", clock2))
    assert code == ExitCode.REFUSED
    assert "TLC010" in capsys.readouterr().out

    assert _attach(repo, _TASK, _RUN) == ExitCode.OK
    assert check_stale_runs(worktree, repo / "runs") == ()
    assert any(isinstance(record, RunAttached) and record.last_seq == 4 for record in _read(records))


def test_status_unattached_runs(tmp_path: Path, capsys: Any) -> None:
    """`status` lists runs created after `since` that no task attached, in text and JSON (AC40)."""
    from eng_harness.tasklog._cli import main

    repo, worktree, locks = _setup(tmp_path)
    _open_task(_records_file(worktree, _TASK), locks, _TASK)
    clock = _ScriptedClock()
    ids = SeededIdSource(b"journal", clock)
    store = _store(repo, clock, ids)
    _simple_run(repo, _RUN, store, clock, ids)

    clock_main = FixedClock(1_700_000_000_000, 1_000)
    code = main(["status"], workspace=repo, clock=clock_main, ids=SeededIdSource(b"status", clock_main))
    assert code == ExitCode.OK
    assert f"unattached_runs={_RUN}" in capsys.readouterr().out

    code = main(["status", "--json"], workspace=repo, clock=clock_main, ids=SeededIdSource(b"status", clock_main))
    assert code == ExitCode.OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["unattached_runs"] == [_RUN]
