"""Contract tests on recordings of the owner's etabs-mcp server (plan 0016 T7; spec 0016 AC17, section 4.9).

Every recording runs through the adapter (error mapping, reply parsing, the neutral readers, the
model-state read) and the synthetic fake answers the recorded requests with the same reply shape and
error codes (fake fidelity, process/05 section 4). The recordings are the folders under
`acceptance/recordings/` whose manifest names `etabs-mcp` (the owner commits them, spec section
4.8.1), and the synthetic recording of the synthetic fake itself, recorded through the owner's
`record_etabs_mcp.py` scenario. Under spec 0016 AC17 (amendment B-573), these tests run on every
applicable committed recording and on that synthetic recording; the synthetic case keeps the code of
both checks and of record mode exercised, while the real server is verified only once the owner
commits a recording (spec section 12 item L10). A real recording whose reply field names differ from
what the mappers read fails here, which is where the reply spellings of local-testing item L4 get
pinned. No live recording from etabs-mcp exists yet, so only the synthetic case runs; no skip marker
is added for the missing owner recording.
"""

import asyncio
import json
import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import anyio
import pytest
from fakes.recorded import RecordedHost
from fakes.recorded._checks import _body, committed_recordings, shape_differences

from eng_harness.servers import CallEffect, verify_manifest
from eng_harness.servers._buildcheck import tool_list_fingerprint

_ADAPTER = "etabs-mcp"
_PACKAGE = Path(__file__).resolve().parents[2]
_FAKE = _PACKAGE / "tests" / "fakes" / "etabs_mcp" / "server.py"
# The synthetic recording opens a model copy under the run folder; the fake requires the file to exist.
_MODEL = "Tower-A.EDB"


