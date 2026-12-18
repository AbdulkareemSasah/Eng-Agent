"""The run layer behind `eng_harness.runs` (spec 0006 sections 4.2.2, 4.4.8; eng-ui linking item 1).

Purpose: the steps of `run`, `resume` and `stop` that do not belong to a terminal, moved out of `_run.py` and
`_stop.py` unchanged so that the command line and the desktop interface share them. It lives in the `cli` package
only because `cli/__init__.py` imports `_run.py`, which calls it: a module outside the package that imported
`cli._config` would be imported half-built. Nothing here writes to a stream. Units: timeouts in seconds. Errors: see
`eng_harness.runs`.
"""

import asyncio
import re
import sqlite3
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing, suppress
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from pathlib import Path, PurePath
from typing import TYPE_CHECKING, Any, NamedTuple, Protocol

from eng_contract.canonical import canonical_json
from eng_contract.errors import ContractError
from eng_contract.ids import Clock, IdSource
from eng_contract.store import ResultStore, Workspace
from pydantic import BaseModel, JsonValue, ValidationError

from eng_harness import __version__, errors
from eng_harness import templates as templates_pkg
from eng_harness._kinds import HARNESS_KINDS
from eng_harness._runlock import is_locked
from eng_harness._workflow_titles import workflow_title
from eng_harness.basis import (
    BasisDraft,
    BasisIncomplete,
    BasisNotConfirmed,
    BasisSetupPort,
    BasisSetupView,
    EngineerValues,
    StoreBasisPort,
    build_draft,
    build_setup_view,
    check_declaration,
    freeze,
)
from eng_harness.block import Registry, WorkflowDef
from eng_harness.cli import _ref_files
from eng_harness.cli._config import HarnessConfig
from eng_harness.cli._control import FileRunControl, StopOrigin, StopRequest, read_stop, remove_stop, write_stop
from eng_harness.cli._options import _unwrap
from eng_harness.cli._wiring import (
    EngineFactory,
    IsolatingFanOut,
    RunIdCell,
    RunPortSet,
    engine_settings,
    release_marks,
)
from eng_harness.decisions.types import DecisionPolicy
from eng_harness.engine import PermissionMode, RunOutcome, RunRequest
from eng_harness.journal import JournalIntegrityError, JournalReader, RunView
from eng_harness.journal import _events as ev
from eng_harness.ports import ApprovalPort, DecisionPort, InputPort, ProgressSink, RunClass
from eng_harness.providers import ProvidersConfig
from eng_harness.report import ReportError, build_report, write_report
from eng_harness.templates import ResolvedTemplate, TemplateRepository, TemplateSource, resolve
from eng_harness.templates._yaml import load_strict

if TYPE_CHECKING:
    from eng_harness.cli import (
        BasisFieldsOf,
        CalcPortFactory,
        DecisionAssembler,
        DecisionPortFactory,
        PortBuilder,
        ProvidersLoader,
        RunCalcPort,
        RunPorts,
    )

_RUN_ID = re.compile(r"^run_[0-7][0-9A-HJKMNP-TV-Z]{25}$")
_NO_BASIS = "res_" + "0" * 26  # the basis_ref of a workflow that declares no required basis field (spec Q23, interim)
_POLL_INTERVAL_S = 0.05
_REPORT_FILE = Path("report") / "report.html"  # in the run folder: written by `finish`, named by `report_path`


class RefusalKind(StrEnum):
    """Why a run was refused before the engine started; the command line maps each kind to its exit code."""

    USAGE = "usage"  # the request or the build cannot run it (exit 2)
    REFUSED = "refused"  # the harness refuses it: unknown workflow, missing basis fields, calcs (exit 3)
    NOT_FOUND = "not_found"  # no such run (exit 6)
    AWAITING_ENGINEER = "awaiting_engineer"  # the basis needs the engineer's confirmation (exit 10)


class RunRefusedError(Exception):
    """A run refused before the engine started; `kind` says why and `str(error)` is the message as the CLI prints it."""

    def __init__(self, kind: RefusalKind, message: str) -> None:
        super().__init__(message)
        self.kind = kind


class RunServices(Protocol):
    """The collaborators a run needs. `eng_harness.cli.CliDeps` fits; `CliDeps()` holds the production ones.

    A builder that is `None` makes running workflows unavailable in this build: the functions that need it raise
    `RunRefusedError(USAGE)`.
    """

    @property
    def clock(self) -> Clock:
        """The time source of runs and results."""
        ...

    @property
    def ids(self) -> IdSource:
        """The id source of runs and results."""
        ...

    @property
    def engine_factory(self) -> EngineFactory:
        """Builds the engine from the full port set."""
        ...

    @property
    def workflow_registry(self) -> Registry | None:
        """The registered workflows."""
        ...

    @property
    def port_builder(self) -> PortBuilder | None:
        """Builds the tool and host ports of a run."""
        ...

    @property
    def calc_port_factory(self) -> CalcPortFactory | None:
        """Builds the calc port of a run."""
        ...

    @property
    def providers_loader(self) -> ProvidersLoader:
        """Validates `[providers.*]`."""
        ...

    @property
    def decision_assembler(self) -> DecisionAssembler | None:
        """Assembles the decision runtime."""
        ...

    @property
    def point_policies(self) -> Mapping[str, DecisionPolicy] | None:
        """Each decision point's `DecisionPolicy`."""
        ...

    @property
    def decision_port_factory(self) -> DecisionPortFactory | None:
        """Builds the `DecisionPort` from the assembled runtime."""
        ...

    @property
    def basis_fields_of(self) -> BasisFieldsOf | None:
        """The workflow's basis fields."""
        ...


