"""Multi-section runs through `build_ports` over the synthetic fakes (lane 18, option A).

Two server sections (etabs-mcp in attach mode and safe-mcp in launch mode, or safe-mcp beside generic-mcp)
are assembled by one real `build_ports` call into the routed composite ports. Each test drives the composite
and asserts at the fakes and at each section's `ServerManager.call` boundary that tools, approvals, closes,
failures and leases stay inside their own section.
"""

import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any, cast

import anyio
import pytest
from eng_contract.envelope import FailureEnvelope, SuccessEnvelope
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.store import LocationClass, ResultStore, Workspace

from eng_harness import adapters
from eng_harness.adapters import build_ports
from eng_harness.adapters._ledger import WriteLedger
from eng_harness.adapters.csi import csi_allowlist
from eng_harness.servers import ConfigError, ServersConfig
from eng_harness.servers._hostlock import HostLocks
from eng_harness.servers._platform import platform_inspector, platform_launcher
from eng_harness.servers._procinfo import ProcessIdentity
from workflow.adapters._safe_mcp_case import arm_fault, safe_calls
from workflow.adapters.test_etabs_session_ops import FAKE_HOST_PID as FAKE_HOST_PID
from workflow.adapters.test_etabs_state import _seed_kinds

FAKES = Path(__file__).resolve().parents[2] / "fakes"
FAKE_ETABS = FAKES / "etabs_mcp" / "server.py"
FAKE_SAFE = FAKES / "safe_mcp" / "server.py"
FAKE_GENERIC = FAKES / "generic_mcp" / "server.py"
FAKE_CSI = FAKES / "sasaah_csi" / "server.py"


class _CombinedInspector:
    """The etabs attach inspector and the safe launch inspector over one seeded process table.

    Both fakes bind host pid 4242, so entries are kept per (pid, start, image) and matched whole: `alive`
    and `snapshot` distinguish the ETABS and SAFE instances by image, and `identity(4242)` answers the
    ETABS attach entry (the only caller that asks by pid alone).
    """

    def __init__(self, safe_control: Path) -> None:
        self._safe_control = safe_control
        self.entries: list[ProcessIdentity] = []
        self.terminated: list[ProcessIdentity] = []

    def seed(self, pid: int, started_at: str, exe: str) -> None:
        entry = ProcessIdentity(pid, started_at, exe)
        if entry not in self.entries:
            self.entries.append(entry)

    def _ingest_safe(self) -> None:
        try:
            launched = json.loads(self._safe_control.read_text()).get("launched", [])
        except OSError, ValueError:
            return
        for pid in launched:
            if isinstance(pid, int):
                entry = ProcessIdentity(pid, f"launched-{pid}", "SAFE.exe")
                if entry not in self.entries and entry not in self.terminated:
                    self.entries.append(entry)

    def identity(self, pid: int) -> ProcessIdentity | None:
        self._ingest_safe()
        found = [entry for entry in self.entries if entry.pid == pid]
        if not found:
            return None
        return next((entry for entry in found if entry.exe_name == "ETABS.exe"), found[0])

    def alive(self, identity: ProcessIdentity) -> bool:
        self._ingest_safe()
        return identity in self.entries

    def children(self, pid: int) -> list[ProcessIdentity]:
        del pid
        return []

    def snapshot(self, exe_names: list[str]) -> list[ProcessIdentity]:
        self._ingest_safe()
        return [entry for entry in self.entries if entry.exe_name in exe_names]

    def terminate(self, identity: ProcessIdentity) -> bool:
        if not self.alive(identity):
            return False
        self.entries.remove(identity)
        self.terminated.append(identity)
        return True


def _inspector(safe_control: Path) -> _CombinedInspector:
    inspector = _CombinedInspector(safe_control)
    engine = platform_inspector().identity(os.getpid())
    assert engine is not None
    inspector.seed(engine.pid, engine.started_at, engine.exe_name)
    inspector.seed(FAKE_HOST_PID, "t1", "ETABS.exe")
    return inspector


