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
from eng_harness.workflows.model_edit_cycle._cycle import ApplyOutput, ReadInput, ReadOutput, read_state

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
    seed["model_open"] = False  # launch + open: the harness launches the instance and opens the model below
    stand.control.write_text(json.dumps({"faults": [], "attached": False, "seed": seed}), encoding="utf-8")
    return stand


def _check_reader(identity: Any, ids: Any, call: Any, store: Any, clock: Any) -> Any:
    """The T3 protocol reader with the T4 check mapping (the T7 `_CycleReader` pattern): the engine
    runs `check_model` after a save, and the default reader refuses it."""
    from eng_harness.adapters.etabs_mcp._session_ops import _StatusModelReader

    class _Reader(_StatusModelReader):
        def __init__(self) -> None:
            super().__init__(identity, ids)
            self._call, self._store, self._clock = call, store, clock

        async def check_model(self, model_key: str, path: Any, status: Any) -> Any:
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

    return _Reader()


def _host_call(manager: Any, ids: Any) -> Any:
    """The state reader's session side: the raw reply dump with the etabs failure envelope raised."""

    async def call(tool_name: str, arguments: Any, effect: Any) -> Any:
        from eng_harness.adapters.etabs_mcp._errors import EtabsErrorMapper, parse_etabs_error_reply
        from eng_harness.adapters.etabs_mcp._tools import _raised
        from eng_harness.errors import ToolFailed

        try:
            result = await manager.call("etabs_mcp", "main", tool_name, arguments, effect)
        except ToolFailed as error:
            raise _raised(error.detail) from error
        dumped = result.model_dump(mode="json", by_alias=True, exclude_none=True)
        if (failure := parse_etabs_error_reply(dumped)) is not None:
            raise _raised(EtabsErrorMapper(ids).map(failure, effect=effect, tool=tool_name, op_id=""))
        return dumped

    return call


def _live_binder(identity: Any, host_port: Any, default: str) -> Any:
    """The bound instance with the harness identity's live model id and revision (a fixed stub
    revision breaks the resume host-state check: the journal would name a revision the host never
    had). The file comes from the host port, so working copies resolve too."""
    from eng_contract.envelope import HostInfo

    from eng_harness.adapters._args import HostTarget
    from eng_harness.adapters._toolport import Binding

    class _LiveBinder:
        async def binding(self, host_key: str, model: str | None, descriptor: Any) -> Any:
            resolved = identity.resolve(host_port.model_files(model or default)[0])
            return Binding(
                target=HostTarget(product="ETABS", pid=4242),
                host=HostInfo(
                    program="ETABS",
                    version="22.0.0",
                    model_id=resolved.model_id,
                    model_revision=resolved.revision,
                ),
                owned=True,
            )

        def revision(self, model_id: str) -> Any:
            return None

    return _LiveBinder()


def _wired_port(stand: Any, manager: Any, config: Any, host_port: Any, binder: Any) -> Any:
    """The real `EtabsToolPort` with the session saves and revision opens delegated to the real
    host port, recording this run's snapshots beside the run (imports fail the test, not collection)."""
    from functools import partial

    from eng_harness.adapters._ledger import WriteLedger
    from eng_harness.adapters.etabs_mcp._errors import EtabsErrorMapper
    from eng_harness.adapters.etabs_mcp._reconcile import EtabsReconciler
    from eng_harness.adapters.etabs_mcp._tools import EtabsToolPort
    from eng_harness.ports import ServerCheck
    from workflow.adapters.test_etabs_edits import _Recorder

    recorder = _Recorder(manager)
    return EtabsToolPort(
        binder=binder,
        config=config,
        server="etabs_mcp",
        caller=recorder,
        store=stand.store,
        ledger=WriteLedger(stand.run_dir),
        clock=stand.clock,
        ids=stand.ids,
        check=ServerCheck(
            server="etabs_mcp",
            build="test-build",
            min_build="",
            fingerprint="d" * 64,
            expected_fingerprint="d" * 64,
            ok=True,
            reason=None,
        ),
        errors=EtabsErrorMapper(stand.ids),
        reconciler=EtabsReconciler(),
        saver=partial(host_port.save, role="cycle"),
        restorer=host_port.restore,
    )


