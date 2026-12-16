"""The real gateway: the screens over eng-harness's public surface (ADR-0002, Proposed; docs/linking.md).

This is the only module of eng-ui that imports eng_harness, and it is imported only when the real gateway is chosen
(`eng_ui.gateways.select_gateway("harness")`). Each method it serves translates harness records into the screens'
types and designs nothing; every other method still refuses through `NotLinkedGateway`, naming itself.
"""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Mapping, Sequence
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import ClassVar

from eng_harness import runs
from eng_harness.basis import SetupSection
from eng_harness.block import WorkflowDef, discover
from eng_harness.errors import JournalIntegrityError
from eng_harness.journal import RunView, StepView
from eng_harness.providers import (
    CredentialStore,
    DecisionProviderConfig,
    KeyringCredentialStore,
    LLMProviderConfig,
    key_status,
)
from eng_harness.servers import ConfigError, ServerConfig, load_servers_config
from eng_harness.templates import TemplateInvalid

from eng_ui.gateway import (
    BasisSection,
    BasisValue,
    ConnState,
    GatewayError,
    PermissionMode,
    ProviderKind,
    ProviderView,
    RunDetail,
    RunState,
    RunSummary,
    ServerEntry,
    StepState,
    StopMode,
    Transport,
    WorkflowOption,
)
from eng_ui.gateway import StepView as ScreenStep
from eng_ui.not_linked import NotLinkedGateway


def _shipped_templates() -> tuple[str, ...]:
    """Every shipped template as ``NAME@VERSION``; the harness reads shipped templates only (spec 0004 Q22 interim)."""
    return tuple(t.ref for t in runs.list_templates())


