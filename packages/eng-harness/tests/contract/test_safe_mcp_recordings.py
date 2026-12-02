"""Contract tests of the harness-owned safe-mcp fake (plan 0017 T2, T9; spec 0017 AC26).

Until the owner commits a live recording, the synthetic recording made here through the T9
record-mode scenario is the only case (spec 0017 section 4.8); no test is skipped for the
missing live recording.
"""

import asyncio
import importlib.util
import json
import os
import sys
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.errors import ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource
from fakes.recorded import RecordedHost
from fakes.recorded._checks import committed_recordings, shape_differences
from workflow.adapters._safe_mcp_case import make_safe_config

from eng_harness.adapters.safe_mcp._analysis import map_analysis_case, map_analysis_message
from eng_harness.adapters.safe_mcp._checks import map_check_issues
from eng_harness.adapters.safe_mcp._errors import success_body
from eng_harness.adapters.safe_mcp._reconcile import reconcile_answer
from eng_harness.adapters.safe_mcp._results import map_base_row, map_soil_row
from eng_harness.adapters.safe_mcp._session_ops import (
    _CONTRACT_PRECONDITIONS,
    _ERROR_TABLE,
    SafeErrorMapper,
    parse_safe_error_reply,
)
from eng_harness.adapters.safe_mcp._state import SafeStateReader
from eng_harness.servers import CallEffect
from eng_harness.servers._buildcheck import tool_list_fingerprint

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
FAKE = PACKAGE_ROOT / "tests" / "fakes" / "safe_mcp"
SCHEMAS = FAKE / "schemas.json"
SERVER = FAKE / "server.py"

_ADAPTER = "safe-mcp"
_KNOWN_PRECONDITIONS = frozenset(
    {"model_unlocked", "host_owned", "model_path_ascii", "host_visible", *_CONTRACT_PRECONDITIONS}
)


def _documented() -> dict[str, Any]:
    """The documented schemas at the pinned commit (plan 0017 section 4.8, reviewed data)."""
    raw = json.loads(SCHEMAS.read_text(encoding="utf-8"))
    assert isinstance(raw, dict)
    return raw