def _etabs_section(etabs_control: Path) -> dict[str, Any]:
    return {
        "adapter": "etabs-mcp",
        "command": sys.executable,
        "args": [
            str(FAKE_ETABS),
            "--timeout-fast",
            "10",
            "--timeout-normal",
            "60",
            "--timeout-long",
            "7200",
            "--toolsets",
            "core,read,results,file,define,edit,loads,analysis,tables,host_design",
            "--host-mode",
            "attach",
            "--host-instance",
            str(FAKE_HOST_PID),
        ],
        "env": {"ETABS_MCP_FAKE_CONTROL": str(etabs_control)},
        "audit_log": False,
        "client_grace_s": 5,
        # Both sections run the same interpreter executable of the fakes, so they carry one pin (spec 0008 AC1).
        "build": {"server_commit": "9" * 40, "uv_lock_sha256": "8" * 64, "version": "0.1.0"},
        "host_key": "etabs",
        "roles": {"main": {"classes": ["session", "call", "long"], "call_timeout_s": 30}},
    }


def _safe_section(tmp_path: Path, safe_control: Path) -> dict[str, Any]:
    return {
        "adapter": "safe-mcp",
        "command": sys.executable,
        "args": [
            str(FAKE_SAFE),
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
        "env": {"SAFE_MCP_FAKE_CONTROL": str(safe_control)},
        "audit_log": False,
        "client_grace_s": 5,
        "build": {"server_commit": "9" * 40, "uv_lock_sha256": "8" * 64, "version": "0.1.0"},
        "host_key": "safe",
        "product": "SAFE",
        "roles": {"main": {"classes": ["session", "call", "long"], "call_timeout_s": 30}},
    }


def _pair_config(
    tmp_path: Path, etabs_control: Path, safe_control: Path, model_servers: dict[str, str] | None = None
) -> ServersConfig:
    """The etabs-mcp (attach) and safe-mcp (launch) sections of one multi-section run."""
    return ServersConfig.model_validate(
        {
            "servers": {"etabs_mcp": _etabs_section(etabs_control), "safe": _safe_section(tmp_path, safe_control)},
            "host_programs": {"etabs": {"executables": ["ETABS.exe"]}},
            "model_servers": model_servers or {},
        }
    )


def _generic_safe_config(tmp_path: Path, generic_control: Path, safe_control: Path) -> ServersConfig:
    """The safe-mcp and generic-mcp sections of one multi-section run (the generic fake's profile)."""
    return ServersConfig.model_validate(
        {
            "servers": {
                "safe": _safe_section(tmp_path, safe_control),
                "dxf": {
                    "adapter": "generic-mcp",
                    "command": sys.executable,
                    "args": [str(FAKE_GENERIC)],
                    "env": {"GENERIC_MCP_FAKE_CONTROL": str(generic_control)},
                    "client_grace_s": 5,
                    "max_restarts_per_run": 1,
                    "shutdown_grace_s": 5,
                    # The same one pin as the safe section: both fakes run the same interpreter executable.
                    "build": {"server_commit": "9" * 40, "uv_lock_sha256": "8" * 64, "version": "0.1.0"},
                    "host_key": "dxf",
                    "profile": "test_fake",
                    "roles": {"main": {"classes": ["session", "call", "long"], "call_timeout_s": 30}},
                },
            }
        }
    )


def _etabs_csi_config(etabs_control: Path, model_servers: dict[str, str] | None = None) -> ServersConfig:
    """An etabs-mcp section beside a CSI ETABS section: both claim `.edb` (the ambiguous-extension pair)."""
    exe_sha = hashlib.sha256(FAKE_CSI.read_bytes()).hexdigest()
    return ServersConfig.model_validate(
        {
            "servers": {
                "etabs_mcp": _etabs_section(etabs_control),
                "csi": {
                    "adapter": "sasaah-csi-mcp",
                    "command": str(FAKE_CSI),
                    "args": ["--disable-script"],
                    "client_grace_s": 5,
                    "build": {"sasaah_commit": csi_allowlist().sasaah_commit, "exe_sha256": exe_sha},
                    "host_key": "csi",
                    "product": "ETABS",
                    "roles": {"main": {"classes": ["session", "call", "long"], "call_timeout_s": 30}},
                },
            },
            "host_programs": {"etabs": {"executables": ["ETABS.exe"]}},
            "model_servers": model_servers or {},
        }
    )


def _controls(tmp_path: Path) -> tuple[Path, Path]:
    """The etabs fake's seeded control (attach, model closed) and the safe fake's empty control."""
    etabs_control = tmp_path / "etabs-control.json"
    seed = _seed_kinds()
    seed["model_open"] = False
    etabs_control.write_text(json.dumps({"faults": [], "attached": True, "seed": seed}), encoding="utf-8")
    safe_control = tmp_path / "safe-control.json"
    safe_control.write_text(json.dumps({"faults": [], "seed": {}}), encoding="utf-8")
    return etabs_control, safe_control


def _build(
    tmp_path: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
    config: ServersConfig,
    inspector: _CombinedInspector,
    files: dict[str, Path],
) -> Any:
    workspace = Workspace(root=tmp_path / "ws", classification=LocationClass.LOCAL)
    return build_ports(
        config,
        workspace,
        store,
        run_dir,
        clock,
        ids,
        inspector=inspector,
        launcher=platform_launcher(platform_inspector()),
        lock_dir=tmp_path / "locks",
        files=files,
    )


def _children(ports: Any, config: ServersConfig) -> dict[str, Any]:
    return dict(zip(config.servers, ports._children, strict=True))


def _record(child: Any, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, dict[str, Any]]]:
    """Record one child section's `ServerManager.call` boundary as `(server, tool, arguments)`."""
    sent: list[tuple[str, str, dict[str, Any]]] = []
    send = child.servers.call

    async def record(server: str, role: str, name: str, arguments: Any, effect: Any) -> Any:
        sent.append((server, name, dict(arguments)))
        return await send(server, role, name, arguments, effect)

    monkeypatch.setattr(child.servers, "call", record)
    return sent


