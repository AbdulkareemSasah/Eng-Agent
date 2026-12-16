"""The public run layer `eng_harness.runs`: start, resume and stop without the command line (eng-ui linking item 1).

The fakes are the command-line tests' own (`helpers.cli_deps`): the same fake engine, port builder and calc port, so
the run layer is checked against what the command line already does. The caller brings its own engineer ports, as the
desktop interface will.
"""

import asyncio
import json
from contextlib import closing
from pathlib import Path

import pytest
from eng_contract.store import Workspace
from helpers.cli_deps import FILE_FLOW, WORKFLOW, Rig, approves, completes, pauses_on_stop
from pydantic import ValidationError

from eng_harness import runs
from eng_harness._runlock import RunLock
from eng_harness.basis import EngineerValues
from eng_harness.cli._control import STOP_FILE, FileRunControl, StopRequest, read_stop, write_stop
from eng_harness.journal import Event, JournalReader
from eng_harness.journal import _events as ev
from eng_harness.ports import ApprovalAnswer, ApprovalRequest, InputAnswer, InputRequest

AT = "2026-01-01T00:00:00.000Z"


class Approvals:
    """The caller's approval port: records what it was shown and approves when `approve` is set."""

    def __init__(self, *, approve: bool) -> None:
        self.approve = approve
        self.shown: list[ApprovalRequest] = []

    async def present(self, request: ApprovalRequest) -> None:
        self.shown.append(request)

    async def answer(self, request_id: str, *, wait: bool) -> ApprovalAnswer | None:
        if not self.approve:
            return None
        shown = next(r for r in reversed(self.shown) if r.request_id == request_id)
        return ApprovalAnswer(request_id=request_id, shown_sha256=shown.shown_sha256, decision="approve", by="ada")


class NoInputs:
    """The caller's input port: never answers."""

    async def present(self, request: InputRequest) -> None:
        """Nothing to show."""

    async def answer(self, request_id: str, *, wait: bool) -> InputAnswer | None:
        return None


class Recorder:
    """A progress sink that tags each event it receives in a shared list."""

    def __init__(self, tag: str, seen: list[tuple[str, int]]) -> None:
        self.tag, self.seen = tag, seen

    def emit(self, event: Event) -> None:
        self.seen.append((self.tag, event.seq))


class Display(Recorder):
    """A `RunProgress`: records events, and whether `beside` ran and was cancelled, and how often it was closed."""

    def __init__(self, seen: list[tuple[str, int]]) -> None:
        super().__init__("display", seen)
        self.beside_started = False
        self.beside_cancelled = False
        self.closed = 0

    async def beside(self) -> None:
        self.beside_started = True
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.beside_cancelled = True
            raise

    def close(self) -> None:
        self.closed += 1


def _setup(rig: Rig) -> tuple[runs.RunServices, runs.HarnessConfig, Workspace]:
    services: runs.RunServices = rig.deps()  # `CliDeps` fits the protocol (checked by mypy)
    environ = {"ENG_WORKSPACE": str(rig.workspace)}
    rig.workspace.mkdir(parents=True, exist_ok=True)
    workspace = runs.open_workspace(environ)
    config = runs.load_config(runs.resolve_config_path(None, environ, workspace.root))
    return services, config, workspace


def _ports(*, approve: bool) -> tuple[runs.EngineerPorts, Approvals]:
    approvals = Approvals(approve=approve)
    return runs.EngineerPorts(approvals=approvals, inputs=NoInputs()), approvals


def _events(rig: Rig, run_id: str) -> list[Event]:
    with closing(JournalReader(rig.runs / run_id)) as reader:
        return reader.events()


def test_start_run_completes_through_the_callers_ports(tmp_path: Path) -> None:
    rig = Rig(tmp_path, script=approves(wait=True))
    services, config, workspace = _setup(rig)
    engineer, approvals = _ports(approve=True)
    announced: list[tuple[str, list[str]]] = []
    result = runs.start_run(
        services, config, workspace, runs.StartRequest(WORKFLOW, {"note": "n"}), engineer,
        on_run_id=lambda run_id: announced.append((run_id, list(rig.log))),
    )  # fmt: skip
    [run_id] = rig.run_ids()
    assert announced == [(run_id, [])]  # before any port was entered
    assert result.outcome.run_id == run_id
    assert result.outcome.status is runs.RunStatus.COMPLETED
    assert result.workflow == WORKFLOW
    assert result.report == rig.runs / run_id / "report" / "report.html"
    assert result.report.read_text(encoding="utf-8").startswith("<!doctype html>")
    assert (result.pending, result.pause_reason) == ((), None)
    assert rig.log == ["enter", "start", "exit"]
    assert [r.request_id for r in approvals.shown] == ["apr_one"]
    resolved = [e.payload for e in _events(rig, run_id) if isinstance(e.payload, ev.ApprovalResolved)]
    assert [p.by for p in resolved] == ["engineer:ada"]
    request = rig.engines[0].run_request
    assert request is not None
    assert (request.input, request.mode, request.run_class) == (
        {"note": "n"},
        runs.PermissionMode.WORK_ON_COPY,
        runs.RunClass.PRODUCTION,
    )
    assert (rig.out.getvalue(), rig.err.getvalue()) == ("", "")  # the run layer prints nothing
    assert not (rig.runs / run_id / STOP_FILE).exists()


