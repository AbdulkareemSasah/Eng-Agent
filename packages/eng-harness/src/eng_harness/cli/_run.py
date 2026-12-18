"""Commands `run` and `resume` (spec 0006 sections 4.2.1, 4.2.2, 4.2.3, 4.4.8; plan 0006 T14, T14c and T16b).

Purpose: the terminal face of a run: validate the request, the answers file and the model files without creating
anything, bring the page ports, announce the run id, print the summary and map the outcome to the exit code. The
start, resume and stop logic itself lives in `eng_harness.cli._runlayer`, shared with the desktop interface through
`eng_harness.runs`. Units: none. Errors: every failure is printed on standard error and becomes an exit code; the
engine's exceptions map as spec 4.2.3 says and an unexpected one is `INTERNAL` with an error id (the journal is
intact).
"""

import json
import logging
from argparse import Namespace
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, cast

from eng_contract.errors import ContractError
from eng_contract.store import Workspace
from pydantic import JsonValue

from eng_harness import errors
from eng_harness._text import sanitize_terminal
from eng_harness.block import WorkflowDef
from eng_harness.cli._config import HarnessConfig
from eng_harness.cli._exit import ExitCode, Outcome, exit_code_for, exit_code_for_error
from eng_harness.cli._options import parse_options
from eng_harness.cli._parser import UsageError
from eng_harness.cli._runlayer import (
    EngineerPorts,
    RefusalKind,
    RunPlan,
    RunRefusedError,
    RunResult,
    StartRequest,
    clear_stop,
    execute,
    finish,
    is_valid_run_id,
    load_providers,
    new_run_id,
    open_store,
    plan_resume,
    plan_start,
    workflow_for_start,
)
from eng_harness.cli._signals import install_interrupt_handler
from eng_harness.cli._wiring import FileAnswers, PageSession, RunIdCell, heartbeat_run_dir, open_workspace
from eng_harness.engine import PermissionMode, RunOutcome, RunStatus
from eng_harness.journal import Event
from eng_harness.ports import RunClass
from eng_harness.progress import ExpectedTimes, Heartbeat, Mode, ProgressRenderer, TerminalProgress
from eng_harness.servers import ConfigError
from eng_harness.tasklog._runlink import refusal_text, resolve_task_id

if TYPE_CHECKING:
    from eng_harness.cli import CliDeps

_LOG = logging.getLogger("eng_harness.cli")
_MODES: dict[str, Mode] = {"tty": "terminal", "plain": "plain", "json": "json"}
_REFUSAL_EXIT: dict[RefusalKind, ExitCode] = {
    RefusalKind.USAGE: ExitCode.USAGE,
    RefusalKind.REFUSED: ExitCode.REFUSED,
    RefusalKind.NOT_FOUND: ExitCode.NOT_FOUND,
    RefusalKind.AWAITING_ENGINEER: ExitCode.AWAITING_ENGINEER,
}


class _RefusedError(Exception):
    """The command ends before any run exists: `code` is its exit code."""

    def __init__(self, code: ExitCode, message: str) -> None:
        super().__init__(message)
        self.code = code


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
    valid_id = resume and is_valid_run_id(args.run_id)
    if valid_id:  # before step 1 and before installing signal handler: a file written later is kept (spec 4.4.8)
        clear_stop(workspace, args.run_id)
    config: HarnessConfig = args.config_data
    task_id = resolve_task_id(config.tasklog, getattr(args, "task", None), deps.environ, workspace.root)
    refusal = refusal_text(config.tasklog, task_id)
    if refusal is not None:  # before any run folder exists (spec 0015 4.5.3, AC28)
        _say(deps, refusal)
        return ExitCode.USAGE
    cell = RunIdCell(workspace.root / "runs", args.run_id if valid_id else None)
    store = open_store(deps, workspace)
    try:
        with install_interrupt_handler(cell, deps.clock, deps.stdout, deps.stderr):
            providers = load_providers(deps, config)
            if resume:
                plan = plan_resume(deps, workspace, store, args.run_id, with_requests=args.answers is not None)
            else:  # step 1 (AC66): the run id is drawn, filled and shown before any port is built
                run_id = new_run_id(deps)
                cell.fill(run_id)
                _announce_run_id(args, deps, run_id)
                workflow = workflow_for_start(deps, args.workflow)
                data = _input_data(args, workflow)
                request = StartRequest(
                    workflow=args.workflow,
                    input=data,
                    mode=PermissionMode(args.mode or config.engine.default_mode),
                    run_class=RunClass(args.run_class),
                    template=args.template,
                    basis_file=args.basis,
                )  # fmt: skip
                plan = plan_start(deps, config, request, run_id)
            _link_start(deps, config, workspace, task_id, cell, plan.workflow)
            answers = _answers(args, config, plan, resume=resume)
            page = PageSession(
                config=config, store=store, runs_dir=workspace.root / "runs", cell=cell, clock=deps.clock,
                wait_timeout_s=args.wait_timeout, no_wait=args.no_wait, no_browser=args.no_browser,
                opener=deps.opener, stderr=deps.stderr, answers=answers, answers_once=not resume,
                terminal_writer=deps.terminal_writer, setups_dir=workspace.root / "setups",
            )  # fmt: skip
            try:
                outcome = execute(
                    deps, config, workspace, store, providers, plan,
                    EngineerPorts(page.approvals, page.inputs, page.setup, (page.page.hub,)),
                    cell, wait=not args.no_wait, warn=lambda line: _say(deps, line),
                    progress=lambda: _terminal_feed(args, deps, config, workspace, plan, cell),
                )  # fmt: skip
            finally:
                page.close()
            if args.answers is not None and not page.answers_used:
                _say(deps, "the --answers file was not used: no data request took it")
            result = finish(
                deps, config, workspace, store, outcome, workflow=plan.workflow, report=not args.no_report,
                warn=lambda line: _say(deps, line),
            )  # fmt: skip
            return _finish(args, deps, result)
    except _RefusedError as refused:
        _say(deps, str(refused))
        return refused.code
    except RunRefusedError as refused:
        _say(deps, str(refused))
        return _REFUSAL_EXIT[refused.kind]
    except Exception as error:
        return _failed(deps, error)
    finally:
        _link_exit(deps, config, workspace, task_id, cell)