def test_edits_through_etabs_tools(tmp_path: Path) -> None:
    """AC26: the edit cycle applies an accepted change set on a .EDB run through the §4.6 `etabs_*`
    tools with etabs-shaped arguments: no `csi_*` name is called and no call answers `INVALID_ARGUMENT`."""
    from types import SimpleNamespace

    import anyio
    from eng_contract.envelope import Provenance
    from eng_contract.refs import Ref
    from eng_contract.store import ModelStateStore

    from eng_harness.adapters._identity import IdentityStore
    from eng_harness.adapters.etabs_mcp._session_ops import EtabsHostPort, etabs_build_expectation
    from eng_harness.block import workflow
    from eng_harness.engine import PermissionMode, RunStatus
    from eng_harness.ports import ApprovalRequest, InputRequest
    from eng_harness.rules import edit_cycle as edit_rules
    from eng_harness.servers import ServerManager
    from eng_harness.servers._hostlock import HostLocks
    from eng_harness.servers._platform import platform_inspector, platform_launcher
    from eng_harness.servers._procinfo import ProcessIdentity
    from eng_harness.workflows import model_edit_cycle
    from eng_harness.workflows.model_edit_cycle import BASIS_FIELDS
    from eng_harness.workflows.model_edit_cycle._change_set import ChangeSetDraft
    from eng_harness.workflows.model_edit_cycle._cycle import (
        ApplyInput,
        ChangeSetOutput,
        ReadInput,
        apply_change_set,
        read_state,
    )
    from workflow.adapters.test_etabs_session_ops import FAKE_HOST_PID, EtabsInspector, _etabs_config

    from .conftest import _warm_coverage_multiline_maps

    _warm_coverage_multiline_maps(Path(model_edit_cycle.__file__).resolve().parent, Path(edit_rules.__file__).resolve())
    stand = _etabs_stand(tmp_path)
    server_ws = tmp_path / "srvws"
    config = _etabs_config(
        stand.control,
        "--toolsets",
        "core,read,results,file,define,edit,loads,analysis,tables,host_design",
        "--host-mode",
        "launch",
        "--workspace",
        str(server_ws),
    )
    inspector = EtabsInspector()
    engine_identity = ProcessIdentity(os.getpid(), "t0", "python")

    producer = Provenance(
        tool="test/etabs-cycle",
        tool_version="1",
        inputs={},
        started_at=stand.clock.now(),
        duration_ms=0,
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
        read = await ctx.block(read_state, ReadInput(model=inp.model.name, previous=None, adapter="etabs-mcp"))
        check = await ctx.calc(
            "harness.change_set_check",
            {
                "change_set": answered_ref,
                "frames": read.state.frames,
                "areas": read.state.areas,
                "restraints": read.state.restraints,
                "names": names_ref,
                "diff": read.diff,
                "basis": ctx.basis.record_ref(),
            },
        )
        kept = ChangeSetOutput(answered=answered_ref, draft=draft, check=check.ref)
        applied: ApplyOutput = await ctx.block(
            apply_change_set,
            ApplyInput(model=inp.model.name, state=read.state, diff=read.diff, change_set=kept, adapter="etabs-mcp"),
        )
        return applied

    async def scenario() -> None:
        from workflow.adapters.test_etabs_session_ops import _server_pid, _StartSpy, _write_record

        server_ws = tmp_path / "srvws"
        launcher = _StartSpy(platform_launcher(platform_inspector()))
        async with ServerManager(
            config, stand.run_dir, launcher=launcher, check={"etabs_mcp": etabs_build_expectation()}
        ) as manager:
            identity = IdentityStore(
                workspace=stand.workspace,
                states=ModelStateStore(stand.workspace, stand.clock),
                ids=stand.ids,
            )
            host_port = EtabsHostPort(
                identity=identity,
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
                reader=_check_reader(identity, stand.ids, _host_call(manager, stand.ids), stand.store, stand.clock),
            )
            # Launch mode: the run drives its own instance, so the engine's working copy, the
            # in-place saves and the revision restore each open freely (attach mode refuses a
            # second open with `host_owned`, spec 0016 §4.8).
            _write_record(server_ws, await _server_pid(manager, launcher))
            inspector.seed(FAKE_HOST_PID, "t1")
            await host_port.ensure_launched()
            await host_port.open_original(stand.original.name)
            tool_port = _wired_port(
                stand,
                manager,
                config,
                host_port,
                _live_binder(identity, host_port, stand.original.name),
            )
            stand.run_id = f"run_{stand.ids.new_ulid()}"
            ports = SimpleNamespace(tool_port=tool_port, host_port=host_port)
            engine = stand.engine(ports, run)
            outcome = await engine.start(
                stand.request(workflow="etabs_cycle_edits_test", mode=PermissionMode.AUTONOMOUS_LOGGED)
            )
            for _ in range(8):
                if outcome.status is RunStatus.COMPLETED:
                    break
                assert outcome.status is RunStatus.PAUSED, outcome
                [pending] = outcome.pending
                shown = stand.shown(pending)
                if isinstance(shown, ApprovalRequest):
                    stand.approvals.script(shown.request_id, stand.approve(shown))
                else:
                    assert isinstance(shown, InputRequest), shown
                    stand.inputs.script(shown.request_id, stand.choose(shown, "continue"))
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

    import anyio
    from eng_contract.envelope import Provenance
    from eng_contract.refs import Ref
    from eng_contract.store import ModelStateStore

    from eng_harness.adapters._identity import IdentityStore
    from eng_harness.adapters.etabs_mcp._session_ops import EtabsHostPort, etabs_build_expectation
    from eng_harness.block import workflow
    from eng_harness.engine import PermissionMode, RunStatus
    from eng_harness.ports import ApprovalRequest, InputRequest
    from eng_harness.rules import edit_cycle as edit_rules
    from eng_harness.servers import ServerManager
    from eng_harness.servers._hostlock import HostLocks
    from eng_harness.servers._platform import platform_inspector, platform_launcher
    from eng_harness.servers._procinfo import ProcessIdentity
    from eng_harness.workflows import model_edit_cycle
    from eng_harness.workflows.model_edit_cycle import BASIS_FIELDS
    from eng_harness.workflows.model_edit_cycle._change_set import ChangeSetDraft
    from eng_harness.workflows.model_edit_cycle._cycle import (
        ApplyInput,
        ChangeSetOutput,
        ReadInput,
        Route,
        apply_change_set,
        read_state,
    )
    from workflow.adapters.test_etabs_session_ops import FAKE_HOST_PID, EtabsInspector, _etabs_config

    from .conftest import _warm_coverage_multiline_maps

    _warm_coverage_multiline_maps(Path(model_edit_cycle.__file__).resolve().parent, Path(edit_rules.__file__).resolve())
    stand = _etabs_stand(tmp_path)
    server_ws = tmp_path / "srvws"
    config = _etabs_config(
        stand.control,
        "--toolsets",
        "core,read,results,file,define,edit,loads,analysis,tables,host_design",
        "--host-mode",
        "launch",
        "--workspace",
        str(server_ws),
    )
    inspector = EtabsInspector()
    engine_identity = ProcessIdentity(os.getpid(), "t0", "python")

    producer = Provenance(
        tool="test/etabs-cycle",
        tool_version="1",
        inputs={},
        started_at=stand.clock.now(),
        duration_ms=0,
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
        name="etabs_cycle_save_restore_test",
        version=1,
        description="Saves a revision and restores it through the port-served session tools.",
        min_server_builds={},
        always_ask=(),
        basis_fields=BASIS_FIELDS,
        copy_on_open=False,
    )
    async def run(ctx: Any, inp: EditCycleInput) -> ApplyOutput:
        read = await ctx.block(read_state, ReadInput(model=inp.model.name, previous=None, adapter="etabs-mcp"))
        check = await ctx.calc(
            "harness.change_set_check",
            {
                "change_set": answered_ref,
                "frames": read.state.frames,
                "areas": read.state.areas,
                "restraints": read.state.restraints,
                "names": names_ref,
                "diff": read.diff,
                "basis": ctx.basis.record_ref(),
            },
        )
        kept = ChangeSetOutput(answered=answered_ref, draft=draft, check=check.ref)
        applied: ApplyOutput = await ctx.block(
            apply_change_set,
            ApplyInput(model=inp.model.name, state=read.state, diff=read.diff, change_set=kept, adapter="etabs-mcp"),
        )
        return applied

    async def scenario() -> None:
        from workflow.adapters.test_etabs_session_ops import _server_pid, _StartSpy, _write_record

        server_ws = tmp_path / "srvws"
        launcher = _StartSpy(platform_launcher(platform_inspector()))
        async with ServerManager(
            config, stand.run_dir, launcher=launcher, check={"etabs_mcp": etabs_build_expectation()}
        ) as manager:
            identity = IdentityStore(
                workspace=stand.workspace,
                states=ModelStateStore(stand.workspace, stand.clock),
                ids=stand.ids,
            )
            host_port = EtabsHostPort(
                identity=identity,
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
                reader=_check_reader(identity, stand.ids, _host_call(manager, stand.ids), stand.store, stand.clock),
            )
            # Launch mode: the run drives its own instance, so the in-place saves and the
            # revision restore each open freely (attach mode refuses a second open with
            # `host_owned`, spec 0016 §4.8).
            _write_record(server_ws, await _server_pid(manager, launcher))
            inspector.seed(FAKE_HOST_PID, "t1")
            await host_port.ensure_launched()
            await host_port.open_original(stand.original.name)
            tool_port = _wired_port(
                stand,
                manager,
                config,
                host_port,
                _live_binder(identity, host_port, stand.original.name),
            )
            inner = tool_port.call
            changed: list[bool] = []

            async def after_write(tool: str, *args: Any, **kwargs: Any) -> Any:
                """The engineer's hand edit after the accepted write: F1 takes another section.

                Straight at the fake, like the CSI hand edit of the fake's control file: it
                bypasses the port, so no model key is needed and nothing is journaled.
                """
                from eng_harness.servers import CallEffect

                result = await inner(tool, *args, **kwargs)
                if tool == "etabs_assign_frame_sections" and not changed:
                    changed.append(True)
                    await manager.call(
                        "etabs_mcp",
                        "main",
                        "etabs_assign_frame_sections",
                        {"items": [{"name": "F1", "section": "W310"}], "op_id": stand.ids.new_ulid()},
                        CallEffect.WRITE,
                    )
                return result

            tool_port.call = after_write
            stand.run_id = f"run_{stand.ids.new_ulid()}"
            ports = SimpleNamespace(tool_port=tool_port, host_port=host_port)
            engine = stand.engine(ports, run)
            outcome = await engine.start(
                stand.request(workflow="etabs_cycle_save_restore_test", mode=PermissionMode.AUTONOMOUS_LOGGED)
            )
            for _ in range(8):
                if outcome.status is RunStatus.COMPLETED:
                    break
                assert outcome.status is RunStatus.PAUSED, outcome
                [pending] = outcome.pending
                shown = stand.shown(pending)
                if isinstance(shown, ApprovalRequest):
                    stand.approvals.script(shown.request_id, stand.approve(shown))
                else:
                    assert isinstance(shown, InputRequest), shown
                    stand.inputs.script(shown.request_id, stand.choose(shown, "restore_previous"))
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
                "etabs_open_model",
            ]
            assert all(not name.startswith("csi_") for name in tools)
            assert outcome.output.route == Route.RESTORED
            assert outcome.output.snapshot == "original.rev001"
            restored = [s for s in stand.steps("tool") if s.name == "etabs_open_model"]
            assert len(restored) == 1
            assert (restored[0].args or {})["revision"] == "original.rev001"

    anyio.run(scenario)


