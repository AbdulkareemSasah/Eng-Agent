"""`column_revit_update` over two real server sections (lane 18; spec 0013 section 4.6 R1 to R9, Q23).

The shipped workflow runs under the real engine over a real `build_ports` composite: an etabs-mcp section
(attach) and a sasaah-revit-mcp section, both loaded from a real `harness.toml` through the CLI's loader
(`load_config` then `servers_config`, as `build_run_ports` does) and backed by the synthetic fakes
(`tests/fakes/etabs_mcp`, `tests/fakes/sasaah_revit`). The scenario, basis values and assertions mirror
`test_revit_update.py::test_update_by_reference` and the stand of `_revit_stand.py`, which stays untouched;
here the ETABS read reaches the etabs fake and every Revit write reaches the Revit fake instead of the
stand's in-memory host. Every value is synthetic.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from eng_contract.envelope import SuccessEnvelope
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.store import ResultStore

from eng_harness._kinds import HARNESS_KINDS
from eng_harness.adapters import build_ports
from eng_harness.adapters.revit import revit_allowlist
from eng_harness.cli._config import load_config
from eng_harness.engine import RunStatus
from eng_harness.journal import JournalReader
from eng_harness.journal import _events as ev
from eng_harness.servers import servers_config
from eng_harness.servers._platform import platform_inspector, platform_launcher
from workflow._interpreters import second_interpreter
from workflow.adapters._revit_edit_helpers import FAMILY, PIPE, length_param
from workflow.adapters.test_etabs_state import _joint, _seed_kinds
from workflow.adapters.test_multi_section_ports import FAKE_HOST_PID
from workflow.adapters.test_multi_section_ports import _inspector as _combined_inspector
from workflow.column_design._revit_stand import ETABS_NAME, REVIT_NAME, Stand, build_stand

FAKES = Path(__file__).resolve().parents[2] / "fakes"
FAKE_ETABS = FAKES / "etabs_mcp" / "server.py"
FAKE_REVIT = FAKES / "sasaah_revit" / "server.py"
ETABS_COMMIT = "cfa7b2b0b660bb182163efa8787a02d141de4961"  # the pinned etabs-mcp commit (plan 0016 T1)


class _SimulatedCrash(BaseException):
    """A process crash injected through the progress sink; `BaseException` so the engine does not swallow it."""


class _CrashSink:
    """Progress sink that crashes the run right after the named step's `step_completed` is committed."""

    def __init__(self, step_name: str) -> None:
        self.step_name = step_name
        self.names: dict[str | None, str] = {}
        self.fired = False

    def emit(self, event: Any) -> None:
        payload = event.payload
        if isinstance(payload, ev.StepStarted):
            self.names[event.path] = payload.name
        elif isinstance(payload, ev.StepCompleted) and self.names.get(event.path) == self.step_name:
            self.fired = True
            raise _SimulatedCrash(self.step_name)


def _is_crash(error: BaseException) -> bool:
    """Whether `error` is the simulated crash, possibly wrapped by a server task group on exit."""
    if isinstance(error, _SimulatedCrash):
        return True
    return isinstance(error, BaseExceptionGroup) and any(_is_crash(item) for item in error.exceptions)


def _q(value: str) -> str:
    """One TOML basic string."""
    return json.dumps(value)


def _arr(values: list[str]) -> str:
    return "[" + ", ".join(_q(v) for v in values) + "]"


