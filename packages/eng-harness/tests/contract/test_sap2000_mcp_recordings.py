"""Contract tests on sap2000-mcp recordings (plan 0018 T7; spec 0018 AC23).

Every committed `sap2000-mcp` recording runs through the adapter (typed table readers, session
replies, error mapping), and the synthetic fake answers every recorded request with the same reply
shape and error code (fake fidelity, process/05 section 4). No recording is committed yet (the owner
records in T9): the tests make their own synthetic recording by loading the record-mode script by
path and running its scenario against the fake, so the script's absence is the red case. The script
is written but not run here; the owner runs it on a copy of a frame model.
"""

import importlib.util
import json
from contextlib import closing
from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.errors import ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource
from fakes.recorded._checks import committed_recordings, shape_differences
from fakes.recorded._host import RecordedHost
from fakes.sap2000_mcp.test_server import Rpc
from workflow.adapters import _sap2000_mcp_case as case

from eng_harness.adapters.sap2000_mcp import sap2000_mcp_allowlist
from eng_harness.servers import CallEffect
from eng_harness.servers._buildcheck import tool_list_fingerprint

_ADAPTER = "sap2000-mcp"
_PACKAGE = Path(__file__).resolve().parents[2]
_SCRIPT = _PACKAGE / "acceptance" / "scripts" / "record_sap2000_mcp.py"


def _recording_params() -> list[pytest.ParameterSet]:
    committed = [
        pytest.param(path, id=path.name, marks=pytest.mark.recorded)
        for path in committed_recordings()
        if json.loads((path / "manifest.json").read_text(encoding="utf-8"))["adapter"] == _ADAPTER
    ]
    return [
        pytest.param("tables", id="synthetic-tables", marks=pytest.mark.synthetic),
        *committed,
    ]


