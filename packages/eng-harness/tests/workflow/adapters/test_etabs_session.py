"""ETABS session lifecycle on the synthetic fake (plan 0016 T3; spec 0016 AC4, AC5, AC6, sections 4.3, 4.4).

The synthetic etabs-mcp fake runs as a real process started by the platform launcher (POSIX on Linux
CI, the job-object launcher on Windows). The host program itself is an in-memory inspector fed by the
pids the tests seed, so launch identification, attach and close are observable without ETABS. The
adapter import is inside each test so a missing module fails the test.
"""

import json
import os
import sys
from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.store import LocationClass, ModelStateStore, Workspace

from eng_harness.servers import CallEffect, ServerManager, ServersConfig
from eng_harness.servers._hostlock import HostLocks
from eng_harness.servers._launcher import LaunchedProcess, LaunchSpec, ProcessLauncher
from eng_harness.servers._platform import platform_inspector, platform_launcher
from eng_harness.servers._procinfo import ProcessIdentity

FAKE = Path(__file__).resolve().parents[2] / "fakes" / "etabs_mcp" / "server.py"
COMMIT = "cfa7b2b0b660bb182163efa8787a02d141de4961"  # the pinned etabs-mcp commit (plan 0016 T1)
HOST_PID = 4242  # the pid the fake binds (spec 0016 section 4.3: one instance, no target)
HOST_EXE = "ETABS.exe"
_START = 1_700_000_000_000


class EtabsInspector:
    """Running host processes, seeded by the test; `terminate` removes a matching one."""

    def __init__(self) -> None:
        self.running: dict[int, ProcessIdentity] = {}
        self.terminated: list[ProcessIdentity] = []

    def seed(self, pid: int, started_at: str, exe: str = HOST_EXE) -> ProcessIdentity:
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
        self.terminated.append(self.running.pop(identity.pid))
        return True


def _etabs_config(
    control: Path,
    *args: str,
    server: str = "etabs_mcp",
    host_key: str = "etabs",
    max_restarts: int = 1,
) -> ServersConfig:
    """One etabs-mcp server section over the synthetic fake."""
    return ServersConfig.model_validate(
        {
            "servers": {
                server: {
                    "adapter": "etabs-mcp",
                    "command": sys.executable,
                    "args": [
                        str(FAKE),
                        "--timeout-fast",
                        "10",
                        "--timeout-normal",
                        "60",
                        "--timeout-long",
                        "7200",
                        *args,
                    ],
                    "env": {"ETABS_MCP_FAKE_CONTROL": str(control)},
                    "client_grace_s": 5,
                    "max_restarts_per_run": max_restarts,
                    "shutdown_grace_s": 5,
                    "build": {
                        "server_commit": COMMIT,
                        "uv_lock_sha256": "1" * 64,
                        "version": "0.1.0",
                    },
                    "host_key": host_key,
                    "audit_log": False,
                    "roles": {"main": {"classes": ["session", "call", "long"], "call_timeout_s": 30}},
                }
            },
            "host_programs": {"etabs": {"executables": [HOST_EXE]}},
        }
    )


def _launch_args(server_workspace: Path) -> tuple[str, ...]:
    """Launch-mode server flags with a workspace the test owns."""
    return ("--toolsets", "core,read", "--host-mode", "launch", "--workspace", str(server_workspace))


def _write_record(server_workspace: Path, server_pid: int, **overrides: Any) -> None:
    """Seed the server's instance record for `server_pid` (spec 0016 section 4.3)."""
    record = {
        "host_pid": HOST_PID,
        "server_pid": server_pid,
        "exe_path": "C:\\ETABS\\ETABS.exe",
        "version": "22.0",
        "launched_at": "2026-01-01T00:00:00Z",
        "host_created_at": None,
        "server_created_at": None,
        "server_exe_path": None,
        "hidden_window": None,
        "unsaved_model": None,
        **overrides,
    }
    path = server_workspace / ".eng" / "state"
    path.mkdir(parents=True, exist_ok=True)
    (path / "instances.json").write_text(json.dumps({"instances": [record]}))