def _script() -> Any:
    """The owner's record script, loaded by path (it is not a package module)."""
    import importlib.util

    path = _PACKAGE / "acceptance" / "scripts" / "record_etabs_mcp.py"
    assert path.is_file(), "the etabs-mcp record-mode scenario is missing"
    spec = importlib.util.spec_from_file_location("record_etabs_mcp", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _recording_params() -> list[pytest.ParameterSet]:
    """Synthetic etabs recording plus every committed recording whose manifest names etabs-mcp (B-573)."""
    committed = [
        pytest.param(path, id=path.name, marks=pytest.mark.recorded)
        for path in committed_recordings()
        if json.loads((path / "manifest.json").read_text(encoding="utf-8"))["adapter"] == _ADAPTER
    ]
    return [pytest.param(None, id="synthetic", marks=pytest.mark.synthetic), *committed]


def _config(tmp_path: Path, control: Path) -> Path:
    """A `harness.toml` whose etabs-mcp server is the synthetic fake, pinned to the allowlist's commit."""
    from eng_harness.adapters.etabs_mcp import etabs_mcp_allowlist

    quoted = json.dumps
    allow_commit = etabs_mcp_allowlist().sasaah_commit
    text = (
        '\n[servers.etabs_mcp]\nadapter = "etabs-mcp"\n'
        f"command = {quoted(sys.executable)}\n"
        "args = ["
        f"{quoted(str(_FAKE))}, "
        '"serve", "--toolsets", "core,read,results,file,define,edit,loads,analysis,tables,host_design", '
        '"--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200", "--include-unverified"]\n'
        f"env = {{ ETABS_MCP_FAKE_CONTROL = {quoted(str(control))} }}\n"
        "client_grace_s = 5\nmax_restarts_per_run = 1\nshutdown_grace_s = 5\n"
        f"build = {{ server_commit = {quoted(allow_commit)}, "
        f'uv_lock_sha256 = {quoted("1" * 64)}, version = "0.1.0" }}\n'
        'host_key = "etabs"\naudit_log = false\n'
        '[servers.etabs_mcp.roles.main]\nclasses = ["session", "call", "long"]\ncall_timeout_s = 30\n'
        '[host_programs.etabs]\nexecutables = ["ETABS.exe"]\ninstall_dirs = []\n'
    )
    path = tmp_path / "harness.toml"
    path.write_text(text, encoding="utf-8")
    return path


def _seed() -> dict[str, Any]:
    """The scripted session's model: the T4 reader seed both checks already cover (no invented numbers)."""
    from workflow.adapters.test_etabs_state import _seed_kinds

    return dict(_seed_kinds())


@pytest.fixture(scope="module")
def generated(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The scripted session on the synthetic fake, recorded through the owner's record script."""
    base = tmp_path_factory.mktemp("recorded-etabs")
    (base / "run").mkdir()
    copies = base / "Copies" / "Acme Tower"
    copies.mkdir(parents=True)
    model = copies / _MODEL
    model.write_bytes(b"")
    seed = _seed()
    seed["model_path"] = str(model)  # open on the copy, so no other stem is ever recorded
    control = base / "control.json"
    control.write_text(json.dumps({"faults": [], "seed": seed}), encoding="utf-8")
    out = base / "recordings"
    code = _script().main(
        [
            "--config",
            str(_config(base, control)),
            "--model",
            str(model),
            "--out",
            str(out),
            "--run-dir",
            str(base / "run"),
            "--analysis",
        ]
    )
    assert code == 0
    [folder] = committed_recordings(out)
    assert folder.name.startswith("etabs-mcp-")
    return folder


@pytest.fixture(params=_recording_params())
def recording(request: pytest.FixtureRequest, generated: Path) -> Path:
    """Each committed etabs-mcp recording, and the synthetic fake's own."""
    return generated if request.param is None else Path(request.param)


def _code(body: Any) -> Any:
    """The error code of an etabs-mcp reply body: nested under `error` (never top-level)."""
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            return error.get("code")
        return body.get("code")
    return None


def _call_problems(exchange: Any, allow: Any, ids: Any) -> list[str]:
    """One recorded reply through the adapter: allowlist, error table, reply parsing, neutral readers."""
    from eng_contract.errors import ContractError, ErrorCode

    from eng_harness.adapters._envelope import parse_reply
    from eng_harness.adapters.etabs_mcp._checks import check_issues
    from eng_harness.adapters.etabs_mcp._errors import EtabsErrorMapper, parse_etabs_error_reply
    from eng_harness.adapters.etabs_mcp._tools import ANALYSIS_MODELS, RESULT_READERS

    label = f"{exchange.seq} {exchange.tool}"
    if exchange.tool not in allow.tool_names:
        return [f"{label}: not an allowlisted tool"]
    if exchange.result is None:
        return [f"{label}: recorded as a JSON-RPC error {exchange.error}"]
    if exchange.result.get("isError"):
        failure = parse_etabs_error_reply(exchange.result)
        assert failure is not None
        mapped = EtabsErrorMapper(ids).map(
            failure,
            effect=CallEffect(allow.descriptor(exchange.tool).effect),
            tool=exchange.tool,
            op_id="recorded",
        )
        if mapped.code is ErrorCode.INTERNAL:
            return [f"{label}: the host error code {failure.code} is not in the error table"]
        return []
    try:
        body = parse_reply(exchange.result)
        reader = RESULT_READERS.get(exchange.tool)
        if reader is not None:
            from eng_harness.adapters._args import HostTarget
            from eng_harness.adapters._toolport import Binding

            model = ANALYSIS_MODELS[allow.descriptor(exchange.tool).args_model]
            binding = Binding(target=HostTarget(product="ETABS", pid=4242), owned=True)
            reader(body, binding, model.model_validate({**exchange.arguments, "model": "m"}))
        elif exchange.tool == "etabs_check_model":
            check_issues(exchange.result)
    except (ContractError, ValueError, KeyError) as error:
        return [f"{label}: the adapter cannot read the reply: {error}"]
    return []


def _problems(host: RecordedHost) -> list[str]:
    """Adapter on a recording (AC17): tool-list fingerprint, replies, model-state read."""
    from eng_contract.ids import FixedClock, SeededIdSource

    from eng_harness.adapters.etabs_mcp import etabs_mcp_allowlist

    allow = etabs_mcp_allowlist()
    listed = {name: schema for name, schema in host.tool_schemas.items() if name in allow.tool_names}
    found: list[str] = []
    if host.manifest["tool_fingerprint"] != tool_list_fingerprint(listed):
        found.append("the manifest's tool fingerprint is not that of the recorded tool list")
    if host.manifest["tool_fingerprint"] != allow.tool_fingerprint:
        found.append("the recorded tool fingerprint is not the allowlist's")
    clock = FixedClock(1_700_000_000_000, 1)
    ids = SeededIdSource(b"etabs-recordings", clock)
    for exchange in host.calls:
        found += _call_problems(exchange, allow, ids)
    return found + _state_problems(host)


def _state_problems(host: RecordedHost) -> list[str]:
    """Run the adapter's model-state read over the recording (AC11 over recorded replies)."""
    from eng_contract.errors import ContractError

    from eng_harness.adapters.etabs_mcp._state import EtabsStateReader

    replay = RecordedHost(host.directory)

    async def call(tool: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
        reply = await replay.call("etabs_mcp", "main", tool, arguments, effect)
        return reply.model_dump(mode="json", by_alias=True, exclude_none=True)

    async def read() -> None:
        await EtabsStateReader(call=call).read()

    try:
        anyio.run(read)
    except (AssertionError, ContractError) as error:
        return [f"model-state read: {error}"]
    return []


class Rpc:
    """Newline-delimited JSON-RPC over the etabs fake's stdio (no ServerManager: /proc-free, Windows-safe)."""

    def __init__(self, control: Path) -> None:
        self.loop = asyncio.new_event_loop()
        env = {**os.environ, "ETABS_MCP_FAKE_CONTROL": str(control)}
        self.proc = self.loop.run_until_complete(
            asyncio.create_subprocess_exec(
                sys.executable,
                str(_FAKE),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                env=env,
                limit=2**20,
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

    def call(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """The dumped `tools/call` result: `content` plus `structuredContent`, `isError` on failure."""
        result = self.request("tools/call", {"name": tool, "arguments": arguments})
        assert result.get("structuredContent") == json.loads(result["content"][0]["text"])
        blocks = result["content"]
        assert len(blocks) == 1
        assert blocks[0]["type"] == "text"
        return result

    def close(self) -> None:
        assert self.proc.stdin is not None
        if not self.proc.stdin.is_closing():
            self.proc.stdin.close()
        self.loop.run_until_complete(asyncio.wait_for(self.proc.wait(), 10))
        self.loop.close()


def _remap(arguments: dict[str, Any], model: Path) -> dict[str, Any]:
    """Recorded paths point at the sanitized placeholder: serve them from a real copy the fake can open."""
    return {
        key: str(model) if isinstance(value, str) and "<path>" in value else value for key, value in arguments.items()
    }


def _fidelity_problems(host: RecordedHost, run_dir: Path, seed: Mapping[str, Any]) -> list[str]:
    """Replay the recorded requests on a fresh synthetic fake; compare reply shape and error codes (AC17)."""
    control = run_dir / "control.json"
    control.write_text(json.dumps({"faults": [], "seed": dict(seed)}), encoding="utf-8")
    model = run_dir / "replay.EDB"
    model.write_bytes(b"")
    rpc = Rpc(control)
    try:
        found: list[str] = []
        for exchange in host.calls:
            answer = rpc.call(exchange.tool, _remap(exchange.arguments, model))
            label = f"{exchange.seq} {exchange.tool}"
            if exchange.result is None:
                continue  # a JSON-RPC error has no reply to compare
            recorded, synthetic = _body(exchange.result), _body(answer)
            if bool(exchange.result.get("isError")) != bool(answer.get("isError")):
                found.append(
                    f"{label}: recorded isError {exchange.result.get('isError')}, synthetic {answer.get('isError')}"
                )
            elif _code(recorded) != _code(synthetic):
                found.append(f"{label}: error code {_code(recorded)} recorded, {_code(synthetic)} synthetic")
            else:
                found += [f"{label}{problem}" for problem in shape_differences(recorded, synthetic)]
        return found
    finally:
        rpc.close()


def test_adapter_on_recordings(recording: Path) -> None:
    """AC17: the adapter reads every recorded reply; the recorded tool list has the allowlist's fingerprint."""
    assert _problems(RecordedHost(recording)) == []


def test_synthetic_matches_recordings(recording: Path, tmp_path: Path) -> None:
    """AC17: the synthetic fake gives the recorded reply shape and error code for every recorded operation."""
    run_dir = tmp_path / "fake"
    run_dir.mkdir()
    assert _fidelity_problems(RecordedHost(recording), run_dir, _seed()) == []


def test_the_synthetic_recording(generated: Path, tmp_path: Path) -> None:
    """The scripted session as recorded: all of it, sanitized, with a manifest that verifies and the pinned build."""
    from eng_harness.adapters.etabs_mcp import etabs_mcp_allowlist

    assert verify_manifest(generated) == []
    host = RecordedHost(generated)
    tools = [entry.tool for entry in host.calls]
    assert tools[0] == "etabs_get_server_info"
    assert tools[1] == "etabs_get_model_status"
    assert tools[2] == "etabs_open_model"
    assert "etabs_check_model" in tools
    assert tools.index("etabs_save_model") < tools.index("etabs_run_analysis")
    assert "etabs_get_joint_reactions" in tools
    assert "etabs_run_design" in tools
    assert tools[-1] == "etabs_get_design_results"
    assert host.manifest["adapter"] == _ADAPTER
    assert host.manifest["tool_fingerprint"] == etabs_mcp_allowlist().tool_fingerprint
    text = "".join(path.read_text(encoding="utf-8") for path in sorted(generated.glob("[0-9]*.json")))
    for leak in ("Tower", "Acme", str(generated.parent), str(generated.parents[1])):
        assert leak not in text, leak
    assert host.calls[2].arguments["path"] == "<path>/<model-1>.EDB"
    errors = {
        entry.tool: _code(_body(entry.result)) for entry in host.calls if entry.result and entry.result.get("isError")
    }
    assert errors == {
        "etabs_save_model": "CONFIRMATION_REQUIRED",
        "etabs_get_joint_reactions": "PRECONDITION_FAILED",
        "etabs_run_analysis": "INVALID_ARGUMENT",
    }
    assert _problems(host) == []
    (tmp_path / "fake").mkdir()
    assert _fidelity_problems(host, tmp_path / "fake", _seed()) == []
