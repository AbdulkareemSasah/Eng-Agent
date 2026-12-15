"""IDEA StatiCa end-to-end cycles on both routes (plan 0020 T10a; spec 0020 AC17).

The full cycle - open, loads, calculate, verdicts, save-as, close - runs through the real Engine
with `IdeaHostPort` and `IdeaStaticaToolPort` over the synthetic fake as a real process
(`tests/fakes/idea_statica/launch.py`). Cycle loads pass a map marked confirmed explicitly
(test-only data, named as such); the packaged map stops at the IG-2 gap before any write.
"""

from __future__ import annotations

import os
from contextlib import closing
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import anyio
import pytest
from eng_contract.envelope import Provenance
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.store import LocationClass, ModelStateStore, ResultStore, Workspace
from fakes.idea_statica.launch import config as _fake_config
from fakes.idea_statica.launch import control as _fake_control
from fakes.idea_statica.launch import wrapper as _fake_wrapper
from fakes.ports import FakeApprovalPort, FakeCalcPort, FakeInputPort
from pydantic import BaseModel, JsonValue
from workflows.chain import ChainOutput

from eng_harness._kinds import HARNESS_KINDS
from eng_harness.adapters._identity import IdentityStore
from eng_harness.adapters._ledger import WriteLedger
from eng_harness.adapters.idea_statica_mcp import _loads as loads
from eng_harness.adapters.idea_statica_mcp import idea_statica_mcp_allowlist
from eng_harness.adapters.idea_statica_mcp._errors import IdeaStaticaErrorMapper
from eng_harness.adapters.idea_statica_mcp._session_ops import IdeaHostPort
from eng_harness.adapters.idea_statica_mcp._toolport import IdeaStaticaBinder, IdeaStaticaToolPort
from eng_harness.basis import StoreBasisPort
from eng_harness.block import Registry, workflow
from eng_harness.engine import Engine, EnginePorts, EngineSettings, PermissionMode, RunRequest, RunStatus
from eng_harness.errors import NotImplementedGap
from eng_harness.journal import JournalReader
from eng_harness.journal import _events as ev
from eng_harness.ports import ApprovalAnswer, ApprovalRequest, RunClass, ServerCheck
from eng_harness.servers import ServerManager
from eng_harness.servers._hostlock import HostLocks
from eng_harness.servers._platform import platform_inspector, platform_launcher
from eng_harness.servers._procinfo import ProcessIdentity
from workflow.adapters.test_idea_statica_toolport import _basis, _confirmed_test_map, _row_ref

_START = 1_700_000_000_000
_GUID = "00000000-0000-0000-0000-000000000001"
STEPS = (
    "idea_open_project",
    "idea_set_load_effects",
    "idea_run_calculation",
    "idea_get_check_results",
    "idea_save_project_as",
    "idea_close_project",
)


class _Approve(FakeApprovalPort):
    async def present(self, request: ApprovalRequest) -> None:
        await super().present(request)
        self.script(
            request.request_id,
            ApprovalAnswer(
                request_id=request.request_id, shown_sha256=request.shown_sha256, decision="approve", by="test"
            ),
        )


class _CycleInput(BaseModel):
    loads: dict[str, JsonValue] = {}


@workflow(
    name="idea_statica_cycle",
    version=1,
    description="Open, load, calculate and close an IDEA joint.",
    min_server_builds={},
)
async def _cycle(ctx: Any, inp: _CycleInput) -> ChainOutput:
    target: dict[str, JsonValue] = {"model": "m@copy"}
    steps: list[tuple[str, dict[str, JsonValue]]] = [
        ("idea_open_project", target),
        ("idea_set_load_effects", {**inp.loads, **target}),
        ("idea_run_calculation", {**target, "wait": True}),
        ("idea_get_check_results", target),
        ("idea_save_project_as", target),
        ("idea_close_project", target),
    ]
    return ChainOutput(refs=[(await ctx.tool(tool, args)).ref.ref for tool, args in steps])


