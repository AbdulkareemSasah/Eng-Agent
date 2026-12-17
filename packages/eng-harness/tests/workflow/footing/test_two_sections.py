"""`isolated_footing_design` with its SAFE stage over two real server sections (lane 18; spec 0010 section 4.7, 4.9).

The shipped workflow runs under the real engine over a real `build_ports` composite: an etabs-mcp section
(attach) and a safe-mcp section (launch), loaded from a real `harness.toml` through the CLI's loader and
backed by the synthetic fakes (`tests/fakes/etabs_mcp`, `tests/fakes/safe_mcp`). The scenario mirrors
`test_safe_stage.py` (the prepared synthetic SAFE model of `tests/data/footing/safe-model.json`): one
footing at J1, pattern reactions DEAD/LIVE, combinations S1/U1 defined by the stage, equilibrium PASS at
tolerance 0.01. Every value is synthetic.

Blocker 6 adds real crash-and-resume runs on both sides: a progress sink that dies (a `BaseException`, so
the engine's sink-detach cannot swallow it) immediately after a target step's `step_completed` commit kills
the first generation cleanly at the `async with ports` boundary; a brand-new `build_ports`, engine, clock,
id source and result store over the same workspace, run folder and `harness.toml` then resume it.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import sys
from pathlib import Path
from typing import Any, cast

import pytest
from eng_contract.envelope import SuccessEnvelope
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.store import ResultStore

from eng_harness._kinds import HARNESS_KINDS
from eng_harness.adapters import AdapterPorts, build_ports
from eng_harness.cli._config import load_config
from eng_harness.engine import Engine, PermissionMode, RunOutcome, RunStatus
from eng_harness.journal import Event, JournalReader
from eng_harness.journal import _events as ev
from eng_harness.ports import ApprovalRequest, HostLease, InputAnswer, InputRequest, RunClass
from eng_harness.servers import servers_config
from eng_harness.servers._platform import platform_inspector, platform_launcher
from eng_harness.servers._procinfo import ProcessIdentity
from workflow._interpreters import second_interpreter
from workflow.adapters.test_etabs_session_ops import FAKE_HOST_PID
from workflow.adapters.test_etabs_state import _joint, _seed_kinds
from workflow.footing.conftest import Stand, etabs_stand
from workflow.footing.test_workflow import accept_all, flow, output_of

FAKES = Path(__file__).resolve().parents[2] / "fakes"
FAKE_ETABS = FAKES / "etabs_mcp" / "server.py"
FAKE_SAFE = FAKES / "safe_mcp" / "server.py"
ETABS_COMMIT = "cfa7b2b0b660bb182163efa8787a02d141de4961"  # the pinned etabs-mcp commit (plan 0016 T1)
SAFE_COMMIT = "4e07f758b4088f1cf325133f33654b290b1d5437"  # the pinned safe-mcp commit (spec 0017 section 4.1)
ETABS_NAME = "tower.EDB"
SAFE_NAME = "footing.FDB"
_START_MS = 1_700_000_000_000
_HOUR_MS = 3_600_000


def _q(value: str) -> str:
    """One TOML basic string."""
    return json.dumps(value)


def _arr(values: list[str]) -> str:
    return "[" + ", ".join(_q(v) for v in values) + "]"


def _reaction(load_case: str, fx: float, fy: float, fz: float, mx: float, my: float, mz: float) -> dict[str, Any]:
    """One fake joint-reaction row in boundary units (the `etabs_get_joint_reactions` seed shape)."""
    return {
        "joint": "J1",
        "element": "1",
        "load_case": load_case,
        "step_type": "",
        "step": 0,
        "f1_kN": fx,
        "f2_kN": fy,
        "f3_kN": fz,
        "m1_kNm": mx,
        "m2_kNm": my,
        "m3_kNm": mz,
    }


def _etabs_seed() -> dict[str, Any]:
    """The etabs fake seed: one analysed column C1 at J1 (0, 0), patterns DEAD/LIVE, combos S1/U1."""
    seed = _seed_kinds()
    seed["model_open"] = False
    seed["has_results"] = True
    seed["analysis_current"] = True
    seed["joints"] = [
        _joint("J1", 0.0, 0.0, 0.0, restrained=True),
        _joint("J2", 0.0, 0.0, 3000.0),
    ]
    seed["frames"] = [
        {
            "name": "F1",
            "point1": "J1",
            "point2": "J2",
            "section": "C40x40",
            "label": "C1",
            "story": "S1",
            "design_orientation": "Column",
        }
    ]
    seed["areas"] = []
    seed["frame_sections"] = [
        {"name": "C40x40", "type": "Rectangular", "material": "C30", "dims_mm": {"d": 400.0, "b": 400.0}}
    ]
    seed["load_patterns"] = [
        {"name": "DEAD", "type": "Dead", "self_weight": 0.0},
        {"name": "LIVE", "type": "Live", "self_weight": 0.0},
    ]
    seed["load_cases"] = [
        {"name": "DEAD", "type": "LinearStatic"},
        {"name": "LIVE", "type": "LinearStatic"},
    ]
    seed["load_combos"] = [
        {
            "name": "S1",
            "type": "linear_add",
            "items": [{"kind": "case", "name": "DEAD", "factor": 1.0}],
        },
        {
            "name": "U1",
            "type": "linear_add",
            "items": [
                {"kind": "case", "name": "DEAD", "factor": 1.2},
                {"kind": "case", "name": "LIVE", "factor": 1.6},
            ],
        },
    ]
    seed["assigned_loads"] = []
    seed["results"] = {
        "etabs_get_joint_reactions": [
            _reaction("DEAD", 10.0, 0.0, 600.0, 0.0, 50.0, 0.0),
            _reaction("LIVE", 0.0, 0.0, 400.0, 0.0, 0.0, 0.0),
            _reaction("S1", 9.2, 0.0, 576.0, 0.0, 50.0, 0.0),
            _reaction("U1", 12.0, 0.0, 800.0, 0.0, 60.0, 0.0),
        ]
    }
    return seed


def _safe_seed() -> dict[str, Any]:
    """The safe fake seed model of `safe-model.json`: points P1..P4 (default), DEAD/LIVE, no S1/U1 yet.

    Defining a load pattern also creates its linear static load case of the same name (the fake's
    `_define_load_patterns`), so the seed carries cases DEAD and LIVE in that row shape.
    """
    return {
        "model_open": False,
        "model": {
            "patterns": [
                {"name": "DEAD", "pattern_type": "Dead", "self_weight_ratio": 0.0},
                {"name": "LIVE", "pattern_type": "Live", "self_weight_ratio": 0.0},
            ],
            "cases": [
                {"name": "DEAD", "case_type": "LinearStatic", "sub_type": 1, "design_type": 1, "auto": True},
                {"name": "LIVE", "case_type": "LinearStatic", "sub_type": 1, "design_type": 1, "auto": True},
            ],
            "combos": [],
            "assigned": [],
            "soil_pressures": [
                {
                    "area": "A1",
                    "joint": "P1",
                    "spring": "SOIL",
                    "load_case": "S1",
                    "step_type": "",
                    "step_num": 0.0,
                    "ks_kN_m3": 20000.0,
                    "u3_mm": -12.5,
                    "nonlinearity": "compression_only",
                }
            ],
            "base_reactions": {
                "centroid_x_mm": 0.0,
                "centroid_y_mm": 0.0,
                "centroid_z_mm": 0.0,
                "items": [
                    {
                        "load_case": "DEAD",
                        "step_type": "",
                        "step_num": 0.0,
                        "fx_kN": 0.0,
                        "fy_kN": 0.0,
                        "fz_kN": 605.0,
                        "mx_kNm": 0.0,
                        "my_kNm": 0.0,
                        "mz_kNm": 0.0,
                    },
                    {
                        "load_case": "LIVE",
                        "step_type": "",
                        "step_num": 0.0,
                        "fx_kN": 0.0,
                        "fy_kN": 0.0,
                        "fz_kN": 402.0,
                        "mx_kNm": 0.0,
                        "my_kNm": 0.0,
                        "mz_kNm": 0.0,
                    },
                ],
            },
        },
    }


def _harness_toml(tmp_path: Path, etabs_control: Path, safe_control: Path) -> Path:
    """A real `harness.toml` with the etabs-mcp (attach) and safe-mcp (launch) sections of this run.

    The two sections run under two different commands (the differently named sibling from
    `second_interpreter` for ETABS, `sys.executable` for SAFE): the configuration allows one build pin
    per executable, and the two adapters pin different builds.
    """
    second = second_interpreter()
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
    safe_args = _arr(
        [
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

[servers.safe_mcp]
adapter = "safe-mcp"
command = {_q(sys.executable)}
args = {safe_args}
env = {{SAFE_MCP_FAKE_CONTROL = {_q(str(safe_control))}}}
audit_log = false
client_grace_s = 5
host_key = "safe"
product = "SAFE"
[servers.safe_mcp.build]
server_commit = "{SAFE_COMMIT}"
uv_lock_sha256 = "{"1" * 64}"
version = "0.1.0"
[servers.safe_mcp.roles.main]
classes = ["session", "call", "long"]
call_timeout_s = 30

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


class _Inspector:
    """The etabs attach inspector and the safe launch inspector over one seeded process table.

    Both fakes bind host pid 4242, so entries are kept per (pid, start, image) and matched whole:
    `alive` and `snapshot` distinguish the ETABS and SAFE instances by image, and `identity(4242)`
    answers the ETABS attach entry. Each ingest adds one uniquely-started SAFE identity for the
    pid the fake has noted as launched, as a real launch's new process would appear in a snapshot.
    """

    def __init__(self, safe_control: Path) -> None:
        self._safe_control = safe_control
        self.entries: list[ProcessIdentity] = []
        self.terminated: list[ProcessIdentity] = []
        self._launches_seen = 0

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
                self._launches_seen += 1
                entry = ProcessIdentity(pid, f"launched-{pid}-{self._launches_seen}", "SAFE.exe")
                if entry not in self.entries and entry not in self.terminated:
                    self.entries.append(entry)
                break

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


def _inspector(safe_control: Path) -> _Inspector:
    """The two-section inspector: this process, the attached ETABS pid, and SAFE launches as noted."""
    inspector = _Inspector(safe_control)
    engine = platform_inspector().identity(os.getpid())
    assert engine is not None
    inspector.seed(engine.pid, engine.started_at, engine.exe_name)
    inspector.seed(FAKE_HOST_PID, "t1", "ETABS.exe")
    return inspector


class _SimulatedCrash(BaseException):
    """A process death after a journal commit: a `BaseException`, so the engine's progress-sink
    detach (which catches `Exception`) cannot swallow it; the committed journal and the persisted
    adapter/fake state on disk are what the next generation resumes from."""


class _CrashSink:
    """A `ProgressSink` that raises `_SimulatedCrash` right after the target tool step completes."""

    def __init__(self, target_name: str) -> None:
        self._target = target_name
        self._paths: set[str | None] = set()

    def emit(self, event: Event) -> None:
        """Die on the `step_completed` of the target tool step (its `step_started` path is known)."""
        if (
            isinstance(event.payload, ev.StepStarted)
            and event.payload.kind == "tool"
            and event.payload.name == self._target
        ):
            self._paths.add(event.path)
        elif isinstance(event.payload, ev.StepCompleted) and event.path in self._paths:
            raise _SimulatedCrash(f"crashed after {self._target} completed at {event.path}")


class _Rig:
    """The two-section footing rig: the stand's store and basis plus real composite ports per generation."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.tmp_path = tmp_path
        self.monkeypatch = monkeypatch
        self.stand, self.etabs_file = etabs_stand(
            tmp_path / "case", basis={"safe.cross_check": ("loads_and_analysis", None)}
        )
        assert self.etabs_file.name == ETABS_NAME
        self.safe_file = tmp_path / SAFE_NAME
        self.safe_file.write_bytes(b"synthetic SAFE model")
        self.etabs_control = tmp_path / "etabs-control.json"
        # `persist_model` so a resumed fake server process reloads the model and journal from disk.
        self.etabs_control.write_text(
            json.dumps({"faults": [], "seed": _etabs_seed(), "persist_model": True}), encoding="utf-8"
        )
        self.safe_control = tmp_path / "safe-control.json"
        self.safe_control.write_text(
            json.dumps({"faults": [], "seed": _safe_seed(), "persist_model": True}), encoding="utf-8"
        )
        self.config = _load_servers(_harness_toml(tmp_path, self.etabs_control, self.safe_control))
        self.run_id = self.stand.run_id
        self.run_dir = self.stand.workspace.root / "runs" / self.run_id
        # The ports' adapter-state folder (etabs_state.json, safe_state.json, server logs) is kept
        # apart from the journal folder: `Engine.start` refuses a run id whose folder already
        # exists, and entering the managers over the journal folder would create it first.
        self.adapter_run_dir = tmp_path / "adapter-run"
        self.sent: dict[str, list[tuple[str, dict[str, Any]]]] = {name: [] for name in self.config.servers}
        self.leases: list[str] = []
        self.closes: list[tuple[str, tuple[str, ...]]] = []
        self._stands: list[Stand] = [self.stand]
        self._generation = 0
        self._generations: list[AdapterPorts] = []

    def generation(
        self, *, fresh: bool
    ) -> tuple[Stand, AdapterPorts, dict[str, AdapterPorts], SeededIdSource, ResultStore]:
        """One generation's stand, ports and children; a fresh one swaps in new clock, ids and store."""
        if fresh:
            self._generation += 1
            clock = FixedClock(_START_MS + self._generation * _HOUR_MS, 1)
            ids = SeededIdSource(f"two-sections-gen{self._generation}".encode(), clock)
            store = ResultStore(self.stand.workspace, HARNESS_KINDS, ids, clock)
            stand = dataclasses.replace(self.stand, clock=clock, ids=ids, store=store, labels=[])
            self._stands.append(stand)
        else:
            stand, ids, store = self.stand, self.stand.ids, self.stand.store
        ports = build_ports(
            self.config,
            self.stand.workspace,
            store,
            self.adapter_run_dir,
            stand.clock,
            ids,
            inspector=_inspector(self.safe_control),
            launcher=platform_launcher(platform_inspector()),
            lock_dir=self.tmp_path / "locks",
            files={ETABS_NAME: self.etabs_file, SAFE_NAME: self.safe_file},
        )
        children = dict(zip(self.config.servers, ports._children, strict=True))
        self._generations.append(ports)
        return stand, ports, children, ids, store

    def record(self, ports: AdapterPorts, children: dict[str, AdapterPorts]) -> None:
        """Record each child manager's call boundary, and the composite's leases and closes."""
        for name, child in children.items():
            send = child.servers.call

            async def record(
                server: str, role: str, tool: str, arguments: Any, effect: Any, _send: Any = send, _name: str = name
            ) -> Any:
                self.sent[_name].append((tool, dict(arguments)))
                return await _send(server, role, tool, arguments, effect)

            self.monkeypatch.setattr(child.servers, "call", record)
        host = ports.host_port
        acquire, close_started = host.acquire, host.close_started

        async def acquire_rec(host_key: str, _acquire: Any = acquire) -> Any:
            self.leases.append(host_key)
            return await _acquire(host_key)

        async def close_rec(host_key: str, instances: Any, _close: Any = close_started) -> None:
            self.closes.append((host_key, tuple(item.instance_id for item in instances)))
            await _close(host_key, instances)

        self.monkeypatch.setattr(host, "acquire", acquire_rec)
        self.monkeypatch.setattr(host, "close_started", close_rec)

    async def open_models(self, ports: AdapterPorts, children: dict[str, AdapterPorts], ids: SeededIdSource) -> None:
        """Open both originals on their sections through the public host ports, then analyse ETABS.

        `etabs_open_model` clears the fake's results, so the run starts from a genuinely analysed
        model (`etabs_run_analysis` through the real tool port) as an engineer's open model would be.
        Call before `record()` so only the workflow's own calls are recorded.
        """
        await cast(Any, children["etabs_mcp"].host_port).open_original(ETABS_NAME)
        await cast(Any, children["safe_mcp"].host_port).open_original(SAFE_NAME)
        analysed = await ports.tool_port.call(
            "etabs_run_analysis", {"model": ETABS_NAME}, op_id=ids.new_ulid(), model=ETABS_NAME
        )
        assert isinstance(analysed, SuccessEnvelope), analysed

    def events(self, run_id: str) -> list[Any]:
        reader = JournalReader(self.stand.workspace.root / "runs" / run_id)
        try:
            return reader.events()
        finally:
            reader.close()

    def close_labels(self) -> None:
        """Close every generation's decision label store and forget them."""
        for stand in self._stands:
            for label_store in stand.labels:
                label_store.close()
            stand.labels.clear()