def test_given_run_id_mode_and_class_reach_the_engine(tmp_path: Path) -> None:
    rig = Rig(tmp_path, script=completes)
    services, config, workspace = _setup(rig)
    engineer, _ = _ports(approve=False)
    run_id = runs.new_run_id(services)
    assert runs.is_valid_run_id(run_id)
    request = runs.StartRequest(
        WORKFLOW, {"note": "x"}, mode=runs.PermissionMode.APPROVE_EACH_WRITE, run_class=runs.RunClass.TRIAL
    )
    result = runs.start_run(services, config, workspace, request, engineer, run_id=run_id, report=False)
    assert result.outcome.run_id == run_id
    assert result.report is None
    assert not (rig.runs / run_id / "report").exists()
    started = rig.engines[0].run_request
    assert started is not None
    assert (started.run_id, started.mode, started.run_class) == (
        run_id,
        runs.PermissionMode.APPROVE_EACH_WRITE,
        runs.RunClass.TRIAL,
    )


def test_unanswered_approval_pauses_and_resume_completes(tmp_path: Path) -> None:
    rig = Rig(tmp_path, script=approves(wait=False))
    services, config, workspace = _setup(rig)
    engineer, _ = _ports(approve=False)
    paused = runs.start_run(services, config, workspace, runs.StartRequest(WORKFLOW), engineer)
    assert paused.outcome.status is runs.RunStatus.PAUSED
    assert paused.pending == (runs.PendingRequest("apr_one", "Apply the change"),)
    assert paused.pause_reason == "awaiting_approval"
    engineer, approvals = _ports(approve=True)
    done = runs.resume_run(services, config, workspace, paused.outcome.run_id, engineer)
    assert done.outcome.status is runs.RunStatus.COMPLETED
    shown = rig.engines[-1].request
    assert shown is not None
    assert [r.shown_sha256 for r in approvals.shown] == [shown.shown_sha256]
    assert rig.log == ["enter", "start", "exit", "enter", "resume", "exit"]


@pytest.mark.parametrize(
    ("request_", "kind", "message"),
    [
        (runs.StartRequest("nope"), runs.RefusalKind.REFUSED, "workflow 'nope' is not registered"),
        (
            runs.StartRequest(WORKFLOW, {"count": "x"}),
            runs.RefusalKind.USAGE,
            "the input does not fit fake_flow: count: ",
        ),
    ],
)
def test_refusals_before_the_engine_create_nothing(
    tmp_path: Path, request_: runs.StartRequest, kind: runs.RefusalKind, message: str
) -> None:
    rig = Rig(tmp_path)
    services, config, workspace = _setup(rig)
    engineer, _ = _ports(approve=False)
    with pytest.raises(runs.RunRefusedError) as refused:
        runs.start_run(services, config, workspace, request_, engineer)
    assert refused.value.kind is kind
    assert str(refused.value).startswith(message)
    assert (rig.run_ids(), rig.log, rig.built) == ([], [], [])


