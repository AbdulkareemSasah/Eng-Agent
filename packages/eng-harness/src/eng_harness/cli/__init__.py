"""Command line of the harness (spec 0006 section 4.1): `main`, exit codes, configuration and dependencies."""

import contextlib
import os
import sys
import time
from argparse import Namespace
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import TracebackType
from typing import Any, Protocol, TextIO

from eng_contract.errors import ContractError
from eng_contract.ids import Clock, IdSource, SystemClock, SystemIdSource
from eng_contract.store import ResultStore, Workspace, default_location_probe, resolve_workspace

from eng_harness._calc._approvals import APPROVALS_PATH, load_approvals
from eng_harness._calc._code_packs import CodePackRoute
from eng_harness._calc._port import CalcRefusal, CalcSettings, HarnessCalcPort
from eng_harness.adapters import build_ports
from eng_harness.basis import FieldSpec
from eng_harness.block import Registry, WorkflowDef
from eng_harness.block import discover as discover_workflows
from eng_harness.calcs import REGISTRY as CALC_REGISTRY
from eng_harness.calcs.footing.layout import BASIS_FIELDS as FOOTING_LAYOUT_BASIS_FIELDS
from eng_harness.calcs.footing.plan_size import BASIS_FIELDS as FOOTING_PLAN_BASIS_FIELDS
from eng_harness.calcs.footing.resize import BASIS_FIELDS as FOOTING_RESIZE_BASIS_FIELDS
from eng_harness.calcs.footing.schedule import BASIS_FIELDS as FOOTING_SCHEDULE_BASIS_FIELDS
from eng_harness.calcs.model_diff import BASIS_FIELDS as MODEL_DIFF_BASIS_FIELDS
from eng_harness.cli._config import HarnessConfig, TasklogSection, load_config, resolve_config_path
from eng_harness.cli._encoding import configure_streams
from eng_harness.cli._exit import ExitCode
from eng_harness.cli._opener import open_address, write_to_terminal
from eng_harness.cli._parser import UsageError, build_parser
from eng_harness.cli._run import resume_command, run_command
from eng_harness.cli._status import doctor_command, report_command, status_command
from eng_harness.cli._stop import stop_command
from eng_harness.cli._wiring import EngineFactory, default_engine_factory
from eng_harness.decisions import Cascade, LabelStore
from eng_harness.decisions._points import discover as discover_points
from eng_harness.decisions._policy import DecisionSettings
from eng_harness.decisions.types import DecisionPolicy
from eng_harness.doctor import run as doctor_run
from eng_harness.engine import rule_guard
from eng_harness.ports import CalcPort, DecisionPort, HostPort, RunClass, ToolPort
from eng_harness.providers import (
    DecisionRuntime,
    ProvidersConfig,
    assemble_decision_runtime,
    load_providers_config,
)
from eng_harness.servers import ConfigError, servers_config
from eng_harness.tasklog._runlink import attach_run_quietly

Handler = Callable[[Namespace, "CliDeps"], int]


class HostedPorts(Protocol):
    """What entering the ports of a run gives: the tool and host ports (spec 0002 `AdapterPorts` fits)."""

    @property
    def tool_port(self) -> ToolPort:
        """The tool port."""
        ...

    @property
    def host_port(self) -> HostPort:
        """The host port."""
        ...


class RunPorts(Protocol):
    """The tool and host ports of a run as an async context manager: servers start on entry and stop on exit."""

    async def __aenter__(self) -> HostedPorts:
        """Start the servers and hand out the ports."""
        ...

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None, /
    ) -> bool | None:
        """Shut the servers down."""
        ...


class RunCalcPort(CalcPort, Protocol):
    """The engine's `CalcPort` with the preflight of spec 0003 AC11 (`HarnessCalcPort` fits)."""

    def preflight(self, calc_ids: Sequence[str]) -> Sequence[CalcRefusal]:
        """The calcs a production run may not use."""
        ...


