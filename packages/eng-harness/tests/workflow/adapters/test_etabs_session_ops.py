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

from eng_harness.servers import CallEffect, ServerManager, ServersConfig
from eng_harness.servers._hostlock import HostLocks
from eng_harness.servers._platform import platform_inspector, platform_launcher
from eng_harness.servers._procinfo import ProcessIdentity

FAKE = Path(__file__).resolve().parents[2] / "fakes" / "etabs_mcp" / "server.py"
COMMIT = "faa20c88dc3214b8bdac5ef141521ce492dfc1c2"  # the pinned etabs-mcp commit (plan 0016 T1)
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
                    "args": [str(FAKE), *args],
                    "env": {"ETABS_MCP_FAKE_CONTROL": str(control)},
                    "client_grace_s": 5,
                    "max_restarts_per_run": max_restarts,
                    "shutdown_grace_s": 5,
                    "build": {
                        "etabs_mcp_commit": COMMIT,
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


async def _server_pid(manager: ServerManager, server: str = "etabs_mcp") -> int:
    """Start the server with a status call and return its process pid."""
    await manager.call(server, "main", "etabs_get_model_status", {}, CallEffect.READ)
    pid: int = manager._roles[(server, "main")].live.launched.pid  # noqa: SLF001
    return pid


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
) -> tuple[Any, ServerManager]:
    """The etabs host port with the model `original` bound as `m`, and its server manager."""
    from eng_harness.adapters._identity import IdentityStore
    from eng_harness.adapters.etabs_mcp._session_ops import EtabsHostPort

    workspace = Workspace(root=tmp_path / "ws", classification=LocationClass.LOCAL)
    states = ModelStateStore(workspace, clock)
    run_dir = tmp_path / "run"
    manager = ServerManager(config, run_dir, launcher=platform_launcher(platform_inspector()))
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
        files={"m": original},
        server=server,
        config=config.servers[server],
    )
    return port, manager


async def _launched(
    tmp_path: Path,
    port: Any,
    manager: ServerManager,
    control: Path,
    inspector: EtabsInspector,
    server_workspace: Path,
    server: str = "etabs_mcp",
) -> Any:
    """Start the server, seed its instance record and identify the launch."""
    server_pid = await _server_pid(manager, server)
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
    from eng_harness.adapters.etabs_mcp._session_ops import EtabsHostPort  # noqa: F401  # fails until T3

    clock = FixedClock(_START)
    ids = SeededIdSource(b"copy", clock)
    inspector = EtabsInspector()
    server_workspace = tmp_path / "srvws"
    config = _etabs_config(etabs_control, *_launch_args(server_workspace))
    original = tmp_path / "original.EDB"
    original.write_bytes(b"model-v1")
    port, manager = _rig(tmp_path, config, etabs_control, inspector, clock, ids, original)

    async def body() -> None:
        async with manager:
            await _launched(tmp_path, port, manager, etabs_control, inspector, server_workspace)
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
            # The copy's identity derives from the original through the server's save_as lineage.
            saved = await port.save(copy_key, "pre_analysis")
            states = port._identity._states  # noqa: SLF001
            copy_state = states.get(saved.model_id)
            assert copy_state is not None
            assert copy_state.derived_from is not None
            original_id = port._identity.resolve(original).model_id  # noqa: SLF001
            assert copy_state.derived_from == original_id
            # A second working copy refuses: the destination already exists.
            with pytest.raises(ContractError, match="already exists") as refused:
                await port.working_copy("m", tmp_path / "run" / "copies")
            assert refused.value.detail.code is ErrorCode.CONFLICT

    anyio.run(body)


