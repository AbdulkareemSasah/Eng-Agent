"""`python -m eng_harness.report`: A3 and A7 on a real run folder, read-only (plan 0007 T11; spec 0007 AC35, B-354).

The run folder is `<workspace>/runs/<run_id>`, the layout of the command line; the result store is the workspace's.
"""

import json
import sqlite3
from io import StringIO
from pathlib import Path

from eng_contract.ids import IdSource
from eng_contract.store import ResultStore
from fixtures.report_run import HEADER
from pydantic import JsonValue

from eng_harness._runlock import RunLock
from eng_harness.adapters.csi._tools import engineering_params
from eng_harness.journal import EventType

from .journal_script import PRODUCER, Script


def _run(tmp_path: Path, store: ResultStore, ids: IdSource, *, workflow: str = "model_edit_cycle") -> tuple[Path, str]:
    """A run folder with one cycle: a literal at an engineering parameter, a sourced write, a re-asked approval."""
    folder = tmp_path / "ws" / "runs" / f"run_{ids.new_ulid()}"
    folder.mkdir(parents=True)
    tool, names = next((t, sorted(n)) for t, n in sorted(engineering_params().items()) if n)
    s = Script(folder, store, ids)
    s.at(0, EventType.RUN_STARTED, {**HEADER, "workflow": workflow, "input_ref": s.base, "basis_ref": s.base})
    s.begin("1/0/0", 10)
    who = {"entered_by": "x", "entered_at": "2026-01-01T00:00:00.000Z"}
    given: dict[str, JsonValue] = {"step": "1", "fields": {"f": {"value": 12.5, "unit": "mm", **who}}}
    sourced = {"$ref": f"{store.put('basis.engineer_input/1', given, PRODUCER).result_id}#/fields/f/value"}
    s.step("1/0/0/0", "tool", tool, 11, 10, effect="write", args={names[0]: 12.5})
    s.step("1/0/0/1", "tool", tool, 12, 10, effect="write", args={names[0]: sourced, "other": 1})
    s.approval("ap1", "CHANGE_SET", 13, 1)
    s.approval("ap2\x1b[31m", "CHANGE_SET", 15, 1)
    s.end("1/0/0", 10, 20)
    s.writer.close()
    return folder, f"{tool} {names[0]}"


def _main(*argv: str) -> tuple[int, str, str]:
    from eng_harness.report.__main__ import main

    out, err = StringIO(), StringIO()
    return main(list(argv), stdout=out, stderr=err), out.getvalue(), err.getvalue()


def test_audit_and_count_read_run_folder(tmp_path: Path, store: ResultStore, ids: IdSource) -> None:
    """AC35: one line per finding (step path, tool, argument) and per cycle (count, kinds and titles); `--json`."""
    folder, found = _run(tmp_path, store, ids)
    code, out, _ = _main("audit-sources", str(folder))
    assert code == 1
    assert [line.split() for line in out.splitlines()] == [["1/0/0/0", *found.split()]]
    code, out, _ = _main("count-prompts", str(folder))
    assert code == 0
    (line,) = out.splitlines()
    assert "1" in line.split()
    assert "CHANGE_SET" in line
    assert "ap2<U+001B>[31m" in line
    assert "\x1b" not in out
    code, out, _ = _main("audit-sources", str(folder), "--json")
    assert code == 1
    assert isinstance(json.loads(out), dict)
    assert "1/0/0/0" in out
    assert found.split()[0] in out
    code, out, _ = _main("count-prompts", "--json", str(folder))
    assert code == 0
    assert isinstance(json.loads(out), dict)
    assert "ap2" in out
    assert "\x1b" not in out


def _snapshot(root: Path) -> dict[str, tuple[bytes, int]]:
    return {str(p): (p.read_bytes(), p.stat().st_mtime_ns) for p in sorted(root.rglob("*")) if p.is_file()}


def test_entry_is_read_only_and_exit_codes(tmp_path: Path, store: ResultStore, ids: IdSource) -> None:
    """AC35: bytes and times unchanged; 2 usage, not a run folder or another workflow; 5 altered; 6 no folder."""
    folder, _ = _run(tmp_path, store, ids)
    other, _ = _run(tmp_path, store, ids, workflow="column_design")
    bare = tmp_path / "ws" / "runs" / "run_bare"
    bare.mkdir()
    held = RunLock(folder)
    held.acquire()
    held.release()  # the lock file now exists, as after any run
    before = _snapshot(tmp_path)
    assert _main("audit-sources", str(folder))[0] == 1
    assert _main("count-prompts", str(folder))[0] == 0
    code, _, err = _main("count-prompts", str(other))
    assert (code, "column_design" in err) == (2, True)
    assert _main("audit-sources", str(bare))[0] == 2
    assert _main("audit-sources", str(tmp_path / "ws" / "runs" / "run_none"))[0] == 6
    assert _main("audit-sources")[0] == 2
    assert _main("bogus", str(folder))[0] == 2
    assert _snapshot(tmp_path) == before
    held.acquire()
    try:
        code, out, _ = _main("count-prompts", str(folder))
    finally:
        held.release()
    assert code == 0
    assert "run in progress as of seq" in out
    conn = sqlite3.connect(folder / "journal.sqlite")
    try:
        conn.execute("DROP TRIGGER events_no_update")
        conn.execute("UPDATE events SET chain_sha256 = ? WHERE seq = 2", ("f" * 64,))
        conn.commit()
    finally:
        conn.close()
    code, _, err = _main("audit-sources", str(folder))
    assert (code, "seq 2" in err) == (5, True)
