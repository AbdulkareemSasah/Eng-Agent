"""The spawned crash worker of the Revit resume matrix: run the engine to its cut and end itself.

Test double; never shipped. Windows has no `fork`, so the worker is a `spawn` target under its
runtime name (`replay._revit_worker`, found through the `tests` folder on the inherited path):
it rebuilds the rig over the folder the parent seeded, takes the parent's clock and id source
state, and runs the same `_run` the matrix drives in-process for the resume.
"""

import os
import traceback
from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.refs import parse_ref
from eng_contract.store import LocationClass, ResultStore, Workspace
from fakes.ports import FakeApprovalPort, FakeCalcPort, FakeInputPort
from workflow.adapters import _revit_edit_helpers as fake
from workflow.adapters.test_revit_toolport import _DUPLICATE, _SET, _Rig
from workflows.chain import Step, chain

from eng_harness._kinds import HARNESS_KINDS
from eng_harness.adapters import _RevitRunHostPort, _RevitRunToolPort, build_ports
from eng_harness.basis import StoreBasisPort
from eng_harness.block import Registry
from eng_harness.engine import Engine, EnginePorts, EngineSettings, RunRequest, RunStatus
from eng_harness.ports import ApprovalAnswer, ApprovalRequest, HostLease, RunClass
from eng_harness.servers import ServersConfig

_CRASHED = 71


class _Approve(FakeApprovalPort):
    async def present(self, request: ApprovalRequest) -> None:
        await super().present(request)
        self.script(request.request_id, ApprovalAnswer(
            request_id=request.request_id, shown_sha256=request.shown_sha256, decision="approve", by="engineer:test"
        ))  # fmt: skip


async def _run(
    rig: _Rig, config: ServersConfig, request: RunRequest, steps: list[Step], cut: str | None, before: bool
) -> tuple[RunStatus, list[str]]:
    workspace = Workspace(root=rig.root / "ws", classification=LocationClass.LOCAL)
    assert request.run_id is not None
    run_dir = workspace.root / "runs" / request.run_id  # created by the engine: a start refuses an existing folder
    ports = build_ports(
        config, workspace, rig.store, run_dir, rig.clock, rig.ids,
        files={"m": rig.original}, lock_dir=rig.root / "locks", launcher=fake.RecordingLauncher(),
    )  # fmt: skip
    send = ports.servers.call
    call = ports.tool_port.call
    tool_port = ports.tool_port
    host_port = ports.host_port
    assert isinstance(tool_port, _RevitRunToolPort)
    assert isinstance(host_port, _RevitRunHostPort)
    acquire = host_port.acquire
    reconcile = tool_port.reconcile
    inputs = FakeInputPort()

    async def acquire_with_working_copy(host_key: str) -> HostLease:
        lease = await acquire(host_key)
        try:
            # In approve_each_write, the fixture supplies the working copy once the run exists and owns the host.
            assert run_dir.is_dir()
            assert await host_port.working_copy("m", run_dir / "copies") == "m@copy"
        except BaseException:
            await host_port.release(lease)
            raise
        return lease

    async def reconcile_and_check(tool: str, args: Any, op_id: str) -> Any:
        entry = tool_port._revit_ledger.find(op_id)
        assert entry is not None
        assert entry.pre_image_ref is not None
        record_id, _ = parse_ref(entry.pre_image_ref)
        original = rig.store.get(record_id).producer.host
        assert original is not None
        before = host_port.revision(original.model_id)
        result = await reconcile(tool, args, op_id)
        after = host_port.revision(original.model_id)
        if result.outcome == "applied":
            assert after == original.model_revision + 1
        else:
            assert after == before == original.model_revision
        return result

    async def dispatch(server: str, role: str, tool: str, *args: Any, **kwargs: Any) -> Any:
        if tool in {_SET, _DUPLICATE}:
            if before and tool == cut:
                os._exit(_CRASHED)
            with (rig.root / "dispatches").open("a", encoding="utf-8") as log:
                log.write(tool + "\n")
        return await send(server, role, tool, *args, **kwargs)

    async def call_then_cut(tool: str, *args: Any, **kwargs: Any) -> Any:
        result = await call(tool, *args, **kwargs)
        if tool == cut:
            os._exit(_CRASHED)
        return result

    patch = pytest.MonkeyPatch()
    patch.setattr(ports.servers, "call", dispatch)
    patch.setattr(ports.tool_port, "call", call_then_cut)
    patch.setattr(tool_port, "reconcile", reconcile_and_check)
    if cut is not None:
        patch.setattr(host_port, "acquire", acquire_with_working_copy)
    engine = Engine(
        workspace, Registry([chain(steps)]),
        EnginePorts(ports.tool_port, ports.host_port, FakeCalcPort(RunClass.TRIAL, []),
                    StoreBasisPort(rig.store), _Approve(), inputs),
        rig.store, EngineSettings(), rig.clock, rig.ids,
    )  # fmt: skip
    try:
        async with ports:
            if cut is not None:
                assert not run_dir.exists()
                result = await engine.start(request)
                raise AssertionError(f"engine stopped before the cut at {cut}: {result}")
            result = await engine.resume(request.run_id)
    except BaseException:
        # The spawned engine's failure reaches the parent's assertion message through this file.
        (rig.root / "child-error.txt").write_text(traceback.format_exc(), encoding="utf-8")
        raise
    finally:
        patch.undo()
    return result.status, [item.kind for item in inputs.presented]


def crash_child(
    root: Path,
    faults: list[dict[str, Any]],
    clock: FixedClock,
    ids: SeededIdSource,
    request: RunRequest,
    steps: list[Step],
    cut: str,
    before: bool,
) -> None:
    """Spawn entry point: rebuild the rig over the persisted folder, then run the engine to the cut.

    Rebuilding writes the control file with no faults; restoring the parent's faults right after
    (the same `revit_config` call the parent made) re-arms the selected fault before the cut.
    """
    from workflow.adapters.test_revit_toolport import _short_write_timeout

    rig = _Rig(root)
    rig.clock, rig.ids = clock, ids
    workspace = Workspace(root=root / "ws", classification=LocationClass.LOCAL)
    rig.store = ResultStore(workspace, HARNESS_KINDS, ids, clock)
    config = _short_write_timeout(fake.revit_config(root, rig.control, faults=faults), 8)
    anyio.run(_run, rig, config, request, steps, cut, before)
