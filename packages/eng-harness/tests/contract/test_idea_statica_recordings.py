"""Synthetic IDEA server contract (spec 0020 AC18; pinned catalog at 5c154b5)."""

import asyncio
import json
import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest
from jsonschema import validate

PACKAGE = Path(__file__).resolve().parents[2]
FAKE = PACKAGE / "tests" / "fakes" / "idea_statica"
SERVER = FAKE / "server.py"
SCHEMAS = FAKE / "schemas.json"
RECORDING = FAKE / "synthetic_recording.json"


LAUNCHER_ARGV = [
    "--toolsets",
    "core,file,read,edit,link,analysis,results",
    "--host-mode",
    "legacy21",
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
    """Small stdio JSON-RPC client for the standalone synthetic server."""

    def __init__(self, argv: list[str] | None = None, env: dict[str, str] | None = None) -> None:
        self.loop = asyncio.new_event_loop()
        merged = os.environ.copy()
        if env:
            merged.update(env)
        self.proc = self.loop.run_until_complete(
            asyncio.create_subprocess_exec(
                sys.executable,
                str(SERVER),
                *list(argv or []),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                env=merged,
                limit=16 * 1024 * 1024,
            )
        )
        self._id = 0
        self.request(
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "contract", "version": "1"},
            },
        )
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def send(self, message: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write((json.dumps(message) + "\n").encode())
        self.loop.run_until_complete(self.proc.stdin.drain())

    def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self._id += 1
        self.send({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params})
        assert self.proc.stdout is not None
        reply = json.loads(self.loop.run_until_complete(self.proc.stdout.readline()))
        assert reply["id"] == self._id
        return cast(dict[str, Any], reply["result"])

    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        body, _is_error = self.call_full(name, arguments)
        return body

    def call_full(self, name: str, arguments: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        result = self.request("tools/call", {"name": name, "arguments": arguments})
        body = json.loads(result["content"][0]["text"])
        assert result["structuredContent"] == body
        assert len(result["content"]) == 1
        return cast(dict[str, Any], body), bool(result["isError"])

    def close(self) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.close()
        self.loop.run_until_complete(self.proc.wait())
        self.loop.close()


@pytest.fixture
def rpc() -> Iterator[Rpc]:
    client = Rpc()
    try:
        yield client
    finally:
        client.close()


def test_synthetic_matches_recordings(rpc: Rpc) -> None:
    """Core, loading, results and session replies match documented synthetic records."""
    recording = json.loads(RECORDING.read_text(encoding="utf-8"))
    schemas = json.loads(SCHEMAS.read_text(encoding="utf-8"))
    entries = {tool["name"]: tool for tool in schemas["tools"]}
    assert len(entries) == 51
    recording_tools = {call["tool"] for call in recording["calls"]}
    assert recording_tools == {
        "idea_get_server_info",
        "idea_get_model_status",
        "idea_open_project",
        "idea_set_load_effects",
        "idea_list_load_effects",
        "idea_run_calculation",
        "idea_get_check_results",
        "idea_check_model",
        "idea_close_project",
    }

    listed = {tool["name"]: tool for tool in rpc.request("tools/list", {})["tools"]}
    # No argv keeps the T2a nine-tool listing; schemas.json holds all 51 pinned tools.
    assert set(listed) == recording_tools
    entries = {name: entries[name] for name in listed}
    for name, entry in entries.items():
        assert listed[name]["inputSchema"] == entry["input_schema"]
        # The pinned server lists the envelope-wrapped output schema (envelope_output_schema),
        # with the data schema under `data` and its `$defs` hoisted to the wrapper root.
        data_schema = json.loads(json.dumps(entry["output_schema"]))
        defs = data_schema.pop("$defs", None) if isinstance(data_schema, dict) else None
        wrapped: dict[str, Any] = {
            "type": "object",
            "properties": {
                "ok": {"type": "boolean"},
                "kind": {"type": "string"},
                "summary": {"type": "object"},
                "data": data_schema,
                "complete": {"type": "boolean"},
                "warnings": {"type": "array"},
                "provenance": {"type": "object"},
            },
            "required": ["ok", "kind", "data"],
        }
        if isinstance(defs, dict) and defs:
            wrapped["$defs"] = defs
        assert listed[name]["outputSchema"] == wrapped

    for call in recording["calls"]:
        body = rpc.call(call["tool"], call["arguments"])
        expected = call["reply"]
        assert body["kind"] == expected["kind"] == entries[call["tool"]]["output_kind"]
        assert body["data"] == expected["data"], call["tool"]
        assert set(body) == {"ok", "kind", "summary", "data", "complete", "warnings", "provenance"}
        validate(body["data"], entries[call["tool"]]["output_schema"])


def _load_item(name: str) -> dict[str, Any]:
    return {
        "connection_id": "00000000-0000-0000-0000-000000000001",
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


def test_fault_envelopes(tmp_path: Path) -> None:
    """Plan 0020 T2b: session refusals, stale precondition, unsupported and timeout faults."""
    control = tmp_path / "control.json"
    control.write_text(json.dumps({"faults": [], "seed": {}}), encoding="utf-8")
    client = Rpc(argv=LAUNCHER_ARGV, env={"STATICA_FAKE_CONTROL": str(control)})
    try:
        listed = {tool["name"] for tool in client.request("tools/list", {})["tools"]}
        assert "idea_export_report" not in listed
        assert "idea_save_project" in listed

        body, is_error = client.call_full("idea_export_report", {"out_path": str(tmp_path / "report.pdf")})
        assert is_error is True
        assert body["ok"] is False
        assert body["error"]["code"] == "NOT_SUPPORTED_BY_VERSION"
        assert "idea_export_report" in body["error"]["message"]
        assert body["error"]["retryable"] is False

        before = client.call("idea_get_model_status", {})["data"]
        body, is_error = client.call_full("idea_get_check_results", {})
        assert is_error is True
        assert body["error"]["code"] == "PRECONDITION_FAILED"
        assert body["error"]["precondition"] == "model_open"
        assert client.call("idea_get_model_status", {})["data"] == before

        opened = client.call("idea_open_project", {"path": str(tmp_path / "synthetic.ideaCon")})
        assert opened["data"]["dirty"] is False

        before = client.call("idea_get_model_status", {})["data"]
        body, is_error = client.call_full("idea_open_project", {"path": str(tmp_path / "synthetic.ideaCon")})
        assert is_error is True
        assert body["error"]["code"] == "CONFLICT"
        assert "already open" in body["error"]["message"]
        assert client.call("idea_get_model_status", {})["data"] == before

        body, is_error = client.call_full("idea_get_check_results", {})
        assert is_error is True
        assert body["error"]["code"] == "PRECONDITION_FAILED"
        assert body["error"]["precondition"] == "analysis_current"
        assert body["error"]["retryable"] is False
        assert client.call("idea_get_model_status", {})["data"] == before

        written = client.call(
            "idea_set_load_effects",
            {"items": [_load_item("synthetic-load")], "op_id": "op-fault-1"},
        )
        assert written["data"]["model_revision"] == 1
        assert written["data"]["dirty"] is True

        before = client.call("idea_get_model_status", {})["data"]
        body, is_error = client.call_full("idea_close_project", {})
        assert is_error is True
        assert body["error"]["code"] == "CONFIRMATION_REQUIRED"
        assert body["error"]["field"] == "confirm"
        assert client.call("idea_get_model_status", {})["data"] == before

        control.write_text(
            json.dumps(
                {
                    "faults": [{"fault": "timeout_after_apply", "tool": "idea_set_load_effects"}],
                    "seed": {},
                }
            ),
            encoding="utf-8",
        )
        body, is_error = client.call_full(
            "idea_set_load_effects",
            {"items": [_load_item("synthetic-load-2")], "op_id": "op-fault-2"},
        )
        assert is_error is True
        assert body["error"]["code"] == "TIMEOUT_UNKNOWN_OUTCOME"
        assert body["error"]["op_id"] == "op-fault-2"
        assert body["error"]["host_method"] == "idea_set_load_effects"
        assert body["error"]["retryable"] is False
        assert json.loads(control.read_text(encoding="utf-8"))["faults"] == []

        body, is_error = client.call_full("idea_reconcile_operation", {"op_id": "op-fault-2"})
        assert is_error is True
        assert body["error"]["code"] == "HOST_WEDGED"
        assert body["error"]["retryable"] is True

        reconciled = client.call("idea_reconcile_operation", {"op_id": "op-fault-2"})
        assert reconciled["data"]["tool"] == "idea_set_load_effects"
        assert reconciled["data"]["verdict"] == "applied"
        assert reconciled["data"]["found_ids"] == ["synthetic-load-2"]
        assert reconciled["data"]["missing_ids"] == []

        loads = client.call("idea_list_load_effects", {})
        assert [item["name"] for item in loads["data"]["items"]] == [
            "synthetic-load",
            "synthetic-load-2",
        ]
        status = client.call("idea_get_model_status", {})["data"]
        assert status["model_revision"] == 2
        assert status["dirty"] is True
        assert status["analysis_current"] is False

        closed = client.call("idea_close_project", {"confirm": True})
        assert closed["data"]["closed"] is True
        assert closed["data"]["was_dirty"] is True
    finally:
        client.close()
