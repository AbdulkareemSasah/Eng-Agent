"""SAFE primary model refusal before server interaction (spec 0010 AC23, Q30)."""

import asyncio
from pathlib import Path

from workflow.footing.conftest import etabs_stand, run_flow

from eng_harness.block import WorkflowDef, discover
from eng_harness.engine import RunStatus


def test_safe_source_gap(tmp_path: Path) -> None:
    found = next((block for block in discover().blocks if block.name == "isolated_footing_design"), None)
    assert isinstance(found, WorkflowDef), "isolated_footing_design is not registered"
    stand, _model = etabs_stand(tmp_path)
    model = tmp_path / "synthetic.FDB"
    model.write_bytes(b"synthetic SAFE model")
    outcome = asyncio.run(run_flow(stand, found, model))
    assert outcome.status is RunStatus.NEEDS_ENGINEER
    assert outcome.escalation is not None
    assert outcome.escalation.reason == "unhandled_error"
    assert list(outcome.escalation.evidence) == ["FG-2"]
    assert stand.hosts[-1].ledger == []
