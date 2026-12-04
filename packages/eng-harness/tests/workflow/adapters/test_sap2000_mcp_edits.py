"""SAP2000 batched edits with op_id, dry_run and typed read-back (plan 0018 T5; spec 0018 AC12, AC13, AC16, §4.6).

Workflow tests drive the synthetic sap2000-mcp fake as a real process through the real `SapToolPort`
(no `target` is ever sent: the fake rejects unknown arguments). The builder-mapping tests need no
fake. On machines without /proc the fake-driven tests fail; the lead runs them on Linux.
The adapter imports are inside the tests so a missing module fails the test.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.envelope import FailureEnvelope, HostInfo, Provenance, SuccessEnvelope
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.store import ResultStore
from mcp import types
from pydantic import ValidationError

from eng_harness.adapters._args import HostTarget
from eng_harness.adapters._descriptors import ToolDescriptor
from eng_harness.adapters._ledger import WriteLedger
from eng_harness.adapters._toolport import Binding
from eng_harness.errors import NotImplementedGap
from eng_harness.ports import ServerCheck
from eng_harness.servers import CallEffect, ServerManager
from eng_harness.servers._guard import ProcessGuard

from . import _sap2000_mcp_case as case

CHECK = ServerCheck(
    server="sap2000", build="test-build", min_build="", fingerprint="d" * 64,
    expected_fingerprint="d" * 64, ok=True, reason=None,
)  # fmt: skip
HOST = HostInfo(
    program="SAP2000",
    version="26.0.0",
    model_id="mdl_01ARZ3NDEKTSV4RRFFQ69G5FAV",
    model_revision=0,
)
_PID = 4242  # the fake's bound instance


class _Binder:
    """The bound instance of the only model; the sap2000-mcp server binds it at startup (no target)."""

    async def binding(self, host_key: str, model: str | None, descriptor: ToolDescriptor) -> Binding:
        return Binding(target=HostTarget(product="SAP2000", pid=_PID), host=HOST, owned=True)

    def revision(self, model_id: str) -> int | None:
        return None


class _Recorder:
    """The session side: the manager, noting the role and the tool of each call."""

    def __init__(self, manager: ServerManager) -> None:
        self.manager = manager
        self.sent: list[tuple[str, str]] = []

    async def call(self, server: str, role: str, tool: str, arguments: Any, effect: CallEffect) -> types.CallToolResult:
        self.sent.append((role, tool))
        return await self.manager.call(server, role, tool, arguments, effect)


def _ref(store: ResultStore, name: str, number: float) -> dict[str, str]:
    """A reference to an engineering quantity stored in the harness store (require_refs)."""
    producer = Provenance(
        tool="harness",
        tool_version="1",
        inputs={},
        started_at="2026-01-01T00:00:00.000Z",
        duration_ms=0,
        host=None,
    )
    record = store.put("harness.run_input/1", {"value": {name: number}}, producer)
    return {"$ref": f"{record.result_id}#/value/{name}"}


class Rig:
    """The sap2000 tool port over the fake with its binder, recorder and the fault control file."""

    def __init__(
        self,
        port: Any,
        binder: _Binder,
        recorder: _Recorder,
        store: ResultStore,
        control: Path,
        manager: ServerManager,
        run_dir: Path,
    ) -> None:
        self.port = port
        self.binder = binder
        self.recorder = recorder
        self.store = store
        self.control = control
        self.manager = manager
        self.run_dir = run_dir

    def arm(self, fault: str, tool: str) -> None:
        data = json.loads(self.control.read_text())
        data["faults"].append({"fault": fault, "tool": tool})
        self.control.write_text(json.dumps(data))

    async def raw(self, tool: str, args: dict[str, Any], effect: CallEffect = CallEffect.WRITE) -> dict[str, Any]:
        """A host-side call straight over the session (a write the port did not send)."""
        result = await self.manager.call("sap2000", "main", tool, args, effect)
        assert not result.is_error
        return case.sap_body(result)

    async def raw_result(self, tool: str, args: dict[str, Any], effect: CallEffect = CallEffect.WRITE) -> Any:
        """A host-side call straight over the session, returned raw (errors included)."""
        return await self.manager.call("sap2000", "main", tool, args, effect)


def _port(
    binder: _Binder,
    config: Any,
    recorder: _Recorder,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> Any:
    """The `SapToolPort` over the fake (imported late so a missing module fails the test)."""
    from eng_harness.adapters.sap2000_mcp._edits import SapToolPort
    from eng_harness.adapters.sap2000_mcp._errors import SapErrorMapper
    from eng_harness.adapters.sap2000_mcp._reconcile import SapReconciler

    return SapToolPort(
        binder=binder,
        config=config,
        server="sap2000",
        caller=recorder,
        store=store,
        ledger=WriteLedger(run_dir),
        clock=clock,
        ids=ids,
        check=CHECK,
        errors=SapErrorMapper(ids),
        reconciler=SapReconciler(),
    )


def _run(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
    body: Callable[[Rig], Awaitable[None]],
) -> None:
    """Run `body` with the rig over the fake; needs /proc, so this fails on Windows."""

    async def scenario() -> None:
        config = case.make_sap2000_config(tmp_path, control)
        guard = ProcessGuard(case.SapLaunchInspector(control), run_dir, host_exes=[case.SAP2000_EXE])
        async with ServerManager(config, run_dir, helpers=guard) as manager:
            binder, recorder = _Binder(), _Recorder(manager)
            port = _port(binder, config, recorder, store, run_dir, clock, ids)
            await body(Rig(port, binder, recorder, store, control, manager, run_dir))

    anyio.run(scenario)


def _det_name(op_id: str, index: int, prefix: str) -> str:
    """The deterministic host name the server mints for one created object (the oplog rule)."""
    return f"{prefix}_{hashlib.sha256(f'{op_id}:{index}'.encode()).hexdigest()[:12]}"


async def _applied(rig: Rig, tool: str, args: dict[str, Any], op_id: str) -> dict[str, Any]:
    """Call `tool` through the port and assert the pass-through: the same op_id, dry_run first."""
    reply = await rig.port.call(tool, {"model": "m", **args}, op_id=op_id, model="m")
    assert isinstance(reply, SuccessEnvelope), reply
    assert isinstance(reply.data, dict)
    body = reply.data["value"]
    assert isinstance(body, dict)
    data = body["data"]
    assert isinstance(data, dict)
    assert data["op_id"] == op_id
    assert data["dry_run"] is False
    dry_id = reply.summary["dry_run"]
    assert isinstance(dry_id, str)
    dry = rig.store.payload(dry_id)["value"]
    assert isinstance(dry, dict)
    dry_data = dry["data"]
    assert isinstance(dry_data, dict)
    assert dry_data["dry_run"] is True
    assert dry_data["op_id"] == op_id
    change_set = dry_data["change_set"]
    assert isinstance(change_set, dict)
    assert set(change_set) == {"created", "modified", "deleted", "model_revision"}
    return body


def _data(body: dict[str, Any]) -> dict[str, Any]:
    """The host envelope data of an applied-write envelope."""
    data = body["data"]
    assert isinstance(data, dict)
    return data


def _change_set(body: dict[str, Any]) -> dict[str, Any]:
    """The change set of an applied-write envelope."""
    change_set = _data(body)["change_set"]
    assert isinstance(change_set, dict)
    return change_set


def _read_back(body: dict[str, Any]) -> list[dict[str, Any]]:
    """The typed read-back rows of an applied-write envelope."""
    rows = body["read_back"]
    assert isinstance(rows, list)
    assert all(isinstance(row, dict) for row in rows)
    return rows


def test_add_frames_batched_with_op_id(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """AC12: one batched `sap_add_frames` call carries the adapter op_id; host names come from the
    reply (deterministic from the op_id) and the read-back through `sap_list_frames` compares
    points and section."""

    async def body(rig: Rig) -> None:
        args = {
            "items": [
                {"point1": "J1", "point2": "J3", "section": "FSEC-R"},
                {"point1": "J3", "point2": "J4", "section": "FSEC-R"},
            ]
        }
        body = await _applied(rig, "sap_add_frames", args, op_id="op-001")
        names = {_det_name("op-001", 0, "F"), _det_name("op-001", 1, "F")}
        created = _change_set(body)["created"]
        assert isinstance(created, list)
        assert {row["name"] for row in created} == names
        rows = _read_back(body)
        assert {row["name"] for row in rows} == names
        by_name = {row["name"]: row for row in rows}
        assert by_name[_det_name("op-001", 0, "F")]["point1"] == "J1"
        assert by_name[_det_name("op-001", 0, "F")]["point2"] == "J3"
        assert by_name[_det_name("op-001", 1, "F")]["point1"] == "J3"
        assert by_name[_det_name("op-001", 1, "F")]["point2"] == "J4"
        assert {row["section"] for row in rows} == {"FSEC-R"}
        assert rig.recorder.sent == [
            ("main", "sap_add_frames"),
            ("main", "sap_add_frames"),
            ("main", "sap_list_frames"),
        ]  # dry_run, apply, then the read-back; nothing else

    _run(tmp_path, control, store, run_dir, clock, ids, body)


def test_dry_run_validates_without_mutating(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """AC13: the dry_run validates and returns the change set without mutating; a refused dry_run
    sends nothing after it and ledgers nothing."""

    async def body(rig: Rig) -> None:
        before = await rig.raw("sap_get_model_status", {}, CallEffect.READ)
        args = {"model": "m", "items": [{"name": "BAD", "material": "NOPE", "shape": {"kind": "rectangle"}}]}
        reply = await rig.port.call("sap_define_frame_sections", args, op_id="op-1", model="m")
        assert isinstance(reply, FailureEnvelope), reply
        assert reply.error.code is ErrorCode.NOT_FOUND
        assert rig.recorder.sent == [("main", "sap_define_frame_sections")]  # the dry_run only; no apply
        after = await rig.raw("sap_get_model_status", {}, CallEffect.READ)
        assert after["data"]["model_revision"] == before["data"]["model_revision"]
        listed = await rig.raw("sap_list_frame_sections", {"names": ["BAD"], "limit": 5}, CallEffect.READ)
        assert listed["data"]["items"] == []

    _run(tmp_path, control, store, run_dir, clock, ids, body)


def test_typed_readback_edits(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """AC16: every readable edit kind is read back through its typed list (or `sap_get_assigned_loads`
    for loads, `sap_get_*_details` for local axes), labelled by the server reply."""

    async def body(rig: Rig) -> None:
        material = await _applied(
            rig,
            "sap_define_materials",
            {
                "items": [
                    {
                        "name": "C40",
                        "material_type": "concrete",
                        "elastic_modulus_mpa": 32000.0,
                        "poisson_ratio": 0.2,
                        "thermal_coeff_per_c": 0.00001,
                        "unit_weight_kn_m3": 25.0,
                        "fc_mpa": 40.0,
                    }
                ]
            },
            op_id="op-001",
        )
        assert [row["name"] for row in _read_back(material)] == ["C40"]
        assert _change_set(material)["created"][0]["elastic_modulus_MPa"] == 32000.0
        section = await _applied(
            rig,
            "sap_define_frame_sections",
            {
                "items": [
                    {
                        "name": "RC50x80",
                        "material": "C40",
                        "shape": {"kind": "rectangle", "depth_mm": 800.0, "width_mm": 500.0},
                    }
                ]
            },
            op_id="op-002",
        )
        assert [row["name"] for row in _read_back(section)] == ["RC50x80"]
        area_section = await _applied(
            rig,
            "sap_define_area_sections",
            {
                "items": [
                    {
                        "name": "SL25",
                        "material": "C40",
                        "kind": "shell",
                        "shell_type": "shell_thin",
                        "membrane_thickness_mm": 250.0,
                        "bending_thickness_mm": 250.0,
                    }
                ]
            },
            op_id="op-003",
        )
        assert [row["name"] for row in _read_back(area_section)] == ["SL25"]
        pattern = await _applied(
            rig,
            "sap_define_load_patterns",
            {"items": [{"name": "SNOWP", "pattern_type": "snow", "self_weight_multiplier_ratio": 0.0}]},
            op_id="op-004",
        )
        assert [row["name"] for row in _read_back(pattern)] == ["SNOWP"]
        load_case = await _applied(
            rig,
            "sap_define_load_cases",
            {
                "items": [
                    {
                        "name": "SNOWC",
                        "case_type": "linear_static",
                        "loads": [{"load_type": "load_pattern", "load_name": "SNOWP", "scale_factor_ratio": 1.0}],
                    }
                ]
            },
            op_id="op-005",
        )
        assert [row["name"] for row in _read_back(load_case)] == ["SNOWC"]
        combo = await _applied(
            rig,
            "sap_define_load_combinations",
            {
                "items": [
                    {
                        "name": "ULS9",
                        "combo_type": "linear_add",
                        "components": [{"kind": "case", "name": "SNOWC", "scale_factor_ratio": 1.2}],
                    }
                ]
            },
            op_id="op-006",
        )
        assert [row["name"] for row in _read_back(combo)] == ["ULS9"]
        assert _change_set(combo)["created"][0]["components"] == [
            {"kind": "case", "name": "SNOWC", "scale_factor_ratio": 1.2}
        ]
        constraint = await _applied(
            rig,
            "sap_define_constraints",
            {"items": [{"name": "D1", "constraint_type": "diaphragm", "axis": "z", "csys": "Global"}]},
            op_id="op-007",
        )
        assert [row["name"] for row in _read_back(constraint)] == ["D1"]
        group = await _applied(
            rig, "sap_define_groups", {"items": [{"name": "G9", "for_selection": True}]}, op_id="op-008"
        )
        assert [row["name"] for row in _read_back(group)] == ["G9"]
        coords = await _applied(
            rig,
            "sap_define_coordinate_systems",
            {"items": [{"name": "CS9", "origin_x_mm": 1000.0, "origin_y_mm": 0.0, "origin_z_mm": 0.0}]},
            op_id="op-009",
        )
        assert [row["name"] for row in _read_back(coords)] == ["CS9"]
        frame_assign = await _applied(
            rig, "sap_assign_frame_sections", {"items": [{"name": "F1", "section": "RC50x80"}]}, op_id="op-010"
        )
        assert _read_back(frame_assign)[0]["section"] == "RC50x80"
        area_assign = await _applied(
            rig, "sap_assign_area_sections", {"items": [{"name": "A1", "section": "SL25"}]}, op_id="op-011"
        )
        assert _read_back(area_assign)[0]["section"] == "SL25"
        restrained = await _applied(
            rig, "sap_assign_restraints", {"items": [{"joint": "J3", "preset": "pinned"}]}, op_id="op-012"
        )
        assert _read_back(restrained)[0]["restraint"] == [True, True, True, False, False, False]
        restrained_dofs = await _applied(
            rig,
            "sap_assign_restraints",
            {
                "items": [
                    {
                        "joint": "J4",
                        "dofs": {"u1": False, "u2": False, "u3": True, "r1": False, "r2": False, "r3": False},
                    }
                ]
            },
            op_id="op-013",
        )
        assert _read_back(restrained_dofs)[0]["restraint"] == [False, False, True, False, False, False]
        joint_load = await _applied(
            rig,
            "sap_assign_joint_loads",
            {"items": [{"joint": "J3", "load_pattern": "SNOWP", "f3_kn": -10.0}]},
            op_id="op-014",
        )
        rows = _read_back(joint_load)
        assert [(row["object_name"], row["load_pattern"]) for row in rows] == [("J3", "SNOWP")]
        assert rows[0]["values"] == {"f1": 0.0, "f2": 0.0, "f3": -10.0, "m1": 0.0, "m2": 0.0, "m3": 0.0}
        frame_load = await _applied(
            rig,
            "sap_assign_frame_loads",
            {
                "items": [
                    {
                        "frame": "F1",
                        "load_pattern": "SNOWP",
                        "kind": "distributed",
                        "distance_mode": "relative",
                        "direction": "gravity",
                        "value1_kn_m": 8.0,
                        "value2_kn_m": 8.0,
                        "start_ratio": 0.0,
                        "end_ratio": 1.0,
                    }
                ]
            },
            op_id="op-015",
        )
        rows = _read_back(frame_load)
        assert [(row["object_name"], row["load_pattern"]) for row in rows] == [("F1", "SNOWP")]
        assert rows[0]["values"]["val1"] == 8.0
        assert rows[0]["values"]["relative"] == 1
        area_load = await _applied(
            rig,
            "sap_assign_area_loads",
            {
                "items": [
                    {
                        "area": "A1",
                        "load_pattern": "SNOWP",
                        "direction": "gravity",
                        "value_kpa": 6.0,
                    }
                ]
            },
            op_id="op-016",
        )
        rows = _read_back(area_load)
        assert [(row["object_name"], row["load_pattern"]) for row in rows] == [("A1", "SNOWP")]
        assert rows[0]["values"] == {"dir": 10, "value": 6.0}
        frame_axes = await _applied(
            rig, "sap_assign_frame_local_axes", {"items": [{"name": "F1", "angle_deg": 30.0}]}, op_id="op-017"
        )
        assert _read_back(frame_axes)[0]["local_axes_angle_deg"] == 30.0
        area_axes = await _applied(
            rig, "sap_assign_area_local_axes", {"items": [{"name": "A1", "angle_deg": 15.0}]}, op_id="op-018"
        )
        assert _read_back(area_axes)[0]["local_axes_angle_deg"] == 15.0
        areas = await _applied(
            rig,
            "sap_add_areas",
            {"items": [{"points": ["J1", "J2", "J4", "J3"], "section": "SL25"}]},
            op_id="op-019",
        )
        created_name = _det_name("op-019", 0, "A")
        assert [row["name"] for row in _read_back(areas)] == [created_name]
        assert _read_back(areas)[0]["section"] == "SL25"
        deleted = await _applied(
            rig,
            "sap_delete_definitions",
            {"items": [{"kind": "load_pattern", "name": "SNOWP"}]},
            op_id="op-020",
        )
        assert _read_back(deleted) == []
        listed = await rig.raw("sap_list_load_patterns", {"names": ["SNOWP"], "limit": 5}, CallEffect.READ)
        assert listed["data"]["items"] == []
        listed_frames = await rig.raw("sap_list_frames", {"names": ["F1"], "limit": 5}, CallEffect.READ)
        assert listed_frames["data"]["items"][0]["section"] == "RC50x80"

    _run(tmp_path, control, store, run_dir, clock, ids, body)


def test_unreadable_edits_are_gaps(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """AC16: edit kinds with no typed read-back raise `NotImplementedGap` with the gap id
    before anything is sent."""

    async def body(rig: Rig) -> None:
        cases = {
            "sap_define_mass_source": (
                "mass_source_readback",
                {"name": "MS1", "from_loads": True, "loads": [{"load_pattern": "Dead", "multiplier_ratio": 1.0}]},
            ),
            "sap_define_functions": (
                "function_readback",
                {
                    "name": "RS1",
                    "function_kind": "rs_user",
                    "damping_ratio": 0.05,
                    "points": [{"period_s": 1.0, "value_ratio": 1.0}],
                },
            ),
        }
        for tool, (gap_id, item) in cases.items():
            with pytest.raises(NotImplementedGap) as caught:
                await rig.port.call(tool, {"model": "m", "items": [item]}, op_id="op-1", model="m")
            assert caught.value.evidence == (gap_id,)
        with pytest.raises(NotImplementedGap) as caught:
            await rig.port.call(
                "sap_delete_definitions",
                {"model": "m", "items": [{"kind": "function", "name": "RS1"}]},
                op_id="op-1",
                model="m",
            )
        assert caught.value.evidence == ("function_readback",)
        assert rig.recorder.sent == []  # refused before any call

    _run(tmp_path, control, store, run_dir, clock, ids, body)


def test_apply_failure_sends_nothing_after_dry_run(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """A dry_run the server refuses maps the server code without retry: only the dry_run was sent."""

    async def body(rig: Rig) -> None:
        args = {"model": "m", "items": [{"name": "F9", "section": "NOPE"}]}
        reply = await rig.port.call("sap_assign_frame_sections", args, op_id="op-1", model="m")
        assert isinstance(reply, FailureEnvelope), reply
        assert reply.error.code is ErrorCode.NOT_FOUND
        assert rig.recorder.sent == [("main", "sap_assign_frame_sections")]  # the dry_run only; no apply
        found = await rig.port.reconcile("sap_assign_frame_sections", args, op_id="op-1")
        assert found.outcome == "not_applied"  # the journaled nothing under the refused op_id

    _run(tmp_path, control, store, run_dir, clock, ids, body)


def test_delete_sends_confirm(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """The destructive delete carries server-side `confirm`; without it the server refuses."""

    async def body(rig: Rig) -> None:
        await rig.raw("sap_define_load_patterns", {"op_id": "op-0", "items": [{"name": "PX1", "pattern_type": "live"}]})
        result = await rig.raw_result(
            "sap_delete_definitions", {"op_id": "op-1", "items": [{"kind": "load_pattern", "name": "PX1"}]}
        )
        assert result.is_error  # CONFIRMATION_REQUIRED without confirm
        body = await _applied(
            rig, "sap_delete_definitions", {"items": [{"kind": "load_pattern", "name": "PX1"}]}, op_id="op-2"
        )
        assert _read_back(body) == []
        assert rig.recorder.sent == [
            ("main", "sap_delete_definitions"),
            ("main", "sap_delete_definitions"),
            ("main", "sap_list_load_patterns"),
        ]  # dry_run, apply, the read-back; raw calls bypass the recorder

    _run(tmp_path, control, store, run_dir, clock, ids, body)


def test_read_back_timeout_wedges_until_reconcile(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """A timeout on the read-back wedges the host; the journaled op_id reconciles to applied."""

    async def body(rig: Rig) -> None:
        args = {
            "model": "m",
            "items": [
                {
                    "name": "M9",
                    "material_type": "concrete",
                    "elastic_modulus_mpa": 30000.0,
                    "poisson_ratio": 0.2,
                    "thermal_coeff_per_c": 0.00001,
                    "unit_weight_kn_m3": 25.0,
                }
            ],
        }
        rig.arm("timeout_before_apply", "sap_list_materials")
        reply = await rig.port.call("sap_define_materials", args, op_id="op-1", model="m")
        assert isinstance(reply, FailureEnvelope), reply
        assert reply.error.code is ErrorCode.TIMEOUT_NO_EFFECT
        wedged = await rig.port.call("sap_define_materials", args, op_id="op-2", model="m")
        assert isinstance(wedged, FailureEnvelope), wedged
        assert wedged.error.code is ErrorCode.HOST_WEDGED
        found = await rig.port.reconcile("sap_define_materials", args, op_id="op-1")
        assert found.outcome == "applied"
        retry_args = {
            "model": "m",
            "items": [
                {
                    "name": "M10",
                    "material_type": "concrete",
                    "elastic_modulus_mpa": 30000.0,
                    "poisson_ratio": 0.2,
                    "thermal_coeff_per_c": 0.00001,
                    "unit_weight_kn_m3": 25.0,
                }
            ],
        }
        retry = await rig.port.call("sap_define_materials", retry_args, op_id="op-3", model="m")
        assert isinstance(retry, SuccessEnvelope), retry

    _run(tmp_path, control, store, run_dir, clock, ids, body)


def _binding() -> Any:
    """The server-side binding builders take (no target is ever sent)."""
    from eng_harness.adapters._toolport import Binding

    return Binding(target=HostTarget(product="SAP2000", pid=_PID))


def _descriptor(name: str) -> Any:
    """The packaged sap2000-mcp allowlist descriptor of `name` (imported late so a missing module fails)."""
    from eng_harness.adapters.sap2000_mcp import sap2000_mcp_allowlist

    return sap2000_mcp_allowlist().descriptor(name)


def test_pattern_types_map() -> None:
    """Every contract pattern type maps to the server's documented `LoadPatternType` value."""
    from eng_contract.kinds.model import PatternType

    from eng_harness.adapters.sap2000_mcp import _edits as edits

    expected = {
        "dead": "dead",
        "superimposed_dead": "super_dead",
        "live": "live",
        "roof_live": "roof_live",
        "wind": "wind",
        "seismic": "quake",
        "snow": "snow",
        "other": "other",
    }
    assert set(expected) == {item.value for item in PatternType}
    for kind, server in expected.items():
        model = edits.DefineLoadPatternsInput(
            model="m", items=[edits.LoadPatternItem(name="P", pattern_type=PatternType(kind))]
        )
        sent = edits.EDIT_BUILDERS["sap_define_load_patterns"](
            model, _descriptor("sap_define_load_patterns"), _binding()
        )
        assert sent == {
            "items": [
                {
                    "name": "P",
                    "pattern_type": server,
                    "self_weight_multiplier_ratio": 0.0,
                    "add_analysis_case": False,
                }
            ]
        }