@dataclass(frozen=True)
class StartRequest:
    """What the engineer asks to start (spec 0006 4.2.2 steps 1 to 3).

    Attributes:
        workflow: The registered workflow name.
        input: The workflow's input object, options included; validated strictly against its input model.
        mode: The permission mode. Required: no caller reaches a mode by default (the command line resolves its own
            `--mode` or `[engine] default_mode`; the interface uses `interface_run_settings`).
        run_class: `trial` or `production`. Required, for the same reason.
        template: The basis template as `NAME@VERSION` (shipped templates only, spec Q22 interim), or `None`.
        basis_values: The engineer's basis values; at most one of this and `basis_file`.
        basis_file: A YAML file of the engineer's basis values, read when the basis is drafted (the CLI's `--basis`).
        ref_files: For an input field that takes a stored file record (`harness.file_input/1`), the file's path; the
            record is stored only when the run starts (`_ref_files`).
    """

    workflow: str
    mode: PermissionMode
    run_class: RunClass
    input: Mapping[str, JsonValue] = field(default_factory=dict)
    template: str | None = None
    basis_values: EngineerValues | None = None
    basis_file: Path | None = None
    ref_files: Mapping[str, Path] = field(default_factory=dict)


class RequestState(NamedTuple):
    """A request the journal opened: its kind (`block` for a data request) and whether it was answered."""

    kind: str
    answered: bool


@dataclass(frozen=True)
class RunPlan:
    """A run that passed every check made before a port is built; nothing is created yet.

    Attributes:
        workflow: The workflow name.
        run_id: The run id: drawn for a start, given for a resume.
        run_class: The run class (from the header for a resume).
        resume: True for a resume.
        files: The model files of the input, base name to path (spec 4.2.2 step 2).
        visible: The input's `visible_host`.
        requests: For a resume read `with_requests`, each input request the journal opened; otherwise empty.
        request: The start request; `None` for a resume.
        workflow_def: The workflow; `None` for a resume.
    """

    workflow: str
    run_id: str
    run_class: RunClass
    resume: bool
    files: Mapping[str, Path] = field(default_factory=dict)
    visible: bool = False
    requests: Mapping[str, RequestState] = field(default_factory=dict)
    request: StartRequest | None = None
    workflow_def: WorkflowDef[Any, Any] | None = None


@dataclass(frozen=True)
class EngineerPorts:
    """The engineer's side of a run, brought by the caller.

    Attributes:
        approvals: Shows approval requests and returns the engineer's answers (bound to `shown_sha256`).
        inputs: Shows data requests and returns the answers.
        setup: Shows the basis draft and returns the confirmation; needed only by a workflow with required basis
            fields.
        progress: Sinks that receive every journal event after the caller's own progress display.
    """

    approvals: ApprovalPort
    inputs: InputPort
    setup: BasisSetupPort | None = None
    progress: Sequence[ProgressSink] = ()


class RunProgress(ProgressSink, Protocol):
    """A progress display that `execute` closes at the end, with work that runs beside the engine (a heartbeat)."""

    async def beside(self) -> None:
        """Run beside the engine until cancelled; return at once when there is nothing to do."""
        ...

    def close(self) -> None:
        """Stop the display; called once, after the engine returned or failed."""
        ...


class PendingRequest(NamedTuple):
    """A request the engineer must answer before the run goes on: its id and the title the journal holds."""

    request_id: str
    title: str


@dataclass(frozen=True)
class RunResult:
    """How the run ended, as `finish` reads it.

    Attributes:
        outcome: The engine's outcome.
        workflow: The workflow name.
        report: The written `report/report.html`, or `None` when not asked for or not built.
        pending: The open requests, with their journal titles (the request id when the journal has none).
        pause_reason: The reason of the journal's last event when that is `run_paused`, else `None`.
    """

    outcome: RunOutcome
    workflow: str
    report: Path | None = None
    pending: tuple[PendingRequest, ...] = ()
    pause_reason: str | None = None


class StopOutcome(StrEnum):
    """What `request_stop` did."""

    REQUESTED = "requested"  # the stop file was written; the run pauses at its next safe point
    NOT_RUNNING = "not_running"  # no live engine holds the run's lock; nothing was written


def is_valid_run_id(run_id: str) -> bool:
    """True when `run_id` has the form `run_<ULID>`."""
    return _RUN_ID.fullmatch(run_id) is not None


def new_run_id(services: RunServices) -> str:
    """Draw a new run id from `services.ids` (spec 4.2.2 step 1: drawn before any port is built)."""
    return f"run_{services.ids.new_ulid()}"


def open_store(services: RunServices, workspace: Workspace) -> ResultStore:
    """The workspace's result store with the harness kinds."""
    return ResultStore(workspace, HARNESS_KINDS, services.ids, services.clock)


def load_providers(services: RunServices, config: HarnessConfig) -> ProvidersConfig:
    """Validate `[providers.*]` with `services.providers_loader`. Raises: `ConfigError` naming the key."""
    return services.providers_loader(config.providers)


