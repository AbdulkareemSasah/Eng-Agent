"""`eng_harness.server_probe.probe_server`: the setup pages' server test, read-only (lane 22 item 4).

Only the synthetic generic-mcp fake and a script that never answers are started; no real server, no host program.
"""

import json
import sys
import time
from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.canonical import payload_sha256
from eng_contract.envelope import Provenance
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.store import ResultStore, Workspace, default_location_probe, resolve_workspace
from pydantic import SecretStr

from eng_harness import __version__
from eng_harness._kinds import HARNESS_KINDS
from eng_harness._runlock import RunLock
from eng_harness.adapters.generic_mcp import GenericProfile, load_profile
from eng_harness.journal import EventType, JournalWriter
from eng_harness.server_probe import ServerProbe, ServerProbeRefusedError, attach_refusal, probe_server
from eng_harness.servers import ServerConfig, ServersConfig
from eng_harness.servers._launcher import LaunchSpec
from eng_harness.servers._platform import platform_inspector, platform_launcher
from eng_harness.servers._session import ServerManager

_FAKE = Path(__file__).resolve().parents[1] / "fakes" / "generic_mcp"
SHA = "a" * 64


def _profile() -> GenericProfile:
    return load_profile((_FAKE / "profile.toml").read_text(encoding="utf-8"), "profile.toml")


def _config(command_args: list[str], env: dict[str, str]) -> ServersConfig:
    return ServersConfig.model_validate(
        {
            "servers": {
                "test": {
                    "adapter": "generic-mcp", "command": sys.executable, "args": command_args, "env": env,
                    "client_grace_s": 5, "max_restarts_per_run": 1, "shutdown_grace_s": 5,
                    "build": {"version": "0.1.0"}, "host_key": "test", "profile": "test_fake",
                    "roles": {"main": {"classes": ["session", "call", "long"], "call_timeout_s": 30}},
                }
            }
        }
    )  # fmt: skip


def _workspace(tmp_path: Path) -> Workspace:
    folder = tmp_path / "ws"
    folder.mkdir()
    return resolve_workspace({"ENG_WORKSPACE": str(folder)}, default_location_probe())


def _fake(tmp_path: Path) -> tuple[ServersConfig, Path]:
    control = tmp_path / "control.json"
    control.write_text(json.dumps({"faults": []}), encoding="utf-8")
    return _config([str(_FAKE / "server.py")], {"GENERIC_MCP_FAKE_CONTROL": str(control)}), control


def test_the_probe_lists_the_tools_calls_none_and_matches_the_pin(tmp_path: Path) -> None:
    config, control = _fake(tmp_path)
    profile = _profile()
    result = probe_server(_workspace(tmp_path), config, "test", timeout_s=60, profile_for=lambda _: profile)
    [role] = result.roles
    assert (result.server, result.adapter, role.role) == ("test", "generic-mcp", "main")
    assert set(role.tools) == {tool.name for tool in profile.tools}
    assert role.fingerprint is not None
    assert (role.drifted, role.detail) == (False, "matches the profile")
    assert json.loads(control.read_text(encoding="utf-8")).get("calls", []) == []  # no tool was called


class _Store:
    """A credential store in memory, keyed by the name the harness derives for a server secret."""

    def __init__(self, values: dict[str, str] | None = None) -> None:
        self.values = dict(values or {})

    def get(self, key_ref: str) -> SecretStr | None:
        return SecretStr(self.values[key_ref]) if key_ref in self.values else None

    def set(self, key_ref: str, secret: SecretStr) -> None:
        self.values[key_ref] = secret.get_secret_value()

    def delete(self, key_ref: str) -> bool:
        return self.values.pop(key_ref, None) is not None


class _Capturing:
    """The platform launcher, recording each spec so a test can read the child's environment."""

    def __init__(self) -> None:
        self.specs: list[LaunchSpec] = []
        self._real = platform_launcher(platform_inspector())

    def start(self, spec: LaunchSpec) -> Any:
        self.specs.append(spec)
        return self._real.start(spec)


