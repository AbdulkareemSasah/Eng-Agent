"""Contract tests on generic-mcp recordings (plan 0022 T5; spec 0022 AC12, section 4.8).

The session runs against the synthetic fake as a real process through record mode (the
recording proxy wrapping the harness transport, which is server-neutral), so every `tools/list`
and `tools/call` request and reply is written and sanitized exactly as in 0002 section 4.8.1.
Every recorded reply then runs through the generic port (error mapping, reply parsing, the
declared read-back and reconcile tools) with no fake process behind it; a real recording whose
reply field names differ from what the port reads fails here. No live recording exists yet, so
only the synthetic case runs; no skip marker is added for the missing owner recording.
"""

import json
import sys
from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.ids import SeededIdSource
from fakes.recorded._checks import committed_recordings
from fakes.recorded._host import RecordedHost
from mcp import Client, types
from mcp.client.stdio import get_default_environment

from eng_harness.adapters._args import HostTarget
from eng_harness.adapters._envelope import parse_reply
from eng_harness.adapters._ledger import WriteLedger
from eng_harness.adapters.generic_mcp._errors import GenericErrorMapper, parse_generic_error_reply
from eng_harness.adapters.generic_mcp._profile import load_profile
from eng_harness.adapters.generic_mcp._toolport import GenericToolPort
from eng_harness.ports import Reconciliation, ServerCheck
from eng_harness.servers import CallEffect, Recording, RecordMode, ServersConfig, verify_manifest
from eng_harness.servers._buildcheck import tool_list_fingerprint
from eng_harness.servers._launcher import JobPolicy, LaunchSpec
from eng_harness.servers._platform import platform_inspector, platform_launcher
from eng_harness.servers._transport import ProcessTransport

_ADAPTER = "generic-mcp"
_PACKAGE = Path(__file__).resolve().parents[2]
_FAKE = _PACKAGE / "tests" / "fakes" / "generic_mcp"
_HOME = "/home/jdoe"
_PLAN = f"{_HOME}/Clients/Acme Tower/plan.dxf"
_PLAN_2 = f"{_HOME}/Clients/Acme Tower/plan2.dxf"
_PLAN_DWG = f"{_HOME}/Clients/Acme Tower/plan.dwg"
_OP_ADD, _OP_IMPORT, _OP_DWG = "op-add-1", "op-imp-1", "op-dwg-1"
_ITEMS = [{"entity_type": "LINE", "x_mm": 1.0}]
_TARGET = HostTarget(product="test-mcp", pid=4242)  # the fake's bound instance


def _profile() -> Any:
    """The reviewed T2 test profile driving the fake."""
    return load_profile((_FAKE / "profile.toml").read_text(encoding="utf-8"), "profile.toml")


def _schemas() -> dict[str, Any]:
    """The declared input schemas the fake serves (tests/fakes/generic_mcp/schemas.json)."""
    documented = json.loads((_FAKE / "schemas.json").read_text(encoding="utf-8"))
    return {tool["name"]: tool["input_schema"] for tool in documented["tools"]}


def _config(control: Path) -> ServersConfig:
    """One generic-mcp section with the single `main` role driving the fake (spec 0022 section 4.3)."""
    return ServersConfig.model_validate(
        {
            "servers": {
                "test": {
                    "adapter": "generic-mcp",
                    "command": sys.executable,
                    "args": [str(_FAKE / "server.py")],
                    "env": {"GENERIC_MCP_FAKE_CONTROL": str(control)},
                    "client_grace_s": 5,
                    "max_restarts_per_run": 1,
                    "shutdown_grace_s": 5,
                    "build": {"version": "0.1.0"},
                    "host_key": "test",
                    "profile": "test_fake",
                    "roles": {"main": {"classes": ["session", "call", "long"], "call_timeout_s": 30}},
                }
            }
        }
    )


