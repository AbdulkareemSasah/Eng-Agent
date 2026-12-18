"""Behaviours of the synthetic idea-statica-mcp fake (plan 0020 T2b), as a real process."""

import asyncio
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any, cast

import pytest

SERVER = Path(__file__).resolve().parent / "server.py"
GUID = "00000000-0000-0000-0000-000000000001"
ALL_TOOLSETS = "core,file,read,edit,link,analysis,results,define,view"


def argv_for(mode: str, toolsets: str = ALL_TOOLSETS) -> list[str]:
    return [
        "--toolsets",
        toolsets,
        "--host-mode",
        mode,
        "--timeout-fast",
        "10",
        "--timeout-normal",
        "60",
        "--timeout-long",
        "7200",
        "--workspace",
        "synthetic-workspace",
        "--log-level",
        "warning",
        "--include-unverified",
    ]


class Rpc:
    """Newline-delimited JSON-RPC over the fake's stdio, from a private event loop."""

    def __init__(self, control: Path, argv: list[str]) -> None:
        self.loop = asyncio.new_event_loop()
        env = {**os.environ, "STATICA_FAKE_CONTROL": str(control)}
        self.proc = self.loop.run_until_complete(
            asyncio.create_subprocess_exec(
                sys.executable,
                str(SERVER),
                *argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                env=env,
                limit=16 * 1024 * 1024,
            )
        )
        self._id = 0
        self.request(
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "t", "version": "0"},
            },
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
        assert len(result["content"]) == 1
        return bool(result.get("isError")), json.loads(result["content"][0]["text"])

    def ok(self, tool: str, /, **arguments: Any) -> dict[str, Any]:
        is_error, body = self.call(tool, **arguments)
        assert is_error is False, body
        return cast(dict[str, Any], body["data"])

    def close(self) -> None:
        assert self.proc.stdin is not None
        if not self.proc.stdin.is_closing():
            self.proc.stdin.close()
        self.wait()
        self.loop.close()


@pytest.fixture
def control(tmp_path: Path) -> Path:
    path = tmp_path / "control.json"
    path.write_text(json.dumps({"faults": [], "seed": {}}), encoding="utf-8")
    return path


@pytest.fixture
def project(tmp_path: Path) -> str:
    return str(tmp_path / "synthetic.ideaCon")


def load_item(name: str) -> dict[str, Any]:
    return {
        "connection_id": GUID,
        "load_effect_name": name,
        "member_id": 1,
        "position": 0,
        "n_kN": 0,
        "qy_kN": 0,
        "qz_kN": 0,
        "mx_kNm": 0,
        "my_kNm": 0,
        "mz_kNm": 0,
    }


def set_faults(control: Path, faults: list[dict[str, Any]]) -> None:
    control.write_text(json.dumps({"faults": faults, "seed": {}}), encoding="utf-8")


def open_project(client: Rpc, project: str) -> dict[str, Any]:
    return client.ok("idea_open_project", path=project)


def test_argv_rest_listing_and_info(control: Path) -> None:
    """Rest argv: implemented tools of enabled toolsets list; view stays unsupported."""
    client = Rpc(control, argv_for("rest"))
    try:
        listed = {t["name"] for t in client.request("tools/list", {})["tools"]}
        assert "idea_export_report" in listed
        assert "idea_add_materials" in listed
        assert "idea_list_windows" not in listed
        info = client.ok("idea_get_server_info")
        assert info["backend"] == "rest"
        assert info["selected_version"] == "24"
        assert info["host_mode"] == "rest"
        status = client.ok("idea_get_model_status")
        assert status["backend"] == "rest"
        assert status["version"] == "24"
        assert status["is_open"] is False
    finally:
        client.close()


def test_argv_legacy21_listing(control: Path) -> None:
    """Legacy21 argv: define tools are unsupported and hidden; view implements there."""
    client = Rpc(control, argv_for("legacy21"))
    try:
        listed = {t["name"] for t in client.request("tools/list", {})["tools"]}
        assert "idea_add_materials" not in listed
        assert "idea_list_windows" in listed
        is_error, body = client.call("idea_add_materials", items=[{"name": "synthetic"}])
        assert is_error is True
        assert body["error"]["code"] == "NOT_SUPPORTED_BY_VERSION"
    finally:
        client.close()