class PortBuilder(Protocol):
    """Builds the tool and host ports of a run, given the input's model files and `visible_host` (spec 4.2.2 step 2)."""

    def __call__(
        self, config: HarnessConfig, workspace: Workspace, store: ResultStore, run_folder: Callable[[], Path],
        clock: Clock, ids: IdSource, *, files: Mapping[str, Path], visible: bool,
    ) -> RunPorts:  # fmt: skip
        """The ports, not yet entered."""
        ...


type CalcPortFactory = Callable[[HarnessConfig, Workspace, ResultStore, RunClass, Clock, IdSource], RunCalcPort]
type ProvidersLoader = Callable[[Mapping[str, Any] | None], ProvidersConfig]
type DecisionAssembler = Callable[
    [ProvidersConfig, DecisionSettings, Workspace, Mapping[str, DecisionPolicy]], DecisionRuntime
]
type DecisionPortFactory = Callable[[DecisionRuntime, HarnessConfig, Workspace, Clock, IdSource], DecisionPort]
type BasisFieldsOf = Callable[[WorkflowDef[Any, Any]], Sequence[FieldSpec]]


class TaskAttacher(Protocol):
    """Attaches a run to its task log task at start and at exit, never failing the run (spec 0015 4.5.3)."""

    def __call__(
        self, workspace: Path, section: TasklogSection, task_id: str, run_id: str, clock: Clock, ids: IdSource,
        *, opening: bool = False, workflow: str = "",
    ) -> None:  # fmt: skip
        """Attach `run_id` to `task_id` in `workspace`; `opening` marks the snapshot before its journal exists."""
        ...


class DoctorRunner(Protocol):
    """Runs `eng-harness doctor` diagnostics (spec 0002 section 4.9, spec 0006 AC13)."""

    def __call__(
        self,
        config_path: Path | None,
        *,
        json_output: bool,
        show_paths: bool,
        out: TextIO | None = None,
        env: Mapping[str, str] | None = None,
        no_servers: bool = False,
    ) -> int:
        """Run the checks and return the exit code."""
        ...


def build_cascade(
    runtime: DecisionRuntime, config: HarnessConfig, workspace: Workspace, clock: Clock, ids: IdSource
) -> DecisionPort:
    """The cascade of spec 0005 built from the assembled runtime (spec 0006 4.2.2 step 5, AC62; spec 0009 4.1).

    The verified releases replace `[decisions] shadow_released`, so a release that `verify_releases` dropped never
    turns shadow off. The label store lives for the process, which runs one command.
    """
    settings = config.decisions.model_copy(update={"shadow_released": dict(runtime.releases)})
    return Cascade(
        discover_points(),
        settings,
        LabelStore(workspace.root, settings, clock, ids),
        clock=clock,
        monotonic=time.monotonic,
        rule_guard=rule_guard,
        model=runtime.model,
        llm=runtime.llm,
        max_concurrent_decisions=config.engine.max_concurrent_decisions,
        runtime=runtime.summary,
    )


_CALC_BASIS_FIELDS: Mapping[str, Sequence[str]] = {
    # Spec 0007 section 4.5 (amendment B-498): both calc ids read the basis paths of model_diff; the other calcs read
    # their basis from an explicit `basis` input and need no entry.
    "harness.model_diff": MODEL_DIFF_BASIS_FIELDS,
    "harness.readback_check": MODEL_DIFF_BASIS_FIELDS,
    # The footing calcs (spec 0010): each reads the basis paths its own module declares.
    "harness.footing_plan_size": FOOTING_PLAN_BASIS_FIELDS,
    "harness.footing_layout": FOOTING_LAYOUT_BASIS_FIELDS,
    "harness.footing_resize": FOOTING_RESIZE_BASIS_FIELDS,
    "harness.footing_schedule": FOOTING_SCHEDULE_BASIS_FIELDS,
}


