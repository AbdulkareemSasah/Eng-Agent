"""ETABS HostPort file operations on the synthetic fake (plan 0016 T3; spec 0016 AC8, section 4.4).

The synthetic etabs-mcp fake runs as a real process started by the platform launcher. The host
program itself is an in-memory inspector fed by the pids the tests seed. The adapter import is
inside each test so a missing module fails the test.
"""

import hashlib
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

from eng_harness.adapters._identity import IdentityStore
from eng_harness.ports import HostModelState, UnitsState
from eng_harness.servers import CallEffect, ServerManager, ServersConfig
from eng_harness.servers._hostlock import HostLocks
from eng_harness.servers._launcher import LaunchedProcess, LaunchSpec, ProcessLauncher
from eng_harness.servers._platform import platform_inspector, platform_launcher
from eng_harness.servers._procinfo import ProcessIdentity

FAKE = Path(__file__).resolve().parents[2] / "fakes" / "etabs_mcp" / "server.py"
COMMIT = "cfa7b2b0b660bb182163efa8787a02d141de4961"  # the pinned etabs-mcp commit (plan 0016 T1)
FAKE_HOST_PID = 4242  # the pid the fake binds (spec 0016 section 4.3: one instance, no target)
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
        "host_pid": FAKE_HOST_PID,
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


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _rig(
    tmp_path: Path,
    config: ServersConfig,
    control: Path,
    inspector: EtabsInspector,
    clock: FixedClock,
    ids: SeededIdSource,
    original: Path,
    server: str = "etabs_mcp",
) -> tuple[Any, ServerManager, _StartSpy, IdentityStore]:
    """The etabs host port with the model `original` bound as `m`, its manager, spy and identity."""
    from eng_harness.adapters.etabs_mcp._session_ops import EtabsHostPort

    workspace = Workspace(root=tmp_path / "ws", classification=LocationClass.LOCAL)
    states = ModelStateStore(workspace, clock)
    run_dir = tmp_path / "run"
    spy = _StartSpy(platform_launcher(platform_inspector()))
    manager = ServerManager(config, run_dir, launcher=spy)
    identity = IdentityStore(workspace=workspace, states=states, ids=ids)
    port = EtabsHostPort(
        identity=identity,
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
        files={"m": original},
        server=server,
        config=config.servers[server],
    )
    return port, manager, spy, identity


async def _launched(
    tmp_path: Path,
    port: Any,
    manager: ServerManager,
    spy: _StartSpy,
    control: Path,
    inspector: EtabsInspector,
    server_workspace: Path,
    server: str = "etabs_mcp",
) -> Any:
    """Start the server, seed its instance record and identify the launch."""
    server_pid = await _server_pid(manager, spy, server)
    _write_record(server_workspace, server_pid)
    inspector.seed(FAKE_HOST_PID, "t1")
    return await port.ensure_launched()


@pytest.fixture
def etabs_control(tmp_path: Path) -> Path:
    """The fake's control file, empty."""
    path = tmp_path / "etabs_control.json"
    path.write_text(json.dumps({"faults": [], "seed": {}}))
    return path