def test_hidden_toolset_and_not_simulated(control: Path) -> None:
    """A disabled toolset gives NOT_FOUND; a listed unsimulated tool gives HOST_ERROR."""
    client = Rpc(control, argv_for("rest", toolsets="core"))
    try:
        is_error, body = client.call("idea_save_project", confirm=True)
        assert is_error is True
        assert body["error"]["code"] == "NOT_FOUND"
        assert "enable the required toolset" in body["error"]["hint"]
    finally:
        client.close()
    client = Rpc(control, argv_for("rest"))
    try:
        is_error, body = client.call("idea_add_materials", items=[{"name": "synthetic"}])
        assert is_error is True
        assert body["error"]["code"] == "HOST_ERROR"
        assert body["error"]["host_code"] == "FAKE_NOT_SIMULATED"
        assert body["error"]["host_method"] == "idea_add_materials"
    finally:
        client.close()


def test_write_idempotency_dry_run_and_conflict(control: Path, project: str) -> None:
    """Dry-run changes nothing; identical replay replays; changed payload conflicts."""
    client = Rpc(control, argv_for("legacy21"))
    try:
        open_project(client, project)
        dry = client.ok(
            "idea_set_load_effects",
            items=[load_item("synthetic-load")],
            op_id="op-dry",
            dry_run=True,
        )
        assert dry["dry_run"] is True
        assert client.ok("idea_get_model_status")["model_revision"] == 0
        assert client.ok("idea_list_load_effects")["total"] == 0

        first = client.ok("idea_set_load_effects", items=[load_item("synthetic-load")], op_id="op-1")
        assert first["replayed"] is False
        replay = client.ok("idea_set_load_effects", items=[load_item("synthetic-load")], op_id="op-1")
        assert replay["replayed"] is True
        assert replay["model_revision"] == first["model_revision"]
        assert client.ok("idea_list_load_effects")["total"] == 1

        is_error, body = client.call("idea_set_load_effects", items=[load_item("other")], op_id="op-1")
        assert is_error is True
        assert body["error"]["code"] == "CONFLICT"
        assert body["error"]["field"] == "op_id"
        assert body["error"]["op_id"] == "op-1"
    finally:
        client.close()


def test_saves_and_export(control: Path, project: str, tmp_path: Path) -> None:
    """Save needs confirm and keeps a backup; save-as must differ; export works on rest."""
    client = Rpc(control, argv_for("rest"))
    try:
        open_project(client, project)
        is_error, body = client.call("idea_save_project")
        assert is_error is True
        assert body["error"]["code"] == "CONFIRMATION_REQUIRED"
        assert body["error"]["field"] == "confirm"

        saved = client.ok("idea_save_project", confirm=True, op_id="op-save")
        assert saved["overwrote_original"] is True
        assert saved["backup_path"] == f"{project}.bak"
        assert saved["destination_path"] == project
        assert client.ok("idea_get_model_status")["model_revision"] == 0

        is_error, body = client.call("idea_save_project_as", path=project)
        assert is_error is True
        assert body["error"]["code"] == "CONFLICT"

        dest = str(tmp_path / "copy.ideaCon")
        copied = client.ok("idea_save_project_as", path=dest, op_id="op-copy")
        assert copied["destination_path"] == dest
        assert copied["overwrote_original"] is False

        report = client.ok("idea_export_report", out_path=str(tmp_path / "r.pdf"), format="pdf", op_id="op-r")
        assert report["out_path"] == str(tmp_path / "r.pdf")
        assert report["format"] == "pdf"
    finally:
        client.close()


def joint_link(sources: list[dict[str, Any]] | None = None, typical: bool | None = None) -> dict[str, Any]:
    member_map = [
        {
            "idea_member": 1,
            "frame": "F1",
            "beam_segment_id": 1,
            "position": 1.0,
            "direction": [1.0, 0.0, 0.0],
            "bearing": False,
        }
    ]
    link: dict[str, Any] = {
        "schema": "sasaah.idea-link/1",
        "idea_file": "synthetic.ideaCon",
        "connection_id": GUID,
        "source": {"product": "synthetic", "version": "test", "model_path": "m", "joint": "J1"},
        "member_map": member_map,
        "combo_filter": None,
        "screening": True,
        "created_utc": "",
        "last_sync_utc": "",
        "effect_count": 0,
        "sources": sources or [{"bundle_path": "", "joint": "J1", "member_map": member_map, "bundle_sha256": None}],
        "member_rules": None,
        "typical": typical,
    }
    return link