_SENTINEL = "-".join(("probe", "secret", "value"))


def _with_secret(config: ServersConfig) -> ServersConfig:
    section = config.servers["test"].model_copy(update={"secret_env": ("LICENSE_TOKEN",)})
    return config.model_copy(update={"servers": {"test": section}})


def test_a_stored_secret_reaches_the_launched_childs_environment(tmp_path: Path) -> None:
    """Lane 18 D4: `secret_env` values come from the credential store at launch, under the section's key name."""
    config, _ = _fake(tmp_path)
    store = _Store({"server/test/LICENSE_TOKEN": _SENTINEL})
    capturing = _Capturing()
    result = probe_server(
        _workspace(tmp_path),
        _with_secret(config),
        "test",
        timeout_s=60,
        launcher=capturing,
        credentials=store,
        profile_for=lambda _: _profile(),
    )
    assert result.roles[0].drifted is False  # the fake server still started and listed its tools
    assert capturing.specs[0].env["LICENSE_TOKEN"] == _SENTINEL


def test_a_missing_secret_refuses_the_launch_naming_the_variable(tmp_path: Path) -> None:
    config, control = _fake(tmp_path)
    capturing = _Capturing()
    result = probe_server(
        _workspace(tmp_path),
        _with_secret(config),
        "test",
        timeout_s=60,
        launcher=capturing,
        credentials=_Store(),
        profile_for=lambda _: _profile(),
    )
    [role] = result.roles
    assert "LICENSE_TOKEN" in role.detail
    assert "missing from the credential store" in role.detail
    assert _SENTINEL not in role.detail  # nothing secret is named or shown on the refusal path
    assert capturing.specs == []  # no process was started
    assert json.loads(control.read_text(encoding="utf-8")).get("calls", []) == []


def test_a_fingerprint_pin_replaces_the_profile_fingerprint(tmp_path: Path) -> None:
    """Lane 18 D4: with `tool_fingerprint_pin` set, the probe compares against the pin, not the profile's."""
    config, _ = _fake(tmp_path)
    workspace = _workspace(tmp_path)
    profile = _profile()
    wrong = profile.model_copy(update={"fingerprint": "0" * 64})
    # the fingerprint the fake actually serves, read through a first probe of the unpinned section
    served = probe_server(workspace, config, "test", timeout_s=60, profile_for=lambda _: profile)
    fingerprint = served.roles[0].fingerprint
    assert fingerprint is not None
    pinned_section = config.servers["test"].model_copy(update={"tool_fingerprint_pin": fingerprint})
    pinned_config = config.model_copy(update={"servers": {"test": pinned_section}})
    result = probe_server(workspace, pinned_config, "test", timeout_s=60, profile_for=lambda _: wrong)
    assert result.roles[0].drifted is False  # against the pin it matches, although the profile's differs
    assert "tool_fingerprint_pin in use" in result.roles[0].detail


def test_the_probe_reports_drift_and_never_re_pins(tmp_path: Path) -> None:
    config, _ = _fake(tmp_path)
    pinned = _profile().model_copy(update={"fingerprint": "0" * 64})
    result = probe_server(_workspace(tmp_path), config, "test", timeout_s=60, profile_for=lambda _: pinned)
    [role] = result.roles
    assert (role.drifted, role.detail) == (True, "differs from the profile")
    assert pinned.fingerprint == "0" * 64  # the pin given is not changed


