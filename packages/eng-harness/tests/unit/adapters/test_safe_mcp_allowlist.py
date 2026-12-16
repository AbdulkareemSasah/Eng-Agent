"""The safe-mcp allowlist: core and file entries plus the T14 served tools.

Plan 0017 T1, T14; spec 0017 AC3, AC27, section 4.3.
"""

import json
from pathlib import Path

from eng_harness.adapters.safe_mcp import safe_mcp_allowlist
from eng_harness.servers._buildcheck import tool_list_fingerprint

_SAFE_EXPECTED: dict[str, tuple[str, str, str, str, str, str | None, str | None, str]] = {
    # name: (kind, timeout_class, effect, action, confirm, result_kind, readback, args_model);
    # spec 0017 section 4.3 (T1 serves the core and file toolsets only).
    "safe_get_server_info": ("session", "session", "read", "plain", "never", None, None, "ServerInfoArgs"),
    "safe_get_model_status": ("read", "call", "read", "plain", "never", None, None, "GetModelStatusArgs"),
    "safe_check_model": ("read", "call", "read", "plain", "never", None, None, "CheckModelArgs"),
    "safe_reconcile_operation": ("session", "call", "read", "plain", "never", None, None, "ReconcileOperationArgs"),
    "safe_create_model": ("session", "call", "write", "open", "never", None, "model_file", "CreateModelArgs"),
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
    "safe_close_model": ("session", "call", "write", "plain", "never", None, "model_file", "CloseModelArgs"),
    "safe_export_model": (
        "session",
        "call",
        "write",
        "plain",
        "approved",
        None,
        "model_file",
        "ExportModelArgs",
    ),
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
        # Lane 12: create and export take the server's `units` selector token; the rest take none.
        assert tool.units == ("token" if tool.name in {"safe_create_model", "safe_export_model"} else "none")
        assert tool.products == ("SAFE",)
        if tool.effect == "write":
            assert tool.readback is not None


def test_fingerprint_matches_the_fake_schemas_at_the_pin() -> None:
    """Lane 12: descriptor fixes (create/close/export) do not move the fingerprint: it is still
    `tool_list_fingerprint` over the 16 real input schemas at the pinned commit, which the fake's
    `schemas.json` copies. Recompute it here so a served-set change cannot silently drift."""
    allowlist = safe_mcp_allowlist()
    fake = Path(__file__).resolve().parents[2] / "fakes" / "safe_mcp" / "schemas.json"
    copied = json.loads(fake.read_text(encoding="utf-8"))
    assert copied["safe_mcp_commit"] == allowlist.sasaah_commit
    schemas = {tool["name"]: tool["input_schema"] for tool in copied["tools"]}
    assert set(schemas) == {tool.name for tool in allowlist.tools}
    assert tool_list_fingerprint(schemas) == allowlist.fingerprint["SAFE"]