def _record_synthetic(root: Path) -> Path:
    # Exercise the T7 record-mode scenario itself. Its absence is the red case before T7.
    assert _SCRIPT.is_file(), "the sap2000-mcp record-mode scenario is missing"
    spec = importlib.util.spec_from_file_location("record_sap2000_mcp", _SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    recorder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(recorder)

    control = root / "control.json"
    control.write_text(json.dumps({"faults": [], "seed": {}}))
    server = case.make_sap2000_config(root, control).servers["sap2000"]
    model = root / "model.SDB"
    model.write_bytes(b"synthetic model")
    run = root / "run"
    run.mkdir()
    recorded: Path = anyio.run(recorder.record, server, model, root / "recordings", run)
    return recorded


@pytest.fixture(scope="module", params=_recording_params())
def recording(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> RecordedHost:
    if isinstance(request.param, Path):
        return RecordedHost(request.param)
    return RecordedHost(_record_synthetic(tmp_path_factory.mktemp("recorded-sap2000-mcp")))


def _body(result: dict[str, Any]) -> Any:
    """The JSON of the one text block of a recorded result."""
    blocks = result.get("content") or []
    assert len(blocks) == 1
    assert blocks[0].get("type") == "text"
    return json.loads(blocks[0]["text"])


def test_adapter_on_recordings(recording: RecordedHost) -> None:
    """AC23: the adapter reads every recorded reply; the recorded tool list has the allowlist's fingerprint."""
    from eng_harness.adapters.sap2000_mcp import _tables as tables
    from eng_harness.adapters.sap2000_mcp._errors import SapErrorMapper, parse_sap_error_reply

    allow = sap2000_mcp_allowlist()
    assert recording.manifest["adapter"] == _ADAPTER
    schemas = {name: schema for name, schema in recording.tool_schemas.items() if name in allow.tool_names}
    assert tool_list_fingerprint(schemas) == recording.manifest["tool_fingerprint"]
    assert recording.manifest["tool_fingerprint"] == allow.tool_fingerprint
    assert recording.calls
    tools = [exchange.tool for exchange in recording.calls]
    assert tools[:3] == ["sap_get_server_info", "sap_get_model_status", "sap_open_model"]
    assert tools[-2:] == ["sap_read_table", "sap_close_model"]
    assert recording.calls[-2].result is not None
    assert recording.calls[-2].result.get("isError")
    ids = SeededIdSource(b"sap2000-mcp-recordings", FixedClock(1_700_000_000_000))
    for exchange in recording.calls:
        label = f"{recording.directory.name}: {exchange.seq} {exchange.tool}"
        assert exchange.tool in allow.tool_names, label
        assert exchange.result is not None, (label, exchange.error)
        if exchange.result.get("isError"):
            reply = parse_sap_error_reply(exchange.result)
            assert reply is not None, label
            assert reply.code == "HOST_ERROR", label
            detail = SapErrorMapper(ids).map(reply, effect=CallEffect.READ, tool=exchange.tool, op_id="recorded")
            assert detail.code is ErrorCode.HOST_ERROR, label
            assert detail.host_code == "1", label
            continue
        body = _body(exchange.result)
        assert body.get("ok") is True, label
        data = body["data"]
        if exchange.tool == "sap_get_server_info":
            assert data["server_name"] == "sap2000-mcp", label
            assert body["provenance"]["host"]["program"] == "SAP2000", label
        elif exchange.tool == "sap_list_tables":
            assert {entry.key for entry in tables.parse_table_list(data)} >= tables.DECLARED_TABLES, label
        elif exchange.tool == "sap_get_table_fields":
            assert tables.parse_table_fields(data), label
        elif exchange.tool == "sap_read_table":
            assert tables.parse_table_read(exchange.arguments["table_key"], data).rows, label


def _script_module() -> Any:
    """The record-mode script loaded by path (acceptance scripts are not packaged)."""
    spec = importlib.util.spec_from_file_location("record_sap2000_mcp", _SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _refusals(group: BaseExceptionGroup, cls: type[BaseException]) -> list[BaseException]:
    """The leaf exceptions of `group` that are instances of `cls`, at any depth."""
    found: list[BaseException] = []
    for error in group.exceptions:
        if isinstance(error, BaseExceptionGroup):
            found.extend(_refusals(error, cls))
        elif isinstance(error, cls):
            found.append(error)
    return found


def test_record_script_requires_tables_toolset() -> None:
    """The scenario refuses a server section without the tables toolset before any call."""
    module = _script_module()
    assert module._server_toolsets(["--host-mode", "launch"]) == []
    assert module._server_toolsets(["--toolsets"]) == []
    assert module._server_toolsets(["--toolsets", "core,read,tables"]) == ["core", "read", "tables"]


def test_record_open_refused(tmp_path: Path) -> None:
    """A refused open ends the scenario with the partial recording: nothing is closed."""
    module = _script_module()
    root = tmp_path / "refused"
    root.mkdir()
    control = root / "control.json"
    control.write_text(json.dumps({"faults": [], "seed": {}}))
    server = case.make_sap2000_config(root, control).servers["sap2000"]
    run = root / "run"
    run.mkdir()
    # The MCP client's task groups nest the refusal; the recording is written anyway.
    with pytest.raises(BaseExceptionGroup) as refused:
        anyio.run(module.record, server, root / "missing.SDB", root / "recordings", run)
    assert len(_refusals(refused.value, module.RefusedError)) == 1
    folders = [path for path in (root / "recordings").iterdir() if (path / "manifest.json").is_file()]
    assert len(folders) == 1
    host = RecordedHost(folders[0])
    assert [exchange.tool for exchange in host.calls] == [
        "sap_get_server_info",
        "sap_get_model_status",
        "sap_open_model",
    ]
    opened = host.calls[-1]
    assert opened.result is not None
    assert opened.result.get("isError")
    assert _body(opened.result)["error"]["code"] == "NOT_FOUND"


def test_synthetic_matches_recordings(recording: RecordedHost, tmp_path: Path) -> None:
    """AC23: the synthetic fake gives the recorded reply shape and error code for every recorded call."""
    host = recording
    root = tmp_path / "fake"
    root.mkdir()
    staged = root / "model.SDB"
    staged.write_bytes(b"synthetic model")
    opened = next(e for e in host.calls if e.tool == "sap_open_model" and e.result is not None)
    placeholder = opened.arguments["path"]
    assert isinstance(placeholder, str), opened.arguments
    assert placeholder.endswith(".SDB"), opened.arguments
    control = root / "control.json"
    control.write_text(json.dumps({"faults": [], "seed": {}}))
    with closing(Rpc(control)) as fake:
        for exchange in host.calls:
            args = {
                name: (str(staged) if value == placeholder else value) for name, value in exchange.arguments.items()
            }
            label = f"{host.directory.name}: {exchange.seq} {exchange.tool}"
            assert exchange.result is not None, (label, exchange.error)
            recorded = _body(exchange.result)
            is_error, synthetic = fake.call(exchange.tool, **args)
            assert is_error == bool(exchange.result.get("isError")), label
            assert shape_differences(recorded, synthetic) == [], label
            if is_error:
                assert synthetic.get("error", {}).get("code") == recorded.get("error", {}).get("code"), label