class _StartSpy:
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


async def _server_pid(manager: ServerManager, spy: _StartSpy, server: str = "etabs_mcp") -> int:
    """Start the server with a status call and return its process pid (recorded by the spy)."""
    await manager.call(server, "main", "etabs_get_model_status", {}, CallEffect.READ)
    return spy.processes[-1].pid


def _rig(
    tmp_path: Path,
    config: ServersConfig,
    control: Path,
    inspector: EtabsInspector,
    clock: FixedClock,
    ids: SeededIdSource,
    server: str = "etabs_mcp",
) -> tuple[Any, ServerManager, _StartSpy]:
    """The etabs host port, its server manager and the start spy (the adapter import fails until T3)."""
    from eng_harness.adapters._identity import IdentityStore
    from eng_harness.adapters.etabs_mcp._session_ops import EtabsHostPort

    workspace = Workspace(root=tmp_path / "ws", classification=LocationClass.LOCAL)
    states = ModelStateStore(workspace, clock)
    run_dir = tmp_path / "run"
    spy = _StartSpy(platform_launcher(platform_inspector()))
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
        server=server,
        config=config.servers[server],
    )
    return port, manager, spy


@pytest.fixture
def etabs_control(tmp_path: Path) -> Path:
    """The fake's control file, empty."""
    path = tmp_path / "etabs_control.json"
    path.write_text(json.dumps({"faults": [], "seed": {}}))
    return path


def test_launch_records_instance(tmp_path: Path, etabs_control: Path) -> None:
    """AC4: a launch is identified from the server's instance record, confirmed and locked."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"launch", clock)
    inspector = EtabsInspector()
    server_workspace = tmp_path / "srvws"
    config = _etabs_config(etabs_control, *_launch_args(server_workspace))
    port, manager, spy = _rig(tmp_path, config, etabs_control, inspector, clock, ids)

    async def body() -> None:
        async with manager:
            server_pid = await _server_pid(manager, spy)
            _write_record(server_workspace, server_pid, host_created_at=777000)
            inspector.seed(HOST_PID, "777000")
            instance = await port.ensure_launched()
            assert instance.pid == HOST_PID
            assert instance.program == "etabs"
            assert (await port.ensure_launched()).instance_id == instance.instance_id
            assert [item.pid for item in await port.started_instances("etabs")] == [HOST_PID]
            assert await port.started_instances("other") == []
            assert port.session_epoch("etabs") == 0
            # The launch rewrote the role args, so the next start attaches to the recorded pid.
            spy.processes[0].terminate_job()
            assert spy.processes[0].wait(10) is not None
            await manager.call("etabs_mcp", "main", "etabs_get_model_status", {}, CallEffect.READ)
            assert len(spy.processes) == 2  # the next call restarted the server
            argv = list(spy.specs[-1].argv)
            assert argv[argv.index("--host-mode") + 1] == "attach"
            assert argv[argv.index("--host-instance") + 1] == str(HOST_PID)

    anyio.run(body)


def test_attach_never_closed(tmp_path: Path, etabs_control: Path) -> None:
    """AC4/AC5: an attached instance is locked, never recorded as started and never closed."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"attach", clock)
    inspector = EtabsInspector()
    config = _etabs_config(
        etabs_control, "--toolsets", "core,read", "--host-mode", "attach", "--host-instance", str(HOST_PID)
    )
    port, manager, spy = _rig(tmp_path, config, etabs_control, inspector, clock, ids)

    async def body() -> None:
        async with manager:
            inspector.seed(HOST_PID, "t9")
            instance = await port.ensure_launched()
            assert instance.pid == HOST_PID
            assert (await port.ensure_launched()).instance_id == instance.instance_id
            assert await port.started_instances("etabs") == []
            await port.close_started("etabs", [instance])
            assert spy.processes == []  # attach mode never started a server
            assert not (tmp_path / "run" / "hosts" / "left_open.json").exists()

    anyio.run(body)


