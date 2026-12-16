"""The SAFE cross-check stage (spec 0010 AC26, AC27; plan 0010 T11).

The child block runs against a scripted SAFE fake host over the prepared synthetic model of
`tests/data/footing/safe-model.json` (every value synthetic and labelled so there, with its
derivation). Expected loads are the negatives of the pattern reactions (M3); equilibrium is
`| |R| - |A| | <= tol * |A|` per pattern (step 6) with tol = 0.01 from the stand basis.
"""

import asyncio
import json
from pathlib import Path
from typing import Any, cast

import pytest
from eng_contract.envelope import HostInfo, Provenance, make_failure
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.refs import Ref
from fakes.ports import FakeHost
from pydantic import JsonValue

from eng_harness.block import BlockDef, workflow
from eng_harness.engine import PermissionMode, RunOutcome, RunRequest, RunStatus
from eng_harness.errors import RunRefused
from eng_harness.ports import ApprovalAnswer, ApprovalRequest, HostInstance, InputAnswer, InputRequest, RunClass
from eng_harness.workflows.isolated_footing import FootingSafeInput, footing_safe_cross_check

from .conftest import (
    SAFE_TOOLS,
    WORKFLOW_BASIS,
    Empty,
    Observed,
    Stand,
    _warm_coverage_multiline_maps,
    build_stand,
    etabs_stand,
    script_tool,
    store_part,
    subject,
    subjects_payload,
)
from .test_block import args as step_args
from .test_workflow import accept_all, flow, output_of

DATA = Path(__file__).resolve().parents[2] / "data" / "footing" / "safe-model.json"
FIXTURE = json.loads(DATA.read_text(encoding="utf-8"))
MODEL = str(FIXTURE["model_name"])


def _run_output(stand: Stand, tool: str, revision: int) -> str:
    """A write answer whose envelope carries the working-copy revision the fake host bumps to."""
    producer = Provenance(
        tool="test/footing",
        tool_version="1",
        inputs={},
        started_at=stand.clock.now(),
        duration_ms=0,
        host=HostInfo(
            program="SAFE", version="22.0.0", model_id="mdl_01ARZ3NDEKTSV4RRFFQ69G5FAV", model_revision=revision
        ),
    )
    return stand.store.put("harness.run_output/1", {"value": {"tool": tool, "ok": True}}, producer).result_id


def safe_stand(root: Path, *, soil_limit: bool = False) -> Stand:
    """A stand with the prepared SAFE model scripted: points P1/P2, patterns DEAD/LIVE, no S1/U1."""
    reactions = {"axes": "global", "rows": FIXTURE["pattern_reactions"]}
    stand = build_stand(
        root,
        subjects=subjects_payload(subject()),
        reactions=reactions,
        basis=WORKFLOW_BASIS,
    )
    host = FakeHost(SAFE_TOOLS, stand.ids, stand.clock)
    stand.hosts.append(host)
    host.add_model(
        MODEL,
        HostInstance(instance_id="safe-1", pid=4242, process_started_at=stand.clock.now(), program="SAFE"),
    )
    stand.etabs_loads_ref = store_part(stand, "model.load_set/1", FIXTURE["etabs_load_set"])  # type: ignore[attr-defined]
    points = store_part(stand, "harness.model_points/1", FIXTURE["safe_points"])
    loads = store_part(stand, "model.load_set/1", FIXTURE["safe_load_set"])
    before = store_part(stand, "harness.joint_loads/1", {"axes": "global", "loads": []})
    after = store_part(stand, "harness.joint_loads/1", FIXTURE["written_loads"])
    status = store_part(
        stand,
        "harness.csi_model_status/1",
        {
            "units": "kN_m_C",
            "locked": False,
            "object_counts": {"points": 2},
            "program_version": "22.0.0",
            "file_name": MODEL,
        },
    )

    def summary(joint_loads: str) -> dict[str, Any]:
        return {"points": points, "loads": loads, "joint_loads": joint_loads}

    script_tool(stand, "safe_read_model_state", status, summary(before))
    script_tool(stand, "safe_read_model_state", status, summary(after))
    # The fake host bumps the working-copy revision once per write, in this order, from 0.
    for revision, tool in enumerate(
        ("safe_assign_joint_loads", "safe_define_load_combinations", "safe_save_model", "safe_run_analysis"), start=1
    ):
        script_tool(stand, tool, _run_output(stand, tool, revision), {})
    script_tool(
        stand,
        "safe_get_analysis_status",
        store_part(stand, "harness.safe_analysis_status/1", FIXTURE["analysis_status"]),
        {},
    )
    if soil_limit:
        # A read may be retried by the engine; queue failures well past any retry limit.
        for _ in range(6):
            host.script(
                "safe_get_soil_pressures",
                make_failure(ContractError(ErrorCode.LIMIT_EXCEEDED, "synthetic incomplete page")),
            )
    else:
        script_tool(
            stand,
            "safe_get_soil_pressures",
            store_part(stand, "harness.safe_soil_pressures/1", FIXTURE["soil_pressures"]),
            {},
        )
    script_tool(
        stand,
        "safe_get_base_reactions",
        store_part(stand, "harness.base_reactions/1", FIXTURE["base_reactions"]),
        {},
    )
    return stand


