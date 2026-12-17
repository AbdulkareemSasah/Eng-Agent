"""Shipped workflows of eng-harness (spec 0007 4.2; plan 0007 T9b).

`SHIPPED` is the tuple `block.discover()` builds its registry from. Later plans append their blocks to the same tuple.
The submodule name `model_edit_cycle` stays the package (not the workflow callable) so
`from eng_harness.workflows import model_edit_cycle` keeps working.
"""

import eng_harness.workflows._read_model as _read
import eng_harness.workflows.column_design as _column
import eng_harness.workflows.isolated_footing as _footing
import eng_harness.workflows.model_edit_cycle as _edit

__all__ = ["SHIPPED"]

SHIPPED = (
    _footing.design_isolated_footing,
    _footing.footing_safe_cross_check,
    _footing.isolated_footing_design,
    _edit.model_edit_cycle,
    _edit.read_state,
    _edit.obtain_change_set,
    _edit.apply_change_set,
    _edit.edit_cycle_once,
    _edit.run_and_summarize,
    _edit.engineer_turn_only,
    _edit.promote_revision,
    _edit.sign_off_run,
    _column.column_design,
    _column.column_cycle_once,
    _column.column_revit_update,
    _read.read_model_state,
)