def test_visible_launch_kept(tmp_path: Path, etabs_control: Path) -> None:
    """AC5: a launch with --keep-host-on-exit is reported left running, never terminated."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"visible", clock)
    inspector = EtabsInspector()
    server_workspace = tmp_path / "srvws"
    config = _etabs_config(etabs_control, *_launch_args(server_workspace), "--keep-host-on-exit")
    port, manager, spy = _rig(tmp_path, config, etabs_control, inspector, clock, ids)

    async def body() -> None:
        async with manager:
            server_pid = await _server_pid(manager, spy)
            _write_record(server_workspace, server_pid)
            inspector.seed(HOST_PID, "t1")
            instance = await port.ensure_launched()
            for _ in range(2):  # idempotent
                await port.close_started("etabs", [instance])
            assert spy.processes[-1].wait(0) is None
            assert inspector.terminated == []
            listing = tmp_path / "run" / "hosts" / "left_open.json"
            assert json.loads(listing.read_text()) == [{"pid": HOST_PID, "started_at": "t1", "program": "etabs"}]
            # After a reconnect the ownership is lost, but the visible instance is still only listed.
            manager.invalidate_session("etabs_mcp", "main")
            await port.close_started("etabs", [instance])
            assert spy.processes[-1].wait(0) is None
            assert json.loads(listing.read_text()) == [{"pid": HOST_PID, "started_at": "t1", "program": "etabs"}]

    anyio.run(body)


def test_hidden_launch_closed_by_server_stop(tmp_path: Path, etabs_control: Path) -> None:
    """AC5: a launched instance whose pid and start time still match is closed by stopping its server."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"close", clock)
    inspector = EtabsInspector()
    server_workspace = tmp_path / "srvws"
    config = _etabs_config(etabs_control, *_launch_args(server_workspace))
    port, manager, spy = _rig(tmp_path, config, etabs_control, inspector, clock, ids)

    async def body() -> None:
        async with manager:
            from eng_harness.ports import HostInstance

            server_pid = await _server_pid(manager, spy)
            _write_record(server_workspace, server_pid)
            inspector.seed(HOST_PID, "t1")
            instance = await port.ensure_launched()
            unknown = HostInstance(
                instance_id="no-such-instance",
                pid=1,
                process_started_at=instance.process_started_at,
                program="etabs",
            )
            await port.close_started("other", [instance])  # another host key is ignored
            await port.close_started("etabs", [instance, unknown])  # unknown ids are ignored
            assert spy.processes[-1].wait(10) is not None
            assert not (tmp_path / "run" / "hosts" / "left_open.json").exists()
            # A second close is a no-op.
            await port.close_started("etabs", [instance])

    anyio.run(body)


