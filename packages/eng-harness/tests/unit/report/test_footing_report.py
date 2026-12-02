"""Footing report sections and marks (spec 0010 AC29).

The fixture plays the shipped footing workflow over two synthetic columns: the first
enlarges to a pass, the second is combined with its neighbour after its checks, and the
engineer rejects the review, so the run ends unsigned with the schedule, the closures and
every verdict set in the journal. All basis, reaction and load values are synthetic test
inputs from the T8/T9 stands; every number the report shows comes from the store, and
every note from the pack's own computation over those inputs. Golden files live under
`tests/data/golden/report/`: `footing-results.html` (the Results summary) and one
`footing-note-<n>.html` per verdict set, the six round-1 families in block order (bearing,
one-way shear, punching, flexure, minimum steel, development). The capped basis puts the
plan at its maximum, so the rules stay silent: the engineer enlarges the first footing
(closed `LIMIT_REACHED` at its resize with no second check round) and combines the second
(`COMBINE_REQUESTED`), and the rejected review leaves the run unsigned with the schedule,
the closures and every verdict set in the journal.
"""

import re
from pathlib import Path
from typing import Any, cast

from golden.test_report import section

from eng_harness import __version__
from eng_harness.engine import RunStatus
from eng_harness.journal import JournalReader
from eng_harness.ports import ApprovalRequest, InputRequest
from eng_harness.report import ReleaseMarks, build_report, footing_notes
from eng_harness.report._model import ReportModel, fold_report
from workflow.footing.conftest import Stand, etabs_stand, play_flow
from workflow.footing.test_block import capped_basis
from workflow.footing.test_workflow import CASES_ANSWER, flow

GOLDEN = Path(__file__).resolve().parents[2] / "data" / "golden" / "report"


def reject_review(stand: Stand, shown: InputRequest | ApprovalRequest) -> Any:
    """Combine the second footing, enlarge the first, then reject the review (no sign-off)."""
    if isinstance(shown, ApprovalRequest):
        raise AssertionError(f"no approval is asked after a rejected review: {shown.kind}")
    assert isinstance(shown, InputRequest)
    if shown.kind == "engine.decision":
        enums = [prop.get("enum", []) for prop in cast(dict[str, Any], shown.fields_schema["properties"]).values()]
        if any("accept" in enum for enum in enums):
            return stand.choose(shown, "reject")
        answer = stand.choose(shown, "enlarge_plan")
        keys = list(answer.choices or {})
        assert keys, shown
        return answer.model_copy(
            update={"choices": {key: ("combine_with_neighbor" if key == keys[-1] else "enlarge_plan") for key in keys}}
        )
    properties = cast(dict[str, Any], shown.fields_schema["properties"])
    assert "service_cases" in properties, f"unexpected screen: {shown.kind} {shown.title}"
    return stand.give(shown, CASES_ANSWER)


def footing_run(tmp_path: Path) -> tuple[Stand, ReportModel, JournalReader]:
    """Play the two-column fixture and fold its journal; the caller closes the reader."""
    stand, model = etabs_stand(
        tmp_path / "stand",
        columns=(("C1", "J1", 400.0, 400.0, 0.0, 0.0), ("C2", "J2", 400.0, 400.0, 5000.0, 0.0)),
        basis=capped_basis(),
    )
    outcome = play_flow(stand, flow(), model, responder=reject_review)
    assert outcome.status is RunStatus.COMPLETED
    reader = JournalReader(stand.workspace.root / "runs" / stand.run_id)
    return stand, fold_report(reader, stand.store), reader


def verdict_set_ids(model: ReportModel) -> list[str]:
    """The verdict-set result ids of the run, in journal order."""
    return [entry.result_id for entry in model.results if entry.kind == "verdicts.set/1"]


def shown_sections(tmp_path: Path, html: str) -> str:
    """The Results summary with the volatile fixture root normalized (the stored model path).

    The root is scaffolding, not an engineering value; every other byte is compared exactly.
    The separator is normalized too, so the golden holds on Windows and on Linux.
    """
    return section(html, "Results summary", "Sources").replace(str(tmp_path), "<tmp>").replace("\\", "/")


def test_sections_and_marks(tmp_path: Path) -> None:
    """AC29: the report shows the schedule and the early closures, and carries the DRAFT marks."""
    from eng_harness.report._sections import render_sections

    stand, model, reader = footing_run(tmp_path)
    try:
        assert model.results, "the fixture journal references no stored results"
        html = render_sections(model, reader, stand.store)
        results = shown_sections(tmp_path, html)
        assert results == (GOLDEN / "footing-results.html").read_text(encoding="utf-8")
        assert "Footing schedule" in results
        assert "Footing closures" in results
        assert "Calculation notes" in results
        assert "COMBINE_REQUESTED" in results
        cells = re.findall(r'<td class="v"><a href="(#[^"]+)">', results)
        assert cells, "the footing sections hold no cited value cell"
        for target in cells:
            assert f'id="{target[1:]}"' in html, f"value cell links nowhere: {target}"
        notes = footing_notes(stand.store, verdict_set_ids(model))
        assert len(notes) == len(verdict_set_ids(model)) > 0
        for index, (name, note) in enumerate(sorted(notes.items())):
            assert note == (GOLDEN / f"footing-note-{index:02d}.html").read_text(encoding="utf-8"), name
            assert name.endswith(".html")
        full = build_report(reader, stand.store, ReleaseMarks(records={}), stand.clock, __version__)
        assert "<title>DRAFT" in full or ">DRAFT" in full
        assert "DRAFT SOURCES" in full
    finally:
        reader.close()