def workflow_for_start(services: RunServices, name: str) -> WorkflowDef[Any, Any]:
    """The registered workflow `name`, checked as `run` checks it before reading its input.

    Raises:
        RunRefusedError: REFUSED when it is not registered; USAGE when it has required basis fields and this build
            has no `basis_fields_of`, or when there is no registry.
    """
    registry = services.workflow_registry
    if registry is None:
        raise RunRefusedError(RefusalKind.USAGE, "running workflows is not available in this build")
    workflow = next((b for b in registry.blocks if isinstance(b, WorkflowDef) and b.name == name), None)
    if workflow is None:
        raise RunRefusedError(RefusalKind.REFUSED, f"workflow {name!r} is not registered")
    if workflow.required_basis and services.basis_fields_of is None:
        raise RunRefusedError(RefusalKind.USAGE, "a workflow with required basis fields is not available in this build")
    return workflow


def plan_start(services: RunServices, config: HarnessConfig, request: StartRequest, run_id: str) -> RunPlan:
    """Steps 1 and 2 of `run` for `request` under `run_id`: workflow, input, model files, mode; nothing is created.

    Raises:
        RunRefusedError: as `workflow_for_start`; USAGE when the input does not fit the workflow, a model file is not an
            absolute path to an existing file, two model files share a base name, or both basis sources are given.
    """
    workflow = workflow_for_start(services, request.workflow)
    if workflow.allowed_modes and request.mode.value not in workflow.allowed_modes:  # refused before any run exists
        raise RunRefusedError(
            RefusalKind.USAGE,
            f"workflow {workflow.name} runs only in mode {', '.join(workflow.allowed_modes)}, not {request.mode.value}",
        )
    if request.basis_values is not None and request.basis_file is not None:
        raise RunRefusedError(RefusalKind.USAGE, "give the basis values or a basis file, not both")
    given = _ref_files.with_placeholders(request.input, request.ref_files)
    try:
        model = workflow.input_model.model_validate_json(canonical_json(given), strict=True)
    except ValidationError as error:
        first = error.errors()[0]
        where = ".".join(str(part) for part in first["loc"])
        raise RunRefusedError(
            RefusalKind.USAGE, f"the input does not fit {workflow.name}: {where}: {first['msg']}"
        ) from error
    files, visible = _model_files(model, check=True)
    files.update(_ref_files.checked_ref_files(workflow.input_model, request.ref_files, files))
    return RunPlan(
        workflow=workflow.name, run_id=run_id, run_class=request.run_class, resume=False, files=files,
        visible=visible, request=request, workflow_def=workflow,
    )  # fmt: skip


def plan_resume(
    services: RunServices, workspace: Workspace, store: ResultStore, run_id: str, *, with_requests: bool = False
) -> RunPlan:
    """Step 1 of `resume`: the run's header and stored input, read before `Engine.resume`.

    `with_requests` also reads the journal's input requests into `RunPlan.requests`.

    Raises:
        RunRefusedError: NOT_FOUND when there is no such run; REFUSED when its workflow is not registered or its stored
            input no longer fits the workflow.
    """
    run_dir = workspace.root / "runs" / run_id
    if not is_valid_run_id(run_id) or not (run_dir / "journal.sqlite").is_file():
        raise RunRefusedError(RefusalKind.NOT_FOUND, f"no run {run_id}")
    registry = services.workflow_registry
    if registry is None:
        raise RunRefusedError(RefusalKind.USAGE, "running workflows is not available in this build")
    with closing(JournalReader(run_dir)) as reader:
        header = reader.header()
        events = reader.events() if with_requests else []
    requests: dict[str, RequestState] = {}
    for event in events:
        if isinstance(event.payload, ev.InputRequested):
            requests[event.payload.request_id] = RequestState(event.payload.kind, False)
        elif isinstance(event.payload, ev.InputProvided) and event.payload.request_id in requests:
            requests[event.payload.request_id] = RequestState(requests[event.payload.request_id].kind, True)
    workflow = next((b for b in registry.blocks if isinstance(b, WorkflowDef) and b.name == header.workflow), None)
    if workflow is None:
        raise RunRefusedError(RefusalKind.REFUSED, f"workflow {header.workflow!r} is not registered")
    try:  # the input the run was started with (engine `input_ref`); a moved original is not checked
        stored = canonical_json(store.payload(header.input_ref)["value"])
        model = workflow.input_model.model_validate_json(stored, strict=True)
        files, visible = _model_files(model, check=False)
        files.update(_ref_files.resumed_files(model, store, workspace))
    except ValidationError as error:
        raise RunRefusedError(
            RefusalKind.REFUSED, f"the stored input of run {run_id} no longer fits the workflow"
        ) from error
    return RunPlan(
        workflow=header.workflow, run_id=run_id, run_class=RunClass(header.run_class), resume=True, files=files,
        visible=visible, requests=requests,
    )  # fmt: skip


