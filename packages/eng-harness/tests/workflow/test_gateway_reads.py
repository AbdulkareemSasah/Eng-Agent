"""What a gateway reads through `eng_harness.runs`: runs, a run's folder, journal and stop request (linking item 2)."""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from eng_contract.store import Workspace
from helpers.cli_deps import WORKFLOW, Rig, approves, completes

from eng_harness import runs
from eng_harness._runlock import RunLock
from eng_harness.cli._control import STOP_FILE, write_stop
from eng_harness.journal import JournalReader, RunView
from workflow.test_run_layer import Approvals, NoInputs

MISSING = "run_01ARZ3NDEKTSV4RRFFQ69G5FAV"


def _start(
    rig: Rig, services: runs.RunServices | None = None, *, report: bool = False
) -> tuple[runs.HarnessConfig, Workspace, str]:
    rig.workspace.mkdir(parents=True, exist_ok=True)
    environ = {"ENG_WORKSPACE": str(rig.workspace)}
    workspace = runs.open_workspace(environ)
    config = runs.load_config(runs.resolve_config_path(None, environ, workspace.root))
    request = runs.StartRequest(WORKFLOW, runs.PermissionMode.WORK_ON_COPY, runs.RunClass.TRIAL)
    engineer = runs.EngineerPorts(approvals=Approvals(approve=False), inputs=NoInputs())
    result = runs.start_run(services or rig.deps(), config, workspace, request, engineer, report=report)
    return config, workspace, result.outcome.run_id


def test_run_folder_is_the_folder_of_a_run_with_a_journal(tmp_path: Path) -> None:
    rig = Rig(tmp_path, script=completes)
    _, workspace, run_id = _start(rig)
    assert runs.run_folder(workspace, run_id) == rig.runs / run_id
    for missing in (MISSING, "not-a-run", "../outside"):
        with pytest.raises(runs.RunRefusedError) as refused:
            runs.run_folder(workspace, missing)
        assert refused.value.kind is runs.RefusalKind.NOT_FOUND


def test_report_path_is_where_finish_writes_the_report(tmp_path: Path) -> None:
    rig = Rig(tmp_path, script=completes)
    rig.workspace.mkdir(parents=True, exist_ok=True)
    environ = {"ENG_WORKSPACE": str(rig.workspace)}
    workspace = runs.open_workspace(environ)
    config = runs.load_config(runs.resolve_config_path(None, environ, workspace.root))
    request = runs.StartRequest(WORKFLOW, runs.PermissionMode.WORK_ON_COPY, runs.RunClass.TRIAL)
    engineer = runs.EngineerPorts(approvals=Approvals(approve=False), inputs=NoInputs())
    result = runs.start_run(rig.deps(), config, workspace, request, engineer)  # the report is written
    run_id = result.outcome.run_id
    assert result.report is not None
    assert runs.report_path(workspace, run_id) == result.report
    assert runs.report_path(workspace, run_id).read_text(encoding="utf-8").startswith("<!doctype html>")


def test_report_path_is_given_whether_or_not_the_report_exists(tmp_path: Path) -> None:
    rig = Rig(tmp_path, script=completes)
    _, workspace, run_id = _start(rig, report=False)
    path = runs.report_path(workspace, run_id)
    assert not path.exists()
    assert path.parent.parent == runs.run_folder(workspace, run_id)


def test_report_path_refuses_no_such_run_as_run_folder_does(tmp_path: Path) -> None:
    rig = Rig(tmp_path, script=completes)
    _, workspace, _ = _start(rig)
    for missing in (MISSING, "not-a-run", "../outside"):
        with pytest.raises(runs.RunRefusedError) as refused:
            runs.report_path(workspace, missing)
        assert refused.value.kind is runs.RefusalKind.NOT_FOUND
        with pytest.raises(runs.RunRefusedError) as by_folder:
            runs.run_folder(workspace, missing)
        assert str(refused.value) == str(by_folder.value)


def test_list_runs_newest_first_with_damaged_journals_named(tmp_path: Path) -> None:
    rig = Rig(tmp_path, script=completes)
    services = rig.deps()  # one id source for both runs
    _, workspace, first = _start(rig, services)
    rig.script = approves(wait=False)
    _, _, second = _start(rig, services)
    damaged = rig.runs / "run_7ZZZZZZZZZZZZZZZZZZZZZZZZZ"
    damaged.mkdir()
    (damaged / "journal.sqlite").write_bytes(b"not a journal")
    (rig.runs / "notes").mkdir()  # not a run folder: left out
    listed = runs.list_runs(workspace)
    assert [r.run_id for r in listed] == [second, first, damaged.name]
    assert [r.view.status if r.view else None for r in listed] == ["PAUSED", "COMPLETED", None]
    assert listed[0].view is not None
    assert listed[0].view.pending == ("apr_one",)
    assert (listed[0].error, listed[2].view) == (None, None)
    assert listed[2].error is not None
    assert [r.run_id for r in runs.list_runs(workspace, limit=1)] == [second]