def build_calc_port(
    config: HarnessConfig, workspace: Workspace, store: ResultStore, run_class: RunClass, clock: Clock, ids: IdSource
) -> RunCalcPort:
    """The production calc port of a run (spec 0006 4.2.2 step 4; spec 0003 4.12).

    The registry is the shipped one, the approvals file is `calcs/approvals.yaml`, the settings are `[calc]` and the
    basis map is `_CALC_BASIS_FIELDS` (spec 0007 4.5, B-498). `[calc] max_items` has no default (spec Q25): without it
    the run is refused with a ConfigError naming the key (exit 2). The code-pack route serves the allowlisted
    structural-codes checks (spec 0010 4.3) with its default allowlist, so a shipped workflow's checks (the footing
    checks among them) are known to a production run, in `describe`, `preflight` and `run` alike.

    Raises:
        ConfigError: `[calc]` or its `max_items` is absent.
    """
    if config.calc is None:
        raise ConfigError("calc.max_items", "required by a run that builds the calc port (spec Q25)")
    from structural_codes.pack import Registry as PackRegistry

    approvals = load_approvals(APPROVALS_PATH, CALC_REGISTRY)
    return HarnessCalcPort(
        CALC_REGISTRY,
        approvals,
        store,
        CalcSettings(max_items=config.calc.max_items),
        run_class,
        clock,
        ids,
        basis_fields=_CALC_BASIS_FIELDS,
        code_packs=CodePackRoute(
            PackRegistry.discover(),
            store,
            max_items=config.calc.max_items,
            run_class=run_class,
            clock=clock,
            ids=ids,
        ),
    )


def build_run_ports(
    config: HarnessConfig, workspace: Workspace, store: ResultStore, run_folder: Callable[[], Path], clock: Clock,
    ids: IdSource, *, files: Mapping[str, Path], visible: bool,
) -> RunPorts:  # fmt: skip
    """The tool and host ports of a run: spec 0002 `build_ports` (spec 0006 AC66, amendment B-661).

    The server, command-line tool and host-program sections of `harness.toml` go through spec 0002 `servers_config`
    (a ConfigError names the dotted key), and `run_folder()` is the run folder, which the run command fills before it
    calls this. No inspector, launcher, lock directory, check or allowlist is passed, so `build_ports` applies its own
    defaults (amendment B-661).
    """
    servers = servers_config(
        {
            "servers": config.servers,
            "cli_tools": config.cli_tools,
            "host_programs": config.host_programs,
            "model_servers": config.model_servers,
        }
    )
    return build_ports(servers, workspace, store, run_folder(), clock, ids, files=files, visible=visible)


def workflow_basis_fields(workflow: WorkflowDef[Any, Any]) -> Sequence[FieldSpec]:
    """The workflow's basis fields, the `FieldSpec` sequence step 3 of spec 0006 4.2.2 uses."""
    return workflow.basis_fields