class _TerminalFeed:
    """The terminal display as the run layer's `RunProgress`: `emit` delegates, `beside` beats the heartbeat."""

    def __init__(self, progress: TerminalProgress, deps: CliDeps, config: HarnessConfig, cell: RunIdCell) -> None:
        self._progress, self._deps, self._config, self._cell = progress, deps, config, cell

    def emit(self, event: Event) -> None:
        """Format `event` and queue its lines, exactly as the wrapped display does."""
        self._progress.emit(event)

    async def beside(self) -> None:
        """Beat the heartbeat beside the engine until cancelled."""
        heartbeat = Heartbeat(
            self._progress, self._deps.clock, interval_s=self._config.progress.heartbeat_s,
            run_dir=heartbeat_run_dir(self._cell),
        )  # fmt: skip
        await heartbeat.run()

    def close(self) -> None:
        """Stop the display, draining its queued lines."""
        self._progress.close()


def _terminal_feed(
    args: Namespace, deps: CliDeps, config: HarnessConfig, workspace: Workspace, plan: RunPlan, cell: RunIdCell
) -> _TerminalFeed | None:
    """The progress display of this command as a `_TerminalFeed`, or `None` when progress is off."""
    progress = _progress(args, deps, config, workspace, plan.workflow)
    return None if progress is None else _TerminalFeed(progress, deps, config, cell)


def _input_data(args: Namespace, workflow: WorkflowDef[Any, Any]) -> dict[str, JsonValue]:
    """The input file's object with the command-line options applied; the fit is checked by `plan_start`."""
    try:
        data = json.loads(args.input.read_text(encoding="utf-8-sig")) if args.input is not None else {}
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise _RefusedError(ExitCode.USAGE, f"cannot read the input file {args.input.name}: {error}") from error
    if not isinstance(data, dict):
        raise _RefusedError(ExitCode.USAGE, "the input file must hold one JSON object")
    data |= parse_options(workflow.options_model, args.extra)
    return data


def _answers(args: Namespace, config: HarnessConfig, plan: RunPlan, *, resume: bool) -> FileAnswers | None:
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
    pending = [rid for rid, state in plan.requests.items() if state.kind == "block" and not state.answered]
    if len(pending) == 1 and not payload.keys() & plan.requests.keys():
        return lambda rid: payload if rid == pending[0] else None
    for key, value in payload.items():
        if key not in plan.requests:
            raise _RefusedError(ExitCode.USAGE, f"no pending data request {key} in the run")
        kind, answered = plan.requests[key]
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


def _finish(args: Namespace, deps: CliDeps, result: RunResult) -> int:
    """Step 6 output: print the summary and map the outcome to the exit code."""
    outcome = result.outcome
    code = exit_code_for(_outcome(outcome, result.pause_reason))
    pending = [{"request_id": p.request_id, "title": sanitize_terminal(p.title)} for p in result.pending]
    escalation = None
    if outcome.escalation is not None:
        escalation = {"reason": outcome.escalation.reason, "detail": sanitize_terminal(outcome.escalation.detail)}
    if args.json:
        payload = {
            "run_id": outcome.run_id, "workflow": result.workflow, "status": outcome.status.value,
            "exit_code": int(code), "pending": pending, "escalation": escalation,
            "report": None if result.report is None else str(result.report),
        }  # fmt: skip
        deps.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
        return code
    lines = [f"run {outcome.run_id} ({sanitize_terminal(result.workflow)}): {outcome.status.value}"]
    lines += [f"waiting for you: {item['title']} [{item['request_id']}]" for item in pending]
    if escalation is not None:
        lines.append(f"needs the engineer: {escalation['reason']}: {escalation['detail']}")
    if outcome.status is not RunStatus.COMPLETED and outcome.status is not RunStatus.FAILED:
        lines.append(f"resume with: eng-harness resume {outcome.run_id}")
    if result.report is not None:
        lines.append(f"report: {result.report}")
    deps.stdout.write("\n".join(lines) + "\n")
    return code


def _outcome(outcome: RunOutcome, pause_reason: str | None) -> Outcome:
    """The command's outcome: a pause is told apart by the reason of the journal's `run_paused`."""
    match outcome.status:
        case RunStatus.COMPLETED:
            return Outcome.COMPLETED
        case RunStatus.FAILED:
            return Outcome.FAILED
        case RunStatus.NEEDS_ENGINEER:
            return Outcome.NEEDS_ENGINEER
    reason = pause_reason if pause_reason is not None else "awaiting_approval"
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
