"""The safe-mcp allowlist: core and file entries plus the T14 served tools.

Plan 0017 T1, T14; spec 0017 AC3, AC27, section 4.3.
"""

from eng_harness.adapters.safe_mcp import safe_mcp_allowlist

_SAFE_EXPECTED: dict[str, tuple[str, str, str, str, str, str | None, str | None, str]] = {
    # name: (kind, timeout_class, effect, action, confirm, result_kind, readback, args_model);
    # spec 0017 section 4.3 (T1 serves the core and file toolsets only).
    "safe_get_server_info": ("session", "session", "read", "plain", "never", None, None, "ServerInfoArgs"),
    "safe_get_model_status": ("read", "call", "read", "plain", "never", None, None, "GetModelStatusArgs"),
    "safe_check_model": ("read", "call", "read", "plain", "never", None, None, "CheckModelArgs"),
    "safe_reconcile_operation": ("session", "call", "read", "plain", "never", None, None, "ReconcileOperationArgs"),
    "safe_create_model": ("session", "call", "write", "open", "approved", None, "model_file", "CreateModelArgs"),
    "safe_open_model": ("session", "call", "read", "open", "never", None, None, "OpenModelArgs"),
    "safe_save_model": ("session", "call", "write", "save", "approved", None, "model_file", "SaveModelArgs"),
    "safe_save_model_as": (
        "session",
        "call",
        "write",
        "save",
        "approved",
        None,
        "model_file",
        "SaveModelAsArgs",
    ),
    "safe_close_model": ("session", "call", "read", "plain", "never", None, None, "CloseModelArgs"),
    "safe_export_model": ("read", "call", "read", "plain", "never", None, None, "ExportModelArgs"),
    # Plan 0017 T14 (B-745): the tools `SafeToolPort` serves through `ctx.tool` beside the T13 local read.
    "safe_assign_joint_loads": (
        "write",
        "call",
        "write",
        "plain",
        "never",
        None,
        "assigned_loads",
        "AssignJointLoadsArgs",
    ),
    "safe_define_load_combinations": (
        "write",
        "call",
        "write",
        "plain",
        "never",
        None,
        "load_combinations",
        "DefineLoadCombinationsArgs",
    ),
    "safe_run_analysis": (
        "analysis",
        "long",
        "write",
        "analysis",
        "never",
        None,
        "analysis_status",
        "RunAnalysisArgs",
    ),
    "safe_get_analysis_status": (
        "read",
        "call",
        "read",
        "plain",
        "never",
        "harness.safe_analysis_status/1",
        None,
        "GetAnalysisStatusArgs",
    ),
    "safe_get_soil_pressures": (
        "read",
        "call",
        "read",
        "plain",
        "never",
        "harness.safe_soil_pressures/1",
        None,
        "GetSoilPressuresArgs",
    ),
    "safe_get_base_reactions": (
        "read",
        "call",
        "read",
        "plain",
        "never",
        "harness.base_reactions/1",
        None,
        "GetBaseReactionsArgs",
    ),
}


def test_core_and_file_entries() -> None:
    """AC3, AC27: every entry names its kind, timeout class, effect, read-back helper (for writes), confirm
    and product; the file serves exactly the core and file tools and the T14 served tools."""
    allowlist = safe_mcp_allowlist()
    assert allowlist.adapter == "safe-mcp"
    assert set(allowlist.fingerprint) == {"SAFE"}
    assert sorted(tool.name for tool in allowlist.tools) == sorted(_SAFE_EXPECTED)
    for tool in allowlist.tools:
        kind, timeout_class, effect, action, confirm, result_kind, readback, args_model = _SAFE_EXPECTED[tool.name]
        assert (
            tool.kind,
            tool.timeout_class,
            tool.effect,
            tool.action,
            tool.confirm,
            tool.result_kind,
            tool.readback,
            tool.args_model,
        ) == (kind, timeout_class, effect, action, confirm, result_kind, readback, args_model)
        assert tool.units == "none"
        assert tool.products == ("SAFE",)
        if tool.effect == "write":
            assert tool.readback is not None
