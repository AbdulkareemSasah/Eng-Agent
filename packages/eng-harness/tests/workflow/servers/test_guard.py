"""Process guard (plan 0002 T7; spec 0002 AC15, section 4.4.2).

The Sasaah CSI fake runs as a real server process and answers `csi_launch`, `csi_status` and `csi_exit` as the S-12
inventory describes (its instance has the fixed pid 4242). The host programs themselves are an in-memory
`ProcessInspector`, so what the guard ends is observable without starting anything.
"""

import json
import logging
import os
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.store import LocationClass, ModelStateStore, Workspace
from mcp import types

from eng_harness.adapters._identity import IdentityStore
from eng_harness.errors import ToolFailed
from eng_harness.servers import CallEffect, ServerManager, ServersConfig
from eng_harness.servers._guard import ProcessGuard, StartedInstance
from eng_harness.servers._hostlock import HostLocks
from eng_harness.servers._launcher import LaunchedProcess, LaunchSpec, ProcessLauncher
from eng_harness.servers._platform import platform_inspector, platform_launcher
from eng_harness.servers._procinfo import ProcessIdentity

ConfigFactory = Callable[..., ServersConfig]
FAKE_PID = 4242  # the pid the CSI fake gives every instance it launches
ETABS = "ETABS.exe"
PRODUCTS = [
    ("ETABS", "ETABS.exe", "csi"),
    ("SAFE", "SAFE.exe", "csi_safe"),
    ("SAP2000", "SAP2000.exe", "csi_sap2000"),  # plan 0012 T3 / spec 0012 AC5
]


def _product_config(
    make_config: ConfigFactory, product: str, server_name: str, control: Path | None = None
) -> ServersConfig:
    cfg = make_config()
    if control is not None:
        data = json.loads(control.read_text()) if control.is_file() else {}
        data["product"] = product
        control.write_text(json.dumps(data))
    if product == "ETABS" and server_name == "csi":
        return cfg
    section = cfg.servers["csi"].model_copy(update={"product": product, "host_key": server_name})
    return ServersConfig(servers={server_name: section})


class FakeInspector:
    """Running processes by pid; `terminate` removes a matching one and remembers it."""

    def __init__(self) -> None:
        self.running: dict[int, ProcessIdentity] = {}
        self.kids: dict[int, list[ProcessIdentity]] = {}
        self.terminated: list[ProcessIdentity] = []

    def identity(self, pid: int) -> ProcessIdentity | None:
        """The running process with `pid`."""
        return self.running.get(pid)

    def alive(self, identity: ProcessIdentity) -> bool:
        """True when pid and start time match a running process."""
        found = self.running.get(identity.pid)
        return found is not None and found.started_at == identity.started_at

    def children(self, pid: int) -> list[ProcessIdentity]:
        """The configured children of `pid`."""
        return list(self.kids.get(pid, []))

    def snapshot(self, exe_names: list[str]) -> list[ProcessIdentity]:
        """Running processes whose image is in `exe_names`."""
        return [i for i in self.running.values() if i.exe_name in exe_names]

    def terminate(self, identity: ProcessIdentity) -> bool:
        """End a matching process."""
        if not self.alive(identity):
            return False
        del self.running[identity.pid]
        self.terminated.append(identity)
        return True


class Recording:
    """The `ServerManager` with a record of the tools sent through it."""

    def __init__(self, manager: ServerManager) -> None:
        self.manager = manager
        self.tools: list[str] = []

    def role_session(self, server: str, role: str) -> int:
        """Session counter of the role."""
        return self.manager.role_session(server, role)

    async def call(
        self, server: str, role: str, tool: str, arguments: Mapping[str, Any], effect: CallEffect
    ) -> types.CallToolResult:
        """Record and forward the call."""
        self.tools.append(tool)
        return await self.manager.call(server, role, tool, arguments, effect)


def _body(result: types.CallToolResult) -> dict[str, Any]:
    block = result.content[0]
    assert isinstance(block, types.TextContent)
    body: dict[str, Any] = json.loads(block.text)
    return body


def _arm(control: Path, *faults: dict[str, Any]) -> None:
    control.write_text(json.dumps({"faults": list(faults), "seed": {}}))


def _run(
    tmp_path: Path,
    config: ServersConfig,
    body: Callable[[ServerManager, ProcessGuard, FakeInspector], Any],
    *,
    host_exe: str = ETABS,
) -> None:
    inspector = FakeInspector()
    guard = ProcessGuard(inspector, tmp_path / "run", host_exes=[host_exe])

    async def scenario() -> None:
        async with ServerManager(config, tmp_path / "run", helpers=guard) as manager:
            await body(manager, guard, inspector)

    anyio.run(scenario)


async def _launch(
    manager: ServerManager,
    guard: ProcessGuard,
    inspector: FakeInspector,
    *,
    visible: bool,
    product: str = "ETABS",
    host_exe: str = ETABS,
    server: str = "csi",
) -> StartedInstance:
    """`csi_launch` as the adapter does it: snapshot, call, identify, record the launching role's session."""
    before = guard.snapshot()
    inspector.running[FAKE_PID] = ProcessIdentity(FAKE_PID, "t1", host_exe)
    reply = await manager.call(server, "main", "csi_launch", {"product": product, "visible": visible}, CallEffect.WRITE)
    assert _body(reply)["pid"] == FAKE_PID
    return guard.record_launch(
        manager, guard.identify_launch(before, named_pid=FAKE_PID), visible=visible, server=server
    )


@pytest.mark.parametrize(("product", "host_exe", "server"), PRODUCTS)
def test_close_only_started(
    tmp_path: Path, make_config: ConfigFactory, control: Path, product: str, host_exe: str, server: str
) -> None:
    async def body(manager: ServerManager, guard: ProcessGuard, inspector: FakeInspector) -> None:
        started = await _launch(
            manager, guard, inspector, visible=False, product=product, host_exe=host_exe, server=server
        )
        inspector.running[5000] = ProcessIdentity(5000, "t9", host_exe)  # an instance the run attached to: never passed
        reused = StartedInstance(pid=777, started_at="old", program=host_exe, visible=False)
        inspector.running[777] = ProcessIdentity(777, "new", host_exe)  # same pid, another process
        recording = Recording(manager)

        left = await guard.close_started(recording, [reused, started])

        assert left == []
        assert recording.tools == ["csi_status", "csi_exit"]  # the owned, current target is exited gracefully
        assert inspector.terminated == []
        assert set(inspector.running) == {FAKE_PID, 777, 5000}  # nothing else was touched; 777 did not match
        status = await manager.call(server, "main", "csi_status", {}, CallEffect.READ)
        assert _body(status)["current_target"] is None

    _run(tmp_path, _product_config(make_config, product, server, control), body, host_exe=host_exe)


@pytest.mark.parametrize(("product", "host_exe", "server"), PRODUCTS)
def test_close_after_timeout_falls_back(
    tmp_path: Path, make_config: ConfigFactory, control: Path, product: str, host_exe: str, server: str
) -> None:
    async def body(manager: ServerManager, guard: ProcessGuard, inspector: FakeInspector) -> None:
        started = await _launch(
            manager, guard, inspector, visible=False, product=product, host_exe=host_exe, server=server
        )
        before = manager.role_session(server, "main")
        _arm(control, {"fault": "timeout_before_apply", "tool": "csi_list_points"})
        reply = await manager.call(server, "main", "csi_list_points", {}, CallEffect.READ)  # a read times out
        assert _body(reply)["code"] == "timeout"
        assert manager.role_session(server, "main") == before + 1
        recording = Recording(manager)

        left = await guard.close_started(recording, [started])

        assert left == []
        assert recording.tools == []  # launch ownership is lost: not even csi_status is sent
        assert inspector.terminated == [ProcessIdentity(FAKE_PID, "t1", host_exe)]

    _run(tmp_path, _product_config(make_config, product, server, control), body, host_exe=host_exe)


@pytest.mark.parametrize(("product", "host_exe", "server"), PRODUCTS)
def test_visible_instance_left_open(
    tmp_path: Path, make_config: ConfigFactory, control: Path, product: str, host_exe: str, server: str
) -> None:
    async def body(manager: ServerManager, guard: ProcessGuard, inspector: FakeInspector) -> None:
        started = await _launch(
            manager, guard, inspector, visible=True, product=product, host_exe=host_exe, server=server
        )
        manager.invalidate_session(server, "main")  # a reconnect ends launch ownership too
        recording = Recording(manager)

        for _ in range(2):  # idempotent
            assert await guard.close_started(recording, [started]) == [started]

        assert recording.tools == []
        assert inspector.terminated == []
        listed = json.loads((tmp_path / "run" / "hosts" / "left_open.json").read_text())
        assert listed == [{"pid": FAKE_PID, "started_at": "t1", "program": host_exe}]

    _run(tmp_path, _product_config(make_config, product, server, control), body, host_exe=host_exe)