def test_list_runs_of_an_empty_workspace(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.workspace.mkdir(parents=True)
    workspace = runs.open_workspace({"ENG_WORKSPACE": str(rig.workspace)})
    assert runs.list_runs(workspace) == []


def test_open_journal_reads_steps_and_requests(tmp_path: Path) -> None:
    rig = Rig(tmp_path, script=approves(wait=False))
    _, workspace, run_id = _start(rig)
    with closing(runs.open_journal(workspace, run_id)) as journal:
        assert journal.run().status == "PAUSED"
        assert [(r.request_id, r.title, r.resolution) for r in journal.requests()] == [
            ("apr_one", "Apply the change", None)
        ]
    with pytest.raises(runs.RunRefusedError):
        runs.open_journal(workspace, MISSING)


def test_read_stop_request_of_a_run(tmp_path: Path) -> None:
    rig = Rig(tmp_path, script=completes)
    _, workspace, run_id = _start(rig)
    assert runs.read_stop_request(workspace, run_id) is None
    lock = RunLock(rig.runs / run_id)
    lock.acquire()
    try:
        runs.request_stop(workspace, run_id, rig.deps().clock, by="interface")
    finally:
        lock.release()
    stop = runs.read_stop_request(workspace, run_id)
    assert stop is not None
    assert isinstance(stop, runs.StopRequest)
    assert stop.by == "interface"
    write_stop(rig.runs / run_id, "signal", rig.deps().clock)
    again = runs.read_stop_request(workspace, run_id)
    assert again is not None
    assert again.by == "signal"
    (rig.runs / run_id / STOP_FILE).write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="damaged"):
        runs.read_stop_request(workspace, run_id)
    with pytest.raises(runs.RunRefusedError):
        runs.read_stop_request(workspace, MISSING)


def _damaged_listing(rig: Rig, workspace: Workspace, folder: Path) -> list[runs.RunListing]:
    """List the runs; `folder` must be listed with an error, the others with their views."""
    listed = runs.list_runs(workspace)
    broken = [r for r in listed if r.run_id == folder.name]
    assert len(broken) == 1
    assert (broken[0].view, broken[0].error is not None) == (None, True)
    assert all(r.view is not None for r in listed if r.run_id != folder.name)
    return listed


def test_list_runs_lists_a_journal_whose_schema_is_not_written_yet(tmp_path: Path) -> None:
    rig = Rig(tmp_path, script=completes)
    _, workspace, done = _start(rig)
    starting = rig.runs / "run_7ZZZZZZZZZZZZZZZZZZZZZZZZZ"
    starting.mkdir()
    sqlite3.connect(starting / "journal.sqlite").close()  # created by a starting run, no schema yet
    listed = _damaged_listing(rig, workspace, starting)
    assert [r.run_id for r in listed] == [done, starting.name]
    assert "no such table" in (listed[1].error or "")


def test_list_runs_lists_a_locked_journal_and_the_other_runs(tmp_path: Path) -> None:
    rig = Rig(tmp_path, script=completes)
    _, workspace, done = _start(rig)
    busy = rig.runs / "run_7ZZZZZZZZZZZZZZZZZZZZZZZZZ"
    busy.mkdir()
    holder = sqlite3.connect(busy / "journal.sqlite")
    try:
        holder.execute("create table t (x)")
        holder.commit()
        holder.execute("PRAGMA locking_mode=EXCLUSIVE")
        holder.execute("BEGIN EXCLUSIVE")
        holder.execute("insert into t values (1)")
        listed = _damaged_listing(rig, workspace, busy)
    finally:
        holder.rollback()
        holder.close()
    assert [r.run_id for r in listed] == [done, busy.name]
    assert "locked" in (listed[1].error or "")


@pytest.mark.parametrize("error", [sqlite3.InterfaceError("closed"), sqlite3.Error("busy"), OSError("vanished")])
def test_list_runs_lists_a_run_whose_reading_fails_and_goes_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    rig = Rig(tmp_path, script=completes)
    services = rig.deps()
    _, workspace, first = _start(rig, services)
    _, _, second = _start(rig, services)
    real = JournalReader.run

    def failing(reader: JournalReader) -> RunView:
        if reader._run_dir.name == second:
            raise error
        return real(reader)

    monkeypatch.setattr(JournalReader, "run", failing)
    listed = _damaged_listing(rig, workspace, rig.runs / second)
    assert {r.run_id for r in listed} == {first, second}
    broken = next(r for r in listed if r.run_id == second)
    assert broken.error == f"journal cannot be read: {error}"