def execute(
    services: RunServices, config: HarnessConfig, workspace: Workspace, store: ResultStore,
    providers: ProvidersConfig, plan: RunPlan, engineer: EngineerPorts, cell: RunIdCell, *, wait: bool = True,
    warn: Callable[[str], None] | None = None, progress: Callable[[], RunProgress | None] | None = None,
) -> RunOutcome:  # fmt: skip
    """Steps 2 to 5: build the ports, confirm the basis, check the calcs, assemble the decisions and run the engine.

    In order: the ports from `services.port_builder` (entered only around the engine); for a start, the basis draft
    shown through `engineer.setup` and frozen (`wait` false refuses a workflow that needs a confirmation); the calc
    port and, for a production start, its preflight; the decision runtime, whose warnings go to `warn`; the decision
    port; `progress()`, called once and closed at the end; then the engine with the progress fan-out (the caller's
    display first, then `engineer.progress`), the file stop control and `RunProgress.beside` as a task beside it.
    `cell` is filled with the run id as soon as the journal names it. Blocks until the engine returns.

    Raises:
        RunRefusedError: USAGE for a port the build does not have (gap H-G8), an unreadable basis file or a bad template
            name; REFUSED for missing basis fields, an unconfirmed basis or calcs refused for a production run;
            AWAITING_ENGINEER when the basis needs a confirmation and `wait` is false or none came.
    """
    registry, port_builder, calc_factory = (
        services.workflow_registry,
        services.port_builder,
        services.calc_port_factory,
    )
    assembler, decision_factory, policies = (
        services.decision_assembler,
        services.decision_port_factory,
        services.point_policies,
    )
    if (
        registry is None
        or port_builder is None
        or calc_factory is None
        or assembler is None
        or decision_factory is None
        or policies is None
    ):
        raise RunRefusedError(RefusalKind.USAGE, "running workflows is not available in this build")
    progress_display: RunProgress | None = None
    try:
        try:
            built = port_builder(
                config,
                workspace,
                store,
                cell.folder,
                services.clock,
                services.ids,
                files=plan.files,
                visible=plan.visible,
            )
        except errors.NotImplementedGap as gap:  # gap H-G8: the usage exit is returned here (spec 4.2.2 step 2)
            raise RunRefusedError(RefusalKind.USAGE, gap.message) from gap
        basis_ref = (
            _NO_BASIS
            if plan.resume or plan.workflow_def is None or plan.request is None
            else _basis_step(services, plan.workflow_def, plan.request, engineer.setup, store, wait)
        )
        calc = calc_factory(config, workspace, store, plan.run_class, services.clock, services.ids)
        # The workflow declares no calcs, so nothing is listed until it does; `run` refuses an unapproved calc
        # at its step all the same (spec 0003 AC11).
        refusals = calc.preflight(()) if not plan.resume and plan.run_class is RunClass.PRODUCTION else []
        if refusals:
            lines = [f"{item.calc_id} is {item.status.value} ({item.code.value})" for item in refusals]
            raise RunRefusedError(RefusalKind.REFUSED, "calcs refused for a production run: " + "; ".join(lines))
        runtime = assembler(providers, config.decisions, workspace, policies)
        for warning in runtime.warnings:
            if warn is not None:
                warn(warning)
        decision = decision_factory(runtime, config, workspace, services.clock, services.ids)
        if progress is not None:
            progress_display = progress()
        return asyncio.run(
            _drive(
                services,
                built,
                registry,
                config,
                workspace,
                store,
                calc,
                decision,
                engineer,
                progress_display,
                plan,
                basis_ref,
                cell,
            )
        )
    finally:
        if progress_display is not None:
            progress_display.close()


def finish(
    services: RunServices, config: HarnessConfig, workspace: Workspace, store: ResultStore, outcome: RunOutcome,
    *, workflow: str, report: bool = True, warn: Callable[[str], None] | None = None,
) -> RunResult:  # fmt: skip
    """Step 6: remove the stop file, write `report/report.html` unless `report` is false, and read the open requests.

    A report that cannot be built is a `warn` line, never an error.
    """
    run_dir = workspace.root / "runs" / outcome.run_id
    remove_stop(run_dir)
    with closing(JournalReader(run_dir)) as reader:
        events = reader.events()
        report_path = None if not report else _write_report(services, reader, store, config, run_dir, warn)
    titles = {
        e.payload.request_id: e.payload.title
        for e in events
        if isinstance(e.payload, ev.ApprovalRequested | ev.InputRequested)
    }
    pending = tuple(PendingRequest(rid, titles.get(rid, rid)) for rid in outcome.pending)
    last = events[-1].payload if events else None
    pause_reason = last.reason if isinstance(last, ev.RunPaused) else None
    return RunResult(outcome=outcome, workflow=workflow, report=report_path, pending=pending, pause_reason=pause_reason)


def start_run(
    services: RunServices, config: HarnessConfig, workspace: Workspace, request: StartRequest,
    engineer: EngineerPorts, *, run_id: str | None = None, wait: bool = True, report: bool = True,
    warn: Callable[[str], None] | None = None, on_run_id: Callable[[str], None] | None = None,
) -> RunResult:  # fmt: skip
    """Start a run in one call: providers, plan, execute and finish. Blocks until the engine returns.

    `run_id` defaults to a new one; `on_run_id` is called with it before any port is built, so that a caller can show
    it (and stop the run) at once. Raises: as `plan_start` and `execute`.
    """
    providers = load_providers(services, config)
    run_id = new_run_id(services) if run_id is None else run_id
    if on_run_id is not None:
        on_run_id(run_id)
    cell = RunIdCell(workspace.root / "runs")
    cell.fill(run_id)
    plan = plan_start(services, config, request, run_id)
    store = open_store(services, workspace)
    outcome = execute(services, config, workspace, store, providers, plan, engineer, cell, wait=wait, warn=warn)
    return finish(services, config, workspace, store, outcome, workflow=plan.workflow, report=report, warn=warn)


