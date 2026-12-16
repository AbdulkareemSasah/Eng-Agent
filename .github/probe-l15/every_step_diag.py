"""Lane 15 probe (do not merge): run the edit-cycle crash matrix case by case and report every failing case.

Uses the test module's own helpers; prints, for each failing case, the worker exit code, the resume exit code, the
outcome status and the last journal events. Run from packages/eng-harness.
"""

import importlib
import json
import sys
import traceback
from pathlib import Path

sys.path.insert(0, "tests")
m = importlib.import_module("replay.edit_cycle_replay.test_crash_matrix")
cycle = m.cycle


def tail_events(root: Path) -> list[str]:
    try:
        _, events = m._events(root)
    except Exception as error:  # the journal may be unreadable after a crash
        return [f"<journal unreadable: {error!r}>"]
    return [f"{e.seq} {e.type.value} {e.path or ''} {str(e.payload)[:300]}" for e in events[-10:]]


def main(work: Path) -> None:
    base = work / "uninterrupted"
    print("base worker exit", m._process(cycle.start_run, base, None), flush=True)
    expected = m._resume(base)
    expected_view = m._view(base, expected["output"])
    cases, cut_saves = m._matrix(base)
    print(f"cases {len(cases)}", flush=True)
    failed = 0
    for number, key in enumerate(sorted(cases)):
        root = work / f"case-{number}"
        print(f"--- case {key}", flush=True)
        worker = m._process(cycle.start_run, root, cases[key])
        if worker != cycle.CRASH_EXIT:
            failed += 1
            print(f"CASE FAIL {key}: worker exit {worker} (expected {cycle.CRASH_EXIT})", flush=True)
            print("\n".join("    " + line for line in tail_events(root)), flush=True)
            continue
        resumed = m._process(cycle.resume_run, root)
        outcome_file = root / cycle.OUTCOME
        outcome = json.loads(outcome_file.read_text(encoding="utf-8")) if outcome_file.is_file() else None
        status = outcome["status"] if outcome else None
        problem = None
        if resumed != 0 or status != "COMPLETED":
            problem = f"resume exit {resumed}, status {status}"
        else:
            try:
                viewed = m._view(root, outcome["output"])
                if key in cut_saves:
                    assert m._without_revisions(viewed) == m._without_revisions(expected_view)
                else:
                    assert viewed == expected_view
            except AssertionError:
                problem = "ended differently: " + traceback.format_exc(limit=1)[-400:]
        if problem:
            failed += 1
            print(f"CASE FAIL {key}: {problem}", flush=True)
            print("\n".join("    " + line for line in tail_events(root)), flush=True)
    print(f"SUMMARY: {failed} of {len(cases)} cases failed", flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
