"""ETABS edits with op_id pass-through, dry_run first and read-back (plan 0016 T5; spec 0016 AC13, §4.6).

Workflow tests drive the synthetic etabs-mcp fake as a real process through the real `EtabsToolPort`
(no `target` is ever sent: the fake rejects unknown arguments). The builder-mapping tests need no
fake. On machines without /proc the fake-driven tests fail; the lead runs them on Linux.
The adapter imports are inside the tests so a missing module fails the test.
"""

from __future__ import annotations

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
from pydantic import JsonValue

from eng_harness.adapters._args import HostTarget
from eng_harness.adapters._descriptors import ToolDescriptor
from eng_harness.adapters._ledger import WriteLedger
from eng_harness.adapters._toolport import Binding
from eng_harness.ports import ServerCheck
from eng_harness.servers import CallEffect, ServerManager
from eng_harness.servers._guard import ProcessGuard

from .test_csi_session_ops import ETABS_EXE, LaunchInspector
from .test_etabs_state import _etabs_config, _seed_kinds

CHECK = ServerCheck(
    server="etabs_mcp", build="test-build", min_build="", fingerprint="d" * 64,
    expected_fingerprint="d" * 64, ok=True, reason=None,
)  # fmt: skip
HOST = HostInfo(program="ETABS", version="22.0.0", model_id="mdl_01ARZ3NDEKTSV4RRFFQ69G5FAV", model_revision=7)
_PID = 4242  # the fake's bound instance


class _Binder:
    """The bound instance of the only model; the etabs-mcp server binds it at startup (no target)."""

    async def binding(self, host_key: str, model: str | None, descriptor: ToolDescriptor) -> Binding:
        return Binding(target=HostTarget(product="ETABS", pid=_PID), host=HOST, owned=True)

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


def _text_body(dumped: dict[str, Any]) -> dict[str, Any]:
    """The JSON text block of a raw `CallToolResult` dump."""
    texts = dumped["content"]
    assert isinstance(texts, list)
    assert len(texts) == 1
    assert isinstance(texts[0], dict)
    body = json.loads(texts[0]["text"])
    assert isinstance(body, dict)
    return body


