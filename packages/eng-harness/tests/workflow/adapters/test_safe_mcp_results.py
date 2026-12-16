"""SAFE soil-pressure, base and joint reaction readers over the fake (plan 0017 T8; spec 0017 AC20, AC21, 4.6).

The readers run the real engine path (the real `ServerManager` against the fake server
process): soil pressures join pages only when every page is `complete`, carry the
(`area`, `joint`, `case`, `step_type`) unique key with `ks`, `u3` and `spring` evidence,
and pin `field_map_status` to `"reference"` with a `host_unconfirmed/1` sign convention;
base and joint reactions map to the neutral kinds in canonical units with the centroid as
evidence; the raw analysis status keeps the per-case codes 1 to 4 undecided. The adapter
import is at the top so a missing module fails the test.
"""

import json
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource

from eng_harness.adapters.safe_mcp._analysis import SafeAnalysisRunner
from eng_harness.adapters.safe_mcp._results import (
    map_base_row,
    map_joint_row,
    map_soil_row,
    read_base_reactions,
    read_joint_reactions,
    read_soil_pressures,
)
from eng_harness.servers import CallEffect, ServerManager

from . import _safe_mcp_case as case

_START = 1_700_000_000_000

HostCall = Callable[[str, dict[str, Any], CallEffect], Awaitable[Mapping[str, Any]]]