def resume_run(
    services: RunServices, config: HarnessConfig, workspace: Workspace, run_id: str, engineer: EngineerPorts,
    *, report: bool = True, warn: Callable[[str], None] | None = None,
) -> RunResult:  # fmt: skip
    """Resume a run in one call: clear its stop file, then providers, plan, execute and finish. Blocks.

    Raises: as `plan_resume` and `execute`; the engine's `RunLocked` while another process runs it.
    """
    if not is_valid_run_id(run_id):
        raise RunRefusedError(RefusalKind.NOT_FOUND, f"no run {run_id}")
    clear_stop(workspace, run_id)
    store = open_store(services, workspace)
    providers = load_providers(services, config)
    plan = plan_resume(services, workspace, store, run_id)
    cell = RunIdCell(workspace.root / "runs", run_id)
    outcome = execute(services, config, workspace, store, providers, plan, engineer, cell, warn=warn)
    return finish(services, config, workspace, store, outcome, workflow=plan.workflow, report=report, warn=warn)


def clear_stop(workspace: Workspace, run_id: str) -> None:
    """Remove the run's stop file, as `resume` does before it starts; nothing for an invalid id or a missing file."""
    if is_valid_run_id(run_id):
        remove_stop(workspace.root / "runs" / run_id)


def is_running(workspace: Workspace, run_id: str) -> bool:
    """True while a live engine holds the run's lock. Raises: `RunRefusedError(NOT_FOUND)` when there is no such run."""
    return is_locked(_existing_run_dir(workspace, run_id))


def request_stop(workspace: Workspace, run_id: str, clock: Clock, *, by: StopOrigin) -> StopOutcome:
    """Ask a live run to pause at its next safe point: write `stop.json` only while its lock is held (spec 4.4.8).

    `by` is who asks and is required, so that no caller records another's origin: `cli` for the `stop` command,
    `interface` for the desktop interface (`signal` is written only by the run process's interrupt handler). The
    engine treats every origin alike.

    Raises:
        RunRefusedError: NOT_FOUND when `run_id` is invalid or has no journal.
    """
    run_dir = _existing_run_dir(workspace, run_id)
    if not is_locked(run_dir):
        return StopOutcome.NOT_RUNNING
    write_stop(run_dir, by, clock)
    return StopOutcome.REQUESTED


def wait_stopped(workspace: Workspace, run_id: str, timeout_s: float) -> bool:
    """Wait up to `timeout_s` for the run's lock to be released; True when it was. Polls every 0.05 s."""
    run_dir = workspace.root / "runs" / run_id
    deadline = time.monotonic() + timeout_s
    while is_locked(run_dir):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(_POLL_INTERVAL_S, remaining))
    return not is_locked(run_dir)


_INTERFACE_MODES: Mapping[str, tuple[PermissionMode, RunClass]] = {
    "trial": (PermissionMode.WORK_ON_COPY, RunClass.TRIAL),
    "production": (PermissionMode.APPROVE_EACH_WRITE, RunClass.PRODUCTION),
}


def interface_run_settings(mode: str) -> tuple[PermissionMode, RunClass]:
    """The permission mode and run class of an interface run mode (ADR-0007).

    `trial` writes only to a working copy (`work_on_copy`, run class `trial`); `production` writes to the model with
    the engineer's approval of each write (`approve_each_write`, run class `production`). `autonomous_logged` is never
    reached from the interface.

    Raises:
        RunRefusedError: USAGE for `dry_run`, which no permission mode of the harness can honour (each of them writes),
            and for any other value; nothing falls back to another mode.
    """
    if mode == "dry_run":
        raise RunRefusedError(
            RefusalKind.USAGE, "dry_run is not available: every permission mode of the harness writes (ADR-0007)"
        )
    settings = _INTERFACE_MODES.get(mode)
    if settings is None:
        raise RunRefusedError(RefusalKind.USAGE, f"unknown run mode {mode!r}: trial or production")
    return settings


def model_file_fields(workflow: WorkflowDef[Any, Any]) -> tuple[str, ...]:
    """The input fields of `workflow` that name a model file (top-level `PurePath` or `PurePath | None`), in order."""
    return tuple(
        name for name, info in workflow.input_model.model_fields.items() if _unwrap(info.annotation) is PurePath
    )


def check_start(services: RunServices, config: HarnessConfig, workspace: Workspace, request: StartRequest) -> None:
    """Every refusal a start can meet before its engine runs, raised now; nothing is created.

    The checks of `plan_start`; for a workflow with required basis fields, the template and the draft (a missing field
    is refused; the confirmation itself stays with `EngineerPorts.setup`); for a production run, the calc preflight.
    After it passes, `execute` refuses only a basis the setup port does not confirm, and the engine's own errors.

    Raises:
        RunRefusedError: as `plan_start`, plus USAGE for a bad template name or an unreadable basis file and REFUSED
            for missing basis fields or calcs refused for a production run.
        ConfigError: the calc settings are missing (`[calc] max_items`).
    """
    plan = plan_start(services, config, request, "run_" + "0" * 26)
    workflow = plan.workflow_def
    if workflow is not None and workflow.required_basis and services.basis_fields_of is not None:
        _draft(services.basis_fields_of, workflow, request)
    if request.run_class is RunClass.PRODUCTION:
        calc_factory = services.calc_port_factory
        if calc_factory is None:
            raise RunRefusedError(RefusalKind.USAGE, "running workflows is not available in this build")
        store = open_store(services, workspace)
        refusals = calc_factory(config, workspace, store, request.run_class, services.clock, services.ids).preflight(())
        if refusals:
            lines = [f"{item.calc_id} is {item.status.value} ({item.code.value})" for item in refusals]
            raise RunRefusedError(RefusalKind.REFUSED, "calcs refused for a production run: " + "; ".join(lines))