def test_working_copy_edb(tmp_path: Path, etabs_control: Path) -> None:
    """AC8: a working copy opens on the bound instance with equal hashes, recorded units and lineage."""

    clock = FixedClock(_START)
    ids = SeededIdSource(b"copy", clock)
    inspector = EtabsInspector()
    server_workspace = tmp_path / "srvws"
    config = _etabs_config(etabs_control, *_launch_args(server_workspace))
    original = tmp_path / "original.EDB"
    original.write_bytes(b"model-v1")
    port, manager, spy, identity = _rig(tmp_path, config, etabs_control, inspector, clock, ids, original)

    async def body() -> None:
        async with manager:
            await _launched(tmp_path, port, manager, spy, etabs_control, inspector, server_workspace)
            copy_key = await port.working_copy("m", tmp_path / "run" / "copies")
            assert copy_key == "m@copy"
            (copy,) = port.model_files(copy_key)
            assert copy.suffix == ".EDB"
            assert _sha(copy) == _sha(original)
            held = await port.locate(copy_key)
            assert held is not None
            assert held.pid == FAKE_HOST_PID
            units = await port.read_units(copy_key, held.instance_id)
            assert (units.loaded, units.ok, units.present) == (True, True, "kN_m_C")
            assert units.expected == "kN_m_C"
            assert await port.read_units(copy_key, "no-such-instance") == UnitsState(
                loaded=False, ok=True, present=None, expected="kN_m_C"
            )
            state_now = await port.model_state(copy_key, held.instance_id)
            assert (state_now.loaded, state_now.file_sha256) == (True, _sha(copy))
            assert state_now.model_id is not None
            assert state_now.revision is not None
            assert await port.model_state(copy_key, "no-such-instance") == HostModelState(loaded=False)
            assert await port.model_state("missing", held.instance_id) == HostModelState(loaded=False)
            # The copy's identity derives from the original through the server's save_as lineage.
            saved = await port.save(copy_key, "pre_analysis")
            assert saved.model_id is not None
            assert identity.resolve(copy).derived_from == identity.resolve(original).model_id
            # A second working copy refuses: the destination already exists.
            with pytest.raises(ContractError, match="already exists") as refused:
                await port.working_copy("m", tmp_path / "run" / "copies")
            assert refused.value.detail.code is ErrorCode.CONFLICT

    anyio.run(body)


def test_save_conflict_and_results_flag(tmp_path: Path, etabs_control: Path) -> None:
    """AC8: save confirms, an externally changed file gives CONFLICT, and the survival flag is journaled."""

    clock = FixedClock(_START)
    ids = SeededIdSource(b"save", clock)
    inspector = EtabsInspector()
    server_workspace = tmp_path / "srvws"
    config = _etabs_config(etabs_control, *_launch_args(server_workspace))
    original = tmp_path / "original.EDB"
    original.write_bytes(b"model-v1")
    port, manager, spy, _identity = _rig(tmp_path, config, etabs_control, inspector, clock, ids, original)

    async def body() -> None:
        async with manager:
            await _launched(tmp_path, port, manager, spy, etabs_control, inspector, server_workspace)
            copy_key = await port.working_copy("m", tmp_path / "run" / "copies")
            data = json.loads(etabs_control.read_text())
            data["faults"].append({"fault": "conflict_on_save", "tool": "etabs_save_model"})
            etabs_control.write_text(json.dumps(data))
            with pytest.raises(ContractError) as refused:
                await port.save(copy_key, "pre_analysis")
            assert refused.value.detail.code is ErrorCode.CONFLICT
            saved = await port.save(copy_key, "pre_analysis")
            (copy,) = port.model_files(copy_key)
            assert saved.file_sha256 == _sha(copy)
            assert saved.file_name == copy.name
            assert saved.revision >= 1
            journaled = json.loads((tmp_path / "run" / "adapter" / "etabs_state.json").read_text())
            assert journaled["results_survived"][copy_key] is False

    anyio.run(body)


def test_open_original_and_restore(tmp_path: Path, etabs_control: Path) -> None:
    """AC8: the original opens in place, a save records it, and a restore reopens the bound instance."""

    clock = FixedClock(_START)
    ids = SeededIdSource(b"restore", clock)
    inspector = EtabsInspector()
    server_workspace = tmp_path / "srvws"
    config = _etabs_config(etabs_control, *_launch_args(server_workspace))
    original = tmp_path / "original.EDB"
    original.write_bytes(b"model-v1")
    port, manager, spy, _identity = _rig(tmp_path, config, etabs_control, inspector, clock, ids, original)

    async def body() -> None:
        async with manager:
            await _launched(tmp_path, port, manager, spy, etabs_control, inspector, server_workspace)
            assert await port.open_original("m") == original
            held = await port.locate("m")
            assert held is not None
            assert held.pid == FAKE_HOST_PID
            assert await port.locate("missing") is None
            # The bound instance holding another file is not this model.
            other = tmp_path / "other.EDB"
            other.write_bytes(b"other")
            await manager.call("etabs_mcp", "main", "etabs_open_model", {"path": str(other)}, CallEffect.WRITE)
            assert await port.locate("m") is None
            saved = await port.save("m", "pre_analysis")
            assert saved.file_sha256 == _sha(original)
            with pytest.raises(ContractError, match="hash") as refused:
                await port.restore("m", saved.model_copy(update={"file_sha256": "0" * 64}))
            assert refused.value.detail.code is ErrorCode.CONFLICT
            restored = await port.restore("m", saved)
            assert restored.pid == FAKE_HOST_PID

    anyio.run(body)


