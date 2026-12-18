"""The value-source and verdict-source audits over the column journals (spec 0013 AC21).

The steel-only journal carries a host verdict and no code check; the revise journal of `test_cycle.py`
carries code-pack verdicts, the generated change set and the design record. Over both, the edit
cycle's `audit_value_sources` finds no unsourced engineering argument and `audit_verdict_sources`
finds no verdict without a source, a check id or (for `code_pack`) a clause. The Revit journal is
audited for verdict sources too (it holds no review, so the audit must simply stay silent).
"""

from contextlib import closing
from pathlib import Path

from eng_contract.store import ResultStore

from eng_harness.adapters.csi._tools import engineering_params
from eng_harness.engine import RunStatus
from eng_harness.journal import JournalReader
from eng_harness.report._column_design import audit_verdict_sources
from eng_harness.report._edit_cycle import audit_value_sources

from ._revit_stand import build_stand as build_revit_stand
from .conftest import (
    FAILING,
    LAYOUT,
    LAYOUT_BIG,
    STEEL,
    ColumnStand,
    DesignScript,
    rect_proposal,
    run_columns,
    run_design,
)


def _audits_clean(stand_run_dir: Path, store: ResultStore) -> None:
    with closing(JournalReader(stand_run_dir)) as reader:
        assert audit_value_sources(reader, store, engineering_params()) == []
        assert audit_verdict_sources(reader, store) == []


def test_value_and_verdict_sources(column_stand: ColumnStand, tmp_path: Path) -> None:
    """AC21: no unsourced engineering argument; every reviewed verdict names its source and check."""
    outcome = run_columns(column_stand, include_concrete=False)
    assert outcome.status is RunStatus.COMPLETED, outcome
    _audits_clean(column_stand.run_dir, column_stand.store)

    revised = _column_stand(tmp_path / "revise")
    outcome = run_design(
        revised,
        DesignScript(
            frames=[STEEL, FAILING],
            layouts=[LAYOUT, LAYOUT_BIG],
            turns=["revise", "accept"],
            proposals=[[rect_proposal(FAILING, 650.0)]],
            member_choices=[["change_section"]],
        ),
    )
    assert outcome.status is RunStatus.COMPLETED, outcome
    _audits_clean(revised.run_dir, revised.store)

    revit = build_revit_stand(tmp_path / "revit")
    assert revit.play().status is RunStatus.COMPLETED
    with closing(JournalReader(revit.run_dir)) as reader:
        assert audit_verdict_sources(reader, revit.store) == []


def _column_stand(root: Path) -> ColumnStand:
    """A ColumnStand built exactly as this package's `column_stand` fixture builds it."""
    from workflow.edit_cycle.conftest import VALUES, build_stand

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