async def _open_etabs(child: Any) -> None:
    await child.host_port.ensure_launched()
    await child.host_port.open_original("etabs_model")


def _pair_rig(
    tmp_path: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[
    Any, dict[str, Any], Path, Path, list[tuple[str, str, dict[str, Any]]], list[tuple[str, str, dict[str, Any]]]
]:
    """The etabs+safe composite with both model files bound and both section boundaries recorded."""
    etabs_control, safe_control = _controls(tmp_path)
    config = _pair_config(tmp_path, etabs_control, safe_control)
    etabs_model = tmp_path / "tower.EDB"
    etabs_model.write_bytes(b"synthetic etabs model")
    safe_model = tmp_path / "footing.FDB"
    safe_model.write_bytes(b"synthetic safe model")
    ports = _build(
        tmp_path,
        store,
        run_dir,
        clock,
        ids,
        config,
        _inspector(safe_control),
        {"etabs_model": etabs_model, "safe_model": safe_model},
    )
    children = _children(ports, config)
    etabs_sent = _record(children["etabs_mcp"], monkeypatch)
    safe_sent = _record(children["safe"], monkeypatch)
    return ports, children, etabs_control, safe_control, etabs_sent, safe_sent


def test_each_tool_served_only_by_its_section(
    tmp_path: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(a) Each tool reaches only its section's server; a tool of A through the composite never reaches B."""
    ports, children, _etabs_control, safe_control, etabs_sent, safe_sent = _pair_rig(
        tmp_path, store, run_dir, clock, ids, monkeypatch
    )

    async def body() -> None:
        async with ports:
            await _open_etabs(children["etabs_mcp"])
            safe_copy = await ports.host_port.working_copy("safe_model", tmp_path / "copies")
            assert (await ports.tool_port.describe("etabs_read_model_state")).host_key == "etabs"
            assert (await ports.tool_port.describe("safe_read_model_state")).host_key == "safe"

            etabs_mark, safe_mark = len(etabs_sent), len(safe_calls(safe_control))
            safe_rec_mark = len(safe_sent)
            answer = await ports.tool_port.call(
                "etabs_read_model_state", {"model": "etabs_model"}, op_id=ids.new_ulid(), model="etabs_model"
            )
            assert isinstance(answer, SuccessEnvelope), answer
            assert len(etabs_sent) > etabs_mark  # the composed read's sub-calls reached A's server
            assert len(safe_calls(safe_control)) == safe_mark  # B's fake saw nothing of A's call
            assert len(safe_sent) == safe_rec_mark

            etabs_mark = len(etabs_sent)
            answer = await ports.tool_port.call(
                "safe_read_model_state", {"model": safe_copy}, op_id=ids.new_ulid(), model=safe_copy
            )
            assert isinstance(answer, SuccessEnvelope), answer
            assert len(safe_calls(safe_control)) > safe_mark  # B's composed sub-calls reached B's server
            assert len(etabs_sent) == etabs_mark  # A's server saw nothing of B's call

            etabs_mark, safe_mark = len(etabs_sent), len(safe_sent)
            with pytest.raises(ContractError) as raised:
                await ports.tool_port.call("etabs_not_on_any_allowlist", {}, op_id="op-x", model=None)
            assert raised.value.detail.code is ErrorCode.INVALID_ARGUMENT
            assert raised.value.detail.field == "tool"
            assert len(etabs_sent) == etabs_mark
            assert len(safe_sent) == safe_mark

    anyio.run(body)


def test_write_confirm_sent_only_as_single_section_port_sends_it(
    tmp_path: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(b) A write through the composite carries `confirm` exactly as the section's own port sends it."""
    ports, children, _etabs_control, safe_control, etabs_sent, safe_sent = _pair_rig(
        tmp_path, store, run_dir, clock, ids, monkeypatch
    )

    async def body() -> None:
        async with ports:
            await _open_etabs(children["etabs_mcp"])
            safe_copy = await ports.host_port.working_copy("safe_model", tmp_path / "copies")

            save_op = ids.new_ulid()
            saved_safe = await ports.tool_port.call(
                "safe_save_model", {"model": safe_copy}, op_id=save_op, model=safe_copy
            )
            assert isinstance(saved_safe, SuccessEnvelope), saved_safe
            save_sent = [args for _server, name, args in safe_sent if name == "safe_save_model"]
            assert len(save_sent) == 1
            assert save_sent[0]["confirm"] is True
            assert save_sent[0]["op_id"] == save_op
            fake_calls = [call for call in safe_calls(safe_control) if call["tool"] == "safe_save_model"]
            assert len(fake_calls) == 1
            assert fake_calls[0]["op_id"] == save_op

            deleted = await ports.tool_port.call(
                "etabs_delete_analysis_results",
                {"model": "etabs_model"},
                op_id=ids.new_ulid(),
                model="etabs_model",
            )
            assert isinstance(deleted, SuccessEnvelope), deleted
            delete_sent = [args for _server, name, args in etabs_sent if name == "etabs_delete_analysis_results"]
            assert delete_sent
            assert all(args["confirm"] is True for args in delete_sent)

    anyio.run(body)


def test_generic_path_gate_refuses_outside_path_when_generic_is_one_of_two(
    tmp_path: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(b) The generic-mcp path gate still refuses a path outside the run folder and workspace, beside safe-mcp."""
    _etabs_control, safe_control = _controls(tmp_path)
    generic_control = tmp_path / "generic-control.json"
    generic_control.write_text(json.dumps({"faults": []}), encoding="utf-8")
    text = (FAKES / "generic_mcp" / "profile.toml").read_text(encoding="utf-8")
    monkeypatch.setattr(adapters, "_generic_profile_text", lambda _name: text, raising=False)
    safe_model = tmp_path / "footing.FDB"
    safe_model.write_bytes(b"synthetic safe model")
    plan = tmp_path / "plan.dxf"
    plan.write_bytes(b"0\nSECTION\n")
    config = _generic_safe_config(tmp_path, generic_control, safe_control)
    ports = _build(
        tmp_path,
        store,
        run_dir,
        clock,
        ids,
        config,
        _inspector(safe_control),
        {"safe_model": safe_model, "plan": plan},
    )

    async def body() -> None:
        async with ports:
            outside = tmp_path / "outside" / "plan.dxf"
            refused = await ports.tool_port.call(
                "test_open_drawing",
                {"path": str(outside), "drawing_units": "mm"},
                op_id=ids.new_ulid(),
                model=None,
            )
            assert isinstance(refused, FailureEnvelope), refused
            assert refused.error.code is ErrorCode.INVALID_ARGUMENT
            assert refused.error.field == "path"
            assert safe_calls(safe_control) == []  # nothing reached the other section's server
            opened = await ports.tool_port.call(
                "test_open_drawing",
                {"path": str(run_dir / "plan.dxf"), "drawing_units": "mm"},
                op_id=ids.new_ulid(),
                model=None,
            )
            assert isinstance(opened, SuccessEnvelope), opened

    anyio.run(body)


def test_close_started_closes_only_that_sections_instances(
    tmp_path: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(c) `close_started(host_key, ...)` ends only the instances that section started, never the other's."""
    ports, children, _etabs_control, safe_control, _etabs_sent, _safe_sent = _pair_rig(
        tmp_path, store, run_dir, clock, ids, monkeypatch
    )

    async def body() -> None:
        async with ports:
            await _open_etabs(children["etabs_mcp"])
            safe_copy = await ports.host_port.working_copy("safe_model", tmp_path / "copies")
            assert await ports.host_port.locate("etabs_model") is not None
            assert await ports.host_port.started_instances("etabs") == []  # attached: never listed or closed
            safe_started = await ports.host_port.started_instances("safe")
            assert len(safe_started) == 1
            launched = json.loads(safe_control.read_text())["launched"]
            assert safe_started[0].pid in launched

            await ports.host_port.close_started("safe", safe_started)

            assert await ports.host_port.locate(safe_copy) is None
            assert await ports.host_port.locate("etabs_model") is not None  # the other section is untouched

    anyio.run(body)


def _read_parts(store: ResultStore, answer: SuccessEnvelope) -> dict[str, Any]:
    return {key: store.payload(cast(str, ref)) for key, ref in answer.summary.items()}


def test_failure_on_one_section_sends_nothing_to_the_other_and_applies_nothing(
    tmp_path: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(d) A fake fault on the safe write stops that call; the etabs section gets nothing and applies nothing."""
    ports, children, _etabs_control, safe_control, etabs_sent, _safe_sent = _pair_rig(
        tmp_path, store, run_dir, clock, ids, monkeypatch
    )

    async def body() -> None:
        async with ports:
            await _open_etabs(children["etabs_mcp"])
            safe_copy = await ports.host_port.working_copy("safe_model", tmp_path / "copies")
            before = await ports.tool_port.call(
                "etabs_read_model_state", {"model": "etabs_model"}, op_id=ids.new_ulid(), model="etabs_model"
            )
            assert isinstance(before, SuccessEnvelope), before
            before_parts = _read_parts(store, before)
            safe_copy_file = tmp_path / "copies" / "footing.FDB"
            safe_sha_before = hashlib.sha256(safe_copy_file.read_bytes()).hexdigest()

            arm_fault(safe_control, "conflict_on_save", "safe_save_model")
            etabs_mark = len(etabs_sent)
            failed = await ports.tool_port.call(
                "safe_save_model", {"model": safe_copy}, op_id=ids.new_ulid(), model=safe_copy
            )
            assert isinstance(failed, FailureEnvelope), failed
            assert len(etabs_sent) == etabs_mark  # the port sent nothing to the other section afterwards

            ledger = WriteLedger(run_dir)
            rows = [json.loads(line) for line in ledger.path.read_text(encoding="utf-8").splitlines()]
            assert [row["tool"] for row in rows] == ["safe_save_model"]  # no etabs write was journaled
            assert hashlib.sha256(safe_copy_file.read_bytes()).hexdigest() == safe_sha_before

            after = await ports.tool_port.call(
                "etabs_read_model_state", {"model": "etabs_model"}, op_id=ids.new_ulid(), model="etabs_model"
            )
            assert isinstance(after, SuccessEnvelope), after
            assert _read_parts(store, after) == before_parts  # the etabs model shows no partial write

    anyio.run(body)


def test_acquire_takes_only_that_sections_lock_and_leases_coexist(
    tmp_path: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(e) `acquire` locks only its own host key's instances; leases on two host keys coexist."""
    ports, children, _etabs_control, _safe_control, _etabs_sent, _safe_sent = _pair_rig(
        tmp_path, store, run_dir, clock, ids, monkeypatch
    )

    async def body() -> None:
        async with ports:
            await _open_etabs(children["etabs_mcp"])
            await ports.host_port.working_copy("safe_model", tmp_path / "copies")
            # A second engine over the same lock folder: lock files stay after release, so freedom is
            # observable only by whether this other engine may take the instance lock.
            other = HostLocks(
                tmp_path / "locks",
                run_id="other-run",
                engine=ProcessIdentity(999999, "t-other", "python.exe"),
                clock=clock,
            )
            etabs_instance = ProcessIdentity(FAKE_HOST_PID, "t1", "ETABS.exe")
            safe_instance = ProcessIdentity(FAKE_HOST_PID, f"launched-{FAKE_HOST_PID}", "SAFE.exe")

            def locked(program: str, instance: ProcessIdentity) -> bool:
                code: ErrorCode | None = None
                try:
                    other.acquire(program, instance)
                except ContractError as error:
                    code = error.detail.code
                if code is None:
                    return False
                assert code is ErrorCode.HOST_LOCKED
                return True

            etabs_lease = await ports.host_port.acquire("etabs")
            safe_lease = await ports.host_port.acquire("safe")
            assert (etabs_lease.host_key, safe_lease.host_key) == ("etabs", "safe")
            assert etabs_lease.lease_id != safe_lease.lease_id  # the two leases coexist
            assert locked("etabs", etabs_instance)
            assert locked("SAFE", safe_instance)

            await ports.host_port.release(etabs_lease)
            assert not locked("etabs", etabs_instance)  # freed by its own section's release only
            assert locked("SAFE", safe_instance)

            await ports.host_port.release(safe_lease)
            assert not locked("SAFE", safe_instance)
            other.release_all()

    anyio.run(body)


def test_unrouted_and_ambiguous_models_refused_before_any_start(
    tmp_path: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """(f) A model claimed by no section, or by two, is a `ConfigError` on `files.<key>`; nothing starts."""
    etabs_control, safe_control = _controls(tmp_path)
    mystery = tmp_path / "mystery.XYZ"
    mystery.write_bytes(b"synthetic mystery model")
    config = _pair_config(tmp_path, etabs_control, safe_control)
    with pytest.raises(ConfigError) as unrouted:
        _build(tmp_path, store, run_dir, clock, ids, config, _inspector(safe_control), {"mystery": mystery})
    assert unrouted.value.key == "files.mystery"
    assert not (run_dir / "servers").exists()

    tower = tmp_path / "tower.EDB"
    tower.write_bytes(b"synthetic etabs model")
    ambiguous = _etabs_csi_config(etabs_control)  # etabs-mcp and CSI ETABS both claim `.edb`
    with pytest.raises(ConfigError) as two_claimants:
        _build(tmp_path, store, run_dir, clock, ids, ambiguous, _inspector(safe_control), {"tower": tower})
    assert two_claimants.value.key == "files.tower"
    assert "etabs_mcp" in str(two_claimants.value)
    assert "csi" in str(two_claimants.value)
    assert not (run_dir / "servers").exists()


def test_model_servers_override_wins_over_extension(
    tmp_path: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """(f) `[model_servers]` routes the model even when its extension is ambiguous or claimed by none."""
    etabs_control, safe_control = _controls(tmp_path)
    tower = tmp_path / "tower.EDB"
    tower.write_bytes(b"synthetic etabs model")
    config = _etabs_csi_config(etabs_control, model_servers={"tower": "etabs_mcp"})
    ports = _build(tmp_path, store, run_dir, clock, ids, config, _inspector(safe_control), {"tower": tower})
    assert ports.host_port.model_files("tower")[0].name == "tower.EDB"
    children = _children(ports, config)
    with pytest.raises(ContractError):
        children["csi"].host_port.model_files("tower")

    odd = tmp_path / "odd.BIN"
    odd.write_bytes(b"synthetic odd model")
    override = _pair_config(tmp_path, etabs_control, safe_control, model_servers={"odd": "etabs_mcp"})
    ports = _build(tmp_path, store, run_dir, clock, ids, override, _inspector(safe_control), {"odd": odd})
    assert ports.host_port.model_files("odd")[0].name == "odd.BIN"


def test_adapter_local_tools_of_each_section_are_served_by_that_section(
    tmp_path: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every name in each adapter's own `LOCAL_TOOLS` table is served by its section through the composite.

    The names are read from the tables themselves (no hand-written list): the etabs-mcp and safe-mcp locals
    route to their sections' host keys here; the CSI and sasaah-revit tables are checked against the same
    table-reading helper `_multi_ports` unions into each served set.
    """
    from eng_harness.adapters.csi._tools import LOCAL_TOOLS as CSI_LOCAL
    from eng_harness.adapters.etabs_mcp._tools import LOCAL_TOOLS as ETABS_LOCAL
    from eng_harness.adapters.revit._tools import LOCAL_TOOLS as REVIT_LOCAL
    from eng_harness.adapters.safe_mcp._tools import LOCAL_TOOLS as SAFE_LOCAL

    assert adapters._adapter_local_tool_names("etabs-mcp") == frozenset(t.name for t in ETABS_LOCAL)
    assert adapters._adapter_local_tool_names("safe-mcp") == frozenset(t.name for t in SAFE_LOCAL)
    assert adapters._adapter_local_tool_names("sasaah-csi-mcp") == frozenset(t.name for t in CSI_LOCAL)
    assert adapters._adapter_local_tool_names("sasaah-revit-mcp") == frozenset(t.name for t in REVIT_LOCAL)
    assert adapters._adapter_local_tool_names("generic-mcp") == frozenset()

    ports, _children_map, _etabs_control, _safe_control, _etabs_sent, _safe_sent = _pair_rig(
        tmp_path, store, run_dir, clock, ids, monkeypatch
    )

    async def body() -> None:
        async with ports:
            for tool in ETABS_LOCAL:
                assert (await ports.tool_port.describe(tool.name)).host_key == "etabs"
            for tool in SAFE_LOCAL:
                assert (await ports.tool_port.describe(tool.name)).host_key == "safe"

    anyio.run(body)