def _etabs_seed() -> dict[str, Any]:
    """The etabs fake seed of the stand scenario: F1/F2/F3 columns at the Revit elements' positions."""
    seed = _seed_kinds()
    seed["model_open"] = False
    seed["joints"] = [
        _joint("J1", 0.0, 0.0, 0.0, restrained=True),
        _joint("J2", 6000.0, 0.0, 0.0, restrained=True),
        _joint("J3", 0.0, 0.0, 3000.0),
        _joint("J4", 6000.0, 0.0, 3000.0),
        _joint("J5", 0.0, 5000.0, 0.0),
        _joint("J6", 0.0, 5000.0, 3000.0),
    ]
    seed["frames"] = [
        {
            "name": "F1",
            "point1": "J1",
            "point2": "J3",
            "section": "C500x500",
            "label": "C1",
            "story": "S1",
            "design_orientation": "Column",
        },
        {
            "name": "F2",
            "point1": "J2",
            "point2": "J4",
            "section": "C450x450",
            "label": "C2",
            "story": "S1",
            "design_orientation": "Column",
        },
        {
            "name": "F3",
            "point1": "J5",
            "point2": "J6",
            "section": "C305x305",
            "label": "C3",
            "story": "S1",
            "design_orientation": "Column",
        },
    ]
    seed["frame_sections"] = [
        {"name": "C500x500", "type": "Rectangular", "material": "C30", "dims_mm": {"d": 500.0, "b": 500.0}},
        {"name": "C450x450", "type": "Rectangular", "material": "C30", "dims_mm": {"d": 450.0, "b": 450.0}},
        {"name": "C305x305", "type": "Rectangular", "material": "C30", "dims_mm": {"d": 304.8, "b": 304.8}},
    ]
    return seed


def _rotation_param() -> dict[str, Any]:
    return {
        "name": "Cross-Section Rotation",
        "rawValue": 0.0,
        "displayValue": "0.00",
        "specId": "",
        "builtInParameter": "STRUCTURAL_BEND_DIR_ANGLE",
        "storageType": "Double",
        "isReadOnly": False,
    }


def _revit_seed(bound: Path) -> dict[str, Any]:
    """The Revit fake seed of the stand scenario: col-3001/3002 on C300x300, col-3003 on C305x305."""

    def element(element_id: int, unique_id: str, type_id: int, type_name: str, x: float, y: float) -> dict[str, Any]:
        return {
            "element_id": element_id,
            "unique_id": unique_id,
            "category": "OST_StructuralColumns",
            "family": FAMILY,
            "type_id": type_id,
            "type_name": type_name,
            "level_id": 100,
            "level_name": "Level 1",
            "location_kind": "curve",
            "i": {"x_mm": x, "y_mm": y, "z_mm": 0.0},
            "j": {"x_mm": x, "y_mm": y, "z_mm": 3000.0},
            "parameters": [length_param("b", 1.0), length_param("h", 1.0), _rotation_param()],
        }

    def type_row(type_id: int, name: str, ft: float, instances: list[int]) -> dict[str, Any]:
        return {
            "type_id": type_id,
            "family": FAMILY,
            "name": name,
            "family_id": 1001,
            "category": "OST_StructuralColumns",
            "parameters": [length_param("b", ft), length_param("h", ft)],
            "instance_ids": instances,
        }

    return {
        "pipe_name": PIPE,
        "targets": [{"pipe_name": PIPE, "revit_version": "2026"}],
        "catalog_version": "test-catalog",
        "ping_status": "ok",
        "document": {
            "path": str(bound),
            "title": "state",
            "is_workshared": False,
            "revit_version": "2026",
        },
        "active_path": str(bound),
        "levels": [{"element_id": 100, "name": "Level 1", "elevation_mm": 0.0}],
        "grids": [],
        "elements": [
            element(3001, "col-3001", 2001, "C300x300", 0.0, 0.0),
            element(3002, "col-3002", 2001, "C300x300", 6000.0, 0.0),
            element(3003, "col-3003", 2003, "C305x305", 0.0, 5000.0),
        ],
        "types": [
            type_row(2001, "C300x300", 1.0, [3001, 3002]),
            type_row(2002, "C450x450", 450.0 / 304.8, []),
            type_row(2003, "C305x305", 1.0, [3003]),
        ],
        "worksets": [],
        "warnings": [],
        "destructive_toolset": True,
        "code_toolset": False,
        "next_type_id": 2100,
    }