def test_workflow_for_start_and_both_basis_sources(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    services, config, _ = _setup(rig)
    assert runs.workflow_for_start(services, WORKFLOW).name == WORKFLOW
    with pytest.raises(runs.RunRefusedError) as refused:
        runs.workflow_for_start(services, "nope")
    assert refused.value.kind is runs.RefusalKind.REFUSED
    both = runs.StartRequest(
        WORKFLOW,
        basis_values=EngineerValues.model_validate({"name": "Ada", "values": {}}),
        basis_file=tmp_path / "basis.yaml",
    )
    with pytest.raises(runs.RunRefusedError) as refused:
        runs.plan_start(services, config, both, runs.new_run_id(services))
    assert refused.value.kind is runs.RefusalKind.USAGE


def test_plan_start_reads_the_model_files(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    services, config, _ = _setup(rig)
    model = tmp_path / "frame.EDB"
    model.write_bytes(b"x")
    run_id = runs.new_run_id(services)
    plan = runs.plan_start(
        services, config, runs.StartRequest(FILE_FLOW, {"model_file": str(model), "visible_host": True}), run_id
    )
    assert (plan.workflow, plan.run_id, plan.resume) == (FILE_FLOW, run_id, False)
    assert dict(plan.files) == {"frame.EDB": model}
    assert plan.visible is True
    assert plan.workflow_def is not None
    assert plan.request is not None
    with pytest.raises(runs.RunRefusedError) as refused:
        runs.plan_start(services, config, runs.StartRequest(FILE_FLOW, {"model_file": "frame.EDB"}), run_id)
    assert refused.value.kind is runs.RefusalKind.USAGE
    assert "is not an absolute path" in str(refused.value)


def test_plan_resume_reads_the_header_and_the_requests(tmp_path: Path) -> None:
    rig = Rig(tmp_path, script=approves(wait=False))
    services, config, workspace = _setup(rig)
    engineer, _ = _ports(approve=False)
    paused = runs.start_run(services, config, workspace, runs.StartRequest(WORKFLOW), engineer)
    store = runs.open_store(services, workspace)
    plan = runs.plan_resume(services, workspace, store, paused.outcome.run_id, with_requests=True)
    assert (plan.workflow, plan.run_id, plan.resume, plan.run_class) == (
        WORKFLOW,
        paused.outcome.run_id,
        True,
        runs.RunClass.PRODUCTION,
    )
    assert (plan.request, plan.workflow_def) == (None, None)
    assert dict(plan.requests) == {}  # an approval is not an input request
    for missing in ("run_01ARZ3NDEKTSV4RRFFQ69G5FAV", "not-a-run"):
        with pytest.raises(runs.RunRefusedError) as refused:
            runs.plan_resume(services, workspace, store, missing)
        assert refused.value.kind is runs.RefusalKind.NOT_FOUND
        assert str(refused.value) == f"no run {missing}"


def test_execute_feeds_the_display_first_then_closes_it_once(tmp_path: Path) -> None:
    rig = Rig(tmp_path, script=completes)
    services, config, workspace = _setup(rig)
    seen: list[tuple[str, int]] = []
    display = Display(seen)
    engineer = runs.EngineerPorts(
        approvals=Approvals(approve=False), inputs=NoInputs(), progress=(Recorder("engineer", seen),)
    )
    store = runs.open_store(services, workspace)
    providers = runs.load_providers(services, config)
    plan = runs.plan_start(services, config, runs.StartRequest(WORKFLOW), runs.new_run_id(services))
    cell = runs.RunIdCell(workspace.root / "runs")
    warnings: list[str] = []
    outcome = runs.execute(
        services, config, workspace, store, providers, plan, engineer, cell, warn=warnings.append,
        progress=lambda: display,
    )  # fmt: skip
    assert outcome.status is runs.RunStatus.COMPLETED
    assert cell.run_id == plan.run_id  # filled from the journal's header
    assert seen[:2] == [("display", 1), ("engineer", 1)]
    assert [s for t, s in seen if t == "display"] == [s for t, s in seen if t == "engineer"]
    assert (display.beside_started, display.beside_cancelled, display.closed) == (True, True, 1)
    assert warnings == []
    result = runs.finish(services, config, workspace, store, outcome, workflow=plan.workflow)
    assert result.report is not None
    assert result.report.is_file()


def test_execute_refuses_a_basis_confirmation_without_waiting(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    services, config, workspace = _setup(rig)
    engineer, _ = _ports(approve=False)
    plan = runs.plan_start(services, config, runs.StartRequest("needs_basis"), runs.new_run_id(services))
    with pytest.raises(runs.RunRefusedError) as refused:
        runs.execute(
            services, config, workspace, runs.open_store(services, workspace), runs.load_providers(services, config),
            plan, engineer, runs.RunIdCell(workspace.root / "runs"), wait=False,
        )  # fmt: skip
    assert refused.value.kind is runs.RefusalKind.AWAITING_ENGINEER
    assert "start" not in rig.log


def test_request_stop_writes_the_origin_only_while_the_run_is_live(tmp_path: Path) -> None:
    rig = Rig(tmp_path, script=completes)
    services, config, workspace = _setup(rig)
    engineer, _ = _ports(approve=False)
    run_id = runs.start_run(services, config, workspace, runs.StartRequest(WORKFLOW), engineer).outcome.run_id
    run_dir = rig.runs / run_id
    assert runs.is_running(workspace, run_id) is False
    assert runs.request_stop(workspace, run_id, services.clock, by="interface") is runs.StopOutcome.NOT_RUNNING
    assert not (run_dir / STOP_FILE).exists()
    lock = RunLock(run_dir)
    lock.acquire()
    try:
        assert runs.is_running(workspace, run_id) is True
        assert runs.request_stop(workspace, run_id, services.clock, by="interface") is runs.StopOutcome.REQUESTED
        stop = read_stop(run_dir)
        assert stop is not None
        assert stop.by == "interface"
        assert runs.wait_stopped(workspace, run_id, 0.05) is False
    finally:
        lock.release()
    assert runs.wait_stopped(workspace, run_id, 1.0) is True
    runs.clear_stop(workspace, run_id)
    assert not (run_dir / STOP_FILE).exists()
    for missing in ("run_01ARZ3NDEKTSV4RRFFQ69G5FAV", "not-a-run"):
        with pytest.raises(runs.RunRefusedError) as refused:
            runs.request_stop(workspace, missing, services.clock, by="cli")
        assert refused.value.kind is runs.RefusalKind.NOT_FOUND
        with pytest.raises(runs.RunRefusedError):
            runs.is_running(workspace, missing)
    runs.clear_stop(workspace, "not-a-run")  # nothing to do, no error


def test_stop_origin_interface_is_read_and_stops_like_cli(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    clock = rig.deps().clock
    origins: tuple[runs.StopOrigin, ...] = ("cli", "signal", "interface")
    for by in origins:
        folder = tmp_path / by
        folder.mkdir()
        write_stop(folder, by, clock)
        stop = read_stop(folder)
        assert stop is not None
        assert stop.by == by
        assert FileRunControl(tmp_path).stop_requested(by) is True  # the engine's port sees every origin alike
    assert StopRequest(requested_at=AT, by="interface").by == "interface"
    with pytest.raises(ValidationError):
        StopRequest.model_validate({"requested_at": AT, "by": "page"})
    damaged = tmp_path / "damaged"
    damaged.mkdir()
    (damaged / STOP_FILE).write_text(json.dumps({"requested_at": AT, "by": "page"}), encoding="utf-8")
    with pytest.raises(ValueError, match="damaged"):
        read_stop(damaged)


@pytest.mark.parametrize("by", ["cli", "interface"])
def test_engine_pauses_alike_for_a_cli_or_an_interface_stop(tmp_path: Path, by: runs.StopOrigin) -> None:
    rig = Rig(tmp_path, script=completes)
    services, config, workspace = _setup(rig)
    engineer, _ = _ports(approve=False)
    run_id = runs.start_run(services, config, workspace, runs.StartRequest(WORKFLOW), engineer).outcome.run_id
    rig.script = pauses_on_stop
    write_stop(rig.runs / run_id, by, services.clock)
    store = runs.open_store(services, workspace)
    plan = runs.plan_resume(services, workspace, store, run_id)
    outcome = runs.execute(
        services, config, workspace, store, runs.load_providers(services, config), plan, engineer,
        runs.RunIdCell(workspace.root / "runs", run_id),
    )  # fmt: skip
    result = runs.finish(services, config, workspace, store, outcome, workflow=plan.workflow, report=False)
    assert result.outcome.status is runs.RunStatus.PAUSED
    assert result.pause_reason == "stop_requested"
    assert not (rig.runs / run_id / STOP_FILE).exists()  # removed by `finish`, as the run process does


def test_resume_run_clears_an_old_stop_file_first(tmp_path: Path) -> None:
    rig = Rig(tmp_path, script=completes)
    services, config, workspace = _setup(rig)
    engineer, _ = _ports(approve=False)
    run_id = runs.start_run(services, config, workspace, runs.StartRequest(WORKFLOW), engineer).outcome.run_id
    write_stop(rig.runs / run_id, "interface", services.clock)
    rig.script = pauses_on_stop
    assert runs.resume_run(services, config, workspace, run_id, engineer).outcome.status is runs.RunStatus.COMPLETED


def test_finish_warns_and_goes_on_when_the_report_cannot_be_built(tmp_path: Path) -> None:
    rig = Rig(tmp_path, script=completes, keep_basis_ref=True)  # a basis reference the report cannot read
    services, config, workspace = _setup(rig)
    engineer, _ = _ports(approve=False)
    warnings: list[str] = []
    result = runs.start_run(services, config, workspace, runs.StartRequest(WORKFLOW), engineer, warn=warnings.append)
    assert result.outcome.status is runs.RunStatus.COMPLETED
    assert result.report is None
    assert len(warnings) == 1
    assert warnings[0].startswith("the report was not written: ")