def test_restore_dead_instance_relaunches(tmp_path: Path, etabs_control: Path) -> None:
    """AC6/AC8: a dead binding relaunches and attaches anew; the old instance is left to close_started."""

    clock = FixedClock(_START)
    ids = SeededIdSource(b"relaunch", clock)
    inspector = EtabsInspector()
    server_workspace = tmp_path / "srvws"
    config = _etabs_config(etabs_control, *_launch_args(server_workspace))
    original = tmp_path / "original.EDB"
    original.write_bytes(b"model-v1")
    port, manager, spy, _identity = _rig(tmp_path, config, etabs_control, inspector, clock, ids, original)

    async def body() -> None:
        async with manager:
            await _launched(tmp_path, port, manager, spy, etabs_control, inspector, server_workspace)
            await port.open_original("m")
            saved = await port.save("m", "pre_analysis")
            old = await port.locate("m")
            assert old is not None
            # The host dies; the server writes a fresh record for a new host (the owner restarts ETABS).
            inspector.running.pop(FAKE_HOST_PID)
            await port.acquire("etabs")  # a lease over no live instance still succeeds
            _write_record(server_workspace, spy.processes[-1].pid, host_pid=4243)
            inspector.seed(4243, "t2")
            restored = await port.restore("m", saved)
            assert restored.pid == 4243
            assert (await port.locate("m")).instance_id == restored.instance_id
            # The old instance is left to close_started: it is gone, so nothing is closed or listed.
            await port.close_started("etabs", [old])
            assert not (tmp_path / "run" / "hosts" / "left_open.json").exists()

    anyio.run(body)


def test_save_without_open_refused(tmp_path: Path, etabs_control: Path) -> None:
    """A save with no bound instance is PRECONDITION_FAILED (model_open)."""

    clock = FixedClock(_START)
    ids = SeededIdSource(b"nosave", clock)
    inspector = EtabsInspector()
    config = _etabs_config(etabs_control, "--toolsets", "core,read")
    original = tmp_path / "original.EDB"
    original.write_bytes(b"model-v1")
    port, manager, _spy, _identity = _rig(tmp_path, config, etabs_control, inspector, clock, ids, original)

    async def body() -> None:
        async with manager:
            with pytest.raises(ContractError, match="not open") as refused:
                await port.save("m", "pre_analysis")
            assert refused.value.detail.code is ErrorCode.PRECONDITION_FAILED

    anyio.run(body)


def test_open_unknown_key_not_found(tmp_path: Path, etabs_control: Path) -> None:
    """An open of a model key the run never bound is NOT_FOUND."""

    clock = FixedClock(_START)
    ids = SeededIdSource(b"nokey", clock)
    inspector = EtabsInspector()
    config = _etabs_config(etabs_control, "--toolsets", "core,read")
    original = tmp_path / "original.EDB"
    original.write_bytes(b"model-v1")
    port, manager, _spy, _identity = _rig(tmp_path, config, etabs_control, inspector, clock, ids, original)

    async def body() -> None:
        async with manager:
            with pytest.raises(ContractError) as refused:
                await port.open_original("nope")
            assert refused.value.detail.code is ErrorCode.NOT_FOUND
            assert await port.read_units("nope", "no-such-instance") == UnitsState(
                loaded=False, ok=True, present=None, expected=""
            )

    anyio.run(body)