def test_material_types_map() -> None:
    """Every contract material type maps to the server's documented `MaterialType` value."""
    from eng_contract.kinds.model import MaterialType

    from eng_harness.adapters.sap2000_mcp import _edits as edits

    expected = {"concrete": "concrete", "steel": "steel", "rebar": "rebar", "other": "other"}
    assert set(expected) == {item.value for item in MaterialType}
    for kind, server in expected.items():
        model = edits.DefineMaterialsInput(
            model="m",
            items=[
                edits.MaterialItem(
                    name="M",
                    material_type=MaterialType(kind),
                    elastic_modulus_mpa=1000.0,
                    poisson_ratio=0.2,
                    thermal_coeff_per_c=0.00001,
                    unit_weight_kn_m3=10.0,
                )
            ],
        )
        sent = edits.EDIT_BUILDERS["sap_define_materials"](model, _descriptor("sap_define_materials"), _binding())
        assert sent == {
            "items": [
                {
                    "name": "M",
                    "material_type": server,
                    "elastic_modulus_MPa": 1000.0,
                    "poisson_ratio": 0.2,
                    "thermal_coeff_per_C": 0.00001,
                    "unit_weight_kN_m3": 10.0,
                }
            ]
        }


def test_combination_types_map() -> None:
    """Every contract combination type maps to the server's documented `ComboType` value."""
    from eng_contract.kinds.model import CombinationType

    from eng_harness.adapters.sap2000_mcp import _edits as edits

    expected = {
        "linear_add": "linear_add",
        "envelope": "envelope",
        "absolute_add": "abs_add",
        "srss": "srss",
        "range": "range_add",
    }
    assert set(expected) == {item.value for item in CombinationType}
    for kind, server in expected.items():
        model = edits.DefineLoadCombinationsInput(
            model="m",
            items=[
                edits.LoadCombinationItem(
                    name="C",
                    combo_type=CombinationType(kind),
                    components=[
                        edits.ComboComponent(kind="case", name="Dead", scale_factor_ratio=1.0),
                        edits.ComboComponent(kind="combo", name="ULS", scale_factor_ratio=1.0),
                    ],
                )
            ],
        )
        sent = edits.EDIT_BUILDERS["sap_define_load_combinations"](
            model, _descriptor("sap_define_load_combinations"), _binding()
        )
        assert sent == {
            "items": [
                {
                    "name": "C",
                    "combo_type": server,
                    "components": [
                        {"kind": "case", "name": "Dead", "scale_factor_ratio": 1.0},
                        {"kind": "combo", "name": "ULS", "scale_factor_ratio": 1.0},
                    ],
                }
            ]
        }


