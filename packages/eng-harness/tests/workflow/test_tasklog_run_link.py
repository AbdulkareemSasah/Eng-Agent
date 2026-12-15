"""`run`/`resume --task` and `require_task` through the fake engine (spec 0015 AC28, 4.5.3, 4.6)."""

import hashlib
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import pytest
from eng_contract.store import FakeLocationProbe
from helpers.cli_deps import WORKFLOW, Rig, approves, completes
from pydantic import TypeAdapter

import eng_harness.cli as cli_mod
import eng_harness.cli._wiring as wiring_mod
from eng_harness.cli import ExitCode
from eng_harness.tasklog._records import RunAttached, TaskRecord
from eng_harness.tasklog._store import append_record

_AT = "2026-11-14T10:00:00Z"
_SHA = "a" * 64
_ZERO_SHA = "0" * 64
_TASK = "task_01KDVDNA00EEHMW00B9ZA4ZDSH"
_RECORDS = TypeAdapter(TaskRecord)


@pytest.fixture(autouse=True)
def _local_workspace(monkeypatch: pytest.MonkeyPatch) -> None:
    """Classify the rig workspace as local on every OS (the Windows probe reads the temp folder as unknown here)."""
    monkeypatch.setattr(cli_mod, "default_location_probe", lambda: FakeLocationProbe())
    monkeypatch.setattr(wiring_mod, "default_location_probe", lambda: FakeLocationProbe())


def _tasklog_config(rig: Rig, *, require_task: bool = True) -> Path:
    """Write `[tasklog]` into the rig workspace's harness.toml and return the log worktree (spec 0015 4.6)."""
    worktree = rig.workspace / ".eng" / "tasklog" / "worktree"
    rig.workspace.mkdir(parents=True, exist_ok=True)
    (rig.workspace / "harness.toml").write_text(
        f'[tasklog]\nworktree = "{worktree.as_posix()}"\n'
        'integration_branch = "build/v1"\n'
        'policy = "full"\n'
        f"require_task = {'true' if require_task else 'false'}\n",
        encoding="utf-8",
    )
    return worktree


def _payload(kind: str, **fields: Any) -> dict[str, Any]:
    """One record payload with the common fields of spec 0015 4.3; the store assigns seq and prev_sha256."""
    return {
        "schema": "harness.tasklog_record/1",
        "task_id": _TASK,
        "seq": 1,
        "at": _AT,
        "kind": kind,
        "by": "agent:test-tool",
        "policy": "full",
        "redactions": [],
        "prev_sha256": _ZERO_SHA,
        **fields,
    }


def _open_task(worktree: Path) -> Path:
    """An open task (opened plus the owner's request) in the log worktree; returns its records file."""
    records = worktree / "tasklog" / "tasks" / "2026" / "11" / _TASK / "records.jsonl"
    locks = worktree.parent / "locks"
    rows: Iterable[dict[str, Any]] = [
        _payload(
            "task_opened",
            title_en="Build the model.",
            agent={"tool": "test-tool"},
            session={"place": "local"},
            repo_commit="a" * 40,
            integration_branch="build/v1",
            harness_version="0.1.0",
        ),
        _payload(
            "owner_words",
            role="request",
            lang="ar",
            text="من فضلك نفذ المطلوب",
            text_sha256=hashlib.sha256("من فضلك نفذ المطلوب".encode()).hexdigest(),
        ),
    ]
    for row in rows:
        append_record(records, locks, _RECORDS.validate_python(row))
    return records


def _read(records: Path) -> list[TaskRecord]:
    """The stored records of a task file, validated (spec 0015 4.3)."""
    return [_RECORDS.validate_json(line) for line in records.read_bytes().split(b"\n") if line]


def _attached(records: Path) -> list[RunAttached]:
    """The `run_attached` snapshots stored for the task, in order."""
    return [record for record in _read(records) if isinstance(record, RunAttached)]


def test_run_task_link(tmp_path: Path) -> None:
    """`run --task` attaches at start and at exit, exit 10 included; `resume --task` continues the same run (AC28)."""
    rig = Rig(tmp_path, script=completes, real_tasklog=True)
    records = _open_task(_tasklog_config(rig))

    assert rig.main("run", WORKFLOW, "--task", _TASK, "--progress", "off") == ExitCode.OK
    [run_id] = rig.run_ids()
    attached = _attached(records)
    assert [(record.status, record.last_seq) for record in attached] == [("RUNNING", 0), ("COMPLETED", 2)]
    assert attached[0].workflow == WORKFLOW
    assert attached[1].exit_code == 0

    assert rig.main("resume", run_id, "--task", _TASK, "--progress", "off") == ExitCode.OK
    attached = _attached(records)
    assert (attached[-1].status, attached[-1].last_seq) == ("COMPLETED", 4)

    paused = Rig(tmp_path / "paused", script=approves(wait=False), real_tasklog=True)
    paused_records = _open_task(_tasklog_config(paused))
    code = paused.main("run", WORKFLOW, "--task", _TASK, "--no-wait", "--progress", "off")
    assert code == ExitCode.AWAITING_ENGINEER
    last = _attached(paused_records)[-1]
    assert (last.status, last.exit_code) == ("PAUSED", 10)


def test_require_task_refuses(tmp_path: Path) -> None:
    """With `require_task`, a run without a task is refused with exit 2 and no run folder (AC28)."""
    rig = Rig(tmp_path)
    _tasklog_config(rig, require_task=True)

    assert rig.main("run", WORKFLOW, "--no-report", "--progress", "off") == ExitCode.USAGE
    assert rig.run_ids() == []
    assert "require_task" in rig.err.getvalue()
    assert rig.task_attached == []

    environ = {"ENG_WORKSPACE": str(rig.workspace), "ENG_TASK_ID": _TASK}
    assert rig.main("run", WORKFLOW, "--no-report", "--progress", "off", environ=environ) == ExitCode.OK
    [run_id] = rig.run_ids()
    assert rig.task_attached == [(_TASK, run_id, True), (_TASK, run_id, False)]


def test_no_section_exempt(tmp_path: Path) -> None:
    """Without a `[tasklog]` section, `--task` is accepted and ignored; nothing is refused or logged (AC28)."""
    rig = Rig(tmp_path)

    assert rig.main("run", WORKFLOW, "--task", _TASK, "--no-report", "--progress", "off") == ExitCode.OK
    assert rig.task_attached == []
    assert not (rig.workspace / ".eng" / "tasklog").exists()

    plain = Rig(tmp_path / "plain")
    assert plain.main("run", WORKFLOW, "--no-report", "--progress", "off") == ExitCode.OK
    assert plain.task_attached == []