def test_restore_without_binding_launches(tmp_path: Path, etabs_control: Path) -> None:
    """A restore with no binding launches the instance and opens the saved file."""
    from eng_harness.ports import SavedModel

    clock = FixedClock(_START)
    ids = SeededIdSource(b"fresh", clock)
    inspector = EtabsInspector()
    server_workspace = tmp_path / "srvws"
    config = _etabs_config(etabs_control, *_launch_args(server_workspace))
    original = tmp_path / "original.EDB"
    original.write_bytes(b"model-v1")
    port, manager, spy, _identity = _rig(tmp_path, config, etabs_control, inspector, clock, ids, original)

    async def body() -> None:
        async with manager:
            server_pid = await _server_pid(manager, spy)
            _write_record(server_workspace, server_pid)
            inspector.seed(FAKE_HOST_PID, "t1")
            saved = SavedModel(
                model_id="mdl_01ARZ3NDEKTSV4RRFFQ69G5FAV",
                revision=0,
                fingerprint="",
                file_sha256=_sha(original),
                file_name=original.name,
            )
            restored = await port.restore("m", saved)
            assert restored.pid == FAKE_HOST_PID
            held = await port.locate("m")
            assert held is not None
            assert held.instance_id == restored.instance_id

    anyio.run(body)


def test_restore_attach_dead_refused(tmp_path: Path, etabs_control: Path) -> None:
    """A restore in attach mode with a dead instance has nowhere to relaunch to: HOST_NOT_CONNECTED."""
    from eng_harness.ports import SavedModel

    clock = FixedClock(_START)
    ids = SeededIdSource(b"attachdead", clock)
    inspector = EtabsInspector()
    config = _etabs_config(
        etabs_control, "--toolsets", "core,read", "--host-mode", "attach", "--host-instance", str(FAKE_HOST_PID)
    )
    original = tmp_path / "original.EDB"
    original.write_bytes(b"model-v1")
    port, manager, _spy, _identity = _rig(tmp_path, config, etabs_control, inspector, clock, ids, original)

    async def body() -> None:
        async with manager:
            saved = SavedModel(
                model_id="mdl_01ARZ3NDEKTSV4RRFFQ69G5FAV",
                revision=0,
                fingerprint="",
                file_sha256=_sha(original),
                file_name=original.name,
            )
            with pytest.raises(ContractError) as refused:
                await port.restore("m", saved)
            assert refused.value.detail.code is ErrorCode.HOST_NOT_CONNECTED

    anyio.run(body)


def test_locate_before_open_is_none(tmp_path: Path, etabs_control: Path) -> None:
    """A key the run never opened is not located, even with a live instance."""

    clock = FixedClock(_START)
    ids = SeededIdSource(b"unopened", clock)
    inspector = EtabsInspector()
    server_workspace = tmp_path / "srvws"
    config = _etabs_config(etabs_control, *_launch_args(server_workspace))
    original = tmp_path / "original.EDB"
    original.write_bytes(b"model-v1")
    port, manager, spy, _identity = _rig(tmp_path, config, etabs_control, inspector, clock, ids, original)

    async def body() -> None:
        async with manager:
            await _launched(tmp_path, port, manager, spy, etabs_control, inspector, server_workspace)
            assert await port.locate("m") is None  # a file is bound, but no instance holds it
            assert await port.locate("missing") is None

    anyio.run(body)


def _fresh_port(
    tmp_path: Path,
    config: Any,
    inspector: EtabsInspector,
    clock: FixedClock,
    ids: SeededIdSource,
    files: dict[str, Path],
    manager: ServerManager,
) -> Any:
    """A fresh port over the same run folder, as a resumed generation builds (no instance bindings)."""
    from eng_harness.adapters.etabs_mcp._session_ops import EtabsHostPort

    workspace = Workspace(root=tmp_path / "ws", classification=LocationClass.LOCAL)
    states = ModelStateStore(workspace, clock)
    return EtabsHostPort(
        identity=IdentityStore(workspace=workspace, states=states, ids=ids),
        sessions=manager,
        inspector=inspector,
        locks=HostLocks(
            tmp_path / "locks-fresh",
            run_id="b693",
            engine=ProcessIdentity(os.getpid(), "t0", "python"),
            clock=clock,
        ),
        clock=clock,
        ids=ids,
        run_dir=tmp_path / "run",
        files=files,
        server="etabs_mcp",
        config=config.servers["etabs_mcp"],
    )