def test_direction_and_preset_maps() -> None:
    """Every contract direction and every restraint preset maps to the documented server value."""
    from eng_contract.kinds.model import LoadDirection

    from eng_harness.adapters.sap2000_mcp import _edits as edits

    expected = {
        "gravity": "gravity",
        "global_x": "x",
        "global_y": "y",
        "global_z": "z",
        "local_1": "local1",
        "local_2": "local2",
        "local_3": "local3",
    }
    assert set(expected) == {item.value for item in LoadDirection}
    for kind, server in expected.items():
        model = edits.AssignAreaLoadsInput(
            model="m",
            items=[edits.AreaLoadItem(area="A1", load_pattern="Dead", direction=LoadDirection(kind), value_kpa=1.0)],
        )
        sent = edits.EDIT_BUILDERS["sap_assign_area_loads"](model, _descriptor("sap_assign_area_loads"), _binding())
        assert sent == {
            "items": [
                {
                    "kind": "area_uniform",
                    "area": {"name": "A1"},
                    "load_pattern": "Dead",
                    "direction": server,
                    "value_kPa": 1.0,
                    "csys": "Global",
                    "replace": True,
                }
            ]
        }
    presets: dict[edits.PresetName, list[bool]] = {
        "fixed": [True] * 6,
        "pinned": [True, True, True, False, False, False],
        "roller_z": [False, False, True, False, False, False],
        "free": [False] * 6,
    }
    for preset, booleans in presets.items():
        restraints = edits.AssignRestraintsInput(model="m", items=[edits.RestraintItem(joint="J1", preset=preset)])
        sent = edits.EDIT_BUILDERS["sap_assign_restraints"](
            restraints, _descriptor("sap_assign_restraints"), _binding()
        )
        assert sent == {"items": [{"joint": {"name": "J1"}, "preset": preset}]}
        assert list(edits.preset_booleans(preset)) == booleans
    with pytest.raises(ValidationError, match="preset"):
        edits.RestraintItem.model_validate({"joint": "J1", "preset": "roller"})
    with pytest.raises(ContractError, match="unknown restraint preset"):
        edits.preset_booleans("roller")