@dataclass(frozen=True)
class CliDeps:
    """Collaborators of `main`; later tasks bind the remaining defaults.

    Attributes:
        stdout: Standard output.
        stderr: Standard error.
        environ: The environment.
        opener: Opens a launch address with `BROWSER` removed; returns False on failure (never `webbrowser`,
            spec 4.4.4). Defaults to the platform opener.
        handlers: Command name to handler (`run`, `resume`, `status`, `stop`, `report`, `doctor`); a command without
            one is reported as not available.
        clock: The time source of runs and results.
        ids: The id source of runs and results.
        engine_factory: Builds the engine from the full port set; defaults to the merged `Engine`.
        workflow_registry: The registered workflows; defaults to `eng_harness.block.discover()`.
        port_builder: Builds the tool and host ports; defaults to `build_run_ports` (spec 0002 `build_ports`, spec 0006
            AC66, plan 0006 T18b). `None` makes `run` and `resume` unavailable.
        calc_port_factory: Builds the calc port of a run; defaults to `build_calc_port` (plan 0006 T18c, spec Q25).
        terminal_writer: Writes the launch address to the controlling terminal only; defaults to `write_to_terminal`.
        providers_loader: Validates `[providers.*]`; defaults to `load_providers_config`.
        decision_assembler: Assembles the decision runtime in step 5; defaults to `assemble_decision_runtime`.
        point_policies: Maps each decision point name to its `DecisionPolicy`; defaults to the empty mapping.
        decision_port_factory: Builds the `DecisionPort` from the assembled runtime; defaults to `build_cascade`.
        basis_fields_of: Returns the workflow's `FieldSpec` sequence for step 3; defaults to the workflow's
            `basis_fields`.
        doctor: Runs `eng-harness doctor`; defaults to `eng_harness.doctor.run`.
        task_attach: Attaches runs to task-log tasks at start and exit; defaults to the task-log link.
            `None` (or no `[tasklog]` section) attaches nothing.
    """

    stdout: TextIO = field(default_factory=lambda: sys.stdout)
    stderr: TextIO = field(default_factory=lambda: sys.stderr)
    environ: Mapping[str, str] = field(default_factory=lambda: os.environ)
    opener: Callable[[str], bool] = open_address
    handlers: Mapping[str, Handler] = field(
        default_factory=lambda: {
            "run": run_command,
            "resume": resume_command,
            "status": status_command,
            "stop": stop_command,
            "report": report_command,
            "doctor": doctor_command,
        }
    )
    clock: Clock = field(default_factory=SystemClock)
    ids: IdSource = field(default_factory=lambda: SystemIdSource(SystemClock()))
    engine_factory: EngineFactory = default_engine_factory
    workflow_registry: Registry | None = field(default_factory=discover_workflows)
    port_builder: PortBuilder | None = build_run_ports
    calc_port_factory: CalcPortFactory | None = build_calc_port
    terminal_writer: Callable[[str], bool] = write_to_terminal
    providers_loader: ProvidersLoader = load_providers_config
    decision_assembler: DecisionAssembler | None = assemble_decision_runtime
    point_policies: Mapping[str, DecisionPolicy] | None = field(default_factory=dict)
    decision_port_factory: DecisionPortFactory | None = build_cascade
    basis_fields_of: BasisFieldsOf | None = workflow_basis_fields
    doctor: DoctorRunner = doctor_run
    task_attach: TaskAttacher | None = attach_run_quietly


def main(argv: Sequence[str] | None = None, *, deps: CliDeps | None = None) -> int:
    """Run the command line and return the process exit code (spec 4.2.3).

    Usage and configuration errors print one line on standard error and return 2.
    """
    deps = deps or CliDeps()
    configure_streams(deps.stdout, deps.stderr)
    parser = build_parser()
    try:
        with contextlib.redirect_stdout(deps.stdout), contextlib.redirect_stderr(deps.stderr):
            args, rest = parser.parse_known_args(sys.argv[1:] if argv is None else list(argv))
    except SystemExit as stop:  # argparse ends --help with exit 0
        return int(stop.code or 0)
    except UsageError as error:
        deps.stderr.write(f"{error}\n")
        return ExitCode.USAGE
    if rest and args.command != "run":  # `run` meets the generated options of its workflow (AC14)
        deps.stderr.write(f"eng-harness {args.command}: error: unrecognized arguments: {' '.join(rest)}\n")
        return ExitCode.USAGE
    args.extra = rest
    environ = dict(deps.environ)
    if args.workspace is not None:
        environ["ENG_WORKSPACE"] = str(args.workspace)
    try:
        workspace: Path | None = resolve_workspace(environ, default_location_probe()).root
    except ContractError:  # a LocalWorkspaceError leaves workspace lookup unset; handlers report or refuse it
        workspace = None
    try:
        config_path = resolve_config_path(args.config, environ, workspace)
        args.config_path = config_path
        args.config_data = load_config(config_path)
    except ConfigError as error:
        deps.stderr.write(f"eng-harness: configuration error: {error}\n")
        return ExitCode.USAGE
    handler = deps.handlers.get(args.command)
    if handler is None:
        deps.stderr.write(f"eng-harness: command {args.command} is not available in this build\n")
        return ExitCode.USAGE
    return handler(args, replace(deps, environ=environ))


__all__ = [
    "BasisFieldsOf", "CalcPortFactory", "CliDeps", "ConfigError", "DecisionAssembler", "DecisionPortFactory",
    "DoctorRunner", "ExitCode", "HarnessConfig", "HostedPorts", "PortBuilder", "ProvidersLoader", "RunCalcPort",
    "RunPorts", "TaskAttacher", "build_calc_port", "build_run_ports", "main",
]  # fmt: skip
