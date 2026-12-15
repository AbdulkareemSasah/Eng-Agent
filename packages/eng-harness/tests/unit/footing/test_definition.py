"""T9 workflow and block registration (spec 0010 AC1, Q30, Q32)."""

from eng_harness.adapters.etabs_mcp import etabs_mcp_allowlist
from eng_harness.adapters.safe_mcp import safe_mcp_allowlist
from eng_harness.block import LOCK_PATH, ModelFile, WorkflowDef, discover, load_lock
from eng_harness.workflows.isolated_footing import design_isolated_footing, footing_safe_cross_check

QUANTITIES = {
    "foundation.allowable_bearing_pressure_kPa": "kPa",
    "foundation.soil_unit_weight_kN_m3": "kN/m3",
    "materials.concrete_unit_weight_kN_m3": "kN/m3",
    "foundation.soil_depth_above_footing_mm": "mm",
    "foundation.surcharge_kPa": "kPa",
    "materials.concrete_fc_MPa": "MPa",
    "materials.rebar_fy_MPa": "MPa",
    "durability.cover_footing_mm": "mm",
    "limits.ratio_limit_ratio": "1",
    "foundation.min_plan_dimension_mm": "mm",
    "foundation.max_plan_dimension_mm": "mm",
    "foundation.plan_increment_mm": "mm",
    "foundation.min_depth_mm": "mm",
    "foundation.max_depth_mm": "mm",
    "foundation.depth_increment_mm": "mm",
    "foundation.min_clear_distance_mm": "mm",
    "reinforcement.bar_diameter_mm": "mm",
    "reinforcement.max_spacing_mm": "mm",
    "reinforcement.min_spacing_mm": "mm",
    "reinforcement.spacing_increment_mm": "mm",
    "compare.angle_deg": "deg",
    "compare.length_mm": "mm",
    "checks.equilibrium_relative_tolerance_ratio": "1",
}
CHOICES = {
    "design.code_pack": {"aci318_14", "sbc304_2018"},
    "seismic.design_category": set("abcdef"),
    "seismic.special_system": {"yes", "no"},
    "foundation.allowable_bearing_kind": {"gross", "net"},
    "materials.concrete_class": {"normalweight", "lightweight", "sand_lightweight"},
    "materials.rebar_coating": {"uncoated", "epoxy", "zinc_epoxy_dual"},
    "foundation.plan_shape": {"square", "equal_projection"},
    "foundation.reaction_point": {"top_of_footing", "base_of_footing"},
    "reinforcement.bottom_layer": {"x_bottom", "y_bottom"},
    "safe.cross_check": {"off", "loads_and_analysis"},
}
COUNTS = {"attempts.footing_rounds", "attempts.cases"}


def test_workflow_and_blocks() -> None:
    blocks = {block.name: block for block in discover().blocks}
    flow = blocks.get("isolated_footing_design")
    assert isinstance(flow, WorkflowDef), "isolated_footing_design is not registered as a workflow"
    assert flow.version == 3  # v3: the etabs-mcp re-pin (v2) and the SAFE stage wiring of plan 0010 T11 (block lock)
    assert design_isolated_footing.version == footing_safe_cross_check.version == 1
    assert blocks.get("design_isolated_footing") is design_isolated_footing
    assert blocks.get("footing_safe_cross_check") is footing_safe_cross_check  # Q32: T11 asserts this block
    assert dict(flow.min_server_builds) == {
        "etabs_mcp": etabs_mcp_allowlist().sasaah_commit,
        "safe_mcp": safe_mcp_allowlist().sasaah_commit,
    }
    assert flow.copy_on_open is True
    assert flow.always_ask == ()
    assert flow.input_model.model_fields["model"].annotation is ModelFile
    assert set(flow.output_model.model_fields) >= {
        "schedule",
        "verdict_sets",
        "rounds",
        "safe",
        "accepted",
        "signed",
        "closures",
    }

    fields = {field.path: field for field in flow.basis_fields}
    assert set(fields) == QUANTITIES.keys() | CHOICES.keys() | COUNTS
    assert set(flow.required_basis) == set(fields)
    assert all(field.required for field in fields.values())
    assert {path: field.unit for path, field in fields.items() if field.kind == "quantity"} == QUANTITIES
    assert {path: set(field.choices or ()) for path, field in fields.items() if field.kind == "choice"} == CHOICES
    assert {path for path, field in fields.items() if field.kind == "count"} == COUNTS

    lock = {entry["name"]: entry for entry in load_lock(LOCK_PATH)}
    for block in (flow, design_isolated_footing, footing_safe_cross_check):
        assert lock[block.name] == {"name": block.name, "version": block.version, "code_sha256": block.code_sha256}