def test_frame_load_kinds_map() -> None:
    """The four frame-load kind and distance-mode pairs map to the documented server kind strings."""
    from eng_contract.kinds.model import LoadDirection

    from eng_harness.adapters.sap2000_mcp import _edits as edits

    expected: dict[tuple[edits.FrameLoadKind, edits.FrameDistanceMode], str] = {
        ("distributed", "relative"): "frame_distributed_relative",
        ("distributed", "absolute"): "frame_distributed_absolute",
        ("point", "relative"): "frame_point_relative",
        ("point", "absolute"): "frame_point_absolute",
    }
    for (kind, mode), server in expected.items():
        item = edits.FrameLoadItem(
            frame="F1",
            load_pattern="Dead",
            kind=kind,
            distance_mode=mode,
            direction=LoadDirection.GRAVITY,
            value1_kn_m=1.0,
            value2_kn_m=2.0,
            value_kn=3.0,
            start_ratio=0.0,
            end_ratio=1.0,
            start_mm=0.0,
            end_mm=6000.0,
            distance_ratio=0.5,
            distance_mm=3000.0,
        )
        loads = edits.AssignFrameLoadsInput(model="m", items=[item])
        sent = edits.EDIT_BUILDERS["sap_assign_frame_loads"](loads, _descriptor("sap_assign_frame_loads"), _binding())
        items = sent.get("items")
        assert isinstance(items, list)
        first = items[0]
        assert isinstance(first, dict)
        assert first["kind"] == server


