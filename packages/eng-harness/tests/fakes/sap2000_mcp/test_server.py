"""Behaviors of the synthetic sap2000-mcp fake server (spec 0018 section 4.11), run as a real process."""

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

    def __init__(self, control: Path) -> None:
        self.loop = asyncio.new_event_loop()
        env = {**os.environ, "SAP2000_MCP_FAKE_CONTROL": str(control)}
        self.proc = self.loop.run_until_complete(
            asyncio.create_subprocess_exec(
                sys.executable,
                str(SERVER),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                env=env,
                limit=2**20,  # the 63-tool list is one long line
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
    path = tmp_path / "model.SDB"
    path.write_bytes(b"synthetic model")
    return path


def _fault(control: Path, fault: str, **extra: Any) -> None:
    data = json.loads(control.read_text())
    data.setdefault("faults", []).append({"fault": fault, **extra})
    control.write_text(json.dumps(data))


def test_tool_list_matches_schemas(rpc: Rpc) -> None:
    """The fake serves exactly the 63 allowlisted tools with the documented schemas."""
    result = rpc.request("tools/list", {})
    names = [tool["name"] for tool in result["tools"]]
    assert len(names) == 63
    assert all(name.startswith("sap_") for name in names)
    assert len(set(names)) == 63
    schemas = json.loads((Path(__file__).resolve().parent / "schemas.json").read_text())
    documented = {tool["name"]: tool["input_schema"] for tool in schemas["tools"]}
    assert set(names) == set(documented)
    by_name = {tool["name"]: tool for tool in result["tools"]}
    assert by_name["sap_get_server_info"]["inputSchema"] == documented["sap_get_server_info"]


def test_envelope_shape(rpc: Rpc) -> None:
    """Success replies carry the sap2000-mcp envelope with host provenance."""
    is_error, body = rpc.call("sap_get_server_info")
    assert not is_error
    assert body["ok"] is True
    assert body["kind"] == "sap.server_info/1"
    assert set(body) == {"ok", "kind", "summary", "data", "complete", "warnings", "provenance"}
    host = body["provenance"]["host"]
    assert host["program"] == "SAP2000"
    assert host["pid"] == 4242
    assert host["model_id"] == "mdl_fake0001"
    # Lane 9b: the real server_info provenance carries no model_revision (plain reads omit it).
    assert "model_revision" not in host
    assert body["provenance"]["tool"] == "sap2000-mcp/sap_get_server_info"


def test_server_info_capabilities_are_the_real_operations_map(rpc: Rpc) -> None:
    """Lane 9b: `capabilities` is the real server's per-operation support map (230 keys observed at the
    pinned commit), not invented flags: no include_unverified or allow_replace_model key, and the eight
    unsupported operations read False."""
    _, body = rpc.call("sap_get_server_info")
    capabilities = body["data"]["capabilities"]
    assert len(capabilities) == 230
    assert "include_unverified" not in capabilities
    assert "allow_replace_model" not in capabilities
    assert "keep_host_on_exit" not in capabilities
    assert capabilities["run_analysis"] is True
    assert capabilities["get_base_reactions"] is True
    unsupported = {name for name, supported in capabilities.items() if not supported}
    assert unsupported == {
        "export_model",
        "frame_get_design_orientation",
        "frame_get_label_from_name",
        "get_analysis_messages",
        "get_frame_name_from_label",
        "set_cable_load",
        "set_solid_load",
        "set_tendon_load",
    }


def test_seed_model_lists(rpc: Rpc) -> None:
    """The seeded model reads back joints, frames, sections, materials and load tables."""
    _, joints = rpc.call("sap_list_joints")
    assert joints["summary"]["total"] == 4
    assert joints["data"]["items"][0]["x_mm"] == 0.0
    _, frames = rpc.call("sap_list_frames")
    assert {frame["name"] for frame in frames["data"]["items"]} == {"F1", "F2"}
    _, materials = rpc.call("sap_list_materials")
    assert [material["name"] for material in materials["data"]["items"]] == ["C30"]
    _, details = rpc.call("sap_get_frame_details", name="F1")
    assert details["data"]["point1"]["name"] == "J1"
    assert details["data"]["section"] == "FSEC-R"
    _, status = rpc.call("sap_get_model_status")
    assert status["data"]["model_open"] is True
    assert status["data"]["current_units"] == "kN_mm_C"


def test_check_model_clean_on_seed(rpc: Rpc) -> None:
    """The seeded model passes the deterministic check with no findings."""
    is_error, body = rpc.call("sap_check_model")
    assert not is_error
    assert body["summary"] == {"errors": 0, "warnings": 0, "infos": 0, "clean": True}
    assert body["data"]["issues"] == []


def test_add_frames_batched_with_op_id(rpc: Rpc) -> None:
    """One batched add carries the op_id; host names come from the reply; replay replays."""
    op_id = "op-frames-0001"
    is_error, body = rpc.call(
        "sap_add_frames",
        op_id=op_id,
        items=[{"by": "points", "point1": {"name": "J3"}, "point2": {"name": "J4"}, "section": "FSEC-R"}],
    )
    assert not is_error
    assert body["summary"]["created"] == 1
    created = body["data"]["change_set"]["created"]
    assert len(created) == 1
    assert created[0]["name"].startswith("F_")
    assert created[0]["point1"] == "J3"
    _, frames = rpc.call("sap_list_frames", names=[created[0]["name"]])
    assert frames["data"]["items"][0]["section"] == "FSEC-R"
    replayed_error, replayed = rpc.call(
        "sap_add_frames",
        op_id=op_id,
        items=[{"by": "points", "point1": {"name": "J3"}, "point2": {"name": "J4"}, "section": "FSEC-R"}],
    )
    assert not replayed_error
    assert replayed["data"]["change_set"] == body["data"]["change_set"]
    assert any(warning["code"] == "HOST_WARNING" for warning in replayed["warnings"])
    conflicted, conflict = rpc.call(
        "sap_add_frames",
        op_id=op_id,
        items=[{"by": "points", "point1": {"name": "J3"}, "point2": {"name": "J2"}, "section": "FSEC-R"}],
    )
    assert conflicted
    assert conflict["error"]["code"] == "CONFLICT"


def test_dry_run_validates_without_mutating(rpc: Rpc) -> None:
    """dry_run returns the planned change set and leaves the model alone."""
    is_error, body = rpc.call(
        "sap_add_frames",
        op_id="op-dry-0001",
        dry_run=True,
        items=[{"by": "points", "point1": {"name": "J3"}, "point2": {"name": "J4"}, "section": "FSEC-R"}],
    )
    assert not is_error
    assert body["data"]["dry_run"] is True
    assert body["summary"]["dry_run"] is True
    assert body["summary"]["created"] == 1
    _, frames = rpc.call("sap_list_frames")
    assert frames["summary"]["total"] == 2


def test_timeout_after_apply_then_reconcile(rpc: Rpc, control: Path) -> None:
    """A write lost to a timeout reconciles to applied with the same op_id."""
    op_id = "op-timeout-0001"
    _fault(control, "timeout_after_apply", tool="sap_assign_frame_sections")
    failed, body = rpc.call(
        "sap_assign_frame_sections",
        op_id=op_id,
        items=[{"name": "F1", "section": "FSEC-R"}],
    )
    assert failed
    assert body["error"]["code"] == "TIMEOUT_UNKNOWN_OUTCOME"
    is_error, report = rpc.call("sap_reconcile_operation", op_id=op_id)
    assert not is_error
    assert report["data"]["status"] == "applied"
    assert report["data"]["missing_items"] == []
    _, frames = rpc.call("sap_list_frames", names=["F1"])
    assert frames["data"]["items"][0]["section"] == "FSEC-R"


def test_confirm_required_for_destructive(rpc: Rpc) -> None:
    """Closing without confirm is refused before any call."""
    failed, body = rpc.call("sap_close_model", save=False)
    assert failed
    assert body["error"]["code"] == "CONFIRMATION_REQUIRED"
    _, status = rpc.call("sap_get_model_status")
    assert status["data"]["model_open"] is True


def test_run_analysis_locks_then_delete_unlocks(rpc: Rpc, model_file: Path) -> None:
    """Analysis locks the model; an edit is refused until results are deleted."""
    is_error, _ = rpc.call("sap_save_model_as", op_id="op-save-1", confirm=True, path=str(model_file))
    assert not is_error
    is_error, _ = rpc.call("sap_run_analysis", op_id="op-an-1", wait=True)
    assert not is_error
    _, status = rpc.call("sap_get_model_status")
    assert status["data"]["locked"] is True
    failed, body = rpc.call(
        "sap_assign_frame_sections", op_id="op-locked-1", items=[{"name": "F1", "section": "FSEC-R"}]
    )
    assert failed
    assert body["error"]["code"] == "PRECONDITION_FAILED"
    assert body["error"]["precondition"] == "model_unlocked"
    is_error, _ = rpc.call("sap_delete_analysis_results", op_id="op-unlock-1", confirm=True)
    assert not is_error
    is_error, _ = rpc.call(
        "sap_assign_frame_sections", op_id="op-locked-2", items=[{"name": "F1", "section": "FSEC-R"}]
    )
    assert not is_error


def test_design_results_are_raw(rpc: Rpc, tmp_path: Path) -> None:
    """Design rows are raw host output: no verdict keys anywhere."""
    dest = tmp_path / "design.SDB"
    is_error, _ = rpc.call("sap_save_model_as", op_id="op-design-0", confirm=True, path=str(dest))
    assert not is_error
    is_error, _ = rpc.call("sap_run_analysis", op_id="op-design-an", wait=True)
    assert not is_error
    is_error, _ = rpc.call("sap_run_design", op_id="op-design-1", design_kind="steel", wait=True)
    assert not is_error
    failed, body = rpc.call("sap_get_design_results", design_kind="steel")
    assert not failed
    assert body["data"]["items"], "the seeded steel combo yields rows for every frame"
    banned = {"pass", "fail", "status_ok", "verdict", "ok_ratio"}
    for row in body["data"]["items"]:
        assert not (banned & set(row))
        assert row["design_kind"] == "steel"


def test_tables_round_trip(rpc: Rpc) -> None:
    """The documented tables list, describe and read the seeded model."""
    _, tables = rpc.call("sap_list_tables")
    keys = {table["key"] for table in tables["data"]["items"]}
    assert "Joint Coordinates" in keys
    _, fields = rpc.call("sap_get_table_fields", table_key="Joint Coordinates")
    assert [field["key"] for field in fields["data"]["items"]] == [
        "Joint",
        "CoordSys",
        "XorR",
        "Y",
        "Z",
    ]
    _, rows = rpc.call("sap_read_table", table_key="Joint Coordinates")
    assert rows["summary"]["record_count"] == 4
    assert rows["data"]["items"][0]["Joint"] == "J1"


def test_open_model_rules(rpc: Rpc, model_file: Path, tmp_path: Path) -> None:
    """Open needs a .SDB path and an existing file; save_as mints lineage."""
    failed, body = rpc.call("sap_open_model", op_id="op-open-1", confirm=True, path=str(tmp_path / "m.txt"))
    assert failed
    assert body["error"]["code"] == "INVALID_ARGUMENT"
    failed, body = rpc.call("sap_open_model", op_id="op-open-2", confirm=True, path=str(tmp_path / "missing.SDB"))
    assert failed
    assert body["error"]["code"] == "NOT_FOUND"
    is_error, opened = rpc.call("sap_open_model", op_id="op-open-3", confirm=True, path=str(model_file))
    assert not is_error
    assert opened["data"]["path"] == str(model_file)
    dest = tmp_path / "copy.SDB"
    is_error, _saved = rpc.call("sap_save_model_as", op_id="op-open-4", confirm=True, path=str(dest))
    assert not is_error
    _, status = rpc.call("sap_get_model_status")
    assert status["data"]["model_path"] == str(dest)
    assert status["data"]["model_id"] != opened["data"]["model_id"]


def test_unserved_tool_refused(rpc: Rpc) -> None:
    """Tools outside the 63 allowlisted names are refused before any call."""
    failed, body = rpc.call("sap_add_joints", op_id="op-nope-1", items=[])
    assert failed
    assert body["error"]["code"] == "INVALID_ARGUMENT"


def test_paging_and_limit(rpc: Rpc) -> None:
    """Pages slice the list; an over-large limit is refused."""
    _, page = rpc.call("sap_list_joints", offset=10, limit=200)
    assert page["data"]["items"] == []
    assert page["summary"]["total"] == 4
    failed, body = rpc.call("sap_list_joints", limit=5001)
    assert failed
    assert body["error"]["code"] == "LIMIT_EXCEEDED"


def test_write_without_op_id_mints_one(rpc: Rpc) -> None:
    """Lane 9b: at the pinned real commit op_id is optional on writes; the fake mints one, returns
    it in data, and reconcile finds the write under the minted id with the real report shape."""
    is_error, body = rpc.call(
        "sap_define_load_patterns", items=[{"name": "DL9", "pattern_type": "Dead", "self_weight_multiplier_ratio": 1.0}]
    )
    assert not is_error
    minted = body["data"]["op_id"]
    assert minted
    assert body["provenance"]["host"]["model_revision"] == body["summary"]["model_revision"]
    is_error, report = rpc.call("sap_reconcile_operation", op_id=minted)
    assert not is_error
    assert report["data"]["status"] == "applied"
    assert report["data"]["applied_items"] == [{"kind": "load_pattern", "name": "DL9", "action": "create"}]
    assert report["data"]["evidence"] == [{"kind": "load_pattern", "name": "DL9", "action": "create", "present": True}]
    _, listing = rpc.call("sap_list_load_patterns")
    assert "model_revision" not in listing["provenance"]["host"]


def test_read_table_filters_and_si_units(rpc: Rpc) -> None:
    """Lane 9b: sap_read_table gained group, objects and si_units; the fake applies the objects
    filter, converts L columns to metres under si_units, and refuses an unknown group."""
    _, rows = rpc.call("sap_read_table", table_key="Joint Coordinates", objects=["J2"])
    assert [row["Joint"] for row in rows["data"]["items"]] == ["J2"]
    assert rows["summary"]["object_filter"] == ["J2"]
    assert rows["data"]["total_count"] == 1
    _, si = rpc.call("sap_read_table", table_key="Joint Coordinates", si_units=True)
    by_joint = {row["Joint"]: row for row in si["data"]["items"]}
    assert by_joint["J2"]["XorR"] == "6"
    assert si["data"]["column_units"]["XorR"] == "m"
    assert si["data"]["units"]["system"] == "si"
    failed, body = rpc.call("sap_read_table", table_key="Joint Coordinates", group="NOPE")
    assert failed
    assert body["error"]["code"] == "NOT_FOUND"


def test_run_analysis_requires_ascii_path(tmp_path: Path) -> None:
    """Lane 9b: the real server refuses analysis on a non-ASCII model path (model_path_ascii)."""
    control = tmp_path / "control.json"
    control.write_text(
        json.dumps({"faults": [], "seed": {"model_path": "C:\\modèle\\m.SDB"}}),
        encoding="utf-8",
    )
    client = Rpc(control)
    try:
        failed, body = client.call("sap_run_analysis", op_id="op-ascii-1", wait=True)
    finally:
        client.close()
    assert failed
    assert body["error"]["code"] == "PRECONDITION_FAILED"
    assert body["error"]["precondition"] == "model_path_ascii"