@pytest.mark.parametrize(("product", "host_exe", "server"), PRODUCTS)
def test_other_current_target_falls_back(
    tmp_path: Path, make_config: ConfigFactory, control: Path, product: str, host_exe: str, server: str
) -> None:
    async def body(manager: ServerManager, guard: ProcessGuard, inspector: FakeInspector) -> None:
        started = await _launch(
            manager, guard, inspector, visible=False, product=product, host_exe=host_exe, server=server
        )
        await manager.call(server, "main", "csi_attach", {"pid": 9999, "product": product}, CallEffect.WRITE)
        recording = Recording(manager)

        await guard.close_started(recording, [started])
        await guard.close_started(recording, [started])  # the instance is gone now: ignored

        assert recording.tools == ["csi_status"]  # the current target is another instance: no csi_exit
        assert inspector.terminated == [ProcessIdentity(FAKE_PID, "t1", host_exe)]

    _run(tmp_path, _product_config(make_config, product, server, control), body, host_exe=host_exe)


@pytest.mark.parametrize(("product", "host_exe", "server"), PRODUCTS)
def test_exit_refused_falls_back(
    tmp_path: Path, make_config: ConfigFactory, control: Path, product: str, host_exe: str, server: str
) -> None:
    async def body(manager: ServerManager, guard: ProcessGuard, inspector: FakeInspector) -> None:
        started = await _launch(
            manager, guard, inspector, visible=False, product=product, host_exe=host_exe, server=server
        )
        # A re-attachment the guard was not told about: the server answers not_launched_by_server to csi_exit.
        await manager.call(server, "main", "csi_attach", {"pid": FAKE_PID, "product": product}, CallEffect.WRITE)
        recording = Recording(manager)

        await guard.close_started(recording, [started])

        assert recording.tools == ["csi_status", "csi_exit"]
        assert inspector.terminated == [ProcessIdentity(FAKE_PID, "t1", host_exe)]

    _run(tmp_path, _product_config(make_config, product, server, control), body, host_exe=host_exe)


@pytest.mark.parametrize(("product", "host_exe", "server"), PRODUCTS)
def test_crash_ends_launch_ownership(
    tmp_path: Path, make_config: ConfigFactory, control: Path, product: str, host_exe: str, server: str
) -> None:
    async def body(manager: ServerManager, guard: ProcessGuard, inspector: FakeInspector) -> None:
        started = await _launch(
            manager, guard, inspector, visible=False, product=product, host_exe=host_exe, server=server
        )
        before = manager.role_session(server, "main")
        _arm(control, {"fault": "crash_during_call", "tool": "csi_list_points"})
        with pytest.raises(ToolFailed):
            await manager.call(server, "main", "csi_list_points", {}, CallEffect.READ)
        assert manager.role_session(server, "main") == before + 1
        recording = Recording(manager)

        await guard.close_started(recording, [started])

        assert recording.tools == []
        assert inspector.terminated == [ProcessIdentity(FAKE_PID, "t1", host_exe)]

    _run(tmp_path, _product_config(make_config, product, server, control), body, host_exe=host_exe)


def test_session_counter_is_per_role(tmp_path: Path, make_config: ConfigFactory) -> None:
    async def body(manager: ServerManager, guard: ProcessGuard, inspector: FakeInspector) -> None:
        await manager.call("csi", "main", "csi_status", {}, CallEffect.READ)
        await manager.call("csi", "long", "csi_status", {}, CallEffect.READ)
        manager.invalidate_session("csi", "main")
        assert (manager.role_session("csi", "main"), manager.role_session("csi", "long")) == (1, 0)

    _run(tmp_path, make_config(), body)


@pytest.mark.parametrize("others", [[], [("ETABS.exe", 8)], [("ETABS.exe", 8), ("ETABS.exe", 9)]])
def test_identify_launch_needs_exactly_the_named_new_instance(others: list[tuple[str, int]], tmp_path: Path) -> None:
    inspector = FakeInspector()
    guard = ProcessGuard(inspector, tmp_path, host_exes=[ETABS])
    old = ProcessIdentity(7, "t0", ETABS)
    inspector.running[7] = old
    before = guard.snapshot()
    for name, pid in others:
        inspector.running[pid] = ProcessIdentity(pid, "t2", name)
    # Zero, or several, candidates are refused; so is one that is not the pid the reply names.
    for named in (7, 99):
        with pytest.raises(ContractError, match="launched instance not identified") as refused:
            guard.identify_launch(before, named_pid=named)
        assert refused.value.detail.code is ErrorCode.CONFLICT
    if len(others) == 1:
        assert guard.identify_launch(before, named_pid=8) == ProcessIdentity(8, "t2", ETABS)
    else:
        with pytest.raises(ContractError, match="not identified"):
            guard.identify_launch(before, named_pid=8)


class AnyPidInspector(FakeInspector):
    """Every job member has the same two children: a helper process and a host program."""

    def children(self, pid: int) -> list[ProcessIdentity]:
        """The helper and the host."""
        return [ProcessIdentity(300, "h1", "helper.exe"), ProcessIdentity(301, "h2", ETABS)]


def test_helpers_are_terminated_at_server_stop(tmp_path: Path, make_config: ConfigFactory) -> None:
    inspector = AnyPidInspector()
    helper, host = inspector.children(0)
    inspector.running.update({300: helper, 301: host})
    guard = ProcessGuard(inspector, tmp_path / "run", host_exes=[ETABS])

    async def scenario() -> None:
        async with ServerManager(make_config(), tmp_path / "run", helpers=guard) as manager:
            await manager.call("csi", "main", "csi_status", {}, CallEffect.READ)
            assert inspector.terminated == []  # recorded after the call, ended only when the server stops

    anyio.run(scenario)
    assert inspector.terminated == [helper]  # the host program is not a helper
    assert 301 in inspector.running


class CaseInspector(FakeInspector):
    """Every job member has one child whose image name differs from the configured host name only in case."""

    def children(self, pid: int) -> list[ProcessIdentity]:
        """The host program with another letter case."""
        return [ProcessIdentity(301, "h2", ETABS.lower())]


def test_host_name_is_compared_without_case(tmp_path: Path, make_config: ConfigFactory) -> None:
    inspector = CaseInspector()
    host = inspector.children(0)[0]
    inspector.running[301] = host
    guard = ProcessGuard(inspector, tmp_path / "run", host_exes=[ETABS])

    async def scenario() -> None:
        async with ServerManager(make_config(), tmp_path / "run", helpers=guard) as manager:
            await manager.call("csi", "main", "csi_status", {}, CallEffect.READ)

    anyio.run(scenario)
    assert inspector.terminated == []  # a host instance is closed only by `close_started`
    assert 301 in inspector.running


class BrokenChildren(FakeInspector):
    """An inspector whose child enumeration fails like a failed Win32 call."""

    def children(self, pid: int) -> list[ProcessIdentity]:
        """Always fail."""
        raise OSError("enumeration failed")


def test_failed_helper_observation_does_not_break_calls_or_stop(tmp_path: Path, make_config: ConfigFactory) -> None:
    guard = ProcessGuard(BrokenChildren(), tmp_path / "run", host_exes=[ETABS])
    stopped: list[bool] = []

    async def scenario() -> None:
        async with ServerManager(make_config(), tmp_path / "run", helpers=guard) as manager:
            reply = await manager.call("csi", "main", "csi_status", {}, CallEffect.READ)
            assert not reply.is_error
            stopped.append(True)

    anyio.run(scenario)
    assert stopped == [True]


class DeniedInspector(FakeInspector):
    """Ending the first process is refused (an elevated host)."""

    def terminate(self, identity: ProcessIdentity) -> bool:
        """Refuse pid 100, end the others."""
        if identity.pid == 100:
            raise PermissionError("access denied")
        return super().terminate(identity)


def test_failed_terminate_is_listed_and_the_rest_is_closed(tmp_path: Path, make_config: ConfigFactory) -> None:
    inspector = DeniedInspector()
    guard = ProcessGuard(inspector, tmp_path / "run", host_exes=[ETABS])
    first = StartedInstance(pid=100, started_at="a", program=ETABS, visible=False)
    second = StartedInstance(pid=200, started_at="b", program=ETABS, visible=False)
    inspector.running.update({100: first.identity, 200: second.identity})

    async def scenario() -> None:
        async with ServerManager(make_config(), tmp_path / "run", helpers=guard) as manager:
            left = await guard.close_started(Recording(manager), [first, second])
            assert left == [first]

    anyio.run(scenario)
    assert inspector.terminated == [second.identity]
    listed = json.loads((tmp_path / "run" / "hosts" / "left_open.json").read_text())
    assert listed == [{"pid": 100, "started_at": "a", "program": ETABS}]


