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


EDIT_ITEM = {"id": "a1", "kind": "frame_section", "frames": ["F1"], "section": "B30x60"}
"""The accepted change set of the edits test: F1 takes the section the seed already defines."""


def _etabs_stand(tmp_path: Path) -> Any:
    """The conftest stand with its control file reseeded for the etabs-mcp fake in attach mode."""
    from workflow.adapters.test_etabs_state import _seed_kinds

    from .conftest import build_stand

    stand = build_stand(tmp_path)
    seed = _seed_kinds()
    seed["model_open"] = False  # attach + open: the harness itself opens the model below
    stand.control.write_text(json.dumps({"faults": [], "attached": True, "seed": seed}), encoding="utf-8")
    return stand


def _wired_port(stand: Any, manager: Any, config: Any, host_port: Any, tmp_path: Path) -> Any:
    """The real `EtabsToolPort` with the session saves and revision opens delegated to the real
    host port, recording this run's snapshots beside the run (imports fail the test, not collection)."""
    from functools import partial

    from eng_harness.adapters._ledger import WriteLedger
    from eng_harness.adapters.etabs_mcp._errors import EtabsErrorMapper
    from eng_harness.adapters.etabs_mcp._reconcile import EtabsReconciler
    from eng_harness.adapters.etabs_mcp._tools import EtabsToolPort
    from eng_harness.ports import ServerCheck
    from workflow.adapters.test_etabs_edits import _Binder, _Recorder

    recorder = _Recorder(manager)
    return EtabsToolPort(
        binder=_Binder(),
        config=config,
        server="etabs_mcp",
        caller=recorder,
        store=stand.store,
        ledger=WriteLedger(stand.run_dir),
        clock=stand.clock,
        ids=stand.ids,
        check=ServerCheck(
            server="etabs_mcp", build="test-build", min_build="", fingerprint="d" * 64,
            expected_fingerprint="d" * 64, ok=True, reason=None,
        ),
        errors=EtabsErrorMapper(stand.ids),
        reconciler=EtabsReconciler(),
        saver=partial(host_port.save, role="cycle"),
        restorer=host_port.restore,
        snapshot_record=tmp_path / "etabs-snapshots.json",
    )