def _bare_port(tmp_path: Path, saver: Any = None, restorer: Any = None) -> Any:
    """An in-process `EtabsToolPort` (no server process): the session tools delegate to the given
    saver and restorer. Imports fail the test and not the collection."""
    from eng_contract.ids import FixedClock, SeededIdSource
    from eng_contract.store import LocationClass, ResultStore, Workspace

    from eng_harness._kinds import HARNESS_KINDS
    from eng_harness.adapters._ledger import WriteLedger
    from eng_harness.adapters.etabs_mcp._errors import EtabsErrorMapper
    from eng_harness.adapters.etabs_mcp._reconcile import EtabsReconciler
    from eng_harness.adapters.etabs_mcp._tools import EtabsToolPort
    from eng_harness.ports import ServerCheck
    from workflow.adapters.test_etabs_edits import _Binder
    from workflow.adapters.test_etabs_session_ops import _etabs_config

    class _NoHost:
        """A caller that refuses every host call (the session tools never reach the host)."""

        async def call(self, server: str, role: str, tool: str, arguments: Any, effect: Any) -> Any:
            raise AssertionError("no host call in this test")

    run_dir = tmp_path / "run"
    run_dir.mkdir(parents=True, exist_ok=True)
    workspace = Workspace(root=tmp_path / "workspace", classification=LocationClass.LOCAL)
    clock = FixedClock(1_700_000_000_000, 1)
    ids = SeededIdSource(b"b733-port", clock)
    store = ResultStore(workspace, HARNESS_KINDS, ids, clock)
    control = tmp_path / "control.json"
    config = _etabs_config(control, "--toolsets", "core,read", "--host-mode", "attach", "--host-instance", "4242")
    return EtabsToolPort(
        binder=_Binder(),
        config=config,
        server="etabs_mcp",
        caller=_NoHost(),
        store=store,
        ledger=WriteLedger(run_dir),
        clock=clock,
        ids=ids,
        check=ServerCheck(
            server="etabs_mcp",
            build="test-build",
            min_build="",
            fingerprint="d" * 64,
            expected_fingerprint="d" * 64,
            ok=True,
            reason=None,
        ),
        errors=EtabsErrorMapper(ids),
        reconciler=EtabsReconciler(),
        saver=saver,
        restorer=restorer,
    )