def safe_flow(stand: Stand) -> tuple[BlockDef[Any, Any], BlockDef[Any, Any]]:
    """A test workflow running the shipped SAFE child block over the stand's stored refs."""
    given = FootingSafeInput(
        model=MODEL,
        subjects=Ref.model_validate({"$ref": stand.subjects_ref}),
        reactions=Ref.model_validate({"$ref": stand.reactions_ref}),
        etabs_load_set=Ref.model_validate({"$ref": stand.etabs_loads_ref}),  # type: ignore[attr-defined]
        service_cases=Ref.model_validate({"$ref": stand.service_ref}),
        factored_cases=Ref.model_validate({"$ref": stand.factored_ref}),
    )
    import eng_harness.workflows.isolated_footing as package

    assert package.__file__ is not None
    _warm_coverage_multiline_maps(
        Path(package.__file__).resolve().parent, Path(package.__file__).resolve().parent / "_safe.py"
    )

    @workflow(
        name="footing_safe_test",
        version=1,
        description="Run the SAFE cross-check block against its scripted fake host.",
        required_basis=tuple(sorted(stand.basis)),
    )
    async def run(ctx: Any, inp: Empty) -> Observed:
        out = await ctx.block(footing_safe_cross_check, given)
        return Observed(value=cast(dict[str, Any], out.model_dump(mode="json", by_alias=True)))

    return footing_safe_cross_check, run


def play_safe(stand: Stand) -> RunOutcome:
    """Start the SAFE test workflow and approve the change set until it ends."""

    async def body() -> RunOutcome:
        engine = stand.engine(*safe_flow(stand))
        outcome = await engine.start(
            RunRequest(
                workflow="footing_safe_test",
                input={},
                basis_ref=stand.basis_ref,
                run_class=RunClass.TRIAL,
                mode=PermissionMode.WORK_ON_COPY,
                run_id=stand.run_id,
            )
        )
        for _ in range(16):
            if outcome.status is not RunStatus.PAUSED:
                return outcome
            request_id = outcome.pending[0]
            candidates = cast(
                "list[InputRequest | ApprovalRequest]", [*stand.approvals.presented, *stand.inputs.presented]
            )
            shown = next(r for r in candidates if r.request_id == request_id)
            assert isinstance(shown, ApprovalRequest), shown
            stand.approvals.script(shown.request_id, stand.approve(shown))
            outcome = await engine.resume(outcome.run_id)
        raise AssertionError(f"the run did not end: {outcome}")

    return asyncio.run(body())


def stage_output(stand: Stand, outcome: RunOutcome) -> dict[str, Any]:
    assert outcome.status is RunStatus.COMPLETED, outcome
    assert isinstance(outcome.output, Observed)
    return outcome.output.value


def equilibrium_rows(stand: Stand, value: dict[str, Any]) -> dict[str, dict[str, Any]]:
    ref = cast(dict[str, str], value["equilibrium"])["$ref"]
    payload = cast(dict[str, Any], stand.store.payload(ref))
    return {row["pattern"]: row for row in payload["patterns"]}