def _harness_toml(tmp_path: Path, etabs_control: Path, revit_control: Path, addin: Path) -> Path:
    """A real `harness.toml` with the etabs-mcp (attach) and sasaah-revit-mcp sections of this run.

    The two sections run the same interpreter under two different commands (`sys.executable` for Revit,
    its differently named sibling from `second_interpreter` for ETABS): the configuration allows one
    build pin per executable, and the two adapters pin different builds, so one shared command path
    would be refused.
    """
    second = second_interpreter()
    exe_sha = hashlib.sha256(Path(sys.executable).read_bytes()).hexdigest()
    addin_sha = hashlib.sha256(addin.read_bytes()).hexdigest()
    revit_commit = revit_allowlist(role="write").sasaah_commit
    roles = {
        "section_b": ("b",),
        "section_h": ("h",),
        "rotation": ("Cross-Section Rotation",),
        "material": ("Material",),
    }
    params = "\n".join(
        f'[servers.revit.parameters."{FAMILY}".{role}]\nname = {_q(names[0])}\nstatus = "candidate"\n'
        for role, names in roles.items()
    )
    etabs_args = _arr(
        [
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
        ]
    )
    text = f"""
[servers.etabs_mcp]
adapter = "etabs-mcp"
command = {_q(str(second))}
args = {etabs_args}
env = {{ETABS_MCP_FAKE_CONTROL = {_q(str(etabs_control))}}}
audit_log = false
client_grace_s = 5
host_key = "etabs"
[servers.etabs_mcp.build]
server_commit = "{ETABS_COMMIT}"
uv_lock_sha256 = "{"1" * 64}"
version = "0.1.0"
[servers.etabs_mcp.roles.main]
classes = ["session", "call", "long"]
call_timeout_s = 30

[servers.revit]
adapter = "sasaah-revit-mcp"
command = {_q(sys.executable)}
args = {_arr([str(FAKE_REVIT)])}
env = {{SASAAH_REVIT_FAKE_CONTROL = {_q(str(revit_control))}}}
pipe_name = {_q(PIPE)}
client_grace_s = 5
host_key = "revit"
[servers.revit.build]
sasaah_commit = "{revit_commit}"
exe_sha256 = "{exe_sha}"
addin_paths = {_arr([str(addin)])}
addin_sha256 = {_arr([addin_sha])}
[servers.revit.roles.read]
classes = ["session", "call"]
call_timeout_s = 30
[servers.revit.roles.write]
classes = ["attended"]
call_timeout_s = 90
{params}
[host_programs.etabs]
executables = ["ETABS.exe"]
"""
    path = tmp_path / "harness.toml"
    path.write_text(text, encoding="utf-8")
    return path


def _load_servers(path: Path) -> Any:
    """The servers config through the loader the CLI uses (`load_config`, then `servers_config`)."""
    config = load_config(path)
    return servers_config(
        {
            "servers": config.servers,
            "cli_tools": config.cli_tools,
            "host_programs": config.host_programs,
            "model_servers": config.model_servers,
        }
    )


