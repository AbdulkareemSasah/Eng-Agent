"""Synthetic IDEA server contract (spec 0020 AC18; pinned catalog at e3a38727)."""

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
        # The listed schema is the envelope union with the documented data schema nested
        # (pinned server `envelope_output_schema`); `schemas.json` holds the data schema itself.
        assert listed[name]["outputSchema"]["properties"]["data"]["anyOf"][0] == entry["output_schema"]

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


_ADAPTER = "idea-statica-mcp"
_RECORDINGS = PACKAGE / "acceptance" / "recordings"


def _committed_recordings() -> list[Path]:
    """The committed recording folders whose manifest names idea-statica-mcp (spec 0020 AC18)."""
    from fakes.recorded._checks import committed_recordings

    return [
        path
        for path in committed_recordings(_RECORDINGS)
        if json.loads((path / "manifest.json").read_text(encoding="utf-8")).get("adapter") == _ADAPTER
    ]


def _route_of(host: Any) -> str | None:
    """The route a recording ran on, from its first successful `idea_get_server_info` backend."""
    for exchange in host.calls:
        if exchange.tool != "idea_get_server_info" or not exchange.result or exchange.result.get("isError"):
            continue
        body = json.loads(exchange.result["content"][0]["text"])
        backend = (body.get("data") or {}).get("backend")
        return backend if backend in ("legacy21", "rest") else None
    return None


def _call_problems(exchange: Any, union: Any, ids: Any, route: str) -> list[str]:
    """One recorded reply through the adapter: error mapping, reply parsing, verdict mapping (AC18)."""
    from eng_contract.errors import ContractError, ErrorCode

    from eng_harness.adapters.idea_statica_mcp._errors import (
        SERVER_ERROR_CODES,
        IdeaStaticaErrorMapper,
        parse_idea_statica_error_reply,
    )
    from eng_harness.adapters.idea_statica_mcp._replies import (
        parse_check_results,
        parse_idea_reply,
        parse_loads,
        parse_project,
        parse_status,
    )
    from eng_harness.adapters.idea_statica_mcp._server_info import parse_server_info_reply
    from eng_harness.adapters.idea_statica_mcp._verdicts import build_verdict_set
    from eng_harness.servers import CallEffect

    label = f"{exchange.seq} {exchange.tool}"
    if exchange.tool not in union.tool_names:
        return [f"{label}: not an allowlisted tool"]
    if exchange.result is None:
        return [f"{label}: recorded as a JSON-RPC error {exchange.error}"]
    if exchange.result.get("isError"):
        failure = parse_idea_statica_error_reply(exchange.result)
        assert failure is not None
        mapped = IdeaStaticaErrorMapper(ids).map(
            failure,
            effect=CallEffect(union.descriptor(exchange.tool).effect),
            tool=exchange.tool,
            op_id="recorded",
        )
        if mapped.code is ErrorCode.INTERNAL and failure.code not in SERVER_ERROR_CODES:
            return [f"{label}: the host error code {failure.code} is not in the error table"]
        return []
    try:
        parsed = parse_idea_reply(exchange.result)
        data = parsed.data
        if exchange.tool == "idea_get_server_info":
            parse_server_info_reply(parsed.body)
        elif data is None:
            return [f"{label}: the success envelope carries no data"]
        elif exchange.tool == "idea_get_model_status":
            parse_status(data)
        elif exchange.tool == "idea_open_project":
            parse_project(data)
        elif exchange.tool == "idea_list_load_effects":
            parse_loads(data)
        elif exchange.tool == "idea_get_check_results":
            results = parse_check_results(data)
            design_code = results.items[0].code if results.items else ""
            build_verdict_set(results, design_code=design_code or "", route=route, load_map_confirmed=True)
    except (ContractError, ValueError, KeyError) as error:
        return [f"{label}: the adapter cannot read the reply: {error}"]
    return []


def _exchange_problems(exchanges: Any, route: str) -> list[str]:
    """The per-call adapter checks (AC18): error mapping, reply parsing, verdict mapping."""
    from eng_contract.ids import FixedClock, SeededIdSource

    from eng_harness.adapters.idea_statica_mcp import idea_statica_mcp_allowlist

    union = idea_statica_mcp_allowlist()
    clock = FixedClock(1_700_000_000_000, 1)
    ids = SeededIdSource(b"idea-statica-recordings", clock)
    found: list[str] = []
    for exchange in exchanges:
        if exchange.method == "tools/call":
            found += _call_problems(exchange, union, ids, route)
    return found


def _problems(host: Any) -> list[str]:
    """The adapter on one recording (AC18): route fingerprint, errors, replies, verdicts."""
    from eng_harness.adapters.idea_statica_mcp import idea_statica_mcp_allowlist
    from eng_harness.servers._buildcheck import tool_list_fingerprint

    route = _route_of(host)
    if route is None:
        return ["no successful idea_get_server_info names the route (legacy21 or rest)"]
    allow = idea_statica_mcp_allowlist(route)
    listed = {name: schema for name, schema in host.tool_schemas.items() if name in allow.tool_names}
    found: list[str] = []
    if host.manifest["tool_fingerprint"] != tool_list_fingerprint(listed):
        found.append("the manifest's tool fingerprint is not that of the recorded tool list")
    if host.manifest["tool_fingerprint"] != allow.tool_fingerprint:
        found.append("the recorded tool fingerprint is not the route allowlist's")
    return found + _exchange_problems(host.calls, route)


def _synthetic_problems() -> list[str]:
    """The per-call adapter checks on the fake's `synthetic_recording.json` (AC18 fallback).

    The file holds documented `kind`/`data` records (see `test_synthetic_matches_recordings`), not
    full envelopes and no manifest or tool list, so the fingerprint checks of a committed recording
    do not apply; each record's `data` is verbatim the reply the server documented, wrapped in the
    envelope shape the parsers consume. The route is the backend the opened session reports.
    """
    from fakes.recorded._host import Exchange

    recording = json.loads(RECORDING.read_text(encoding="utf-8"))
    route = next(
        (
            backend
            for call in recording["calls"]
            if (backend := (call["reply"].get("data") or {}).get("backend")) in ("legacy21", "rest")
        ),
        None,
    )
    if route is None:
        return ["the synthetic recording names no route backend (legacy21 or rest)"]
    exchanges = []
    for seq, call in enumerate(recording["calls"], start=1):
        envelope = {
            "ok": True,
            "kind": call["reply"]["kind"],
            "summary": {},
            "data": call["reply"]["data"],
            "complete": True,
            "warnings": [],
            "provenance": {},
        }
        result = {
            "content": [{"type": "text", "text": json.dumps(envelope)}],
            "structuredContent": envelope,
            "isError": False,
        }
        exchanges.append(
            Exchange(
                seq=seq,
                method="tools/call",
                tool=call["tool"],
                request={"name": call["tool"], "arguments": call["arguments"]},
                result=result,
                error=None,
            )
        )
    return _exchange_problems(exchanges, route)


def test_adapter_on_recordings() -> None:
    """AC18: the adapter reads every committed recording; with none committed yet, the fake's
    `synthetic_recording.json` runs the same per-call checks (spec 0020 section 12)."""
    from fakes.recorded import RecordedHost

    recordings = _committed_recordings()
    if recordings:
        for path in recordings:
            assert _problems(RecordedHost(path)) == [], path.name
    else:
        assert _synthetic_problems() == [], RECORDING.name
