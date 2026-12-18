"""ETABS results and host-design readers through the ToolPort (plan 0016 T6; spec 0016 AC16, §4.7).

Each results read becomes its tabled neutral kind with canonical units when the analysis is current;
without one the server's `PRECONDITION_FAILED` (`analysis_current`) is passed through. Host design results
stay raw output with `source: host`, never a verdict. Workflow tests drive the synthetic fake as a real
process (same rig as `test_etabs_analysis`); the mapper and model tests need no fake. On machines without
/proc the fake-driven tests fail; the lead runs them on Linux. The adapter imports are inside the tests so
a missing module fails the test.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest
from eng_contract.envelope import FailureEnvelope, SuccessEnvelope
from eng_contract.errors import ErrorCode, Precondition
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.kinds import NEUTRAL_KINDS
from eng_contract.store import ResultStore

from .test_etabs_analysis import CHECK, Rig, _run, _stub_config
from .test_etabs_state import _seed_kinds

REACTIONS = [
    {
        "joint": "J1",
        "element": "1",
        "load_case": "Dead",
        "step_type": "",
        "step": 0,
        "f1_kN": 1.5,
        "f2_kN": -2.0,
        "f3_kN": 120.25,
        "m1_kNm": 0.5,
        "m2_kNm": -0.25,
        "m3_kNm": 0.0,
    },
    {
        "joint": "J1",
        "element": "1",
        "load_case": "ULS",
        "step_type": "Max",
        "step": 1,
        "f1_kN": 2.5,
        "f2_kN": 1.0,
        "f3_kN": -40.0,
        "m1_kNm": 0.0,
        "m2_kNm": 0.75,
        "m3_kNm": -1.25,
    },
]  # J1 is restrained in `_seed_kinds`, so the fake's L-022 filter keeps both rows
FORCES = [
    {
        "frame": "F3",
        "station_mm": 1250.0,
        "element": "3",
        "element_station_mm": 1250.0,
        "load_case": "ULS",
        "step_type": "",
        "step": 0,
        "p_kN": -10.0,
        "v2_kN": 4.5,
        "v3_kN": 0.0,
        "t_kNm": 0.0,
        "m2_kNm": 0.0,
        "m3_kNm": -7.75,
    },
]
DRIFTS = [
    {
        "story": "S1",
        "load_case": "EQX",
        "step_type": "",
        "step": 0,
        "direction": "X",
        "drift_ratio": 0.0025,
        "label": "J2",
        "x_mm": 5000.0,
        "y_mm": 0.0,
        "z_mm": 3500.0,
    },
]
DESIGN_STEEL = [
    {
        "frame": "F1",
        "section": "C40x40",
        "combo": "ULS",
        "station_mm": 0.0,
        "ratio": 0.82,
        "verdict": "Pass",
    },  # the `verdict` key is stripped by the host: design stays raw, never a verdict
]
DESIGN_STEEL_ROWS = [
    {
        "frame": "F1",
        "section": "C40x40",
        "combo": "ULS",
        "station_mm": 0.0,
        "ratio": 0.82,
        "verdict": "Pass",
        "error_summary": "",
        "warning_summary": "",
    },
    {
        "frame": "F2",
        "section": "C40x40",
        "combo": "ULS",
        "station_mm": 0.0,
        "ratio": 1.25,
        "verdict": "Fail",
        "error_summary": "",
        "warning_summary": "",
    },
]  # synthetic rows: one ratio under the test limit 1.0 and one over it, verdict keys stripped by the fake;
# the summaries are the real etabs-mcp server's columns, empty on a clean row (lane 16: otherwise the
# within-limit row is NEEDS_ENGINEER, host status not read, never PASS)
DESIGN_CONCRETE_ROWS = [
    {
        "frame": "F1",
        "section": "C40x40",
        "combo": "ULS",
        "station_mm": 0.0,
        "top_area_mm2": 800.0,
        "bot_area_mm2": 800.0,
        "verdict": "Pass",
    },
]
DESIGN_STEEL_STORED = [
    {
        "frame": "F1",
        "section": "C40x40",
        "combo": "ULS",
        "station_mm": 0.0,
        "ratio": 0.82,
        "error_summary": "",
        "warning_summary": "",
        "source": "host",
    },
    {
        "frame": "F2",
        "section": "C40x40",
        "combo": "ULS",
        "station_mm": 0.0,
        "ratio": 1.25,
        "error_summary": "",
        "warning_summary": "",
        "source": "host",
    },
]  # the fake strips verdict keys and tags each row `source: host`; the reader stores the rows unchanged
DESIGN_CONCRETE_STORED = [
    {
        "frame": "F1",
        "section": "C40x40",
        "combo": "ULS",
        "station_mm": 0.0,
        "top_area_mm2": 800.0,
        "bot_area_mm2": 800.0,
        "source": "host",
    },
]


def _seed_results() -> dict[str, Any]:
    """A complete model with current results, modal rows and steel design rows in reply shape."""
    seed = _seed_kinds()
    return {
        **seed,
        "locked": True,
        "has_results": True,
        "analysis_current": True,
        "results": {
            "etabs_get_joint_reactions": [dict(row) for row in REACTIONS],
            "etabs_get_frame_forces": [dict(row) for row in FORCES],
            "etabs_get_story_drifts": [dict(row) for row in DRIFTS],
        },
        "design_results": {"steel": [dict(row) for row in DESIGN_STEEL], "concrete": []},
        "design_combos": {"steel": ["ULS"], "concrete": ["ULS"]},
    }


def _seed_design_kinds() -> dict[str, Any]:
    """`_seed_results` with synthetic steel and concrete design rows for AC28."""
    return {
        **_seed_results(),
        "design_results": {
            "steel": [dict(row) for row in DESIGN_STEEL_ROWS],
            "concrete": [dict(row) for row in DESIGN_CONCRETE_ROWS],
        },
    }


def test_result_kinds(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """AC16: the three results reads become their neutral kinds with canonical units and cases."""

    async def body(rig: Rig) -> None:
        from eng_harness.adapters.etabs_mcp._tools import RESULT_TOOLS

        assert "etabs_get_joint_reactions" in RESULT_TOOLS
        reactions = await rig.port.call(
            "etabs_get_joint_reactions",
            {"model": "m", "name": "J1", "cases": ["Dead"], "combos": ["ULS"]},
            op_id="op-r-1",
            model="m",
        )
        assert isinstance(reactions, SuccessEnvelope), reactions
        assert reactions.kind == "forces.joint_reactions/1"
        neutral: Any = reactions.data
        NEUTRAL_KINDS["forces.joint_reactions/1"].model_validate(neutral)
        rows = {row["case"]["case"]: row for row in neutral["rows"]}
        assert neutral["axes"] == "global"
        assert rows["Dead"]["case"] == {"case": "Dead", "case_type": "load_case", "step": None}
        assert (rows["Dead"]["FX_kN"], rows["Dead"]["FZ_kN"]) == (1.5, 120.25)
        assert rows["ULS"]["case"] == {"case": "ULS", "case_type": "load_combination", "step": "1"}
        assert (rows["ULS"]["MY_kNm"], rows["ULS"]["MZ_kNm"]) == (0.75, -1.25)
        sent = rig.recorder.sent[-1]
        assert sent[0] == "main"
        assert sent[1] == "etabs_get_joint_reactions"
        assert sent[2] == {"name": "J1", "cases": ["Dead"], "combos": ["ULS"], "offset": 0, "limit": 200}

        frames = await rig.port.call(
            "etabs_get_frame_forces",
            {"model": "m", "cases": [], "combos": ["ULS"]},
            op_id="op-r-2",
            model="m",
        )
        assert isinstance(frames, SuccessEnvelope), frames
        assert frames.kind == "forces.member_end/1"
        member: Any = frames.data
        NEUTRAL_KINDS["forces.member_end/1"].model_validate(member)
        assert member["sign_convention"] == "host_local/1"
        (row,) = member["rows"]
        assert row["member"] == "F3"
        assert row["station_mm"] == 1250.0
        assert row["end"] is None
        assert (row["P_kN"], row["V2_kN"], row["M3_kNm"]) == (-10.0, 4.5, -7.75)
        assert row["case"] == {"case": "ULS", "case_type": "load_combination", "step": None}

        drifts = await rig.port.call(
            "etabs_get_story_drifts",
            {"model": "m", "cases": ["EQX"], "combos": []},
            op_id="op-r-3",
            model="m",
        )
        assert isinstance(drifts, SuccessEnvelope), drifts
        assert drifts.kind == "forces.story_drifts/1"
        story: Any = drifts.data
        NEUTRAL_KINDS["forces.story_drifts/1"].model_validate(story)
        (drift,) = story["rows"]
        assert drift["story"] == "S1"
        assert drift["direction"] == "X"
        assert drift["drift_ratio"] == 0.0025
        assert drift["point"] == "J2"
        assert (drift["x_mm"], drift["y_mm"], drift["z_mm"]) == (5000.0, 0.0, 3500.0)
        assert drift["case"] == {"case": "EQX", "case_type": "load_case", "step": None}

    _run(tmp_path, control, store, run_dir, clock, ids, _seed_results(), body)


def test_stale_analysis_refused(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """AC16: without a current analysis the server's `analysis_current` refusal is passed through."""

    async def body(rig: Rig) -> None:
        from eng_harness.adapters.etabs_mcp._tools import RESULT_TOOLS

        assert "etabs_get_frame_forces" in RESULT_TOOLS
        reply = await rig.port.call(
            "etabs_get_frame_forces",
            {"model": "m", "cases": [], "combos": ["ULS"]},
            op_id="op-r-1",
            model="m",
        )
        assert isinstance(reply, FailureEnvelope), reply
        assert reply.error.code is ErrorCode.PRECONDITION_FAILED
        assert reply.error.precondition == Precondition.analysis_current

    _run(tmp_path, control, store, run_dir, clock, ids, _seed_kinds(), body)