def test_stage_steps(tmp_path: Path) -> None:
    """AC26: one approval, batched loads and missing combinations, save, analysis, results, equilibrium."""
    stand = safe_stand(tmp_path)
    outcome = play_safe(stand)
    value = stage_output(stand, outcome)
    assert (value["status"], value["reason"], value["warnings"]) == ("OK", None, [])

    tool_steps = stand.steps("tool")
    assert [step.name for step in tool_steps] == [
        "safe_read_model_state",
        "safe_assign_joint_loads",
        "safe_define_load_combinations",
        "safe_save_model",
        "safe_run_analysis",
        "safe_get_analysis_status",
        "safe_get_soil_pressures",
        "safe_get_base_reactions",
        "safe_read_model_state",
    ]
    # Exactly one change-set approval (presented once per pause cycle), asked before the first write.
    seen = list(dict.fromkeys(request.request_id for request in stand.approvals.presented))
    assert len(seen) == 1
    assert stand.approvals.presented[0].kind == "change_set"
    approve_index = next(
        i
        for i, e in enumerate(stand.events())
        if e.payload.__class__.__name__ == "StepStarted" and getattr(e.payload, "kind", None) == "approve"
    )
    write_index = next(
        i
        for i, e in enumerate(stand.events())
        if e.payload.__class__.__name__ == "StepStarted"
        and getattr(e.payload, "name", None) == "safe_assign_joint_loads"
    )
    assert approve_index < write_index

    assign = next(step for step in tool_steps if step.name == "safe_assign_joint_loads")
    sent = step_args(stand, assign)["loads"]
    # M3: loads are the negatives of the reactions, in (joint, pattern) order; punch dims null.
    expected = [
        {
            "joint": "P1",
            "pattern": row["case"]["case"],
            "FX_kN": -row["FX_kN"],
            "FY_kN": -row["FY_kN"],
            "FZ_kN": -row["FZ_kN"],
            "MX_kNm": -row["MX_kNm"],
            "MY_kNm": -row["MY_kNm"],
            "MZ_kNm": -row["MZ_kNm"],
            "punch_x_mm": None,
            "punch_y_mm": None,
        }
        for row in FIXTURE["pattern_reactions"]
    ]
    assert sent == expected
    combos_step = next(step for step in tool_steps if step.name == "safe_define_load_combinations")
    combos = cast("list[dict[str, Any]]", step_args(stand, combos_step)["combos"])
    assert [combo["name"] for combo in combos] == ["S1", "U1"]

    rows = equilibrium_rows(stand, value)
    # Hand (tol 0.01): DEAD |605-600|=5 <= 6 PASS; LIVE |402-400|=2 <= 4 PASS.
    assert (rows["DEAD"]["applied_kN"], rows["DEAD"]["reaction_kN"], rows["DEAD"]["status"]) == (-600.0, 605.0, "PASS")
    assert (rows["LIVE"]["applied_kN"], rows["LIVE"]["reaction_kN"], rows["LIVE"]["status"]) == (-400.0, 402.0, "PASS")
    soil_ref = cast(dict[str, str], value["soil_pressures"])["$ref"]
    assert cast(dict[str, Any], stand.store.payload(soil_ref))["field_map_status"] == "reference"


def test_candidate_pressure_no_verdict(tmp_path: Path) -> None:
    """AC26: a raw soil pressure carries no verdict and never changes equilibrium (250 kPa synthetic)."""
    stand = safe_stand(tmp_path)
    value = stage_output(stand, play_safe(stand))
    soil_ref = cast(dict[str, str], value["soil_pressures"])["$ref"]
    soil = cast(dict[str, Any], stand.store.payload(soil_ref))
    assert soil["field_map_status"] == "reference"
    assert soil["rows"][0]["pressure_kPa"] == 250.0  # above the stand allowable 200 kPa, still no verdict
    assert "status" not in soil
    assert "verdict" not in soil
    assert "status" not in soil["rows"][0]
    rows = equilibrium_rows(stand, value)
    # Equilibrium is by magnitude only: 5 <= 6 and 2 <= 4, both PASS despite the pressure.
    assert {row["status"] for row in rows.values()} == {"PASS"}


def test_soil_pressure_limit_reported(tmp_path: Path) -> None:
    """AC26: LIMIT_EXCEEDED on the soil-pressure page is reported and the stage continues."""
    stand = safe_stand(tmp_path, soil_limit=True)
    value = stage_output(stand, play_safe(stand))
    assert value["status"] == "OK"
    assert value["soil_pressures"] is None
    assert "SOIL_PRESSURES_LIMIT_EXCEEDED" in value["warnings"]
    assert value["equilibrium"] is not None


