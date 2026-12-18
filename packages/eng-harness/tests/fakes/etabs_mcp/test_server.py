"""Behaviors of the synthetic etabs-mcp fake server (spec 0016 section 4.9), run as a real process."""

import asyncio
import json
import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

SERVER = Path(__file__).resolve().parent / "server.py"


class Rpc:
    """Newline-delimited JSON-RPC over the fake's stdio, driven from a private event loop."""

    def __init__(self, control: Path, *, include_unverified: bool = True) -> None:
        self.loop = asyncio.new_event_loop()
        env = {**os.environ, "ETABS_MCP_FAKE_CONTROL": str(control)}
        extra = ["--include-unverified"] if include_unverified else []
        self.proc = self.loop.run_until_complete(
            asyncio.create_subprocess_exec(
                sys.executable,
                str(SERVER),
                *extra,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                env=env,
                limit=2**20,  # the 75-tool list is one long line
            )
        )
        self._id = 0
        self.request(
            "initialize",
            {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}},
        )
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def send(self, message: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write((json.dumps(message) + "\n").encode())
        self.loop.run_until_complete(self.proc.stdin.drain())

    def readline(self) -> str:
        assert self.proc.stdout is not None
        return self.loop.run_until_complete(asyncio.wait_for(self.proc.stdout.readline(), 30)).decode()

    def wait(self) -> int:
        return self.loop.run_until_complete(asyncio.wait_for(self.proc.wait(), 10))

    def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self._id += 1
        self.send({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params})
        line = self.readline()
        assert line, "the fake closed its output"
        reply = json.loads(line)
        assert reply["id"] == self._id
        result = reply["result"]
        assert isinstance(result, dict)
        return result

    def call(self, tool: str, /, **arguments: Any) -> tuple[bool, dict[str, Any]]:
        result = self.request("tools/call", {"name": tool, "arguments": arguments})
        assert result.get("structuredContent") == json.loads(result["content"][0]["text"])
        blocks = result["content"]
        assert len(blocks) == 1
        assert blocks[0]["type"] == "text"
        body = json.loads(blocks[0]["text"])
        return bool(result.get("isError")), body

    def close(self) -> None:
        assert self.proc.stdin is not None
        if not self.proc.stdin.is_closing():
            self.proc.stdin.close()
        self.wait()
        self.loop.close()


@pytest.fixture
def control(tmp_path: Path) -> Path:
    path = tmp_path / "control.json"
    path.write_text(json.dumps({"faults": [], "seed": {}}))
    return path


@pytest.fixture
def rpc(control: Path) -> Iterator[Rpc]:
    client = Rpc(control)
    yield client
    client.close()


@pytest.fixture
def model_file(tmp_path: Path) -> Path:
    path = tmp_path / "model.EDB"
    path.write_bytes(b"synthetic model")
    return path


def _fault(control: Path, fault: str, **extra: Any) -> None:
    data = json.loads(control.read_text())
    data.setdefault("faults", []).append({"fault": fault, **extra})
    control.write_text(json.dumps(data))


def _open(rpc: Rpc, path: Path) -> dict[str, Any]:
    error, body = rpc.call("etabs_open_model", path=str(path))
    assert not error
    assert body["ok"] is True
    return body


def test_tool_list_equals_schemas(rpc: Rpc) -> None:
    schemas = json.loads((SERVER.parent / "schemas.json").read_text())
    listed = rpc.request("tools/list", {})["tools"]
    assert {t["name"]: t["inputSchema"] for t in listed} == {t["name"]: t["input_schema"] for t in schemas["tools"]}


def test_tool_list_without_include_unverified_is_core_only(control: Path) -> None:
    """Lane 9: the real server lists only `verified` tools without the flag (none at the pin), so its
    tools/list is the four core tools; the fake answers the same way."""
    client = Rpc(control, include_unverified=False)
    try:
        listed = client.request("tools/list", {})["tools"]
        assert {t["name"] for t in listed} == {
            "etabs_check_model",
            "etabs_get_model_status",
            "etabs_get_server_info",
            "etabs_reconcile_operation",
        }
    finally:
        client.close()


def test_unknown_tool_is_invalid_argument(rpc: Rpc) -> None:
    error, body = rpc.call("etabs_no_such_tool")
    assert error
    assert body["ok"] is False
    assert body["error"]["code"] == "INVALID_ARGUMENT"
    assert body["error"]["retryable"] is False


def test_target_argument_refused(rpc: Rpc) -> None:
    error, body = rpc.call("etabs_list_frames", target={"product": "ETABS", "pid": 4242})
    assert error
    assert body["error"]["code"] == "INVALID_ARGUMENT"
    assert "target" in str(body["error"].get("hint", ""))


def test_success_envelope_shape(rpc: Rpc, model_file: Path) -> None:
    body = _open(rpc, model_file)
    assert body["kind"] == "etabs.file_change/1"
    assert set(body) >= {"ok", "kind", "summary", "data", "complete", "warnings", "provenance"}
    host = body["provenance"]["host"]
    assert (host["program"], host["version"], host["pid"]) == ("ETABS", "22.0.0", 4242)
    assert host["model_path"] == str(model_file)
    assert host["model_id"].startswith("mdl_fake")
    assert host["model_revision"] == 0
    assert body["provenance"]["tool"] == "etabs-mcp/etabs_open_model"
    status = rpc.call("etabs_get_model_status")[1]
    assert status["data"]["model_id"] == host["model_id"]
    assert status["summary"]["model_id"] == host["model_id"]


def test_failure_envelope_shape(rpc: Rpc) -> None:
    error, body = rpc.call("etabs_list_frames")
    assert error
    assert body["ok"] is False
    assert set(body["error"]) >= {"code", "message", "retryable"}
    assert body["error"]["code"] == "PRECONDITION_FAILED"
    assert body["error"]["precondition"] == "model_open"
    assert body["error"]["retryable"] is False


def test_offset_limit_validated(rpc: Rpc, model_file: Path) -> None:
    _open(rpc, model_file)
    error, body = rpc.call("etabs_list_joints", limit=0)
    assert error
    assert body["error"]["code"] == "OUT_OF_RANGE"
    error, body = rpc.call("etabs_list_joints", limit=5001)
    assert error
    assert body["error"]["code"] == "LIMIT_EXCEEDED"


def test_paging(rpc: Rpc, model_file: Path) -> None:
    _open(rpc, model_file)
    body = rpc.call("etabs_list_joints", limit=2)[1]
    assert body["summary"] == {"count": 2, "offset": 0, "limit": 2, "total": 6, "truncated": True}
    assert [j["name"] for j in body["data"]["items"]] == ["1", "2"]
    second = rpc.call("etabs_list_joints", limit=10, offset=4)[1]
    assert [j["name"] for j in second["data"]["items"]] == ["5", "6"]
    assert second["summary"]["truncated"] is False


def test_joint_coordinates_converted(rpc: Rpc, model_file: Path) -> None:
    _open(rpc, model_file)
    body = rpc.call("etabs_list_joints", name_prefix="1")[1]
    assert body["data"]["items"] == [
        {"name": "1", "label": "P1", "story": "Base", "x_mm": 0.0, "y_mm": 0.0, "z_mm": 0.0, "restraint": [True] * 6}
    ]


def test_story_and_grid_shapes(rpc: Rpc, model_file: Path) -> None:
    _open(rpc, model_file)
    stories = rpc.call("etabs_list_stories")[1]["data"]["items"]
    assert stories[1] == {
        "name": "Story1",
        "elevation_mm": 3500.0,
        "height_mm": 3500.0,
        "is_master": True,
        "similar_to": "None",
        "splice_above": False,
        "splice_height_mm": 0.0,
    }
    grids = rpc.call("etabs_list_grids")[1]["data"]["items"]
    assert grids[0]["name"] == "G1"
    assert grids[0]["origin_x_mm"] == 0.0
    assert grids[0]["x_lines"][1] == {
        "id": "B",
        "axis": "X",
        "ordinate_mm": 6000.0,
        "visible": True,
        "bubble_loc": "End",
    }
    assert grids[0]["general_lines_count"] == 0


def _run(rpc: Rpc, model_file: Path) -> None:
    error, body = rpc.call("etabs_run_analysis", confirm_save=True)
    assert not error
    assert body["data"]["saved_to"] == str(model_file)
    assert body["data"]["cases"]
    assert all(row["status_code"] == 4 for row in body["data"]["cases"])


def test_model_locked_after_analysis(rpc: Rpc, model_file: Path) -> None:
    _open(rpc, model_file)
    assert not rpc.call(
        "etabs_define_materials",
        op_id="m1",
        items=[
            {
                "name": "C40",
                "material_type": "Concrete",
                "e_MPa": 30000.0,
                "poisson_ratio": 0.2,
                "unit_weight_kN_m3": 25.0,
                "thermal_expansion": 0.00001,
                "fc_MPa": 40.0,
                "is_lightweight": False,
                "fcs_factor": 1.0,
                "ss_type": "parametric_mander",
                "sshys_type": "concrete",
                "strain_at_fc_ratio": 0.002,
                "strain_ultimate_ratio": 0.0038,
                "friction_angle_deg": 30.0,
            }
        ],
    )[0]
    _run(rpc, model_file)
    assert rpc.call("etabs_get_model_status")[1]["data"]["locked"] is True
    error, body = rpc.call(
        "etabs_define_materials",
        op_id="m2",
        items=[
            {
                "name": "C45",
                "material_type": "Concrete",
                "e_MPa": 30000.0,
                "poisson_ratio": 0.2,
                "unit_weight_kN_m3": 25.0,
                "thermal_expansion": 0.00001,
                "fc_MPa": 45.0,
                "is_lightweight": False,
                "fcs_factor": 1.0,
                "ss_type": "parametric_mander",
                "sshys_type": "concrete",
                "strain_at_fc_ratio": 0.002,
                "strain_ultimate_ratio": 0.0038,
                "friction_angle_deg": 30.0,
            }
        ],
    )
    assert error
    assert body["error"]["code"] == "PRECONDITION_FAILED"
    assert body["error"]["precondition"] == "model_unlocked"
    # Saving, re-running and deleting results stay available while locked.
    assert not rpc.call("etabs_save_model", op_id="s1", confirm=True)[0]
    _run(rpc, model_file)
    assert not rpc.call("etabs_run_design", kind="steel", op_id="d1")[0]
    assert not rpc.call("etabs_delete_analysis_results", op_id="u1", confirm=True)[0]
    assert rpc.call("etabs_get_model_status")[1]["data"]["locked"] is False
    assert not rpc.call(
        "etabs_define_materials",
        op_id="m2",
        items=[
            {
                "name": "C45",
                "material_type": "Concrete",
                "e_MPa": 30000.0,
                "poisson_ratio": 0.2,
                "unit_weight_kN_m3": 25.0,
                "thermal_expansion": 0.00001,
                "fc_MPa": 45.0,
                "is_lightweight": False,
                "fcs_factor": 1.0,
                "ss_type": "parametric_mander",
                "sshys_type": "concrete",
                "strain_at_fc_ratio": 0.002,
                "strain_ultimate_ratio": 0.0038,
                "friction_angle_deg": 30.0,
            }
        ],
    )[0]


def test_host_owned_in_attach_mode(tmp_path: Path, model_file: Path) -> None:
    other = tmp_path / "other.EDB"
    other.write_bytes(b"other model")
    control = tmp_path / "control.json"
    control.write_text(json.dumps({"attached": True, "faults": [], "seed": {}}))
    client = Rpc(control)
    try:
        _open(client, model_file)
        error, body = client.call("etabs_open_model", path=str(other))
        assert error
        assert body["error"]["code"] == "PRECONDITION_FAILED"
        assert body["error"]["precondition"] == "host_owned"
    finally:
        client.close()


def test_attach_mode_opens_without_a_model(tmp_path: Path, model_file: Path) -> None:
    control = tmp_path / "control.json"
    control.write_text(json.dumps({"attached": True, "faults": [], "seed": {}}))
    client = Rpc(control)
    try:
        _open(client, model_file)
    finally:
        client.close()


def test_not_supported_frame_shape(rpc: Rpc, model_file: Path) -> None:
    _open(rpc, model_file)
    error, body = rpc.call(
        "etabs_define_frame_sections", op_id="fs1", items=[{"name": "IPE300", "shape": "I", "material": "S355"}]
    )
    assert error
    assert body["error"]["code"] == "NOT_SUPPORTED_BY_VERSION"
    error, body = rpc.call(
        "etabs_define_area_sections",
        op_id="as1",
        items=[
            {"name": "D1", "section_kind": "Deck", "material": "C30", "thickness_mm": 100.0, "shell_type": "ShellThin"}
        ],
    )
    assert error
    assert body["error"]["code"] == "NOT_SUPPORTED_BY_VERSION"


def test_invalid_frame_shape_dimensions(rpc: Rpc, model_file: Path) -> None:
    _open(rpc, model_file)
    error, body = rpc.call(
        "etabs_define_frame_sections",
        op_id="fs1",
        items=[{"name": "B1", "shape": "Rectangular", "material": "C30", "d_mm": 600.0}],
    )
    assert error
    assert body["error"]["code"] == "INVALID_ARGUMENT"


def test_r1_omission_warns(tmp_path: Path, model_file: Path) -> None:
    seed = {"materials": [{"name": "C30", "type": "Concrete", "poisson": 0.2}]}
    control = tmp_path / "control.json"
    control.write_text(json.dumps({"faults": [], "seed": seed}))
    client = Rpc(control)
    try:
        _open(client, model_file)
        error, body = client.call("etabs_list_materials")
        assert not error
        assert body["data"]["items"] == [{"name": "C30", "type": "Concrete", "poisson": 0.2}]
        assert len(body["warnings"]) == 1
        assert body["warnings"][0]["code"] == "HOST_WARNING"
    finally:
        client.close()


def test_material_round_trip(rpc: Rpc, model_file: Path) -> None:
    _open(rpc, model_file)
    assert not rpc.call(
        "etabs_define_materials",
        op_id="m1",
        items=[
            {
                "name": "S460",
                "material_type": "Steel",
                "e_MPa": 210000.0,
                "poisson_ratio": 0.3,
                "unit_weight_kN_m3": 78.5,
                "thermal_expansion": 0.00001,
                "fy_MPa": 460.0,
                "fu_MPa": 540.0,
                "efy_MPa": 550.0,
                "efu_MPa": 715.0,
                "ss_type": "parametric_simple",
                "sshys_type": "isotropic",
                "strain_hardening_ratio": 0.01,
                "strain_at_max_stress_ratio": 0.02,
                "strain_rupture_ratio": 0.1,
            }
        ],
    )[0]
    body = rpc.call("etabs_list_materials", name_prefix="S460")[1]
    assert body["data"]["items"] == [
        {
            "name": "S460",
            "type": "Steel",
            "e_MPa": 210000.0,
            "poisson": 0.3,
            "unit_weight_kN_m3": 78.5,
            "fy_MPa": 460.0,
            "fu_MPa": 540.0,
        }
    ]
    assert body["warnings"] == []


def test_define_materials_requires_explicit_values(rpc: Rpc, model_file: Path) -> None:
    """Lane 9: the real server's N-1 rule refuses a material missing a per-type explicit value,
    naming the first missing field, and never invents it (concrete and steel and thermal)."""
    _open(rpc, model_file)
    concrete = {
        "name": "N1",
        "material_type": "Concrete",
        "e_MPa": 30000.0,
        "poisson_ratio": 0.2,
        "unit_weight_kN_m3": 25.0,
        "thermal_expansion": 0.00001,
        "fc_MPa": 40.0,
    }
    error, body = rpc.call("etabs_define_materials", op_id="n1", items=[concrete])
    assert error
    assert body["error"]["code"] == "INVALID_ARGUMENT"
    assert "'is_lightweight'" in body["error"]["message"]
    steel = {
        "name": "N2",
        "material_type": "Steel",
        "e_MPa": 210000.0,
        "poisson_ratio": 0.3,
        "unit_weight_kN_m3": 78.5,
        "fy_MPa": 355.0,
        "fu_MPa": 490.0,
        "thermal_expansion": 0.000012,
    }
    error, body = rpc.call("etabs_define_materials", op_id="n2", items=[steel])
    assert error
    assert body["error"]["code"] == "INVALID_ARGUMENT"
    assert "'efy_MPa'" in body["error"]["message"]
    other = {
        "name": "N3",
        "material_type": "Other",
        "e_MPa": 1000.0,
        "poisson_ratio": 0.2,
        "unit_weight_kN_m3": 10.0,
    }
    error, body = rpc.call("etabs_define_materials", op_id="n3", items=[other])
    assert error
    assert body["error"]["code"] == "INVALID_ARGUMENT"
    assert "'thermal_expansion'" in body["error"]["message"]


def test_timeout_before_apply_changes_nothing(rpc: Rpc, control: Path, model_file: Path) -> None:
    _open(rpc, model_file)
    _fault(control, "timeout_before_apply", tool="etabs_define_materials")
    error, body = rpc.call(
        "etabs_define_materials",
        op_id="m1",
        items=[
            {
                "name": "C40",
                "material_type": "Concrete",
                "e_MPa": 30000.0,
                "poisson_ratio": 0.2,
                "unit_weight_kN_m3": 25.0,
                "thermal_expansion": 0.00001,
                "fc_MPa": 40.0,
                "is_lightweight": False,
                "fcs_factor": 1.0,
                "ss_type": "parametric_mander",
                "sshys_type": "concrete",
                "strain_at_fc_ratio": 0.002,
                "strain_ultimate_ratio": 0.0038,
                "friction_angle_deg": 30.0,
            }
        ],
    )
    assert error
    assert body["error"]["code"] == "TIMEOUT_NO_EFFECT"
    assert body["error"]["retryable"] is True
    assert rpc.call("etabs_list_materials", name_prefix="C40")[1]["data"]["items"] == []
    _fault(control, "timeout_before_apply", tool="etabs_list_materials")
    error, body = rpc.call("etabs_list_materials")
    assert error
    assert body["error"]["code"] == "TIMEOUT_NO_EFFECT"


def test_timeout_after_apply_reconciles(rpc: Rpc, control: Path, model_file: Path) -> None:
    _open(rpc, model_file)
    _fault(control, "timeout_after_apply", tool="etabs_define_materials")
    error, body = rpc.call(
        "etabs_define_materials",
        op_id="m1",
        items=[
            {
                "name": "C40",
                "material_type": "Concrete",
                "e_MPa": 30000.0,
                "poisson_ratio": 0.2,
                "unit_weight_kN_m3": 25.0,
                "thermal_expansion": 0.00001,
                "fc_MPa": 40.0,
                "is_lightweight": False,
                "fcs_factor": 1.0,
                "ss_type": "parametric_mander",
                "sshys_type": "concrete",
                "strain_at_fc_ratio": 0.002,
                "strain_ultimate_ratio": 0.0038,
                "friction_angle_deg": 30.0,
            }
        ],
    )
    assert error
    assert body["error"]["code"] == "TIMEOUT_UNKNOWN_OUTCOME"
    assert body["error"]["retryable"] is False
    assert "op_id='m1'" in str(body["error"].get("hint", ""))
    assert rpc.call("etabs_list_materials", name_prefix="C40")[1]["data"]["items"]
    error, body = rpc.call("etabs_reconcile_operation", op_id="m1")
    assert not error
    assert body["data"]["status"] == "applied"
    assert body["data"]["planned_count"] == 1
    assert body["data"]["missing_items"] == []
    assert body["data"]["evidence"][0]["present"] is True
    assert body["data"]["journal_status"] == "applied"


def test_reconcile_partial(rpc: Rpc, model_file: Path) -> None:
    _open(rpc, model_file)
    assert not rpc.call(
        "etabs_define_materials",
        op_id="m1",
        items=[
            {
                "name": "C40",
                "material_type": "Concrete",
                "e_MPa": 30000.0,
                "poisson_ratio": 0.2,
                "unit_weight_kN_m3": 25.0,
                "thermal_expansion": 0.00001,
                "fc_MPa": 40.0,
                "is_lightweight": False,
                "fcs_factor": 1.0,
                "ss_type": "parametric_mander",
                "sshys_type": "concrete",
                "strain_at_fc_ratio": 0.002,
                "strain_ultimate_ratio": 0.0038,
                "friction_angle_deg": 30.0,
            },
            {
                "name": "C50",
                "material_type": "Concrete",
                "e_MPa": 30000.0,
                "poisson_ratio": 0.2,
                "unit_weight_kN_m3": 25.0,
                "thermal_expansion": 0.00001,
                "fc_MPa": 50.0,
                "is_lightweight": False,
                "fcs_factor": 1.0,
                "ss_type": "parametric_mander",
                "sshys_type": "concrete",
                "strain_at_fc_ratio": 0.002,
                "strain_ultimate_ratio": 0.0038,
                "friction_angle_deg": 30.0,
            },
        ],
    )[0]
    assert not rpc.call(
        "etabs_delete_definitions", op_id="del1", confirm=True, items=[{"kind": "material", "name": "C50"}]
    )[0]
    error, body = rpc.call("etabs_reconcile_operation", op_id="m1")
    assert not error
    assert body["data"]["status"] == "partial"
    assert body["data"]["present_items"] == ["C40"]
    assert body["data"]["missing_items"] == ["C50"]
    assert body["data"]["journal_status"] == "failed"


def test_reconcile_unknown_op_id(rpc: Rpc, model_file: Path) -> None:
    _open(rpc, model_file)
    error, body = rpc.call("etabs_reconcile_operation", op_id="missing")
    assert error
    assert body["error"]["code"] == "NOT_FOUND"


def test_op_id_replay_and_conflict(rpc: Rpc, model_file: Path) -> None:
    _open(rpc, model_file)
    args: dict[str, Any] = {
        "op_id": "m1",
        "items": [
            {
                "name": "C40",
                "material_type": "Concrete",
                "e_MPa": 30000.0,
                "poisson_ratio": 0.2,
                "unit_weight_kN_m3": 25.0,
                "thermal_expansion": 0.00001,
                "fc_MPa": 40.0,
                "is_lightweight": False,
                "fcs_factor": 1.0,
                "ss_type": "parametric_mander",
                "sshys_type": "concrete",
                "strain_at_fc_ratio": 0.002,
                "strain_ultimate_ratio": 0.0038,
                "friction_angle_deg": 30.0,
            }
        ],
    }
    first = rpc.call("etabs_define_materials", **args)
    assert not first[0]
    error, body = rpc.call("etabs_define_materials", **args)
    assert not error
    assert any(w["code"] == "HOST_WARNING" and "Replayed the stored result" in w["message"] for w in body["warnings"])
    assert body["data"] == first[1]["data"]
    changed = dict(
        args,
        items=[
            {
                "name": "C40",
                "material_type": "Concrete",
                "e_MPa": 31000.0,
                "poisson_ratio": 0.2,
                "unit_weight_kN_m3": 25.0,
                "thermal_expansion": 0.00001,
                "fc_MPa": 40.0,
                "is_lightweight": False,
                "fcs_factor": 1.0,
                "ss_type": "parametric_mander",
                "sshys_type": "concrete",
                "strain_at_fc_ratio": 0.002,
                "strain_ultimate_ratio": 0.0038,
                "friction_angle_deg": 30.0,
            }
        ],
    )
    error, body = rpc.call("etabs_define_materials", **changed)
    assert error
    assert body["error"]["code"] == "CONFLICT"


def test_crash_during_call(rpc: Rpc, control: Path, model_file: Path) -> None:
    _open(rpc, model_file)
    _fault(control, "crash_during_call")
    rpc.send(
        {
            "jsonrpc": "2.0",
            "id": 99,
            "method": "tools/call",
            "params": {"name": "etabs_list_materials", "arguments": {}},
        }
    )
    assert rpc.readline() == ""
    assert rpc.wait() != 0


def test_units_left_changed(rpc: Rpc, control: Path, model_file: Path) -> None:
    _open(rpc, model_file)
    assert rpc.call("etabs_get_model_status")[1]["data"]["units"] == "kN_m_C"
    _fault(control, "units_left_changed")
    assert not rpc.call("etabs_list_materials")[0]
    status = rpc.call("etabs_get_model_status")[1]["data"]
    assert status["units"] == "kN_mm_C"
    assert status["units_verified"] is False
    assert status["units_state"] == "unit_state_unknown"
    error, body = rpc.call(
        "etabs_define_materials",
        op_id="m1",
        items=[
            {
                "name": "C40",
                "material_type": "Concrete",
                "e_MPa": 30000.0,
                "poisson_ratio": 0.2,
                "unit_weight_kN_m3": 25.0,
                "thermal_expansion": 0.00001,
                "fc_MPa": 40.0,
                "is_lightweight": False,
                "fcs_factor": 1.0,
                "ss_type": "parametric_mander",
                "sshys_type": "concrete",
                "strain_at_fc_ratio": 0.002,
                "strain_ultimate_ratio": 0.0038,
                "friction_angle_deg": 30.0,
            }
        ],
    )
    assert error
    assert body["error"]["code"] == "PRECONDITION_FAILED"
    assert body["error"]["precondition"] == "units_verified"


def test_confirm_required(rpc: Rpc, model_file: Path) -> None:
    _open(rpc, model_file)
    error, body = rpc.call("etabs_delete_objects", op_id="d1", items=[{"object_type": "frame", "name": "12"}])
    assert error
    assert body["error"]["code"] == "CONFIRMATION_REQUIRED"


def test_dry_run_changes_nothing(rpc: Rpc, model_file: Path) -> None:
    _open(rpc, model_file)
    error, body = rpc.call(
        "etabs_define_materials",
        op_id="m1",
        dry_run=True,
        items=[
            {
                "name": "C40",
                "material_type": "Concrete",
                "e_MPa": 30000.0,
                "poisson_ratio": 0.2,
                "unit_weight_kN_m3": 25.0,
                "thermal_expansion": 0.00001,
                "fc_MPa": 40.0,
                "is_lightweight": False,
                "fcs_factor": 1.0,
                "ss_type": "parametric_mander",
                "sshys_type": "concrete",
                "strain_at_fc_ratio": 0.002,
                "strain_ultimate_ratio": 0.0038,
                "friction_angle_deg": 30.0,
            }
        ],
    )
    assert not error
    assert body["data"]["dry_run"] is True
    assert body["summary"]["created"] == 1
    assert rpc.call("etabs_list_materials", name_prefix="C40")[1]["data"]["items"] == []
    # A dry run journals nothing: the same op_id runs for real afterwards.
    assert not rpc.call(
        "etabs_define_materials",
        op_id="m1",
        items=[
            {
                "name": "C40",
                "material_type": "Concrete",
                "e_MPa": 30000.0,
                "poisson_ratio": 0.2,
                "unit_weight_kN_m3": 25.0,
                "thermal_expansion": 0.00001,
                "fc_MPa": 40.0,
                "is_lightweight": False,
                "fcs_factor": 1.0,
                "ss_type": "parametric_mander",
                "sshys_type": "concrete",
                "strain_at_fc_ratio": 0.002,
                "strain_ultimate_ratio": 0.0038,
                "friction_angle_deg": 30.0,
            }
        ],
    )[0]


def test_write_batch_limit(rpc: Rpc, model_file: Path) -> None:
    _open(rpc, model_file)
    error, body = rpc.call(
        "etabs_define_materials", op_id="m1", items=[{"name": f"C{i}", "material_type": "Concrete"} for i in range(501)]
    )
    assert error
    assert body["error"]["code"] == "LIMIT_EXCEEDED"


def test_check_model_shape_and_clean(rpc: Rpc, model_file: Path) -> None:
    _open(rpc, model_file)
    error, body = rpc.call("etabs_check_model")
    assert not error
    assert set(body["summary"]) >= {"errors", "warnings", "infos", "clean"}
    assert body["summary"]["errors"] == 0
    assert body["summary"]["clean"] is True
    assert body["data"]["issues"] == []
    assert rpc.call("etabs_get_model_status")[1]["data"]["dirty"] is False


def test_check_model_clean_after_define(rpc: Rpc, model_file: Path) -> None:
    _open(rpc, model_file)
    assert not rpc.call(
        "etabs_define_frame_sections",
        op_id="fs1",
        items=[{"name": "TMP", "shape": "Rectangular", "material": "C30", "d_mm": 400.0, "b_mm": 400.0}],
    )[0]
    state_body = rpc.call("etabs_check_model")[1]
    assert state_body["summary"]["errors"] == 0
    frames = rpc.call("etabs_list_frames")[1]["data"]["items"]
    assert {f["name"] for f in frames} >= {"10", "11", "12"}


def test_save_needs_confirm_and_detects_conflict(rpc: Rpc, control: Path, model_file: Path) -> None:
    _open(rpc, model_file)
    error, body = rpc.call("etabs_save_model", op_id="s1")
    assert error
    assert body["error"]["code"] == "CONFIRMATION_REQUIRED"
    _fault(control, "conflict_on_save", tool="etabs_save_model")
    error, body = rpc.call("etabs_save_model", op_id="s2", confirm=True)
    assert error
    assert body["error"]["code"] == "CONFLICT"
    error, body = rpc.call("etabs_save_model", op_id="s3", confirm=True)
    assert not error
    assert body["data"]["saved_to"] == str(model_file)
    assert body["data"]["results_survived"] is False
    assert body["data"]["model_revision"] == 1
    assert rpc.call("etabs_get_model_status")[1]["data"]["dirty"] is False


def test_run_analysis_needs_confirm_save(rpc: Rpc, model_file: Path) -> None:
    _open(rpc, model_file)
    error, body = rpc.call("etabs_run_analysis")
    assert error
    assert body["error"]["code"] == "INVALID_ARGUMENT"


def test_results_need_current_analysis(rpc: Rpc, model_file: Path) -> None:
    _open(rpc, model_file)
    error, body = rpc.call("etabs_get_joint_reactions", cases=["Dead"])
    assert error
    assert body["error"]["code"] == "PRECONDITION_FAILED"
    assert body["error"]["precondition"] == "analysis_current"
    # Preconditions run before the case selection: with a current analysis the
    # missing case selection is INVALID_ARGUMENT.
    _run(rpc, model_file)
    error, body = rpc.call("etabs_get_base_reactions")
    assert error
    assert body["error"]["code"] == "INVALID_ARGUMENT"


def test_frame_details_shape(rpc: Rpc, model_file: Path) -> None:
    _open(rpc, model_file)
    error, body = rpc.call("etabs_get_frame_details", names=["12"])
    assert not error
    assert body["summary"] == {"count": 1}
    (detail,) = body["data"]["items"]
    assert detail["name"] == "12"
    assert detail["point1"]["name"] == "3"
    assert detail["point2"]["name"] == "4"
    assert detail["point1"]["x_mm"] == 0.0
    assert detail["point2"] == {
        "name": "4",
        "label": "P2",
        "story": "Story1",
        "x_mm": 6000.0,
        "y_mm": 0.0,
        "z_mm": 3500.0,
        "restraint": [False] * 6,
    }
    assert detail["length_mm"] == 6000.0
    assert detail["section"] == {
        "name": "B30x60",
        "type": "Rectangular",
        "material": "C30",
        "dims_mm": {"d": 600.0, "b": 300.0},
    }
    assert detail["material"]["name"] == "C30"
    assert detail["design_orientation"] == "Beam"
    error, body = rpc.call("etabs_get_frame_details", names=["missing"])
    assert error
    assert body["error"]["code"] == "NOT_FOUND"
    error, body = rpc.call("etabs_get_frame_details")
    assert error
    assert body["error"]["code"] == "INVALID_ARGUMENT"


def test_area_details_shape(rpc: Rpc, model_file: Path) -> None:
    _open(rpc, model_file)
    error, body = rpc.call("etabs_get_area_details", names=["20"])
    assert not error
    (detail,) = body["data"]["items"]
    assert detail["section"] == {
        "name": "S20",
        "type": "Slab",
        "material": "C30",
        "thickness_mm": 200.0,
        "shell_type": "ShellThin",
    }
    assert detail["pier"] == "P1"
    assert len(detail["points"]) == 4


def test_assigned_loads_shapes(rpc: Rpc, model_file: Path) -> None:
    _open(rpc, model_file)
    body = rpc.call("etabs_get_assigned_loads", object_type="point", name="3")[1]
    assert body["data"]["items"] == [
        {
            "object_type": "point",
            "object_name": "3",
            "load_pattern": "Dead",
            "direction": "Global",
            "values": [0.0, 0.0, -25.0, 0.0, 0.0, 0.0],
            "units": "kN, kNm",
        }
    ]
    error, body = rpc.call(
        "etabs_get_assigned_loads", object_type="point", name="3", label_ref={"label": "P1", "story": "Story1"}
    )
    assert error
    assert body["error"]["code"] == "INVALID_ARGUMENT"


def test_assign_and_move_round_trip(rpc: Rpc, model_file: Path) -> None:
    _open(rpc, model_file)
    assert not rpc.call("etabs_assign_restraints", op_id="r1", items=[{"name": "3", "preset": "fixed"}])[0]
    assert not rpc.call(
        "etabs_assign_frame_loads",
        op_id="f1",
        items=[{"name": "12", "load_pattern": "Live", "kind": "distributed", "w1_kN_m": 10.0, "w2_kN_m": 20.0}],
    )[0]
    loads = rpc.call("etabs_get_assigned_loads", object_type="frame", name="12")[1]
    live = [row for row in loads["data"]["items"] if row["load_pattern"] == "Live"]
    assert live == [
        {
            "object_type": "frame",
            "object_name": "12",
            "load_pattern": "Live",
            "direction": "gravity",
            "values": [10.0, 20.0],
            "units": "kN_m",
        }
    ]
    assert not rpc.call(
        "etabs_move_objects", op_id="mv1", items=[{"object_type": "frame", "name": "12", "dx_mm": 1000.0}]
    )[0]
    detail = rpc.call("etabs_get_frame_details", names=["12"])[1]["data"]["items"][0]
    assert detail["point1"]["x_mm"] == 1000.0
    assert detail["length_mm"] == 6000.0


def test_delete_objects_cascades(rpc: Rpc, model_file: Path) -> None:
    _open(rpc, model_file)
    assert not rpc.call(
        "etabs_delete_objects", op_id="d1", confirm=True, items=[{"object_type": "point", "name": "3"}]
    )[0]
    frames = rpc.call("etabs_list_frames")[1]["data"]["items"]
    assert {f["name"] for f in frames} == {"11"}
    assert rpc.call("etabs_list_areas")[1]["data"]["items"] == []


def test_tables_serve_seeds(rpc: Rpc, model_file: Path) -> None:
    _open(rpc, model_file)
    tables = rpc.call("etabs_list_tables")[1]["data"]["items"]
    assert {"Load Pattern Definitions", "Joint Assignments - Restraints"} <= {t["key"] for t in tables}
    fields = rpc.call("etabs_get_table_fields", table="Load Pattern Definitions")[1]["data"]["fields"]
    assert [f["key"] for f in fields] == ["Name", "Type", "SelfWtMultpl"]
    rows = rpc.call("etabs_read_table", table="Load Pattern Definitions", fields=["Name", "Type"])[1]
    assert rows["data"]["columns"] == ["Name", "Type"]
    assert ["Dead", "Dead"] in rows["data"]["rows"]
    assert rows["data"]["units"] == "kN_m_C"
    error, body = rpc.call("etabs_read_table", table="No Such Table")
    assert error
    assert body["error"]["code"] == "NOT_FOUND"


def test_read_table_server_side_filters(rpc: Rpc, model_file: Path) -> None:
    """Lane 9: the real server's story/label filters keep matching rows (case-insensitive), refuse a
    filter on a table without the column, and mark a convert_to_si read as converted."""
    _open(rpc, model_file)
    rows = rpc.call("etabs_read_table", table="Joint Assignments - Restraints", story="story1")[1]["data"]["rows"]
    assert rows
    assert all(row[0] == "Story1" for row in rows)
    labelled = rpc.call(
        "etabs_read_table", table="Joint Assignments - Restraints", object_label="p1", convert_to_si=True
    )[1]
    assert labelled["data"]["rows"]
    assert all(row[1] == "P1" for row in labelled["data"]["rows"])
    assert labelled["data"]["converted_to_si"] is True
    error, body = rpc.call("etabs_read_table", table="Load Pattern Definitions", load_case="Dead")
    assert error
    assert body["error"]["code"] == "INVALID_ARGUMENT"
    assert "no output case column" in body["error"]["message"]


def test_design_results_raw(rpc: Rpc, tmp_path: Path, model_file: Path) -> None:
    seed = {"design_results": {"steel": [{"frame": "B1", "ratio": 0.75, "verdict": "pass"}]}}
    control = tmp_path / "control.json"
    control.write_text(json.dumps({"faults": [], "seed": seed}))
    client = Rpc(control)
    try:
        _open(client, model_file)
        _run(client, model_file)
        assert not client.call("etabs_run_design", kind="steel", op_id="d1")[0]
        error, body = client.call("etabs_get_design_results", kind="steel")
        assert not error
        assert body["summary"]["source"] == "host"
        assert body["data"]["items"] == [{"frame": "B1", "ratio": 0.75, "source": "host"}]
        assert body["data"]["source"] == "host"
        filtered = client.call("etabs_get_design_results", kind="steel", frame="other")[1]
        assert filtered["data"]["items"] == []
    finally:
        client.close()


def test_design_combinations_and_status(rpc: Rpc, model_file: Path) -> None:
    _open(rpc, model_file)
    combos = rpc.call("etabs_list_design_combinations", kind="steel")[1]
    assert combos["data"] == {"kind": "steel", "items": [], "combos": []}
    status = rpc.call("etabs_get_analysis_status")[1]
    assert status["data"]["cases"] == [
        {"case": "Dead", "status_code": 1, "status_label": "NotRun"},
        {"case": "Live", "status_code": 1, "status_label": "NotRun"},
        {"case": "EQX", "status_code": 1, "status_label": "NotRun"},
        {"case": "Modal", "status_code": 1, "status_label": "NotRun"},
    ]


def test_save_as_mints_derived_id(rpc: Rpc, tmp_path: Path, model_file: Path) -> None:
    first = _open(rpc, model_file)
    dest = tmp_path / "copy.EDB"
    error, body = rpc.call("etabs_save_model_as", path=str(dest))
    assert not error
    assert body["data"]["saved_to"] == str(dest)
    assert body["data"]["derived_from"] == first["provenance"]["host"]["model_id"]
    assert body["data"]["model_id"] != first["provenance"]["host"]["model_id"]
    status = rpc.call("etabs_get_model_status")[1]["data"]
    assert status["model_id"] == body["data"]["model_id"]
    assert status["derived_from"] == body["data"]["derived_from"]