def _engine_for(stand: Stand, ports: AdapterPorts, progress: _CrashSink | None = None) -> Engine:
    """An engine for `stand`'s workflow over the real composite tool and host ports."""
    engine = stand.engine(flow())
    engine._ports = dataclasses.replace(engine._ports, tool=ports.tool_port, host=ports.host_port, progress=progress)
    return engine


def _decision_answer(stand: Stand, shown: InputRequest) -> Any:
    """Answer a decision screen by its offered options: accept a review, enlarge a failing footing."""
    properties = cast(dict[str, Any], shown.fields_schema["properties"])
    enums = [prop.get("enum", []) for prop in properties.values() if isinstance(prop, dict)]
    if any("accept" in enum for enum in enums):
        return stand.choose(shown, "accept")
    if any("enlarge_plan" in enum for enum in enums):
        return stand.choose(shown, "enlarge_plan")
    return accept_all(stand, shown)


async def _drive(engine: Engine, outcome: RunOutcome, stand: Stand, host_states: list[str]) -> RunOutcome:
    """Answer every pause until the run ends; a `engine.host_state` prompt is answered `restore`."""
    for _ in range(60):
        if outcome.status is not RunStatus.PAUSED:
            return outcome
        [pending_id] = outcome.pending
        candidates: list[ApprovalRequest | InputRequest] = [*stand.approvals.presented, *stand.inputs.presented]
        shown = next(request for request in candidates if request.request_id == pending_id)
        if isinstance(shown, ApprovalRequest):
            stand.approvals.script(shown.request_id, stand.approve(shown))
        elif shown.kind == "engine.host_state":
            host_states.append(shown.kind)
            stand.inputs.script(shown.request_id, stand.choose(shown, "restore"))
        elif shown.kind == "engine.decision":
            stand.inputs.script(shown.request_id, _decision_answer(stand, shown))
        else:
            answer = accept_all(stand, shown)
            assert isinstance(answer, InputAnswer)
            stand.inputs.script(shown.request_id, answer)
        outcome = await engine.resume(outcome.run_id)
    raise AssertionError(f"pause budget exceeded: {outcome}")