def test_graceful_exit_clears_an_earlier_left_open(tmp_path: Path, make_config: ConfigFactory) -> None:
    async def body(manager: ServerManager, guard: ProcessGuard, inspector: FakeInspector) -> None:
        started = await _launch(manager, guard, inspector, visible=True)
        await manager.call("csi", "main", "csi_attach", {"pid": 9999, "product": "ETABS"}, CallEffect.WRITE)
        recording = Recording(manager)
        assert await guard.close_started(recording, [started]) == [started]  # another target is current
        listing = tmp_path / "run" / "hosts" / "left_open.json"
        assert listing.exists()

        await manager.call("csi", "main", "csi_launch", {"product": "ETABS", "visible": True}, CallEffect.WRITE)
        assert await guard.close_started(recording, [started]) == []  # now the current target: exited gracefully

        assert recording.tools[-1] == "csi_exit"
        assert json.loads(listing.read_text()) == []

    _run(tmp_path, make_config(), body)


# ---- safe-mcp (plan 0017 T3; spec 0017 AC7, section 4.2) -------------------------------------------
# The guard suite against the new adapter: the server process drives one SAFE instance for its whole
# life, so the launch below snapshots the guard, reads the bound pid from `safe_get_server_info` and
# confirms it by before/after snapshot, exactly as the session does. A `safe-mcp` server has no exit
# tool: a hidden launched instance is ended by the guard fallback, a visible one is left open and
# listed, and launch ownership still decides between them.

SAFE_FAKE = Path(__file__).resolve().parents[2] / "fakes" / "safe_mcp" / "server.py"
SAFE_EXE = "SAFE.exe"


def _safe_config(control: Path, tmp_path: Path) -> ServersConfig:
    """One `safe` server (the single `main` role) driving the SAFE fake (spec 0017 section 4.1 shape)."""
    # Validated from a plain dict in one pass: a second pass would re-read the normalized pin.
    return ServersConfig.model_validate(
        {
            "servers": {
                "safe": {
                    "adapter": "safe-mcp",
                    "command": sys.executable,
                    "args": [
                        str(SAFE_FAKE),
                        "--toolsets",
                        "core,read,file,define,edit,loads,analysis,results,tables",
                        "--host-mode",
                        "launch",
                        "--timeout-fast",
                        "5",
                        "--timeout-normal",
                        "30",
                        "--timeout-long",
                        "60",
                        "--include-unverified",
                        "--workspace",
                        str(tmp_path),
                        "--plans-dir",
                        str(tmp_path),
                    ],
                    "env": {"SAFE_MCP_FAKE_CONTROL": str(control)},
                    "audit_log": False,
                    "client_grace_s": 5,
                    "max_restarts_per_run": 1,
                    "shutdown_grace_s": 5,
                    "build": {"server_commit": "9" * 40, "uv_lock_sha256": "8" * 64, "version": "0.1.0"},
                    "host_key": "safe",
                    "product": "SAFE",
                    "roles": {"main": {"classes": ["session", "call", "long"], "call_timeout_s": 30}},
                }
            }
        }
    )


def _safe_body(result: types.CallToolResult) -> dict[str, Any]:
    """The JSON envelope of a fake reply (the one text block)."""
    block = result.content[0]
    assert isinstance(block, types.TextContent)
    body: dict[str, Any] = json.loads(block.text)
    return body


async def _safe_launch(
    manager: ServerManager, guard: ProcessGuard, inspector: FakeInspector, *, visible: bool
) -> StartedInstance:
    """Bind the fake's instance: snapshot, read the bound pid from the server, confirm it, record it."""
    before = guard.snapshot()
    reply = await manager.call("safe", "main", "safe_get_server_info", {}, CallEffect.READ)
    assert not reply.is_error
    running = _safe_body(reply)["data"]["running_instances"]
    assert len(running) == 1  # launch mode binds exactly one instance (spec 0017 section 4.2)
    pid = running[0]["pid"]
    inspector.running[pid] = ProcessIdentity(pid, "t1", SAFE_EXE)  # the host the server bound
    return guard.record_launch(manager, guard.identify_launch(before, named_pid=pid), visible=visible, server="safe")


def _safe_run(tmp_path: Path, control: Path, body: Callable[[ServerManager, ProcessGuard, FakeInspector], Any]) -> None:
    inspector = FakeInspector()
    guard = ProcessGuard(inspector, tmp_path / "run", host_exes=[SAFE_EXE])

    async def scenario() -> None:
        async with ServerManager(_safe_config(control, tmp_path), tmp_path / "run", helpers=guard) as manager:
            await body(manager, guard, inspector)

    anyio.run(scenario)


def test_safe_close_only_started(tmp_path: Path, control: Path) -> None:
    """AC7: only the started hidden instance is ended; a foreign live instance is never touched."""

    async def body(manager: ServerManager, guard: ProcessGuard, inspector: FakeInspector) -> None:
        started = await _safe_launch(manager, guard, inspector, visible=False)
        inspector.running[5000] = ProcessIdentity(5000, "t9", SAFE_EXE)  # an instance the run never started

        assert await guard.close_started(manager, [started]) == []
        assert inspector.terminated == [ProcessIdentity(started.pid, "t1", SAFE_EXE)]
        assert 5000 in inspector.running
        assert not (tmp_path / "run" / "hosts" / "left_open.json").exists()

    _safe_run(tmp_path, control, body)


def test_safe_visible_instance_left_open(tmp_path: Path, control: Path) -> None:
    """AC7: a launched visible instance is left running and listed; closing is idempotent."""

    async def body(manager: ServerManager, guard: ProcessGuard, inspector: FakeInspector) -> None:
        started = await _safe_launch(manager, guard, inspector, visible=True)

        for _ in range(2):  # idempotent
            assert await guard.close_started(manager, [started]) == [started]

        assert inspector.terminated == []
        listed = json.loads((tmp_path / "run" / "hosts" / "left_open.json").read_text())
        assert listed == [{"pid": started.pid, "started_at": "t1", "program": SAFE_EXE}]

    _safe_run(tmp_path, control, body)


def test_safe_close_after_session_loss_terminates(tmp_path: Path, control: Path) -> None:
    """AC7: when the role session is lost, launch ownership is gone: the hidden instance is terminated."""

    async def body(manager: ServerManager, guard: ProcessGuard, inspector: FakeInspector) -> None:
        started = await _safe_launch(manager, guard, inspector, visible=False)
        manager.invalidate_session("safe", "main")  # a reconnect ends launch ownership

        assert await guard.close_started(manager, [started]) == []
        assert inspector.terminated == [ProcessIdentity(started.pid, "t1", SAFE_EXE)]

    _safe_run(tmp_path, control, body)


# ---- Plan 0016 T3: close only what this run started on the etabs-mcp server (AC5) ----

_T3_FAKE = Path(__file__).resolve().parents[2] / "fakes" / "etabs_mcp" / "server.py"
_T3_COMMIT = "cfa7b2b0b660bb182163efa8787a02d141de4961"  # the pinned etabs-mcp commit (plan 0016 T1)
_T3_START = 1_700_000_000_000
_T3_HOST_PID = 4242  # the pid the fake binds (spec 0016 section 4.3: one instance, no target)


class _T3StartSpy:
    """Records every server start; delegates to the platform launcher (public API only)."""

    def __init__(self, inner: ProcessLauncher) -> None:
        self._inner = inner
        self.specs: list[LaunchSpec] = []
        self.processes: list[LaunchedProcess] = []

    def start(self, spec: LaunchSpec) -> LaunchedProcess:
        """Start `spec` and record the spec and process."""
        process = self._inner.start(spec)
        self.specs.append(spec)
        self.processes.append(process)
        return process


class _T3Inspector:
    """Running host processes, seeded by the test; `terminate` removes a matching one."""

    def __init__(self) -> None:
        self.running: dict[int, ProcessIdentity] = {}

    def seed(self, pid: int, started_at: str, exe: str = "ETABS.exe") -> ProcessIdentity:
        """Mark `pid` as a running host process."""
        identity = ProcessIdentity(pid, started_at, exe)
        self.running[pid] = identity
        return identity

    def identity(self, pid: int) -> ProcessIdentity | None:
        """The running process with `pid`."""
        return self.running.get(pid)

    def alive(self, identity: ProcessIdentity) -> bool:
        """True when pid and start time match a running process."""
        return self.running.get(identity.pid) == identity

    def children(self, pid: int) -> list[ProcessIdentity]:
        """The fake's host processes have no children."""
        return []

    def snapshot(self, exe_names: list[str]) -> list[ProcessIdentity]:
        """Running processes whose image is in `exe_names`."""
        return [item for item in self.running.values() if item.exe_name in exe_names]

    def terminate(self, identity: ProcessIdentity) -> bool:
        """End a matching process."""
        if not self.alive(identity):
            return False
        del self.running[identity.pid]
        return True


