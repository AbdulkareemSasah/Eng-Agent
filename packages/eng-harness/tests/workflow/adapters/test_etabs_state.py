"""ETABS model-state reader, fingerprint and typed materials (plan 0016 T4; spec 0016 AC9, AC11, AC12, §4.5).

Workflow tests drive the synthetic etabs-mcp fake as a real process through ServerManager with a
test-local Popen launcher (no /proc inspector: launch identity is plan 0016 T3's, not this task's).
The adapter imports are inside the tests so a missing module fails the test.
"""

from __future__ import annotations

import contextlib
import json
import re
import subprocess
import sys
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import IO, Any

import anyio
import pytest
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.kinds import NEUTRAL_KINDS

from eng_harness.servers import CallEffect, ServerManager, ServersConfig
from eng_harness.servers._config import BuildPin, RoleConfig, ServerConfig
from eng_harness.servers._launcher import (
    LaunchedProcess,
    LaunchError,
    LaunchSpec,
    ProcessLauncher,
)
from eng_harness.servers._procinfo import ProcessIdentity

_FAKE = Path(__file__).resolve().parents[2] / "fakes" / "etabs_mcp" / "server.py"
_START_REVISION = 7
KINDS = (
    "model.stories/1",
    "model.grid_system/1",
    "model.frame_placements/1",
    "model.area_placements/1",
    "model.sections/1",
    "model.materials/1",
    "model.load_set/1",
    "model.joint_restraints/1",
)


class _DirectProcess:
    """A Popen-backed launched process: pipes without the /proc inspector (this machine has none)."""

    def __init__(self, popen: subprocess.Popen[bytes], stderr: IO[bytes]) -> None:
        """Hold `popen` and its already-open pipes."""
        self._popen = popen
        self.pid: int = popen.pid
        self.started_at: str = "test"
        assert popen.stdin is not None
        assert popen.stdout is not None
        self.stdin: IO[bytes] = popen.stdin
        self.stdout: IO[bytes] = popen.stdout
        self._stderr = stderr

    def wait(self, timeout: float | None) -> int | None:
        """Return the exit code, or None while the process still runs after `timeout` seconds."""
        try:
            return self._popen.wait(timeout)
        except subprocess.TimeoutExpired:
            return None

    def terminate_job(self) -> None:
        """End the process; idempotent."""
        if self._popen.returncode is None:
            with contextlib.suppress(OSError):
                self._popen.terminate()

    def job_members(self) -> list[ProcessIdentity]:
        """No job tracking outside the launched process itself."""
        return []

    def close(self) -> None:
        """Close the pipes and reap the process, ending it when it ignores the closed stdin."""
        for stream in (self._popen.stdin, self._popen.stdout, self._stderr):
            if stream is not None:
                with contextlib.suppress(OSError, ValueError):
                    stream.close()
        try:
            self._popen.wait(timeout=30)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(OSError):
                self._popen.kill()


class _DirectLauncher(ProcessLauncher):
    """A `ProcessLauncher` over bare Popen: the harness session without the /proc inspector."""

    def start(self, spec: LaunchSpec) -> LaunchedProcess:
        """Start `spec` with unbuffered pipes; raise `LaunchError` when it cannot be started."""
        spec.stderr_path.parent.mkdir(parents=True, exist_ok=True)
        stderr = spec.stderr_path.open("ab")
        try:
            popen = subprocess.Popen(  # noqa: S603  # B-693 test only: argv comes from the test's own config
                list(spec.argv),
                env=dict(spec.env),
                cwd=spec.cwd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=stderr,
                bufsize=0,
                start_new_session=True,
            )
        except OSError as exc:
            stderr.close()
            raise LaunchError(f"cannot start {spec.argv[0]}: {exc}") from exc
        return _DirectProcess(popen, stderr)


