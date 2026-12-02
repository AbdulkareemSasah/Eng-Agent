"""read_state on etabs-mcp through the adapter-keyed tool-name map (plan 0016 T11; spec 0016 AC25).

The real engine runs a test workflow calling the real `read_state` block with the etabs-mcp
adapter over the synthetic fake as a real process; every host tool the run calls is an `etabs_*`
name and the composed read stores the eight neutral kinds plus the host status. The run opens
the .EDB first (attach mode, then `open_original`): the engine binds the model before its
first tool step. All adapter and block imports are inside the test, so a missing module fails
the test and not the collection.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anyio

from eng_harness.workflows.model_edit_cycle import EditCycleInput
from eng_harness.workflows.model_edit_cycle._cycle import ReadInput, ReadOutput, read_state

PARTS = {  # summary key: stored kind of `etabs_read_model_state` (spec 0016 §4.10)
    "stories": "model.stories/1",
    "grids": "model.grid_system/1",
    "frames": "model.frame_placements/1",
    "areas": "model.area_placements/1",
    "sections": "model.sections/1",
    "materials": "model.materials/1",
    "loads": "model.load_set/1",
    "restraints": "model.joint_restraints/1",
}
STATUS_KIND = "harness.csi_model_status/1"  # the carried status kind (spec 0016 §4.10, A1)


def test_read_state_through_etabs_tools(tmp_path: Path) -> None:
    """AC25: `read_state` on a .EDB run calls the etabs-mcp names and stores the composed parts."""
    from eng_contract.store import ModelStateStore

    from eng_harness.adapters._identity import IdentityStore
    from eng_harness.adapters.etabs_mcp._session_ops import EtabsHostPort
    from eng_harness.block import workflow
    from eng_harness.engine import RunStatus
    from eng_harness.journal import _events as ev
    from eng_harness.rules import edit_cycle as edit_rules
    from eng_harness.servers import ServerManager
    from eng_harness.servers._hostlock import HostLocks
    from eng_harness.servers._platform import platform_inspector, platform_launcher
    from eng_harness.servers._procinfo import ProcessIdentity
    from eng_harness.workflows import model_edit_cycle
    from eng_harness.workflows.model_edit_cycle import BASIS_FIELDS
    from eng_harness.workflows.model_edit_cycle._cycle import _TOOL_NAMES
    from workflow.adapters.test_etabs_analysis import _port
    from workflow.adapters.test_etabs_edits import _Binder
    from workflow.adapters.test_etabs_session_ops import FAKE_HOST_PID, EtabsInspector, _etabs_config
    from workflow.adapters.test_etabs_state import _seed_kinds

    from .conftest import _warm_coverage_multiline_maps, build_stand

    _warm_coverage_multiline_maps(Path(model_edit_cycle.__file__).resolve().parent, Path(edit_rules.__file__).resolve())
    stand = build_stand(tmp_path)
    control = tmp_path / "etabs-control.json"
    seed = _seed_kinds()
    seed["model_open"] = False  # attach + open: the harness itself opens the model below
    control.write_text(json.dumps({"faults": [], "attached": True, "seed": seed}), encoding="utf-8")
    config = _etabs_config(
        control,
        "--toolsets",
        "core,read,results,file,define,edit,loads,analysis,tables,host_design",
        "--host-mode",
        "attach",
        "--host-instance",
        str(FAKE_HOST_PID),
    )
    inspector = EtabsInspector()
    engine_identity = ProcessIdentity(os.getpid(), "t0", "python")

    @workflow(
        name="etabs_cycle_test",
        version=1,
        description="Runs the real read_state block with the etabs-mcp adapter.",
        min_server_builds={},
        always_ask=(),
        basis_fields=BASIS_FIELDS,
        copy_on_open=False,
    )
    async def run(ctx: Any, inp: EditCycleInput) -> ReadOutput:
        # The run addresses a .EDB model (spec 0016 AC20); its base name is the model key.
        out: ReadOutput = await ctx.block(
            read_state, ReadInput(model=inp.model.name, previous=None, adapter="etabs-mcp")
        )
        return out

    async def scenario() -> None:
        launcher = platform_launcher(platform_inspector())
        async with ServerManager(config, stand.run_dir, launcher=launcher) as manager:
            tool_port = _port(_Binder(), config, manager, stand.store, stand.run_dir, stand.clock, stand.ids)
            host_port = EtabsHostPort(
                identity=IdentityStore(
                    workspace=stand.workspace,
                    states=ModelStateStore(stand.workspace, stand.clock),
                    ids=stand.ids,
                ),
                sessions=manager,
                inspector=inspector,
                locks=HostLocks(
                    tmp_path / "locks",
                    run_id=stand.run_id,
                    engine=engine_identity,
                    clock=stand.clock,
                ),
                clock=stand.clock,
                ids=stand.ids,
                run_dir=stand.run_dir,
                files={stand.original.name: stand.original},
                config=config.servers["etabs_mcp"],
            )
            # The engine binds the model before its first tool step (engine 4.6 #10), so the run
            # opens it first: attach to the fake instance, then open the .EDB (spec 0016 §§4.3, 4.4).
            inspector.seed(FAKE_HOST_PID, "t1")
            await host_port.ensure_launched()
            await host_port.open_original(stand.original.name)
            # The open persists adapter state into the run dir, which engine.start refuses to reuse
            # (AC70): move the run to a fresh id. The binding lives in the port, not the dir.
            stand.run_id = f"run_{stand.ids.new_ulid()}"
            ports = SimpleNamespace(tool_port=tool_port, host_port=host_port)
            engine = stand.engine(ports, run)
            outcome = await engine.start(stand.request(workflow="etabs_cycle_test"))
            assert outcome.status is RunStatus.COMPLETED, outcome
            tools = [s.name for s in stand.steps("tool")]
            assert tools == [_TOOL_NAMES["etabs-mcp"]["read_model_state"]]
            assert all(not name.startswith("csi_") for name in tools)
            by_path = {e.path: e.payload for e in stand.events() if isinstance(e.payload, ev.StepCompleted)}
            [path] = [
                e.path for e in stand.events() if isinstance(e.payload, ev.StepStarted) and e.payload.kind == "tool"
            ]
            result = by_path[path].result
            assert result is not None
            assert set(result.summary) == set(PARTS)
            stored = stand.store.get(result.ref)
            assert stored.kind == STATUS_KIND
            for key, kind in PARTS.items():
                part_ref = result.summary[key]
                assert isinstance(part_ref, str), key
                assert stand.store.get(part_ref).kind == kind, key

    anyio.run(scenario)