def _saved_model(name: str = "m.EDB") -> Any:
    """A `SavedModel` the stub HostPort save returns."""
    from eng_harness.ports import SavedModel

    return SavedModel(
        model_id="mdl_01ARZ3NDEKTSV4RRFFQ69G5FAV",
        revision=3,
        fingerprint="f" * 64,
        file_sha256="a" * 64,
        file_name=name,
    )


def test_save_records_snapshot_and_restores(tmp_path: Path) -> None:
    """AC26 (port level): the revision save records a snapshot with `saved_file`, the plain save
    does not, and the revision open restores the recorded snapshot through the HostPort restore."""
    import asyncio

    from eng_contract.envelope import SuccessEnvelope

    saved_keys: list[str] = []
    restored: list[tuple[str, Any]] = []

    async def saver(key: str) -> Any:
        saved_keys.append(key)
        return _saved_model()

    async def restorer(key: str, saved: Any) -> Any:
        from eng_harness.ports import HostInstance

        restored.append((key, saved))
        return HostInstance(instance_id="i1", pid=4242, process_started_at="2026-01-01T00:00:00.000Z", program="ETABS")

    async def scenario() -> None:
        port = _bare_port(tmp_path, saver=saver, restorer=restorer)
        revision = await port.call("etabs_save_model", {"model": "m", "as_new_revision": True}, op_id="op-1", model="m")
        assert isinstance(revision, SuccessEnvelope), revision
        assert revision.summary == {"saved_file": {"name": "m.rev001", "sha256": "a" * 64}}, revision.summary
        assert saved_keys == ["m"], saved_keys
        plain = await port.call("etabs_save_model", {"model": "m"}, op_id="op-2", model="m")
        assert isinstance(plain, SuccessEnvelope), plain
        assert plain.summary == {}, plain.summary
        opened = await port.call("etabs_open_model", {"model": "m", "revision": "m.rev001"}, op_id="op-3", model="m")
        assert isinstance(opened, SuccessEnvelope), opened
        assert opened.summary == {"saved_file": {"name": "m.rev001", "sha256": "a" * 64}}, opened.summary
        assert len(restored) == 1, restored
        assert restored[0][0] == "m", restored
        assert restored[0][1].file_sha256 == "a" * 64, restored

    asyncio.run(scenario())