class Rig:
    """One cycle run: fake process, host port, tool port and engine builders."""

    def __init__(self, root: Path, route: str, *, confirmed: bool = True) -> None:
        root.mkdir(parents=True, exist_ok=True)
        self.root = root
        self.route = route
        self.confirmed = confirmed
        self.clock = FixedClock(_START, 1)
        self.ids = SeededIdSource(f"idea-statica-cycle-{route}-{os.getpid()}".encode(), self.clock)
        self.workspace = Workspace(root=root / "workspace", classification=LocationClass.LOCAL)
        self.store = ResultStore(self.workspace, HARNESS_KINDS, self.ids, self.clock)
        self.states = ModelStateStore(self.workspace, self.clock)
        self.identity = IdentityStore(workspace=self.workspace, states=self.states, ids=self.ids)
        self.run_id = f"run_{self.ids.new_ulid()}"
        self.run_dir = self.workspace.root / "runs" / self.run_id
        self.control = _fake_control(root, [])
        self.config = _fake_config(self.control, _fake_wrapper(root), route)
        self.original = root / "joint.ideaCon"
        self.original.write_bytes(b"synthetic ideaCon bytes (test fixture, not a model)")
        basis_payload = _basis().model_dump(mode="json")
        prov = Provenance(tool="test/cycle", tool_version="1", inputs={}, started_at=self.clock.now(), duration_ms=0)
        self.basis_ref = self.store.put("basis.design_basis/1", basis_payload, prov).result_id
        self.row_ref = _row_ref(self.store)

    @property
    def plan(self) -> dict[str, JsonValue]:
        return cast(
            dict[str, JsonValue],
            {
                "connection_id": _GUID,
                "member_map": {"B1": 1},
                "effects": [
                    {
                        "name": "LE1",
                        "entries": [{"member": "B1", "position": 0, "row": {"$ref": f"{self.row_ref}#/rows/0"}}],
                    }
                ],
            },
        )

    def manager(self) -> ServerManager:
        return ServerManager(
            self.config,
            self.root / "ports",
            launcher=platform_launcher(platform_inspector()),
            check={"idea": idea_statica_mcp_allowlist(self.route).build_expectation()},
        )

    def host(self, manager: ServerManager) -> IdeaHostPort:
        locks = HostLocks(
            self.root / "locks",
            run_id=self.run_id,
            engine=ProcessIdentity(os.getpid(), "t0", "python"),
            clock=self.clock,
        )
        return IdeaHostPort(
            identity=self.identity,
            sessions=manager,
            locks=locks,
            clock=self.clock,
            ids=self.ids,
            run_dir=self.run_dir,
            files={"m": self.original},
            route=self.route,
            service_url="http://127.0.0.1:5000" if self.route == "rest" else None,
            store=self.store,
        )

    def tool_port(self, host: IdeaHostPort, manager: ServerManager) -> IdeaStaticaToolPort:
        return IdeaStaticaToolPort(
            binder=IdeaStaticaBinder(host=host, states=self.states, host_key="idea"),
            config=self.config,
            server="idea",
            caller=manager,
            host=host,
            store=self.store,
            ledger=WriteLedger(self.run_dir),
            clock=self.clock,
            ids=self.ids,
            check=ServerCheck(
                server="idea",
                build="test-build",
                min_build="",
                fingerprint="d" * 64,
                expected_fingerprint="d" * 64,
                ok=True,
                reason=None,
            ),
            allowlist=idea_statica_mcp_allowlist(self.route),
            route=self.route,
            errors=IdeaStaticaErrorMapper(self.ids),
            load_map=_confirmed_test_map() if self.confirmed else loads.load_shipped_map(),
            basis_provider=_basis,
            run_dir=self.run_dir,
        )

    def engine(self, host: IdeaHostPort, port: IdeaStaticaToolPort) -> Engine:
        return Engine(
            self.workspace,
            Registry([_cycle]),
            EnginePorts(
                tool=port,
                host=host,
                calc=FakeCalcPort(RunClass.TRIAL, []),
                basis=StoreBasisPort(self.store),
                approvals=_Approve(),
                inputs=FakeInputPort(),
            ),
            self.store,
            EngineSettings(),
            self.clock,
            self.ids,
        )

    def request(self) -> RunRequest:
        return RunRequest(
            workflow="idea_statica_cycle",
            input={"loads": self.plan},
            basis_ref=self.basis_ref,
            run_class=RunClass.TRIAL,
            mode=PermissionMode.AUTONOMOUS_LOGGED,
            run_id=self.run_id,
        )

    def events(self) -> list[Any]:
        with closing(JournalReader(self.run_dir)) as reader:
            return reader.events()