class Rig:
    """The etabs tool port over the fake with its binder, recorder and the fault control file."""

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

    def value(self, name: str, number: float) -> dict[str, str]:
        """A reference to an engineering quantity stored in the harness store (require_refs)."""
        return _ref(self.store, name, number)

    def value_list(self, name: str, numbers: list[JsonValue]) -> dict[str, str]:
        """A reference to an array engineering quantity stored in the harness store."""
        producer = Provenance(
            tool="harness",
            tool_version="1",
            inputs={},
            started_at="2026-01-01T00:00:00.000Z",
            duration_ms=0,
            host=None,
        )
        record = self.store.put("harness.run_input/1", {"value": {name: numbers}}, producer)
        return {"$ref": f"{record.result_id}#/value/{name}"}

    def arm(self, fault: str, tool: str) -> None:
        data = json.loads(self.control.read_text())
        data["faults"].append({"fault": fault, "tool": tool})
        self.control.write_text(json.dumps(data))

    async def raw(self, tool: str, args: dict[str, Any], effect: CallEffect = CallEffect.WRITE) -> dict[str, Any]:
        """A host-side call straight over the session (a write the port did not send): the reply body."""
        result = await self.manager.call("etabs_mcp", "main", tool, args, effect)
        dumped = result.model_dump(by_alias=True)
        assert not result.is_error, dumped
        return _text_body(dumped)

    async def raw_error(self, tool: str, args: dict[str, Any], effect: CallEffect = CallEffect.WRITE) -> dict[str, Any]:
        """A host-side call expected to fail: the failure envelope the session returns (never raised)."""
        result = await self.manager.call("etabs_mcp", "main", tool, args, effect)
        dumped = result.model_dump(by_alias=True)
        assert result.is_error, dumped
        body = _text_body(dumped)
        assert isinstance(body.get("error"), dict), dumped
        return body

    async def state(self) -> Any:
        """The model state re-read through the T4 reader (the read-back at the next check_model)."""
        from eng_harness.adapters.etabs_mcp._state import EtabsStateReader

        async def call(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Any:
            return (await self.manager.call("etabs_mcp", "main", tool, arguments, effect)).model_dump(by_alias=True)

        return await EtabsStateReader(call=call).read()


def _port(
    binder: _Binder,
    config: Any,
    recorder: _Recorder,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> Any:
    """The `EtabsToolPort` over the fake (imported late so a missing module fails the test)."""
    from eng_harness.adapters.etabs_mcp._errors import EtabsErrorMapper
    from eng_harness.adapters.etabs_mcp._reconcile import EtabsReconciler
    from eng_harness.adapters.etabs_mcp._tools import EtabsToolPort

    return EtabsToolPort(
        binder=binder,
        config=config,
        server="etabs_mcp",
        caller=recorder,
        store=store,
        ledger=WriteLedger(run_dir),
        clock=clock,
        ids=ids,
        check=CHECK,
        errors=EtabsErrorMapper(ids),
        reconciler=EtabsReconciler(),
    )


def _run(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
    seed: dict[str, Any],
    body: Callable[[Rig], Awaitable[None]],
) -> None:
    """Run `body` with the rig over the fake; needs /proc, so this fails on Windows."""

    async def scenario() -> None:
        config = _etabs_config(tmp_path, control, seed)
        guard = ProcessGuard(LaunchInspector(tmp_path / "control.json"), run_dir, host_exes=[ETABS_EXE])
        async with ServerManager(config, run_dir, helpers=guard) as manager:
            binder, recorder = _Binder(), _Recorder(manager)
            port = _port(binder, config, recorder, store, run_dir, clock, ids)
            await body(Rig(port, binder, recorder, store, control, manager, run_dir))

    anyio.run(scenario)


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
    assert change_set["dry_run"] is True
    return body


def _names(body: dict[str, Any]) -> set[str]:
    """The names of the read-back rows of an applied-write envelope."""
    rows = body["data"]["change_set"]["read_back"]
    assert isinstance(rows, list)
    return {str(row.get("name")) for row in rows if isinstance(row, dict)}


def _rows(body: dict[str, Any]) -> list[dict[str, Any]]:
    """The read-back rows of an applied-write envelope."""
    rows = body["data"]["change_set"]["read_back"]
    assert isinstance(rows, list)
    assert all(isinstance(row, dict) for row in rows)
    return rows


def test_edit_kinds(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """Each edit kind of §4.6 maps to its tabled tool with dry_run first and the journaled op_id passed through."""

    async def body(rig: Rig) -> None:
        v = rig.value
        material = await _applied(
            rig,
            "etabs_define_materials",
            {
                "name": "C40",
                "material_type": "concrete",
                "e_mpa": v("e_MPa", 32000.0),
                "poisson_ratio": v("poisson_ratio", 0.2),
                "unit_weight_kn_m3": v("unit_weight_kN_m3", 25.0),
                "thermal_expansion": v("thermal_expansion", 0.00001),
                "fc_mpa": v("fc_MPa", 40.0),
                "is_lightweight": False,
                "fcs_factor_ratio": v("fcs_factor_ratio", 1.0),
                "ss_type": "parametric_mander",
                "sshys_type": "concrete",
                "strain_at_fc_ratio": v("strain_at_fc_ratio", 0.002),
                "strain_ultimate_ratio": v("strain_ultimate_ratio", 0.0038),
                "friction_angle_deg": v("friction_angle_deg", 30.0),
            },
            op_id="op-001",
        )
        assert _names(material) == {"C40"}
        assert _rows(material)[0]["e_MPa"] == 32000.0
        assert _names(
            await _applied(
                rig,
                "etabs_define_materials",
                {
                    "name": "S500",
                    "material_type": "steel",
                    "e_mpa": v("e_MPa", 200000.0),
                    "poisson_ratio": v("poisson_ratio", 0.3),
                    "unit_weight_kn_m3": v("unit_weight_kN_m3", 78.5),
                    "thermal_expansion": v("thermal_expansion", 0.000012),
                    "fy_mpa": v("fy_MPa", 500.0),
                    "fu_mpa": v("fu_MPa", 650.0),
                    "efy_mpa": v("efy_MPa", 550.0),
                    "efu_mpa": v("efu_MPa", 715.0),
                    "ss_type": "parametric_simple",
                    "sshys_type": "isotropic",
                    "strain_hardening_ratio": v("strain_hardening_ratio", 0.01),
                    "strain_at_max_stress_ratio": v("strain_at_max_stress_ratio", 0.02),
                    "strain_rupture_ratio": v("strain_rupture_ratio", 0.1),
                },
                op_id="op-002",
            )
        ) == {"S500"}
        section = await _applied(
            rig,
            "etabs_define_frame_sections",
            {
                "name": "RC50x80",
                "shape": "Rectangular",
                "material": "C40",
                "b_mm": v("b_mm", 500.0),
                "d_mm": v("d_mm", 800.0),
            },
            op_id="op-003",
        )
        assert _names(section) == {"RC50x80"}
        assert _rows(section)[0]["d_mm"] == 800.0
        assert _names(
            await _applied(
                rig,
                "etabs_define_area_sections",
                {
                    "name": "SL25",
                    "section_kind": "Slab",
                    "material": "C40",
                    "thickness_mm": v("thickness_mm", 250.0),
                },
                op_id="op-004",
            )
        ) == {"SL25"}
        assert _names(
            await _applied(
                rig,
                "etabs_assign_frame_sections",
                {
                    "name": "F1",
                    "section": "CIR500",
                },
                op_id="op-005",
            )
        ) == {"F1"}
        assert _names(
            await _applied(
                rig,
                "etabs_assign_area_sections",
                {
                    "name": "A1",
                    "section": "W25",
                },
                op_id="op-006",
            )
        ) == {"A1"}
        assert _names(
            await _applied(
                rig,
                "etabs_define_load_patterns",
                {
                    "name": "SNOWP",
                    "pattern_type": "snow",
                    "self_weight_ratio": v("self_weight_ratio", 0.0),
                },
                op_id="op-007",
            )
        ) == {"SNOWP"}
        assert _names(
            await _applied(
                rig,
                "etabs_define_load_combinations",
                {
                    "name": "ULS9",
                    "combo_type": "linear_add",
                    "items": [{"case": {"case": "Dead", "case_type": "load_pattern"}, "scale_ratio": 1.2}],
                },
                op_id="op-008",
            )
        ) == {"ULS9"}
        frame_load = await _applied(
            rig,
            "etabs_assign_frame_loads",
            {
                "name": "F4",
                "load_pattern": "Wind",
                "kind": "distributed",
                "w1_kn_m": v("w1_kN_m", 8.0),
                "w2_kn_m": v("w2_kN_m", 8.0),
            },
            op_id="op-009",
        )
        assert _names(frame_load) == {"F4"}
        assert _rows(frame_load)[0]["w1_kN_m"] == 8.0
        assert _names(
            await _applied(
                rig,
                "etabs_assign_frame_loads",
                {
                    "name": "F3",
                    "load_pattern": "EQX",
                    "kind": "point",
                    "p_kn": v("p_kN", 5.0),
                },
                op_id="op-010",
            )
        ) == {"F3"}
        assert _names(
            await _applied(
                rig,
                "etabs_assign_area_loads",
                {
                    "name": "A1",
                    "load_pattern": "Live",
                    "q_kpa": v("q_kPa", 6.0),
                },
                op_id="op-011",
            )
        ) == {"A1"}
        assert _names(
            await _applied(
                rig,
                "etabs_assign_joint_loads",
                {
                    "name": "J3",
                    "load_pattern": "Dead",
                    "fz_kn": v("fz_kN", -10.0),
                },
                op_id="op-012",
            )
        ) == {"J3"}
        assert _names(
            await _applied(
                rig,
                "etabs_assign_restraints",
                {
                    "name": "J5",
                    "preset": "pinned",
                },
                op_id="op-013",
            )
        ) == {"J5"}
        assert _names(
            await _applied(
                rig,
                "etabs_assign_restraints",
                {
                    "name": "J6",
                    "values": [True, False, True, False, True, False],
                },
                op_id="op-033",
            )
        ) == {"J6"}
        assert _names(
            await _applied(
                rig,
                "etabs_assign_frame_local_axes",
                {
                    "name": "F2",
                    "angle_deg": v("angle_deg", 30.0),
                },
                op_id="op-014",
            )
        ) == {"F2"}
        assert _names(
            await _applied(
                rig,
                "etabs_assign_frame_end_offsets",
                {
                    "name": "F2",
                    "auto_offset": False,
                    "length1_mm": v("length1_mm", 200.0),
                    "length2_mm": v("length2_mm", 200.0),
                },
                op_id="op-015",
            )
        ) == {"F2"}
        releases = await _applied(
            rig,
            "etabs_assign_frame_releases",
            {
                "name": "F2",
                "releases_i": [True] * 6,
                "releases_j": [False] * 6,
                "start_value": [100.0] * 6,
            },
            op_id="op-016",
        )
        assert _names(releases) == {"F2"}
        assert _rows(releases)[0]["start_value"] == [100.0] * 6
        assert _names(
            await _applied(
                rig,
                "etabs_assign_frame_insertion_points",
                {
                    "name": "F2",
                    "cardinal_point": 8,
                    "offset1_mm": rig.value_list("offset1_mm", [10.0, 0.0, 0.0]),
                    "offset2_mm": rig.value_list("offset2_mm", [0.0, 0.0, 0.0]),
                },
                op_id="op-017",
            )
        ) == {"F2"}
        assert _names(
            await _applied(
                rig,
                "etabs_assign_area_insertion_points",
                {
                    "name": "A1",
                    "cardinal_point": "Middle",
                },
                op_id="op-018",
            )
        ) == {"A1"}
        assert _names(
            await _applied(
                rig,
                "etabs_assign_frame_modifiers",
                {
                    "name": "F2",
                    "area_ratio": v("area_ratio", 1.2),
                },
                op_id="op-019",
            )
        ) == {"F2"}
        assert _names(
            await _applied(
                rig,
                "etabs_assign_area_modifiers",
                {
                    "name": "A1",
                    "f11_ratio": v("f11_ratio", 1.2),
                },
                op_id="op-020",
            )
        ) == {"A1"}
        assert _names(
            await _applied(
                rig,
                "etabs_assign_diaphragms",
                {
                    "name": "J3",
                    "object_type": "point",
                    "diaphragm": "D1",
                },
                op_id="op-021",
            )
        ) == {"J3"}
        assert _names(
            await _applied(
                rig,
                "etabs_assign_groups",
                {
                    "name": "F1",
                    "object_type": "frame",
                    "group": "G1",
                },
                op_id="op-022",
            )
        ) == {"F1"}
        assert _names(
            await _applied(
                rig,
                "etabs_assign_pier_labels",
                {
                    "name": "F1",
                    "object_type": "frame",
                    "pier": "P1",
                },
                op_id="op-023",
            )
        ) == {"F1"}
        assert _names(
            await _applied(
                rig,
                "etabs_assign_spandrel_labels",
                {
                    "name": "F4",
                    "object_type": "frame",
                    "spandrel": "S1",
                },
                op_id="op-024",
            )
        ) == {"F4"}
        assert _names(
            await _applied(
                rig,
                "etabs_move_objects",
                {
                    "name": "F5",
                    "object_type": "frame",
                    "dx_mm": v("dx_mm", 100.0),
                },
                op_id="op-025",
            )
        ) == {"F5"}
        reinforcement = await _applied(
            rig,
            "etabs_define_frame_section_reinforcement",
            {
                "section_name": "C40x40",
                "design_type": "column",
                "cover_mm": v("cover_mm", 40.0),
                "reinf_config": "Rectangular",
                "is_spiral": False,
                "is_designed": True,
                "bar_size_long": "#9",
                "bar_size_corn": "#9",
                "bar_size_conf": "#4",
                "spacing_conf_mm": v("spacing_conf_mm", 150.0),
                "rebar_mat_long": "RBR500",
                "rebar_mat_conf": "RBR500",
                "num_bars_3dir": 4,
                "num_bars_2dir": 3,
            },
            op_id="op-026",
        )
        assert {row.get("section_name") for row in reinforcement["data"]["change_set"]["read_back"]} == {"C40x40"}
        assert _names(
            await _applied(
                rig,
                "etabs_define_auto_seismic",
                {
                    "name": "EQX99",
                    "code": "ASCE 7-16",
                },
                op_id="op-027",
            )
        ) == {"EQX99"}
        assert _names(
            await _applied(
                rig,
                "etabs_define_auto_wind",
                {
                    "name": "W99",
                    "code": "ASCE 7-16",
                },
                op_id="op-028",
            )
        ) == {"W99"}
        mass = await _applied(
            rig,
            "etabs_define_mass_source",
            {
                "name": "MS1",
                "load_patterns": [{"pattern": "Dead", "multiplier": 1.0}],
            },
            op_id="op-029",
        )
        assert _names(mass) == {"MS1"}
        assert _rows(mass)[0]["load_patterns"] == [{"pattern": "Dead", "multiplier": 1.0}]
        assert _names(
            await _applied(
                rig,
                "etabs_delete_loads",
                {
                    "object_type": "frame",
                    "name": "F3",
                    "load_pattern": "Dead",
                },
                op_id="op-030",
            )
        ) == {"frame/F3"}
        assert _names(
            await _applied(
                rig,
                "etabs_delete_objects",
                {
                    "object_type": "frame",
                    "name": "F5",
                },
                op_id="op-031",
            )
        ) == {"F5"}
        assert _names(
            await _applied(
                rig,
                "etabs_delete_definitions",
                {
                    "kind": "load_pattern",
                    "name": "SNOWP",
                },
                op_id="op-032",
            )
        ) == {"SNOWP"}

        state = await rig.state()
        payloads = {kind: payload.model_dump(mode="json") for kind, payload in state.payloads.items()}
        sections = {row["name"] for row in payloads["model.sections/1"]["frame_sections"]}
        assert {"RC50x80"} <= sections
        area_sections = {row["name"] for row in payloads["model.sections/1"]["area_sections"]}
        assert {"SL25"} <= area_sections
        material_names = {row["name"] for row in payloads["model.materials/1"]["materials"]}
        assert {"C40", "S500"} <= material_names
        frames = {row["id"]: row for row in payloads["model.frame_placements/1"]["frames"]}
        assert frames["F1"]["section"] == "CIR500"
        assert "F5" not in frames
        areas = {row["id"]: row for row in payloads["model.area_placements/1"]["areas"]}
        assert areas["A1"]["section"] == "W25"
        patterns = {row["name"] for row in payloads["model.load_set/1"]["patterns"]}
        assert "SNOWP" not in patterns
        combos = {row["name"] for row in payloads["model.load_set/1"]["combinations"]}
        assert "ULS9" in combos
        joints = {row["joint"]: row for row in payloads["model.joint_restraints/1"]["joints"]}
        assert [joints["J5"][axis] for axis in ("ux", "uy", "uz", "rx", "ry", "rz")] == [
            True,
            True,
            True,
            False,
            False,
            False,
        ]
        assert state.fingerprint != ""
        assert len(rig.recorder.sent) == 2 * 33  # dry_run then apply for every edit, nothing else

    _run(tmp_path, control, store, run_dir, clock, ids, _seed_kinds(), body)


def test_unsupported_not_retried(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """A V-04 shape the server answers with NOT_SUPPORTED_BY_VERSION is surfaced, never retried or re-expressed."""

    async def body(rig: Rig) -> None:
        v = rig.value
        args = {
            "model": "m",
            "name": "IB1",
            "shape": "I",
            "material": "S355",
            "d_mm": v("d_mm", 300.0),
            "b_mm": v("b_mm", 150.0),
        }
        reply = await rig.port.call("etabs_define_frame_sections", args, op_id="op-1", model="m")
        assert isinstance(reply, FailureEnvelope), reply
        assert reply.error.code is ErrorCode.NOT_SUPPORTED_BY_VERSION
        listed = await rig.raw("etabs_list_frame_sections", {"offset": 0, "limit": 5000}, CallEffect.READ)
        assert "IB1" not in {row["name"] for row in listed["data"]["items"]}
        again = await rig.port.call("etabs_define_frame_sections", args, op_id="op-1", model="m")
        assert isinstance(again, FailureEnvelope), again
        assert again.error.code is ErrorCode.NOT_SUPPORTED_BY_VERSION
        # Both calls stop at the dry_run, so nothing is ever journaled: reconciling the op_id
        # finds no journal entry (the apply was never sent, never retried, never re-expressed).
        assert [tool for _, tool in rig.recorder.sent] == ["etabs_define_frame_sections"] * 2
        found = await rig.port.reconcile(
            "etabs_define_frame_sections",
            {"model": "m", "name": "IB1", "shape": "I", "material": "S355"},
            op_id="op-1",
        )
        assert found.outcome == "not_applied"
        assert found.missing == ()

    _run(tmp_path, control, store, run_dir, clock, ids, _seed_kinds(), body)


def test_pattern_types_map() -> None:
    """Every contract pattern type maps to the server's documented enum value."""
    from eng_contract.kinds.model import PatternType

    from eng_harness.adapters.etabs_mcp import _edits as e
    from eng_harness.adapters.etabs_mcp import etabs_mcp_allowlist

    expected = {
        "dead": "dead",
        "superimposed_dead": "super_dead",
        "live": "live",
        "roof_live": "roof_live",
        "wind": "wind",
        "seismic": "seismic",
        "snow": "snow",
        "other": "other",
    }
    assert set(expected) == {item.value for item in PatternType}
    binding = Binding(target=HostTarget(product="ETABS", pid=_PID))
    for kind, server in expected.items():
        model = e.DefineLoadPatternsArgs(model="m", name="P", pattern_type=PatternType(kind), self_weight_ratio=0.0)
        sent = e.EDIT_BUILDERS["etabs_define_load_patterns"](
            model, etabs_mcp_allowlist().descriptor("etabs_define_load_patterns"), binding
        )
        assert sent == {"items": [{"name": "P", "pattern_type": server, "self_weight_ratio": 0.0}]}


def _combo_item(case: str, kind: str, scale: float) -> Any:
    """A combination item validated the way the engine's change sets validate."""
    from eng_contract.kinds.model import CombinationItem

    return CombinationItem.model_validate({"case": {"case": case, "case_type": kind}, "scale_ratio": scale})


def test_combination_types_map() -> None:
    """Every contract combination type maps to the server's documented enum value."""
    from eng_contract.kinds.model import CombinationType

    from eng_harness.adapters.etabs_mcp import _edits as e
    from eng_harness.adapters.etabs_mcp import etabs_mcp_allowlist

    expected = {
        "linear_add": "linear_add",
        "envelope": "envelope",
        "absolute_add": "absolute_add",
        "srss": "srss",
        "range": "range_add",
    }
    assert set(expected) == {item.value for item in CombinationType}
    binding = Binding(target=HostTarget(product="ETABS", pid=_PID))
    for kind, server in expected.items():
        model = e.DefineLoadCombinationsArgs(
            model="m",
            name="C",
            combo_type=CombinationType(kind),
            items=[
                _combo_item("Dead", "load_pattern", 1.0),
                _combo_item("ULS", "load_combination", 1.0),
                _combo_item("Modal", "load_case", 1.0),
            ],
        )
        sent = e.EDIT_BUILDERS["etabs_define_load_combinations"](
            model, etabs_mcp_allowlist().descriptor("etabs_define_load_combinations"), binding
        )
        assert sent == {
            "items": [
                {
                    "name": "C",
                    "combo_type": server,
                    "replace": True,
                    "components": [
                        {"name": "Dead", "factor": 1.0, "kind": "case"},
                        {"name": "ULS", "factor": 1.0, "kind": "combo"},
                        {"name": "Modal", "factor": 1.0, "kind": "case"},
                    ],
                }
            ]
        }


def test_material_types_map() -> None:
    """Every contract material type maps to the server's documented type name."""
    from eng_contract.kinds.model import MaterialType

    from eng_harness.adapters.etabs_mcp import _edits as e
    from eng_harness.adapters.etabs_mcp import etabs_mcp_allowlist

    expected = {"concrete": "Concrete", "steel": "Steel", "rebar": "Rebar", "other": "Other"}
    assert set(expected) == {item.value for item in MaterialType}
    binding = Binding(target=HostTarget(product="ETABS", pid=_PID))
    for kind, server in expected.items():
        model = e.DefineMaterialsArgs(
            model="m",
            name="M",
            material_type=MaterialType(kind),
            e_mpa=1000.0,
            poisson_ratio=0.2,
            unit_weight_kn_m3=10.0,
            thermal_expansion=0.00001,
            efy_mpa=355.0,
            efu_mpa=490.0,
            fcs_factor_ratio=1.0,
            ss_type="parametric_simple",
            sshys_type="isotropic",
            strain_at_fc_ratio=0.002,
            strain_ultimate_ratio=0.0038,
            strain_hardening_ratio=0.01,
            strain_at_max_stress_ratio=0.02,
            strain_rupture_ratio=0.1,
            friction_angle_deg=30.0,
            use_caltrans_ss_defaults=False,
        )
        sent = e.EDIT_BUILDERS["etabs_define_materials"](
            model, etabs_mcp_allowlist().descriptor("etabs_define_materials"), binding
        )
        assert sent == {
            "items": [
                {
                    "name": "M",
                    "material_type": server,
                    "e_MPa": 1000.0,
                    "poisson_ratio": 0.2,
                    "unit_weight_kN_m3": 10.0,
                    "thermal_expansion": 0.00001,
                    "efy_MPa": 355.0,
                    "efu_MPa": 490.0,
                    "fcs_factor": 1.0,
                    "ss_type": "parametric_simple",
                    "sshys_type": "isotropic",
                    "strain_at_fc_ratio": 0.002,
                    "strain_ultimate_ratio": 0.0038,
                    "strain_hardening_ratio": 0.01,
                    "strain_at_max_stress_ratio": 0.02,
                    "strain_rupture_ratio": 0.1,
                    "friction_angle_deg": 30.0,
                    "use_caltrans_ss_defaults": False,
                }
            ]
        }


def test_label_ref_target() -> None:
    """An item with a label reference sends the reference and no name."""
    from eng_harness.adapters.etabs_mcp import _edits as e
    from eng_harness.adapters.etabs_mcp import etabs_mcp_allowlist

    binding = Binding(target=HostTarget(product="ETABS", pid=_PID))
    sent = e.EDIT_BUILDERS["etabs_assign_frame_sections"](
        e.AssignFrameSectionsArgs(model="m", label_ref=e.LabelRef(label="C1", story="S1"), section="C40"),
        etabs_mcp_allowlist().descriptor("etabs_assign_frame_sections"),
        binding,
    )
    assert sent == {"items": [{"label_ref": {"label": "C1", "story": "S1"}, "section": "C40"}]}


class _StubCaller:
    """A `HostCaller` double delegating to one canned async function."""

    def __init__(self, call: Any) -> None:
        self._call = call

    async def call(
        self,
        server: str,
        role: str,
        tool: str,
        arguments: Any,
        effect: CallEffect,
    ) -> Any:
        return await self._call(server, role, tool, arguments, effect)


def _stub_config() -> Any:
    """A minimal `etabs_mcp` server section with the `call` role (no fake process)."""
    from eng_harness.servers import ServersConfig
    from eng_harness.servers._config import RoleConfig, ServerConfig

    section = ServerConfig.model_construct(
        adapter="etabs-mcp",
        host_key="etabs",
        roles={"main": RoleConfig.model_validate({"classes": ["call"], "call_timeout_s": 30})},
    )
    return ServersConfig.model_construct(servers={"etabs_mcp": section})


def test_ledger_failure_is_internal(
    tmp_path: Path,
    store: ResultStore,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """A write whose ledger entry cannot be made durable is `INTERNAL` and nothing is sent."""
    from mcp import types

    from eng_harness.adapters._ledger import WriteLedger
    from eng_harness.adapters.etabs_mcp._errors import EtabsErrorMapper
    from eng_harness.adapters.etabs_mcp._reconcile import EtabsReconciler
    from eng_harness.adapters.etabs_mcp._tools import EtabsToolPort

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
                "kind": "etabs.define_change/1",
                "summary": {},
                "data": {"op_id": "op-1", "dry_run": True, "change_set": {}},
                "warnings": [],
                "provenance": {},
            }
            return types.CallToolResult(content=[types.TextContent(type="text", text=json.dumps(body))])

        def ref(name: str, number: float) -> dict[str, str]:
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

        port = EtabsToolPort(
            binder=_Binder(),
            config=_stub_config(),
            server="etabs_mcp",
            caller=_StubCaller(call),
            store=store,
            ledger=WriteLedger(tmp_path / "blocker" / "run"),
            clock=clock,
            ids=ids,
            check=CHECK,
            errors=EtabsErrorMapper(ids),
            reconciler=EtabsReconciler(),
        )
        args: dict[str, Any] = {
            "model": "m",
            "name": "M9",
            "material_type": "concrete",
            "e_mpa": ref("e_MPa", 30000.0),
            "poisson_ratio": ref("poisson_ratio", 0.2),
            "unit_weight_kn_m3": ref("unit_weight_kN_m3", 25.0),
        }
        reply = await port.call("etabs_define_materials", args, op_id="op-1", model="m")
        assert isinstance(reply, FailureEnvelope), reply
        assert reply.error.code is ErrorCode.INTERNAL

    anyio.run(scenario)


def test_wrong_model_is_a_defect() -> None:
    """A builder given another tool's model raises `TypeError` and names both."""
    from eng_harness.adapters.etabs_mcp import _edits as e
    from eng_harness.adapters.etabs_mcp import etabs_mcp_allowlist

    binding = Binding(target=HostTarget(product="ETABS", pid=_PID))
    with pytest.raises(TypeError, match="etabs_delete_loads builds from DeleteLoadsArgs, not "):
        e.EDIT_BUILDERS["etabs_delete_loads"](
            e.AssignFrameSectionsArgs(model="m", name="F1", section="C40"),
            etabs_mcp_allowlist().descriptor("etabs_delete_loads"),
            binding,
        )


def test_target_needs_a_name() -> None:
    """An assign item with neither a name nor a label reference is `INVALID_ARGUMENT` before anything is sent."""
    from eng_harness.adapters.etabs_mcp import _edits as e
    from eng_harness.adapters.etabs_mcp import etabs_mcp_allowlist

    binding = Binding(target=HostTarget(product="ETABS", pid=_PID))
    descriptor = etabs_mcp_allowlist().descriptor("etabs_assign_frame_sections")
    with pytest.raises(ContractError, match="name or a label_ref"):
        e.EDIT_BUILDERS["etabs_assign_frame_sections"](
            e.AssignFrameSectionsArgs(model="m", section="C40"),
            descriptor,
            binding,
        )
    with pytest.raises(ContractError, match="not both"):
        e.EDIT_BUILDERS["etabs_assign_frame_sections"](
            e.AssignFrameSectionsArgs(
                model="m", name="F1", label_ref=e.LabelRef(label="C1", story="S1"), section="C40"
            ),
            descriptor,
            binding,
        )