def test_add_frame_modes_validated() -> None:
    """`by` points needs joints and no coordinates; `by` coords needs coordinates and no joints."""
    from eng_harness.adapters.sap2000_mcp import _edits as edits

    with pytest.raises(ValidationError, match="point1 and point2"):
        edits.AddFrameItem.model_validate(
            {"by": "points", "point1": "J1", "section": "FSEC-R", "start": [0.0, 0.0, 0.0]}
        )
    with pytest.raises(ValidationError, match="no point1"):
        edits.AddFrameItem.model_validate(
            {
                "by": "coords",
                "point1": "J1",
                "section": "FSEC-R",
                "start": [0.0, 0.0, 0.0],
                "end": [1.0, 0.0, 0.0],
            }
        )
    with pytest.raises(ValidationError, match="start and end"):
        edits.AddFrameItem.model_validate({"by": "coords", "section": "FSEC-R", "start": [0.0, 0.0, 0.0]})
    by_coords = edits.AddFrameItem(
        by="coords",
        section="FSEC-R",
        start=[0.0, 0.0, 0.0],
        end=[6000.0, 0.0, 3500.0],
    )
    model = edits.AddFramesInput(model="m", items=[by_coords])
    sent = edits.EDIT_BUILDERS["sap_add_frames"](model, _descriptor("sap_add_frames"), _binding())
    assert sent == {
        "items": [
            {
                "by": "coords",
                "start": {"x_mm": 0.0, "y_mm": 0.0, "z_mm": 0.0},
                "end": {"x_mm": 6000.0, "y_mm": 0.0, "z_mm": 3500.0},
                "section": "FSEC-R",
                "csys": "Global",
            }
        ]
    }


