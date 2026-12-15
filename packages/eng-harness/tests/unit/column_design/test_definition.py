"""Column workflow declaration (spec 0013 AC1 and table A, amendment B-638 Q20, B-830)."""

import json
from pathlib import Path

from unit.edit_cycle.test_definition import SPEC_FIELDS

import eng_harness
from eng_harness.adapters.etabs_mcp import etabs_mcp_allowlist
from eng_harness.block import ModelFile, WorkflowDef, discover

COLUMN_FIELDS = (
    ("materials.concrete_fc_MPa", "quantity", "MPa"),
    ("materials.rebar_fy_MPa", "quantity", "MPa"),
    ("columns.effective_length_factor_ratio", "quantity", "1"),
    ("modeling.section_increment_mm", "quantity", "mm"),
    ("modeling.section_rounding", "text", None),  # FieldSpec refuses a one-value choice (basis/_fields.py)
    ("attempts.column_inputs", "count", None),
)


def test_workflow_definitions() -> None:
    registry = discover()
    definitions = {block.name: block for block in registry.blocks}
    assert "column_design" in definitions, "column_design is missing from shipped block discovery"
    flow = definitions["column_design"]
    assert isinstance(flow, WorkflowDef)
    assert flow.version == 2  # plan 0013 T12 added steps 11 to 14 and the design record; the block lock asks the bump
    assert dict(flow.min_server_builds) == {"etabs_mcp": etabs_mcp_allowlist().sasaah_commit}
    assert flow.always_ask == ("etabs_delete_analysis_results",)
    assert flow.copy_on_open is True
    assert flow.allowed_modes == ()
    assert len(flow.basis_fields) == len(SPEC_FIELDS) + len(COLUMN_FIELDS)
    assert {(f.path, f.kind, f.unit) for f in flow.basis_fields} == set(SPEC_FIELDS + COLUMN_FIELDS)
    assert set(flow.required_basis) == {f.path for f in flow.basis_fields}
    assert all(f.required and f.min is None and f.max is None for f in flow.basis_fields)
    choices = {f.path: f.choices for f in flow.basis_fields if f.kind == "choice"}
    assert choices == {"design.run": ("steel", "concrete", "steel_and_concrete")}
    assert flow.input_model.model_fields["model"].annotation is ModelFile
    assert (
        flow.input_model.model_validate_json('{"model": "/no/such/folder/model.EDB"}', strict=True).model.name
        == "model.EDB"
    )
    assert flow.input_model.model_fields["visible_host"].default is True
    assert {"accepted_revision", "cycles", "promoted", "summaries", "signed", "record"} <= set(
        flow.output_model.model_fields
    )
    lock_path = Path(eng_harness.__file__).with_name("blocks.lock.json")
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    assert [r for r in lock if r["name"] == "column_design"] == [
        {"name": "column_design", "version": 2, "code_sha256": flow.code_sha256}
    ]