def _etabs_config(tmp_path: Path, control: Path, seed: Mapping[str, Any]) -> ServersConfig:
    """A ServersConfig with one etabs-mcp server running the synthetic fake.

    Built with `model_construct`, skipping section validation: the build pin is plan 0016 T1's business
    and its key name changes under plan 0017 T1, so these reader tests name no pin key (the T4 task rule).
    """
    control.write_text(json.dumps({"faults": [], "seed": dict(seed)}), encoding="utf-8")
    section = ServerConfig.model_construct(
        adapter="etabs-mcp",
        command=sys.executable,
        args=[
            str(_FAKE),
            "serve",
            "--toolsets",
            "core,read,results,file,define,edit,loads,analysis,tables,host_design",
        ],
        env={"ETABS_MCP_FAKE_CONTROL": str(control)},
        client_grace_s=5,
        max_restarts_per_run=1,
        shutdown_grace_s=5,
        build=BuildPin(),
        host_key="etabs",
        audit_log=False,
        roles={"main": RoleConfig.model_validate({"classes": ["session", "call", "long"], "call_timeout_s": 30})},
    )
    # `model_construct` again: revalidating the section would demand the T1 build pin (see above).
    return ServersConfig.model_construct(servers={"etabs_mcp": section})


def _run(tmp_path: Path, config: ServersConfig, body: Callable[[ServerManager], Awaitable[None]]) -> None:
    """Run `body` with the manager started on a scratch run folder."""

    async def scenario() -> None:
        async with ServerManager(config, tmp_path / "run", launcher=_DirectLauncher()) as manager:
            await body(manager)

    anyio.run(scenario)


