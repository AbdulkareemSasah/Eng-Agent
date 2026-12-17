"""Lane 15 probe (do not merge): the edit-cycle crash matrix with 4 cases at a time, the way test_every_step runs it.

`own-locks` gives every case process a host-lock folder of its own (XDG_STATE_HOME / LOCALAPPDATA under the case
folder); `shared-locks` leaves them on one folder for the whole run, as the pytest session fixture does. Prints each
failing case with its worker exit, resume exit, outcome status and last journal events. Run from packages/eng-harness.
"""

import importlib
import json
import os
import sys
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, "tests")
m = importlib.import_module("replay.edit_cycle_replay.test_crash_matrix")
cycle = m.cycle


def _own_lock(root: Path) -> None:
    locks = root / "host-locks"
    locks.mkdir(parents=True, exist_ok=True)
    os.environ["XDG_STATE_HOME"] = str(locks)
    os.environ["LOCALAPPDATA"] = str(locks)


def start_own(root: Path, crash: object) -> None:
    _own_lock(root)
    cycle.start_run(root, crash)


def resume_own(root: Path) -> None:
    _own_lock(root)
    cycle.resume_run(root)


def tail_events(root: Path) -> list[str]:
    try:
        _, events = m._events(root)
    except Exception as error:
        return [f"<journal unreadable: {error!r}>"]
    return [f"{e.seq} {e.type.value} {e.path or ''} {str(e.payload)[:300]}" for e in events[-8:]]


def run_case(mode: str, root: Path, key: object, crash: object, expected: object, cut_save: bool) -> str | None:
    start, resume = (start_own, resume_own) if mode == "own-locks" else (cycle.start_run, cycle.resume_run)
    worker = m._process(start, root, crash)
    if worker != cycle.CRASH_EXIT:
        return f"worker exit {worker}\n" + "\n".join("    " + line for line in tail_events(root))
    resumed = m._process(resume, root)
    out = root / cycle.OUTCOME
    outcome = json.loads(out.read_text(encoding="utf-8")) if out.is_file() else None
    status = outcome["status"] if outcome else None
    if resumed != 0 or status != "COMPLETED":
        return f"resume exit {resumed}, status {status}\n" + "\n".join("    " + line for line in tail_events(root))
    try:
        viewed = m._view(root, outcome["output"])
        if cut_save:
            assert m._without_revisions(viewed) == m._without_revisions(expected)
        else:
            assert viewed == expected
    except AssertionError:
        return "ended differently: " + traceback.format_exc(limit=1)[-300:]
    return None


def main(mode: str, work: Path) -> None:
    if mode == "own-locks":
        _own_lock(work / "uninterrupted-locks")
    else:
        locks = work / "shared-locks"
        locks.mkdir(parents=True, exist_ok=True)
        os.environ["XDG_STATE_HOME"] = str(locks)
        os.environ["LOCALAPPDATA"] = str(locks)
    base = work / "uninterrupted"
    print("base worker exit", m._process(cycle.start_run, base, None), flush=True)
    expected = m._resume(base)
    expected_view = m._view(base, expected["output"])
    cases, cut_saves = m._matrix(base)
    print(f"mode {mode}, cases {len(cases)}, lanes {m.LANES}", flush=True)
    roots = {key: work / f"case-{n}" for n, key in enumerate(sorted(cases))}
    with ThreadPoolExecutor(max_workers=m.LANES) as lanes:
        futures = {
            key: lanes.submit(run_case, mode, roots[key], key, cases[key], expected_view, key in cut_saves)
            for key in sorted(cases)
        }
    failed = [(key, f.result()) for key, f in futures.items() if f.result() is not None]
    for key, problem in failed:
        print(f"CASE FAIL {key}: {problem}", flush=True)
    print(f"SUMMARY {mode}: {len(failed)} of {len(cases)} cases failed", flush=True)


if __name__ == "__main__":
    main(sys.argv[1], Path(sys.argv[2]))