def _assert_completed(
    rig: _Rig, outcome: RunOutcome, store: ResultStore, etabs_before: bytes, safe_before: bytes
) -> None:
    """The shared completion assertions of the happy path and both crash-and-resume runs."""
    assert outcome.status is RunStatus.COMPLETED, outcome
    output = output_of(outcome)
    assert output.schedule is not None
    assert output.safe_status == "OK"
    assert output.safe is not None
    equilibrium = cast(dict[str, Any], store.payload(output.safe.ref))
    patterns = cast(list[dict[str, Any]], equilibrium["patterns"])
    assert {row["pattern"]: row["status"] for row in patterns} == {"DEAD": "PASS", "LIVE": "PASS"}
    # The workflow output carries only the equilibrium ref; the SAFE stage output in the journal
    # (`FootingSafeOutput`) names both refs, and its equilibrium ref is the workflow's `safe`.
    events = rig.events(outcome.run_id)
    block_paths = {
        e.path
        for e in events
        if isinstance(e.payload, ev.StepStarted)
        and e.payload.kind == "block"
        and e.payload.name == "footing_safe_cross_check"
    }
    stage_refs = [
        e.payload.output_ref for e in events if isinstance(e.payload, ev.StepCompleted) and e.path in block_paths
    ]
    stage_ref = next(ref for ref in reversed(stage_refs) if ref is not None)
    stage = cast(dict[str, Any], cast(dict[str, Any], store.payload(stage_ref))["value"])
    assert cast(dict[str, Any], stage["equilibrium"])["$ref"] == output.safe.ref
    soil = cast(dict[str, Any], store.payload(cast(dict[str, Any], stage["soil_pressures"])["$ref"]))
    assert soil["field_map_status"] == "reference"
    soil_row = cast(list[dict[str, Any]], soil["rows"])[0]
    assert soil_row["area"] == "A1"
    assert soil_row["joint"] == "P1"
    assert soil_row["pressure_kPa"] == pytest.approx(250.0)
    assert "status" not in soil
    assert "verdict" not in soil
    assert "status" not in soil_row
    assert "verdict" not in soil_row

    etabs_tools = [tool for tool, _args in rig.sent["etabs_mcp"]]
    safe_tools = [tool for tool, _args in rig.sent["safe_mcp"]]
    # Every ETABS-side call reached only the etabs fake; every SAFE-side call only the SAFE fake.
    assert any(tool.startswith("etabs_") for tool in etabs_tools)
    assert not any(tool.startswith("safe_") for tool in etabs_tools)
    assert not any(tool.startswith("etabs_") for tool in safe_tools)
    writes = [
        tool
        for tool in safe_tools
        if tool in ("safe_assign_joint_loads", "safe_define_load_combinations", "safe_save_model", "safe_run_analysis")
    ]
    assert "safe_assign_joint_loads" in writes
    assert "safe_define_load_combinations" in writes
    assert "safe_run_analysis" in writes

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
    assert by_name["etabs_get_joint_reactions"] == {"etabs"}
    assert {name: keys for name, keys in by_name.items() if name.startswith("safe_")} == {
        name: {"safe"} for name in by_name if name.startswith("safe_")
    }

    # Leases were taken per host key, and each server closed only the instances it started:
    # ETABS attach started none; SAFE launch started one, closed on the safe section.
    assert set(rig.leases) >= {"etabs", "safe"}
    closes = dict(rig.closes)
    assert closes.get("etabs", ()) == ()
    assert closes.get("safe", ()) != ()

    # WORK_ON_COPY left both originals untouched.
    assert rig.etabs_file.read_bytes() == etabs_before
    assert rig.safe_file.read_bytes() == safe_before