def test_restraint_needs_preset_or_dofs() -> None:
    """A restraint names a preset or explicit dofs, never neither and never both."""
    from eng_harness.adapters.sap2000_mcp import _edits as edits

    descriptor = _descriptor("sap_assign_restraints")
    with pytest.raises(ContractError, match="preset or dofs"):
        edits.EDIT_BUILDERS["sap_assign_restraints"](
            edits.AssignRestraintsInput(model="m", items=[edits.RestraintItem(joint="J1")]), descriptor, _binding()
        )
    with pytest.raises(ContractError, match="not both"):
        edits.EDIT_BUILDERS["sap_assign_restraints"](
            edits.AssignRestraintsInput(
                model="m",
                items=[
                    edits.RestraintItem(
                        joint="J1",
                        preset="pinned",
                        dofs=edits.RestraintDofs(u1=True, u2=True, u3=True, r1=False, r2=False, r3=False),
                    )
                ],
            ),
            descriptor,
            _binding(),
        )


def test_wrong_model_is_a_defect() -> None:
    """A builder given another tool's model raises `TypeError` and names both."""
    from eng_harness.adapters.sap2000_mcp import _edits as edits

    with pytest.raises(TypeError, match="sap_delete_definitions builds from DeleteDefinitionsInput, not "):
        edits.EDIT_BUILDERS["sap_delete_definitions"](
            edits.AssignFrameSectionsInput(model="m", items=[edits.FrameSectionAssignItem(name="F1", section="C40")]),
            _descriptor("sap_delete_definitions"),
            _binding(),
        )