def test_a_server_that_never_answers_times_out_and_its_process_is_ended(tmp_path: Path) -> None:
    pid_file = tmp_path / "pid.txt"
    script = tmp_path / "silent.py"
    script.write_text(
        f"import os, sys, time\nopen({str(pid_file)!r}, 'w').write(str(os.getpid()))\ntime.sleep(120)\n",
        encoding="utf-8",
    )
    config = _config([str(script)], {})
    result = probe_server(_workspace(tmp_path), config, "test", timeout_s=3, profile_for=lambda _: _profile())
    [role] = result.roles
    assert (role.tools, role.fingerprint, role.drifted) == ((), None, None)
    assert role.detail == "no tool list within 3 s"
    assert _ended(int(pid_file.read_text(encoding="utf-8")))


def _ended(pid: int, within_s: float = 10.0) -> bool:
    """True once no process runs with `pid`. Windows refuses to read the image name of a process it is still tearing
    down (WinError 5), so that refusal counts as still exiting until `within_s` has passed."""
    deadline = time.monotonic() + within_s
    while True:
        try:
            identity = platform_inspector().identity(pid)
            if identity is None or not platform_inspector().alive(identity):
                return True
        except PermissionError:
            pass
        if time.monotonic() > deadline:
            return False
        time.sleep(0.1)


def test_the_probe_refuses_an_unknown_section(tmp_path: Path) -> None:
    config, _ = _fake(tmp_path)
    with pytest.raises(ServerProbeRefusedError, match="no server section 'other'"):
        probe_server(_workspace(tmp_path), config, "other", timeout_s=5)


def test_the_probe_refuses_a_switched_off_server_without_starting_it(tmp_path: Path) -> None:
    """D2: `enabled = false` is left out of a server test as if absent: refused in words, nothing started."""
    config, control = _fake(tmp_path)
    section = config.servers["test"].model_copy(update={"enabled": False})
    config = config.model_copy(update={"servers": {"test": section}})
    with pytest.raises(ServerProbeRefusedError, match="switched off"):
        probe_server(_workspace(tmp_path), config, "test", timeout_s=5)
    assert json.loads(control.read_text(encoding="utf-8")).get("calls", []) == []


def _live_run_using(workspace: Workspace, server: str) -> RunLock:
    """A run folder whose header lists `server`, with its run lock held as a live engine holds it."""
    clock = FixedClock(1_767_225_600_000, 1)
    ids = SeededIdSource(b"probe", clock)
    store = ResultStore(workspace, HARNESS_KINDS, ids, clock)
    run_id = f"run_{ids.new_ulid()}"
    run_dir = workspace.root / "runs" / run_id
    run_dir.mkdir(parents=True)
    producer = Provenance(tool="harness", tool_version="1", inputs={}, started_at="2026-01-01T00:00:00.000Z",
                          duration_ms=0)  # fmt: skip
    base = store.put("harness.journal_blob/1", {"value": 0}, producer).result_id
    check: dict[str, Any] = {
        "server": server, "build": "0.1.0", "min_build": "0.1.0", "fingerprint": SHA, "expected_fingerprint": SHA,
        "ok": True, "reason": None,
    }  # fmt: skip
    header: dict[str, Any] = {
        "run_id": run_id, "workflow": "w", "block": {"name": "w", "version": "1", "code_sha256": SHA},
        "input_ref": base, "input_sha256": payload_sha256({}), "basis_ref": base, "mode": "work_on_copy",
        "run_class": "trial", "engine_version": __version__, "contract_version": "eng-contract/1",
        "settings_sha256": SHA, "servers": [check], "always_ask": [], "decision_runtime": {},
    }  # fmt: skip
    writer = JournalWriter(run_dir, store, clock, ids)
    writer.append(EventType.RUN_STARTED, header)
    writer.close()
    lock = RunLock(run_dir)
    lock.acquire()
    return lock


