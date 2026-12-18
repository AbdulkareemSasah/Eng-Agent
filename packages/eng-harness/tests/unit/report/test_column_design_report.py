"""Column report sections and marks (spec 0013 AC30).

The fixture plays the shipped `column_design` workflow over the synthetic etabs-mcp fake (the revise
scenario of `test_cycle.py`: Failing grows from ConcSq to ConcBig) and the `column_revit_update`
workflow over the synthetic Revit stand. Every number the report shows comes from the store; the
assertions name the sections AC30 requires and check that every cited value cell links to its source.
"""

import re
from contextlib import closing
from pathlib import Path

from eng_contract.store import ResultStore
from workflow.column_design._revit_stand import build_stand as build_revit_stand
from workflow.column_design.conftest import (
    BIG_SECTION,
    FAILING,
    LAYOUT,
    LAYOUT_BIG,
    STEEL,
    ColumnStand,
    DesignScript,
    rect_proposal,
    run_design,
)
from workflow.edit_cycle.conftest import VALUES, build_stand

from eng_harness import __version__
from eng_harness.engine import RunStatus
from eng_harness.journal import JournalReader
from eng_harness.report import ReleaseMarks, build_report
from eng_harness.report._model import fold_report
from eng_harness.report._sections import render_sections


def _column_stand(root: Path) -> ColumnStand:
    """A ColumnStand built exactly as the workflow conftest's `column_stand` fixture builds it."""
    return ColumnStand(
        **vars(
            build_stand(
                root,
                values={
                    **VALUES,
                    "materials.concrete_fc_MPa": (30.0, "MPa"),
                    "materials.rebar_fy_MPa": (420.0, "MPa"),
                    "columns.effective_length_factor_ratio": (1.0, "1"),
                    "modeling.section_increment_mm": (50.0, "mm"),
                    "modeling.section_rounding": ("up", None),
                    "attempts.column_inputs": (2, None),
                    "attempts.cycles": (6, None),
                },
            )
        )
    )


def _assert_links_resolve(html: str) -> None:
    cells = re.findall(r'<td class="v"><a href="(#[^"]+)">', html)
    assert cells, "the column sections hold no cited value cell"
    for target in cells:
        assert f'id="{target[1:]}"' in html, f"value cell links nowhere: {target}"


def _sections_of(stand_run_dir: Path, store: ResultStore) -> str:
    with closing(JournalReader(stand_run_dir)) as reader:
        model = fold_report(reader, store)
        return render_sections(model, reader, store)


def test_sections(tmp_path: Path) -> None:
    """AC30: columns and verdict sources, the size chain, the map, plan, read-back, notice, draft marks."""
    stand = _column_stand(tmp_path / "design")
    outcome = run_design(
        stand,
        DesignScript(
            frames=[STEEL, FAILING],
            layouts=[LAYOUT, LAYOUT_BIG],
            turns=["revise", "accept"],
            proposals=[[rect_proposal(FAILING, 650.0)]],
            member_choices=[["change_section"]],
        ),
    )
    assert outcome.status is RunStatus.COMPLETED, outcome
    html = _sections_of(stand.run_dir, stand.store)
    for title in ("Columns", "Column review", "Verdict sources", "Size chain", "Section match"):
        assert title in html, title
    assert STEEL in html
    assert FAILING in html
    assert BIG_SECTION in html  # the matched model section at the end of the size chain
    assert "code_pack" in html
    assert "host" in html
    assert "aci318_14.22_4_2_1.max_axial_strength" in html
    _assert_links_resolve(html)
    with closing(JournalReader(stand.run_dir)) as reader:
        full = build_report(reader, stand.store, ReleaseMarks(records={}), stand.clock, __version__)
    assert "DRAFT SOURCES" in full

    revit = build_revit_stand(tmp_path / "revit")
    revit_outcome = revit.play()
    assert revit_outcome.status is RunStatus.COMPLETED, revit_outcome
    revit_html = _sections_of(revit.run_dir, revit.store)
    for title in ("Frame element map", "Revit update plan", "Revit read-back", "Revit document is unsaved"):
        assert title in revit_html, title
    assert "col-3001" in revit_html
    assert "C500x500" in revit_html
    assert "PASS" in revit_html
    _assert_links_resolve(revit_html)
