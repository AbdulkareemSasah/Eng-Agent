"""Commands `run` and `resume` (spec 0006 sections 4.2.1, 4.2.2, 4.2.3, 4.4.8; plan 0006 T14, T14c and T16b).

Purpose: validate the request, the answers file and the model files without creating anything, build the ports, check
the calcs of a production run, enter the ports around `Engine.start` or `Engine.resume`, run the heartbeat beside the
engine (T16b), remove the stop file the run process owns, write the report and map the outcome to the exit code. Units:
none. Errors: every failure is printed on standard error and becomes an exit code; the engine's exceptions map as
spec 4.2.3 says and an unexpected one is `INTERNAL` with an error id (the journal is intact).
"""

import asyncio
import json
import logging
import re
from argparse import Namespace
from collections.abc import Awaitable, Callable, Mapping
from contextlib import closing, suppress
from dataclasses import dataclass, field
from pathlib import Path, PurePath
from typing import TYPE_CHECKING, Any, cast

from eng_contract.canonical import canonical_json
from eng_contract.errors import ContractError
from eng_contract.store import ResultStore, Workspace
from pydantic import BaseModel, JsonValue, ValidationError

from eng_harness import __version__, errors
from eng_harness import templates as templates_pkg
from eng_harness._kinds import HARNESS_KINDS
from eng_harness._text import sanitize_terminal
from eng_harness.basis import (
    BasisIncomplete,
    BasisNotConfirmed,
    EngineerValues,
    StoreBasisPort,
    build_draft,
    build_setup_view,
    check_declaration,
    freeze,
)
from eng_harness.block import Registry, WorkflowDef
from eng_harness.cli._config import HarnessConfig
from eng_harness.cli._control import FileRunControl, remove_stop
from eng_harness.cli._exit import ExitCode, Outcome, exit_code_for, exit_code_for_error
from eng_harness.cli._options import _unwrap, parse_options
from eng_harness.cli._parser import UsageError
from eng_harness.cli._signals import install_interrupt_handler
from eng_harness.cli._wiring import (
    EngineLike,
    FileAnswers,
    IsolatingFanOut,
    PageSession,
    RunIdCell,
    RunPortSet,
    engine_settings,
    heartbeat_run_dir,
    open_workspace,
    release_marks,
)
from eng_harness.engine import PermissionMode, RunOutcome, RunRequest, RunStatus
from eng_harness.journal import Event, JournalReader
from eng_harness.journal import _events as ev
from eng_harness.ports import DecisionPort, ProgressSink, RunClass
from eng_harness.progress import ExpectedTimes, Heartbeat, Mode, ProgressRenderer, TerminalProgress
from eng_harness.report import ReportError, build_report, write_report
from eng_harness.servers import ConfigError
from eng_harness.tasklog._runlink import refusal_text, resolve_task_id
from eng_harness.templates import ResolvedTemplate, TemplateRepository, TemplateSource, resolve
from eng_harness.templates._yaml import load_strict

if TYPE_CHECKING:
    from eng_harness.cli import CliDeps, RunCalcPort, RunPorts

_LOG = logging.getLogger("eng_harness.cli")
_RUN_ID = re.compile(r"^run_[0-7][0-9A-HJKMNP-TV-Z]{25}$")
_NO_BASIS = "res_" + "0" * 26  # the basis_ref of a workflow that declares no required basis field (spec Q23, interim)
_MODES: dict[str, Mode] = {"tty": "terminal", "plain": "plain", "json": "json"}