def test_edits_through_etabs_tools(tmp_path: Path) -> None:
    """AC26: the edit cycle applies an accepted change set on a .EDB run through the §4.6 `etabs_*`
    tools with etabs-shaped arguments: no `csi_*` name is called and no call answers `INVALID_ARGUMENT`."""
    from types import SimpleNamespace
    from typing import Any

    import anyio

    from eng_contract.refs import Ref
    from eng_contract.envelope import Provenance
    from eng_contract.store import ModelStateStore

    from eng_harness.adapters._identity import IdentityStore
    from eng_harness.adapters.etabs_mcp._session_ops import EtabsHostPort
    from eng_harness.block import workflow
    from eng_harness.engine import RunStatus
    from eng_harness.ports import ApprovalRequest
    from eng_harness.servers import ServerManager
    from eng_harness.servers._hostlock import HostLocks
    from eng_harness.servers._platform import platform_inspector, platform_launcher
    from eng_harness.servers._procinfo import ProcessIdentity
    from eng_harness.workflows import model_edit_cycle
    from eng_harness.workflows.model_edit_cycle import BASIS_FIELDS, EditCycleInput
    from eng_harness.workflows.model_edit_cycle._change_set import ChangeSetDraft
    from eng_harness.workflows.model_edit_cycle._cycle import (
        ApplyInput,
        ApplyOutput,
        ChangeSetOutput,
        ReadInput,
        _state,
        apply_change_set,
        read_state,
    )
    from workflow.adapters.test_etabs_session_ops import FAKE_HOST_PID, EtabsInspector, _etabs_config

    from .conftest import _warm_coverage_multiline_maps, build_stand
    from eng_harness.rules import edit_cycle as edit_rules

    _warm_coverage_multiline_maps(Path(model_edit_cycle.__file__).resolve().parent, Path(edit_rules.__file__).resolve())
    stand = _etabs_stand(tmp_path)
    config = _etabs_config(
        stand.control,
        "--toolsets",
        "core,read,results,file,define,edit,loads,analysis,tables,host_design",
        "--host-mode",
        "attach",
        "--host-instance",
        str(FAKE_HOST_PID),
    )
    inspector = EtabsInspector()
    engine_identity = ProcessIdentity(os.getpid(), "t0", "python")

    producer = Provenance(
        tool="test/etabs-cycle", tool_version="1", inputs={},
        started_at=stand.clock.now(), duration_ms=0,
    )
    answered = stand.store.put(
        "basis.engineer_input/1",
        {
            "step": "test/edit",
            "fields": {
                "change_set": {
                    "value": {"items": [EDIT_ITEM]},
                    "unit": None,
                    "entered_by": "test",
                    "entered_at": stand.clock.now(),
                }
            },
        },
        producer,
    )
    names = stand.store.put(
        "harness.csi_name_lists/1",
        {
            "frame_sections": ["B30x60", "C40x40", "CIR500", "W310"],
            "area_sections": ["S20", "W25"],
            "materials": ["C30", "OTH", "RBR500", "S355"],
            "patterns": ["Dead", "EQX", "Live", "Snow", "Wind"],
            "combinations": [],
        },
        producer,
    )
    answered_ref = Ref.model_validate({"$ref": f"{answered.result_id}#/fields/change_set/value"})
    names_ref = Ref.model_validate({"$ref": names.result_id})
    draft = ChangeSetDraft.model_validate({"items": [EDIT_ITEM]})

    @workflow(
        name="etabs_cycle_edits_test",
        version=1,
        description="Runs the real apply_change_set block with the etabs-mcp adapter.",
        min_server_builds={},
        always_ask=(),
        basis_fields=BASIS_FIELDS,
        copy_on_open=False,
    )
    async def run(ctx: Any, inp: EditCycleInput) -> ApplyOutput:
        read = await ctx.block(
            read_state, ReadInput(model=inp.model.name, previous=None, adapter="etabs-mcp")
        )
        state = _state(read, "etabs-mcp")
        check = await ctx.calc(
            "harness.change_set_check",
            {
                "change_set": answered_ref,
                "frames": state.frames,
                "areas": state.areas,
                "sections": state.sections,
                "restraints": state.restraints,
                "names": names_ref,
                "diff": read.diff,
                "basis": ctx.basis.record_ref(),
            },
        )
        kept = ChangeSetOutput(answered=answered_ref, draft=draft, check=check.ref)
        return await ctx.block(
            apply_change_set,
            ApplyInput(
                model=inp.model.name, state=state, diff=read.diff, change_set=kept, adapter="etabs-mcp"
            ),
        )

    async def scenario() -> None:
        launcher = platform_launcher(platform_inspector())
        async with ServerManager(config, stand.run_dir, launcher=launcher) as manager:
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
            inspector.seed(FAKE_HOST_PID, "t1")
            await host_port.ensure_launched()
            await host_port.open_original(stand.original.name)
            tool_port = _wired_port(stand, manager, config, host_port, tmp_path)
            stand.run_id = f"run_{stand.ids.new_ulid()}"
            ports = SimpleNamespace(tool_port=tool_port, host_port=host_port)
            engine = stand.engine(ports, run)
            outcome = await engine.start(stand.request(workflow="etabs_cycle_edits_test"))
            for _ in range(6):
                if outcome.status is RunStatus.COMPLETED:
                    break
                assert outcome.status is RunStatus.PAUSED, outcome
                [pending] = outcome.pending
                shown = stand.shown(pending)
                assert isinstance(shown, ApprovalRequest), shown
                stand.approvals.script(shown.request_id, stand.approve(shown))
                outcome = await engine.resume(outcome.run_id)
            assert outcome.status is RunStatus.COMPLETED, outcome
            assert outcome.output is not None
            tools = [s.name for s in stand.steps("tool")]
            assert tools == [
                "etabs_read_model_state",
                "etabs_read_model_state",
                "etabs_save_model",
                "etabs_assign_frame_sections",
                "etabs_read_model_state",
                "etabs_save_model",
            ]
            assert all(not name.startswith("csi_") for name in tools)
            assert outcome.output.route == "done"
            assert outcome.output.readback is not None
            readback = stand.store.payload(outcome.output.readback.ref)
            assert readback["status"] == "PASS"

    anyio.run(scenario)


