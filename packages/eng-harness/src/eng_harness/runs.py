"""The run layer: start, resume and stop a run, shared by the command line and the desktop interface.

Purpose: the public face of what `eng-harness run`, `resume` and `stop` do (spec 0006 sections 4.2.2, 4.4.8), so that
a second caller (the desktop interface, eng-ui `docs/linking.md` item 1) runs workflows exactly as the command line
does. Nothing here prints, parses arguments or opens a page: the caller brings the engineer's ports (approvals, data
requests, the basis confirmation) and its own progress display. The command line is one caller of these functions;
its behaviour is unchanged.

A run goes through these calls, in this order:

1. `open_workspace(environ)` and `load_config(resolve_config_path(...))`: the workspace and `harness.toml`.
2. `open_store(services, workspace)`: the workspace's result store.
3. `load_providers(services, config)`: the `[providers.*]` sections, validated.
4. `plan_start(services, config, StartRequest(...), new_run_id(services))` (after `check_start` when the caller
   wants every refusal before it starts a worker thread; `interface_run_settings` gives the interface's mode and run
   class, `model_file_fields` the input fields that take a model file) or
   `plan_resume(services, workspace, store, run_id)`: everything that can be refused before a port is built; nothing
   is created.
5. `execute(services, config, workspace, store, providers, plan, EngineerPorts(...), cell)`: build the ports, confirm
   and freeze the basis, check the calcs of a production run, assemble the decision cascade and run the engine.
6. `finish(services, config, workspace, store, outcome)`: remove the stop file, write the report and read what the
   engineer is asked for.

`start_run` and `resume_run` do steps 2 to 6 in one call. Both block until the engine returns (an approval or a data
request without an answer pauses the run as the ports say). `execute` (and so both of them) runs the engine with
`asyncio.run` in the calling thread: call them from a worker thread that runs no event loop, never from the thread
of the interface's own loop. The engineer's ports are awaited on that worker loop, so a port that receives answers
from another thread must hand them over thread-safely (for example `loop.call_soon_threadsafe`). A stop request is
`request_stop`, from any thread or process.

What a gateway reads: `list_runs` and `open_journal` (the journal's run, steps, requests and events), `run_folder`,
`report_path` (where the report is written), `read_stop_request`, and the results through
`open_store(...).payload(ref)`. Answers to the engineer's ports are built by `eng_harness.answers`, bound to the hash
of what the engineer was shown.

The run setup lists `list_workflows` and `list_templates`, and shows the design basis with `draft_basis`.

Units: timeouts in seconds. Errors: a request refused before the engine starts is `RunRefusedError`, whose `kind`
says why; the engine's own refusals (`eng_harness.errors.RunRefused`, `RunLocked`, `JournalIntegrityError`), a
`ConfigError` and a `ContractError` pass through unchanged.
"""

from eng_contract.errors import ContractError

from eng_harness._point_titles import point_title
from eng_harness._step_titles import StepTitle, step_title
from eng_harness.cli import CliDeps
from eng_harness.cli._config import HarnessConfig, load_config, resolve_config_path
from eng_harness.cli._control import StopOrigin, StopRequest
from eng_harness.cli._proposal import (
    LastRunSettings,
    ProposedQuestion,
    ProposedSuggestion,
    RunSetupProposal,
    last_run_settings,
    project_model_files,
    propose_run_setup,
)
from eng_harness.cli._ref_files import (
    REF_SETUP_KEYS,
    AcceptedDesign,
    accepted_column_designs,
    revit_update_input,
)
from eng_harness.cli._runlayer import (
    EngineerPorts,
    PendingRequest,
    RefusalKind,
    RequestState,
    RunListing,
    RunPlan,
    RunProgress,
    RunRefusedError,
    RunResult,
    RunServices,
    StartRequest,
    StopOutcome,
    TemplateListing,
    WorkflowListing,
    check_start,
    clear_stop,
    draft_basis,
    execute,
    finish,
    interface_run_settings,
    is_running,
    is_valid_run_id,
    list_runs,
    list_templates,
    list_workflows,
    load_providers,
    model_file_fields,
    new_run_id,
    open_journal,
    open_store,
    plan_resume,
    plan_start,
    read_stop_request,
    report_path,
    request_stop,
    resume_run,
    run_folder,
    start_run,
    wait_stopped,
    workflow_for_start,
)
from eng_harness.cli._wiring import RunIdCell, open_workspace
from eng_harness.engine import PermissionMode, RunOutcome, RunStatus
from eng_harness.engine._decide import SHADOW_LABEL as SHADOW_SUGGESTION_LABEL
from eng_harness.ports import RunClass
from eng_harness.servers import ConfigError

__all__ = [
    "REF_SETUP_KEYS",
    "SHADOW_SUGGESTION_LABEL",
    "AcceptedDesign",
    "ConfigError",
    "ContractError",
    "EngineerPorts",
    "HarnessConfig",
    "LastRunSettings",
    "PendingRequest",
    "PermissionMode",
    "ProposedQuestion",
    "ProposedSuggestion",
    "RefusalKind",
    "RequestState",
    "RunClass",
    "RunIdCell",
    "RunListing",
    "RunOutcome",
    "RunPlan",
    "RunProgress",
    "RunRefusedError",
    "RunResult",
    "RunServices",
    "RunSetupProposal",
    "RunStatus",
    "StartRequest",
    "StepTitle",
    "StopOrigin",
    "StopOutcome",
    "StopRequest",
    "TemplateListing",
    "WorkflowListing",
    "accepted_column_designs",
    "check_start",
    "clear_stop",
    "draft_basis",
    "execute",
    "finish",
    "interface_run_settings",
    "is_running",
    "is_valid_run_id",
    "last_run_settings",
    "list_runs",
    "list_templates",
    "list_workflows",
    "load_config",
    "load_providers",
    "model_file_fields",
    "new_run_id",
    "open_journal",
    "open_store",
    "open_workspace",
    "plan_resume",
    "plan_start",
    "point_title",
    "production_services",
    "project_model_files",
    "propose_run_setup",
    "read_stop_request",
    "report_path",
    "request_stop",
    "resolve_config_path",
    "resume_run",
    "revit_update_input",
    "run_folder",
    "start_run",
    "step_title",
    "wait_stopped",
    "workflow_for_start",
]


def production_services() -> CliDeps:
    """The production collaborators of a run (the command line's own defaults): real engine, ports and decisions."""
    return CliDeps()