@dataclass(frozen=True)
class RunListing:
    """One run folder of the workspace: its folded state, or why its journal cannot be read.

    Attributes:
        run_id: The folder name, a valid run id.
        view: The journal's `RunView` (status, workflow, times, open request ids), or `None` when it cannot be read.
        error: The journal integrity message when `view` is `None`.
    """

    run_id: str
    view: RunView | None = None
    error: str | None = None


def run_folder(workspace: Workspace, run_id: str) -> Path:
    """The folder of a run that has a journal (where a caller may copy a file it attaches to a request).

    Raises:
        RunRefusedError: NOT_FOUND when `run_id` is not a valid run id or has no journal.
    """
    return _existing_run_dir(workspace, run_id)


def report_path(workspace: Workspace, run_id: str) -> Path:
    """Where `finish` writes the run's report (`<run>/report/report.html`), whether or not the file exists yet.

    The report is written when a `start_run`, `resume_run` or `finish` asked for it and it could be built; a caller
    checks `exists()` before reading it.

    Raises:
        RunRefusedError: NOT_FOUND when `run_id` is not a valid run id or has no journal, as `run_folder`.
    """
    return _existing_run_dir(workspace, run_id) / _REPORT_FILE


def list_runs(workspace: Workspace, *, limit: int | None = None) -> list[RunListing]:
    """The workspace's runs, newest first (by start time, then id), as `eng-harness status` lists them.

    Folders that are not run ids or hold no journal are left out. A journal that cannot be read (it fails
    verification, its schema is not written yet, it is locked, or it changes while it is read) is listed last with its
    error, and the other runs are still listed. `limit` keeps the first entries.
    """
    runs_dir = workspace.root / "runs"
    rows: list[tuple[str, RunListing]] = []
    if runs_dir.is_dir():
        for folder in runs_dir.iterdir():
            if not (folder.is_dir() and is_valid_run_id(folder.name) and (folder / "journal.sqlite").is_file()):
                continue
            try:
                with closing(JournalReader(folder)) as reader:
                    view = reader.run()
            except JournalIntegrityError as error:
                rows.append(("", RunListing(folder.name, error=error.message)))
                continue
            except (sqlite3.Error, OSError) as error:  # a run starting or ending while the list is read
                rows.append(("", RunListing(folder.name, error=f"journal cannot be read: {error}")))
                continue
            rows.append((view.started_at, RunListing(folder.name, view=view)))
    rows.sort(key=lambda row: (row[0], row[1].run_id), reverse=True)
    listed = [row[1] for row in rows]
    return listed if limit is None else listed[:limit]


def open_journal(workspace: Workspace, run_id: str) -> JournalReader:
    """A verified, read-only reader of the run's journal: steps, requests, decisions, events; close it after use.

    Raises:
        RunRefusedError: NOT_FOUND for no such run.
        JournalIntegrityError: the journal fails verification.
    """
    return JournalReader(run_folder(workspace, run_id))


def read_stop_request(workspace: Workspace, run_id: str) -> StopRequest | None:
    """The run's pending stop request (`stop.json`: when and by whom), or `None` when there is none.

    Raises:
        RunRefusedError: NOT_FOUND for no such run.
        ValueError: the stop file is damaged.
    """
    return read_stop(run_folder(workspace, run_id))


@dataclass(frozen=True)
class WorkflowListing:
    """A registered workflow as the run setup lists it.

    Attributes:
        name: The workflow name `StartRequest.workflow` takes.
        version: The registered version.
        description: The registry's description.
        required_basis: The basis paths the run asks to be confirmed (empty: no basis step).
        model_file_fields: The input fields that take a model file (`model_file_fields`).
        allowed_modes: The permission modes the workflow allows; empty allows every mode (spec 0013 AC31).
        options: The JSON schema of the workflow's options model, `{}` when it has none.
        title_en, title_ar, purpose_en, purpose_ar: The workflow's declared title and one-line purpose in English and
            Arabic (`eng_harness._workflow_titles`), copied; empty when none is declared.
    """

    name: str
    version: int
    description: str
    required_basis: tuple[str, ...]
    model_file_fields: tuple[str, ...]
    allowed_modes: tuple[str, ...]
    options: Mapping[str, JsonValue]
    title_en: str = ""
    title_ar: str = ""
    purpose_en: str = ""
    purpose_ar: str = ""


@dataclass(frozen=True)
class TemplateListing:
    """A shipped basis template (spec 0004) as the run setup lists it; `ref` is what `StartRequest.template` takes."""

    name: str
    version: str
    ref: str
    description: str
    status: str  # draft or approved
    synthetic: bool
    extends: str | None
    code_pack: str | None  # "<name> <edition>", recorded and not checked until phase 2


def list_workflows(services: RunServices) -> list[WorkflowListing]:
    """The registered workflows by name, for the run setup (eng-ui linking item 3); internal ones are left out.

    Raises:
        RunRefusedError: USAGE when this build has no workflow registry.
    """
    registry = services.workflow_registry
    if registry is None:
        raise RunRefusedError(RefusalKind.USAGE, "running workflows is not available in this build")
    flows = sorted(
        (b for b in registry.blocks if isinstance(b, WorkflowDef) and not b.internal), key=lambda flow: flow.name
    )
    return [
        WorkflowListing(
            name=flow.name,
            version=flow.version,
            description=flow.description,
            required_basis=flow.required_basis,
            model_file_fields=model_file_fields(flow),
            allowed_modes=flow.allowed_modes,
            options=flow.options_model.model_json_schema() if flow.options_model is not None else {},
            **asdict(workflow_title(flow.name)),
        )
        for flow in flows
    ]