def test_locate_rebinds_original_on_live_instance(tmp_path: Path, etabs_control: Path) -> None:
    """A fresh port whose live instance holds the model's file rebinds it and persists the binding."""

    clock = FixedClock(_START)
    ids = SeededIdSource(b"rebind", clock)
    inspector = EtabsInspector()
    server_workspace = tmp_path / "srvws"
    config = _etabs_config(etabs_control, *_launch_args(server_workspace))
    original = tmp_path / "original.EDB"
    original.write_bytes(b"model-v1")
    port, manager, spy, _identity = _rig(tmp_path, config, etabs_control, inspector, clock, ids, original)

    async def body() -> None:
        async with manager:
            await _launched(tmp_path, port, manager, spy, etabs_control, inspector, server_workspace)
            await port.open_original("m")
            fresh = _fresh_port(tmp_path, config, inspector, clock, ids, {"m": original}, manager)
            await fresh.ensure_launched()  # the fresh port's own live session instance, model still open on it
            held = await fresh.locate("m")
            assert held is not None
            assert held.pid == FAKE_HOST_PID
            again = await fresh.locate("m")
            assert again is not None
            assert again.instance_id == held.instance_id
            journaled = json.loads((tmp_path / "run" / "adapter" / "etabs_state.json").read_text())
            assert journaled["bound"]["m"] == held.instance_id

    anyio.run(body)


def test_locate_no_rebind_when_instance_holds_other_file(tmp_path: Path, etabs_control: Path) -> None:
    """A fresh port whose live instance holds a different file does not rebind."""

    clock = FixedClock(_START)
    ids = SeededIdSource(b"otherfile", clock)
    inspector = EtabsInspector()
    server_workspace = tmp_path / "srvws"
    config = _etabs_config(etabs_control, *_launch_args(server_workspace))
    original = tmp_path / "original.EDB"
    original.write_bytes(b"model-v1")
    port, manager, spy, _identity = _rig(tmp_path, config, etabs_control, inspector, clock, ids, original)

    async def body() -> None:
        async with manager:
            await _launched(tmp_path, port, manager, spy, etabs_control, inspector, server_workspace)
            await port.open_original("m")
            other = tmp_path / "other.EDB"
            other.write_bytes(b"other")
            await manager.call("etabs_mcp", "main", "etabs_open_model", {"path": str(other)}, CallEffect.WRITE)
            fresh = _fresh_port(tmp_path, config, inspector, clock, ids, {"m": original}, manager)
            await fresh.ensure_launched()
            assert await fresh.locate("m") is None

    anyio.run(body)


def test_locate_no_rebind_same_name_other_folder(tmp_path: Path, etabs_control: Path) -> None:
    """The open path must match the model's full path, never the file name alone."""

    clock = FixedClock(_START)
    ids = SeededIdSource(b"samename", clock)
    inspector = EtabsInspector()
    server_workspace = tmp_path / "srvws"
    config = _etabs_config(etabs_control, *_launch_args(server_workspace))
    original = tmp_path / "original.EDB"
    original.write_bytes(b"model-v1")
    port, manager, spy, _identity = _rig(tmp_path, config, etabs_control, inspector, clock, ids, original)

    async def body() -> None:
        async with manager:
            await _launched(tmp_path, port, manager, spy, etabs_control, inspector, server_workspace)
            await port.open_original("m")
            elsewhere = tmp_path / "elsewhere"
            elsewhere.mkdir()
            same_name = elsewhere / "original.EDB"
            same_name.write_bytes(b"model-v1")
            await manager.call("etabs_mcp", "main", "etabs_open_model", {"path": str(same_name)}, CallEffect.WRITE)
            fresh = _fresh_port(tmp_path, config, inspector, clock, ids, {"m": original}, manager)
            await fresh.ensure_launched()
            assert await fresh.locate("m") is None

    anyio.run(body)


def test_locate_no_live_instance_launches_nothing(tmp_path: Path, etabs_control: Path) -> None:
    """No live session instance (the host died): `locate` is `None` and nothing is launched."""

    clock = FixedClock(_START)
    ids = SeededIdSource(b"noslot", clock)
    inspector = EtabsInspector()
    server_workspace = tmp_path / "srvws"
    config = _etabs_config(etabs_control, *_launch_args(server_workspace))
    original = tmp_path / "original.EDB"
    original.write_bytes(b"model-v1")
    port, manager, spy, _identity = _rig(tmp_path, config, etabs_control, inspector, clock, ids, original)

    async def body() -> None:
        async with manager:
            await _launched(tmp_path, port, manager, spy, etabs_control, inspector, server_workspace)
            await port.open_original("m")
            fresh = _fresh_port(tmp_path, config, inspector, clock, ids, {"m": original}, manager)
            inspector.running.pop(FAKE_HOST_PID)  # the instance died with the crash: nothing live to rebind to
            starts_before = len(spy.specs)
            assert await fresh.locate("m") is None
            assert len(spy.specs) == starts_before

    anyio.run(body)


