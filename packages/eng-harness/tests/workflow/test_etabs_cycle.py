"""ETABS end-to-end cycle through Engine and production ports (plan 0016 T7; spec 0016 AC17).

Open the original, take the working copy, assign a frame section, save, analyse, read joint
reactions, run the steel design and read its raw results, all through the real Engine with the real
`EtabsHostPort` and `EtabsToolPort` over the synthetic etabs-mcp fake process. The journal holds the
whole cycle. The T6 result tools land in the feat commit; missing names fail at the base.
"""

import asyncio
import json
import os
import traceback
from collections.abc import Mapping
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import TracebackType
from typing import Any, cast

import anyio
from eng_contract.envelope import Provenance, SuccessEnvelope
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.store import LocationClass, ModelStateStore, ResultStore, Workspace
from fakes.ports import FakeApprovalPort, FakeCalcPort, FakeInputPort
from pydantic import JsonValue
from workflows.chain import chain

from eng_harness._kinds import HARNESS_KINDS
from eng_harness.adapters._identity import IdentityStore
from eng_harness.adapters.etabs_mcp._session_ops import _StatusModelReader
from eng_harness.adapters.etabs_mcp._tools import RESULT_TOOLS
from eng_harness.basis import StoreBasisPort
from eng_harness.block import Registry
from eng_harness.engine import Engine, EnginePorts, EngineSettings, PermissionMode, RunRequest, RunStatus
from eng_harness.journal import EventType
from eng_harness.journal import _events as ev
from eng_harness.ports import RunClass
from eng_harness.servers import ServerManager
from eng_harness.servers._hostlock import HostLocks
from eng_harness.servers._platform import platform_inspector, platform_launcher
from eng_harness.servers._procinfo import ProcessIdentity
from workflow.adapters.test_etabs_edits import _Binder
from workflow.adapters.test_etabs_results import DESIGN_STEEL
from workflow.adapters.test_etabs_session_ops import (
    COMMIT,
    EtabsInspector,
    _etabs_config,
    _launched,
    _StartSpy,
)
from workflow.adapters.test_etabs_state import _seed_kinds

assert "etabs_run_analysis" in RESULT_TOOLS  # the T6 readers this cycle exercises


class _CycleReader(_StatusModelReader):
    """The T4 readers behind the T3 protocol: the T4 state read plus the T4 check mapping.

    The cycle assembles it here; `build_ports` has no etabs-mcp dispatch yet, and no task edits
    another task's source files for it. Identity stays the T3 harness store; only the fingerprint
    and the check come from T4.
    """

    def __init__(self, identity: Any, ids: Any, *, call: Any, store: Any, clock: Any) -> None:
        super().__init__(identity, ids)
        self._call, self._store, self._clock = call, store, clock

    async def model_state(self, model_key: str, path: Path, status: Mapping[str, Any]) -> Any:
        from eng_harness.adapters.etabs_mcp._state import EtabsStateReader

        state = await super().model_state(model_key, path, status)
        read = await EtabsStateReader(call=self._call).read()
        return state.model_copy(update={"fingerprint": read.fingerprint})

    async def check_model(self, model_key: str, path: Path, status: Mapping[str, Any]) -> Any:
        from eng_contract.envelope import HostInfo, Provenance, make_success
        from eng_contract.kinds.issues import ModelCheck

        from eng_harness.adapters.etabs_mcp._checks import check_issues
        from eng_harness.servers import CallEffect

        dumped = await self._call("etabs_check_model", {}, CallEffect.READ)
        summary, issues = check_issues(dumped)
        resolved = self._identity.resolve(path)
        host = HostInfo(program="ETABS", version="", model_id=resolved.model_id, model_revision=resolved.revision)
        started, began = self._clock.now(), self._clock.now_ms()
        record = self._store.put(
            "issues.model_check/1",
            ModelCheck(summary=summary, issues=issues).model_dump(mode="json"),
            Provenance(
                tool="harness/check_model",
                tool_version="1",
                host=host,
                inputs={},
                started_at=started,
                duration_ms=self._clock.now_ms() - began,
            ),
        )
        return make_success(record, summary.model_dump(mode="json"), [])


