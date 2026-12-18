"""Unit tests of the revit-mcp allowlist data (plan 0019 T2; spec 0019 AC2, AC25, section 4.4)."""

import importlib.resources

import pytest

from eng_harness.adapters._allowlist import Allowlist, AllowlistError, load_allowlist

# The pinned revit-mcp repository commit (version 1.0.0rc1; `revit-mcp --version`).
_PINNED_COMMIT = "f07b31ec17d8c10f560000f48020027c79f8e858"
# `tool_list_fingerprint` over the 31 schemas at the pinned commit (see the contract test).
_PINNED_FINGERPRINT = "947c4a6dfcfd77e64b611c4814108a3c9ddefdee4334ed97bd56b7dfc9491992"

# Spec 0019 section 4.4: name -> (kind, timeout_class, effect, action, args_model, result_kind,
# units, confirm, readback). The spec's `check` kind maps to the loader's `read`; its `file`
# kind maps to `session` for open and `write` for the document writes (as in the sap2000-mcp
# allowlist); `confirm` is `approved` only on the one destructive tool, whose server-side
# `confirm: true` the harness approval passes; every quantity on the wire is suffixed, so
# `units` is `none` throughout.
_EXPECTED: dict[str, tuple[str, str, str, str, str, str | None, str, str, str | None]] = {
    "revit_get_server_info": (
        "session",
        "session",
        "read",
        "plain",
        "GetServerInfoInput",
        "harness.revit_status/1",
        "none",
        "never",
        None,
    ),
    "revit_get_model_status": (
        "read",
        "call",
        "read",
        "plain",
        "GetModelStatusInput",
        "harness.revit_status/1",
        "none",
        "never",
        None,
    ),
    "revit_reconcile_operation": (
        "session",
        "call",
        "read",
        "plain",
        "ReconcileOperationInput",
        None,
        "none",
        "never",
        None,
    ),
    "revit_check_model": (
        "read",
        "call",
        "read",
        "plain",
        "CheckModelInput",
        "issues.model_check/1",
        "none",
        "never",
        None,
    ),
    "revit_list_levels": (
        "read",
        "call",
        "read",
        "plain",
        "ListLevelsInput",
        "harness.revit_levels/1",
        "none",
        "never",
        None,
    ),
    "revit_list_grids": (
        "read",
        "call",
        "read",
        "plain",
        "ListGridsInput",
        "harness.revit_grids/1",
        "none",
        "never",
        None,
    ),
    "revit_list_elements": (
        "read",
        "call",
        "read",
        "plain",
        "ListElementsInput",
        "harness.revit_structure/1",
        "none",
        "never",
        None,
    ),
    "revit_get_elements": (
        "read",
        "call",
        "read",
        "plain",
        "GetElementsInput",
        "harness.revit_structure/1",
        "none",
        "never",
        None,
    ),
    "revit_get_element_parameters": (
        "read",
        "call",
        "read",
        "plain",
        "GetElementParametersInput",
        "harness.revit_structure/1",
        "none",
        "never",
        None,
    ),
    "revit_get_type_parameters": (
        "read",
        "call",
        "read",
        "plain",
        "GetTypeParametersInput",
        "harness.revit_structure/1",
        "none",
        "never",
        None,
    ),
    "revit_find_elements": (
        "read",
        "call",
        "read",
        "plain",
        "FindElementsInput",
        "harness.revit_structure/1",
        "none",
        "never",
        None,
    ),
    "revit_list_worksets": (
        "read",
        "call",
        "read",
        "plain",
        "ListWorksetsInput",
        None,
        "none",
        "never",
        None,
    ),
    "revit_get_model_warnings": (
        "read",
        "call",
        "read",
        "plain",
        "GetModelWarningsInput",
        "issues.model_check/1",
        "none",
        "never",
        None,
    ),
    "revit_list_structural_columns": (
        "read",
        "call",
        "read",
        "plain",
        "ListStructuralColumnsInput",
        "harness.revit_structure/1",
        "none",
        "never",
        None,
    ),
    "revit_list_structural_framing": (
        "read",
        "call",
        "read",
        "plain",
        "ListStructuralFramingInput",
        "harness.revit_structure/1",
        "none",
        "never",
        None,
    ),
    "revit_list_structural_section_types": (
        "read",
        "call",
        "read",
        "plain",
        "ListStructuralSectionTypesInput",
        None,
        "none",
        "never",
        None,
    ),
    "revit_list_family_types": (
        "read",
        "call",
        "read",
        "plain",
        "ListFamilyTypesInput",
        "harness.revit_structure/1",
        "none",
        "never",
        None,
    ),
    "revit_list_families": (
        "read",
        "call",
        "read",
        "plain",
        "ListFamiliesInput",
        "harness.revit_structure/1",
        "none",
        "never",
        None,
    ),
    "revit_create_family_type": (
        "write",
        "call",
        "write",
        "plain",
        "CreateFamilyTypeInput",
        "harness.revit_write_result/1",
        "none",
        "never",
        "revit_list_family_types",
    ),
    "revit_set_family_type_parameters": (
        "write",
        "call",
        "write",
        "plain",
        "SetFamilyTypeParametersInput",
        "harness.revit_write_result/1",
        "none",
        "never",
        "revit_get_type_parameters",
    ),
    "revit_get_project_units": (
        "read",
        "call",
        "read",
        "plain",
        "GetProjectUnitsInput",
        None,
        "none",
        "never",
        None,
    ),
    "revit_list_change_records": (
        "read",
        "call",
        "read",
        "plain",
        "ListChangeRecordsInput",
        None,
        "none",
        "never",
        None,
    ),
    "revit_get_change_impact": (
        "read",
        "call",
        "read",
        "plain",
        "GetChangeImpactInput",
        None,
        "none",
        "never",
        None,
    ),
    "revit_open_document": (
        "session",
        "call",
        "write",
        "open",
        "OpenDocumentInput",
        "harness.revit_status/1",
        "none",
        "never",
        "revit_get_model_status",
    ),
    "revit_save_document": (
        "write",
        "call",
        "write",
        "save",
        "SaveDocumentInput",
        "harness.revit_status/1",
        "none",
        "never",
        "revit_get_model_status",
    ),
    "revit_save_document_as": (
        "write",
        "call",
        "write",
        "save",
        "SaveDocumentAsInput",
        "harness.revit_status/1",
        "none",
        "never",
        "revit_get_model_status",
    ),
    "revit_save_document_checkpoint": (
        "write",
        "call",
        "write",
        "save",
        "SaveDocumentCheckpointInput",
        "harness.revit_status/1",
        "none",
        "never",
        "revit_get_model_status",
    ),
    "revit_apply_document_checkpoint": (
        "write",
        "call",
        "write",
        "plain",
        "ApplyDocumentCheckpointInput",
        "harness.revit_status/1",
        "none",
        "approved",
        "revit_get_model_status",
    ),
    "revit_list_document_checkpoints": (
        "read",
        "call",
        "read",
        "plain",
        "ListDocumentCheckpointsInput",
        None,
        "none",
        "never",
        None,
    ),
    "revit_set_element_parameters": (
        "write",
        "call",
        "write",
        "plain",
        "SetElementParametersInput",
        "harness.revit_write_result/1",
        "none",
        "never",
        "revit_get_element_parameters",
    ),
    "revit_set_element_type": (
        "write",
        "call",
        "write",
        "plain",
        "SetElementTypeInput",
        "harness.revit_write_result/1",
        "none",
        "never",
        "revit_get_elements",
    ),
}