def list_templates() -> list[TemplateListing]:
    """The shipped basis templates by name and version (spec Q22 interim: shipped templates only).

    Raises:
        TemplateInvalid: a shipped template file does not validate (a defect of the build).
    """
    listed: list[TemplateListing] = []
    for template in _template_repository().list():
        meta = template.meta
        pack = None if meta.code_pack is None else f"{meta.code_pack.name} {meta.code_pack.edition}"
        listed.append(
            TemplateListing(
                name=meta.name,
                version=meta.version,
                ref=f"{meta.name}@{meta.version}",
                description=meta.description,
                status=meta.status,
                synthetic=meta.synthetic,
                extends=meta.extends,
                code_pack=pack,
            )
        )
    return sorted(listed, key=lambda item: item.ref)


def draft_basis(
    services: RunServices, workflow: str, *, template: str | None = None, values: EngineerValues | None = None
) -> BasisSetupView | None:
    """The basis draft a start of `workflow` would show, missing rows included; `None` for a workflow without basis.

    The design-basis screen shows it before the run. The run builds the same draft from the same template and
    values, so its `draft_sha256` is the same; the engineer's `BasisSetupAnswer` names the run's own `setup_id` and
    that `draft_sha256`, with the confirmed section names. Nothing is stored.

    Raises:
        RunRefusedError: as `workflow_for_start`; USAGE for a template that is not `NAME@VERSION`.
        TemplateInvalid: the template does not exist.
    """
    flow = workflow_for_start(services, workflow)
    if not flow.required_basis or services.basis_fields_of is None:
        return None
    draft = _build_draft(services.basis_fields_of, flow, template, lambda: values)
    return build_setup_view(draft, workflow=flow.name, setup_id=services.ids.new_ulid())


def _model_files(model: BaseModel, *, check: bool) -> tuple[dict[str, Path], bool]:
    """The model files of the input (base name to path) and its `visible_host` (spec 4.2.2 step 2).

    A model file is the value of a top-level `PurePath` (or `PurePath | None`) field, converted to a `Path`.
    At `run`, the path must be absolute, name an existing file and have a unique base name.
    """
    files: dict[str, Path] = {}
    owner: dict[str, str] = {}
    for name, info in type(model).model_fields.items():
        if _unwrap(info.annotation) is not PurePath:
            continue
        model_file = getattr(model, name)
        if model_file is None:
            continue
        value = Path(model_file)
        if check and not value.is_absolute():
            raise RunRefusedError(RefusalKind.USAGE, f"{value} is not an absolute path (input field {name})")
        if check and not value.is_file():
            raise RunRefusedError(RefusalKind.USAGE, f"{value} is not an existing file (input field {name})")
        if check and value.name in files:
            raise RunRefusedError(
                RefusalKind.USAGE, f"input fields {owner[value.name]} and {name} have the same base name"
            )
        files[value.name], owner[value.name] = value, name
    return files, getattr(model, "visible_host", False) is True


def _template(spec: str | None) -> tuple[ResolvedTemplate | None, TemplateSource | None]:
    if spec is None:
        return None, None
    name, sep, version = spec.partition("@")
    if not (name and sep and version):
        raise RunRefusedError(RefusalKind.USAGE, f"template {spec!r} must have the form NAME@VERSION")
    repo = _template_repository()
    return resolve(repo.get(name, version), repo), repo


def _template_repository() -> TemplateRepository:
    base = Path(templates_pkg.__file__).resolve()
    return TemplateRepository(base.parent / "shipped", base / "user")  # spec Q22 interim: shipped templates only


def _engineer_values(path: Path | None) -> EngineerValues | None:
    if path is None:
        return None
    try:
        return EngineerValues.model_validate(load_strict(path))
    except (ContractError, OSError) as error:
        raise RunRefusedError(RefusalKind.USAGE, f"cannot read the basis file {path.name}: {error}") from error


def _basis_step(
    services: RunServices, workflow: WorkflowDef[Any, Any], request: StartRequest, setup: BasisSetupPort | None,
    store: ResultStore, wait: bool,
) -> str:  # fmt: skip
    """Step 3 of `run`: template and values file to draft, the caller's confirmation and freeze (spec 4.2.2, 4.4.7)."""
    if not workflow.required_basis:
        return _NO_BASIS
    if services.basis_fields_of is None:
        raise RunRefusedError(RefusalKind.USAGE, "a workflow with required basis fields is not available in this build")
    if not wait:
        raise RunRefusedError(
            RefusalKind.AWAITING_ENGINEER, "the basis is confirmed only by a `run` started without `--no-wait`"
        )
    if setup is None:
        raise RunRefusedError(RefusalKind.USAGE, "this caller cannot confirm a basis")
    draft = _draft(services.basis_fields_of, workflow, request)
    view = build_setup_view(draft, workflow=workflow.name, setup_id=services.ids.new_ulid())
    setup.present(view)
    answer = setup.answer(view.setup_id, wait=True)
    if answer is None:
        raise RunRefusedError(RefusalKind.AWAITING_ENGINEER, "basis confirmation did not complete before waiting ended")
    try:
        return freeze(draft, answer, store, services.clock).ref
    except (BasisNotConfirmed, BasisIncomplete) as error:
        raise RunRefusedError(RefusalKind.REFUSED, str(error)) from error