class _Rig:
    """The two-section rig: stand seeding (workspace, store, basis, file records) plus the real ports."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.stand: Stand = build_stand(tmp_path / "case")
        self.etabs_file = tmp_path / ETABS_NAME
        self.etabs_file.write_bytes(b"synthetic etabs model")
        self.revit_file = tmp_path / REVIT_NAME
        self.revit_file.write_bytes(b"synthetic revit model")
        self.etabs_control = tmp_path / "etabs-control.json"
        self.etabs_control.write_text(
            json.dumps({"faults": [], "seed": _etabs_seed(), "persist_model": True}), encoding="utf-8"
        )
        self.revit_control = tmp_path / "revit-control.json"
        self.revit_control.write_text(
            json.dumps({"faults": [], "seed": _revit_seed(self.revit_file)}), encoding="utf-8"
        )
        addin = tmp_path / "addin.dll"
        addin.write_bytes(b"revit-addin-bytes")
        self.config = _load_servers(_harness_toml(tmp_path, self.etabs_control, self.revit_control, addin))
        self.run_dir = self.stand.workspace.root / "runs" / self.stand.run_id
        # The sealing read runs over its own ports on a scratch run folder: opening the ETABS model
        # there persists adapter state under that folder, and the engine refuses a run id whose folder
        # already exists.
        self.seal_ports = build_ports(
            self.config,
            self.stand.workspace,
            self.stand.store,
            tmp_path / "seal-run",
            self.stand.clock,
            self.stand.ids,
            inspector=_combined_inspector(self.tmp_path / "safe-control.json"),
            launcher=platform_launcher(platform_inspector()),
            lock_dir=tmp_path / "seal-locks",
            files={ETABS_NAME: self.etabs_file, REVIT_NAME: self.revit_file},
        )
        self.seal_children = dict(zip(self.config.servers, self.seal_ports._children, strict=True))
        self.ports = build_ports(
            self.config,
            self.stand.workspace,
            self.stand.store,
            self.run_dir,
            self.stand.clock,
            self.stand.ids,
            inspector=_combined_inspector(self.tmp_path / "safe-control.json"),
            launcher=platform_launcher(platform_inspector()),
            lock_dir=tmp_path / "locks",
            files={ETABS_NAME: self.etabs_file, REVIT_NAME: self.revit_file},
        )
        self.children = dict(zip(self.config.servers, self.ports._children, strict=True))
        self.sent: dict[str, list[tuple[str, dict[str, Any]]]] = {name: [] for name in self.config.servers}
        self.leases: list[str] = []
        self.closes: list[tuple[str, tuple[str, ...]]] = []

    def record(self) -> None:
        """Record the first generation's call boundaries, leases and closes."""
        self.record_on(
            self.ports, self.children, self.sent, self.leases, self.closes, opener=self.children["etabs_mcp"].host_port
        )

    @staticmethod
    def record_on(
        ports: Any,
        children: dict[str, Any],
        sent: dict[str, list[tuple[str, dict[str, Any]]]],
        leases: list[str],
        closes: list[tuple[str, tuple[str, ...]]],
        opener: Any = None,
    ) -> None:
        """Record each child manager's call boundary, and the composite's leases and closes, into `sent`.

        With `opener` (the ETABS child host port), the first `etabs` lease opens the ETABS original before
        the lease is taken: the engine binds a model before its first step, so the caller must hold it open,
        and opening it before `engine.start` would create the run folder that `start` refuses to reuse for
        a supplied run id. Leasing happens after that check, inside the run.
        """
        for name, child in children.items():
            send = child.servers.call

            async def record(
                server: str, role: str, tool: str, arguments: Any, effect: Any, _send: Any = send, _name: str = name
            ) -> Any:
                sent[_name].append((tool, dict(arguments)))
                return await _send(server, role, tool, arguments, effect)

            child.servers.call = record
        host = ports.host_port
        acquire, close_started = host.acquire, host.close_started
        opened = {"done": False}

        async def acquire_rec(host_key: str, _acquire: Any = acquire) -> Any:
            if opener is not None and host_key == "etabs" and not opened["done"]:
                opened["done"] = True
                await opener.open_original(ETABS_NAME)
            leases.append(host_key)
            return await _acquire(host_key)

        async def close_rec(host_key: str, instances: Any, _close: Any = close_started) -> None:
            closes.append((host_key, tuple(item.instance_id for item in instances)))
            await _close(host_key, instances)

        host.acquire = acquire_rec
        host.close_started = close_rec

    def make_engine(
        self,
        tool: Any,
        host: Any,
        *,
        store: Any = None,
        clock: Any = None,
        ids: Any = None,
        progress: Any = None,
    ) -> Any:
        """An engine over the stand's scripted engineer, wired to the given real tool and host ports."""
        from eng_harness._calc._approvals import ApprovalsFile
        from eng_harness._calc._port import CalcSettings, HarnessCalcPort
        from eng_harness.basis import StoreBasisPort
        from eng_harness.block import Registry
        from eng_harness.calcs import REGISTRY
        from eng_harness.decisions import Cascade, LabelStore
        from eng_harness.decisions._points import discover
        from eng_harness.decisions._policy import DecisionSettings
        from eng_harness.engine import Engine, EnginePorts, EngineSettings, rule_guard
        from eng_harness.ports import RunClass
        from eng_harness.workflows.column_design import column_revit_update

        stand = self.stand
        store = stand.store if store is None else store
        clock = stand.clock if clock is None else clock
        ids = stand.ids if ids is None else ids
        calc = HarnessCalcPort(
            REGISTRY,
            ApprovalsFile.model_validate({"schema": 1, "approvals": [], "withdrawn": []}),
            store,
            CalcSettings(max_items=10_000),
            RunClass.TRIAL,
            clock,
            ids,
        )
        labels = LabelStore(stand.workspace.root.parent, DecisionSettings(), clock, ids)
        stand.labels.append(labels)
        cascade = Cascade(
            discover(),
            DecisionSettings(),
            labels,
            clock=clock,
            monotonic=lambda: 0.0,
            rule_guard=rule_guard,
            max_concurrent_decisions=EngineSettings().max_concurrent_decisions,
        )
        ports = EnginePorts(
            tool=tool,
            host=host,
            calc=calc,
            basis=StoreBasisPort(store),
            approvals=stand.approvals,
            inputs=stand.inputs,
            decision=cascade,
            progress=progress,
        )
        return Engine(stand.workspace, Registry((column_revit_update,)), ports, store, EngineSettings(), clock, ids)

    def fresh_generation(self) -> tuple[ResultStore, FixedClock, SeededIdSource]:
        """Fresh clock, ids and store over the same workspace, for a brand-new port generation."""
        clock = FixedClock(1_700_000_000_000, 1)
        ids = SeededIdSource(b"b292-resume-" + self.tmp_path.name.encode(), clock)
        return ResultStore(self.stand.workspace, HARNESS_KINDS, ids, clock), clock, ids

    def fresh_ports(self, store: ResultStore, clock: FixedClock, ids: SeededIdSource) -> tuple[Any, dict[str, Any]]:
        """Brand-new `build_ports` over the same `harness.toml` sections and the same run folder."""
        ports = build_ports(
            self.config,
            self.stand.workspace,
            store,
            self.run_dir,
            clock,
            ids,
            inspector=_combined_inspector(self.tmp_path / "safe-control.json"),
            launcher=platform_launcher(platform_inspector()),
            lock_dir=self.tmp_path / "locks",
            files={ETABS_NAME: self.etabs_file, REVIT_NAME: self.revit_file},
        )
        children = dict(zip(self.config.servers, ports._children, strict=True))
        return ports, children

    async def drive(self, engine: Any, outcome: Any) -> Any:
        """Answer every pause of `outcome` until the run ends, as the stand's play loop does."""
        stand = self.stand
        for _ in range(60):
            if outcome.status is not RunStatus.PAUSED:
                return outcome
            [pending] = outcome.pending
            shown = stand.shown(pending)
            from eng_harness.ports import ApprovalRequest

            if isinstance(shown, ApprovalRequest):
                stand.approvals.script(shown.request_id, stand.answer_approval(shown))
            else:
                assert stand.decisions, shown
                stand.inputs.script(shown.request_id, stand.choose(shown, stand.decisions.pop(0)))
            outcome = await engine.resume(outcome.run_id)
        raise AssertionError(f"pause budget exceeded: {outcome}")

    async def crash_generation(self, step_name: str) -> None:
        """Run the first generation until the crash sink fires after `step_name` completes, then stop its servers.

        Pauses on the way (the engine's pre-write approvals) are answered as the happy path answers them; the
        crash then unwinds whichever `start` or `resume` call commits the target step.
        """
        await self.seal_design_record()
        sink = _CrashSink(step_name)
        try:
            async with self.ports:
                engine = self.make_engine(self.ports.tool_port, self.ports.host_port, progress=sink)
                await self.drive(engine, await engine.start(self.stand.request()))
        except BaseException as error:
            if not _is_crash(error):
                raise
        assert sink.fired, step_name

    async def resume_generation(self) -> Any:
        """Resume on brand-new ports over the persisted journal and adapter state; record its calls separately."""
        store, clock, ids = self.fresh_generation()
        ports, children = self.fresh_ports(store, clock, ids)
        self.resume_sent: dict[str, list[tuple[str, dict[str, Any]]]] = {name: [] for name in self.config.servers}
        self.resume_leases: list[str] = []
        self.resume_closes: list[tuple[str, tuple[str, ...]]] = []
        self.record_on(ports, children, self.resume_sent, self.resume_leases, self.resume_closes)
        async with ports:
            # The caller re-opens the ETABS original on the fresh port, as on the first generation: the
            # journal owns the crashed session's instance, and the resume rebinds the model to the new
            # instance the fresh fake server attaches to (the persisted snapshot keeps it openable).
            await children["etabs_mcp"].host_port.open_original(ETABS_NAME)
            engine = self.make_engine(ports.tool_port, ports.host_port, store=store, clock=clock, ids=ids)
            outcome = await engine.resume(self.stand.run_id)
            return await self.drive(engine, outcome)

    def calc(self) -> Any:
        """The harness calc port over the stand's store, as `Stand.engine` builds it."""
        from eng_harness._calc._approvals import ApprovalsFile
        from eng_harness._calc._port import CalcSettings, HarnessCalcPort
        from eng_harness.calcs import REGISTRY
        from eng_harness.ports import RunClass

        return HarnessCalcPort(
            REGISTRY,
            ApprovalsFile.model_validate({"schema": 1, "approvals": [], "withdrawn": []}),
            self.stand.store,
            CalcSettings(max_items=10_000),
            RunClass.TRIAL,
            self.stand.clock,
            self.stand.ids,
        )

    async def seal_design_record(self) -> None:
        """Read the ETABS model through the real composite and seal the design record from that read."""
        async with self.seal_ports:
            child = self.seal_children["etabs_mcp"]
            await child.host_port.open_original(ETABS_NAME)
            answer = await self.seal_ports.tool_port.call(
                "etabs_read_model_state", {"model": ETABS_NAME}, op_id=self.stand.ids.new_ulid(), model=ETABS_NAME
            )
        assert getattr(answer, "ok", False), answer
        assert isinstance(answer, SuccessEnvelope)
        summary = cast(Mapping[str, Any], answer.summary)
        calc = self.calc()
        sealed = calc.run("harness.model_fingerprint", {name: {"$ref": str(ref)} for name, ref in summary.items()})
        assert sealed.ok, sealed
        fingerprint = str(self.stand.store.payload(sealed.result_id)["fingerprint"])
        record = calc.run(
            "harness.column_design_record",
            {
                "revision": "synthetic-revision-1",
                "fingerprint": fingerprint,
                "file_sha256": "c" * 64,
                "changed": [{"frame_id": "F1", "from_section": "C300x300", "to_section": "C500x500"}],
                "selection": str(summary["frames"]),
                "review": self.stand.basis_ref,
            },
        )
        assert record.ok, record
        self.stand.design_record_ref = record.result_id

    def events(self, run_id: str | None = None) -> list[Any]:
        reader = JournalReader(self.stand.workspace.root / "runs" / (run_id or self.stand.run_id))
        try:
            return reader.events()
        finally:
            reader.close()


