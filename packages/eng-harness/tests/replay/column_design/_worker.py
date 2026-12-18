"""Crash workers and resumes of the column workflows (plan 0013 T15; spec 0013 AC29).

A worker process runs one column workflow over its fake stand and ends itself with `os._exit` when
the journal event at the target sequence is committed (the seq-based `CrashSink` of the generic
crash matrix, `tests/replay/_worker.py`). The parent process then resumes the same run folder with
a new engine generation (fresh ids and clock, as a new process would draw), the fake's persisted
state and a fresh scripted engineer. The design run is the steel-only review-only scenario (no
ETABS write to repeat); the Revit run persists its in-process stand host's model state into a
snapshot file at the crash, which the resume loads before continuing.
"""

import asyncio
import dataclasses
import json
import os
from pathlib import Path
from typing import Any, cast

from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.refs import parse_ref
from eng_contract.store import LocationClass, ResultStore, Workspace
from workflow.column_design import _revit_stand
from workflow.column_design.conftest import ColumnStand, _EtabsPorts, run_columns
from workflow.edit_cycle.conftest import VALUES, build_stand

from eng_harness._kinds import HARNESS_KINDS
from eng_harness.engine import RunOutcome, RunStatus
from eng_harness.journal import JournalReader
from eng_harness.journal import _events as ev
from eng_harness.ports import (
    ApprovalAnswer,
    ApprovalRequest,
    HostInstance,
    HostModelState,
    InputAnswer,
    InputRequest,
    SavedModel,
    UnitsState,
)
from replay._worker import CRASH_EXIT, Crash, CrashSink

HOUR_MS = 3_600_000
SNAPSHOT = "revit-host.json"
OUTCOME = "outcome.json"


def _column_stand(root: Path) -> ColumnStand:
    """A ColumnStand built exactly as the workflow conftest's `column_stand` fixture builds it."""
    return ColumnStand(
        **vars(
            build_stand(
                root,
                values={
                    **VALUES,
                    "materials.concrete_fc_MPa": (30.0, "MPa"),
                    "materials.rebar_fy_MPa": (420.0, "MPa"),
                    "columns.effective_length_factor_ratio": (1.0, "1"),
                    "modeling.section_increment_mm": (50.0, "mm"),
                    "modeling.section_rounding": ("up", None),
                    "attempts.column_inputs": (2, None),
                    "attempts.cycles": (6, None),
                },
            )
        )
    )


def _fresh_generation(root: Path) -> tuple[FixedClock, SeededIdSource, ResultStore, Workspace]:
    """The ids, clock, store and workspace of a resume generation over the existing run folder."""
    workspace = Workspace(root=root / "workspace", classification=LocationClass.LOCAL)
    clock = FixedClock(1_700_000_000_000 + HOUR_MS, 1)
    ids = SeededIdSource(b"column-resume-" + root.name.encode(), clock)
    return clock, ids, ResultStore(workspace, HARNESS_KINDS, ids, clock), workspace


def _header(root: Path, workspace: Workspace) -> tuple[str, ev.RunHeader]:
    """The run id and header of the run folder (a rebuilt stand must not reseed its fake)."""
    run_dir = next((workspace.root / "runs").glob("run_*"))
    reader = JournalReader(run_dir)
    try:
        return run_dir.name, reader.header()
    finally:
        reader.close()


def _existing_design_stand(root: Path) -> ColumnStand:
    """A ColumnStand over the dead worker's folder: same store files, fresh generation, no reseeding."""
    clock, ids, store, workspace = _fresh_generation(root)
    run_id, header = _header(root, workspace)
    return ColumnStand(
        root=root,
        control=root / "control.json",
        workspace=workspace,
        store=store,
        clock=clock,
        ids=ids,
        basis_ref=header.basis_ref,
        original=root / "original.EDB",
        run_id=run_id,
    )