@pytest.mark.parametrize(("mode", "visible"), [("launch", False), ("launch", True), ("attach", False)])
def test_etabs_close_only_started(tmp_path: Path, mode: str, visible: bool) -> None:
    """AC5: a launched instance closes by server stop; an attached one is never closed; a visible one is left open."""
    from eng_harness.adapters.etabs_mcp._session_ops import EtabsHostPort  # fails until T3

    control = tmp_path / "etabs_control.json"
    control.write_text(json.dumps({"faults": [], "seed": {}}))
    server_workspace = tmp_path / "srvws"
    flags = ["--toolsets", "core,read", "--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200"]
    if mode == "launch":
        flags += ["--host-mode", "launch", "--workspace", str(server_workspace)]
    else:
        flags += ["--host-mode", "attach", "--host-instance", str(_T3_HOST_PID)]
    if visible:
        flags.append("--keep-host-on-exit")
    config = ServersConfig.model_validate(
        {
            "servers": {
                "etabs_mcp": {
                    "adapter": "etabs-mcp",
                    "command": sys.executable,
                    "args": [str(_T3_FAKE), *flags],
                    "env": {"ETABS_MCP_FAKE_CONTROL": str(control)},
                    "client_grace_s": 5,
                    "max_restarts_per_run": 1,
                    "shutdown_grace_s": 5,
                    "build": {
                        "server_commit": _T3_COMMIT,
                        "uv_lock_sha256": "1" * 64,
                        "version": "0.1.0",
                    },
                    "host_key": "etabs",
                    "audit_log": False,
                    "roles": {"main": {"classes": ["session", "call", "long"], "call_timeout_s": 30}},
                }
            },
            "host_programs": {"etabs": {"executables": ["ETABS.exe"]}},
        }
    )
    clock = FixedClock(_T3_START)
    ids = SeededIdSource(b"guard", clock)
    inspector = _T3Inspector()
    workspace = Workspace(root=tmp_path / "ws", classification=LocationClass.LOCAL)
    states = ModelStateStore(workspace, clock)
    run_dir = tmp_path / "run"
    spy = _T3StartSpy(platform_launcher(platform_inspector()))
    manager = ServerManager(config, run_dir, launcher=spy)
    port = EtabsHostPort(
        identity=IdentityStore(workspace=workspace, states=states, ids=ids),
        sessions=manager,
        inspector=inspector,
        locks=HostLocks(
            tmp_path / "locks",
            run_id="b692",
            engine=ProcessIdentity(os.getpid(), "t0", "python"),
            clock=clock,
        ),
        clock=clock,
        ids=ids,
        run_dir=run_dir,
        files={},
        server="etabs_mcp",
        config=config.servers["etabs_mcp"],
    )

    async def body() -> None:
        async with manager:
            if mode == "launch":
                await manager.call("etabs_mcp", "main", "etabs_get_model_status", {}, CallEffect.READ)
                record = {
                    "host_pid": _T3_HOST_PID,
                    "server_pid": spy.processes[-1].pid,
                    "exe_path": "C:\\ETABS\\ETABS.exe",
                    "version": "22.0",
                    "launched_at": "2026-01-01T00:00:00Z",
                    "host_created_at": None,
                    "server_created_at": None,
                    "server_exe_path": None,
                    "hidden_window": None,
                    "unsaved_model": None,
                }
                state_dir = server_workspace / ".eng" / "state"
                state_dir.mkdir(parents=True, exist_ok=True)
                (state_dir / "instances.json").write_text(json.dumps({"instances": [record]}))
            inspector.seed(_T3_HOST_PID, "t1")
            instance = await port.ensure_launched()
            await port.close_started("etabs", [instance])
            await port.close_started("etabs", [instance])  # idempotent
            listing = run_dir / "hosts" / "left_open.json"
            if mode == "launch" and not visible:
                assert spy.processes[-1].wait(10) is not None
                assert not listing.exists()
            elif mode == "launch":
                assert spy.processes[-1].wait(0) is None
                assert json.loads(listing.read_text()) == [
                    {"pid": _T3_HOST_PID, "started_at": "t1", "program": "etabs"}
                ]
            else:
                assert spy.processes == []  # attach mode never starts a server
                assert not listing.exists()

    anyio.run(body)


# ---- sap2000-mcp (plan 0018 T3; spec 0018 AC7, section 4.2) -------------------------------------
# The guard suite against the new adapter: the server process drives one SAP2000 instance for its
# whole life, so the launch below snapshots the guard, reads the bound pid from
# `sap_get_server_info` and confirms it by before/after snapshot, exactly as the session does. A
# `sap2000-mcp` server has no exit tool: a hidden launched instance is ended by the guard
# fallback, a visible one is left open and listed, and launch ownership still decides between them.

SAP2000_FAKE = Path(__file__).resolve().parents[2] / "fakes" / "sap2000_mcp" / "server.py"
SAP2000_EXE = "SAP2000.exe"


def _sap2000_config(control: Path, tmp_path: Path) -> ServersConfig:
    """One `sap2000` server (the single `main` role) driving the SAP2000 fake (spec 0018 section 4.1 shape)."""
    # Validated from a plain dict in one pass: a second pass would re-read the normalized pin.
    return ServersConfig.model_validate(
        {
            "servers": {
                "sap2000": {
                    "adapter": "sap2000-mcp",
                    "command": sys.executable,
                    "args": [
                        str(SAP2000_FAKE),
                        "--toolsets",
                        "core,read,results,file,define,edit,loads,analysis,tables,host_design",
                        "--host-mode",
                        "launch",
                        "--timeout-fast",
                        "5",
                        "--timeout-normal",
                        "30",
                        "--timeout-long",
                        "60",
                        "--include-unverified",
                        "--workspace",
                        str(tmp_path),
                        "--plans-dir",
                        str(tmp_path),
                    ],
                    "env": {"SAP2000_MCP_FAKE_CONTROL": str(control)},
                    "audit_log": False,
                    "client_grace_s": 5,
                    "max_restarts_per_run": 1,
                    "shutdown_grace_s": 5,
                    "build": {"server_commit": "9" * 40, "uv_lock_sha256": "8" * 64, "version": "0.1.0"},
                    "host_key": "sap2000",
                    "product": "SAP2000",
                    "roles": {"main": {"classes": ["session", "call", "long"], "call_timeout_s": 30}},
                }
            }
        }
    )


def _sap2000_body(result: types.CallToolResult) -> dict[str, Any]:
    """The JSON envelope of a fake reply (the one text block)."""
    block = result.content[0]
    assert isinstance(block, types.TextContent)
    body: dict[str, Any] = json.loads(block.text)
    return body


async def _sap2000_launch(
    manager: ServerManager, guard: ProcessGuard, inspector: FakeInspector, *, visible: bool
) -> StartedInstance:
    """Bind the fake's instance: snapshot, read the bound pid from the server, confirm it, record it."""
    before = guard.snapshot()
    reply = await manager.call("sap2000", "main", "sap_get_server_info", {}, CallEffect.READ)
    assert not reply.is_error
    running = _sap2000_body(reply)["data"]["running_instances"]
    assert len(running) == 1  # launch mode binds exactly one instance (spec 0018 section 4.2)
    pid = running[0]["pid"]
    inspector.running[pid] = ProcessIdentity(pid, "t1", SAP2000_EXE)  # the host the server bound
    return guard.record_launch(manager, guard.identify_launch(before, named_pid=pid), visible=visible, server="sap2000")


def _sap2000_run(
    tmp_path: Path, control: Path, body: Callable[[ServerManager, ProcessGuard, FakeInspector], Any]
) -> None:
    inspector = FakeInspector()
    guard = ProcessGuard(inspector, tmp_path / "run", host_exes=[SAP2000_EXE])

    async def scenario() -> None:
        async with ServerManager(_sap2000_config(control, tmp_path), tmp_path / "run", helpers=guard) as manager:
            await body(manager, guard, inspector)

    anyio.run(scenario)


def test_sap2000_close_only_started(tmp_path: Path, control: Path) -> None:
    """AC7: only the started hidden instance is ended; a foreign live instance is never touched."""

    async def body(manager: ServerManager, guard: ProcessGuard, inspector: FakeInspector) -> None:
        started = await _sap2000_launch(manager, guard, inspector, visible=False)
        inspector.running[5000] = ProcessIdentity(5000, "t9", SAP2000_EXE)  # an instance the run never started

        assert await guard.close_started(manager, [started]) == []
        assert inspector.terminated == [ProcessIdentity(started.pid, "t1", SAP2000_EXE)]
        assert 5000 in inspector.running
        assert not (tmp_path / "run" / "hosts" / "left_open.json").exists()

    _sap2000_run(tmp_path, control, body)