class _StubCaller:
    """A `HostCaller` double delegating to one canned async function."""

    def __init__(self, call: Any) -> None:
        self._call = call

    async def call(self, server: str, role: str, tool: str, arguments: Any, effect: CallEffect) -> Any:
        return await self._call(server, role, tool, arguments, effect)


def _stub_config() -> Any:
    """A minimal `sap2000` server section with the `call` role (no fake process)."""
    from eng_harness.servers import ServersConfig
    from eng_harness.servers._config import RoleConfig, ServerConfig

    section = ServerConfig.model_construct(
        adapter="sap2000-mcp",
        host_key="sap2000",
        roles={"main": RoleConfig.model_validate({"classes": ["call"], "call_timeout_s": 30})},
    )
    return ServersConfig.model_construct(servers={"sap2000": section})


def test_ledger_failure_is_internal(
    tmp_path: Path,
    store: ResultStore,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """A write whose ledger entry cannot be made durable is `INTERNAL` and nothing is sent."""
    from mcp import types

    from eng_harness.adapters._ledger import WriteLedger
    from eng_harness.adapters.sap2000_mcp._edits import SapToolPort
    from eng_harness.adapters.sap2000_mcp._errors import SapErrorMapper
    from eng_harness.adapters.sap2000_mcp._reconcile import SapReconciler

    (tmp_path / "blocker").write_text("not a directory")

    async def scenario() -> None:
        async def call(
            server: str,
            role: str,
            tool: str,
            arguments: Any,
            effect: CallEffect,
        ) -> types.CallToolResult:
            body = {
                "ok": True,
                "kind": "sap.define_materials/1",
                "summary": {},
                "data": {"op_id": "op-1", "dry_run": True, "change_set": {}},
                "warnings": [],
                "provenance": {},
            }
            return types.CallToolResult(content=[types.TextContent(type="text", text=json.dumps(body))])

        port = SapToolPort(
            binder=_Binder(),
            config=_stub_config(),
            server="sap2000",
            caller=_StubCaller(call),
            store=store,
            ledger=WriteLedger(tmp_path / "blocker" / "run"),
            clock=clock,
            ids=ids,
            check=CHECK,
            errors=SapErrorMapper(ids),
            reconciler=SapReconciler(),
        )
        args: dict[str, Any] = {
            "model": "m",
            "items": [
                {
                    "name": "M9",
                    "material_type": "concrete",
                    "elastic_modulus_mpa": 30000.0,
                    "poisson_ratio": 0.2,
                    "thermal_coeff_per_c": 0.00001,
                    "unit_weight_kn_m3": 25.0,
                }
            ],
        }
        reply = await port.call("sap_define_materials", args, op_id="op-1", model="m")
        assert isinstance(reply, FailureEnvelope), reply
        assert reply.error.code is ErrorCode.INTERNAL

    anyio.run(scenario)
