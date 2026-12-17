"""Readable step titles (eng-ui step names; decided for v1, owner may change): declared beside the steps, copied out by
`runs.step_title`, in English and Arabic, for every step the shipped workflows' recorded runs and the test kit take."""

import shutil
from pathlib import Path

from eng_harness import runs
from eng_harness.journal import JournalReader
from eng_harness.testing import KIT_WORKFLOW

JOURNALS = Path(__file__).resolve().parents[1] / "data" / "journals"
KIT_STEPS = (("approve", "change_set"), ("ask", "KitValues"), ("approve", "sign_off"))


def _recorded_steps(scratch: Path) -> set[tuple[str, str, str]]:
    """Read copies of the recorded journals, so the fixture folders get no SQLite sidecar files."""
    seen: set[tuple[str, str, str]] = set()
    for n, recorded in enumerate(sorted(JOURNALS.glob("*/workspace/runs/run_*"))):
        run_dir = scratch / str(n) / recorded.name
        shutil.copytree(recorded, run_dir)
        reader = JournalReader(run_dir)
        try:
            workflow = reader.run().workflow
            seen |= {(workflow, step.kind, step.name) for step in reader.steps()}
        finally:
            reader.close()
    return seen


def test_every_step_of_the_recorded_shipped_runs_has_a_title_in_both_languages(tmp_path: Path) -> None:
    steps = _recorded_steps(tmp_path)
    assert {workflow for workflow, _, _ in steps} == {"model_edit_cycle", "isolated_footing_design"}
    missing = sorted((w, k, n) for w, k, n in steps if runs.step_title(w, k, n) is None)
    assert missing == []
    for workflow, kind, name in steps:
        title = runs.step_title(workflow, kind, name)
        assert title is not None
        assert title.en.strip()
        assert title.ar.strip()


def test_the_kit_steps_have_their_own_titles() -> None:
    for kind, name in KIT_STEPS:
        title = runs.step_title(KIT_WORKFLOW, kind, name)
        assert title is not None
        assert title.en.startswith("Test kit")
    assert runs.step_title("model_edit_cycle", "ask", "KitValues") is None  # a kit title is the kit's only


def test_a_step_with_no_declared_title_has_none() -> None:
    assert runs.step_title("model_edit_cycle", "tool", "no_such_tool") is None
    assert runs.step_title("no_such_workflow", "approve", "sign_off") == runs.step_title("x", "approve", "sign_off")