def _draft(basis_fields_of: BasisFieldsOf, workflow: WorkflowDef[Any, Any], request: StartRequest) -> BasisDraft:
    """The basis draft of a start from its template and values. Raises: `RunRefusedError` for missing fields."""
    draft = _build_draft(
        basis_fields_of, workflow, request.template,
        lambda: request.basis_values if request.basis_values is not None else _engineer_values(request.basis_file),
    )  # fmt: skip
    if draft.pending:
        raise RunRefusedError(RefusalKind.REFUSED, f"missing required basis fields: {', '.join(draft.pending)}")
    return draft


def _build_draft(
    basis_fields_of: BasisFieldsOf, workflow: WorkflowDef[Any, Any], template: str | None,
    values: Callable[[], EngineerValues | None],
) -> BasisDraft:  # fmt: skip
    """The basis draft of `workflow` from `template` and `values()`, missing fields included.

    The order is build/v1's: the declaration, then the template, then `values()` (which may read the basis file).
    """
    fields = basis_fields_of(workflow)
    check_declaration(fields, workflow.required_basis)
    resolved, source = _template(template)
    return build_draft(fields, resolved, values(), (), source=source)


async def _drive(
    services: RunServices, built: RunPorts, registry: Registry, config: HarnessConfig, workspace: Workspace,
    store: ResultStore, calc: RunCalcPort, decision: DecisionPort, engineer: EngineerPorts,
    progress_display: RunProgress | None, plan: RunPlan, basis_ref: str, cell: RunIdCell,
) -> RunOutcome:  # fmt: skip
    """Enter the ports, run the engine with the production fan-out and heartbeat, then leave (spec 4.2.2 step 5)."""
    async with built as hosted:
        members: list[ProgressSink] = []
        if progress_display is not None:
            members.append(progress_display)
        members.extend(engineer.progress)
        fanout = IsolatingFanOut(members, cell=cell)
        ports = RunPortSet(
            tool=hosted.tool_port, host=hosted.host_port, calc=calc, basis=StoreBasisPort(store),
            approvals=engineer.approvals, inputs=engineer.inputs, decision=decision,
            progress=fanout, run_control=FileRunControl(workspace.root / "runs"),
        )  # fmt: skip
        engine = services.engine_factory(
            workspace, registry, ports, store, engine_settings(config), services.clock, services.ids
        )
        beat: asyncio.Task[None] | None = None
        if progress_display is not None:
            beat = asyncio.create_task(progress_display.beside(), name="eng-harness-heartbeat")
            await asyncio.sleep(0)  # let `beside` start before the engine runs
        try:
            if plan.resume:
                return await engine.resume(plan.run_id)
            request = plan.request
            if request is None:
                raise RuntimeError("a start plan without its request")
            given = _ref_files.stored_input(request.input, request.ref_files, store, services.clock)
            return await engine.start(
                RunRequest(
                    workflow=plan.workflow, input=given, basis_ref=basis_ref, mode=request.mode,
                    run_class=plan.run_class, run_id=plan.run_id,
                )
            )  # fmt: skip
        finally:
            if beat is not None:
                beat.cancel()
                with suppress(asyncio.CancelledError):
                    await beat


def _write_report(
    services: RunServices, reader: JournalReader, store: ResultStore, config: HarnessConfig, run_dir: Path,
    warn: Callable[[str], None] | None,
) -> Path | None:  # fmt: skip
    """`<run>/report/report.html`; a report that cannot be built is a warning, never a change of the exit code."""
    path = run_dir / _REPORT_FILE
    try:
        write_report(build_report(reader, store, release_marks(config), services.clock, __version__), path)
    except (ReportError, ContractError) as error:
        if warn is not None:
            warn(f"the report was not written: {error}")
        return None
    return path


def _existing_run_dir(workspace: Workspace, run_id: str) -> Path:
    """The run folder of a valid `run_id` that holds a journal. Raises: `RunRefusedError(NOT_FOUND)` otherwise."""
    run_dir = workspace.root / "runs" / run_id
    if not is_valid_run_id(run_id) or not (run_dir / "journal.sqlite").is_file():
        raise RunRefusedError(RefusalKind.NOT_FOUND, f"no run {run_id}")
    return run_dir


__all__ = [
    "EngineerPorts",
    "PendingRequest",
    "RefusalKind",
    "RequestState",
    "RunListing",
    "RunPlan",
    "RunProgress",
    "RunRefusedError",
    "RunResult",
    "RunServices",
    "StartRequest",
    "StopOutcome",
    "TemplateListing",
    "WorkflowListing",
    "check_start",
    "clear_stop",
    "draft_basis",
    "execute",
    "finish",
    "interface_run_settings",
    "is_running",
    "is_valid_run_id",
    "list_runs",
    "list_templates",
    "list_workflows",
    "load_providers",
    "model_file_fields",
    "new_run_id",
    "open_journal",
    "open_store",
    "plan_resume",
    "plan_start",
    "read_stop_request",
    "report_path",
    "request_stop",
    "resume_run",
    "run_folder",
    "start_run",
    "wait_stopped",
    "workflow_for_start",
]