def test_open_unknown_revision_is_not_found(tmp_path: Path) -> None:
    """AC26 (port level): a revision no save of this run made is `NOT_FOUND`."""
    import asyncio

    from eng_contract.envelope import SuccessEnvelope
    from eng_contract.errors import ErrorCode

    async def scenario() -> None:
        async def restorer(key: str, saved: Any) -> Any:
            raise AssertionError("the unknown revision restores nothing")

        port = _bare_port(tmp_path, restorer=restorer)
        reply = await port.call("etabs_open_model", {"model": "m", "revision": "m.rev009"}, op_id="op-1", model="m")
        assert not isinstance(reply, SuccessEnvelope), reply
        assert reply.error.code is ErrorCode.NOT_FOUND, reply

    asyncio.run(scenario())


def test_unwired_session_tools_are_internal(tmp_path: Path) -> None:
    """AC26 (port level): without host wiring the save and the revision open are `INTERNAL`."""
    import asyncio

    from eng_contract.envelope import SuccessEnvelope
    from eng_contract.errors import ErrorCode

    async def scenario() -> None:
        port = _bare_port(tmp_path)
        for tool, args in (
            ("etabs_save_model", {"model": "m"}),
            ("etabs_open_model", {"model": "m", "revision": "m.rev001"}),
        ):
            reply = await port.call(tool, args, op_id="op-1", model="m")
            assert not isinstance(reply, SuccessEnvelope), reply
            assert reply.error.code is ErrorCode.INTERNAL, reply

    asyncio.run(scenario())