def test_launch_without_record_is_conflict(tmp_path: Path, etabs_control: Path) -> None:
    """AC4: zero candidates in the server's instance record give CONFLICT; nothing is adopted."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"norecord", clock)
    inspector = EtabsInspector()
    server_workspace = tmp_path / "srvws"
    config = _etabs_config(etabs_control, *_launch_args(server_workspace))
    port, manager, spy = _rig(tmp_path, config, etabs_control, inspector, clock, ids)

    async def body() -> None:
        async with manager:
            await _server_pid(manager, spy)
            inspector.seed(HOST_PID, "t1")
            with pytest.raises(ContractError, match="launched instance not identified") as refused:
                await port.ensure_launched()
            assert refused.value.detail.code is ErrorCode.CONFLICT
            assert await port.started_instances("etabs") == []

    anyio.run(body)


def test_launch_ambiguous_record_is_conflict(tmp_path: Path, etabs_control: Path) -> None:
    """AC4: several candidates for this server process give CONFLICT."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"ambiguous", clock)
    inspector = EtabsInspector()
    server_workspace = tmp_path / "srvws"
    config = _etabs_config(etabs_control, *_launch_args(server_workspace))
    port, manager, spy = _rig(tmp_path, config, etabs_control, inspector, clock, ids)

    async def body() -> None:
        async with manager:
            server_pid = await _server_pid(manager, spy)
            _write_record(server_workspace, server_pid)
            path = server_workspace / ".eng" / "state" / "instances.json"
            data = json.loads(path.read_text())
            data["instances"].append({**data["instances"][0], "host_pid": 9999})
            path.write_text(json.dumps(data))
            inspector.seed(HOST_PID, "t1")
            inspector.seed(9999, "t2")
            with pytest.raises(ContractError, match="launched instance not identified") as refused:
                await port.ensure_launched()
            assert refused.value.detail.code is ErrorCode.CONFLICT

    anyio.run(body)


def test_launch_dead_instance_is_conflict(tmp_path: Path, etabs_control: Path) -> None:
    """AC4: a recorded pid the inspector does not know is not adopted."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"dead", clock)
    inspector = EtabsInspector()
    server_workspace = tmp_path / "srvws"
    config = _etabs_config(etabs_control, *_launch_args(server_workspace))
    port, manager, spy = _rig(tmp_path, config, etabs_control, inspector, clock, ids)

    async def body() -> None:
        async with manager:
            server_pid = await _server_pid(manager, spy)
            _write_record(server_workspace, server_pid)
            with pytest.raises(ContractError, match="launched instance not identified") as refused:
                await port.ensure_launched()
            assert refused.value.detail.code is ErrorCode.CONFLICT

    anyio.run(body)


def test_launch_wrong_exe_is_conflict(tmp_path: Path, etabs_control: Path) -> None:
    """AC4: a recorded pid running another program is not adopted."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"wrongexe", clock)
    inspector = EtabsInspector()
    server_workspace = tmp_path / "srvws"
    config = _etabs_config(etabs_control, *_launch_args(server_workspace))
    port, manager, spy = _rig(tmp_path, config, etabs_control, inspector, clock, ids)

    async def body() -> None:
        async with manager:
            server_pid = await _server_pid(manager, spy)
            _write_record(server_workspace, server_pid)
            inspector.seed(HOST_PID, "t1", exe="other.exe")
            with pytest.raises(ContractError, match="launched instance not identified") as refused:
                await port.ensure_launched()
            assert refused.value.detail.code is ErrorCode.CONFLICT

    anyio.run(body)


def test_launch_stale_start_time_is_conflict(tmp_path: Path, etabs_control: Path) -> None:
    """AC4: a recorded pid whose start time no longer matches is a reused pid, never adopted."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"stale", clock)
    inspector = EtabsInspector()
    server_workspace = tmp_path / "srvws"
    config = _etabs_config(etabs_control, *_launch_args(server_workspace))
    port, manager, spy = _rig(tmp_path, config, etabs_control, inspector, clock, ids)

    async def body() -> None:
        async with manager:
            server_pid = await _server_pid(manager, spy)
            _write_record(server_workspace, server_pid, host_created_at=777000)
            inspector.seed(HOST_PID, "t1")
            with pytest.raises(ContractError, match="launched instance not identified") as refused:
                await port.ensure_launched()
            assert refused.value.detail.code is ErrorCode.CONFLICT

    anyio.run(body)


def test_attach_without_pid_refused(tmp_path: Path, etabs_control: Path) -> None:
    """AC4: attach mode without --host-instance names no instance to lock."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"nopid", clock)
    inspector = EtabsInspector()
    config = _etabs_config(etabs_control, "--toolsets", "core,read", "--host-mode", "attach")
    port, manager, _spy = _rig(tmp_path, config, etabs_control, inspector, clock, ids)

    async def body() -> None:
        async with manager:
            with pytest.raises(ContractError) as refused:
                await port.ensure_launched()
            assert refused.value.detail.code is ErrorCode.HOST_NOT_CONNECTED

    anyio.run(body)