class _RefusedError(Exception):
    """The command ends before any run exists: `code` is its exit code."""

    def __init__(self, code: ExitCode, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class _Plan:
    """What the command asks of the engine: `call` starts or resumes; `run_id` is known only for `resume`.

    `files` and `visible` are what the port builder gets from the input (spec 4.2.2 step 2); `asked` holds, at `resume`
    and only with `--answers`, each request the journal opened: its kind and whether it is answered.
    """

    workflow: str
    run_class: RunClass
    call: Callable[[EngineLike, str], Awaitable[RunOutcome]]
    workflow_def: WorkflowDef[Any, Any] | None = None
    run_id: str | None = None
    files: Mapping[str, Path] = field(default_factory=dict)
    visible: bool = False
    asked: Mapping[str, tuple[str, bool]] = field(default_factory=dict)


def run_command(args: Namespace, deps: CliDeps) -> int:
    """`run WORKFLOW`: spec 4.2.2 steps 1, 2, 4, 5 and 6."""
    return _command(args, deps, resume=False)


def resume_command(args: Namespace, deps: CliDeps) -> int:
    """`resume RUN_ID`: spec 4.2.2 steps 1, 5 and 6 with `Engine.resume`."""
    return _command(args, deps, resume=True)


def _say(deps: CliDeps, text: str) -> None:
    deps.stderr.write(f"eng-harness: {sanitize_terminal(text)}\n")


def _link_start(
    deps: CliDeps, config: HarnessConfig, workspace: Workspace, task_id: str | None, cell: RunIdCell, workflow: str
) -> None:
    """Attach the run to its task once the run id exists (spec 0015 4.5.3); a no-op without a `[tasklog]` section."""
    if task_id is None or deps.task_attach is None or config.tasklog is None or cell.run_id is None:
        return
    deps.task_attach(
        workspace.root, config.tasklog, task_id, cell.run_id, deps.clock, deps.ids, opening=True, workflow=workflow
    )


def _link_exit(
    deps: CliDeps, config: HarnessConfig, workspace: Workspace, task_id: str | None, cell: RunIdCell
) -> None:
    """Attach the run to its task at exit, every outcome included (spec 0015 4.5.3); never changes the outcome."""
    if task_id is None or deps.task_attach is None or config.tasklog is None or cell.run_id is None:
        return
    deps.task_attach(workspace.root, config.tasklog, task_id, cell.run_id, deps.clock, deps.ids)


def _command(args: Namespace, deps: CliDeps, *, resume: bool) -> int:
    registry, port_builder, calc_factory = deps.workflow_registry, deps.port_builder, deps.calc_port_factory
    assembler, decision_factory, policies = deps.decision_assembler, deps.decision_port_factory, deps.point_policies
    if (
        registry is None
        or port_builder is None
        or calc_factory is None
        or assembler is None
        or decision_factory is None
        or policies is None
    ):
        _say(deps, f"command {args.command} is not available in this build")
        return ExitCode.USAGE
    try:
        workspace = open_workspace(deps.environ)
    except ContractError as error:  # a LocalWorkspaceError: nothing is created
        _say(deps, f"{error.detail.message} ({error.detail.hint})")
        return ExitCode.USAGE
    valid_id = resume and _RUN_ID.fullmatch(args.run_id) is not None
    if valid_id:  # before step 1 and before installing signal handler: a file written later is kept (spec 4.4.8)
        remove_stop(workspace.root / "runs" / args.run_id)
    config: HarnessConfig = args.config_data
    task_id = resolve_task_id(config.tasklog, getattr(args, "task", None), deps.environ, workspace.root)
    refusal = refusal_text(config.tasklog, task_id)
    if refusal is not None:  # before any run folder exists (spec 0015 4.5.3, AC28)
        _say(deps, refusal)
        return ExitCode.USAGE
    cell = RunIdCell(workspace.root / "runs", args.run_id if valid_id else None)
    store = ResultStore(workspace, HARNESS_KINDS, deps.ids, deps.clock)
    try:
        with install_interrupt_handler(cell, deps.clock, deps.stdout, deps.stderr):
            providers = deps.providers_loader(config.providers)
            if resume:
                plan = _resume_plan(args, workspace, registry, store)
            else:  # step 1 (AC66): the run id is drawn, filled and shown before any port is built
                run_id = f"run_{deps.ids.new_ulid()}"
                cell.fill(run_id)
                _announce_run_id(args, deps, run_id)
                plan = _run_plan(args, deps, registry, config, run_id)
            _link_start(deps, config, workspace, task_id, cell, plan.workflow)
            answers = _answers(args, config, plan, resume=resume)
            try:
                built = port_builder(
                    config, workspace, store, cell.folder, deps.clock, deps.ids, files=plan.files, visible=plan.visible
                )
            except errors.NotImplementedGap as gap:  # gap H-G8: the usage exit is returned here (spec 4.2.2 step 2)
                raise _RefusedError(ExitCode.USAGE, gap.message) from gap
            page = PageSession(
                config=config, store=store, runs_dir=workspace.root / "runs", cell=cell, clock=deps.clock,
                wait_timeout_s=args.wait_timeout, no_wait=args.no_wait, no_browser=args.no_browser,
                opener=deps.opener, stderr=deps.stderr, answers=answers, answers_once=not resume,
                terminal_writer=deps.terminal_writer, setups_dir=workspace.root / "setups",
            )  # fmt: skip
            progress: TerminalProgress | None = None
            try:
                basis_ref = (
                    _NO_BASIS
                    if resume or plan.workflow_def is None
                    else _basis_step(args, deps, plan.workflow_def, page, store)
                )
                calc = calc_factory(config, workspace, store, plan.run_class, deps.clock, deps.ids)
                # The workflow declares no calcs, so nothing is listed until it does; `run` refuses an unapproved calc
                # at its step all the same (spec 0003 AC11).
                refusals = calc.preflight(()) if not resume and plan.run_class is RunClass.PRODUCTION else []
                if refusals:
                    lines = [f"{item.calc_id} is {item.status.value} ({item.code.value})" for item in refusals]
                    raise _RefusedError(ExitCode.REFUSED, "calcs refused for a production run: " + "; ".join(lines))
                runtime = assembler(providers, config.decisions, workspace, policies)
                for warning in runtime.warnings:
                    _say(deps, warning)
                decision = decision_factory(runtime, config, workspace, deps.clock, deps.ids)
                progress = _progress(args, deps, config, workspace, plan.workflow)
                parts = _PortParts(calc, page, progress, decision)
                outcome = asyncio.run(
                    _drive(deps, built, registry, config, workspace, store, parts, plan, basis_ref, cell)
                )
            finally:
                page.close()
                if progress is not None:
                    progress.close()
            if args.answers is not None and not page.answers_used:
                _say(deps, "the --answers file was not used: no data request took it")
            return _finish(args, deps, config, workspace, store, plan.workflow, outcome)
    except _RefusedError as refused:
        _say(deps, str(refused))
        return refused.code
    except Exception as error:
        return _failed(deps, error)
    finally:
        _link_exit(deps, config, workspace, task_id, cell)


@dataclass(frozen=True)
class _PortParts:
    """The ports the command builds itself (the host ports come from the port builder)."""

    calc: RunCalcPort
    page: PageSession
    progress: TerminalProgress | None
    decision: DecisionPort


def _run_plan(args: Namespace, deps: CliDeps, registry: Registry, config: HarnessConfig, run_id: str) -> _Plan:
    """Steps 1 and 2 of `run`: the workflow, the input and the options; nothing is created."""
    workflow = next((b for b in registry.blocks if isinstance(b, WorkflowDef) and b.name == args.workflow), None)
    if workflow is None:
        raise _RefusedError(ExitCode.REFUSED, f"workflow {args.workflow!r} is not registered")
    if workflow.required_basis and deps.basis_fields_of is None:
        raise _RefusedError(ExitCode.USAGE, "a workflow with required basis fields is not available in this build")
    data, model = _load_input(args, workflow)
    files, visible = _model_files(model, check=True)
    mode = PermissionMode(args.mode or config.engine.default_mode)
    run_class = RunClass(args.run_class)

    def start(engine: EngineLike, basis_ref: str) -> Awaitable[RunOutcome]:
        return engine.start(
            RunRequest(
                workflow=workflow.name,
                input=data,
                basis_ref=basis_ref,
                mode=mode,
                run_class=run_class,
                run_id=run_id,
            )
        )

    return _Plan(workflow.name, run_class, start, workflow, None, files, visible)


def _template(spec: str | None) -> tuple[ResolvedTemplate | None, TemplateSource | None]:
    if spec is None:
        return None, None
    name, sep, version = spec.partition("@")
    if not (name and sep and version):
        raise _RefusedError(ExitCode.USAGE, f"template {spec!r} must have the form NAME@VERSION")
    base = Path(templates_pkg.__file__).resolve()
    repo = TemplateRepository(base.parent / "shipped", base / "user")  # spec Q22 interim: shipped templates only
    return resolve(repo.get(name, version), repo), repo


def _engineer_values(path: Path | None) -> EngineerValues | None:
    if path is None:
        return None
    try:
        return EngineerValues.model_validate(load_strict(path))
    except (ContractError, OSError) as error:
        raise _RefusedError(ExitCode.USAGE, f"cannot read the basis file {path.name}: {error}") from error


def _basis_step(
    args: Namespace, deps: CliDeps, workflow: WorkflowDef[Any, Any], page: PageSession, store: ResultStore
) -> str:
    """Step 3 of `run`: template and values file to draft, page confirmation and freeze (spec 4.2.2, 4.4.7)."""
    if not workflow.required_basis:
        return _NO_BASIS
    if deps.basis_fields_of is None:
        raise _RefusedError(ExitCode.USAGE, "a workflow with required basis fields is not available in this build")
    if args.no_wait:
        raise _RefusedError(
            ExitCode.AWAITING_ENGINEER, "the basis is confirmed only by a `run` started without `--no-wait`"
        )
    fields = deps.basis_fields_of(workflow)
    check_declaration(fields, workflow.required_basis)
    resolved, source = _template(args.template)
    draft = build_draft(fields, resolved, _engineer_values(args.basis), (), source=source)
    if draft.pending:
        raise _RefusedError(ExitCode.REFUSED, f"missing required basis fields: {', '.join(draft.pending)}")
    view = build_setup_view(draft, workflow=workflow.name, setup_id=deps.ids.new_ulid())
    page.setup.present(view)
    answer = page.setup.answer(view.setup_id, wait=True)
    if answer is None:
        raise _RefusedError(ExitCode.AWAITING_ENGINEER, "basis confirmation did not complete before waiting ended")
    try:
        return freeze(draft, answer, store, deps.clock).ref
    except (BasisNotConfirmed, BasisIncomplete) as error:
        raise _RefusedError(ExitCode.REFUSED, str(error)) from error


def _load_input(args: Namespace, workflow: WorkflowDef[Any, Any]) -> tuple[dict[str, JsonValue], BaseModel]:
    try:
        data = json.loads(args.input.read_text(encoding="utf-8-sig")) if args.input is not None else {}
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise _RefusedError(ExitCode.USAGE, f"cannot read the input file {args.input.name}: {error}") from error
    if not isinstance(data, dict):
        raise _RefusedError(ExitCode.USAGE, "the input file must hold one JSON object")
    data |= parse_options(workflow.options_model, args.extra)
    try:
        model = workflow.input_model.model_validate_json(canonical_json(data), strict=True)
    except ValidationError as error:
        first = error.errors()[0]
        where = ".".join(str(part) for part in first["loc"])
        raise _RefusedError(
            ExitCode.USAGE, f"the input does not fit {workflow.name}: {where}: {first['msg']}"
        ) from error
    return data, model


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
            raise _RefusedError(ExitCode.USAGE, f"{value} is not an absolute path (input field {name})")
        if check and not value.is_file():
            raise _RefusedError(ExitCode.USAGE, f"{value} is not an existing file (input field {name})")
        if check and value.name in files:
            raise _RefusedError(ExitCode.USAGE, f"input fields {owner[value.name]} and {name} have the same base name")
        files[value.name], owner[value.name] = value, name
    return files, getattr(model, "visible_host", False) is True


def _resume_plan(args: Namespace, workspace: Workspace, registry: Registry, store: ResultStore) -> _Plan:
    """Step 1 of `resume`: the run's header and input, read before `Engine.resume` (run class, model files)."""
    run_dir = workspace.root / "runs" / args.run_id
    if not _RUN_ID.fullmatch(args.run_id) or not (run_dir / "journal.sqlite").is_file():
        raise _RefusedError(ExitCode.NOT_FOUND, f"no run {args.run_id}")
    with closing(JournalReader(run_dir)) as reader:
        header = reader.header()
        events = reader.events() if args.answers is not None else []
    asked: dict[str, tuple[str, bool]] = {}
    for event in events:
        if isinstance(event.payload, ev.InputRequested):
            asked[event.payload.request_id] = (event.payload.kind, False)
        elif isinstance(event.payload, ev.InputProvided) and event.payload.request_id in asked:
            asked[event.payload.request_id] = (asked[event.payload.request_id][0], True)
    workflow = next((b for b in registry.blocks if isinstance(b, WorkflowDef) and b.name == header.workflow), None)
    if workflow is None:
        raise _RefusedError(ExitCode.REFUSED, f"workflow {header.workflow!r} is not registered")
    try:  # the input the run was started with (engine `input_ref`); a moved original is not checked
        stored = canonical_json(store.payload(header.input_ref)["value"])
        files, visible = _model_files(workflow.input_model.model_validate_json(stored, strict=True), check=False)
    except ValidationError as error:
        raise _RefusedError(
            ExitCode.REFUSED, f"the stored input of run {args.run_id} no longer fits the workflow"
        ) from error
    run_class, call = RunClass(header.run_class), lambda engine, _basis_ref: engine.resume(args.run_id)
    return _Plan(header.workflow, run_class, call, None, args.run_id, files, visible, asked)


def _answers(args: Namespace, config: HarnessConfig, plan: _Plan, *, resume: bool) -> FileAnswers | None:
    """Step 2: the `--answers` file as the function that names the object for a request (spec 4.2.1, AC46, AC64).

    `run` hands the whole object to the first data request; `resume` takes the object keyed by request id, or as it
    stands when exactly one data request is pending. Anything the journal shows is not a pending data request is
    refused here, before the engine is called.
    """
    if args.answers is None:
        return None
    try:
        given = json.loads(args.answers.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise _RefusedError(ExitCode.USAGE, f"cannot read the answers file {args.answers.name}: {error}") from error
    if not isinstance(given, dict):
        raise _RefusedError(ExitCode.USAGE, "the answers file must hold one JSON object")
    payload = cast("dict[str, JsonValue]", given)
    if config.engine.engineer is None:
        raise _RefusedError(
            ExitCode.USAGE, "--answers needs the engineer's name: set [engine] engineer in harness.toml"
        )
    if not resume:
        return lambda _: payload
    pending = [rid for rid, (kind, answered) in plan.asked.items() if kind == "block" and not answered]
    if len(pending) == 1 and not payload.keys() & plan.asked.keys():
        return lambda rid: payload if rid == pending[0] else None
    for key, value in payload.items():
        if key not in plan.asked:
            raise _RefusedError(ExitCode.USAGE, f"no pending data request {key} in the run")
        kind, answered = plan.asked[key]
        if kind != "block":
            raise _RefusedError(ExitCode.USAGE, f"request {key} is not a data request: it is answered on the page")
        if answered:
            raise _RefusedError(ExitCode.USAGE, f"no pending data request {key} in the run")
        if not isinstance(value, dict):
            raise _RefusedError(ExitCode.USAGE, f"the answer for {key} must be a JSON object")
    return lambda rid: cast("Mapping[str, JsonValue] | None", payload.get(rid))


def _progress_mode(args: Namespace, deps: CliDeps) -> Mode | None:
    """The resolved progress mode (spec 4.3): `None` for `off`; `auto` is `terminal` on a terminal, else `plain`."""
    if args.progress == "off":
        return None
    return _MODES.get(args.progress) or ("terminal" if deps.stderr.isatty() else "plain")


def _announce_run_id(args: Namespace, deps: CliDeps, run_id: str) -> None:
    """The run id line on standard error before any port is built (spec 4.2.2 step 1, AC66, amendment B-664)."""
    mode = _progress_mode(args, deps)
    if mode == "json":  # one object, its `at` formatted as the json progress lines format theirs
        deps.stderr.write(json.dumps({"at": deps.clock.now(), "event": "run_id", "run_id": run_id}) + "\n")
    elif mode is not None:  # terminal and plain
        deps.stderr.write(f"run id: {run_id}\n")


def _progress(
    args: Namespace, deps: CliDeps, config: HarnessConfig, workspace: Workspace, workflow: str
) -> TerminalProgress | None:
    mode = _progress_mode(args, deps)
    if mode is None:
        return None
    renderer = ProgressRenderer(mode, ExpectedTimes.build(workspace.root, workflow, config.progress))
    return TerminalProgress(renderer, deps.stderr, mode=mode, queue_lines=config.progress.queue_lines)


async def _drive(
    deps: CliDeps, built: RunPorts, registry: Registry, config: HarnessConfig, workspace: Workspace,
    store: ResultStore, parts: _PortParts, plan: _Plan, basis_ref: str, cell: RunIdCell,
) -> RunOutcome:  # fmt: skip
    """Enter the ports, run the engine with the production fan-out and heartbeat, then leave (spec 4.2.2 step 5)."""
    async with built as hosted:
        members: list[ProgressSink] = []
        if parts.progress is not None:
            members.append(parts.progress)
        members.append(parts.page.page.hub)
        progress = IsolatingFanOut(members, cell=cell)
        ports = RunPortSet(
            tool=hosted.tool_port, host=hosted.host_port, calc=parts.calc, basis=StoreBasisPort(store),
            approvals=parts.page.approvals, inputs=parts.page.inputs, decision=parts.decision,
            progress=progress, run_control=FileRunControl(workspace.root / "runs"),
        )  # fmt: skip
        engine = deps.engine_factory(workspace, registry, ports, store, engine_settings(config), deps.clock, deps.ids)
        beat: asyncio.Task[None] | None = None
        if parts.progress is not None:
            heartbeat = Heartbeat(
                parts.progress, deps.clock, interval_s=config.progress.heartbeat_s,
                run_dir=heartbeat_run_dir(cell),
            )  # fmt: skip
            beat = asyncio.create_task(heartbeat.run(), name="eng-harness-heartbeat")
        try:
            return await plan.call(engine, basis_ref)
        finally:
            if beat is not None:
                beat.cancel()
                with suppress(asyncio.CancelledError):
                    await beat


def _finish(
    args: Namespace, deps: CliDeps, config: HarnessConfig, workspace: Workspace, store: ResultStore, workflow: str,
    outcome: RunOutcome,
) -> int:  # fmt: skip
    """Step 6: remove the stop file, write the report, print the summary and map the outcome to the exit code."""
    run_dir = workspace.root / "runs" / outcome.run_id
    remove_stop(run_dir)
    with closing(JournalReader(run_dir)) as reader:
        events = reader.events()
        report = None if args.no_report else _write_report(deps, reader, store, config, run_dir)
    code = exit_code_for(_outcome(outcome, events))
    titles = {
        e.payload.request_id: e.payload.title
        for e in events
        if isinstance(e.payload, ev.ApprovalRequested | ev.InputRequested)
    }
    pending = [{"request_id": rid, "title": sanitize_terminal(titles.get(rid, rid))} for rid in outcome.pending]
    escalation = None
    if outcome.escalation is not None:
        escalation = {"reason": outcome.escalation.reason, "detail": sanitize_terminal(outcome.escalation.detail)}
    if args.json:
        result = {
            "run_id": outcome.run_id, "workflow": workflow, "status": outcome.status.value, "exit_code": int(code),
            "pending": pending, "escalation": escalation, "report": None if report is None else str(report),
        }  # fmt: skip
        deps.stdout.write(json.dumps(result, ensure_ascii=False) + "\n")
        return code
    lines = [f"run {outcome.run_id} ({sanitize_terminal(workflow)}): {outcome.status.value}"]
    lines += [f"waiting for you: {item['title']} [{item['request_id']}]" for item in pending]
    if escalation is not None:
        lines.append(f"needs the engineer: {escalation['reason']}: {escalation['detail']}")
    if outcome.status is not RunStatus.COMPLETED and outcome.status is not RunStatus.FAILED:
        lines.append(f"resume with: eng-harness resume {outcome.run_id}")
    if report is not None:
        lines.append(f"report: {report}")
    deps.stdout.write("\n".join(lines) + "\n")
    return code


def _write_report(
    deps: CliDeps, reader: JournalReader, store: ResultStore, config: HarnessConfig, run_dir: Path
) -> Path | None:
    """`<run>/report/report.html`; a report that cannot be built is a warning, never a change of the exit code."""
    path = run_dir / "report" / "report.html"
    try:
        write_report(build_report(reader, store, release_marks(config), deps.clock, __version__), path)
    except (ReportError, ContractError) as error:
        _say(deps, f"the report was not written: {error}")
        return None
    return path


def _outcome(outcome: RunOutcome, events: list[Event]) -> Outcome:
    """The command's outcome: a pause is told apart by the reason of the journal's `run_paused`."""
    match outcome.status:
        case RunStatus.COMPLETED:
            return Outcome.COMPLETED
        case RunStatus.FAILED:
            return Outcome.FAILED
        case RunStatus.NEEDS_ENGINEER:
            return Outcome.NEEDS_ENGINEER
    last = events[-1].payload if events else None
    reason = last.reason if isinstance(last, ev.RunPaused) else "awaiting_approval"
    return {
        "stop_requested": Outcome.PAUSED_STOP_REQUESTED, "awaiting_input": Outcome.PAUSED_AWAITING_INPUT,
    }.get(reason, Outcome.PAUSED_AWAITING_APPROVAL)  # fmt: skip


def _failed(deps: CliDeps, error: Exception) -> int:
    """Print the error and return its exit code (spec 4.2.3); an unexpected one names an error id."""
    if isinstance(error, UsageError):
        deps.stderr.write(f"{sanitize_terminal(str(error))}\n")
        return ExitCode.USAGE
    if isinstance(error, ConfigError):
        _say(deps, f"configuration error: {error}")
        return ExitCode.USAGE
    if isinstance(error, errors.RunRefused | errors.RunLocked | errors.JournalIntegrityError):
        _say(deps, f"{error.code}: {error.message}")
        return exit_code_for_error(str(error.code))
    if isinstance(error, ContractError):
        _say(deps, f"{error.detail.code}: {error.detail.message}")
        return exit_code_for_error(str(error.detail.code))
    error_id = f"err_{deps.ids.new_ulid()}"
    _LOG.error("error id %s", error_id, exc_info=error)
    _say(deps, f"internal error {error_id} ({type(error).__name__}); the journal is intact and can be resumed")
    return exit_code_for(Outcome.UNEXPECTED)