# Real revit-mcp server names outside the closed list of spec 0019 section 4.4 (at the pinned
# commit): every `plans` tool, every `export_*` and `import_*` tool, and the named excluded
# document and edit tools. Each is absent from the packaged allowlist and refused at the port.
_EXCLUDED = (
    "revit_check_plan",
    "revit_delete_plan",
    "revit_get_plan",
    "revit_list_plans",
    "revit_run_plan",
    "revit_save_plan",
    "revit_export_dgn",
    "revit_export_dwf",
    "revit_export_dwg",
    "revit_export_fbx",
    "revit_export_gbxml",
    "revit_export_ifc",
    "revit_export_nwc",
    "revit_export_pdf",
    "revit_export_sheets",
    "revit_export_families",
    "revit_export_element_data",
    "revit_export_shared_parameters",
    "revit_export_schedules",
    "revit_export_view_image",
    "revit_list_export_settings",
    "revit_import_families",
    "revit_import_document_elements",
    "revit_import_cad",
    "revit_import_element_data",
    "revit_import_shared_parameters",
    "revit_delete_elements",
    "revit_move_elements",
    "revit_close_document",
    "revit_set_active_document",
    "revit_apply_central_sync",
)

# The generic escape-hatch names of the loader's deny rule (spec 0002 section 4.5.1).
_ESCAPE_HATCH_NAMES = (
    "csi_run_script",
    "csi_db_tables_apply",
    "csi_invoke",
    "csi_object_add",
    "csi_object_delete",
    "csi_object_set",
    "csi_object_get",
    "idea_run_script",
    "compile_and_run",
    "revit_send_code_to_revit",
    "revit_compile_and_run",
    "revit_dev_hot_run",
    "revit_dev_hot_unload",
    "revit_dev_hot_sessions",
    "revit_run_baked_tool",
    "revit_list_baked_tools",
    "revit_list_bake_suggestions",
    "revit_accept_bake_suggestion",
    "revit_dismiss_bake_suggestion",
    "revit_batch_execute",
    "revit_run_synapse_command",
    "revit_shutdown_bridge",
    "revit_authenticate",
    "revit_prepare_destructive",
    "revit_switch_target",
    "revit_get_change_records",
    "revit_record_change",
    "send_code_to_revit",
    "run_baked_tool",
    "batch_execute",
)