async def _record_session(server: Any, control: Path, out: Path, run_dir: Path) -> Path:
    """Record the scripted session on the fake through record mode; returns the recording folder."""
    profile = _profile()
    folder = out / f"{_ADAPTER}-0.1.0"
    spec = LaunchSpec(
        argv=(sys.executable, str(_FAKE / "server.py")),
        env={**get_default_environment(), "GENERIC_MCP_FAKE_CONTROL": str(control)},
        cwd=run_dir,
        stderr_path=run_dir / "fake.stderr.log",
        job=JobPolicy.SERVER,
    )
    recording = Recording(
        folder,
        run_dir,
        adapter=_ADAPTER,
        build="0.1.0",
        tool_names=frozenset(tool.name for tool in profile.tools),
        user="jdoe",
        home=_HOME,
    )
    transport = RecordMode(ProcessTransport(platform_launcher(platform_inspector()).start(spec), grace_s=5), recording)
    async with Client(transport, mode=server.mcp_mode, cache=None, read_timeout_seconds=None) as client:
        await client.list_tools()
        await client.call_tool("test_get_server_info", {})
        opened = await client.call_tool("test_open_drawing", {"path": _PLAN, "drawing_units": "mm"})
        [first] = opened.content
        assert isinstance(first, types.TextContent)
        drawing_id = str(json.loads(first.text)["data"]["drawing_id"])
        await client.call_tool("test_list_entities", {"drawing_id": drawing_id})
        await client.call_tool("test_check_model", {"drawing_id": drawing_id, "tolerance_mm": 1.0})
        await client.call_tool(
            "test_add_entities",
            {"drawing_id": drawing_id, "items": _ITEMS, "op_id": _OP_ADD, "confirm": True},
        )
        await client.call_tool("test_check_model", {"drawing_id": drawing_id})
        await client.call_tool("test_reconcile_operation", {"op_id": _OP_ADD})
        imported = await client.call_tool(
            "test_import_drawing",
            {"path": _PLAN_2, "source_format": "dxf", "op_id": _OP_IMPORT, "confirm": True},
        )
        [second] = imported.content
        assert isinstance(second, types.TextContent)
        imported_id = str(json.loads(second.text)["data"]["drawing_id"])
        await client.call_tool(
            "test_import_drawing",
            {"path": _PLAN_DWG, "source_format": "dwg", "op_id": _OP_DWG, "confirm": True},
        )
        await client.call_tool("test_close_drawing", {"drawing_id": drawing_id})
        await client.call_tool("test_close_drawing", {"drawing_id": imported_id})
    return folder


def _recording_params() -> list[pytest.ParameterSet]:
    """Synthetic generic recording plus every committed recording whose manifest names generic-mcp."""
    committed = [
        pytest.param(path, id=path.name, marks=pytest.mark.recorded)
        for path in committed_recordings()
        if json.loads((path / "manifest.json").read_text(encoding="utf-8"))["adapter"] == _ADAPTER
    ]
    return [pytest.param(None, id="synthetic", marks=pytest.mark.synthetic), *committed]