def test_the_probe_refuses_while_a_live_run_uses_the_server(tmp_path: Path) -> None:
    config, control = _fake(tmp_path)
    workspace = _workspace(tmp_path)
    lock = _live_run_using(workspace, "test")
    try:
        with pytest.raises(ServerProbeRefusedError, match="is in use by run"):
            probe_server(workspace, config, "test", timeout_s=5)
    finally:
        lock.release()
    assert "calls" not in json.loads(control.read_text(encoding="utf-8"))  # nothing was started
    result = probe_server(workspace, config, "test", timeout_s=60, profile_for=lambda _: _profile())
    assert result.roles[0].drifted is False  # the run has ended: the test runs


def test_a_probe_beside_a_live_generic_server_starts_its_own_process_and_both_work(tmp_path: Path) -> None:
    """generic-mcp takes no machine lock (spec 0022 section 4.10): a probe beside a run's server is a second process
    with no shared host, as two runs of a file-based server are; both keep working."""
    config, _ = _fake(tmp_path)
    workspace = _workspace(tmp_path)
    profile = _profile()
    seen: dict[str, Any] = {}

    async def run_side() -> None:
        run_dir = tmp_path / "run"
        run_dir.mkdir()
        async with ServerManager(config, run_dir, workspace=workspace.root) as manager:
            seen["before"] = len(await manager.list_tools("test", "main"))
            seen["probe"] = await anyio.to_thread.run_sync(
                lambda: probe_server(workspace, config, "test", timeout_s=60, profile_for=lambda _: profile)
            )
            seen["after"] = len(await manager.list_tools("test", "main"))

    anyio.run(run_side)
    probe = seen["probe"]
    assert isinstance(probe, ServerProbe)
    assert (seen["before"], probe.roles[0].drifted, seen["after"]) == (len(profile.tools), False, len(profile.tools))


# The attach refusal (lane 22, coordinator's decision): a server that attaches to a running program is not probed.
# Config objects only, built without validation: the decision reads the adapter and its args, nothing is launched.

_ATTACH_TEXT = "a server that attaches to a running program cannot be tested from here"


class _NoLaunch:
    """A launcher that fails the test if a process is ever started."""

    def start(self, spec: object) -> Any:
        raise AssertionError("a refused probe started a process")


def _section(adapter: str, args: list[str]) -> ServerConfig:
    return ServerConfig.model_construct(adapter=adapter, args=tuple(args), roles={"main": None}, profile=None)


def _servers(section: ServerConfig) -> ServersConfig:
    return ServersConfig.model_construct(servers={"host": section}, cli_tools={}, host_programs={}, model_servers={})


@pytest.mark.parametrize(
    ("adapter", "args"),
    [
        ("etabs-mcp", ["--host-mode", "attach", "--host-instance", "4242"]),
        ("etabs-mcp", ["--toolsets", "core"]),  # the server default attaches
        ("sasaah-csi-mcp", []),
        ("sasaah-revit-mcp", []),
        ("revit-mcp", []),
        ("sasaah-idea-mcp", []),
        ("idea-statica-mcp", []),
        ("some-future-adapter", ["--host-mode", "launch"]),  # the mode cannot be told: refused
    ],
)
def test_a_server_that_attaches_or_cannot_be_told_is_refused_without_a_process(
    tmp_path: Path, adapter: str, args: list[str]
) -> None:
    with pytest.raises(ServerProbeRefusedError, match=_ATTACH_TEXT) as refused:
        probe_server(_workspace(tmp_path), _servers(_section(adapter, args)), "host", timeout_s=5, launcher=_NoLaunch())
    assert "a run could bind the same instance" in str(refused.value)


@pytest.mark.parametrize(
    ("adapter", "args"),
    [
        ("generic-mcp", []),
        ("etabs-mcp", ["--host-mode", "launch", "--toolsets", "core"]),
        ("safe-mcp", ["--host-mode", "launch"]),  # its config model refuses any section without launch
        ("sap2000-mcp", ["--host-mode", "launch"]),  # likewise
    ],
)
def test_generic_and_launch_mode_servers_stay_testable(adapter: str, args: list[str]) -> None:
    assert attach_refusal(_section(adapter, args)) is None
