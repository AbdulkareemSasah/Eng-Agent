"""The sap2000-mcp allowlist pinned against the generated tool reference (plan 0018 T1; spec 0018 AC3).

The generated tool reference is `docs/tools.md` at the pinned server commit (the read-only `sap2000-mcp`
checkout beside this repository, generated from its tool registry at server 0.1.0): the served set below
is copied from its toolset listing and section 4.3, and the pinned fingerprint is `tool_list_fingerprint`
over the served tools' input schemas from that listing (`sap2000-mcp --list-tools --include-unverified`
with the v1 toolsets `core,read,file,define,edit,loads,analysis,results,host_design,tables`). A live
`tools/list` (L0) that differs stops the run before any write (spec 0018 section 4.9); recompute the
fingerprint the same way when the set changes.

Plan 0018 T2 (spec 0018 AC23) adds the synthetic fake below: `tests/fakes/sap2000_mcp/` answers in the
documented `sap.*` reply shape, and `schemas.json` is the same documented input schemas the pinned
fingerprint was computed from, so the fake's tool list stays equal to the generated reference.
"""

import json
from pathlib import Path
from typing import Any

# The pinned sap2000-mcp repository commit (server 0.1.0; `sap2000-mcp --version`).
_PINNED_COMMIT = "09f4038b76bdbabe1b0ce1e1a00a7a94ad568b53"

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
FAKE = PACKAGE_ROOT / "tests" / "fakes" / "sap2000_mcp"
SCHEMAS = FAKE / "schemas.json"
# `tool_list_fingerprint` over the served tools' input schemas at the pinned commit.
_PINNED_FINGERPRINT = "d6ffe4bc717513fe15eb53edc5e0283af1c5cc0f9b023505c2732bf264bc2d3f"

# Exactly the served tools of spec 0018 section 4.3 (the reference's serve set at the pinned commit).
_SERVED = frozenset(
    {
        "sap_get_server_info",
        "sap_get_model_status",
        "sap_reconcile_operation",
        "sap_check_model",
        "sap_create_model",
        "sap_open_model",
        "sap_save_model",
        "sap_save_model_as",
        "sap_close_model",
        "sap_delete_analysis_results",
        "sap_list_joints",
        "sap_list_frames",
        "sap_list_areas",
        "sap_get_frame_details",
        "sap_get_area_details",
        "sap_get_joint_connectivity",
        "sap_get_assigned_loads",
        "sap_get_selection",
        "sap_list_materials",
        "sap_list_frame_sections",
        "sap_list_area_sections",
        "sap_list_load_patterns",
        "sap_list_load_cases",
        "sap_list_load_combinations",
        "sap_list_groups",
        "sap_list_constraints",
        "sap_list_coordinate_systems",
        "sap_list_section_cuts",
        "sap_define_materials",
        "sap_define_frame_sections",
        "sap_define_area_sections",
        "sap_define_load_patterns",
        "sap_define_load_cases",
        "sap_define_load_combinations",
        "sap_define_constraints",
        "sap_define_groups",
        "sap_define_coordinate_systems",
        "sap_define_mass_source",
        "sap_define_functions",
        "sap_delete_definitions",
        "sap_add_frames",
        "sap_add_areas",
        "sap_assign_frame_sections",
        "sap_assign_area_sections",
        "sap_assign_restraints",
        "sap_assign_joint_loads",
        "sap_assign_frame_loads",
        "sap_assign_area_loads",
        "sap_assign_frame_local_axes",
        "sap_assign_area_local_axes",
        "sap_set_run_cases",
        "sap_run_analysis",
        "sap_get_analysis_status",
        "sap_get_joint_reactions",
        "sap_get_frame_forces",
        "sap_get_base_reactions",
        "sap_run_design",
        "sap_get_design_results",
        "sap_list_design_combinations",
        "sap_list_tables",
        "sap_get_table_fields",
        "sap_read_table",
        "sap_export_joint",
    }
)


def test_fingerprint_from_tool_reference() -> None:
    """AC3: the allowlist serves exactly the reference's served tools and pins the fingerprint computed
    over their input schemas; the header names the pinned server commit."""
    from eng_harness.adapters.sap2000_mcp import sap2000_mcp_allowlist

    allowlist = sap2000_mcp_allowlist()
    assert allowlist.adapter == "sap2000-mcp"
    assert allowlist.sasaah_commit == _PINNED_COMMIT
    assert allowlist.also_tested_commits == ()
    assert set(allowlist.fingerprint) == {"SAP2000"}
    assert allowlist.fingerprint["SAP2000"] == allowlist.tool_fingerprint
    assert allowlist.tool_fingerprint == _PINNED_FINGERPRINT
    assert set(allowlist.tool_names) == _SERVED
    assert len(_SERVED) == 63
    expectation = allowlist.build_expectation()
    assert (expectation.sasaah_commit, expectation.tool_fingerprint, expectation.product) == (
        _PINNED_COMMIT,
        _PINNED_FINGERPRINT,
        "SAP2000",
    )
    assert expectation.tool_names == _SERVED
    assert all(name.startswith("sap_") for name in expectation.tool_names)


def _documented() -> dict[str, Any]:
    """The documented schemas at the pinned commit (plan 0018 T2; the reference `schemas.json`)."""
    assert SCHEMAS.is_file(), "the T2 fake ships its documented schemas at tests/fakes/sap2000_mcp/schemas.json"
    raw = json.loads(SCHEMAS.read_text(encoding="utf-8"))
    assert isinstance(raw, dict)
    return raw


def test_fake_schemas_match_reference() -> None:
    """AC23: the fake's tool list equals the documented schemas for every allowlisted tool.

    The documented copy carries the pinned commit, serves exactly the allowlisted
    tool names, and its tool-list fingerprint equals the pinned one.
    """
    from eng_harness.adapters.sap2000_mcp import sap2000_mcp_allowlist
    from eng_harness.servers._buildcheck import tool_list_fingerprint

    documented = _documented()
    allowlist = sap2000_mcp_allowlist()
    assert documented["sap2000_mcp_commit"] == allowlist.sasaah_commit
    schemas = {tool["name"]: tool["input_schema"] for tool in documented["tools"]}
    assert set(schemas) == set(allowlist.tool_names)
    assert tool_list_fingerprint(schemas) == allowlist.tool_fingerprint
