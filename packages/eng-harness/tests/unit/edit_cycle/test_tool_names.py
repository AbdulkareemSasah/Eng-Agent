"""The edit cycle's adapter-keyed tool-name map (plan 0016 T11; spec 0016 Q9, AC25).

The map is product-neutral data keyed by server section adapter: the `csi_*` names on the
`sasaah-csi-mcp` column, the `etabs_*` reads, session, analysis and result tools on the
`etabs-mcp` column. Block code still imports no adapter (spec 0001 §4.1.2). The CSI column
keeps every name the cycle uses today, and every `ctx.tool` call site in `_cycle.py` resolves
through the map. The per-item edit tools of `_TOOLS` stay CSI-only: their argument shapes are
CSI-shaped, so bridging them is later work. Imports are inside the tests, so a missing module
or name fails the test and not the collection.
"""

import re
from pathlib import Path

import pytest

CSI_ADAPTER = "sasaah-csi-mcp"  # the section adapter the cycle ran on before plan 0016 T11
ETABS_ADAPTER = "etabs-mcp"  # the section adapter of an ETABS run (spec 0016 §4.2)

CSI_COLUMN = {  # every name the cycle calls today, unchanged
    "read_model_state": "csi_read_model_state",
    "save_model": "csi_save_model",
    "open_revision": "csi_open_revision",
    "run_analysis": "csi_run_analysis",
    "design_run": "csi_design_run",
    "read_analysis_messages": "csi_read_analysis_messages",
    "results_story_drifts": "csi_results_story_drifts",
    "design_results": "csi_design_results",
}
ETABS_COLUMN = {  # spec 0016 Q9: the composed reads (T10), session operations (§4.4), analysis and results (T6)
    "read_model_state": "etabs_read_model_state",
    "save_model": "etabs_save_model",
    "open_revision": "etabs_open_model",
    "run_analysis": "etabs_run_analysis",
    "design_run": "etabs_run_design",
    "read_analysis_messages": "etabs_read_analysis_messages",
    "results_story_drifts": "etabs_get_story_drifts",
    "design_results": "etabs_get_design_results",
}


def test_csi_names_unchanged() -> None:
    """AC25 (CSI path): the CSI column keeps every name the cycle uses today."""
    from eng_harness.workflows.model_edit_cycle._cycle import _TOOL_NAMES

    assert _TOOL_NAMES[CSI_ADAPTER] == CSI_COLUMN


def test_etabs_names() -> None:
    """AC25: the map resolves every name the cycle calls on both adapter columns."""
    from eng_harness.workflows.model_edit_cycle._cycle import _TOOL_NAMES, _tool_name

    assert _TOOL_NAMES[ETABS_ADAPTER] == ETABS_COLUMN
    assert set(_TOOL_NAMES) == {CSI_ADAPTER, ETABS_ADAPTER}
    assert set(_TOOL_NAMES[ETABS_ADAPTER]) == set(_TOOL_NAMES[CSI_ADAPTER])
    for step, csi_name in CSI_COLUMN.items():
        assert _tool_name(CSI_ADAPTER, step) == csi_name
    for step, etabs_name in ETABS_COLUMN.items():
        assert _tool_name(ETABS_ADAPTER, step) == etabs_name


def test_unknown_adapter_or_step_raises() -> None:
    """An adapter or step the map does not know is a wiring error, never a silent CSI fall-back."""
    from eng_harness.workflows.model_edit_cycle._cycle import _tool_name

    with pytest.raises(KeyError):
        _tool_name("no-such-adapter", "read_model_state")
    with pytest.raises(KeyError):
        _tool_name(CSI_ADAPTER, "no_such_step")


def test_every_tool_call_goes_through_the_map() -> None:
    """AC25: no `ctx.tool` call site in `_cycle.py` names a `csi_*` tool directly anymore.

    The per-item edit tools of `_TOOLS` are data (their names are resolved per item kind at the
    one `_write` call site), so only direct `ctx.tool("...")` literals are refused here.
    """
    from eng_harness.workflows.model_edit_cycle import _cycle
    from eng_harness.workflows.model_edit_cycle._cycle import _ETABS_MCP_ADAPTER

    source = Path(_cycle.__file__).read_text(encoding="utf-8")
    assert re.findall(r'ctx\.tool\(\s*"', source) == []
    assert _ETABS_MCP_ADAPTER == ETABS_ADAPTER