def test_save_conflict_and_results_flag(tmp_path: Path, etabs_control: Path) -> None:
    """AC8: save confirms, an externally changed file gives CONFLICT, and the survival flag is journaled."""
    from eng_harness.adapters.etabs_mcp._session_ops import EtabsHostPort  # noqa: F401  # fails until T3

    clock = FixedClock(_START)
    ids = SeededIdSource(b"save", clock)
    inspector = EtabsInspector()
    server_workspace = tmp_path / "srvws"
    config = _etabs_config(etabs_control, *_launch_args(server_workspace))
    original = tmp_path / "original.EDB"
    original.write_bytes(b"model-v1")
    port, manager = _rig(tmp_path, config, etabs_control, inspector, clock, ids, original)

    async def body() -> None:
        async with manager:
            await _launched(tmp_path, port, manager, etabs_control, inspector, server_workspace)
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
    from eng_harness.adapters.etabs_mcp._session_ops import EtabsHostPort  # noqa: F401  # fails until T3

    clock = FixedClock(_START)
    ids = SeededIdSource(b"restore", clock)
    inspector = EtabsInspector()
    server_workspace = tmp_path / "srvws"
    config = _etabs_config(etabs_control, *_launch_args(server_workspace))
    original = tmp_path / "original.EDB"
    original.write_bytes(b"model-v1")
    port, manager = _rig(tmp_path, config, etabs_control, inspector, clock, ids, original)

    async def body() -> None:
        async with manager:
            await _launched(tmp_path, port, manager, etabs_control, inspector, server_workspace)
            assert await port.open_original("m") == original
            held = await port.locate("m")
            assert held is not None
            assert held.pid == FAKE_HOST_PID
            assert await port.locate("missing") is None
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
    from eng_harness.adapters.etabs_mcp._session_ops import EtabsHostPort  # noqa: F401  # fails until T3

    clock = FixedClock(_START)
    ids = SeededIdSource(b"relaunch", clock)
    inspector = EtabsInspector()
    server_workspace = tmp_path / "srvws"
    config = _etabs_config(etabs_control, *_launch_args(server_workspace))
    original = tmp_path / "original.EDB"
    original.write_bytes(b"model-v1")
    port, manager = _rig(tmp_path, config, etabs_control, inspector, clock, ids, original)

    async def body() -> None:
        async with manager:
            await _launched(tmp_path, port, manager, etabs_control, inspector, server_workspace)
            await port.open_original("m")
            saved = await port.save("m", "pre_analysis")
            old = await port.locate("m")
            assert old is not None
            # The host dies; the server writes a fresh record for a new host (the owner restarts ETABS).
            inspector.running.pop(FAKE_HOST_PID)
            server_pid = manager._roles[("etabs_mcp", "main")].live.launched.pid  # noqa: SLF001
            _write_record(server_workspace, server_pid, host_pid=4243)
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
    from eng_harness.adapters.etabs_mcp._session_ops import EtabsHostPort  # noqa: F401  # fails until T3

    clock = FixedClock(_START)
    ids = SeededIdSource(b"nosave", clock)
    inspector = EtabsInspector()
    config = _etabs_config(etabs_control, "--toolsets", "core,read")
    original = tmp_path / "original.EDB"
    original.write_bytes(b"model-v1")
    port, manager = _rig(tmp_path, config, etabs_control, inspector, clock, ids, original)

    async def body() -> None:
        async with manager:
            with pytest.raises(ContractError, match="not open") as refused:
                await port.save("m", "pre_analysis")
            assert refused.value.detail.code is ErrorCode.PRECONDITION_FAILED

    anyio.run(body)


def test_open_unknown_key_not_found(tmp_path: Path, etabs_control: Path) -> None:
    """An open of a model key the run never bound is NOT_FOUND."""
    from eng_harness.adapters.etabs_mcp._session_ops import EtabsHostPort  # noqa: F401  # fails until T3

    clock = FixedClock(_START)
    ids = SeededIdSource(b"nokey", clock)
    inspector = EtabsInspector()
    config = _etabs_config(etabs_control, "--toolsets", "core,read")
    original = tmp_path / "original.EDB"
    original.write_bytes(b"model-v1")
    port, manager = _rig(tmp_path, config, etabs_control, inspector, clock, ids, original)

    async def body() -> None:
        async with manager:
            with pytest.raises(ContractError) as refused:
                await port.open_original("nope")
            assert refused.value.detail.code is ErrorCode.NOT_FOUND

    anyio.run(body)


def test_check_model_owned_by_next_task(tmp_path: Path, etabs_control: Path) -> None:
    """check_model is wired by plan 0016 T4; until then it refuses as INTERNAL."""
    from eng_harness.adapters.etabs_mcp._session_ops import EtabsHostPort  # noqa: F401  # fails until T3

    clock = FixedClock(_START)
    ids = SeededIdSource(b"check", clock)
    inspector = EtabsInspector()
    config = _etabs_config(etabs_control, "--toolsets", "core,read")
    original = tmp_path / "original.EDB"
    original.write_bytes(b"model-v1")
    port, manager = _rig(tmp_path, config, etabs_control, inspector, clock, ids, original)

    async def body() -> None:
        async with manager:
            with pytest.raises(ContractError) as refused:
                await port.check_model("m")
            assert refused.value.detail.code is ErrorCode.INTERNAL

    anyio.run(body)
