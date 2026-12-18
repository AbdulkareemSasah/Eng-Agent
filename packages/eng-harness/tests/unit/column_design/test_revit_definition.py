"""The `column_revit_update` definition (plan 0013 T13; spec 0013 AC1, column_revit_update half).

The expected basis paths, kinds and units are copied from table B of spec 0013 section 4.7, not from the code
under test. The pins are read from the adapters' allowlists, as the edit-cycle definition test does.
"""

from eng_harness.block import WorkflowDef

SPEC_FIELDS = (  # spec 0013 4.7 table B: path, kind, unit
    ("compare.length_mm", "quantity", "mm"),
    ("mapping.offset_x_mm", "quantity", "mm"),
    ("mapping.offset_y_mm", "quantity", "mm"),
    ("mapping.offset_z_mm", "quantity", "mm"),
    ("checks.readback_relative_tolerance_ratio", "quantity", "1"),
    ("attempts.approval_void", "count", None),
)


def test_revit_workflow_definition() -> None:
    """AC1: version 3 (the block lock bump after the Revit re-read fix), table B fields, both pins, copy on open."""
    from eng_harness.adapters.revit import revit_allowlist
    from eng_harness.block import discover, load_lock
    from eng_harness.workflows.column_design import ColumnRevitInput, ColumnRevitOutput, column_revit_update
    from eng_harness.workflows.isolated_footing import ETABS_BUILD

    assert isinstance(column_revit_update, WorkflowDef)
    assert (column_revit_update.name, column_revit_update.version) == (
        "column_revit_update",
        6,  # 5: fingerprints the design record's seven parts; 6: a new type re-found after a write (lane 22)
    )
    assert tuple((f.path, f.kind, f.unit) for f in column_revit_update.basis_fields) == SPEC_FIELDS
    assert column_revit_update.required_basis == tuple(path for path, _, _ in SPEC_FIELDS)
    assert all(f.required and f.min is None and f.max is None for f in column_revit_update.basis_fields)
    assert dict(column_revit_update.min_server_builds) == {
        "etabs_mcp": ETABS_BUILD,
        "revit": revit_allowlist().sasaah_commit,
    }
    assert column_revit_update.copy_on_open is True
    assert column_revit_update.allowed_modes == ("approve_each_write",)
    assert column_revit_update.input_model is ColumnRevitInput
    assert column_revit_update.output_model is ColumnRevitOutput

    from pathlib import Path

    import eng_harness.block as block_module

    lock = load_lock(Path(block_module.__file__).resolve().parent / "blocks.lock.json")
    assert ("column_revit_update", 6) in [(e["name"], e["version"]) for e in lock]
    assert "column_revit_update" in {b.name for b in discover().blocks}