def test_update_by_reference_two_sections(tmp_path: Path) -> None:
    """R1 to R9 over two sections: the ETABS read and every Revit write reach only their own fake."""
    rig = _Rig(tmp_path)
    rig.record()
    stand = rig.stand

    async def body() -> Any:
        await rig.seal_design_record()
        async with rig.ports:
            # `stand.request()` carries the run id `build_ports` was given, so the Revit read-back
            # tolerance reads the basis from the journal header in that folder with no patching; the
            # recorded first `etabs` lease opens the ETABS original (see `_Rig.record_on`).
            engine = rig.make_engine(rig.ports.tool_port, rig.ports.host_port)
            return await rig.drive(engine, await engine.start(stand.request()))

    try:
        outcome = asyncio.run(body())
    finally:
        for store in stand.labels:
            store.close()
        stand.labels.clear()

    assert outcome.status is RunStatus.COMPLETED, outcome
    assert outcome.output is not None
    assert outcome.output.written == 2
    assert outcome.output.revit_unsaved is True
    assert outcome.output.signed is True
    assert outcome.output.readback is not None
    assert stand.store.payload(outcome.output.readback.ref)["status"] == "PASS"

    etabs_tools = [tool for tool, _args in rig.sent["etabs_mcp"]]
    revit_tools = [tool for tool, _args in rig.sent["revit"]]
    # The ETABS read went to the etabs fake (its composed sub-reads), never to the Revit server.
    assert any(tool.startswith("etabs_list_") for tool in etabs_tools)
    assert not any(tool.startswith("revit_") for tool in etabs_tools)
    assert not any(tool.startswith("etabs_") for tool in revit_tools)
    # Every workflow Revit write reached the Revit fake, in R7 order.
    writes = [
        tool
        for tool in revit_tools
        if tool in ("revit_duplicate_family_type", "revit_change_element_type", "revit_set_type_parameter_values")
    ]
    assert writes == [
        "revit_duplicate_family_type",
        "revit_change_element_type",
        "revit_change_element_type",
        "revit_set_type_parameter_values",
        "revit_set_type_parameter_values",
    ]

    # The journal names each tool step's host key, on its own section.
    steps = [
        e.payload
        for e in rig.events(outcome.run_id)
        if isinstance(e.payload, ev.StepStarted) and e.payload.kind == "tool"
    ]
    by_name: dict[str, set[str]] = {}
    for step in steps:
        by_name.setdefault(step.name, set()).add(step.host_key or "")
    assert by_name["etabs_read_model_state"] == {"etabs"}
    assert {name: keys for name, keys in by_name.items() if name.startswith("revit_")} == {
        name: {"revit"} for name in by_name if name.startswith("revit_")
    }
    assert set(by_name) >= {
        "etabs_read_model_state",
        "revit_open_model",
        "revit_read_model_state",
        "revit_duplicate_family_type",
        "revit_change_element_type",
        "revit_set_type_parameter_values",
    }

    # Leases were taken per host key, and close reached each section with only its own started instances.
    assert set(rig.leases) >= {"etabs", "revit"}
    assert {key for key, _ids in rig.closes} <= {"etabs", "revit"}
    assert all(ids == () for _key, ids in rig.closes)  # attach starts none; Revit starts none

    # The Revit fake's persisted model shows the writes: col-3001 on the new C500x500 type at 500 mm.
    _assert_final_revit_model(rig)