def test_save_and_restore_through_port(tmp_path: Path) -> None:
    """AC26: the cycle's save steps reach the HostPort save through the port-served `etabs_save_model`
    and the restore reaches the HostPort restore through the port-served revision open."""
    from types import SimpleNamespace
    from typing import Any

    import anyio

    from eng_harness.adapters._identity import IdentityStore
    from eng_harness.adapters.etabs_mcp._session_ops import EtabsHostPort
    from eng_harness.block import workflow
    from eng_harness.engine import RunStatus
    from eng_harness.servers import ServerManager
    from eng_harness.servers._hostlock import HostLocks
    from eng_harness.servers._platform import platform_inspector, platform_launcher
    from eng_harness.servers._procinfo import ProcessIdentity
    from eng_harness.workflows import model_edit_cycle
    from eng_harness.workflows.model_edit_cycle import BASIS_FIELDS, EditCycleInput
    from eng_harness.workflows.model_edit_cycle._cycle import (
        ApplyInput,
        ApplyOutput,
        ReadInput,
        _state,
        _TOOL_NAMES,
        apply_change_set,
        read_state,
    )
    from workflow.adapters.test_etabs_session_ops import FAKE_HOST_PID, EtabsInspector, _etabs_config

    from .conftest import _warm_coverage_multiline_maps, build_stand
    from eng_harness.rules import edit_cycle as edit_rules
    from eng_contract.store import ModelStateStore

    _warm_coverage_multiline_maps(Path(model_edit_cycle.__file__).resolve().parent, Path(edit_rules.__file__).resolve())
    stand = _etabs_stand(tmp_path)
    config = _etabs_config(
        stand.control,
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
        name="etabs_cycle_save_restore_test",
        version=1,
        description="Saves a revision and restores it through the port-served session tools.",
        min_server_builds={},
        always_ask=(),
        basis_fields=BASIS_FIELDS,
        copy_on_open=False,
    )
    async def run(ctx: Any, inp: EditCycleInput) -> ApplyOutput:
        read = await ctx.block(
            read_state, ReadInput(model=inp.model.name, previous=None, adapter="etabs-mcp")
        )
        state = _state(read, "etabs-mcp")
        applied = await ctx.block(
            apply_change_set,
            ApplyInput(model=inp.model.name, state=state, diff=read.diff, change_set=None, adapter="etabs-mcp"),
        )
        assert applied.snapshot is not None
        await ctx.tool(
            _TOOL_NAMES["etabs-mcp"]["open_revision"],
            {"model": inp.model.name, "revision": applied.snapshot},
        )
        return applied

    async def scenario() -> None:
        launcher = platform_launcher(platform_inspector())
        async with ServerManager(config, stand.run_dir, launcher=launcher) as manager:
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
            inspector.seed(FAKE_HOST_PID, "t1")
            await host_port.ensure_launched()
            await host_port.open_original(stand.original.name)
            tool_port = _wired_port(stand, manager, config, host_port, tmp_path)
            stand.run_id = f"run_{stand.ids.new_ulid()}"
            ports = SimpleNamespace(tool_port=tool_port, host_port=host_port)
            engine = stand.engine(ports, run)
            outcome = await engine.start(stand.request(workflow="etabs_cycle_save_restore_test"))
            assert outcome.status is RunStatus.COMPLETED, outcome
            assert outcome.output is not None
            tools = [s.name for s in stand.steps("tool")]
            assert tools == [
                "etabs_read_model_state",
                "etabs_save_model",
                "etabs_save_model",
                "etabs_open_model",
            ]
            assert all(not name.startswith("csi_") for name in tools)
            assert outcome.output.route == "done"
            assert outcome.output.snapshot == "original.rev001"

    anyio.run(scenario)