def test_sap2000_visible_instance_left_open(tmp_path: Path, control: Path) -> None:
    """AC7: a launched visible instance is left running and listed; closing is idempotent."""

    async def body(manager: ServerManager, guard: ProcessGuard, inspector: FakeInspector) -> None:
        started = await _sap2000_launch(manager, guard, inspector, visible=True)

        for _ in range(2):  # idempotent
            assert await guard.close_started(manager, [started]) == [started]

        assert inspector.terminated == []
        listed = json.loads((tmp_path / "run" / "hosts" / "left_open.json").read_text())
        assert listed == [{"pid": started.pid, "started_at": "t1", "program": SAP2000_EXE}]

    _sap2000_run(tmp_path, control, body)


def test_sap2000_close_after_session_loss_terminates(tmp_path: Path, control: Path) -> None:
    """AC7: when the role session is lost, launch ownership is gone: the hidden instance is terminated."""

    async def body(manager: ServerManager, guard: ProcessGuard, inspector: FakeInspector) -> None:
        started = await _sap2000_launch(manager, guard, inspector, visible=False)
        manager.invalidate_session("sap2000", "main")  # a reconnect ends launch ownership

        assert await guard.close_started(manager, [started]) == []
        assert inspector.terminated == [ProcessIdentity(started.pid, "t1", SAP2000_EXE)]

    _sap2000_run(tmp_path, control, body)


# ---- Blocker 5: a shared run_dir's left_open.json is merged, never clobbered by another section ----
# In a multi-section run every child shares `run_dir`, so `hosts/left_open.json` may already hold
# another guard's (or EtabsHostPort's) entries. Closing SAFE must keep those rows and only
# add/remove its own.


class _StubSessions:
    """Sessions stand-in for a guard with no recorded launches: `_exit` never reaches a call."""

    def role_session(self, server: str, role: str) -> int:
        """Session counter of the role."""
        return 0

    async def call(
        self, server: str, role: str, tool: str, arguments: Mapping[str, Any], effect: CallEffect
    ) -> types.CallToolResult:
        """Never called: no launch was recorded, so there is nothing to exit gracefully."""
        raise AssertionError(f"unexpected sessions call: {tool}")


def _seeded_run_dir(tmp_path: Path, etabs_entry: dict[str, Any]) -> tuple[Path, Path]:
    """A run_dir whose `hosts/left_open.json` already lists a visible ETABS instance."""
    run_dir = tmp_path / "run"
    listing = run_dir / "hosts" / "left_open.json"
    listing.parent.mkdir(parents=True)
    listing.write_text(json.dumps([etabs_entry]))
    return run_dir, listing


def test_left_open_preserves_other_entry_on_clean_exit_and_empty_close(tmp_path: Path) -> None:
    etabs_entry = {"pid": 101, "started_at": "e1", "program": ETABS}
    run_dir, listing = _seeded_run_dir(tmp_path, etabs_entry)
    guard = ProcessGuard(FakeInspector(), run_dir, host_exes=[SAFE_EXE])  # SAFE already exited: pid not running
    safe = StartedInstance(pid=202, started_at="s1", program=SAFE_EXE, visible=True)
    sessions = _StubSessions()

    async def scenario() -> None:
        assert await guard.close_started(sessions, [safe]) == []  # clean exit removes nothing of ETABS's
        assert json.loads(listing.read_text()) == [etabs_entry]
        assert await guard.close_started(sessions, []) == []  # started nothing: listing untouched
        assert json.loads(listing.read_text()) == [etabs_entry]

    anyio.run(scenario)


def test_left_open_merges_own_entry_and_removes_only_it(tmp_path: Path) -> None:
    etabs_entry = {"pid": 101, "started_at": "e1", "program": ETABS}
    safe_entry = {"pid": 202, "started_at": "s1", "program": SAFE_EXE}
    run_dir, listing = _seeded_run_dir(tmp_path, etabs_entry)
    inspector = FakeInspector()
    inspector.running[202] = ProcessIdentity(202, "s1", SAFE_EXE)  # SAFE visible and still running
    guard = ProcessGuard(inspector, run_dir, host_exes=[SAFE_EXE])
    safe = StartedInstance(pid=202, started_at="s1", program=SAFE_EXE, visible=True)
    sessions = _StubSessions()

    async def scenario() -> None:
        assert await guard.close_started(sessions, [safe]) == [safe]  # visible SAFE left open, listed beside ETABS
        assert json.loads(listing.read_text()) == [etabs_entry, safe_entry]

        del inspector.running[202]  # SAFE exits; closing again removes only SAFE's row
        assert await guard.close_started(sessions, [safe]) == []
        assert json.loads(listing.read_text()) == [etabs_entry]

    anyio.run(scenario)


# ---- Malformed/non-list/mixed shared left_open.json is quarantined, then replaced ----
# Coordinator decision: preserve the exact original bytes in a unique sibling backup before
# atomically replacing the listing; valid rows of a mixed list survive and newly open hosts
# are recorded. Unreadable input or a failed backup never overwrites the listing: warn and
# retain the current records separately.


def _left_open_backups(listing: Path) -> list[Path]:
    """The quarantine backups beside `listing`, oldest first by name."""
    return sorted(listing.parent.glob("left_open.json.bak-*"))


def _left_open_unapplied(listing: Path) -> list[Path]:
    """The separately retained record files beside `listing`."""
    return sorted(listing.parent.glob("left_open.json.unapplied-*"))


@pytest.mark.parametrize(
    "payload",
    [b"{not json", b'{"not": "a list"}'],
    ids=["malformed-json", "non-list-json"],
)
def test_left_open_malformed_listing_is_quarantined_with_warning(
    tmp_path: Path, payload: bytes, caplog: pytest.LogCaptureFixture
) -> None:
    etabs_entry = {"pid": 101, "started_at": "e1", "program": ETABS}
    run_dir, listing = _seeded_run_dir(tmp_path, etabs_entry)
    listing.write_bytes(payload)
    inspector = FakeInspector()
    inspector.running[202] = ProcessIdentity(202, "s1", SAFE_EXE)  # visible SAFE left open by this guard
    guard = ProcessGuard(inspector, run_dir, host_exes=[SAFE_EXE])
    safe = StartedInstance(pid=202, started_at="s1", program=SAFE_EXE, visible=True)
    sessions = _StubSessions()
    left: list[StartedInstance] = []

    async def scenario() -> None:
        left.extend(await guard.close_started(sessions, [safe]))

    with caplog.at_level(logging.WARNING, logger="eng_harness.servers._guard"):
        anyio.run(scenario)

    assert left == [safe]
    safe_entry = {"pid": 202, "started_at": "s1", "program": SAFE_EXE}
    assert json.loads(listing.read_text()) == [safe_entry]  # replaced, newly open host recorded
    backups = _left_open_backups(listing)
    assert len(backups) == 1
    assert backups[0].read_bytes() == payload  # exact original bytes quarantined
    assert str(listing) in caplog.text
    assert str(backups[0]) in caplog.text
    assert "backed up" in caplog.text


def test_left_open_mixed_listing_is_quarantined_keeping_valid_rows(tmp_path: Path) -> None:
    etabs_entry = {"pid": 101, "started_at": "e1", "program": ETABS}
    other_entry = {"pid": 303, "started_at": "x1", "program": "SAP2000.exe"}
    run_dir, listing = _seeded_run_dir(tmp_path, etabs_entry)
    payload = json.dumps(
        [etabs_entry, "junk", 42, None, {"pid": "bad", "started_at": "z", "program": "nope"}, other_entry]
    ).encode()
    listing.write_bytes(payload)
    inspector = FakeInspector()
    inspector.running[202] = ProcessIdentity(202, "s1", SAFE_EXE)
    guard = ProcessGuard(inspector, run_dir, host_exes=[SAFE_EXE])
    safe = StartedInstance(pid=202, started_at="s1", program=SAFE_EXE, visible=True)
    safe_entry = {"pid": 202, "started_at": "s1", "program": SAFE_EXE}

    async def scenario() -> None:
        assert await guard.close_started(_StubSessions(), [safe]) == [safe]

    anyio.run(scenario)

    assert json.loads(listing.read_text()) == [etabs_entry, other_entry, safe_entry]
    backups = _left_open_backups(listing)
    assert len(backups) == 1
    assert backups[0].read_bytes() == payload  # exact bytes, invalid rows only in the backup