def test_locate_unknown_model_file_is_none(tmp_path: Path, etabs_control: Path) -> None:
    """A model key whose file this port does not know is not rebound, even with a live instance holding a file."""

    clock = FixedClock(_START)
    ids = SeededIdSource(b"unknown", clock)
    inspector = EtabsInspector()
    server_workspace = tmp_path / "srvws"
    config = _etabs_config(etabs_control, *_launch_args(server_workspace))
    original = tmp_path / "original.EDB"
    original.write_bytes(b"model-v1")
    port, manager, spy, _identity = _rig(tmp_path, config, etabs_control, inspector, clock, ids, original)

    async def body() -> None:
        async with manager:
            await _launched(tmp_path, port, manager, spy, etabs_control, inspector, server_workspace)
            await port.open_original("m")
            fresh = _fresh_port(tmp_path, config, inspector, clock, ids, {"m": original}, manager)
            await fresh.ensure_launched()
            assert await fresh.locate("missing") is None

    anyio.run(body)


def test_locate_ambiguous_file_is_none(tmp_path: Path, etabs_control: Path) -> None:
    """Two model keys of this port mapping to the open file: no rebind (ambiguous)."""

    clock = FixedClock(_START)
    ids = SeededIdSource(b"ambiguous", clock)
    inspector = EtabsInspector()
    server_workspace = tmp_path / "srvws"
    config = _etabs_config(etabs_control, *_launch_args(server_workspace))
    original = tmp_path / "original.EDB"
    original.write_bytes(b"model-v1")
    port, manager, spy, _identity = _rig(tmp_path, config, etabs_control, inspector, clock, ids, original)

    async def body() -> None:
        async with manager:
            await _launched(tmp_path, port, manager, spy, etabs_control, inspector, server_workspace)
            await port.open_original("m")
            fresh = _fresh_port(tmp_path, config, inspector, clock, ids, {"m": original, "m2": original}, manager)
            await fresh.ensure_launched()
            assert await fresh.locate("m") is None
            assert await fresh.locate("m2") is None

    anyio.run(body)


def test_locate_two_live_slots_is_none(tmp_path: Path, etabs_control: Path) -> None:
    """Two live session slots: an unbound original is not rebound, and nothing is bound or persisted.

    Public calls cannot produce two live slots (`ensure` always returns the first live slot), so
    the second slot is set up directly, cloned from the live one (cf. `port._session` access in
    `test_sap2000_state.py` / `test_build_ports.py`).
    """
    from dataclasses import replace

    clock = FixedClock(_START)
    ids = SeededIdSource(b"twoslots", clock)
    inspector = EtabsInspector()
    server_workspace = tmp_path / "srvws"
    config = _etabs_config(etabs_control, *_launch_args(server_workspace))
    original = tmp_path / "original.EDB"
    original.write_bytes(b"model-v1")
    port, manager, spy, _identity = _rig(tmp_path, config, etabs_control, inspector, clock, ids, original)

    async def body() -> None:
        async with manager:
            await _launched(tmp_path, port, manager, spy, etabs_control, inspector, server_workspace)
            await port.open_original("m")
            attach_config = _etabs_config(
                etabs_control,
                "--toolsets",
                "core,read",
                "--host-mode",
                "attach",
                "--host-instance",
                str(FAKE_HOST_PID),
            )
            fresh = _fresh_port(tmp_path, attach_config, inspector, clock, ids, {"m": original}, manager)
            held = await fresh.ensure_launched()
            first = fresh._session.slot(held.instance_id)
            assert first is not None
            extra = replace(first, instance_id="extra-instance", pid=4243)
            inspector.seed(4243, first.started_at)
            fresh._session._slots[extra.instance_id] = extra
            journal = tmp_path / "run" / "adapter" / "etabs_state.json"
            journal_before = journal.read_bytes()
            assert await fresh.locate("m") is None
            assert journal.read_bytes() == journal_before

    anyio.run(body)