_R7_WRITES = [
    "revit_duplicate_family_type",
    "revit_change_element_type",
    "revit_change_element_type",
    "revit_set_type_parameter_values",
    "revit_set_type_parameter_values",
]
_WRITE_TOOLS = frozenset(_R7_WRITES)


def _assert_final_revit_model(rig: _Rig) -> None:
    """The Revit fake's persisted model: col-3001 on C500x500, col-3002 on the existing C450x450."""
    control = json.loads(rig.revit_control.read_text(encoding="utf-8"))
    model = control.get("model") or control.get("seed") or {}
    types = {row["name"]: row for row in model.get("types", [])}
    assert "C500x500" in types
    elements = {row["unique_id"]: row for row in model.get("elements", [])}
    assert types[elements["col-3001"]["type_name"]]["name"] == "C500x500"
    assert types[elements["col-3002"]["type_name"]]["name"] == "C450x450"


def _assert_completed(rig: _Rig, outcome: Any) -> None:
    """The resumed run's output: two written elements, unsaved Revit document, signed, read-back PASS."""
    assert outcome.status is RunStatus.COMPLETED, outcome
    assert outcome.output is not None
    assert outcome.output.written == 2
    assert outcome.output.revit_unsaved is True
    assert outcome.output.signed is True
    assert outcome.output.readback is not None
    assert rig.stand.store.payload(outcome.output.readback.ref)["status"] == "PASS"