def test_save_with_mismatched_model_is_invalid_argument(tmp_path: Path) -> None:
    """AC26 (port level): the bound model and the call's model key must agree."""
    import asyncio

    from eng_contract.envelope import SuccessEnvelope
    from eng_contract.errors import ErrorCode

    async def scenario() -> None:
        async def saver(key: str) -> Any:
            raise AssertionError("the mismatched save sends nothing")

        port = _bare_port(tmp_path, saver=saver)
        reply = await port.call("etabs_save_model", {"model": "other"}, op_id="op-1", model="m")
        assert not isinstance(reply, SuccessEnvelope), reply
        assert reply.error.code is ErrorCode.INVALID_ARGUMENT, reply

    asyncio.run(scenario())


def test_session_tools_are_not_reconciled(tmp_path: Path) -> None:
    """AC26 (port level): saves and restores are not reconciled; the engineer decides."""
    import asyncio

    import pytest
    from eng_contract.errors import ContractError, ErrorCode

    async def scenario() -> None:
        port = _bare_port(tmp_path)
        assert port.supports_reconcile("etabs_save_model") is False
        assert port.supports_reconcile("etabs_open_model") is False
        assert port.supports_reconcile("etabs_assign_frame_sections") is True
        for tool in ("etabs_save_model", "etabs_open_model"):
            with pytest.raises(ContractError) as invalid:
                await port.reconcile(tool, {"model": "m"}, "op-1")
            assert invalid.value.detail.code is ErrorCode.INVALID_ARGUMENT

    asyncio.run(scenario())