@pytest.fixture(scope="module")
def generated(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The scripted session on the synthetic fake, recorded through record mode."""
    base = tmp_path_factory.mktemp("recorded-generic")
    control = base / "control.json"
    control.write_text(json.dumps({"faults": []}), encoding="utf-8")
    run_dir = base / "run"
    run_dir.mkdir()
    server = _config(control).servers["test"]
    folder = anyio.run(_record_session, server, control, base / "recordings", run_dir)
    assert verify_manifest(folder) == []
    return folder


@pytest.fixture(params=_recording_params())
def recording(request: pytest.FixtureRequest, generated: Path) -> RecordedHost:
    """Each committed generic-mcp recording, and the synthetic fake's own."""
    return RecordedHost(generated if request.param is None else Path(request.param))


def _body(result: dict[str, Any]) -> Any:
    """The JSON of the one text block of a recorded result."""
    blocks = result.get("content") or []
    assert len(blocks) == 1
    assert blocks[0].get("type") == "text"
    return json.loads(blocks[0]["text"])


async def _replay_call(port: GenericToolPort, exchange: Any) -> Any:
    """Replay one recorded call through the port with the recorded op_id."""
    op_id = exchange.arguments.get("op_id", "recorded")
    assert isinstance(op_id, str)
    return await port.call(exchange.tool, exchange.arguments, op_id=op_id, model=None, approved=True)


async def _replay_readback(port: GenericToolPort, add_arguments: dict[str, Any]) -> Any:
    """Replay the second recorded check as the write's read-back."""
    return await port.read_back("test_add_entities", add_arguments)


async def _replay_reconcile(port: GenericToolPort, add_arguments: dict[str, Any]) -> Any:
    """Replay the recorded reconcile through the port."""
    return await port.reconcile("test_add_entities", add_arguments, add_arguments["op_id"])


def _port(host: RecordedHost, run_dir: Path, store: Any, ids: SeededIdSource, clock: Any) -> GenericToolPort:
    """The generic ToolPort over the recording (the fake answers nothing at replay time)."""
    profile = _profile()
    config = ServersConfig.model_validate(
        {
            "servers": {
                "test": {
                    "adapter": "generic-mcp",
                    "command": sys.executable,
                    "client_grace_s": 5,
                    "max_restarts_per_run": 1,
                    "shutdown_grace_s": 5,
                    "build": {"version": "0.1.0"},
                    "host_key": "test",
                    "profile": "test_fake",
                    "roles": {"main": {"classes": ["session", "call", "long"], "call_timeout_s": 30}},
                }
            }
        }
    )
    return GenericToolPort(
        profile=profile,
        schemas=_schemas(),
        target=_TARGET,
        config=config,
        server="test",
        caller=host,
        store=store,
        ledger=WriteLedger(run_dir),
        clock=clock,
        ids=ids,
        check=ServerCheck(
            server="test",
            build="test+abc",
            min_build="",
            fingerprint=profile.fingerprint,
            expected_fingerprint=profile.fingerprint,
            ok=True,
            reason=None,
        ),
    )


def test_adapter_on_recordings(
    recording: RecordedHost, tmp_path: Path, store: Any, ids: SeededIdSource, clock: Any
) -> None:
    """AC12: every recorded reply runs through the generic port; the recorded tool list has its fingerprint."""
    from eng_contract.envelope import FailureEnvelope, SuccessEnvelope
    from eng_contract.errors import ErrorCode

    profile = _profile()
    assert recording.manifest["adapter"] == _ADAPTER
    profiled = {tool.name for tool in profile.tools}
    schemas = {name: schema for name, schema in recording.tool_schemas.items() if name in profiled}
    assert tool_list_fingerprint(schemas) == recording.manifest["tool_fingerprint"]
    assert recording.manifest["tool_fingerprint"] == profile.fingerprint
    assert [exchange.tool for exchange in recording.calls] == [
        "test_get_server_info",
        "test_open_drawing",
        "test_list_entities",
        "test_check_model",
        "test_add_entities",
        "test_check_model",
        "test_reconcile_operation",
        "test_import_drawing",
        "test_import_drawing",
        "test_close_drawing",
        "test_close_drawing",
    ]
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    port = _port(recording, run_dir, store, ids, clock)
    mapper = GenericErrorMapper(ids)
    assert {exchange.tool for exchange in recording.calls} == profiled
    seen_checks = 0
    add_arguments: dict[str, Any] = {}
    for exchange in recording.calls:
        label = f"{recording.directory.name}: {exchange.seq} {exchange.tool}"
        assert exchange.result is not None, (label, exchange.error)
        if exchange.result.get("isError"):
            reply = parse_generic_error_reply(exchange.result)
            assert reply is not None, label
            assert reply.code == "NOT_SUPPORTED_BY_VERSION", label
            detail = mapper.map(reply, effect=CallEffect.READ, tool=exchange.tool, op_id="recorded")
            assert detail.code is ErrorCode.NOT_SUPPORTED_BY_VERSION, label
            failed = anyio.run(_replay_call, port, exchange)
            assert isinstance(failed, FailureEnvelope), label
            assert failed.error.code is ErrorCode.HOST_ERROR, label
            assert failed.error.host_code == "NOT_SUPPORTED_BY_VERSION", label
            continue
        body = _body(exchange.result)
        assert body.get("ok") is True, label
        assert parse_reply(exchange.result)["ok"] is True, label
        if exchange.tool == "test_open_drawing":
            assert str(body["data"]["drawing_id"]).startswith("drw_"), label
        elif exchange.tool == "test_add_entities":
            assert body["data"]["change_set"]["handles"], label
            add_arguments = dict(exchange.arguments)
        if exchange.tool == "test_check_model":
            seen_checks += 1
            if seen_checks == 2:
                read = anyio.run(_replay_readback, port, add_arguments)
                assert isinstance(read, SuccessEnvelope), label
                stored = store.payload(read.result_id)
                assert stored["value"]["data"]["issues"] == [], label
                assert read.summary == {}, label
                continue
        if exchange.tool == "test_reconcile_operation":
            found = anyio.run(_replay_reconcile, port, add_arguments)
            assert isinstance(found, Reconciliation), label
            assert found.outcome == "applied", label
            continue
        envelope = anyio.run(_replay_call, port, exchange)
        assert isinstance(envelope, SuccessEnvelope), label
    assert recording.unused() == []