def _request(rig: _Rig) -> Any:
    """The run request over the stand's basis, with the run id the ports' run folder is named for."""
    return rig.stand.request().model_copy(
        update={
            "workflow": "isolated_footing_design",
            "input": {"model": str(rig.etabs_file), "safe_model": str(rig.safe_file)},
            "mode": PermissionMode.WORK_ON_COPY,
            "run_class": RunClass.TRIAL,
            "run_id": rig.run_id,
        }
    )


async def _first_generation(rig: _Rig, *, crash_at: str | None) -> RunOutcome:
    """Generation one: open both models, record, then start (dying at `crash_at` when given)."""
    stand, ports, children, ids, _store = rig.generation(fresh=False)
    async with ports:
        await rig.open_models(ports, children, ids)
        rig.record(ports, children)
        engine = _engine_for(stand, ports, _CrashSink(crash_at) if crash_at is not None else None)
        outcome = await engine.start(_request(rig))
        if crash_at is None:
            return await _drive(engine, outcome, stand, [])
        with pytest.raises(_SimulatedCrash):
            await _drive(engine, outcome, stand, [])
        return outcome


async def _second_generation(rig: _Rig, host_states: list[str]) -> RunOutcome:
    """Generation two: brand-new ports over the same folder and config, resumed to completion."""
    stand, ports, children, _ids, _store = rig.generation(fresh=True)
    async with ports:
        rig.record(ports, children)
        engine = _engine_for(stand, ports)
        outcome = await engine.resume(rig.run_id)
        return await _drive(engine, outcome, stand, host_states)