STEPS: list[tuple[str, dict[str, JsonValue]]] = [
    ("etabs_assign_frame_sections", {"model": "m", "name": "F1", "section": "C40x40"}),
    ("etabs_run_analysis", {"model": "m"}),
    ("etabs_get_joint_reactions", {"model": "m", "cases": ["Dead"]}),
    ("etabs_run_design", {"model": "m", "kind": "steel"}),
    ("etabs_get_design_results", {"model": "m", "kind": "steel"}),
]


@dataclass
class Rig:
    """The etabs cycle over the synthetic fake: config, servers, ports and engine builders."""

    root: Path
    control: Path = field(init=False)
    clock: FixedClock = field(init=False)
    ids: SeededIdSource = field(init=False)
    workspace: Workspace = field(init=False)
    store: ResultStore = field(init=False)
    basis_ref: str = field(init=False)
    original: Path = field(init=False)
    server_ws: Path = field(init=False)
    run_id: str = field(init=False)
    sent: list[tuple[str, str, dict[str, Any]]] = field(init=False)

    def __post_init__(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        seed = _seed_kinds()
        seed["design_results"] = {"steel": [dict(row) for row in DESIGN_STEEL]}
        control = self.root / "control.json"
        # `persist_model` keeps the fake's model and op journal across the restarts of the resume test.
        control.write_text(json.dumps({"faults": [], "seed": seed, "persist_model": True}), encoding="utf-8")
        self.control = control
        self.clock = FixedClock(1_700_000_000_000, 1)
        self.ids = SeededIdSource(f"b712-etabs-cycle-{os.getpid()}".encode(), self.clock)
        self.workspace = Workspace(root=self.root / "workspace", classification=LocationClass.LOCAL)
        self.store = ResultStore(self.workspace, HARNESS_KINDS, self.ids, self.clock)
        basis: dict[str, JsonValue] = {
            "template": None,
            "fields": {
                "checks.readback_relative_tolerance_ratio": {
                    "value": 0.25,
                    "unit": "1",
                    "source": f"engineer:test@{self.clock.now()}",
                    "confirmed": True,
                    "citation": None,
                }
            },
        }
        self.basis_ref = self.store.put(
            "basis.design_basis/1",
            basis,
            Provenance(tool="test/cycle", tool_version="1", inputs={}, started_at=self.clock.now(), duration_ms=0),
        ).result_id
        self.original = self.root / "original.EDB"
        if not self.original.exists():
            self.original.write_bytes(b"synthetic etabs model")
        self.server_ws = self.root / "server-ws"
        self.run_id = f"run_{self.ids.new_ulid()}"
        self.sent = []

    @property
    def run_dir(self) -> Path:
        return self.workspace.root / "runs" / self.run_id

    @property
    def ports_dir(self) -> Path:
        """The servers' own run dir: the engine refuses a journal folder the pre-run open already touched."""
        return self.root / "ports"

    def ports(self) -> Any:
        """The host and tool ports over the synthetic fake (entered around the engine run)."""
        from mcp import types

        from eng_harness.adapters._ledger import WriteLedger
        from eng_harness.adapters.etabs_mcp._errors import EtabsErrorMapper
        from eng_harness.adapters.etabs_mcp._reconcile import EtabsReconciler
        from eng_harness.adapters.etabs_mcp._session_ops import EtabsHostPort, etabs_build_expectation
        from eng_harness.adapters.etabs_mcp._tools import EtabsToolPort
        from eng_harness.ports import ServerCheck
        from eng_harness.servers import CallEffect
        from eng_harness.servers._config import ServersConfig

        config: ServersConfig = _etabs_config(
            self.control,
            "--toolsets",
            "core,read,results,file,define,edit,loads,analysis,tables,host_design",
            "--host-mode",
            "launch",
            "--workspace",
            str(self.server_ws),
        )
        spy = _StartSpy(platform_launcher(platform_inspector()))
        manager = ServerManager(config, self.ports_dir, launcher=spy, check={"etabs_mcp": etabs_build_expectation()})
        inspector = EtabsInspector()
        engine_identity = ProcessIdentity(os.getpid(), "t0", "python")
        locks = HostLocks(self.root / "locks", run_id=self.run_id, engine=engine_identity, clock=self.clock)
        identity = IdentityStore(
            workspace=self.workspace,
            states=ModelStateStore(self.workspace, self.clock),
            ids=self.ids,
        )

        outer = self

        class _Recorder:
            """The tool-port side: the manager, noting the role, tool and arguments of each call."""

            def __init__(self, inner: ServerManager) -> None:
                self.inner = inner

            async def call(
                self, server: str, role: str, tool: str, arguments: Any, effect: CallEffect
            ) -> types.CallToolResult:
                outer.sent.append((role, tool, dict(arguments)))
                return await self.inner.call(server, role, tool, arguments, effect)

        recorder = _Recorder(manager)
        tool = EtabsToolPort(
            binder=_Binder(),
            config=config,
            server="etabs_mcp",
            caller=recorder,
            store=self.store,
            ledger=WriteLedger(self.ports_dir),
            clock=self.clock,
            ids=self.ids,
            check=ServerCheck(
                server="etabs_mcp",
                build="test-build",
                min_build="",
                fingerprint="d" * 64,
                expected_fingerprint="d" * 64,
                ok=True,
                reason=None,
            ),
            errors=EtabsErrorMapper(self.ids),
            reconciler=EtabsReconciler(),
        )

        async def host_call(tool_name: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
            """The state reader's session side: the raw reply dump with the etabs failure envelope raised."""
            from eng_harness.adapters.etabs_mcp._errors import EtabsErrorMapper, parse_etabs_error_reply
            from eng_harness.adapters.etabs_mcp._tools import _raised
            from eng_harness.errors import ToolFailed

            try:
                result = await manager.call("etabs_mcp", "main", tool_name, arguments, effect)
            except ToolFailed as error:
                raise _raised(error.detail) from error
            dumped = result.model_dump(mode="json", by_alias=True, exclude_none=True)
            if (failure := parse_etabs_error_reply(dumped)) is not None:
                raise _raised(EtabsErrorMapper(self.ids).map(failure, effect=effect, tool=tool_name, op_id=""))
            return dumped

        # The copy's deterministic path: the resume's restore reopens it by key (the production
        # dispatch must carry the same mapping; the port never guesses it).
        copy = self.run_dir / "copies" / self.original.name
        host = EtabsHostPort(
            identity=identity,
            sessions=manager,
            inspector=inspector,
            locks=locks,
            clock=self.clock,
            ids=self.ids,
            run_dir=self.ports_dir,
            files={"m": self.original, "m@copy": copy},
            server="etabs_mcp",
            config=config.servers["etabs_mcp"],
            reader=_CycleReader(identity, self.ids, call=host_call, store=self.store, clock=self.clock),
        )
        return _Ports(self, manager, spy, inspector, host, tool)

    def engine(self, ports: Any, steps: Any = STEPS, *, inputs: Any = None) -> Engine:
        flow = replace(chain(steps), min_server_builds={"etabs_mcp": COMMIT}, copy_on_open=True)
        return Engine(
            self.workspace,
            Registry([flow]),
            EnginePorts(
                tool=ports.tool,
                host=ports.host,
                calc=FakeCalcPort(RunClass.TRIAL, []),
                basis=StoreBasisPort(self.store),
                approvals=FakeApprovalPort(),
                inputs=inputs or FakeInputPort(),
            ),
            self.store,
            EngineSettings(),
            self.clock,
            self.ids,
        )

    def request(self) -> RunRequest:
        return RunRequest(
            workflow="chain",
            input={},
            basis_ref=self.basis_ref,
            run_class=RunClass.TRIAL,
            mode=PermissionMode.WORK_ON_COPY,
            run_id=self.run_id,
        )

    def events(self) -> list[Any]:
        from eng_harness.journal import JournalReader

        reader = JournalReader(self.run_dir)
        try:
            return reader.events()
        finally:
            reader.close()


@dataclass
class _Ports:
    """The entered servers, host port and tool port of one run."""

    rig: Rig
    manager: ServerManager
    spy: _StartSpy
    inspector: EtabsInspector
    host: Any
    tool: Any

    async def __aenter__(self) -> _Ports:
        await self.manager.__aenter__()
        await _launched(
            self.rig.root,
            self.host,
            self.manager,
            self.spy,
            self.rig.control,
            self.inspector,
            self.rig.server_ws,
        )
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.manager.__aexit__(exc_type, exc, tb)


async def crash_worker(root: Path, cut: str) -> None:
    """Run the cycle until the cut tool's host call has returned, then hang for the parent's kill."""
    rig = Rig(root)
    ports = rig.ports()
    async with ports:
        await ports.host.open_original("m")
        call = ports.tool.call

        async def stopped(tool: str, *args: Any, **kwargs: Any) -> Any:
            result = await call(tool, *args, **kwargs)
            if tool == cut:
                assert isinstance(result, SuccessEnvelope), result
                marker = root / "cut.tmp"
                marker.write_text(json.dumps({"run_id": rig.run_id, "basis_ref": rig.basis_ref}))
                marker.replace(root / "cut.json")
                await asyncio.Event().wait()
            return result

        ports.tool.call = stopped
        outcome = await rig.engine(ports, steps=STEPS).start(rig.request())
        raise AssertionError(f"the worker ended before the cut at {cut}: {outcome}")


def run_crash_worker(root: str, cut: str) -> None:
    """Entry of a spawned engine process, with errors retained for the parent's assertion.

    Lives in this regularly-packaged module (not the replay test): a spawned child re-imports the
    target by module name, which only resolves for real packages on its inherited path.
    """
    folder = Path(root)
    with (folder / "worker.log").open("w") as log, redirect_stdout(log), redirect_stderr(log):
        try:
            anyio.run(crash_worker, folder, cut)
        except BaseException:
            traceback.print_exc()
            raise


def test_cycle_steps(tmp_path: Path) -> None:
    """AC17: open the copy, assign a section, save, analyse, react, design; the journal holds the cycle."""
    rig = Rig(tmp_path)
    original = rig.original.read_bytes()

    async def body() -> None:
        ports = rig.ports()
        async with ports:
            await ports.host.open_original("m")
            result = await rig.engine(ports).start(rig.request())
            assert result.status is RunStatus.COMPLETED, result
            assert rig.original.read_bytes() == original
            assert ports.host.model_files("m@copy")[0].is_file()
            journal = rig.events()
            done = [e.payload for e in journal if isinstance(e.payload, ev.StepStarted) and e.payload.kind == "tool"]
            assert [p.name for p in done] == [name for name, _ in STEPS]
            assert EventType.CHECK_ENFORCED in [e.type for e in journal]
            assert EventType.HOST_STARTED in [e.type for e in journal]
            assert EventType.MODEL_BOUND in [e.type for e in journal]
            assert EventType.MODEL_SAVED in [e.type for e in journal]
            held = await ports.host.locate("m@copy")
            assert held is not None
            checked = [
                e.payload.model_key
                for e in journal
                if isinstance(e.payload, ev.StepStarted) and e.payload.name == "check_model"
            ]
            assert set(checked) == {"m@copy"}
            calls = json.loads(rig.control.read_text()).get("calls", [])
            opens = [c.get("path") for c in calls if c["tool"] == "etabs_open_model"]
            assert opens == [
                str(rig.original.resolve()),
                str(ports.host.model_files("m@copy")[0]),
            ]
            names = [tool for _, tool, _ in rig.sent]
            assert (
                names.index("etabs_assign_frame_sections")
                < names.index("etabs_run_analysis")
                < names.index("etabs_get_joint_reactions")
            )
            assert names.index("etabs_run_design") < names.index("etabs_get_design_results")
            assert {role for role, _, _ in rig.sent} == {"main"}  # the single topology serves every class
            started = {
                e.path: e.payload.name for e in journal if isinstance(e.payload, ev.StepStarted) and e.path is not None
            }
            design_path = next(path for path, name in started.items() if name == "etabs_get_design_results")
            design_done = next(
                e.payload for e in journal if isinstance(e.payload, ev.StepCompleted) and e.path == design_path
            )
            assert isinstance(design_done, ev.StepCompleted)
            assert design_done.result is not None
            body = cast(dict[str, Any], rig.store.payload(design_done.result.ref)["value"])
            assert body["kind"] == "etabs.design_results/1"
            items = cast(list[Any], cast(dict[str, Any], body["data"])["items"])
            (row,) = cast(tuple[dict[str, Any]], tuple(items))
            assert (row["source"], row["frame"]) == ("host", "F1")  # raw host output, never a verdict
            assert "verdict" not in row

    anyio.run(body)
