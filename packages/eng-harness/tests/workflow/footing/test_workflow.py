"""Early stops and the ETABS read-only boundary (spec 0010 AC21, AC22, Q31)."""

import asyncio
import hashlib
import json
from pathlib import Path

import pytest
from pydantic import JsonValue

from eng_harness.adapters.csi import csi_allowlist
from eng_harness.block import WorkflowDef, discover
from eng_harness.engine import PermissionMode, RunOutcome, RunRequest, RunStatus
from eng_harness.ports import RunClass
from workflow.edit_cycle.conftest import Stand, build_stand

from .conftest import BASIS_VALUES


def _start(
    tmp_path: Path, *, analysed: bool, category: str = "a", special: str = "no"
) -> tuple[Stand, RunOutcome, str]:
    flow = next((block for block in discover().blocks if block.name == "isolated_footing_design"), None)
    assert isinstance(flow, WorkflowDef), "isolated_footing_design is not registered"
    # Reuse T8's synthetic footing basis and the subject golden's angle tolerance. SAFE is off.
    values: dict[str, tuple[JsonValue, str | None]] = {
        **BASIS_VALUES,
        "design.code_pack": ("aci318_14", None),
        "seismic.design_category": (category, None),
        "seismic.special_system": (special, None),
        "compare.angle_deg": (1.0, "deg"),
        "attempts.cases": (2, None),
        "safe.cross_check": ("off", None),
        "compare.length_mm": BASIS_VALUES["foundation.min_clear_distance_mm"],
        "checks.equilibrium_relative_tolerance_ratio": BASIS_VALUES["limits.ratio_limit_ratio"],
    }
    stand = build_stand(tmp_path, values=values)
    data = json.loads(stand.control.read_text(encoding="utf-8"))
    data.setdefault("host", {})["analyzed"] = analysed
    stand.control.write_text(json.dumps(data), encoding="utf-8")
    original_hash = hashlib.sha256(stand.original.read_bytes()).hexdigest()

    async def run() -> RunOutcome:
        async with stand.ports() as ports:
            engine = stand.engine(ports, flow)
            return await engine.start(
                RunRequest(
                    workflow=flow.name,
                    input={"model": str(stand.original)},
                    basis_ref=stand.basis_ref,
                    run_class=RunClass.TRIAL,
                    mode=PermissionMode.WORK_ON_COPY,
                    run_id=stand.run_id,
                )
            )

    try:
        return stand, asyncio.run(run()), original_hash
    finally:
        for labels in stand.labels:
            labels.close()


def _assert_stop(stand: Stand, outcome: RunOutcome, detail: str) -> None:
    assert outcome.status is RunStatus.NEEDS_ENGINEER, outcome
    assert outcome.escalation is not None
    assert outcome.escalation.reason == "block_escalation"
    assert detail in outcome.escalation.detail
    assert [step.name for step in stand.steps("calc")] == []
    assert stand.inputs.presented == []
    assert stand.approvals.presented == []
    assert len(stand.calls("csi_analysis_status")) == 1
    assert stand.calls("csi_results_joint_reactions") == []


def test_etabs_read_only(tmp_path: Path) -> None:
    stand, outcome, original_hash = _start(tmp_path, analysed=True, category="d")
    _assert_stop(stand, outcome, "seismic_out_of_scope")
    effects = {tool.name: tool.effect for tool in csi_allowlist().tools if "ETABS" in tool.products}
    session_tools = {"csi_launch", "csi_open_model"}
    model_calls = [call["tool"] for call in stand.calls() if call["tool"] not in session_tools]
    assert "csi_analysis_status" in model_calls
    assert [(name, effects.get(name)) for name in model_calls if effects.get(name) != "read"] == []
    assert hashlib.sha256(stand.original.read_bytes()).hexdigest() == original_hash


def test_not_analysed_stops(tmp_path: Path) -> None:
    # A refused seismic category also applies, so the reported reason proves the analysis guard ran first.
    stand, outcome, _ = _start(tmp_path, analysed=False, category="d")
    _assert_stop(stand, outcome, "not_analysed")


@pytest.mark.parametrize(("category", "special"), [("d", "no"), ("e", "no"), ("f", "no"), ("a", "yes")])
def test_seismic_refusal(tmp_path: Path, category: str, special: str) -> None:
    stand, outcome, _ = _start(tmp_path, analysed=True, category=category, special=special)
    _assert_stop(stand, outcome, "seismic_out_of_scope")