async def _read(manager: ServerManager) -> Any:
    """Read the bound model through the T4 reader (imported late so the test fails first)."""
    from eng_harness.adapters.etabs_mcp._state import EtabsStateReader

    async def call(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
        return (await manager.call("etabs_mcp", "main", tool, arguments, effect)).model_dump(by_alias=True)

    return await EtabsStateReader(call=call).read()


async def _raw(manager: ServerManager, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Call a fake tool straight over the harness session (a host-side change, not through the adapter)."""
    result = await manager.call("etabs_mcp", "main", tool, arguments, CallEffect.WRITE)
    assert not result.is_error
    return result.model_dump(by_alias=True)


def _joint(
    name: str, x_mm: float, y_mm: float, z_mm: float, *, restrained: bool = False, story: str = "S1"
) -> dict[str, Any]:
    """A fake seed joint in boundary millimetres with a six-boolean restraint."""
    return {
        "name": name,
        "x_mm": x_mm,
        "y_mm": y_mm,
        "z_mm": z_mm,
        "label": f"P{name}",
        "story": story,
        "restraint": [restrained] * 6,
    }


def _seed_kinds() -> dict[str, Any]:
    """A complete model in the fake: boundary-unit seeds, canonical storage keys elsewhere."""
    return {
        "model_open": True,
        "model_path": "C:\\models\\state.EDB",
        "model_id": "mdl_0001",
        "model_revision": _START_REVISION,
        "dirty": False,
        "locked": False,
        "has_results": False,
        "analysis_current": False,
        "units": "kN_m_C",
        "units_verified": True,
        "stories": [
            {
                "name": "S1",
                "elevation_mm": 0.0,
                "height_mm": 3500.0,
                "is_master": True,
                "similar_to": "",
                "splice_above": False,
                "splice_height_mm": 0.0,
            },
            {
                "name": "S2",
                "elevation_mm": 3500.0,
                "height_mm": 3500.0,
                "is_master": False,
                "similar_to": "S1",
                "splice_above": False,
                "splice_height_mm": 0.0,
            },
            {
                "name": "S3",
                "elevation_mm": 7000.0,
                "height_mm": 3500.0,
                "is_master": False,
                "similar_to": "None",
                "splice_above": False,
                "splice_height_mm": 0.0,
            },
        ],
        "grids": [
            {
                "name": "G1",
                "type": "Cartesian",
                "origin_x_mm": 0.0,
                "origin_y_mm": 0.0,
                "rotation_deg": 0.0,
                "x_lines": [
                    {"id": "A", "axis": "X", "ordinate_mm": 0.0, "visible": True, "bubble_loc": "End"},
                    {"id": "B", "axis": "X", "ordinate_mm": 6000.0, "visible": True, "bubble_loc": "End"},
                ],
                "y_lines": [
                    {"id": "1", "axis": "Y", "ordinate_mm": 0.0, "visible": True, "bubble_loc": "End"},
                    {"id": "2", "axis": "Y", "ordinate_mm": 5000.0, "visible": True, "bubble_loc": "End"},
                ],
                "general_lines_count": 0,
            },
        ],
        "joints": [
            _joint("J1", 0.0, 0.0, 0.0, restrained=True),
            _joint("J2", 6000.0, 0.0, 0.0, restrained=True),
            _joint("J3", 0.0, 0.0, 3500.0),
            _joint("J4", 6000.0, 0.0, 3500.0),
            _joint("J5", 0.0, 5000.0, 3500.0),
            _joint("J6", 6000.0, 5000.0, 3500.0),
        ],
        "frames": [
            {
                "name": "F1",
                "point1": "J1",
                "point2": "J3",
                "section": "C40x40",
                "label": "C1",
                "story": "S1",
                "design_orientation": "Column",
            },
            {
                "name": "F2",
                "point1": "J2",
                "point2": "J4",
                "section": "C40x40",
                "label": "C2",
                "story": "S1",
                "design_orientation": "Column",
            },
            {
                "name": "F3",
                "point1": "J3",
                "point2": "J4",
                "section": "B30x60",
                "label": "B1",
                "story": "S1",
                "design_orientation": "Beam",
            },
            {
                "name": "F4",
                "point1": "J5",
                "point2": "J6",
                "section": "B30x60",
                "label": "B2",
                "story": "S1",
                "design_orientation": "Brace",
            },
            {
                "name": "F5",
                "point1": "J1",
                "point2": "J2",
                "section": "W310",
                "label": "O1",
                "story": "S1",
                "design_orientation": "Other",
            },
        ],
        "areas": [
            {
                "name": "A1",
                "points": ["J3", "J4", "J6", "J5"],
                "section": "S20",
                "label": "S1",
                "story": "S1",
                "design_orientation": "Floor",
            },
        ],
        "frame_sections": [
            {"name": "B30x60", "type": "Rectangular", "material": "C30", "dims_mm": {"d": 600.0, "b": 300.0}},
            {"name": "C40x40", "type": "Rectangular", "material": "C30", "dims_mm": {"d": 400.0, "b": 400.0}},
            {"name": "CIR500", "type": "Circular", "material": "S355", "dims_mm": {"D": 500.0}},
            {"name": "W310", "type": "IBeam", "material": "S355", "dims_mm": {"d": 310.0, "b": 166.0}},
        ],
        "area_sections": [
            {"name": "S20", "type": "Slab", "material": "C30", "thickness_mm": 200.0, "shell_type": "ShellThin"},
            {"name": "W25", "type": "Wall", "material": "C30", "thickness_mm": 250.0, "shell_type": "ShellThin"},
        ],
        "materials": [
            {
                "name": "C30",
                "type": "Concrete",
                "e_MPa": 30000.0,
                "poisson": 0.2,
                "unit_weight_kN_m3": 25.0,
                "fc_MPa": 30.0,
            },
            {
                "name": "S355",
                "type": "Steel",
                "e_MPa": 210000.0,
                "poisson": 0.3,
                "unit_weight_kN_m3": 78.5,
                "fy_MPa": 355.0,
                "fu_MPa": 490.0,
            },
            {
                "name": "RBR500",
                "type": "Rebar",
                "e_MPa": 200000.0,
                "poisson": 0.3,
                "unit_weight_kN_m3": 78.5,
                "fy_MPa": 500.0,
                "fu_MPa": 650.0,
            },
            {"name": "OTH", "type": "Other", "e_MPa": 1000.0, "poisson": 0.1, "unit_weight_kN_m3": 10.0},
        ],
        "load_patterns": [
            {"name": "Dead", "type": "Dead", "self_weight": 1.0},
            {"name": "Live", "type": "Live", "self_weight": 0.0},
            {"name": "EQX", "type": "Quake", "self_weight": 0.0},
            {"name": "Wind", "type": "Wind", "self_weight": 0.0},
            {"name": "Snow", "type": "Snow", "self_weight": 0.0},
        ],
        "load_cases": [
            {"name": "Dead", "type": "LinearStatic"},
            {"name": "Modal", "type": "ModalEigen"},
        ],
        "load_combos": [
            {
                "name": "ULS",
                "type": "linear_add",
                "items": [
                    {"kind": "case", "name": "Dead", "factor": 1.2},
                    {"kind": "case", "name": "Live", "factor": 1.6},
                ],
            },
            {
                "name": "EQ1",
                "type": "envelope",
                "items": [
                    {"kind": "case", "name": "Dead", "factor": 1.2},
                    {"kind": "case", "name": "EQX", "factor": 1.0},
                ],
            },
            {"name": "ABS", "type": "absolute_add", "items": [{"kind": "case", "name": "Live", "factor": 2.0}]},
            {"name": "C3", "type": "srss", "items": [{"kind": "combo", "name": "ULS", "factor": 1.0}]},
        ],
        "assigned_loads": [
            {
                "object_type": "frame",
                "object_name": "F3",
                "load_pattern": "Dead",
                "direction": "Gravity",
                "values": [12.5, 12.5],
                "units": "kN_m",
                "load_kind": "distributed",
            },
            {
                "object_type": "frame",
                "object_name": "F4",
                "load_pattern": "Live",
                "direction": "Global X",
                "values": [3.0, 3.0],
                "units": "kN_m",
                "load_kind": "distributed",
            },
            {
                "object_type": "area",
                "object_name": "A1",
                "load_pattern": "Live",
                "direction": "Gravity",
                "values": [6.0],
                "units": "kPa",
                "load_kind": "uniform",
            },
            {
                "object_type": "point",
                "object_name": "J3",
                "load_pattern": "Dead",
                "direction": "Global",
                "values": [0.0, 0.0, -25.0, 0.0, 0.0, 0.0],
                "units": "kN, kNm",
                "load_kind": "force",
            },
        ],
    }


def test_kinds_and_fingerprint(tmp_path: Path) -> None:
    """AC11: the eight kinds and the status validate; one state reads twice equal; a host edit changes it."""
    control = tmp_path / "control.json"
    config = _etabs_config(tmp_path, control, _seed_kinds())

    async def body(manager: ServerManager) -> None:
        first = await _read(manager)
        assert await _read(manager) == first
        assert re.fullmatch("[0-9a-f]{64}", first.fingerprint)
        assert sorted(first.payloads) == sorted(KINDS)
        for kind in KINDS:
            NEUTRAL_KINDS[kind].model_validate(first.payloads[kind].model_dump(mode="json"))

        stories = first.payloads["model.stories/1"].model_dump(mode="json")
        assert stories["base_elevation_mm"] == -3500.0  # lowest story: elevation 0 minus height 3500
        assert [(s["name"], s["similar_to"]) for s in stories["stories"]] == [
            ("S1", None),
            ("S2", "S1"),
            ("S3", None),  # the host's null spelling "None" maps to no similar story
        ]
        assert [s["elevation_mm"] for s in stories["stories"]] == [0.0, 3500.0, 7000.0]

        grids = first.payloads["model.grid_system/1"].model_dump(mode="json")
        assert [g["name"] for g in grids["systems"]] == ["G1"]
        assert grids["systems"][0]["lines"][0] == {"id": "A", "axis": "x", "coordinate_mm": 0.0, "visible": True}

        frames = {
            row["id"]: row for row in first.payloads["model.frame_placements/1"].model_dump(mode="json")["frames"]
        }
        assert [(name, frames[name]["kind"]) for name in sorted(frames)] == [
            ("F1", "column"),
            ("F2", "column"),
            ("F3", "beam"),
            ("F4", "brace"),
            ("F5", "other"),
        ]
        assert frames["F1"]["i_joint"] == "J1"
        assert frames["F1"]["j_joint"] == "J3"
        assert frames["F1"]["i"] == {"x_mm": 0.0, "y_mm": 0.0, "z_mm": 0.0}
        assert frames["F1"]["j"] == {"x_mm": 0.0, "y_mm": 0.0, "z_mm": 3500.0}
        assert frames["F1"]["rotation_deg"] == 0.0
        assert frames["F5"]["section"] == "W310"

        sections = first.payloads["model.sections/1"].model_dump(mode="json")
        frame_sections = {row["name"]: row for row in sections["frame_sections"]}
        assert frame_sections["B30x60"]["shape"] == {"type": "rectangular", "b_mm": 300.0, "h_mm": 600.0}
        assert frame_sections["CIR500"]["shape"] == {"type": "circular", "D_mm": 500.0}
        assert frame_sections["W310"]["shape"] == {"type": "other", "host_shape": "IBeam"}
        assert {row["name"]: row["thickness_mm"] for row in sections["area_sections"]} == {
            "S20": 200.0,
            "W25": 250.0,
        }

        materials = {
            row["name"]: row for row in first.payloads["model.materials/1"].model_dump(mode="json")["materials"]
        }
        assert materials["C30"]["fc_MPa"] == 30.0
        assert materials["C30"]["gamma_kN_m3"] == 25.0
        assert (materials["S355"]["fy_MPa"], materials["S355"]["fu_MPa"]) == (355.0, 490.0)
        assert materials["RBR500"]["type"] == "rebar"
        assert materials["OTH"]["type"] == "other"

        loads = first.payloads["model.load_set/1"].model_dump(mode="json")
        assert {row["name"]: row["type"] for row in loads["patterns"]} == {
            "Dead": "dead",
            "Live": "live",
            "EQX": "seismic",
            "Wind": "wind",
            "Snow": "snow",
        }
        combos = {row["name"]: row for row in loads["combinations"]}
        assert combos["ULS"]["type"] == "linear_add"
        assert combos["C3"]["items"] == [
            {"case": {"case": "ULS", "case_type": "load_combination", "step": None}, "scale_ratio": 1.0}
        ]
        assert loads["frame_loads"] == [
            {"frame": "F3", "pattern": "Dead", "direction": "gravity", "w_kN_m": 12.5},
            {"frame": "F4", "pattern": "Live", "direction": "global_x", "w_kN_m": 3.0},
        ]
        # Joint loads have no neutral field, so only the frame and area loads map.
        assert loads["area_loads"] == [{"area": "A1", "pattern": "Live", "direction": "gravity", "q_kPa": 6.0}]

        joints = {
            row["joint"]: row for row in first.payloads["model.joint_restraints/1"].model_dump(mode="json")["joints"]
        }
        assert len(joints) == 6
        assert [joints["J1"][axis] for axis in ("ux", "uy", "uz", "rx", "ry", "rz")] == [True] * 6
        assert [joints["J3"][axis] for axis in ("ux", "uy", "uz", "rx", "ry", "rz")] == [False] * 6

        assert first.status.model_id == "mdl_0001"
        assert first.status.model_revision == _START_REVISION
        assert first.status.file_name == "state.EDB"
        assert first.status.program_version == "22.0.0"
        assert first.status.object_counts["stories"] == 3

        await _raw(
            manager,
            "etabs_define_materials",
            {
                "op_id": "op-state-1",
                "items": [
                    {
                        # Full strength fields: a steel row without fy/fu is an R-1 omission and stays out (AC12).
                        "name": "NEW",
                        "material_type": "Steel",
                        "e_MPa": 210000.0,
                        "poisson_ratio": 0.3,
                        "unit_weight_kN_m3": 78.5,
                        "fy_MPa": 355.0,
                        "fu_MPa": 490.0,
                    }
                ],
            },
        )
        second = await _read(manager)
        assert second.fingerprint != first.fingerprint
        assert "NEW" in {
            row["name"] for row in second.payloads["model.materials/1"].model_dump(mode="json")["materials"]
        }
        assert await _read(manager) == second

    _run(tmp_path, config, body)


def test_status_identity_and_revision(tmp_path: Path) -> None:
    """AC9: the status carries the server identity and revision; the revision is the server's counter."""
    control = tmp_path / "control.json"
    seed = {
        "model_open": True,
        "model_path": "C:\\models\\rev.EDB",
        "model_id": "mdl_0007",
        "model_revision": 41,
        "dirty": True,
        "locked": True,
        "has_results": True,
        "analysis_current": True,
        "units": "kN_m_C",
        # Verified: every write needs it, and the revision bump below writes twice.
        "units_verified": True,
        # One positive-height story: the reader maps every list, and the default Base story has height zero.
        "stories": [
            {
                "name": "S1",
                "elevation_mm": 0.0,
                "height_mm": 3500.0,
                "is_master": True,
                "similar_to": "",
                "splice_above": False,
                "splice_height_mm": 0.0,
            }
        ],
    }
    config = _etabs_config(tmp_path, control, seed)

    async def body(manager: ServerManager) -> None:
        first = await _read(manager)
        assert first.status.model_id == "mdl_0007"
        assert first.status.model_revision == 41
        assert first.status.dirty is True
        assert first.status.locked is True
        assert first.status.analysis_current is True
        assert first.status.units_verified is True
        assert first.status.units == "kN_m_C"
        assert first.status.file_name == "rev.EDB"
        assert first.status.program_version == "22.0.0"

        # The model is locked: unlock first (the only unlock path), then define.
        # Each write bumps the server counter by one, so the revision grows by two.
        await _raw(manager, "etabs_delete_analysis_results", {"op_id": "op-status-0", "confirm": True})
        await _raw(
            manager,
            "etabs_define_materials",
            {
                "op_id": "op-status-1",
                "items": [
                    {
                        "name": "REV",
                        "material_type": "Steel",
                        "e_MPa": 210000.0,
                        "poisson_ratio": 0.3,
                        "unit_weight_kN_m3": 78.5,
                        "fy_MPa": 355.0,
                        "fu_MPa": 490.0,
                    }
                ],
            },
        )
        second = await _read(manager)
        assert second.status.model_id == "mdl_0007"
        assert second.status.model_revision == first.status.model_revision + 2
        assert second.status.locked is False
        assert second.status.analysis_current is False

    _run(tmp_path, config, body)


def test_status_unverified_units(tmp_path: Path) -> None:
    """AC9: the status reports an unverified unit state as read, with no write attempted."""
    control = tmp_path / "control.json"
    seed = _seed_kinds()
    seed["units_verified"] = False
    config = _etabs_config(tmp_path, control, seed)

    async def body(manager: ServerManager) -> None:
        first = await _read(manager)
        assert first.status.units_verified is False
        assert first.status.units == "kN_m_C"

    _run(tmp_path, config, body)


def test_missing_and_omitted_fields(tmp_path: Path) -> None:
    """AC12: a row the mapping requires is UNEXPECTED_REPLY; R-1 omissions and unmapped grids are info issues."""
    control = tmp_path / "control.json"

    ghost_section = _seed_kinds()
    ghost_section["frames"] = [
        *ghost_section["frames"],
        {
            "name": "F9",
            "point1": "J1",
            "point2": "J3",
            "section": "Ghost",
            "label": "G9",
            "story": "S1",
            "design_orientation": "Beam",
        },
    ]

    async def ghost_body(manager: ServerManager) -> None:
        with pytest.raises(ContractError) as caught:
            await _read(manager)
        assert caught.value.detail.code is ErrorCode.HOST_ERROR

    _run(tmp_path, _etabs_config(tmp_path, control, ghost_section), ghost_body)

    ghost_joint = _seed_kinds()
    ghost_joint["frames"] = [
        *ghost_joint["frames"],
        {
            "name": "F9",
            "point1": "NoJoint",
            "point2": "J3",
            "section": "C40x40",
            "label": "G9",
            "story": "S1",
            "design_orientation": "Beam",
        },
    ]

    async def joint_body(manager: ServerManager) -> None:
        with pytest.raises(ContractError) as caught:
            await _read(manager)
        assert caught.value.detail.code is ErrorCode.HOST_ERROR

    _run(tmp_path, _etabs_config(tmp_path, control, ghost_joint), joint_body)

    zero_height = _seed_kinds()
    zero_height["stories"] = [
        {**row, "height_mm": 0.0} if row["name"] == "S1" else row for row in zero_height["stories"]
    ]

    async def height_body(manager: ServerManager) -> None:
        with pytest.raises(ContractError) as caught:
            await _read(manager)
        assert caught.value.detail.code is ErrorCode.HOST_ERROR

    _run(tmp_path, _etabs_config(tmp_path, control, zero_height), height_body)

    omitted = _seed_kinds()
    omitted["materials"] = [row for row in omitted["materials"] if row["name"] != "S355"] + [
        {"name": "S355", "type": "Steel", "e_MPa": 210000.0, "poisson": 0.3, "unit_weight_kN_m3": 78.5}
    ]
    omitted["grids"] = [
        *omitted["grids"],
        {
            "name": "G2",
            "type": "Cylindrical",
            "origin_x_mm": 0.0,
            "origin_y_mm": 0.0,
            "rotation_deg": 0.0,
            "x_lines": [],
            "y_lines": [],
            "general_lines_count": 3,
        },
    ]
    omitted["assigned_loads"] = [
        *omitted["assigned_loads"],
        {
            "object_type": "frame",
            "object_name": "F3",
            "load_pattern": "Live",
            "direction": "Gravity",
            "values": [5.0, 9.0],
            "units": "kN_m",
            "load_kind": "distributed",
        },
        {
            "object_type": "area",
            "object_name": "A1",
            "load_pattern": "Dead",
            "direction": "Gravity",
            "values": [],
            "units": "kPa",
            "load_kind": "uniform",
        },
    ]

    async def omitted_body(manager: ServerManager) -> None:
        read = await _read(manager)
        assert "S355" not in {
            row["name"] for row in read.payloads["model.materials/1"].model_dump(mode="json")["materials"]
        }
        assert [row["name"] for row in read.payloads["model.grid_system/1"].model_dump(mode="json")["systems"]] == [
            "G1"
        ]
        assert [(issue.code, issue.subject.id) for issue in read.issues] == [
            ("GRID_TYPE_SKIPPED", "G2"),
            ("MATERIAL_VALUE_OMITTED", "S355"),
            ("FRAME_LOAD_NOT_UNIFORM", "F3"),
            ("AREA_LOAD_NOT_UNIFORM", "A1"),
        ]
        assert [row["pattern"] for row in read.payloads["model.load_set/1"].model_dump(mode="json")["frame_loads"]] == [
            "Dead",
            "Live",
        ]

    _run(tmp_path, _etabs_config(tmp_path, control, omitted), omitted_body)


def test_load_direction_spellings() -> None:
    """Every documented read-path direction maps; a projected one is UNEXPECTED_REPLY, never guessed."""
    from eng_contract.kinds.model import LoadDirection

    from eng_harness.adapters.etabs_mcp._replies import load_set

    patterns = [{"name": "Dead", "type": "Dead", "self_weight": 1.0}]

    def frame_load(direction: str) -> dict[str, Any]:
        return {
            "object_type": "frame",
            "object_name": "F1",
            "load_pattern": "Dead",
            "direction": direction,
            "values": [1.0, 1.0],
            "units": "kN_m",
        }

    for direction, expected in [
        ("Gravity", LoadDirection.GRAVITY),
        ("Global X", LoadDirection.GLOBAL_X),
        ("Global Y", LoadDirection.GLOBAL_Y),
        ("Global Z", LoadDirection.GLOBAL_Z),
        ("Local 1", LoadDirection.LOCAL_1),
        ("Local 2", LoadDirection.LOCAL_2),
        ("Local 3", LoadDirection.LOCAL_3),
    ]:
        got, issues = load_set(patterns, [], {"point": [], "frame": [frame_load(direction)], "area": []})
        assert got.model_dump(mode="json")["frame_loads"] == [
            {"frame": "F1", "pattern": "Dead", "direction": expected.value, "w_kN_m": 1.0}
        ]
        assert issues == []

    with pytest.raises(ContractError) as caught:
        load_set(patterns, [], {"point": [], "frame": [frame_load("Projected Gravity")], "area": []})
    assert caught.value.detail.code is ErrorCode.HOST_ERROR


def test_truncated_empty_page_is_unexpected() -> None:
    """A truncated list that returns no rows is UNEXPECTED_REPLY (the pager makes no progress)."""
    from eng_harness.adapters.etabs_mcp._state import EtabsStateReader

    def envelope(data: dict[str, Any], summary: dict[str, Any]) -> dict[str, Any]:
        body = {
            "ok": True,
            "kind": "etabs.stories/1",
            "summary": summary,
            "data": data,
            "complete": True,
            "warnings": [],
            "provenance": {},
        }
        text = json.dumps(body)
        return {"content": [{"type": "text", "text": text}], "structuredContent": body, "isError": False}

    async def call(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
        del arguments, effect
        if tool == "etabs_get_model_status":
            return envelope(
                {
                    "model_open": True,
                    "model_path": None,
                    "model_id": None,
                    "model_revision": 0,
                    "dirty": False,
                    "locked": False,
                    "analysis_current": False,
                    "units_verified": True,
                    "units": "kN_m_C",
                    "object_counts": {},
                    "program": "ETABS",
                    "version": "22.0.0",
                },
                {"model_revision": 0},
            )
        return envelope({"items": []}, {"count": 0, "offset": 0, "limit": 5000, "total": 1, "truncated": True})

    async def body() -> None:
        with pytest.raises(ContractError) as caught:
            await EtabsStateReader(call=call).read()
        assert caught.value.detail.code is ErrorCode.HOST_ERROR

    anyio.run(body)


def test_section_unmappable_shape_is_unexpected() -> None:
    """A frame section whose host type is not a string is UNEXPECTED_REPLY, never guessed."""
    from eng_harness.adapters.etabs_mcp._replies import sections

    with pytest.raises(ContractError) as caught:
        sections(
            [{"name": "X", "material": "C30", "type": 5, "dims_mm": {"b": 400.0, "d": 400.0}}],
            [],
            [],
        )
    assert caught.value.detail.code is ErrorCode.HOST_ERROR


def test_paging_reads_to_the_end(tmp_path: Path) -> None:
    """The reader pages past the 5000-row server cap, so no 2000-row truncation rule applies (spec §4.5 Q2)."""
    control = tmp_path / "control.json"
    seed = {
        "model_open": True,
        "model_path": "C:\\models\\paged.EDB",
        "model_id": "mdl_page",
        "model_revision": 0,
        "units": "kN_m_C",
        "units_verified": True,
        # No frames or areas: the defaults name joints this seed replaces, and empty lists skip the detail reads.
        "frames": [],
        "areas": [],
        "stories": [
            {
                "name": "S1",
                "elevation_mm": 0.0,
                "height_mm": 3500.0,
                "is_master": True,
                "similar_to": "",
                "splice_above": False,
                "splice_height_mm": 0.0,
            }
        ],
        "joints": [
            {
                "name": f"J{n:04d}",
                "x_mm": float(n),
                "y_mm": 0.0,
                "z_mm": 0.0,
                "label": "",
                "story": "",
                "restraint": [False] * 6,
            }
            for n in range(5005)
        ],
    }
    config = _etabs_config(tmp_path, control, seed)

    async def body(manager: ServerManager) -> None:
        first = await _read(manager)
        joints = first.payloads["model.joint_restraints/1"].model_dump(mode="json")["joints"]
        assert len(joints) == 5005
        assert await _read(manager) == first

    _run(tmp_path, config, body)