def test_open_attached_with_model_open_is_conflict(tmp_path: Path, etabs_control: Path) -> None:
    """An open on an attached host with a model already open is refused as host_owned (interim CONFLICT)."""

    clock = FixedClock(_START)
    ids = SeededIdSource(b"owned", clock)
    inspector = EtabsInspector()
    config = _etabs_config(
        etabs_control,
        "--toolsets",
        "core,read",
        "--host-mode",
        "attach",
        "--host-instance",
        str(FAKE_HOST_PID),
    )
    original = tmp_path / "original.EDB"
    original.write_bytes(b"model-v1")
    etabs_control.write_text(
        json.dumps(
            {
                "faults": [],
                "attached": True,
                "seed": {
                    "model_open": True,
                    "model_path": str(original),
                    "model_id": "mdl_fake0001",
                    "model_revision": 0,
                },
            }
        )
    )
    port, manager, _spy, _identity = _rig(tmp_path, config, etabs_control, inspector, clock, ids, original)

    async def body() -> None:
        async with manager:
            inspector.seed(FAKE_HOST_PID, "t9")
            await port.ensure_launched()
            with pytest.raises(ContractError) as refused:
                await port.open_original("m")
            assert refused.value.detail.code is ErrorCode.CONFLICT
            assert refused.value.detail.hint is not None

    anyio.run(body)


def test_check_model_owned_by_next_task(tmp_path: Path, etabs_control: Path) -> None:
    """check_model is wired by plan 0016 T4; until then it refuses as INTERNAL."""

    clock = FixedClock(_START)
    ids = SeededIdSource(b"check", clock)
    inspector = EtabsInspector()
    server_workspace = tmp_path / "srvws"
    config = _etabs_config(etabs_control, *_launch_args(server_workspace))
    original = tmp_path / "original.EDB"
    original.write_bytes(b"model-v1")
    port, manager, spy, _identity = _rig(tmp_path, config, etabs_control, inspector, clock, ids, original)

    async def body() -> None:
        async with manager:
            await _launched(tmp_path, port, manager, spy, etabs_control, inspector, server_workspace)
            await port.open_original("m")
            with pytest.raises(ContractError, match="plan 0016 T4") as refused:
                await port.check_model("m")
            assert refused.value.detail.code is ErrorCode.INTERNAL
            with pytest.raises(ContractError, match="not open") as missing:
                await port.check_model("nope")
            assert missing.value.detail.code is ErrorCode.PRECONDITION_FAILED

    anyio.run(body)


def test_attach_to_a_pid_the_engine_may_not_open_is_host_not_connected(tmp_path: Path, etabs_control: Path) -> None:
    """Lane 18 walk: the configured attach pid exists but `OpenProcess` is refused (the inspector raises
    `ProcessAccessDeniedError` by design); binding must refuse as HOST_NOT_CONNECTED, not propagate the
    raw permission error out of the run."""
    from eng_harness.servers._procinfo import ProcessAccessDeniedError

    class DeniedInspector(EtabsInspector):
        def identity(self, pid: int) -> ProcessIdentity | None:
            raise ProcessAccessDeniedError(f"OpenProcess({pid}) failed: access denied")

    clock = FixedClock(_START)
    ids = SeededIdSource(b"denied", clock)
    config = _etabs_config(
        etabs_control, "--toolsets", "core,read", "--host-mode", "attach", "--host-instance", str(FAKE_HOST_PID)
    )
    original = tmp_path / "original.EDB"
    original.write_bytes(b"model-v1")
    port, manager, _spy, _identity = _rig(tmp_path, config, etabs_control, DeniedInspector(), clock, ids, original)

    async def body() -> None:
        async with manager:
            with pytest.raises(ContractError, match="no running process with pid") as refused:
                await port.ensure_launched()
            assert refused.value.detail.code is ErrorCode.HOST_NOT_CONNECTED

    anyio.run(body)
