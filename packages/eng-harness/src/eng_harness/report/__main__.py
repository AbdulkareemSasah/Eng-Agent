"""`python -m eng_harness.report`: the A3 audit and the A7 prompt count on a run folder (spec 0007 AC35, B-354).

Read-only: the journal is opened through `JournalReader` and the result store only for reading. The run folder is
`<workspace>/runs/<run_id>`; the store is the workspace's. The exit codes are those of spec 0006 section 4.2.3.
"""

import argparse
import json
import os
import sys
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from pathlib import Path
from typing import TextIO

from eng_contract.errors import ContractError
from eng_contract.ids import SystemClock, SystemIdSource
from eng_contract.store import LocationClass, ResultStore, Workspace
from pydantic import JsonValue

from eng_harness._kinds import HARNESS_KINDS
from eng_harness._runlock import is_locked
from eng_harness._text import sanitize_terminal as clean
from eng_harness.adapters.csi._tools import engineering_params
from eng_harness.cli import ExitCode
from eng_harness.errors import JournalIntegrityError
from eng_harness.journal import JournalReader
from eng_harness.report._edit_cycle import audit_value_sources, count_prompts

WORKFLOW = "model_edit_cycle"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m eng_harness.report", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name, text in (("audit-sources", "A3: literals at engineering parameters"), ("count-prompts", "A7: prompts")):
        command = sub.add_parser(name, help=text)
        command.add_argument("run_dir", type=Path, metavar="RUN_DIR")
        command.add_argument("--json", action="store_true", help="print one JSON object")
    return parser


@contextmanager
def _untouched(run_dir: Path) -> Iterator[None]:
    """A read-only open of a WAL journal creates `-wal` and `-shm` files; remove those it created (and put the folder's
    time back) unless a live engine holds the run, so that the folder is as it was (spec 0007 AC35)."""
    side = [run_dir / f"journal.sqlite{suffix}" for suffix in ("-wal", "-shm")]
    absent, stamp = [p for p in side if not p.exists()], run_dir.stat().st_mtime_ns
    try:
        yield
    finally:
        if not is_locked(run_dir):
            for p in absent:
                p.unlink(missing_ok=True)
            os.utime(run_dir, ns=(stamp, stamp))


def _read(run_dir: Path, command: str) -> tuple[list[str], dict[str, JsonValue], int, int]:
    """The lines, the JSON object, the exit code and the last seq of the run's journal."""
    clock = SystemClock()
    workspace = Workspace(root=run_dir.resolve().parent.parent, classification=LocationClass.LOCAL)
    store = ResultStore(workspace, HARNESS_KINDS, SystemIdSource(clock), clock)
    with closing(JournalReader(run_dir)) as reader:
        events = reader.events()
        header = reader.header()
        if header.workflow != WORKFLOW:
            raise ValueError(f"run of workflow {clean(header.workflow)}, not {WORKFLOW}")
        last = events[-1].seq
        if command == "audit-sources":
            found = audit_value_sources(reader, store, engineering_params())
            lines = [f"{clean(f.path)} {clean(f.tool)} {clean(f.argument)}" for f in found]
            rows: list[JsonValue] = [{"path": f.path, "tool": f.tool, "argument": f.argument} for f in found]
            return lines, {"findings": rows}, int(bool(found)), last
        counts = count_prompts(reader)
        lines = [
            f"cycle {c.cycle}: {c.count}" + "".join(f" | {clean(r.kind)}: {clean(r.title)}" for r in c.requests)
            for c in counts
        ]
        cycles: list[JsonValue] = [
            {"cycle": c.cycle, "count": c.count, "requests": [{"kind": r.kind, "title": r.title} for r in c.requests]}
            for c in counts
        ]
        return lines, {"cycles": cycles}, 0, last


def main(argv: Sequence[str] | None = None, *, stdout: TextIO | None = None, stderr: TextIO | None = None) -> int:
    """Run one subcommand and return its exit code."""
    out, err = stdout or sys.stdout, stderr or sys.stderr
    try:
        args = _parser().parse_args(argv)
    except SystemExit as stop:
        return int(ExitCode.USAGE) if stop.code else int(ExitCode.OK)
    run_dir: Path = args.run_dir
    if not run_dir.is_dir():
        err.write(f"no such folder: {clean(str(run_dir))}\n")
        return ExitCode.NOT_FOUND
    if not (run_dir / "journal.sqlite").is_file():
        err.write(f"not a run folder: {clean(str(run_dir))}\n")
        return ExitCode.USAGE
    try:
        with _untouched(run_dir):
            lines, body, code, last = _read(run_dir, args.command)
    except JournalIntegrityError as error:
        err.write(f"{error.code}: {clean(error.message)}\n")
        return ExitCode.JOURNAL_INTEGRITY
    except (ValueError, ContractError) as error:
        err.write(f"{clean(str(error))}\n")
        return ExitCode.USAGE
    live = f"run in progress as of seq {last}" if is_locked(run_dir) else None
    if args.json:
        out.write(json.dumps({**body, "in_progress_as_of_seq": last if live else None}) + "\n")
    else:
        out.write("".join(f"{line}\n" for line in lines) + (f"{live}\n" if live else ""))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