def test_attach_dead_instance_refused(tmp_path: Path, etabs_control: Path) -> None:
    """AC4: attach mode to a pid the inspector does not know refuses, never adopts."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"deadattach", clock)
    inspector = EtabsInspector()
    config = _etabs_config(
        etabs_control, "--toolsets", "core,read", "--host-mode", "attach", "--host-instance", str(HOST_PID)
    )
    port, manager, _spy = _rig(tmp_path, config, etabs_control, inspector, clock, ids)

    async def body() -> None:
        async with manager:
            with pytest.raises(ContractError) as refused:
                await port.ensure_launched()
            assert refused.value.detail.code is ErrorCode.HOST_NOT_CONNECTED

    anyio.run(body)


def test_close_after_crash_terminates_host(tmp_path: Path, etabs_control: Path) -> None:
    """AC6: after a reconnect the launch ownership is lost, so close ends the host, not the server."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"crashclose", clock)
    inspector = EtabsInspector()
    server_workspace = tmp_path / "srvws"
    config = _etabs_config(etabs_control, *_launch_args(server_workspace))
    port, manager, spy = _rig(tmp_path, config, etabs_control, inspector, clock, ids)

    async def body() -> None:
        async with manager:
            server_pid = await _server_pid(manager, spy)
            _write_record(server_workspace, server_pid)
            inspector.seed(HOST_PID, "t1")
            instance = await port.ensure_launched()
            manager.invalidate_session("etabs_mcp", "main")  # a reconnect ends launch ownership
            await port.close_started("etabs", [instance])
            assert inspector.terminated == [ProcessIdentity(HOST_PID, "t1", HOST_EXE)]
            assert spy.processes[-1].wait(0) is None

    anyio.run(body)


def test_close_after_server_death_terminates_host(tmp_path: Path, etabs_control: Path) -> None:
    """AC5: when the server is already down, close ends the hidden host itself."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"deadsrv", clock)
    inspector = EtabsInspector()
    server_workspace = tmp_path / "srvws"
    config = _etabs_config(etabs_control, *_launch_args(server_workspace))
    port, manager, spy = _rig(tmp_path, config, etabs_control, inspector, clock, ids)

    async def body() -> None:
        async with manager:
            server_pid = await _server_pid(manager, spy)
            _write_record(server_workspace, server_pid)
            inspector.seed(HOST_PID, "t1")
            instance = await port.ensure_launched()
            spy.processes[0].terminate_job()  # the server dies on its own; the host survives
            assert spy.processes[0].wait(10) is not None
            await port.close_started("etabs", [instance])
            assert inspector.terminated == [ProcessIdentity(HOST_PID, "t1", HOST_EXE)]
            assert not (tmp_path / "run" / "hosts" / "left_open.json").exists()

    anyio.run(body)


def test_acquire_leases_host_key(tmp_path: Path, etabs_control: Path) -> None:
    """The host lock is leased per host key; another key leases without locking."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"lease", clock)
    inspector = EtabsInspector()
    server_workspace = tmp_path / "srvws"
    config = _etabs_config(etabs_control, *_launch_args(server_workspace))
    port, manager, spy = _rig(tmp_path, config, etabs_control, inspector, clock, ids)

    async def body() -> None:
        async with manager:
            server_pid = await _server_pid(manager, spy)
            _write_record(server_workspace, server_pid)
            inspector.seed(HOST_PID, "t1")
            await port.ensure_launched()
            lease = await port.acquire("etabs")
            assert lease.host_key == "etabs"
            other = await port.acquire("other")
            assert other.host_key == "other"
            await port.release(lease)
            await port.release(other)

    anyio.run(body)