class Rpc:
    """Newline-delimited JSON-RPC over the fake's stdio, driven from a private event loop."""

    def __init__(self, control: Path) -> None:
        self.loop = asyncio.new_event_loop()
        env = {**os.environ, "SAFE_MCP_FAKE_CONTROL": str(control)}
        self.proc = self.loop.run_until_complete(
            asyncio.create_subprocess_exec(
                sys.executable,
                str(SERVER),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                env=env,
                limit=2**20,  # the 10-tool list is one long line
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
        self.loop.run_until_complete(asyncio.wait_for(self.proc.wait(), 10))
        self.loop.close()


@pytest.fixture
def control_file(tmp_path: Path) -> Path:
    path = tmp_path / "control.json"
    path.write_text(json.dumps({"faults": [], "seed": {}}))
    return path


@pytest.fixture
def rpc(control_file: Path) -> Iterator[Rpc]:
    client = Rpc(control_file)
    yield client
    client.close()


def test_fake_matches_output_schemas(rpc: Rpc) -> None:
    """AC26: the fake serves the documented outputSchemas for every allowlisted tool.

    The documented copy carries the pinned commit, serves exactly the allowlisted
    tool names, its tool-list fingerprint equals the pinned one, and the live
    tools/list serves the documented input and output schemas for every tool.
    """
    from eng_harness.adapters.safe_mcp import safe_mcp_allowlist
    from eng_harness.servers._buildcheck import tool_list_fingerprint

    documented = _documented()
    allowlist = safe_mcp_allowlist()
    assert documented["safe_mcp_commit"] == allowlist.sasaah_commit
    entries = {tool["name"]: tool for tool in documented["tools"]}
    assert set(entries) == set(allowlist.tool_names)
    assert tool_list_fingerprint({name: entry["input_schema"] for name, entry in entries.items()}) == (
        allowlist.tool_fingerprint
    )
    listed = {tool["name"]: tool for tool in rpc.request("tools/list", {})["tools"]}
    assert set(listed) == set(entries)
    for name, entry in entries.items():
        assert listed[name]["inputSchema"] == entry["input_schema"]
        assert listed[name]["outputSchema"] == entry["output_schema"]


def _recording_params() -> list[pytest.ParameterSet]:
    """The synthetic recording plus every committed safe-mcp recording (spec 0017 section 4.8)."""
    committed = [
        pytest.param(path, id=path.name, marks=pytest.mark.recorded)
        for path in committed_recordings()
        if json.loads((path / "manifest.json").read_text(encoding="utf-8"))["adapter"] == _ADAPTER
    ]
    return [
        pytest.param("synthetic", id="synthetic", marks=pytest.mark.synthetic),
        *committed,
    ]


def _record_synthetic(root: Path) -> Path:
    """Record the T9 scenario on the fake; the missing record script is the red case before T9."""
    script = PACKAGE_ROOT / "acceptance" / "scripts" / "record_safe_mcp.py"
    assert script.is_file(), "the safe-mcp record-mode scenario is missing"
    with pytest.MonkeyPatch.context() as patch:
        patch.syspath_prepend(str(PACKAGE_ROOT))
        # Loaded by path: the acceptance scripts are not part of the eng-harness distribution.
        spec = importlib.util.spec_from_file_location("record_safe_mcp", script)
        assert spec is not None
        assert spec.loader is not None
        recorder = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(recorder)
        record = recorder.record

    control = root / "control.json"
    control.write_text(
        json.dumps(
            {
                "faults": [],
                "seed": {
                    "model": {
                        "soil_pressures": [
                            {
                                "area": "A1",
                                "joint": "P1",
                                "spring": "SOIL",
                                "load_case": "CASE1",
                                "step_type": "",
                                "step_num": 0.0,
                                "ks_kN_m3": 20000.0,
                                "u3_mm": -3.0,
                                "nonlinearity": "compression_only",
                            }
                        ],
                        "base_reactions": {
                            "centroid_x_mm": 3000.0,
                            "centroid_y_mm": 3000.0,
                            "centroid_z_mm": 0.0,
                            "items": [
                                {
                                    "load_case": "CASE1",
                                    "fx_kN": 1.0,
                                    "fy_kN": 0.0,
                                    "fz_kN": 300.0,
                                    "mx_kNm": 0.0,
                                    "my_kNm": 0.0,
                                    "mz_kNm": 0.0,
                                }
                            ],
                        },
                    }
                },
            }
        )
    )
    server = make_safe_config(root, control).servers["safe"]
    model = root / "model.FDB"
    model.write_bytes(b"model-v1")
    loads = root / "loads.json"
    loads.write_text(
        json.dumps(
            [
                {
                    "joint": "P1",
                    "pattern": "Dead",
                    "fx_kN": 10.0,
                    "fy_kN": 20.0,
                    "fz_kN": -150.0,
                    "mx_kNm": 1.0,
                    "my_kNm": 2.0,
                    "mz_kNm": 3.0,
                    "mode": "replace",
                }
            ]
        )
    )
    run = root / "run"
    run.mkdir()
    recorded: Path = anyio.run(
        lambda: record(
            server,
            model,
            root / "recordings",
            run,
            analysis=True,
            cases=list(recorder.RESULT_CASES),
            combos=list(recorder.RESULT_COMBOS),
            apply_loads=loads,
        )
    )
    return recorded


@pytest.fixture(scope="module", params=_recording_params())
def recording(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> RecordedHost:
    """Each committed safe-mcp recording, and the synthetic recording of the record script itself."""
    case = request.param
    if isinstance(case, Path):
        return RecordedHost(case)
    return RecordedHost(_record_synthetic(tmp_path_factory.mktemp("recorded-safe-mcp")))


def _mapped_error(tool: str, reply: dict[str, Any], ids: SeededIdSource) -> None:
    """An error reply carries a known server code the adapter maps without `INTERNAL`."""
    from eng_harness.adapters import AllowlistError
    from eng_harness.adapters.safe_mcp import safe_mcp_allowlist

    allow = safe_mcp_allowlist()
    failure = parse_safe_error_reply(reply)
    assert failure is not None, tool
    try:
        effect = CallEffect(allow.descriptor(tool).effect)
    except AllowlistError:
        # Served-but-unlisted tools carry no allowlist effect; the mapper splits timeouts
        # itself, so the effect never changes the mapping.
        effect = CallEffect.READ
    if failure.code == "PRECONDITION_FAILED":
        precondition = failure.data.get("precondition")
        assert precondition in _KNOWN_PRECONDITIONS, tool
        mapped = SafeErrorMapper(ids).map(failure, effect=effect, tool=tool, op_id="recorded")
        assert mapped.code is not ErrorCode.INTERNAL or precondition not in _CONTRACT_PRECONDITIONS, tool
        return
    assert failure.code in _ERROR_TABLE, tool
    mapped = SafeErrorMapper(ids).map(failure, effect=effect, tool=tool, op_id="recorded")
    assert mapped.code is not ErrorCode.INTERNAL, tool


def _mapped_success(tool: str, reply: dict[str, Any], arguments: dict[str, Any]) -> None:
    """A success reply parses through the adapter's envelope and its per-tool row mappers."""
    body = success_body(reply, tool=tool)
    if tool == "safe_check_model":
        map_check_issues(body["data"].get("issues"))
    elif tool == "safe_reconcile_operation":
        status, _evidence = reconcile_answer(body)
        assert status in ("applied", "partial", "not_applied", "undetermined"), tool
    elif tool == "safe_get_soil_pressures":
        cases, combos = arguments.get("load_cases", []), arguments.get("load_combinations", [])
        assert isinstance(cases, list)
        assert isinstance(combos, list)
        for row in body["data"]["items"]:
            map_soil_row(row, cases=list(cases), combos=list(combos))
    elif tool == "safe_get_base_reactions":
        cases, combos = arguments.get("load_cases", []), arguments.get("load_combinations", [])
        assert isinstance(cases, list)
        assert isinstance(combos, list)
        for row in body["data"]["items"]:
            map_base_row(row, cases=list(cases), combos=list(combos))
    elif tool == "safe_get_analysis_status":
        for row in body["data"].get("cases", []):
            map_analysis_case(row)
    elif tool == "safe_get_analysis_messages":
        for row in body["data"].get("messages", []):
            map_analysis_message(row)


def test_adapter_on_recordings(recording: RecordedHost, tmp_path: Path) -> None:
    """AC26: the adapter reads every recorded reply; the recorded tool list has the allowlist's fingerprint."""
    from eng_harness.adapters.safe_mcp import safe_mcp_allowlist

    allow = safe_mcp_allowlist()
    clock = FixedClock(1_700_000_000_000, 1)
    ids = SeededIdSource(b"safe-recordings", clock)
    schemas = {name: schema for name, schema in recording.tool_schemas.items() if name in allow.tool_names}
    assert tool_list_fingerprint(schemas) == recording.manifest["tool_fingerprint"] == allow.tool_fingerprint
    assert recording.calls
    for exchange in recording.calls:
        tool = exchange.tool
        label = f"{recording.directory.name}: {exchange.seq} {tool}"
        # The allowlist pins the core and file surface only (T1); the scenario also drives the
        # served-but-unlisted reads, writes and results the adapter maps. The AC3 deny rule holds.
        assert tool.startswith("safe_"), label
        assert not any(marker in tool for marker in ("script", "invoke", "eval", "tables_apply")), label
        assert exchange.result is not None, label
        if exchange.result.get("isError"):
            _mapped_error(tool, exchange.result, ids)
        else:
            _mapped_success(tool, exchange.result, exchange.arguments)

    replay = RecordedHost(recording.directory)

    async def call(tool: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
        reply = await replay.call("safe", "main", tool, arguments, effect)
        return reply.model_dump(by_alias=True, mode="json")

    state = anyio.run(SafeStateReader(call=call, ids=ids).read)
    assert set(state.payloads) == {
        "model.grid_system/1",
        "model.area_placements/1",
        "model.frame_placements/1",
        "harness.model_points/1",
        "model.sections/1",
        "model.materials/1",
        "model.load_set/1",
        "harness.joint_loads/1",
        "harness.safe_soil_supports/1",
    }


def _error_code(body: Any) -> Any:
    """The server nests error codes under `error.code`."""
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            return error.get("code")
        return body.get("code")
    return None


def test_fake_matches_recordings(recording: RecordedHost, tmp_path: Path) -> None:
    """AC26: the fake gives the recorded reply shape and error codes for every recorded operation."""
    host = recording
    root = tmp_path / "fake"
    root.mkdir()
    model = root / "model.FDB"
    model.write_bytes(b"model-v1")
    with closing(Rpc(root / "control.json")) as fake:
        for exchange in host.calls:
            args: dict[str, Any] = dict(exchange.arguments)
            if isinstance(args.get("path"), str) and args["path"]:
                args["path"] = str(model)
            label = f"{host.directory.name}: {exchange.seq} {exchange.tool}"
            assert exchange.result is not None, (label, exchange.error)
            recorded = json.loads(exchange.result["content"][0]["text"])
            # The harness client drops structured content for unlisted tools: read the text block only.
            result = fake.request("tools/call", {"name": exchange.tool, "arguments": args})
            blocks = result["content"]
            assert len(blocks) == 1
            assert blocks[0]["type"] == "text"
            synthetic = json.loads(blocks[0]["text"])
            assert bool(result.get("isError")) == bool(exchange.result.get("isError")), label
            assert shape_differences(recorded, synthetic) == [], label
            if exchange.result.get("isError"):
                assert _error_code(synthetic) == _error_code(recorded), label