def _revit_mcp_allowlist() -> Allowlist:
    """The packaged revit-mcp allowlist, loaded as data (no loader function ships yet)."""
    text = (
        importlib.resources.files("eng_harness.adapters.revit")
        .joinpath("_allowlist_mcp.toml")
        .read_text(encoding="utf-8")
    )
    return load_allowlist(text, "revit/_allowlist_mcp.toml")


def test_entries_complete() -> None:
    """AC2: the packaged allowlist has exactly the 31 section 4.4 entries, complete, with the
    header pinning the server commit and the role fingerprint."""
    allowlist = _revit_mcp_allowlist()
    assert allowlist.adapter == "revit-mcp"
    assert allowlist.sasaah_commit == _PINNED_COMMIT
    assert allowlist.also_tested_commits == ()
    assert allowlist.fingerprint_source == "s12-inventory"
    assert set(allowlist.fingerprint) == {"Revit"}
    assert allowlist.fingerprint["Revit"] == allowlist.tool_fingerprint
    assert allowlist.tool_fingerprint == _PINNED_FINGERPRINT
    assert allowlist.product == "Revit"
    assert set(allowlist.tool_names) == set(_EXPECTED)
    assert {tool.name for tool in allowlist.tools} == set(_EXPECTED)
    assert len(_EXPECTED) == 31  # the closed list of section 4.4; a new tool is a reviewed data change
    assert len(allowlist.tools) == 31
    expectation = allowlist.build_expectation()
    assert (expectation.sasaah_commit, expectation.tool_fingerprint, expectation.product) == (
        _PINNED_COMMIT,
        _PINNED_FINGERPRINT,
        "Revit",
    )
    assert expectation.tool_names == frozenset(_EXPECTED)
    for tool in allowlist.tools:
        kind, timeout, effect, action, args_model, result_kind, units, confirm, readback = _EXPECTED[tool.name]
        assert (tool.kind, tool.timeout_class, tool.effect, tool.action) == (kind, timeout, effect, action)
        assert (tool.args_model, tool.result_kind, tool.units, tool.confirm, tool.readback) == (
            args_model,
            result_kind,
            units,
            confirm,
            readback,
        )
        assert tool.products == ("Revit",)
        assert tool.routes is None  # the server has no routes; one role serves everything
        assert tool.release == "released"
        if tool.effect == "write":
            assert tool.readback is not None
    # The one destructive tool is the only write whose harness approval passes server-side confirm.
    approved = {tool.name for tool in allowlist.tools if tool.confirm == "approved"}
    assert approved == {"revit_apply_document_checkpoint"}


def test_escape_hatches_refused() -> None:
    """AC2: escape hatches are refused at load in a revit-mcp-headed file, and the packaged
    allowlist contains none of the excluded server names (plans, export, import, named)."""
    allowlist = _revit_mcp_allowlist()
    names = {tool.name for tool in allowlist.tools}
    assert names
    assert names.isdisjoint(_ESCAPE_HATCH_NAMES)
    assert names.isdisjoint(_EXCLUDED)
    assert not [n for n in names if any(m in n for m in ("script", "invoke", "eval", "tables_apply"))]
    assert not [n for n in names if n.startswith(("revit_export_", "revit_import_")) or n.endswith("_plan")]
    for excluded in _EXCLUDED:
        assert excluded not in allowlist.tool_names
        with pytest.raises(KeyError, match=excluded):
            allowlist.descriptor(excluded)

    header = (
        'adapter = "revit-mcp"\n'
        f'sasaah_commit = "{_PINNED_COMMIT}"\n'
        "also_tested_commits = []\n"
        f'fingerprint = {{ Revit = "{"a" * 64}" }}\n'
        'fingerprint_source = "s12-inventory"\n'
    )
    base_tool = (
        '{ name = "revit_list_levels", kind = "read", timeout_class = "call", effect = "read", '
        'action = "plain", args_model = "ListLevelsInput", units = "none", confirm = "never", '
        'products = ["Revit"] }'
    )
    denied_fields = (
        'kind = "read", timeout_class = "call", effect = "read", action = "plain", '
        'args_model = "StatusInput", units = "none", confirm = "never", products = ["Revit"] }'
    )
    refused = (*_ESCAPE_HATCH_NAMES, "revit_run_script", "x_script_y", "x_invoke_y", "x_eval_y", "x_tables_apply")
    for denied in refused:
        text = f'{header}tool = [\n  {base_tool},\n  {{ name = "{denied}", {denied_fields},\n]\n'
        with pytest.raises(AllowlistError, match=denied):
            load_allowlist(text, "revit/_allowlist_mcp.toml")