async def _open(tmp_path: Path, run: str, ids: SeededIdSource, manager: ServerManager) -> HostCall:
    """Write a `.FDB` copy, open it on the fake, and return the role-call helper."""
    source = tmp_path / f"{run}.FDB"
    source.write_bytes(b"model-v1")
    await manager.call(
        "safe",
        "main",
        "safe_open_model",
        {"op_id": ids.new_ulid(), "path": str(source)},
        CallEffect.WRITE,
    )

    async def call(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
        result = await manager.call("safe", "main", tool, arguments, effect)
        return result.model_dump(by_alias=True, mode="json")

    return call


def _seeded(tmp_path: Path, name: str, seed: dict[str, Any]) -> Path:
    """A control file whose fake serves `seed` as its session and model (faults empty)."""
    path = tmp_path / name
    path.write_text(json.dumps({"faults": [], "seed": seed}))
    return path


def _soil_rows() -> list[dict[str, Any]]:
    """Three documented soil-pressure rows: two joints under a case, one under a combination."""

    def row(joint: str, load_case: str, ks: float, u3: float, step_type: str = "") -> dict[str, Any]:
        return {
            "area": "A1",
            "joint": joint,
            "spring": "SOIL",
            "load_case": load_case,
            "step_type": step_type,
            "step_num": 0.0,
            "ks_kN_m3": ks,
            "u3_mm": u3,
            "nonlinearity": "compression_only",
        }

    return [
        row("P1", "CASE1", 20000.0, -3.0),
        row("P2", "CASE1", 20000.0, -1.5),
        row("P1", "COMB1", 20000.0, -2.0),
    ]


def test_soil_pressure_rows(tmp_path: Path, control: Path) -> None:
    """AC20: soil pressures carry the evidence fields with the reference map and raw summary."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"soil-rows", clock)
    seeded = _seeded(tmp_path, "soil-control.json", {"model": {"soil_pressures": _soil_rows()}})

    async def body() -> None:
        config = case.make_safe_config(tmp_path, seeded)
        manager = ServerManager(config, tmp_path / "run")
        async with manager:
            call = await _open(tmp_path, "run", ids, manager)
            found = await read_soil_pressures(call, ids, cases=["CASE1"], combos=["COMB1"])
            assert len(found.rows) == 3
            first = found.rows[0]
            assert (first.area, first.joint, first.case.case, first.step_type) == ("A1", "P1", "CASE1", "")
            assert first.case.case_type == "load_case"
            assert first.case.step is None
            assert first.spring == "SOIL"
            assert first.ks_kn_m3 == pytest.approx(20000.0)
            assert first.u3_mm == pytest.approx(-3.0)
            assert first.pressure_kpa == pytest.approx(60.0)
            assert first.nonlinearity == "compression_only"
            assert first.element is None
            assert first.case_type is None
            assert found.rows[2].case.case_type == "load_combination"
            assert found.source_table == "computed_from_spring_ks_and_joint_u3"
            assert found.field_map_status == "reference"
            assert found.sign_convention == "host_unconfirmed/1"
            assert found.summary.count == 3
            assert found.summary.min_kpa == pytest.approx(30.0)
            assert found.summary.max_kpa == pytest.approx(60.0)

    anyio.run(body)


def test_soil_pressure_paging(tmp_path: Path, control: Path) -> None:
    """AC20: pages join only when every page is `complete`; an incomplete page raises."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"soil-pages", clock)
    rows = [
        {
            "area": "A1",
            "joint": f"Q{index}",
            "spring": "SOIL",
            "load_case": "CASE1",
            "step_type": "",
            "step_num": 0.0,
            "ks_kN_m3": 20000.0,
            "u3_mm": -1.0,
            "nonlinearity": "compression_only",
        }
        for index in range(5)
    ]
    seeded = _seeded(tmp_path, "pages-control.json", {"model": {"soil_pressures": rows}})

    async def body() -> None:
        config = case.make_safe_config(tmp_path, seeded)
        manager = ServerManager(config, tmp_path / "run")
        async with manager:
            call = await _open(tmp_path, "run", ids, manager)
            found = await read_soil_pressures(call, ids, cases=["CASE1"], combos=[], page_limit=2)
            assert [row.joint for row in found.rows] == [f"Q{index}" for index in range(5)]
            sent = [entry for entry in case.safe_calls(seeded) if entry["tool"] == "safe_get_soil_pressures"]
            assert len(sent) == 3

            # The second page arrives incomplete: nothing is stored, the count is reported.
            case.arm_fault(seeded, "partial_page", "safe_get_soil_pressures")
            with pytest.raises(ContractError) as partial:
                await read_soil_pressures(call, ids, cases=["CASE1"], combos=[], page_limit=2)
            assert partial.value.detail.code is ErrorCode.LIMIT_EXCEEDED
            assert partial.value.detail.received == 2

    anyio.run(body)


def test_soil_pressure_step_type_and_unique_key(tmp_path: Path, control: Path) -> None:
    """AC20: envelope and multi-step rows stay key-unique; a duplicate key is unexpected."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"soil-steps", clock)
    steps = [
        {**_soil_rows()[0], "step_type": step_type, "u3_mm": -1.0 * (index + 1)}
        for index, step_type in enumerate(("", "Max", "Min"))
    ]
    seeded = _seeded(tmp_path, "steps-control.json", {"model": {"soil_pressures": steps}})

    async def body() -> None:
        config = case.make_safe_config(tmp_path, seeded)
        manager = ServerManager(config, tmp_path / "run")
        async with manager:
            call = await _open(tmp_path, "run", ids, manager)
            found = await read_soil_pressures(call, ids, cases=["CASE1"], combos=[])
            assert [row.step_type for row in found.rows] == ["", "Max", "Min"]
            # Lane 12: step identity rides in the case ref; the unstepped row's step stays None
            # whatever numeric filler it reports, and the seeded step_num is 0.0 throughout.
            assert [row.case.step for row in found.rows] == [None, "Max/0", "Min/0"]

        # Two rows under one key: the server broke its uniqueness rule, never a joined row.
        duped = _seeded(
            tmp_path,
            "duped-control.json",
            {"model": {"soil_pressures": [_soil_rows()[0], _soil_rows()[0]]}},
        )
        duped_manager = ServerManager(case.make_safe_config(tmp_path, duped), tmp_path / "run-duped")
        async with duped_manager:
            duped_call = await _open(tmp_path, "run-duped", ids, duped_manager)
            with pytest.raises(ContractError) as doubled:
                await read_soil_pressures(duped_call, ids, cases=["CASE1"], combos=[])
            assert doubled.value.detail.code is ErrorCode.HOST_ERROR
            assert doubled.value.detail.host_code == "UNEXPECTED_REPLY"

    anyio.run(body)


def test_step_number_keeps_rows_distinct(tmp_path: Path, control: Path) -> None:
    """Lane 12 (review 5.4): two soil rows under one step_type but different step_num stay distinct
    (the old step_type-only key failed closed), and base/joint rows carry their step identity."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"soil-step-nums", clock)
    soil = [
        {**_soil_rows()[0], "step_type": "Max", "step_num": 1.0, "u3_mm": -1.0},
        {**_soil_rows()[0], "step_type": "Max", "step_num": 2.0, "u3_mm": -2.0},
    ]
    reactions = _reaction_seed()
    reactions["base_reactions"]["items"] = [
        {**reactions["base_reactions"]["items"][0], "step_type": "Max", "step_num": 1.0},
        {**reactions["base_reactions"]["items"][0], "step_type": "Max", "step_num": 2.0},
    ]
    reactions["joint_reactions"]["items"] = [
        {**reactions["joint_reactions"]["items"][0], "step_type": "Max", "step_num": 1.0},
        {**reactions["joint_reactions"]["items"][0], "step_type": "Max", "step_num": 2.0},
    ]
    seeded = _seeded(tmp_path, "step-nums-control.json", {"model": {**reactions, "soil_pressures": soil}})

    async def body() -> None:
        config = case.make_safe_config(tmp_path, seeded)
        manager = ServerManager(config, tmp_path / "run-step-nums")
        async with manager:
            call = await _open(tmp_path, "run-step-nums", ids, manager)
            found = await read_soil_pressures(call, ids, cases=["CASE1"], combos=[])
            assert [row.case.step for row in found.rows] == ["Max/1", "Max/2"]
            base = await read_base_reactions(call, ids, cases=["CASE1"], combos=[])
            assert [row.case.step for row in base.rows] == ["Max/1", "Max/2"]
            joint = await read_joint_reactions(call, ids, cases=["CASE1"], combos=[])
            assert [row.case.step for row in joint.rows] == ["Max/1", "Max/2"]

    anyio.run(body)


def _reaction_seed() -> dict[str, Any]:
    """Documented base and joint reaction rows with a group holding the first footing."""

    def base(load_case: str, fx: float, fz: float) -> dict[str, Any]:
        return {
            "load_case": load_case,
            "step_type": "",
            "step_num": 0.0,
            "fx_kN": fx,
            "fy_kN": 0.0,
            "fz_kN": fz,
            "mx_kNm": 0.0,
            "my_kNm": 0.0,
            "mz_kNm": 0.0,
        }

    def joint(name: str, load_case: str, fz: float) -> dict[str, Any]:
        return {
            "joint": name,
            "element": "",
            "load_case": load_case,
            "step_type": "",
            "step_num": 0.0,
            "f1_kN": 0.0,
            "f2_kN": 0.0,
            "f3_kN": fz,
            "m1_kNm": 0.0,
            "m2_kNm": 0.0,
            "m3_kNm": 0.0,
        }

    return {
        "base_reactions": {
            "centroid_x_mm": 3000.0,
            "centroid_y_mm": 3000.0,
            "centroid_z_mm": 0.0,
            "items": [base("CASE1", 1.0, 300.0), base("COMB1", 2.0, 450.0)],
        },
        "joint_reactions": {"items": [joint("P1", "CASE1", 150.0), joint("P2", "COMB1", 225.0)]},
        "groups": [{"name": "G1", "points": ["P1"], "areas": ["A1"], "frames": []}],
    }


def test_base_and_joint_reactions(tmp_path: Path, control: Path) -> None:
    """AC21: base and joint reactions map to the neutral kinds with the centroid as evidence."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"reactions", clock)
    seeded = _seeded(tmp_path, "reactions-control.json", {"model": _reaction_seed()})

    async def body() -> None:
        config = case.make_safe_config(tmp_path, seeded)
        manager = ServerManager(config, tmp_path / "run")
        async with manager:
            call = await _open(tmp_path, "run", ids, manager)
            base = await read_base_reactions(call, ids, cases=["CASE1"], combos=["COMB1"])
            assert len(base.rows) == 2
            assert (base.rows[0].fx_kn, base.rows[0].fz_kn) == (1.0, 300.0)
            assert base.rows[0].case.case == "CASE1"
            assert base.rows[0].case.case_type == "load_case"
            assert base.rows[1].case.case_type == "load_combination"
            assert base.centroid_x_mm == pytest.approx(3000.0)
            assert base.centroid_y_mm == pytest.approx(3000.0)
            assert base.moment_reference == "host_unconfirmed/1"

            joint = await read_joint_reactions(call, ids, cases=["CASE1"], combos=["COMB1"])
            assert joint.axes == "global"
            assert len(joint.rows) == 2
            assert (joint.rows[0].joint, joint.rows[0].FZ_kN) == ("P1", 150.0)
            assert joint.rows[0].case.case_type == "load_case"
            assert joint.rows[1].case.case_type == "load_combination"

            # The group filter keeps the footing's joint only.
            grouped = await read_joint_reactions(call, ids, cases=["CASE1"], combos=["COMB1"], group="G1")
            assert [row.joint for row in grouped.rows] == ["P1"]

            # No explicit case list: refused before any further call is sent.
            sent = len([entry for entry in case.safe_calls(seeded) if entry["tool"] == "safe_get_base_reactions"])
            with pytest.raises(ContractError) as unlisted:
                await read_base_reactions(call, ids, cases=[], combos=[])
            assert unlisted.value.detail.code is ErrorCode.INVALID_ARGUMENT
            assert unlisted.value.detail.field == "load_cases"
            resent = [entry for entry in case.safe_calls(seeded) if entry["tool"] == "safe_get_base_reactions"]
            assert len(resent) == sent

            # A name the model never defined: not found, naming the list.
            with pytest.raises(ContractError) as unknown:
                await read_joint_reactions(call, ids, cases=["NOPE"], combos=[])
            assert unknown.value.detail.code is ErrorCode.NOT_FOUND
            assert unknown.value.detail.field == "load_cases"

    anyio.run(body)


def test_analysis_status(tmp_path: Path, control: Path) -> None:
    """AC21: the raw analysis status keeps the per-case codes 1 to 4 and the messages verbatim."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"analysis-status", clock)
    seed = {
        "analysis_cases": [
            {"case": "CASE1", "status_code": 4, "status_label": "Finished"},
            {"case": "COMB1", "status_code": 3, "status_label": "Not Finished"},
        ],
        "analysis_messages": [
            {"severity": "info", "message": "analysis complete", "source": "SAFE"},
        ],
        "model": {},
    }
    seeded = _seeded(tmp_path, "status-control.json", seed)

    async def body() -> None:
        config = case.make_safe_config(tmp_path, seeded)
        manager = ServerManager(config, tmp_path / "run")
        async with manager:
            call = await _open(tmp_path, "run", ids, manager)
            runner = SafeAnalysisRunner(call=call, ids=ids)
            status = await runner.status()
            assert status.locked is False
            assert status.analysis_current is False
            assert status.all_finished is False
            assert [(item.case, item.status_code) for item in status.cases] == [
                ("CASE1", 4),
                ("COMB1", 3),
            ]
            assert [item.status_label for item in status.cases] == ["Finished", "Not Finished"]
            found = await runner.messages()
            assert len(found.messages) == 1
            assert (found.messages[0].severity, found.messages[0].message) == (
                "info",
                "analysis complete",
            )

        # A code outside 1 to 4 breaks the documented shape, never a decoded verdict.
        coded = _seeded(
            tmp_path,
            "coded-control.json",
            {"analysis_cases": [{"case": "CASE1", "status_code": 9, "status_label": "Bogus"}]},
        )
        coded_manager = ServerManager(case.make_safe_config(tmp_path, coded), tmp_path / "run-coded")
        async with coded_manager:
            coded_call = await _open(tmp_path, "run-coded", ids, coded_manager)
            with pytest.raises(ContractError) as bad_code:
                await SafeAnalysisRunner(call=coded_call, ids=ids).status()
            assert bad_code.value.detail.code is ErrorCode.HOST_ERROR
            assert bad_code.value.detail.host_code == "UNEXPECTED_REPLY"

        # A message without its source breaks the documented shape too.
        worded = _seeded(
            tmp_path,
            "worded-control.json",
            {"analysis_messages": [{"severity": "info", "message": "half a row"}]},
        )
        worded_manager = ServerManager(case.make_safe_config(tmp_path, worded), tmp_path / "run-worded")
        async with worded_manager:
            worded_call = await _open(tmp_path, "run-worded", ids, worded_manager)
            with pytest.raises(ContractError) as bad_message:
                await SafeAnalysisRunner(call=worded_call, ids=ids).messages()
            assert bad_message.value.detail.code is ErrorCode.HOST_ERROR
            assert bad_message.value.detail.host_code == "UNEXPECTED_REPLY"

    anyio.run(body)


def _unexpected(label: str, fn: Any) -> None:
    """A reply value outside the documented shape is `UNEXPECTED_REPLY` naming the tool."""
    with pytest.raises(ContractError) as refused:
        fn()
    assert refused.value.detail.code is ErrorCode.HOST_ERROR
    assert refused.value.detail.host_code == "UNEXPECTED_REPLY", label


def _soil_row() -> dict[str, Any]:
    """One documented soil-pressure row under a requested case."""
    return {
        "area": "A1",
        "joint": "P1",
        "spring": "SOIL",
        "load_case": "CASE1",
        "step_type": "",
        "step_num": 0.0,
        "ks_kN_m3": 20000.0,
        "u3_mm": -3.0,
        "nonlinearity": "compression_only",
        "pressure_kPa": 60.0,
    }


def test_result_mappers_reject_unexpected_shapes() -> None:
    """AC13: a result row outside the documented shape is unexpected, never a joined row."""
    assert map_soil_row(_soil_row(), cases=["CASE1"], combos=[]).pressure_kpa == 60.0
    bad: Any
    for bad in (
        [],
        {**_soil_row(), "load_case": "NOPE"},
        {**_soil_row(), "step_type": 3},
        {**_soil_row(), "area": ""},
        {**_soil_row(), "joint": None},
        {**_soil_row(), "spring": ""},
        {**_soil_row(), "pressure_kPa": "bad"},
        {**_soil_row(), "ks_kN_m3": None},
        {**_soil_row(), "u3_mm": "bad"},
        {**_soil_row(), "nonlinearity": ""},
    ):
        _unexpected(f"soil {bad!r}", lambda bad=bad: map_soil_row(bad, cases=["CASE1"], combos=[]))
    base = {
        "load_case": "COMB1",
        "fx_kN": 1.0,
        "fy_kN": 0.0,
        "fz_kN": 300.0,
        "mx_kNm": 0.0,
        "my_kNm": 0.0,
        "mz_kNm": 0.0,
    }
    assert map_base_row(dict(base), cases=["CASE1"], combos=["COMB1"]).fz_kn == 300.0
    bad_base: Any
    for bad_base in ([], {**base, "fz_kN": "bad"}, {**base, "load_case": ""}):
        _unexpected(
            f"base {bad_base!r}", lambda bad_base=bad_base: map_base_row(bad_base, cases=["CASE1"], combos=["COMB1"])
        )
    joint = {
        "joint": "P1",
        "load_case": "CASE1",
        "f1_kN": 0.0,
        "f2_kN": 0.0,
        "f3_kN": 150.0,
        "m1_kNm": 0.0,
        "m2_kNm": 0.0,
        "m3_kNm": 0.0,
    }
    assert map_joint_row(dict(joint), cases=["CASE1"], combos=[]).FZ_kN == 150.0
    bad_joint: Any
    for bad_joint in ([], {**joint, "joint": ""}, {**joint, "m3_kNm": None}):
        _unexpected(
            f"joint {bad_joint!r}", lambda bad_joint=bad_joint: map_joint_row(bad_joint, cases=["CASE1"], combos=[])
        )


def _stub_page(items: list[dict[str, Any]], *, truncated: bool) -> Mapping[str, Any]:
    """One raw manager-shaped page of soil pressures (no manager, no host)."""
    body = {
        "ok": True,
        "kind": "safe.soil_pressures/1",
        "summary": {"truncated": truncated},
        "data": {"items": items},
        "complete": True,
        "warnings": [],
    }
    return {"content": [{"type": "text", "text": json.dumps(body)}], "isError": False}


def test_results_paging_edge_cases() -> None:
    """AC20: a page truncated without rows and a row for an unrequested case are unexpected.

    The stub call below stands in for the manager (the fake never serves these shapes):
    it answers the same canned page to every call.
    """
    clock = FixedClock(_START)
    ids = SeededIdSource(b"soil-edges", clock)

    async def truncated() -> None:
        async def call(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
            del tool, arguments, effect
            return _stub_page([], truncated=True)

        with pytest.raises(ContractError) as empty:
            await read_soil_pressures(call, ids, cases=["CASE1"], combos=[])
        assert empty.value.detail.code is ErrorCode.HOST_ERROR
        assert empty.value.detail.host_code == "UNEXPECTED_REPLY"

    anyio.run(truncated)

    async def joined() -> None:
        async def call(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
            del tool, arguments, effect
            return _stub_page([], truncated=False)

        found = await read_soil_pressures(call, ids, cases=["CASE1"], combos=[])
        assert found.rows == []
        assert found.summary.count == 0
        assert found.summary.min_kpa is None
        assert found.summary.max_kpa is None

    anyio.run(joined)

    async def unrequested() -> None:
        async def call(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
            del tool, arguments, effect
            return _stub_page([_soil_row()], truncated=False)

        with pytest.raises(ContractError) as stray:
            await read_soil_pressures(call, ids, cases=["OTHER"], combos=[])
        assert stray.value.detail.code is ErrorCode.HOST_ERROR
        assert stray.value.detail.host_code == "UNEXPECTED_REPLY"

    anyio.run(unrequested)