def _both_generations(rig: _Rig) -> tuple[list[str], list[str]]:
    """The tool names each fake received across the crashed and resumed generations, per section."""
    etabs_tools = [tool for tool, _args in rig.sent["etabs_mcp"] + rig.resume_sent["etabs_mcp"]]
    revit_tools = [tool for tool, _args in rig.sent["revit"] + rig.resume_sent["revit"]]
    return etabs_tools, revit_tools


def _assert_routing_and_leases(rig: _Rig, etabs_tools: list[str], revit_tools: list[str]) -> None:
    """ETABS reads only on `etabs_mcp`, Revit writes only on `revit` in R7 order, leases and closes per section."""
    assert any(tool.startswith("etabs_list_") for tool in etabs_tools)
    assert not any(tool.startswith("revit_") for tool in etabs_tools)
    assert not any(tool.startswith("etabs_") for tool in revit_tools)
    writes = [tool for tool in revit_tools if tool in _WRITE_TOOLS]
    assert writes == _R7_WRITES
    assert set(rig.leases + rig.resume_leases) >= {"etabs", "revit"}
    closes = rig.closes + rig.resume_closes
    assert {key for key, _ids in closes} <= {"etabs", "revit"}
    assert all(ids == () for _key, ids in closes)  # attach starts none; Revit starts none