def test_joint_link_rules(control: Path, project: str, tmp_path: Path) -> None:
    """Missing link NOT_FOUND, typical single-joint refusal, stale only in check_model."""
    client = Rpc(control, argv_for("legacy21"))
    try:
        open_project(client, project)
        is_error, body = client.call("idea_apply_joint_loads", connection_id=GUID, op_id="op-nolink")
        assert is_error is True
        assert body["error"] == {
            "code": "NOT_FOUND",
            "message": f"Joint link sidecar does not exist: {project}.sasaah-link.json",
            "hint": "The project is not linked to an ETABS joint bundle.",
            "retryable": False,
        }

        link = joint_link()
        is_error, body = client.call("idea_set_joint_link", connection_id="other-guid", link=link, confirm=True)
        assert is_error is True
        assert body["error"]["code"] == "CONFLICT"
        assert body["error"]["field"] == "connection_id"

        is_error, body = client.call("idea_set_joint_link", connection_id=GUID, link=link)
        assert is_error is True
        assert body["error"]["code"] == "CONFIRMATION_REQUIRED"

        client.ok("idea_set_joint_link", connection_id=GUID, link=link, confirm=True)
        got = client.ok("idea_get_joint_link", connection_id=GUID)
        assert got["linked"] is True
        assert got["link"]["connection_id"] == GUID

        typical_link = joint_link(typical=True)
        client.ok(
            "idea_set_joint_link",
            connection_id=GUID,
            link=typical_link,
            confirm=True,
            op_id="op-typical",
        )
        is_error, body = client.call("idea_apply_joint_loads", connection_id=GUID, bundle_paths=["only.json"])
        assert is_error is True
        assert body["error"]["code"] == "CONFLICT"
        assert body["error"]["field"] == "bundle_paths"
        assert "single joint" in body["error"]["message"]

        bundle = tmp_path / "bundle.json"
        bundle.write_text("synthetic bundle", encoding="utf-8")
        fingerprinted = joint_link(
            sources=[
                {
                    "bundle_path": str(bundle),
                    "joint": "J1",
                    "member_map": link["member_map"],
                    "bundle_sha256": "0" * 64,
                }
            ]
        )
        client.ok(
            "idea_set_joint_link",
            connection_id=GUID,
            link=fingerprinted,
            confirm=True,
            op_id="op-fingerprint",
        )
        checked = client.ok("idea_check_model")
        assert checked["issues"] == [
            {
                "severity": "warning",
                "code": "JOINT_LINK_STALE",
                "subject": {"kind": "joint_bundle", "id": "J1"},
                "message": (
                    "Joint bundle for joint 'J1' changed on disk (SHA-256 mismatch with recorded link fingerprint)."
                ),
            }
        ]
        applied = client.ok(
            "idea_apply_joint_loads",
            connection_id=GUID,
            bundle_paths=[str(bundle)],
            op_id="op-apply-fresh",
        )
        assert applied["replayed"] is False
        fresh = hashlib.sha256(bundle.read_bytes()).hexdigest()
        got_after = client.ok("idea_get_joint_link", connection_id=GUID)
        assert got_after["link"]["sources"][0]["bundle_sha256"] == fresh
        assert client.ok("idea_check_model")["issues"] == []

        set_faults(control, [{"fault": "timeout_after_apply", "tool": "idea_apply_joint_loads"}])
        is_error, body = client.call(
            "idea_apply_joint_loads",
            connection_id=GUID,
            bundle_paths=[str(bundle)],
            op_id="op-apply-timeout",
        )
        assert is_error is True
        assert body["error"]["code"] == "TIMEOUT_UNKNOWN_OUTCOME"
        assert body["error"]["op_id"] == "op-apply-timeout"
        is_error, body = client.call("idea_list_connections")
        assert is_error is True
        assert body["error"]["code"] == "HOST_WEDGED"
        assert body["error"]["retryable"] is True
        reconciled = client.ok("idea_reconcile_operation", op_id="op-apply-timeout")
        assert reconciled["verdict"] == "applied"
    finally:
        client.close()