def test_design_results_raw(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """AC16: host design results stay raw output with `source: host`, never a verdict (EG-1 stays a gap)."""

    async def body(rig: Rig) -> None:
        from eng_harness.adapters.etabs_mcp._tools import RESULT_TOOLS
        from eng_harness.errors import NotImplementedGap

        assert "etabs_get_design_results" in RESULT_TOOLS
        run = await rig.port.call("etabs_run_design", {"model": "m", "kind": "steel"}, op_id="op-d-1", model="m")
        assert isinstance(run, SuccessEnvelope), run
        assert rig.recorder.sent[-1][2] == {"kind": "steel", "wait": True, "op_id": "op-d-1"}
        rows = await rig.port.call(
            "etabs_get_design_results",
            {"model": "m", "kind": "steel"},
            op_id="op-d-2",
            model="m",
        )
        assert isinstance(rows, SuccessEnvelope), rows
        assert rows.kind == "harness.csi_design_results/1"
        stored: Any = rows.data
        (row,) = stored["rows"]
        assert row["source"] == "host"
        assert row["frame"] == "F1"
        assert row["ratio"] == 0.82
        assert "verdict" not in row
        assert not any(key.lower() in ("pass", "fail", "status_ok", "ok_ratio") for key in row)
        combos = await rig.port.call(
            "etabs_list_design_combinations",
            {"model": "m", "kind": "steel"},
            op_id="op-d-3",
            model="m",
        )
        assert isinstance(combos, SuccessEnvelope), combos
        assert _value(combos)["data"] == {"kind": "steel", "items": ["ULS"], "combos": ["ULS"]}
        with pytest.raises(NotImplementedGap) as caught:
            await rig.port.call(
                "etabs_list_design_combinations",
                {"model": "m", "kind": "concrete"},
                op_id="op-d-4",
                model="m",
            )
        assert caught.value.code.value == "NOT_IMPLEMENTED"
        assert caught.value.evidence == ("EG-1",)

    _run(tmp_path, control, store, run_dir, clock, ids, _seed_results(), body)


def test_design_results_stored_as_csi_rows(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """AC28: design rows store raw as `harness.csi_design_results/1` and feed `host_design_verdicts` per row."""
    from eng_harness.adapters.etabs_mcp._tools import RESULT_READERS

    assert "etabs_get_design_results" in RESULT_READERS

    async def body(rig: Rig) -> None:
        from eng_contract.envelope import Provenance

        from eng_harness._calc._approvals import ApprovalsFile
        from eng_harness._calc._port import CalcSettings, HarnessCalcPort
        from eng_harness.calcs import REGISTRY
        from eng_harness.calcs.edit_cycle.host_design_verdicts import BASIS_FIELDS
        from eng_harness.kinds.csi import CsiRows
        from eng_harness.ports import RunClass

        producer = Provenance(
            tool="test/etabs-results", tool_version="1", inputs={}, started_at=clock.now(), duration_ms=0
        )
        basis = store.put(
            "basis.design_basis/1",
            {
                "template": None,
                "fields": {
                    "limits.ratio_limit_ratio": {
                        "value": 1.0,
                        "unit": "1",
                        "source": "engineer:test@2026-01-01T00:00:00.000Z",
                        "confirmed": True,
                        "citation": None,
                    }
                },
            },
            producer,
        )
        approvals = ApprovalsFile.model_validate({"schema": 1, "approvals": [], "withdrawn": []})
        calc = HarnessCalcPort(
            REGISTRY,
            approvals,
            store,
            CalcSettings(max_items=100),
            RunClass.TRIAL,
            clock,
            ids,
            basis_fields={"harness.host_design_verdicts": BASIS_FIELDS},
        )

        def verdicts_of(ref: str, kind: str) -> list[dict[str, Any]]:
            verdicts = calc.run(
                "harness.host_design_verdicts",
                {"results": {"$ref": ref}, "kind": kind, "basis": {"$ref": basis.result_id}},
            )
            assert isinstance(verdicts, SuccessEnvelope), verdicts
            assert verdicts.kind == "harness.host_design_verdicts/1"
            stored: Any = store.payload(verdicts.result_id)["verdicts"]
            assert isinstance(stored, list)
            return stored

        steel = await rig.port.call(
            "etabs_get_design_results",
            {"model": "m", "kind": "steel"},
            op_id="op-dr-steel",
            model="m",
        )
        assert isinstance(steel, SuccessEnvelope), steel
        assert steel.kind == "harness.csi_design_results/1"
        assert store.get(steel.result_id).kind == "harness.csi_design_results/1"
        assert steel.data == {"rows": DESIGN_STEEL_STORED}
        CsiRows.model_validate(steel.data)
        for row in DESIGN_STEEL_STORED:
            assert not any(key.lower() in ("pass", "fail", "status_ok", "verdict", "ok_ratio") for key in row)
        steel_verdicts = verdicts_of(steel.result_id, "steel")
        assert [v["status"] for v in steel_verdicts] == ["PASS", "FAIL"]
        assert [(v["subject"]["id"], v["subject"]["case"], v["ratio"], v["ratio_limit"]) for v in steel_verdicts] == [
            ("F1", "ULS", 0.82, 1.0),
            ("F2", "ULS", 1.25, 1.0),
        ]
        assert [v["source"] for v in steel_verdicts] == ["host", "host"]

        concrete = await rig.port.call(
            "etabs_get_design_results",
            {"model": "m", "kind": "concrete"},
            op_id="op-dr-concrete",
            model="m",
        )
        assert isinstance(concrete, SuccessEnvelope), concrete
        assert concrete.kind == "harness.csi_design_results/1"
        assert concrete.data == {"rows": DESIGN_CONCRETE_STORED}
        CsiRows.model_validate(concrete.data)
        concrete_verdicts = verdicts_of(concrete.result_id, "concrete")
        assert [v["status"] for v in concrete_verdicts] == ["NEEDS_ENGINEER"]
        assert [v["ratio"] for v in concrete_verdicts] == [None]
        assert concrete_verdicts[0]["subject"]["id"] == "F1"
        assert concrete_verdicts[0]["ratio_limit"] == 1.0

    _run(tmp_path, control, store, run_dir, clock, ids, _seed_design_kinds(), body)


def test_read_timeout_has_no_effect(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """A read cut off before dispatch is `TIMEOUT_NO_EFFECT`: nothing was ever applied."""

    async def body(rig: Rig) -> None:
        import json

        from eng_harness.adapters.etabs_mcp._tools import RESULT_TOOLS

        assert "etabs_get_frame_forces" in RESULT_TOOLS
        data = json.loads(control.read_text())
        data["faults"].append({"fault": "timeout_before_apply", "tool": "etabs_get_frame_forces"})
        control.write_text(json.dumps(data))
        reply = await rig.port.call(
            "etabs_get_frame_forces",
            {"model": "m", "cases": [], "combos": ["ULS"]},
            op_id="op-r-1",
            model="m",
        )
        assert isinstance(reply, FailureEnvelope), reply
        assert reply.error.code is ErrorCode.TIMEOUT_NO_EFFECT

    _run(tmp_path, control, store, run_dir, clock, ids, _seed_results(), body)


def _value(reply: SuccessEnvelope) -> Any:
    """The stored `value` payload of a success envelope (untyped: the tests assert the shape)."""
    assert isinstance(reply.data, dict)
    return reply.data["value"]


def _body(tool: str, items: list[dict[str, Any]]) -> dict[str, Any]:
    """A success reply body for `tool` with `items` as its data rows."""
    return {
        "ok": True,
        "kind": f"etabs.{tool}/1",
        "summary": {"count": len(items)},
        "data": {"items": items},
        "complete": True,
        "warnings": [],
        "provenance": {},
    }


def test_result_mappers() -> None:
    """The three neutral mappers: rows map with cases from the request, gaps raise `UNEXPECTED_REPLY`."""
    from eng_contract.errors import ContractError

    from eng_harness.adapters._args import HostTarget
    from eng_harness.adapters._toolport import Binding
    from eng_harness.adapters.etabs_mcp import _tools as tools

    binding = Binding(target=HostTarget(product="ETABS", pid=4242))
    reactions = tools.RESULT_READERS["etabs_get_joint_reactions"]
    args = tools.GetJointReactionsArgs(model="m", cases=["Dead"], combos=["ULS"])
    payload, summary = reactions(_body("joint_reactions", REACTIONS), binding, args)
    assert summary == {}
    NEUTRAL_KINDS["forces.joint_reactions/1"].model_validate(payload)
    payload_rows: Any = payload["rows"]
    assert [row["case"]["case_type"] for row in payload_rows] == ["load_case", "load_combination"]
    both = tools.GetJointReactionsArgs(model="m", cases=["ULS"], combos=["ULS"])
    both_payload, _ = reactions(_body("joint_reactions", REACTIONS), binding, both)
    both_rows: Any = both_payload["rows"]
    assert [row["case"]["case_type"] for row in both_rows] == [
        "load_case",
        "load_combination",
    ]
    alone = tools.GetJointReactionsArgs(model="m")
    alone_payload, _ = reactions(_body("joint_reactions", REACTIONS), binding, alone)
    alone_rows: Any = alone_payload["rows"]
    assert [row["case"]["case_type"] for row in alone_rows] == ["load_case", "load_case"]
    missing_joint = {key: value for key, value in REACTIONS[0].items() if key != "joint"}
    missing_case = {key: value for key, value in REACTIONS[0].items() if key != "load_case"}
    for bad in (
        missing_joint,
        missing_case,
        {**REACTIONS[0], "joint": ""},
        {**REACTIONS[0], "f1_kN": True},
        {**REACTIONS[0], "f1_kN": "1.5"},
        {**REACTIONS[0], "f1_kN": float("inf")},
        {**REACTIONS[0], "step_type": "Max", "step": ["Max"]},
        {**REACTIONS[0], "step_type": "Max", "step": True},
    ):
        with pytest.raises(ContractError) as caught:
            reactions(_body("joint_reactions", [bad]), binding, args)
        assert caught.value.detail.code is ErrorCode.HOST_ERROR
        assert caught.value.detail.host_code == "UNEXPECTED_REPLY"
    no_type = {key: value for key, value in REACTIONS[0].items() if key != "step_type"}
    stepped = [
        {**REACTIONS[0], "step": None},
        {**REACTIONS[0], "step": ""},
        {**REACTIONS[0], "step": 0},
        no_type,
        {**REACTIONS[0], "step_type": "Max", "step": None},
        {**REACTIONS[0], "step_type": "Max", "step": ""},
        {**REACTIONS[0], "step_type": "Max", "step": 0},
    ]
    stepped_payload, _ = reactions(_body("joint_reactions", stepped), binding, args)
    stepped_rows: Any = stepped_payload["rows"]
    assert [row["case"]["step"] for row in stepped_rows] == [None, None, None, None, None, None, "0"]
    forces = tools.RESULT_READERS["etabs_get_frame_forces"]
    force_args = tools.GetFrameForcesArgs(model="m", combos=["ULS"])
    force_payload, _ = forces(_body("frame_forces", FORCES), binding, force_args)
    NEUTRAL_KINDS["forces.member_end/1"].model_validate(force_payload)
    assert force_payload["sign_convention"] == "host_local/1"
    with pytest.raises(ContractError) as caught:
        forces(_body("frame_forces", [{"frame": "F3"}]), binding, force_args)
    assert caught.value.detail.host_code == "UNEXPECTED_REPLY"

    drifts = tools.RESULT_READERS["etabs_get_story_drifts"]
    drift_args = tools.GetStoryDriftsArgs(model="m", cases=["EQX"])
    drift_payload, _ = drifts(_body("story_drifts", DRIFTS), binding, drift_args)
    NEUTRAL_KINDS["forces.story_drifts/1"].model_validate(drift_payload)
    with pytest.raises(ContractError) as caught:
        drifts(_body("story_drifts", [{**DRIFTS[0], "direction": "Z"}]), binding, drift_args)
    assert caught.value.detail.host_code == "UNEXPECTED_REPLY"
    with pytest.raises(ContractError) as caught:
        drifts(_body("story_drifts", [{**DRIFTS[0], "drift_ratio": -0.1}]), binding, drift_args)
    assert caught.value.detail.host_code == "UNEXPECTED_REPLY"

    design = tools.RESULT_READERS["etabs_get_design_results"]
    design_args = tools.GetDesignResultsArgs(model="m", kind="steel")
    design_payload, _ = design(_body("design_results", DESIGN_STEEL), binding, design_args)
    assert design_payload == {"rows": DESIGN_STEEL}
    bad_bodies: list[dict[str, Any]] = [
        {"ok": True, "kind": "etabs.design_results/1", "data": {}},
        _body("design_results", cast(Any, ["not-a-row"])),
    ]
    for bad_body in bad_bodies:
        with pytest.raises(ContractError) as caught:
            design(bad_body, binding, design_args)
        assert caught.value.detail.code is ErrorCode.HOST_ERROR
        assert caught.value.detail.host_code == "UNEXPECTED_REPLY"


def test_design_combinations_builder() -> None:
    """The combinations builder takes the request kind, refuses the wrong model, and gaps concrete."""
    from eng_harness.adapters._args import HostTarget
    from eng_harness.adapters._toolport import Binding
    from eng_harness.adapters.etabs_mcp import _tools as tools
    from eng_harness.adapters.etabs_mcp import etabs_mcp_allowlist
    from eng_harness.errors import NotImplementedGap

    binding = Binding(target=HostTarget(product="ETABS", pid=4242))
    descriptor = etabs_mcp_allowlist().descriptor("etabs_list_design_combinations")
    build = tools.READ_BUILDERS["etabs_list_design_combinations"]
    assert build(tools.ListDesignCombinationsArgs(model="m", kind="steel"), descriptor, binding) == {"kind": "steel"}
    with pytest.raises(NotImplementedGap) as gap:
        build(tools.ListDesignCombinationsArgs(model="m", kind="concrete"), descriptor, binding)
    assert gap.value.evidence == ("EG-1",)
    with pytest.raises(TypeError, match="builds from ListDesignCombinationsArgs"):
        build(tools.GetDesignResultsArgs(model="m", kind="steel"), descriptor, binding)


def test_read_models_and_paging() -> None:
    """Reads page from zero with the server maximum; filters and design kinds are validated."""
    from pydantic import ValidationError

    from eng_harness.adapters.etabs_mcp import _tools as tools
    from eng_harness.adapters.etabs_mcp._edits import LabelRef

    args = tools.GetJointReactionsArgs(model="m")
    assert (args.offset, args.limit, args.cases, args.combos) == (0, 200, [], [])
    assert tools.GetStoryDriftsArgs(model="m", offset=0, limit=5000).limit == 5000
    assert tools.GetFrameForcesArgs(model="m", name="F3", frame_label=LabelRef(label="B1", story="S1"))
    assert tools.GetAreaForcesArgs(model="m", mode="joint").mode == "joint"
    assert tools.GetDesignResultsArgs(model="m", kind="concrete").kind == "concrete"
    for kwargs in ({"offset": -1}, {"limit": 0}, {"limit": 5001}):
        with pytest.raises(ValidationError):
            tools.GetStoryDriftsArgs.model_validate({"model": "m", **kwargs})
    with pytest.raises(ValidationError):
        tools.GetStoryDriftsArgs.model_validate({"model": "m", "direction": "z"})
    with pytest.raises(ValidationError):
        tools.GetAreaForcesArgs.model_validate({"model": "m", "mode": "solid"})
    with pytest.raises(ValidationError):
        tools.GetDesignResultsArgs.model_validate({"model": "m", "kind": "timber"})
    with pytest.raises(ValidationError):
        tools.ListDesignCombinationsArgs.model_validate({"model": "m", "kind": "aluminum"})
    with pytest.raises(ValidationError):
        tools.ReadTableArgs.model_validate({"model": "m"})
    with pytest.raises(ValidationError):
        tools.GetTableFieldsArgs(model="m", table="")


def test_raw_reads_tables_and_errors(
    tmp_path: Path, store: ResultStore, run_dir: Path, clock: FixedClock, ids: SeededIdSource
) -> None:
    """Reads without a neutral kind store the reply raw; host failures map through the etabs table."""
    import json

    import anyio
    from mcp import types

    from eng_harness.adapters._ledger import WriteLedger
    from eng_harness.adapters.etabs_mcp._errors import EtabsErrorMapper
    from eng_harness.adapters.etabs_mcp._reconcile import EtabsReconciler
    from eng_harness.adapters.etabs_mcp._tools import RESULT_TOOLS, EtabsToolPort
    from eng_harness.servers import CallEffect

    from .test_etabs_edits import _Binder, _StubCaller

    assert "etabs_read_table" in RESULT_TOOLS

    def envelope(tool: str, summary: dict[str, Any], data: dict[str, Any]) -> types.CallToolResult:
        body = {
            "ok": True,
            "kind": f"etabs.{tool}/1",
            "summary": summary,
            "data": data,
            "complete": True,
            "warnings": [],
            "provenance": {},
        }
        return types.CallToolResult(content=[types.TextContent(type="text", text=json.dumps(body))])

    def failure(code: str, **error: Any) -> types.CallToolResult:
        return types.CallToolResult(
            content=[
                types.TextContent(
                    type="text",
                    text=json.dumps(
                        {"ok": False, "error": {"code": code, "message": f"{code} from the host", **error}}
                    ),
                )
            ],
            is_error=True,
        )

    async def scenario() -> None:
        async def call(
            server: str, role: str, tool: str, arguments: dict[str, Any], effect: CallEffect
        ) -> types.CallToolResult:
            assert "model" not in arguments
            assert "target" not in arguments
            assert effect is CallEffect.READ
            if tool == "etabs_get_base_reactions":
                assert arguments == {"cases": ["Dead"], "combos": [], "offset": 0, "limit": 200}
                return envelope(tool, {"count": 1}, {"items": [{"load_case": "Dead"}], "centroid": {}})
            if tool == "etabs_get_modal_results":
                return envelope(tool, {"period_count": 1}, {"periods": [], "participation": []})
            if tool == "etabs_list_tables":
                return envelope(tool, {"count": 1}, {"items": [{"key": "Load Pattern Definitions"}]})
            if tool == "etabs_get_table_fields":
                assert arguments == {"table": "Joint Assignments - Restraints"}
                return envelope(tool, {"table": arguments["table"]}, {"fields": []})
            if tool == "etabs_read_table":
                if arguments["table"] == "Missing":
                    return failure("NOT_FOUND")
                assert arguments == {
                    "table": "Load Pattern Definitions",
                    "fields": ["Name"],
                    "row_filter": {"Name": "Dead"},
                    "cases": [],
                    "combos": [],
                    "offset": 0,
                    "limit": 200,
                }
                return envelope(tool, {"table": arguments["table"]}, {"columns": ["Name"], "rows": [["Dead"]]})
            raise AssertionError(f"unexpected tool {tool}")

        port = EtabsToolPort(
            binder=_Binder(),
            config=_stub_config(),
            server="etabs_mcp",
            caller=_StubCaller(call),
            store=store,
            ledger=WriteLedger(run_dir),
            clock=clock,
            ids=ids,
            check=CHECK,
            errors=EtabsErrorMapper(ids),
            reconciler=EtabsReconciler(),
        )
        base = await port.call("etabs_get_base_reactions", {"model": "m", "cases": ["Dead"]}, op_id="op-t-1", model="m")
        assert isinstance(base, SuccessEnvelope), base
        assert base.kind == "harness.run_output/1"
        assert _value(base)["data"] == {"items": [{"load_case": "Dead"}], "centroid": {}}
        modal = await port.call("etabs_get_modal_results", {"model": "m"}, op_id="op-t-2", model="m")
        assert isinstance(modal, SuccessEnvelope), modal
        tables = await port.call("etabs_list_tables", {"model": "m"}, op_id="op-t-3", model="m")
        assert isinstance(tables, SuccessEnvelope), tables
        fields = await port.call(
            "etabs_get_table_fields",
            {"model": "m", "table": "Joint Assignments - Restraints"},
            op_id="op-t-4",
            model="m",
        )
        assert isinstance(fields, SuccessEnvelope), fields
        rows = await port.call(
            "etabs_read_table",
            {"model": "m", "table": "Load Pattern Definitions", "fields": ["Name"], "row_filter": {"Name": "Dead"}},
            op_id="op-t-5",
            model="m",
        )
        assert isinstance(rows, SuccessEnvelope), rows
        assert _value(rows)["data"]["rows"] == [["Dead"]]
        missing = await port.call("etabs_read_table", {"model": "m", "table": "Missing"}, op_id="op-t-6", model="m")
        assert isinstance(missing, FailureEnvelope), missing
        assert missing.error.code is ErrorCode.NOT_FOUND

    anyio.run(scenario)