def _play_workflow(stand: Stand, model: Path, safe_model: Path | None) -> RunOutcome:
    """Run the shipped workflow answering every pause with the T9 responder."""

    async def body() -> RunOutcome:
        engine = stand.engine(flow())
        payload: dict[str, JsonValue] = {"model": str(model)}
        if safe_model is not None:
            payload["safe_model"] = str(safe_model)
        outcome = await engine.start(
            RunRequest(
                workflow="isolated_footing_design",
                input=payload,
                basis_ref=stand.basis_ref,
                run_class=RunClass.TRIAL,
                mode=PermissionMode.WORK_ON_COPY,
                run_id=stand.run_id,
            )
        )
        for _ in range(16):
            if outcome.status is not RunStatus.PAUSED:
                return outcome
            request_id = outcome.pending[0]
            candidates = cast(
                "list[InputRequest | ApprovalRequest]", [*stand.approvals.presented, *stand.inputs.presented]
            )
            shown = next(r for r in candidates if r.request_id == request_id)
            answer = accept_all(stand, shown)
            if isinstance(shown, ApprovalRequest):
                stand.approvals.script(shown.request_id, cast("ApprovalAnswer", answer))
            else:
                stand.inputs.script(shown.request_id, cast("InputAnswer", answer))
            outcome = await engine.resume(outcome.run_id)
        raise AssertionError(f"the run did not end: {outcome}")

    return asyncio.run(body())


def test_stage_off_and_missing_fields(tmp_path: Path) -> None:
    """AC27: cross-check off (or no SAFE model) starts no SAFE server; a missing SAFE basis field stops the freeze."""
    # Off, with a SAFE model given: no SAFE tool is called and `safe` stays null.
    stand, model = etabs_stand(tmp_path / "off")
    safe_file = tmp_path / "off" / "footing.FDB"
    safe_file.write_bytes(b"synthetic SAFE model")
    outcome = _play_workflow(stand, model, safe_file)
    assert outcome.status is RunStatus.COMPLETED, outcome
    assert output_of(outcome).safe is None
    assert not [step for step in stand.steps("tool") if step.name.startswith("safe_")]

    # Loads-and-analysis on but no SAFE model: still no SAFE server.
    stand, model = etabs_stand(tmp_path / "nomodel", basis={"safe.cross_check": ("loads_and_analysis", None)})
    outcome = _play_workflow(stand, model, None)
    assert outcome.status is RunStatus.COMPLETED, outcome
    assert output_of(outcome).safe is None
    assert not [step for step in stand.steps("tool") if step.name.startswith("safe_")]

    # Without compare.length_mm the basis does not freeze (Q19: required whatever safe.cross_check says).
    stand, model = etabs_stand(tmp_path / "missing")
    fields = dict(cast(dict[str, Any], stand.store.payload(stand.basis_ref))["fields"])
    del fields["compare.length_mm"]
    stand.basis_ref = store_part(stand, "basis.design_basis/1", {"template": None, "fields": fields})
    with pytest.raises(RunRefused):
        _play_workflow(stand, model, None)
    # The freeze refused the run before any journal existed, so no step ever started.
    assert not (stand.workspace.root / "runs" / stand.run_id / "journal.sqlite").exists()


def test_stopped_stage_reason_in_output(tmp_path: Path) -> None:
    """Spec 0010 section 6: a stopped SAFE stage shows its reason in the workflow output; the design stands."""
    stand, model = etabs_stand(tmp_path, basis={"safe.cross_check": ("loads_and_analysis", None)})
    host = stand.hosts[-1]
    for tool in SAFE_TOOLS:
        host._tools[tool.name] = tool  # the fake host takes its tools at construction
    safe_file = tmp_path / "footing.FDB"
    safe_file.write_bytes(b"synthetic SAFE model")
    host.add_model(
        safe_file.name,
        HostInstance(instance_id="safe-1", pid=4243, process_started_at=stand.clock.now(), program="SAFE"),
    )
    # A read may be retried by the engine; queue failures well past any retry limit.
    for _ in range(6):
        host.script(
            "safe_read_model_state",
            make_failure(ContractError(ErrorCode.NOT_FOUND, "synthetic missing SAFE model")),
        )
    outcome = _play_workflow(stand, model, safe_file)
    assert outcome.status is RunStatus.COMPLETED, outcome
    out = output_of(outcome)
    assert out.safe is None
    assert out.safe_status == "NEEDS_ENGINEER"
    assert out.safe_reason == "NOT_FOUND"
    assert out.schedule is not None