def test_calculation_and_seeded_results(control: Path, project: str) -> None:
    """Queued shape, then PASS/FAIL/ERROR verdicts with a zero ratio to read."""
    client = Rpc(control, argv_for("legacy21"))
    try:
        open_project(client, project)
        is_error, body = client.call("idea_run_calculation", wait=True, op_id="op-calc")
        assert is_error is True
        assert body["error"] == {
            "code": "INVALID_ARGUMENT",
            "message": "Extra inputs are not permitted",
            "field": "op_id",
            "retryable": False,
        }

        queued = client.ok("idea_run_calculation", wait=False)
        assert queued["status"] == "queued"
        assert queued["completed"] is False
        assert queued["pending_connections"] == [GUID]
        assert "op_id" not in queued

        done = client.ok("idea_run_calculation", wait=True)
        assert done["status"] == "completed"
        assert "op_id" not in done
        assert done["connections"][0]["identifier"] == GUID

        results = client.ok("idea_get_check_results")
        statuses = [item["status"] for item in results["items"]]
        assert statuses == ["PASS", "FAIL", "ERROR"]
        assert results["items"][0]["ratio"] == 0.0
        assert results["kernel_messages"][0]["message"] == "Synthetic kernel message."

        client.ok("idea_set_load_effects", items=[load_item("synthetic-load")], op_id="op-w")
        status = client.ok("idea_get_model_status")
        assert status["analysis_current"] is False
        assert status["dirty"] is True
        client.ok("idea_check_model")
        assert client.ok("idea_get_model_status")["dirty"] is False
    finally:
        client.close()


def test_control_faults(control: Path, project: str) -> None:
    """Each control-file fault fires once with its documented envelope."""
    client = Rpc(control, argv_for("legacy21"))
    try:
        set_faults(control, [{"fault": "service_unreachable", "tool": "idea_get_model_status"}])
        is_error, body = client.call("idea_get_model_status")
        assert is_error is True
        assert body["error"]["code"] == "HOST_NOT_CONNECTED"
        assert body["error"]["retryable"] is True
        client.ok("idea_get_model_status")

        set_faults(control, [{"fault": "unexpected_shape", "tool": "idea_get_server_info"}])
        data = client.ok("idea_get_server_info")
        assert "server_name" not in data

        set_faults(control, [{"fault": "license_hang", "tool": "idea_get_model_status", "seconds": 0.05}])
        assert client.ok("idea_get_model_status")["is_open"] is False

        set_faults(control, [{"fault": "zero_connections", "tool": "idea_open_project"}])
        opened = open_project(client, project)
        assert opened["connections"] == []
        assert client.ok("idea_list_connections")["total"] == 0
        client.ok("idea_close_project")

        set_faults(control, [])  # reopen with the seeded connection
        open_project(client, project)
        set_faults(control, [{"fault": "read_timeout", "tool": "idea_list_connections"}])
        is_error, body = client.call("idea_list_connections")
        assert is_error is True
        assert body["error"]["code"] == "TIMEOUT_NO_EFFECT"
        assert body["error"]["host_method"] == "idea_list_connections"

        set_faults(control, [{"fault": "timeout_before_apply", "tool": "idea_set_load_effects"}])
        is_error, body = client.call("idea_set_load_effects", items=[load_item("never-applied")], op_id="op-before")
        assert is_error is True
        assert body["error"]["code"] == "TIMEOUT_UNKNOWN_OUTCOME"
        assert body["error"]["op_id"] == "op-before"
        is_error, body = client.call("idea_list_load_effects")
        assert is_error is True
        assert body["error"]["code"] == "HOST_WEDGED"
        assert body["error"]["retryable"] is True
        assert client.ok("idea_list_load_effects")["total"] == 0
        reconciled = client.ok("idea_reconcile_operation", op_id="op-before")
        assert reconciled["verdict"] == "not_applied"
        assert reconciled["missing_ids"] == ["never-applied"]
        assert client.ok("idea_get_model_status")["model_revision"] == 0
    finally:
        client.close()