def test_left_open_backup_failure_never_overwrites_and_retains_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    payload = b"{not json"
    run_dir, listing = _seeded_run_dir(tmp_path, {"pid": 101, "started_at": "e1", "program": ETABS})
    listing.write_bytes(payload)
    original_write_bytes = Path.write_bytes

    def denied_backup(self: Path, data: bytes) -> int:
        if ".bak-" in self.name:
            raise PermissionError("simulated backup denied")
        return original_write_bytes(self, data)

    monkeypatch.setattr(Path, "write_bytes", denied_backup)
    inspector = FakeInspector()
    inspector.running[202] = ProcessIdentity(202, "s1", SAFE_EXE)
    guard = ProcessGuard(inspector, run_dir, host_exes=[SAFE_EXE])
    safe = StartedInstance(pid=202, started_at="s1", program=SAFE_EXE, visible=True)
    safe_entry = {"pid": 202, "started_at": "s1", "program": SAFE_EXE}
    left: list[StartedInstance] = []

    async def scenario() -> None:
        left.extend(await guard.close_started(_StubSessions(), [safe]))

    with caplog.at_level(logging.WARNING, logger="eng_harness.servers._guard"):
        anyio.run(scenario)

    assert left == [safe]
    assert listing.read_bytes() == payload  # never overwritten: backup failed first
    assert _left_open_backups(listing) == []
    retained = _left_open_unapplied(listing)
    assert len(retained) == 1
    assert json.loads(retained[0].read_text()) == [safe_entry]  # current records kept separately
    assert str(listing) in caplog.text
    assert "could not be backed up" in caplog.text
    assert "preserved" in caplog.text
    assert "retained separately" in caplog.text


def test_left_open_unreadable_listing_is_preserved_with_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    etabs_entry = {"pid": 101, "started_at": "e1", "program": ETABS}
    run_dir, listing = _seeded_run_dir(tmp_path, etabs_entry)
    payload = listing.read_bytes()
    original_read_bytes_impl = Path.read_bytes

    def denied_read_bytes(self: Path) -> bytes:
        if self.name == "left_open.json":
            raise PermissionError("simulated permission denied")
        return original_read_bytes_impl(self)

    monkeypatch.setattr(Path, "read_bytes", denied_read_bytes)
    inspector = FakeInspector()
    inspector.running[202] = ProcessIdentity(202, "s1", SAFE_EXE)
    guard = ProcessGuard(inspector, run_dir, host_exes=[SAFE_EXE])
    safe = StartedInstance(pid=202, started_at="s1", program=SAFE_EXE, visible=True)
    safe_entry = {"pid": 202, "started_at": "s1", "program": SAFE_EXE}
    left: list[StartedInstance] = []

    async def scenario() -> None:
        left.extend(await guard.close_started(_StubSessions(), [safe]))

    with caplog.at_level(logging.WARNING, logger="eng_harness.servers._guard"):
        anyio.run(scenario)

    monkeypatch.undo()
    assert left == [safe]
    assert listing.read_bytes() == payload  # existing file preserved despite the read failure
    retained = _left_open_unapplied(listing)
    assert len(retained) == 1
    assert json.loads(retained[0].read_text()) == [safe_entry]
    assert str(listing) in caplog.text
    assert "simulated permission denied" in caplog.text
    assert "preserved" in caplog.text
    assert "retained separately" in caplog.text