def _existing_revit_stand(root: Path) -> _revit_stand.Stand:
    """A Revit stand over the dead worker's folder, its host snapshot loaded by the caller."""
    clock, ids, store, workspace = _fresh_generation(root)
    run_id, header = _header(root, workspace)
    host = _revit_stand.RevitStandHost(store, clock, ids, etabs=_revit_stand.etabs_parts())
    host.add_model(_revit_stand.ETABS_NAME, "etabs")
    host.add_model(_revit_stand.REVIT_NAME, "revit")
    stored = store.payload(parse_ref(header.input_ref)[0])
    value = stored.get("value")
    inputs: dict[str, Any] = value if isinstance(value, dict) else {}

    def ref_of(key: str) -> str:
        body = inputs.get(key)
        ref = body.get("$ref") if isinstance(body, dict) else body
        return parse_ref(ref if isinstance(ref, str) else "")[0]

    return _revit_stand.Stand(
        workspace=workspace,
        store=store,
        clock=clock,
        ids=ids,
        host=host,
        basis_ref=header.basis_ref,
        run_id=run_id,
        etabs_file_ref=ref_of("etabs_model"),
        revit_file_ref=ref_of("revit_model"),
        design_record_ref=ref_of("design_record"),
    )


def _host_snapshot(host: Any) -> dict[str, Any]:
    """The Revit stand host's state as JSON: the document content and the session identities it was bound under.

    An engine crash does not restart Revit (spec 0011 section 4.12: the adapter never starts, exits or
    closes Revit or a document, AC24): the bound instance, each model's identity and state (model id,
    revision, fingerprint, file hash), its units and the session epochs survive it, as §4.5.1 step 6 and
    §4.5.4 of spec 0001 compare them with the journal on resume. The snapshot therefore carries those
    identities beside the elements, types, revisions, ledger and successes, and `_load_host_snapshot`
    puts them back over the rebuilt stand's fresh ones.
    """
    return {
        "elements": host._elements,
        "types": host._types,
        "next_type_id": host._next_type_id,
        "revisions": host._revisions,
        "ledger": [{"tool": c.tool, "args": dict(c.args), "op_id": c.op_id, "model": c.model} for c in host.ledger],
        "succeeded": sorted(host._succeeded),
        "restores": host.restores,
        "states": {key: state.model_dump(mode="json") for key, state in host._states.items()},
        "bound": dict(host._bound),
        "instances": {
            key: [instance.model_dump(mode="json") for instance in group] for key, group in host._instances.items()
        },
        "units": {key: units.model_dump(mode="json") for key, units in host._units.items()},
        "epochs": {key: int(epoch) for key, epoch in host._epochs.items()},
        "saved": [saved.model_dump(mode="json") for saved in host.saved],
    }


def _load_host_snapshot(host: Any, root: Path) -> None:
    """Restore a crash snapshot into a rebuilt stand host, its session identities included.

    `_existing_revit_stand` mints fresh instance and model ids for its `add_model` calls (a resume
    generation draws its own result ids, as `_fresh_generation` intends); the snapshot's bound
    instances, model states, units and epochs replace them, because a real Revit session keeps the
    identities the journal recorded across an engine crash (spec 0011 section 4.12, AC24; spec 0001
    section 4.5.1 step 6). Leases are not restored: the dead engine's leases are gone, and the resume
    acquires its own (spec 0001 section 4.5.1 step 5).
    """
    data = json.loads((root / SNAPSHOT).read_text(encoding="utf-8"))
    host._elements = data["elements"]
    host._types = data["types"]
    host._next_type_id = data["next_type_id"]
    host._revisions = {str(k): int(v) for k, v in data["revisions"].items()}
    host.ledger = [
        _revit_stand.LedgerCall(row["tool"], row["args"], row["op_id"], row["model"]) for row in data["ledger"]
    ]
    host._succeeded = set(data["succeeded"])
    host.restores = data["restores"]
    host._states = {str(k): HostModelState.model_validate(v) for k, v in data["states"].items()}
    host._bound = {str(k): str(v) for k, v in data["bound"].items()}
    host._instances = {
        str(k): [HostInstance.model_validate(row) for row in group] for k, group in data["instances"].items()
    }
    host._units = {str(k): UnitsState.model_validate(v) for k, v in data["units"].items()}
    host._epochs = {str(k): int(v) for k, v in data["epochs"].items()}
    host.saved = [SavedModel.model_validate(row) for row in data["saved"]]


class _CrashAt(CrashSink):
    """A crash sink that persists the Revit stand host's model state before ending the process."""

    def __init__(self, crash: Crash | None, snapshot: Path | None, stand: Any) -> None:
        super().__init__(crash)
        self._snapshot, self._stand = snapshot, stand

    def emit(self, event: Any) -> None:
        """Exit on the target event, after persisting the host snapshot when one is wanted."""
        if self._crash is not None and self._crash.seq == event.seq:
            if self._snapshot is not None:
                self._snapshot.write_text(json.dumps(_host_snapshot(self._stand.host)), encoding="utf-8")
            os._exit(CRASH_EXIT)