def test_timeout_after_apply_dry_run_applies_nothing(control: Path, project: str) -> None:
    """`timeout_after_apply` on a dry run: the dispatch returns, nothing is applied or wedged."""
    client = Rpc(control, argv_for("legacy21"))
    try:
        open_project(client, project)
        set_faults(control, [{"fault": "timeout_after_apply", "tool": "idea_set_load_effects"}])
        dry = client.ok(
            "idea_set_load_effects",
            items=[load_item("dry-load")],
            op_id="op-dry-timeout",
            dry_run=True,
        )
        assert dry["dry_run"] is True
        assert client.ok("idea_list_load_effects")["total"] == 0
        assert client.ok("idea_get_model_status")["model_revision"] == 0
    finally:
        client.close()


def test_calculation_timeout_and_one_wedged_call(control: Path, project: str) -> None:
    """Calc timeouts are TIMEOUT_NO_EFFECT/calculate, then one HOST_WEDGED, then clear."""
    client = Rpc(control, argv_for("legacy21"))
    try:
        open_project(client, project)
        for fault in ("calculation_timeout", "timeout_before_apply", "timeout_after_apply"):
            before = client.ok("idea_get_model_status")
            set_faults(control, [{"fault": fault, "tool": "idea_run_calculation"}])
            is_error, body = client.call("idea_run_calculation", wait=True)
            assert is_error is True, fault
            assert body["error"]["code"] == "TIMEOUT_NO_EFFECT"
            assert body["error"]["retryable"] is True
            assert body["error"]["host_method"] == "calculate"
            assert "op_id" not in body["error"]
            assert client.ok("idea_get_model_status") == before
            is_error, body = client.call("idea_list_connections")
            assert is_error is True
            assert body["error"]["code"] == "HOST_WEDGED"
            assert body["error"]["retryable"] is True
            assert client.ok("idea_list_connections")["total"] == 1
        done = client.ok("idea_run_calculation", wait=True)
        assert done["status"] == "completed"
        assert "op_id" not in done
    finally:
        client.close()


def test_license_refused_shapes(control: Path) -> None:
    """Legacy seat refusal is HOST_NOT_CONNECTED; rest is the precondition shape."""
    client = Rpc(control, argv_for("legacy21"))
    try:
        set_faults(control, [{"fault": "host_absent", "tool": "idea_get_model_status"}])
        is_error, body = client.call("idea_get_model_status")
        assert is_error is True
        assert body["error"]["code"] == "HOST_NOT_CONNECTED"

        set_faults(control, [{"fault": "license_refused", "tool": "idea_get_model_status"}])
        is_error, body = client.call("idea_get_model_status")
        assert is_error is True
        assert body["error"]["code"] == "HOST_NOT_CONNECTED"
        assert "seat" in body["error"]["hint"]
    finally:
        client.close()

    client = Rpc(control, argv_for("rest"))
    try:
        set_faults(control, [{"fault": "license_refused", "tool": "idea_get_model_status"}])
        is_error, body = client.call("idea_get_model_status")
        assert is_error is True
        assert body["error"]["code"] == "PRECONDITION_FAILED"
        assert body["error"]["precondition"] == "license_seat"
        assert body["error"]["retryable"] is True
    finally:
        client.close()


def test_crash_during_call(control: Path) -> None:
    """The crash fault exits the process without replying."""
    client = Rpc(control, argv_for("legacy21"))
    try:
        set_faults(control, [{"fault": "crash_during_call", "tool": "idea_get_model_status"}])
        client._id += 1
        client.send(
            {
                "jsonrpc": "2.0",
                "id": client._id,
                "method": "tools/call",
                "params": {"name": "idea_get_model_status", "arguments": {}},
            }
        )
        assert client.readline() == ""
        assert client.wait() != 0
    finally:
        client.loop.close()


def test_no_open_precondition(control: Path) -> None:
    """Host tools with no open project give the model_open precondition."""
    client = Rpc(control, argv_for("legacy21"))
    try:
        is_error, body = client.call("idea_list_connections")
        assert is_error is True
        assert body["error"]["code"] == "PRECONDITION_FAILED"
        assert body["error"]["precondition"] == "model_open"
    finally:
        client.close()