def _crash_and_resume(rig: _Rig, crash_at: str) -> tuple[RunOutcome, ResultStore, list[str]]:
    """Crash generation one at `crash_at`, then resume generation two; return its outcome and store."""
    try:
        asyncio.run(_first_generation(rig, crash_at=crash_at))
    except BaseExceptionGroup as group:
        # A crash during `engine.start` (before the first pause) escapes through the ports'
        # task group, which wraps it; the simulated crash itself is the generation's death.
        if not any(isinstance(item, _SimulatedCrash) for item in group.exceptions):
            raise
    rig.close_labels()

    # The simulated death runs in this process, so close generation one's host locks explicitly:
    # a real process death would close its lock fds, and the engine only released the hosts it leased.
    async def _release_crashed() -> None:
        for host_key in ("etabs", "safe"):
            await rig._generations[-1].host_port.release(HostLease(host_key=host_key, lease_id="crashed"))

    asyncio.run(_release_crashed())
    host_states: list[str] = []
    outcome = asyncio.run(_second_generation(rig, host_states))
    store = rig._stands[-1].store
    return outcome, store, host_states


def test_safe_stage_two_sections(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Spec 0010 section 4.7/4.9 over two sections: ETABS reads/design and SAFE writes stay on their fakes."""
    rig = _Rig(tmp_path, monkeypatch)
    etabs_before = rig.etabs_file.read_bytes()
    safe_before = rig.safe_file.read_bytes()
    try:
        outcome = asyncio.run(_first_generation(rig, crash_at=None))
    finally:
        rig.close_labels()
    _assert_completed(rig, outcome, rig.stand.store, etabs_before, safe_before)


def test_safe_stage_crash_and_resume_in_etabs_part(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Crash after the ETABS state read: the resume replays it and finishes the SAFE stage once."""
    rig = _Rig(tmp_path, monkeypatch)
    etabs_before = rig.etabs_file.read_bytes()
    safe_before = rig.safe_file.read_bytes()
    try:
        outcome, store, host_states = _crash_and_resume(rig, "etabs_read_model_state")
    finally:
        rig.close_labels()
    assert host_states == []  # no model was written before the crash: no host-state screen
    _assert_completed(rig, outcome, store, etabs_before, safe_before)


def test_safe_stage_crash_and_resume_in_safe_part(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Crash after SAFE combinations are defined: the resume finishes without repeating the loads write."""
    rig = _Rig(tmp_path, monkeypatch)
    etabs_before = rig.etabs_file.read_bytes()
    safe_before = rig.safe_file.read_bytes()
    try:
        outcome, store, host_states = _crash_and_resume(rig, "safe_define_load_combinations")
    finally:
        rig.close_labels()
    _assert_completed(rig, outcome, store, etabs_before, safe_before)
    # No duplicate write: the fake answered `safe_assign_joint_loads` exactly once across both
    # generations, and the journal holds one live completion of it (a restored rerun reruns the step).
    calls = json.loads(rig.safe_control.read_text(encoding="utf-8")).get("calls", [])
    assert [call["tool"] for call in calls].count("safe_assign_joint_loads") == 1
    completed = [e for e in rig.events(rig.run_id) if e.type == "step_completed"]
    started = {e.path: e.payload.name for e in rig.events(rig.run_id) if isinstance(e.payload, ev.StepStarted)}
    live_assign = [e for e in completed if started.get(e.path) == "safe_assign_joint_loads"]
    assert len(live_assign) == 1, host_states