def _run_crash_resume(rig: _Rig, step_name: str) -> Any:
    """Crash the first generation after `step_name`, then resume to completion on brand-new ports."""

    async def body() -> Any:
        await rig.crash_generation(step_name)
        return await rig.resume_generation()

    try:
        return asyncio.run(body())
    finally:
        for store in rig.stand.labels:
            store.close()
        rig.stand.labels.clear()


def test_update_crash_and_resume_in_etabs_part(tmp_path: Path) -> None:
    """Crash after the ETABS read completes; a fresh generation resumes and writes both columns."""
    rig = _Rig(tmp_path)
    rig.record()
    outcome = _run_crash_resume(rig, "etabs_read_model_state")
    _assert_completed(rig, outcome)
    etabs_tools, revit_tools = _both_generations(rig)
    _assert_routing_and_leases(rig, etabs_tools, revit_tools)
    _assert_final_revit_model(rig)


def test_update_crash_and_resume_after_revit_open_model(tmp_path: Path) -> None:
    """Crash after `revit_open_model`; the resumed generation replays it from the journal, never re-opens."""
    rig = _Rig(tmp_path)
    rig.record()

    async def body() -> Any:
        await rig.crash_generation("revit_open_model")
        # The open persisted its bindings and ledger before the crash, on the run folder itself.
        assert (rig.run_dir / "adapter" / "revit-bindings.json").is_file()
        assert (rig.run_dir / "adapter" / "ops.jsonl").is_file()
        return await rig.resume_generation()

    try:
        outcome = asyncio.run(body())
    finally:
        for store in rig.stand.labels:
            store.close()
        rig.stand.labels.clear()
    _assert_completed(rig, outcome)
    etabs_tools, revit_tools = _both_generations(rig)
    assert revit_tools.count("revit_open_model") == 1
    _assert_routing_and_leases(rig, etabs_tools, revit_tools)
    _assert_final_revit_model(rig)


def test_update_crash_and_resume_in_revit_writes(tmp_path: Path) -> None:
    """Crash after the type duplication; no R7 write is applied twice across the two generations."""
    rig = _Rig(tmp_path)
    rig.record()
    outcome = _run_crash_resume(rig, "revit_duplicate_family_type")
    _assert_completed(rig, outcome)
    etabs_tools, revit_tools = _both_generations(rig)
    assert revit_tools.count("revit_duplicate_family_type") == 1
    _assert_routing_and_leases(rig, etabs_tools, revit_tools)
    # Each R7 write was journaled once, under its own op id, and the shared ledger kept all of them unique.
    write_steps = [
        e.payload
        for e in rig.events(outcome.run_id)
        if isinstance(e.payload, ev.StepStarted) and e.payload.kind == "tool" and e.payload.name in _WRITE_TOOLS
    ]
    assert [step.name for step in write_steps] == _R7_WRITES
    op_ids = [step.op_id for step in write_steps]
    assert None not in op_ids
    assert len(set(op_ids)) == len(op_ids)
    ledger = rig.run_dir / "adapter" / "ops.jsonl"
    ledger_op_ids = [json.loads(line)["op_id"] for line in ledger.read_text(encoding="utf-8").splitlines() if line]
    assert len(set(ledger_op_ids)) == len(ledger_op_ids)
    _assert_final_revit_model(rig)