class _ResumePorts(_EtabsPorts):
    """The column stand's ports without reseeding: a persisted fake model is kept as the dead
    worker's fake server left it in the control file (the seed write of `_EtabsPorts` runs only
    when no model was persisted yet). The rest of the entry is the stand's own."""

    async def __aenter__(self) -> Any:
        from types import SimpleNamespace

        from eng_contract.store import ModelStateStore
        from workflow.adapters.test_etabs_session_ops import EtabsInspector, _etabs_config, _launched
        from workflow.column_design.conftest import MODEL_KEY, _seed
        from workflow.edit_cycle.test_etabs_cycle import _host_call, _live_binder, _wired_port
        from workflow.test_etabs_cycle import _CycleReader

        from eng_harness.adapters._identity import IdentityStore
        from eng_harness.adapters.etabs_mcp._session_ops import EtabsHostPort, etabs_build_expectation
        from eng_harness.servers import ServerManager
        from eng_harness.servers._hostlock import HostLocks
        from eng_harness.servers._platform import platform_inspector, platform_launcher
        from eng_harness.servers._procinfo import ProcessIdentity

        stand = self.stand
        control = json.loads(stand.control.read_text(encoding="utf-8")) if stand.control.exists() else {}
        if "model" not in control:
            stand.control.write_text(
                json.dumps({"faults": [], "seed": _seed(), "persist_model": True}), encoding="utf-8"
            )
        server_ws = stand.root / "srvws"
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
        from workflow.adapters.test_etabs_session_ops import _StartSpy

        spy = _StartSpy(platform_launcher(platform_inspector()))
        ports_dir = stand.root / "ports"
        manager = ServerManager(config, ports_dir, launcher=spy, check={"etabs_mcp": etabs_build_expectation()})
        self.manager = manager
        await manager.__aenter__()
        identity = IdentityStore(
            workspace=stand.workspace,
            states=ModelStateStore(stand.workspace, stand.clock),
            ids=stand.ids,
        )
        copy = stand.run_dir / "copies" / MODEL_KEY
        host_port = EtabsHostPort(
            identity=identity,
            sessions=manager,
            inspector=inspector,
            locks=HostLocks(
                stand.root / "locks",
                run_id=stand.run_id,
                engine=ProcessIdentity(os.getpid(), "t0", "python"),
                clock=stand.clock,
            ),
            clock=stand.clock,
            ids=stand.ids,
            run_dir=ports_dir,
            files={MODEL_KEY: stand.original, f"{MODEL_KEY}@copy": copy},
            config=config.servers["etabs_mcp"],
            reader=_CycleReader(
                identity, stand.ids, call=_host_call(manager, stand.ids), store=stand.store, clock=stand.clock
            ),
        )
        await _launched(stand.root, host_port, manager, spy, stand.control, inspector, server_ws)
        await host_port.open_original(MODEL_KEY)
        tool_port = _wired_port(stand, manager, config, host_port, _live_binder(identity, host_port, MODEL_KEY))
        return SimpleNamespace(tool_port=tool_port, host_port=host_port)


def _design_flow() -> Any:
    """The shipped `column_design` workflow definition, as `run_design` discovers it."""
    from eng_harness.block import WorkflowDef, discover

    definitions = {block.name: block for block in discover().blocks}
    flow = definitions["column_design"]
    assert isinstance(flow, WorkflowDef)
    return flow


def _with_crash(stand: Any, sink: CrashSink) -> None:
    """Wrap a stand's engine factory so its ports carry the crash sink as the progress port."""
    original = stand.engine

    def engine_with_crash(*args: Any) -> Any:
        engine = original(*args)
        engine._ports = dataclasses.replace(engine._ports, progress=sink)
        return engine

    stand.engine = engine_with_crash


def run_design_worker(root: str, seq: int | None) -> None:
    """Spawn target: run the steel-only design run; die at `seq`, or write the outcome and return."""
    path = Path(root)
    stand = _column_stand(path)
    crash = None if seq is None else Crash("seq", seq=seq)
    _with_crash(stand, _CrashAt(crash, None, stand))
    outcome = run_columns(stand, include_concrete=False)
    assert seq is None, "the worker passed its crash point"
    assert outcome.status is RunStatus.COMPLETED, outcome
    assert outcome.output is not None, outcome
    path.mkdir(parents=True, exist_ok=True)
    (path / OUTCOME).write_text(
        json.dumps({"status": outcome.status.value, "output": outcome.output.model_dump(mode="json")}),
        encoding="utf-8",
    )


