"""SAFE primary model refusal before server interaction (spec 0010 AC23, Q30)."""

import asyncio
from pathlib import Path

import pytest
from workflows.rig import make_rig, request

from eng_harness.block import WorkflowDef, discover
from eng_harness.errors import NotImplementedGap


def test_safe_source_gap(tmp_path: Path) -> None:
    flow = next((block for block in discover().blocks if block.name == "isolated_footing_design"), None)
    assert isinstance(flow, WorkflowDef), "isolated_footing_design is not registered"
    model = tmp_path / "synthetic.FDB"
    model.write_bytes(b"synthetic SAFE model")
    rig = make_rig(tmp_path)
    with pytest.raises(NotImplementedGap) as refused:
        asyncio.run(rig.engine(flow).start(request(flow.name, {"model": str(model)})))
    assert "FG-2" in refused.value.evidence or "FG-2" in refused.value.message
    assert [entry for entry in rig.log if entry.startswith(("host.", "tool."))] == []