def _text(value: object) -> str:
    """A basis value as the setup screen shows it: a number or text as written, a list or table as its JSON."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


def _section(section: SetupSection) -> BasisSection:
    return BasisSection(
        section_id=section.name,
        title=section.name,  # the harness names a section by its top-level key
        values=tuple(
            BasisValue(
                name=row.path,
                label=row.label,
                value="" if row.state == "missing" else _text(row.value),
                source="asked each run" if row.state == "missing" else (row.source or row.state),
                unit=row.unit or "",
                minimum=float(row.min.value) if row.min is not None else None,
                maximum=float(row.max.value) if row.max is not None else None,
            )
            for row in section.rows
        ),
    )


def _harness_maps(mode: PermissionMode) -> bool:
    """True when the harness runs this interface mode; it refuses dry run, since each of its permission modes writes."""
    try:
        runs.interface_run_settings(mode.value)
    except runs.RunRefusedError:
        return False
    return True


# The journal's run status (`RunView.status`) as the screens' state. A run that waits on the engineer (open requests,
# or a completed draft that waits for sign-off) is WAITING; an interrupted run resumes like a paused one.
_RUN_STATES = {
    "RUNNING": RunState.RUNNING,
    "INTERRUPTED": RunState.PAUSED,
    "PAUSED": RunState.PAUSED,
    "NEEDS_ENGINEER": RunState.WAITING,
    "COMPLETED": RunState.DONE,
    "FAILED": RunState.FAILED,
}
_STEP_STATES = {
    "running": StepState.RUNNING,
    "completed": StepState.DONE,
    "failed": StepState.FAILED,
    "reconciled": StepState.DONE,
    "rerun": StepState.SKIPPED,  # an attempt a later attempt replaced
}
# The harness's permission mode as the screens' run mode. The interface starts runs through ADR-0007 (Proposed), whose
# pairs are work_on_copy + trial and approve_each_write + production. A run started elsewhere (the command line) may
# hold another pair: it is shown by its permission mode, and a mode that writes without a working copy is shown as
# production, the label that warns (a conservative reading taken while the owner is away; recorded in HANDOFF.md).
_MODES = {
    "work_on_copy": PermissionMode.TRIAL,
    "approve_each_write": PermissionMode.PRODUCTION,
    "autonomous_logged": PermissionMode.PRODUCTION,
}
_INPUT_KINDS = ("block", "engine.")  # input request kinds; every other kind is an approval (eng_harness.answers)


def _when(text: str) -> datetime:
    at = datetime.fromisoformat(text)
    return at if at.tzinfo else at.replace(tzinfo=UTC)


def _state(view: RunView) -> RunState:
    if view.pending or (view.status == "COMPLETED" and view.draft):
        return RunState.WAITING
    return _RUN_STATES.get(view.status, RunState.FAILED)


def _summary(view: RunView) -> RunSummary:
    return RunSummary(
        run_id=view.run_id,
        workflow_id=view.workflow,
        title=view.workflow,  # the journal names the workflow; it holds no separate title
        state=_state(view),
        started_at=_when(view.started_at),
        model_file="",  # linking item 11 reads the run's input; nothing is shown until then
        pending=len(view.pending),
    )


def _unreadable(folder: Path, run_id: str, error: str) -> RunSummary:
    """A run whose journal cannot be read: listed with its error, dated by its folder (the journal holds the date)."""
    return RunSummary(
        run_id=run_id,
        workflow_id="",
        title=f"{run_id}: {error}",
        state=RunState.FAILED,
        started_at=datetime.fromtimestamp(folder.stat().st_mtime, UTC),
        model_file="",
    )


def _step(step: StepView) -> ScreenStep:
    return ScreenStep(
        step_id=f"{step.path}#{step.attempt}" if step.attempt > 1 else step.path,
        title=step.name,
        state=_STEP_STATES.get(step.status, StepState.PENDING),
        seconds=step.duration_ms / 1000 if step.duration_ms is not None else None,
        detail=step.error.message if step.error is not None else "",
        result=step.result_ref or "",
    )


def _server(name: str, section: ServerConfig) -> ServerEntry:
    return ServerEntry(
        name=name,
        transport=Transport.STDIO,  # the harness runs stdio servers only (ADR-0038)
        adapter=section.adapter,
        command=section.command,
        args=tuple(section.args),
        env=dict(section.env),
        toolsets=tuple(section.toolsets),
        program=section.product,
        third_party=section.adapter == "generic-mcp",
        state=ConnState.UNCHECKED,  # reading the file tests nothing
    )


_STORE_DOWN = "credential_store"  # spec 0009 ProviderErrorCode.CREDENTIAL_STORE


def _provider(section: DecisionProviderConfig | LLMProviderConfig, store: CredentialStore) -> ProviderView:
    """One `[providers.*]` table; whether its key is set comes from `key_status`, which never returns the key."""
    status = key_status(store, section.key_ref) if section.key_ref is not None else "key absent"
    if isinstance(section, DecisionProviderConfig):
        kind = ProviderKind.TYPESAFE if section.backend == "typesafe" else ProviderKind.OPENAI_COMPATIBLE
        max_output = None
    else:
        kind = ProviderKind.OPENAI_COMPATIBLE  # spec 0009 names the OpenAI-compatible style only
        max_output = section.max_output_tokens
    return ProviderView(
        name=section.name,
        base_url=section.base_url,
        model=section.model,
        key_stored=status == "key present",
        kind=kind,
        model_version=section.model_version,
        request_timeout_ms=section.request_timeout_ms,
        max_output_tokens=max_output,
        local=section.local,
        error=_STORE_DOWN if status == "credential store unavailable" else "",
    )


class LinkedGateway(NotLinkedGateway):
    """`HarnessGateway` over eng-harness. Served so far: `workspace`, `workflows` (docs/linking.md item 3),
    `stop_modes` and `request_stop` (item 1), `runs` and `run` (item 2, journal reads), and `servers` and `server`,
    read only from `harness.toml` (item 21; the writers wait for item 4)."""

    STOP_ORIGIN: ClassVar[runs.StopOrigin] = "interface"  # who asks, in stop.json (spec 0006 4.4.8)

    def __init__(self, environ: Mapping[str, str] | None = None, *, credentials: CredentialStore | None = None) -> None:
        """``environ`` names the workspace (``ENG_WORKSPACE``) as for the command line; the process's by default."""
        self._environ = dict(os.environ if environ is None else environ)
        self._credentials: CredentialStore = credentials or KeyringCredentialStore()
        self._services = runs.production_services()  # the command line's collaborators: the same clock and ids

    def _config_path(self) -> Path | None:
        try:
            root = runs.open_workspace(self._environ).root
            return runs.resolve_config_path(None, self._environ, root)
        except (runs.RunRefusedError, runs.ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc

    def runs(self) -> Sequence[RunSummary]:
        """Every run of the workspace, newest first; a run whose journal cannot be read is a row with its error."""
        try:
            workspace = runs.open_workspace(self._environ)
            listed = runs.list_runs(workspace)
        except (runs.RunRefusedError, runs.ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc
        rows = []
        for item in listed:
            if item.view is not None:
                rows.append(_summary(item.view))
            else:
                folder = workspace.root / "runs" / item.run_id
                rows.append(_unreadable(folder, item.run_id, item.error or "the journal cannot be read"))
        return rows

    def run(self, run_id: str) -> RunDetail | None:
        """The run's state and steps from its journal; None for no such run, a refusal for a journal it cannot read."""
        try:
            workspace = runs.open_workspace(self._environ)
            with closing(runs.open_journal(workspace, run_id)) as journal:
                view = journal.run()
                steps = journal.steps()
                requests = journal.requests()
        except runs.RunRefusedError as exc:
            if exc.kind is runs.RefusalKind.NOT_FOUND:
                return None
            raise GatewayError(str(exc)) from exc
        except (JournalIntegrityError, runs.ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc
        except (sqlite3.Error, OSError) as exc:  # a journal being written: as list_runs reports it
            raise GatewayError(f"journal cannot be read: {exc}") from exc
        open_requests = [r for r in requests if r.resolution is None]
        inputs = tuple(r.request_id for r in open_requests if r.kind.startswith(_INPUT_KINDS))
        approvals = tuple(r.request_id for r in open_requests if not r.kind.startswith(_INPUT_KINDS))
        return RunDetail(
            summary=_summary(view),
            steps=tuple(_step(s) for s in steps if not s.inserted),
            mode=_MODES.get(view.mode, PermissionMode.PRODUCTION),
            approvals=approvals,
            inputs=inputs,
            awaiting_sign_off=any(r.kind == "sign_off" for r in open_requests),
        )

    def servers(self) -> Sequence[ServerEntry]:
        """The `[servers.*]` sections of `harness.toml`, read only; no file means no server is configured."""
        path = self._config_path()
        if path is None:
            return []
        try:
            config = load_servers_config(path)
        except ConfigError as exc:
            raise GatewayError(str(exc)) from exc
        return [_server(name, section) for name, section in config.servers.items()]

    def providers(self) -> Sequence[ProviderView]:
        """The `[providers.decision]` and `[providers.llm]` tables, read only; a key's value never reaches here."""
        path = self._config_path()
        if path is None:
            return []
        try:
            config = runs.load_providers(self._services, runs.load_config(path))
        except (runs.ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc
        return [_provider(section, self._credentials) for section in (config.decision, config.llm) if section]

    def server(self, name: str) -> ServerEntry | None:
        return next((s for s in self.servers() if s.name == name), None)

    def workspace(self) -> str:
        try:
            return str(runs.open_workspace(self._environ).root)
        except (runs.RunRefusedError, runs.ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc

    def run_modes(self) -> tuple[PermissionMode, ...]:
        """The interface's run modes the harness maps to a permission mode and run class (ADR-0007, Proposed)."""
        return tuple(m for m in PermissionMode if _harness_maps(m))

    def stop_modes(self) -> tuple[StopMode, ...]:
        """The harness pauses a run at its next safe point (spec 0006 4.4.8); it has no cancel."""
        return (StopMode.PAUSE,)

    def request_stop(self, run_id: str, mode: StopMode) -> None:
        """Ask the run to pause at its next safe point; the harness writes ``stop.json`` only while the run is live."""
        if mode is not StopMode.PAUSE:
            raise GatewayError("the harness cannot cancel a run; pause it at a safe point instead")
        try:
            workspace = runs.open_workspace(self._environ)
            outcome = runs.request_stop(workspace, run_id, self._services.clock, by=self.STOP_ORIGIN)
        except (runs.RunRefusedError, runs.ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc
        if outcome is runs.StopOutcome.NOT_RUNNING:
            raise GatewayError("the run is not running, so there is nothing to pause")

    def workflows(self) -> Sequence[WorkflowOption]:
        """The shipped workflows of the harness registry, each offered with every shipped template.

        The harness names a workflow and describes it; it holds no separate title, so the name is the title. Which
        template fits which workflow is not recorded in the harness, so every shipped template is offered, the first
        one first; the harness checks the template against the workflow when the run starts.
        """
        templates = _shipped_templates()
        servers = {b.name: b.min_server_builds for b in discover().blocks if isinstance(b, WorkflowDef)}
        try:
            flows = runs.list_workflows(self._services)
        except runs.RunRefusedError as exc:
            raise GatewayError(str(exc)) from exc
        return [
            WorkflowOption(
                workflow_id=flow.name,
                template_id=templates[0] if templates else "",
                title=flow.name,
                server=", ".join(sorted(servers.get(flow.name, {}))),
                templates=templates,
                description=flow.description,
            )
            for flow in flows
        ]

    def design_basis(self, workflow_id: str, template_id: str) -> Sequence[BasisSection]:
        """The basis draft a start would show (`draft_basis`), missing rows empty; none for a workflow without basis."""
        try:
            draft = runs.draft_basis(self._services, workflow_id, template=template_id or None)
        except (runs.RunRefusedError, TemplateInvalid) as exc:
            raise GatewayError(str(exc)) from exc
        return [] if draft is None else [_section(section) for section in draft.sections]