def _run_cycle(tmp_path: Path, route: str) -> None:
    rig = Rig(tmp_path, route)
    original = rig.original.read_bytes()

    async def body() -> None:
        manager = rig.manager()
        async with manager:
            host = rig.host(manager)
            port = rig.tool_port(host, manager)
            locate = host.locate
            seeded = False

            async def locate_seeded(key: str) -> Any:
                # Seed the working copy at the engine's first binding read of it (the run folder exists by then).
                nonlocal seeded
                if key == "m@copy" and not seeded:
                    seeded = True
                    assert await host.working_copy("m", rig.run_dir / "copies") == "m@copy"
                return await locate(key)

            with patch.object(host, "locate", locate_seeded):
                outcome = await rig.engine(host, port).start(rig.request())
            assert outcome.status is RunStatus.COMPLETED, outcome
            assert isinstance(outcome.output, ChainOutput)
            refs = outcome.output.refs
            assert rig.store.get(refs[2]).kind == "verdicts.set/1"
            verdicts = cast(dict[str, Any], rig.store.payload(refs[2]))
            assert "FAIL" in [str(item["status"]) for item in verdicts["verdicts"]]
            assert rig.store.get(refs[3]).kind == "verdicts.set/1"
            bound = host.model_files("m@copy")[0]
            assert bound.is_file()
            assert bound.name.endswith(".ideaCon")
            assert bound.resolve() != (rig.run_dir / "copies" / "joint.ideaCon").resolve()
            events = rig.events()
            started = [
                e.payload.name for e in events if isinstance(e.payload, ev.StepStarted) and e.payload.kind == "tool"
            ]
            assert started == list(STEPS), started
        assert rig.original.read_bytes() == original

    anyio.run(body)


def test_legacy21_cycle_steps(tmp_path: Path) -> None:
    """AC17: the full cycle on legacy21, first call to last result, against the fake process."""
    _run_cycle(tmp_path, "legacy21")


def test_rest_cycle_steps(tmp_path: Path) -> None:
    """AC17: the full cycle on rest, first call to last result, against the fake process."""
    _run_cycle(tmp_path, "rest")


def test_packaged_map_stops_at_ig2_gap_before_write(tmp_path: Path) -> None:
    """IG-2/L4: with the packaged map the cycle stops at the load gap; nothing is written."""
    rig = Rig(tmp_path, "rest", confirmed=False)

    async def body() -> None:
        manager = rig.manager()
        async with manager:
            host = rig.host(manager)
            port = rig.tool_port(host, manager)
            copy_key = await host.working_copy("m", rig.run_dir / "copies")
            await host.open(copy_key)
            with pytest.raises(NotImplementedGap) as caught:
                await port.call(
                    "idea_set_load_effects",
                    {**cast(dict[str, JsonValue], rig.plan), "model": copy_key},
                    op_id="op-packaged",
                    model=copy_key,
                )
            assert caught.value.evidence == ("IG-2",)
            assert "L4" in str(caught.value)
            assert (await host.status()).model_revision == 0
            assert WriteLedger(rig.run_dir).find("op-packaged") is None

    anyio.run(body)