def resume_design(root: Path) -> tuple[RunOutcome, ResultStore]:
    """Resume the design run of `root` in this process with a fresh generation and ports."""
    from workflow.column_design.conftest import STEEL, DesignScript, _scripted

    stand = _existing_design_stand(root)
    responder = _scripted(DesignScript(frames=[STEEL], turns=["accept"]))

    async def body() -> RunOutcome:
        async with _ResumePorts(stand) as ports:
            present = stand.inputs.present

            async def accept_host_state(request: InputRequest) -> None:
                await present(request)
                if request.kind == "engine.host_state":
                    props: dict[str, Any] = cast(dict[str, Any], request.fields_schema["properties"])
                    offered = cast(list[str], props["state"]["enum"])
                    option = "accept" if "accept" in offered else "restore"
                    stand.inputs.script(request.request_id, stand.choose(request, option))

            attr = "present"  # a variable name, as Stand.play sets it
            setattr(stand.inputs, attr, accept_host_state)
            engine = stand.engine(ports, _design_flow())
            outcome = await engine.resume(stand.run_id)
            for _ in range(40):
                if outcome.status is not RunStatus.PAUSED:
                    return outcome
                shown = stand.shown(outcome.pending[0])
                answered = responder(stand, shown)
                assert answered is not None, f"nothing to answer {shown!r}"
                if isinstance(shown, ApprovalRequest):
                    stand.approvals.script(shown.request_id, cast(ApprovalAnswer, answered))
                else:
                    stand.inputs.script(shown.request_id, cast(InputAnswer, answered))
                outcome = await engine.resume(outcome.run_id)
            raise AssertionError(f"the run did not end: {outcome}")

    try:
        return asyncio.run(body()), stand.store
    finally:
        for store in stand.labels:
            store.close()
        stand.labels.clear()


def run_revit_worker(root: str, seq: int | None) -> None:
    """Spawn target: run the Revit update; die at `seq` (snapshotting the host), or record the outcome."""
    path = Path(root)
    stand = _revit_stand.build_stand(path)
    crash = None if seq is None else Crash("seq", seq=seq)
    _with_crash(stand, _CrashAt(crash, path / SNAPSHOT, stand))
    outcome = stand.play()
    assert seq is None, "the worker passed its crash point"
    assert outcome.status is RunStatus.COMPLETED, outcome
    assert outcome.output is not None, outcome
    path.mkdir(parents=True, exist_ok=True)
    (path / OUTCOME).write_text(
        json.dumps(
            {
                "status": outcome.status.value,
                "output": outcome.output.model_dump(mode="json"),
                "elements": {row["unique_id"]: row["type_name"] for row in stand.host._elements},
                "ledger": [call.op_id for call in stand.host.ledger],
                "ledger_calls": [
                    {"tool": c.tool, "args": dict(c.args), "op_id": c.op_id, "model": c.model}
                    for c in stand.host.ledger
                ],
            }
        ),
        encoding="utf-8",
    )


def resume_revit(root: Path) -> tuple[RunOutcome, _revit_stand.RevitStandHost]:
    """Resume the Revit run of `root`: fresh generation, the crash snapshot loaded into the host."""
    stand = _existing_revit_stand(root)
    _load_host_snapshot(stand.host, root)

    async def body() -> RunOutcome:
        engine = stand.engine()
        outcome = await engine.resume(stand.run_id)
        for _ in range(60):
            if outcome.status is not RunStatus.PAUSED:
                return outcome
            [pending] = outcome.pending
            shown = stand.shown(pending)
            if isinstance(shown, ApprovalRequest):
                stand.approvals.script(shown.request_id, stand.answer_approval(shown))
            else:
                assert stand.decisions, shown
                stand.inputs.script(shown.request_id, stand.choose(shown, stand.decisions.pop(0)))
            outcome = await engine.resume(outcome.run_id)
        raise AssertionError(f"the run did not end: {outcome}")

    try:
        return asyncio.run(body()), stand.host
    finally:
        for store in stand.labels:
            store.close()
        stand.labels.clear()
