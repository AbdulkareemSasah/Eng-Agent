"""Replay of a recorded journal of the model edit cycle (plan 0007 T12; spec 0007 AC28, process/05 section 2).

The recorded journal is tests/data/journals/edit_cycle/: the run folder and the result store of one uninterrupted
two-cycle run of the shipped `model_edit_cycle` over the synthetic CSI fake, with `run.json` (run id and basis) and
`expected.json` (the recorded output). It was made by `record_fixture` of `replay.edit_cycle_replay`, once, from
packages/eng-harness:

    uv run --package eng-harness python -c "import sys; sys.path[:0] = ['tests', 'tests/replay']; \
        from pathlib import Path; from replay.edit_cycle_replay import record_fixture; \
        record_fixture(Path('<an empty scratch folder>'))"

The test copies the fixture to a new folder and resumes the run in a new process. The run is completed, so its recorded
steps are read, not run: the resume calls no tool, so the fake server's control file (which logs every call it serves)
is unchanged and the ledger is empty, and the journal gets no new event. A divergence from the recording would raise.
"""

from __future__ import annotations

import importlib
import json
import multiprocessing
import shutil
from pathlib import Path
from typing import Any

from eng_harness.engine import RunStatus
from eng_harness.journal import EventType, JournalReader
from eng_harness.journal import _events as ev

cycle: Any = importlib.import_module("replay.edit_cycle_replay")
"""The package under its runtime name (see test_crash_matrix.py)."""


def _replay(root: Path) -> None:
    """Resume the run of `root` in a process of its own (started by `spawn`) and wait for it to end."""
    process = multiprocessing.get_context("spawn").Process(target=cycle.resume_run, args=(root,))
    process.start()
    process.join()
    assert process.exitcode == 0, "the replay failed"


def _events(root: Path) -> list[ev.Event]:
    """The events of the run folder of `root`."""
    reader = JournalReader(next((root / "workspace" / "runs").glob("run_*")))
    try:
        return reader.events()
    finally:
        reader.close()


def test_recorded_journal_replays(tmp_path: Path) -> None:
    """AC28: the recorded journal replays to the recorded output in a new process, with no host call or new event."""
    root = tmp_path / "replay"
    shutil.copytree(cycle.FIXTURE, root)
    recorded = json.loads((root / "expected.json").read_text(encoding="utf-8"))
    before, control = _events(root), (root / "control.json").read_bytes()
    assert before[-1].type is EventType.RUN_COMPLETED
    _replay(root)
    outcome: dict[str, object] = json.loads((root / cycle.OUTCOME).read_text(encoding="utf-8"))
    assert outcome == {"status": RunStatus.COMPLETED.value, "output": recorded}
    assert cycle.read_ledger(root) == [], "a tool call reached the host during the replay"
    assert (root / "control.json").read_bytes() == control, "the fake server was called during the replay"
    assert _events(root) == before  # the journal is unchanged: the resume appended nothing