def test_left_open_missing_file_writes_new_listing(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    listing = run_dir / "hosts" / "left_open.json"
    inspector = FakeInspector()
    inspector.running[202] = ProcessIdentity(202, "s1", SAFE_EXE)  # visible SAFE left open
    guard = ProcessGuard(inspector, run_dir, host_exes=[SAFE_EXE])
    safe = StartedInstance(pid=202, started_at="s1", program=SAFE_EXE, visible=True)
    sessions = _StubSessions()

    async def scenario() -> None:
        assert not listing.exists()
        assert await guard.close_started(sessions, [safe]) == [safe]
        assert json.loads(listing.read_text()) == [{"pid": 202, "started_at": "s1", "program": SAFE_EXE}]

    anyio.run(scenario)


# ---- Blocker 5: the shared row identity is (pid, started_at, program), never pid+start alone ----
# Two programs can be seeded with the identical (pid, started_at); closing one must never drop
# the other's visible row, and a program's row must match whatever case the file happens to use.


class _SharedPidInspector:
    """Running processes keyed by (pid, image without case): two programs may share one pid."""

    def __init__(self) -> None:
        self.running: dict[tuple[int, str], ProcessIdentity] = {}
        self.terminated: list[ProcessIdentity] = []

    def seed(self, pid: int, started_at: str, exe: str) -> ProcessIdentity:
        """Mark `pid` running as `exe` started at `started_at`."""
        identity = ProcessIdentity(pid, started_at, exe)
        self.running[(pid, exe.casefold())] = identity
        return identity

    def end(self, pid: int, exe: str) -> None:
        """Drop the process `exe` at `pid` (it exited on its own)."""
        self.running.pop((pid, exe.casefold()), None)

    def identity(self, pid: int) -> ProcessIdentity | None:
        """The running process with `pid` (the first seeded), or `None`."""
        return next((item for (seen_pid, _), item in self.running.items() if seen_pid == pid), None)

    def alive(self, identity: ProcessIdentity) -> bool:
        """True when pid, start time and image all match a running process."""
        return self.running.get((identity.pid, identity.exe_name.casefold())) == identity

    def children(self, pid: int) -> list[ProcessIdentity]:
        """These processes have no children."""
        del pid
        return []

    def snapshot(self, exe_names: list[str]) -> list[ProcessIdentity]:
        """Running processes whose image is in `exe_names`."""
        return [item for item in self.running.values() if item.exe_name in exe_names]

    def terminate(self, identity: ProcessIdentity) -> bool:
        """End a matching process."""
        key = (identity.pid, identity.exe_name.casefold())
        if self.running.get(key) != identity:
            return False
        self.terminated.append(self.running.pop(key))
        return True


def test_left_open_same_pid_and_start_different_programs(tmp_path: Path) -> None:
    run_dir, listing = tmp_path / "run", tmp_path / "run" / "hosts" / "left_open.json"
    inspector = _SharedPidInspector()
    inspector.seed(7777, "shared-t1", ETABS)
    inspector.seed(7777, "shared-t1", SAFE_EXE)  # identical (pid, started_at), another program
    etabs_guard = ProcessGuard(inspector, run_dir, host_exes=[ETABS])
    safe_guard = ProcessGuard(inspector, run_dir, host_exes=[SAFE_EXE])
    etabs = StartedInstance(pid=7777, started_at="shared-t1", program=ETABS, visible=True)
    safe = StartedInstance(pid=7777, started_at="shared-t1", program=SAFE_EXE, visible=True)
    etabs_entry = {"pid": 7777, "started_at": "shared-t1", "program": ETABS}
    safe_entry = {"pid": 7777, "started_at": "shared-t1", "program": SAFE_EXE}
    sessions = _StubSessions()

    async def scenario() -> None:
        assert await etabs_guard.close_started(sessions, [etabs]) == [etabs]
        assert json.loads(listing.read_text()) == [etabs_entry]
        assert await safe_guard.close_started(sessions, [safe]) == [safe]  # closing SAFE...
        assert json.loads(listing.read_text()) == [etabs_entry, safe_entry]  # ...keeps ETABS's row

        inspector.end(7777, SAFE_EXE)  # SAFE exits: its row goes, ETABS's row stays
        assert await safe_guard.close_started(sessions, [safe]) == []
        assert json.loads(listing.read_text()) == [etabs_entry]

        inspector.seed(7777, "shared-t1", SAFE_EXE)  # SAFE visible again beside ETABS
        assert await safe_guard.close_started(sessions, [safe]) == [safe]
        assert json.loads(listing.read_text()) == [etabs_entry, safe_entry]

        inspector.end(7777, ETABS)  # ETABS exits: its row goes, SAFE's row stays
        assert await etabs_guard.close_started(sessions, [etabs]) == []
        assert json.loads(listing.read_text()) == [safe_entry]

    anyio.run(scenario)


def test_left_open_row_matching_ignores_program_case(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    listing = run_dir / "hosts" / "left_open.json"
    listing.parent.mkdir(parents=True)
    listing.write_text(
        json.dumps(
            [
                {"pid": 7777, "started_at": "shared-t1", "program": ETABS},
                {"pid": 7777, "started_at": "shared-t1", "program": "safe.EXE"},  # stored in another case
            ]
        )
    )
    guard = ProcessGuard(FakeInspector(), run_dir, host_exes=[SAFE_EXE])  # SAFE already exited
    safe = StartedInstance(pid=7777, started_at="shared-t1", program=SAFE_EXE, visible=True)

    async def scenario() -> None:
        assert await guard.close_started(_StubSessions(), [safe]) == []
        assert json.loads(listing.read_text()) == [{"pid": 7777, "started_at": "shared-t1", "program": ETABS}]

    anyio.run(scenario)


def _etabs_rig(root: Path, *, run_dir: Path) -> tuple[ServerManager, Any, _T3StartSpy, _T3Inspector, Path]:
    """A visible-launch `EtabsHostPort` rig (the `test_etabs_close_only_started` shape, factored)."""
    from eng_harness.adapters.etabs_mcp._session_ops import EtabsHostPort

    root.mkdir(parents=True, exist_ok=True)
    control = root / "etabs_control.json"
    control.write_text(json.dumps({"faults": [], "seed": {}}))
    server_workspace = root / "srvws"
    flags = [
        "--toolsets",
        "core,read",
        "--timeout-fast",
        "10",
        "--timeout-normal",
        "60",
        "--timeout-long",
        "7200",
        "--host-mode",
        "launch",
        "--workspace",
        str(server_workspace),
        "--keep-host-on-exit",
    ]
    config = ServersConfig.model_validate(
        {
            "servers": {
                "etabs_mcp": {
                    "adapter": "etabs-mcp",
                    "command": sys.executable,
                    "args": [str(_T3_FAKE), *flags],
                    "env": {"ETABS_MCP_FAKE_CONTROL": str(control)},
                    "client_grace_s": 5,
                    "max_restarts_per_run": 1,
                    "shutdown_grace_s": 5,
                    "build": {"server_commit": _T3_COMMIT, "uv_lock_sha256": "1" * 64, "version": "0.1.0"},
                    "host_key": "etabs",
                    "audit_log": False,
                    "roles": {"main": {"classes": ["session", "call", "long"], "call_timeout_s": 30}},
                }
            },
            "host_programs": {"etabs": {"executables": ["ETABS.exe"]}},
        }
    )
    clock = FixedClock(_T3_START)
    ids = SeededIdSource(b"guard-shared", clock)
    inspector = _T3Inspector()
    workspace = Workspace(root=root / "ws", classification=LocationClass.LOCAL)
    spy = _T3StartSpy(platform_launcher(platform_inspector()))
    manager = ServerManager(config, run_dir, launcher=spy)
    port = EtabsHostPort(
        identity=IdentityStore(workspace=workspace, states=ModelStateStore(workspace, clock), ids=ids),
        sessions=manager,
        inspector=inspector,
        locks=HostLocks(
            root / "locks", run_id="b692", engine=ProcessIdentity(os.getpid(), "t0", "python"), clock=clock
        ),
        clock=clock,
        ids=ids,
        run_dir=run_dir,
        files={},
        server="etabs_mcp",
        config=config.servers["etabs_mcp"],
    )
    return manager, port, spy, inspector, server_workspace


async def _etabs_ensure_visible(
    port: Any, manager: ServerManager, spy: _T3StartSpy, inspector: _T3Inspector, server_workspace: Path, started: str
) -> Any:
    """Start the fake, journal its instance record, seed the host pid and ensure the bound instance."""
    await manager.call("etabs_mcp", "main", "etabs_get_model_status", {}, CallEffect.READ)
    record = {
        "host_pid": _T3_HOST_PID,
        "server_pid": spy.processes[-1].pid,
        "exe_path": "C:\\ETABS\\ETABS.exe",
        "version": "22.0",
        "launched_at": "2026-01-01T00:00:00Z",
        "host_created_at": None,
        "server_created_at": None,
        "server_exe_path": None,
        "hidden_window": None,
        "unsaved_model": None,
    }
    state_dir = server_workspace / ".eng" / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "instances.json").write_text(json.dumps({"instances": [record]}))
    inspector.seed(_T3_HOST_PID, started)
    return await port.ensure_launched()


_ETABS_LOGGER = "eng_harness.adapters.etabs_mcp._session_ops"


@pytest.mark.parametrize(
    "payload",
    [b"{not json", b'{"not": "a list"}'],
    ids=["malformed-json", "non-list-json"],
)
def test_left_open_etabs_malformed_listing_is_quarantined_with_warning(
    tmp_path: Path, payload: bytes, caplog: pytest.LogCaptureFixture
) -> None:
    """`EtabsSession.close_started` quarantines a malformed listing, then records the open host."""
    run_dir = tmp_path / "run"
    listing = run_dir / "hosts" / "left_open.json"
    manager, port, spy, inspector, server_workspace = _etabs_rig(tmp_path, run_dir=run_dir)
    etabs_entry = {"pid": _T3_HOST_PID, "started_at": "t1", "program": "etabs"}

    async def body() -> None:
        async with manager:
            instance = await _etabs_ensure_visible(port, manager, spy, inspector, server_workspace, "t1")
            await port.close_started("etabs", [instance])
            assert json.loads(listing.read_text()) == [etabs_entry]
            listing.write_bytes(payload)
            with caplog.at_level(logging.WARNING, logger=_ETABS_LOGGER):
                await port.close_started("etabs", [instance])
            assert json.loads(listing.read_text()) == [etabs_entry]  # replaced, host re-recorded

    anyio.run(body)
    backups = _left_open_backups(listing)
    assert len(backups) == 1
    assert backups[0].read_bytes() == payload  # exact original bytes quarantined
    assert str(listing) in caplog.text
    assert str(backups[0]) in caplog.text
    assert "backed up" in caplog.text


def test_left_open_etabs_mixed_listing_is_quarantined_keeping_valid_rows(tmp_path: Path) -> None:
    """`EtabsSession.close_started` keeps valid rows of a mixed listing and backs up its exact bytes."""
    run_dir = tmp_path / "run"
    listing = run_dir / "hosts" / "left_open.json"
    manager, port, spy, inspector, server_workspace = _etabs_rig(tmp_path, run_dir=run_dir)
    safe_entry = {"pid": 999, "started_at": "s1", "program": SAFE_EXE}
    etabs_entry = {"pid": _T3_HOST_PID, "started_at": "t1", "program": "etabs"}
    payload = json.dumps([safe_entry, "junk", {"pid": "bad", "started_at": "z", "program": "x"}]).encode()

    async def body() -> None:
        async with manager:
            instance = await _etabs_ensure_visible(port, manager, spy, inspector, server_workspace, "t1")
            listing.parent.mkdir(parents=True, exist_ok=True)
            listing.write_bytes(payload)
            await port.close_started("etabs", [instance])

    anyio.run(body)
    assert json.loads(listing.read_text()) == [safe_entry, etabs_entry]
    backups = _left_open_backups(listing)
    assert len(backups) == 1
    assert backups[0].read_bytes() == payload


def test_left_open_etabs_unreadable_listing_is_preserved_with_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """`EtabsSession.close_started` warns, preserves an unreadable listing and retains records, as the guard does."""
    run_dir = tmp_path / "run"
    listing = run_dir / "hosts" / "left_open.json"
    manager, port, spy, inspector, server_workspace = _etabs_rig(tmp_path, run_dir=run_dir)
    original_read_bytes = Path.read_bytes

    def denied_read_bytes(self: Path) -> bytes:
        if self.name == "left_open.json":
            raise PermissionError("simulated permission denied")
        return original_read_bytes(self)

    async def body() -> None:
        async with manager:
            instance = await _etabs_ensure_visible(port, manager, spy, inspector, server_workspace, "t1")
            await port.close_started("etabs", [instance])
            payload = listing.read_bytes()
            monkeypatch.setattr(Path, "read_bytes", denied_read_bytes)
            with caplog.at_level(logging.WARNING, logger=_ETABS_LOGGER):
                await port.close_started("etabs", [instance])
            monkeypatch.undo()
            assert listing.read_bytes() == payload  # preserved: never overwritten on unreadable input
            retained = _left_open_unapplied(listing)
            assert len(retained) == 1
            assert json.loads(retained[0].read_text()) == [
                {"pid": _T3_HOST_PID, "started_at": "t1", "program": "etabs"}
            ]

    anyio.run(body)
    assert str(listing) in caplog.text
    assert "simulated permission denied" in caplog.text
    assert "preserved" in caplog.text
    assert "retained separately" in caplog.text


class _RoutedSafeInspector:
    """The SAFE fake's bound process: absent from the pre-launch snapshot, present after it."""

    def __init__(self, pid: int, started_at: str) -> None:
        self._process = ProcessIdentity(pid, started_at, SAFE_EXE)
        self._snapshots = 0
        self._ended = False
        self.terminated: list[ProcessIdentity] = []

    def drop(self) -> None:
        """The process exited on its own."""
        self._ended = True

    def identity(self, pid: int) -> ProcessIdentity | None:
        """The bound process, or `None` once it has ended."""
        return None if self._ended or pid != self._process.pid else self._process

    def alive(self, identity: ProcessIdentity) -> bool:
        """True when the process still matches and has not ended."""
        return not self._ended and identity == self._process

    def children(self, pid: int) -> list[ProcessIdentity]:
        """The fake's host process has no children."""
        del pid
        return []

    def snapshot(self, exe_names: list[str]) -> list[ProcessIdentity]:
        """Empty before the launch call, the bound process from the identifying snapshot on."""
        self._snapshots += 1
        if self._ended or self._snapshots < 2 or SAFE_EXE not in exe_names:
            return []
        return [self._process]

    def terminate(self, identity: ProcessIdentity) -> bool:
        """End the bound process."""
        if not self.alive(identity):
            return False
        self._ended = True
        self.terminated.append(identity)
        return True


@pytest.mark.parametrize("etabs_first", [True, False])
def test_left_open_routed_etabs_safe_shared_run_dir(tmp_path: Path, etabs_first: bool) -> None:
    """Real ETABS + SAFE ports under `RoutedHostPort.close_started`, one run_dir, one (pid, started_at).

    Both visible instances stay listed in either close order; each exiting removes only its own row.
    """
    from eng_contract.store import ResultStore

    from eng_harness._kinds import HARNESS_KINDS
    from eng_harness.adapters import SafeRunHostPort
    from eng_harness.adapters._routing import RoutedHostPort
    from eng_harness.ports import ServerCheck

    pid, started = _T3_HOST_PID, "shared-t1"  # both fakes bind pid 4242; the start is seeded identical
    run_dir = tmp_path / "run"
    listing = run_dir / "hosts" / "left_open.json"
    etabs_manager, etabs_port, etabs_spy, etabs_inspector, etabs_ws = _etabs_rig(
        tmp_path / "etabs-side", run_dir=run_dir
    )

    safe_control = tmp_path / "safe_control.json"
    safe_control.write_text(json.dumps({"faults": [], "seed": {}}))
    safe_ws = tmp_path / "safe-ws"
    safe_ws.mkdir(parents=True, exist_ok=True)
    safe_config = _safe_config(safe_control, safe_ws)
    safe_clock = FixedClock(_T3_START)
    safe_ids = SeededIdSource(b"guard-routed", safe_clock)
    safe_workspace = Workspace(root=tmp_path / "safe-store", classification=LocationClass.LOCAL)
    safe_inspector = _RoutedSafeInspector(pid, started)
    safe_manager = ServerManager(safe_config, run_dir)
    safe_port = SafeRunHostPort(
        identity=IdentityStore(
            workspace=safe_workspace, states=ModelStateStore(safe_workspace, safe_clock), ids=safe_ids
        ),
        states=ModelStateStore(safe_workspace, safe_clock),
        sessions=safe_manager,
        inspector=safe_inspector,
        locks=HostLocks(
            tmp_path / "locks-safe",
            run_id="routed-safe",
            engine=ProcessIdentity(os.getpid(), "t0", "python"),
            clock=safe_clock,
        ),
        clock=safe_clock,
        ids=safe_ids,
        run_dir=run_dir,
        files={},
        server="safe",
        config=safe_config.servers["safe"],
        visible=True,
        store=ResultStore(safe_workspace, HARNESS_KINDS, safe_ids, safe_clock),
        check=ServerCheck(
            server="safe",
            build="test-build",
            min_build="",
            fingerprint="d" * 64,
            expected_fingerprint="d" * 64,
            ok=True,
            reason=None,
        ),
    )
    routed = RoutedHostPort({"etabs_mcp": (etabs_port, "etabs"), "safe": (safe_port, "safe")}, {})
    safe_entry = {"pid": pid, "started_at": started, "program": SAFE_EXE}

    async def body() -> None:
        async with etabs_manager, safe_manager:
            etabs_instance = await _etabs_ensure_visible(
                etabs_port, etabs_manager, etabs_spy, etabs_inspector, etabs_ws, started
            )
            await safe_port.ensure_launched()
            safe_instance = await safe_port.locate("__host__")
            assert safe_instance is not None
            assert (etabs_instance.pid, safe_instance.pid) == (pid, pid)

            if etabs_first:
                await routed.close_started("etabs", [etabs_instance])
                await routed.close_started("safe", [safe_instance])
            else:
                await routed.close_started("safe", [safe_instance])
                await routed.close_started("etabs", [etabs_instance])
            listed = json.loads(listing.read_text())
            assert {(row["pid"], row["started_at"], row["program"]) for row in listed} == {
                (pid, started, "etabs"),
                (pid, started, SAFE_EXE),
            }  # both visible instances stay listed, in either close order

            etabs_inspector.running.pop(pid)  # ETABS exits: its stale row goes, SAFE's stays
            await routed.close_started("etabs", [etabs_instance])
            assert json.loads(listing.read_text()) == [safe_entry]

            safe_inspector.drop()  # SAFE exits: its row goes too
            await routed.close_started("safe", [safe_instance])
            assert json.loads(listing.read_text()) == []

    anyio.run(body)


# ---- Blocker 3: SAFE open_original then working_copy reuses the one launched instance ----
# `open_original` launches and binds `__host__`; `working_copy` must reopen the copy on that
# owned live instance instead of launching again (a second launch read finds no new process
# at the fixed pid and refuses CONFLICT, leaking the first instance).


def test_safe_open_original_then_working_copy_launches_once(tmp_path: Path) -> None:
    """`open_original -> working_copy -> close_started` launches exactly one SAFE instance."""
    from eng_contract.store import ResultStore

    from eng_harness._kinds import HARNESS_KINDS
    from eng_harness.adapters import SafeRunHostPort
    from eng_harness.ports import ServerCheck

    pid, started = FAKE_PID, "t1"
    run_dir = tmp_path / "run"
    control = tmp_path / "safe_control.json"
    control.write_text(json.dumps({"faults": [], "seed": {}}))
    source = tmp_path / "model.FDB"
    source.write_bytes(b"model-v1")
    config = _safe_config(control, tmp_path)
    clock = FixedClock(_T3_START)
    ids = SeededIdSource(b"guard-safe-open-copy", clock)
    workspace = Workspace(root=tmp_path / "safe-store", classification=LocationClass.LOCAL)
    inspector = _RoutedSafeInspector(pid, started)
    manager = ServerManager(config, run_dir)
    port = SafeRunHostPort(
        identity=IdentityStore(workspace=workspace, states=ModelStateStore(workspace, clock), ids=ids),
        states=ModelStateStore(workspace, clock),
        sessions=manager,
        inspector=inspector,
        locks=HostLocks(
            tmp_path / "locks-safe",
            run_id="blocker3-safe",
            engine=ProcessIdentity(os.getpid(), "t0", "python"),
            clock=clock,
        ),
        clock=clock,
        ids=ids,
        run_dir=run_dir,
        files={"m": source},
        server="safe",
        config=config.servers["safe"],
        visible=False,
        store=ResultStore(workspace, HARNESS_KINDS, ids, clock),
        check=ServerCheck(
            server="safe",
            build="test-build",
            min_build="",
            fingerprint="d" * 64,
            expected_fingerprint="d" * 64,
            ok=True,
            reason=None,
        ),
    )

    async def body() -> None:
        async with manager:
            await port.open_original("m")
            copy_key = await port.working_copy("m", tmp_path / "copies")
            started_instances = await port.started_instances("safe")
            assert len(started_instances) == 1
            assert started_instances[0].pid == pid
            calls = json.loads(control.read_text()).get("calls", [])
            assert [call["tool"] for call in calls].count("safe_get_server_info") == 1  # one launch only
            assert port.model_files(copy_key)[0].read_bytes() == b"model-v1"

            await port.close_started("safe", started_instances)
            assert inspector.terminated == [ProcessIdentity(pid, started, SAFE_EXE)]
            assert not inspector.alive(ProcessIdentity(pid, started, SAFE_EXE))
            listing = run_dir / "hosts" / "left_open.json"
            assert not listing.exists() or json.loads(listing.read_text()) == []

    anyio.run(body)


# ---- Blocker 4(b): a dead visible ETABS row leaves the listing even after a reconnect ----
# When the role session advanced (server restart) and the visible process then exited,
# `close_started` must remove its stale row instead of `_fall_back` re-listing the dead slot.


def test_left_open_etabs_dead_after_reconnect_removes_only_own_row(tmp_path: Path) -> None:
    """Reconnect + exit: the dead visible ETABS row is removed; another program's row stays."""
    run_dir = tmp_path / "run"
    listing = run_dir / "hosts" / "left_open.json"
    safe_entry = {"pid": 999, "started_at": "s1", "program": SAFE_EXE}
    manager, port, spy, inspector, server_workspace = _etabs_rig(tmp_path, run_dir=run_dir)

    async def body() -> None:
        async with manager:
            instance = await _etabs_ensure_visible(port, manager, spy, inspector, server_workspace, "t1")
            await port.close_started("etabs", [instance])  # visible: left open and listed
            etabs_entry = {"pid": _T3_HOST_PID, "started_at": "t1", "program": "etabs"}
            assert json.loads(listing.read_text()) == [etabs_entry]
            listing.write_text(json.dumps([etabs_entry, safe_entry]))

            manager.invalidate_session("etabs_mcp", "main")  # server restarted: launch ownership ended
            inspector.running.pop(_T3_HOST_PID)  # the visible ETABS process then exited on its own
            await port.close_started("etabs", [instance])
            assert json.loads(listing.read_text()) == [safe_entry]  # ETABS row gone, SAFE row kept

    anyio.run(body)
