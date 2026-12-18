"""The footing SAFE stage calls only allowlisted safe-mcp tools (spec 0010 AC28; spec 0017 section 4.3)."""

import ast
from pathlib import Path

from eng_harness.adapters.safe_mcp import safe_mcp_allowlist
from eng_harness.adapters.safe_mcp._tools import LOCAL_TOOLS, tool_allowlist
from eng_harness.workflows import isolated_footing

_DENIED = ("script", "invoke", "eval", "tables_apply")
_EXPECTED = {
    "safe_read_model_state",
    "safe_assign_joint_loads",
    "safe_define_load_combinations",
    "safe_save_model",
    "safe_run_analysis",
    "safe_get_analysis_status",
    "safe_get_soil_pressures",
    "safe_get_base_reactions",
}


def _stage_tool_literals() -> set[str]:
    """Every tool-name literal the SAFE child block passes to `ctx.tool` or its batch helper."""
    folder = Path(isolated_footing.__file__).resolve().parent
    tree = ast.parse((folder / "_safe.py").read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        value: ast.expr | None = None
        if isinstance(node.func, ast.Attribute) and node.func.attr == "tool" and node.args:
            value = node.args[0]
        elif isinstance(node.func, ast.Name) and node.func.id == "_batches" and len(node.args) >= 3:
            value = node.args[2]
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            found.add(value.value)
    return found


def test_tools_allowlisted() -> None:
    """AC28: every tool the stage can call is allowlisted or the adapter-local read; none is an escape hatch."""
    called = _stage_tool_literals()
    assert called == _EXPECTED

    allowlisted = {tool.name for tool in safe_mcp_allowlist().tools}
    local = {tool.name for tool in LOCAL_TOOLS}
    served = {tool.name for tool in tool_allowlist().tools}
    assert local == {"safe_read_model_state"}
    assert called - local <= allowlisted  # every server tool is in the packaged safe-mcp allowlist
    assert called <= served  # and every called tool is served through ctx.tool by SafeToolPort

    for name in called:
        assert not any(token in name for token in _DENIED), name
    assert "safe_run_plan" not in called
    assert "safe_define_load_patterns" not in called  # the workflow never creates a load pattern (M4)
