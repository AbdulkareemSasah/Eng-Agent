"""The real gateway: the screens over eng-harness's public surface (ADR-0002, Proposed; docs/linking.md).

This is the only module of eng-ui that imports eng_harness, and it is imported only when the real gateway is chosen
(`eng_ui.gateways.select_gateway("harness")`). Each method it serves translates harness records into the screens'
types and designs nothing; every other method still refuses through `NotLinkedGateway`, naming itself.
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any, ClassVar

from eng_harness import answers, runs
from eng_harness.basis import (
    BasisInvalid,
    BasisSetupAnswer,
    BasisSetupView,
    EngineerEntry,
    EngineerValues,
    SetupSection,
)
from eng_harness.block import WorkflowDef, discover
from eng_harness.errors import JournalIntegrityError
from eng_harness.journal import RunView, StepView
from eng_harness.ports import ApprovalAnswer, ApprovalRequest, InputAnswer, InputRequest
from eng_harness.providers import (
    CredentialStore,
    DecisionProviderConfig,
    KeyringCredentialStore,
    LLMProviderConfig,
    key_status,
)
from eng_harness.runs import EngineerPorts
from eng_harness.servers import ConfigError, ServerConfig, load_servers_config
from eng_harness.templates import TemplateInvalid
from pydantic import JsonValue

from eng_ui.gateway import (
    ApprovalView,
    BasisSection,
    BasisValue,
    ConnectionView,
    ConnState,
    DecisionsView,
    FieldKind,
    GatewayError,
    InputField,
    InputRequestView,
    LinkState,
    Notice,
    NoticeKind,
    NotifyPrefs,
    PermissionMode,
    Profile,
    ProviderKind,
    ProviderView,
    RunDetail,
    RunState,
    RunSummary,
    ServerEntry,
    SettingsView,
    SetupState,
    StepState,
    StopMode,
    Transport,
    WorkflowOption,
)
from eng_ui.gateway import StepView as ScreenStep
from eng_ui.not_linked import NotLinkedGateway
from eng_ui.projects import ProjectView


def _harness_version() -> str:
    """The installed eng-harness version, or "" when this copy has no distribution metadata."""
    try:
        return version("eng-harness")
    except PackageNotFoundError:
        return ""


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


class _Exchange:
    """The requests presented to the engineer in this process and the answers waiting for them, thread-safe.

    The engine's worker thread presents and waits here; the screens' thread answers here, and the ports hand the
    answer over. Errors a worker thread records for its run are kept here too, for `run` to show.
    """

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.approvals: dict[str, tuple[str, ApprovalRequest]] = {}  # request id -> (run id, request)
        self.inputs: dict[str, tuple[str, InputRequest]] = {}  # request id -> (run id, request)
        self.setups: dict[str, BasisSetupView] = {}  # setup id -> view
        self.answers: dict[str, ApprovalAnswer | InputAnswer] = {}  # request id -> the answer waiting to be taken
        self.confirmed: dict[str, tuple[str, ...]] = {}  # run id -> the basis sections confirmed at its start
        self.errors: dict[str, str] = {}  # run id -> the worker thread's error message

    def present_approval(self, run_id: str, request: ApprovalRequest) -> None:
        with self.lock:
            self.approvals[request.request_id] = (run_id, request)

    def present_input(self, run_id: str, request: InputRequest) -> None:
        with self.lock:
            self.inputs[request.request_id] = (run_id, request)

    def present_setup(self, view: BasisSetupView) -> None:
        with self.lock:
            self.setups[view.setup_id] = view

    def presented_approval(self, request_id: str) -> tuple[str, ApprovalRequest] | None:
        with self.lock:
            return self.approvals.get(request_id)

    def presented_input(self, request_id: str) -> tuple[str, InputRequest] | None:
        with self.lock:
            return self.inputs.get(request_id)

    def sign_off_request(self, run_id: str) -> tuple[str, ApprovalRequest] | None:
        """The presented sign-off approval of `run_id`, when one is open in this process."""
        with self.lock:
            for request_id, (owner, request) in self.approvals.items():
                if owner == run_id and request.kind == "sign_off":
                    return request_id, request
        return None

    def store_answer(self, request_id: str, answer: ApprovalAnswer | InputAnswer) -> None:
        with self.lock:
            self.answers[request_id] = answer

    def take_answer(self, request_id: str) -> ApprovalAnswer | InputAnswer | None:
        with self.lock:
            return self.answers.pop(request_id, None)

    def drop(self, request_id: str) -> None:
        """Forget a presented request, as its answer has been taken by the port."""
        with self.lock:
            self.approvals.pop(request_id, None)
            self.inputs.pop(request_id, None)
            self.setups.pop(request_id, None)

    def setup_view(self, setup_id: str) -> BasisSetupView | None:
        with self.lock:
            return self.setups.get(setup_id)

    def set_confirmed(self, run_id: str, sections: tuple[str, ...]) -> None:
        with self.lock:
            self.confirmed[run_id] = sections

    def confirmed_sections(self, run_id: str) -> tuple[str, ...]:
        with self.lock:
            return self.confirmed.get(run_id, ())

    def record_error(self, run_id: str, message: str) -> None:
        with self.lock:
            self.errors[run_id] = message

    def error_for(self, run_id: str) -> str | None:
        with self.lock:
            return self.errors.get(run_id)


async def _wait_for_answer(
    exchange: _Exchange, environ: Mapping[str, str], run_id: str, request_id: str
) -> ApprovalAnswer | InputAnswer | None:
    """Wait until the engineer answers `request_id` in the exchange, or asks to stop; a stop waits no longer (None).

    Returning None on a stop is what pauses the engine (the run then waits for a `resume`), so a stop asked while the
    engineer is deciding ends the wait at once instead of leaving the engine running.
    """
    workspace = runs.open_workspace(environ)
    while True:
        given = exchange.take_answer(request_id)
        if given is not None:
            exchange.drop(request_id)
            return given
        try:
            stopped = runs.read_stop_request(workspace, run_id) is not None
        except runs.RunRefusedError, ValueError:
            stopped = False  # no journal to read yet, or a stop file being written: ask again on the next pass
        if stopped:
            return None
        await asyncio.sleep(0.05)


class _ApprovalPort:
    """The approvals port of one run: it presents requests into the exchange and waits there for the answer.

    The `wait` argument is part of the protocol; the wait here ends only on the engineer's answer or on a stop
    request, which is what holds a run that waits on the engineer (and what `request_stop` ends).
    """

    def __init__(self, exchange: _Exchange, environ: Mapping[str, str], run_id: str) -> None:
        self._exchange, self._environ, self._run_id = exchange, dict(environ), run_id

    async def present(self, request: ApprovalRequest) -> None:
        """Record the request under this port's run id, so the screens can show and answer it."""
        self._exchange.present_approval(self._run_id, request)

    async def answer(self, request_id: str, *, wait: bool) -> ApprovalAnswer | None:
        """The engineer's answer from the exchange; None when a stop ends the wait (the engine then pauses)."""
        given = await _wait_for_answer(self._exchange, self._environ, self._run_id, request_id)
        return given if isinstance(given, ApprovalAnswer) else None


class _InputPort:
    """The inputs port of one run: it presents data and choice requests into the exchange and waits there."""

    def __init__(self, exchange: _Exchange, environ: Mapping[str, str], run_id: str) -> None:
        self._exchange, self._environ, self._run_id = exchange, dict(environ), run_id

    async def present(self, request: InputRequest) -> None:
        """Record the request under this port's run id (an `InputRequest` carries no run id of its own)."""
        self._exchange.present_input(self._run_id, request)

    async def answer(self, request_id: str, *, wait: bool) -> InputAnswer | None:
        """The engineer's answer from the exchange; None when a stop ends the wait (the engine then pauses)."""
        given = await _wait_for_answer(self._exchange, self._environ, self._run_id, request_id)
        return given if isinstance(given, InputAnswer) else None


class _BasisSetupPort:
    """The basis setup port of one run: it confirms the draft at once, in the configured engineer's name.

    The setup screen's confirmed sections are the ones `start_run` was given; the answer names those of them that
    the draft holds, stamped by the services' clock as the harness writes its timestamps.
    """

    def __init__(self, exchange: _Exchange, run_id: str, engineer: str | None, services: runs.RunServices) -> None:
        self._exchange, self._run_id = exchange, run_id
        self._engineer, self._services = engineer, services

    def present(self, view: BasisSetupView) -> None:
        """Record the setup view, so the exchange holds what was shown."""
        self._exchange.present_setup(view)

    def answer(self, setup_id: str, *, wait: bool) -> BasisSetupAnswer | None:
        """The confirmation, at once: the confirmed sections the draft holds, by the configured engineer, now."""
        view = self._exchange.setup_view(setup_id)
        if view is None:
            return None
        held = {section.name for section in view.sections}
        confirmed = tuple(name for name in self._exchange.confirmed_sections(self._run_id) if name in held)
        answer = BasisSetupAnswer(
            setup_id=view.setup_id,
            draft_sha256=view.draft_sha256,
            confirmed_sections=confirmed,
            by=self._engineer,
            at=self._services.clock.now(),
        )
        self._exchange.drop(setup_id)
        return answer


def _default_run_input(services: runs.RunServices) -> Callable[[str, str], Mapping[str, JsonValue]]:
    """The default run input: the first model-file field of the workflow named with the model file, else nothing."""

    def build(workflow_id: str, model_file: str) -> Mapping[str, JsonValue]:
        if not model_file:
            return {}
        fields = runs.model_file_fields(runs.workflow_for_start(services, workflow_id))
        return {fields[0]: model_file} if fields else {}

    return build


def _basis_values(
    services: runs.RunServices, workflow_id: str, template_id: str, basis: Mapping[str, str]
) -> EngineerValues | None:
    """The engineer's basis values: each non-empty screen text parsed as JSON when it is a number, a bool, a list or
    an object (else kept as text), with the unit of its row in the basis draft (`None` when it has no row)."""
    entries = {path: text for path, text in basis.items() if text != ""}
    if not entries:
        return None
    draft = runs.draft_basis(services, workflow_id, template=template_id or None)
    units = {row.path: row.unit for section in (draft.sections if draft else ()) for row in section.rows}
    values: dict[str, EngineerEntry] = {}
    for path, text in entries.items():
        value: JsonValue = text
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = None
        if isinstance(parsed, bool | int | float | list | dict):
            value = parsed
        values[path] = EngineerEntry(value=value, unit=units.get(path))
    return EngineerValues(name="interface", values=values)


def _bound(value: JsonValue | None) -> float | None:
    """A schema minimum or maximum as a float, when the schema carries a number there."""
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _input_fields(request: InputRequest) -> tuple[InputField, ...]:
    """The fields of an input request from its JSON schema: the model's properties for data, the questions (each
    with its options) for a choice; read-only evidence properties and the schema's marker keys are not fields."""
    schema = request.fields_schema
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        return ()
    required_raw = schema.get("required")
    required = {name for name in required_raw if isinstance(name, str)} if isinstance(required_raw, list) else set()
    fields: list[InputField] = []
    for name, raw in properties.items():
        if not isinstance(raw, dict) or raw.get("readOnly") is True or "x-eng-evidence" in raw:
            continue
        options = raw.get("enum")
        if schema.get("x-eng-input") == "choice" and not isinstance(options, list):
            continue  # a choice request's fields are its questions; the rest is shown evidence
        choices = tuple(str(option) for option in options) if isinstance(options, list) else ()
        title = raw.get("title")
        fields.append(
            InputField(
                name=name,
                label=title if isinstance(title, str) and title else name,
                choices=choices,
                minimum=_bound(raw.get("minimum")),
                maximum=_bound(raw.get("maximum")),
                required=name in required,
                kind=FieldKind.TEXT if raw.get("type") == "string" and not choices else None,
            )
        )
    return tuple(fields)


def _converted_values(request: InputRequest, values: Mapping[str, str]) -> dict[str, JsonValue]:
    """A data answer's texts converted by each property's JSON type: a number, an integer, a boolean, else text."""
    properties = request.fields_schema.get("properties")
    converted: dict[str, JsonValue] = {}
    for name, text in values.items():
        raw = properties.get(name) if isinstance(properties, dict) else None
        kind = raw.get("type") if isinstance(raw, dict) else None
        try:
            if kind == "number":
                converted[name] = float(text)
            elif kind == "integer":
                converted[name] = int(text)
            elif kind == "boolean":
                converted[name] = text.strip().lower() == "true"
            else:
                converted[name] = text
        except ValueError as exc:
            raise GatewayError(f"the answer to {name} is refused: {text!r} is not a {kind}") from exc
    return converted


class LinkedGateway(NotLinkedGateway):
    """`HarnessGateway` over eng-harness. Served so far: `workspace`, `workflows` and `design_basis` (docs/linking.md
    item 3), `run_modes`, `stop_modes` and `request_stop` (item 1), `runs` and `run` (item 2, journal reads),
    `start_run`, `resume`, `approval`, `input_request`, `answer_approval`, `answer_input` and `sign_off` (items 1 to
    2, the run layer over the exchange), `servers`, `server` and `providers`, read only from `harness.toml`
    (item 21; the writers wait for item 4), and the shell reads: `profile`, `connection` and `reconnect`,
    `decisions` and `settings` from `harness.toml`, the open workspace as the one project, `notices` from the open
    requests of readable runs with its read marks and prefs kept in memory here, and `setup_state`."""

    STOP_ORIGIN: ClassVar[runs.StopOrigin] = "interface"  # who asks, in stop.json (spec 0006 4.4.8)

    def __init__(
        self,
        environ: Mapping[str, str] | None = None,
        *,
        credentials: CredentialStore | None = None,
        services: runs.RunServices | None = None,
        run_input: Callable[[str, str], Mapping[str, Any]] | None = None,
        report: bool = True,
    ) -> None:
        """``environ`` names the workspace (``ENG_WORKSPACE``) as for the command line; the process's by default.

        ``services`` are the run's collaborators (the command line's by default); ``run_input`` builds a workflow's
        input object from its name and model file — the workflow options the setup screen does not ask yet — and
        defaults to naming the model file in the workflow's first model-file field; ``report`` asks each run for
        its report page.
        """
        self._environ = dict(os.environ if environ is None else environ)
        self._credentials: CredentialStore = credentials or KeyringCredentialStore()
        self._services: runs.RunServices = services or runs.production_services()
        self._run_input = run_input or _default_run_input(self._services)
        self._report = report
        self._exchange = _Exchange()
        self._read_notices: set[str] = set()  # notice ids the engineer marked read in this session
        self._notify_prefs = NotifyPrefs()  # the interface's own prefs, kept in memory until they are stored

    def _config_path(self) -> Path | None:
        try:
            root = runs.open_workspace(self._environ).root
            return runs.resolve_config_path(None, self._environ, root)
        except (runs.RunRefusedError, runs.ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc

    def _harness_config(self) -> runs.HarnessConfig:
        """`harness.toml` as the harness reads it (the defaults when there is no file)."""
        try:
            return runs.load_config(self._config_path())
        except (runs.ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc

    def profile(self) -> Profile:
        """The engineer named in `[engine]`; the harness holds no role for them."""
        return Profile(name=self._harness_config().engine.engineer or "", role="")

    def connection(self) -> ConnectionView:
        """The gateway runs in this process, so the link is the connection: always connected, never offline."""
        return ConnectionView(state=LinkState.CONNECTED)

    def reconnect(self) -> ConnectionView:
        """Nothing to reconnect: the in-process gateway is connected, as `connection` says."""
        return self.connection()

    def decisions(self) -> DecisionsView:
        """The provider roles and `local_only` from `harness.toml`; phase 1 runs no model tier (ADR-0025)."""
        config = self._harness_config()
        try:
            providers = runs.load_providers(self._services, config)
        except (runs.ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc
        # The decision points' policies are not listed yet.
        return DecisionsView(
            decision_provider=providers.decision.name if providers.decision else "",
            llm_provider=providers.llm.name if providers.llm else "",
            local_only=config.decisions.local_only,
            phase=1,
            points=(),
        )

    def settings(self) -> SettingsView:
        """The workspace, its config file and version, and the default mode as `harness.toml` names it."""
        config = self._harness_config()
        path = self._config_path()
        return SettingsView(
            workspace=self.workspace(),
            config_path=str(path.resolve()) if path is not None else "",
            engine_version=_harness_version(),
            default_mode=_MODES.get(config.engine.default_mode, PermissionMode.TRIAL),
            language="",
            servers=(),
            providers=tuple(self.providers()),
            recent_workspaces=(),
        )

    def _workspace_project(self) -> ProjectView:
        """The open workspace as the one project: the harness has one workspace per folder."""
        folder = Path(self.workspace())
        try:
            created_at = datetime.fromtimestamp(folder.stat().st_ctime, UTC)
        except OSError as exc:
            raise GatewayError(str(exc)) from exc
        return ProjectView(
            project_id="workspace",
            name=folder.name or str(folder),
            folder=str(folder),
            created_at=created_at,
            opened_at=datetime.now(UTC),
            run_ids=tuple(r.run_id for r in self.runs()),
            active=True,
        )

    def projects(self) -> Sequence[ProjectView]:
        """The one project: the open workspace."""
        return (self._workspace_project(),)

    def project(self, project_id: str) -> ProjectView | None:
        """The open workspace when `project_id` names it ("workspace"), else None."""
        return self._workspace_project() if project_id == "workspace" else None

    def active_project(self) -> ProjectView | None:
        """The open workspace, which is always the active project."""
        return self._workspace_project()

    def notices(self) -> Sequence[Notice]:
        """One notice per open request of every readable run; a run that cannot be read is skipped."""
        found: list[Notice] = []

        def add(kind: NoticeKind, notice_id: str, title: str, at: datetime, link: str) -> None:
            found.append(
                Notice(
                    notice_id=notice_id,
                    kind=kind,
                    at=at,
                    subject=f"{title}: {notice_id.split(':', 1)[-1]}",
                    link=link,
                    read=notice_id in self._read_notices,
                )
            )

        for summary in self.runs():
            try:
                detail = self.run(summary.run_id)
            except GatewayError:
                continue  # not readable: it has no open request to show here
            if detail is None:
                continue
            title, at = detail.summary.title, detail.summary.started_at
            for request_id in detail.approvals:
                add(NoticeKind.APPROVAL, f"approval:{request_id}", title, at, f"/approvals/{request_id}")
            for request_id in detail.inputs:
                add(NoticeKind.INPUT, f"input:{request_id}", title, at, f"/inputs/{request_id}")
            if detail.awaiting_sign_off:
                add(
                    NoticeKind.SIGN_OFF,
                    f"sign_off:{detail.summary.run_id}",
                    title,
                    at,
                    f"/runs/{detail.summary.run_id}/sign-off",
                )
        return tuple(found)

    def mark_read(self, notice_id: str | None = None) -> None:
        """Keep the read marks in memory on this gateway; None marks every current notice read."""
        if notice_id is None:
            self._read_notices.update(n.notice_id for n in self.notices())
        else:
            self._read_notices.add(notice_id)

    def notify_prefs(self) -> NotifyPrefs:
        """The notification prefs kept in memory, `NotifyPrefs()` until the engineer changes them."""
        return self._notify_prefs

    def set_notify_prefs(self, prefs: NotifyPrefs) -> None:
        """Store the notification prefs in memory; they are the interface's own, not harness data."""
        self._notify_prefs = prefs

    def setup_state(self) -> SetupState:
        """Done, so the first-run guide does not take over the linked app; a stored or local key counts as set up."""
        return SetupState(
            provider_ok=any(p.key_stored or p.local for p in self.providers()),
            programs_found=False,
            server_ok=bool(self.servers()),
            done=True,
        )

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
        """The run's state and steps from its journal; None for no such run, a refusal for a journal it cannot read.

        An error the run's worker thread recorded is shown in the summary's title; the summary's state stays the
        journal's, as does everything else here.
        """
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
        summary = _summary(view)
        if (error := self._exchange.error_for(run_id)) is not None:
            summary = replace(summary, title=f"{summary.title}: {error}")
        return RunDetail(
            summary=summary,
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
        try:
            servers = {b.name: b.min_server_builds for b in discover().blocks if isinstance(b, WorkflowDef)}
        except ModuleNotFoundError:
            servers = {}  # the shipped registry cannot be imported here: no server is named, none is invented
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

    def _engineer_ports(self, run_id: str, engineer: str | None) -> EngineerPorts:
        """One port pair for `run_id`, created by that run's worker thread (the input port's run id is its own)."""
        return EngineerPorts(
            approvals=_ApprovalPort(self._exchange, self._environ, run_id),
            inputs=_InputPort(self._exchange, self._environ, run_id),
            setup=_BasisSetupPort(self._exchange, run_id, engineer, self._services),
        )

    def _launch(self, run_id: str, engineer: str | None, work: Callable[[EngineerPorts], object]) -> threading.Thread:
        """Run `work` with `run_id`'s ports on a daemon worker thread, recording any error for the run; never raises."""

        def target() -> None:
            try:
                work(self._engineer_ports(run_id, engineer))
            except Exception as exc:  # the thread must never raise out: the error is the run's, shown by `run`
                self._exchange.record_error(run_id, str(exc) or type(exc).__name__)

        thread = threading.Thread(target=target, name=f"eng-ui-run-{run_id}", daemon=True)
        thread.start()
        return thread

    def start_run(
        self,
        workflow_id: str,
        template_id: str,
        model_file: str,
        mode: PermissionMode,
        basis: dict[str, str],
        confirmed: Sequence[str],
    ) -> str:
        """Start a run on a worker thread and return its id once its journal exists; every refusal is raised first.

        The checks a start can meet are made here, synchronously, before any thread or journal exists; the run
        itself then runs in the worker (an approval or a data request without an answer holds it there, a stop
        pauses it), and the screens answer it through the exchange.
        """
        try:
            workspace = runs.open_workspace(self._environ)
            config = runs.load_config(runs.resolve_config_path(None, self._environ, workspace.root))
            permission, run_class = runs.interface_run_settings(mode.value)
            workflow = runs.workflow_for_start(self._services, workflow_id)
            if workflow.required_basis and not config.engine.engineer:
                # Without a configured engineer there is no name to confirm the basis in; say where the name is set.
                raise GatewayError(
                    f"workflow {workflow_id} needs the engineer's confirmation of the design basis:"
                    " set [engine] engineer in harness.toml first"
                )
            request = runs.StartRequest(
                workflow=workflow_id,
                mode=permission,
                run_class=run_class,
                input=self._run_input(workflow_id, model_file),
                template=template_id or None,
                basis_values=_basis_values(self._services, workflow_id, template_id, basis),
            )
            runs.check_start(self._services, config, workspace, request)
        except (runs.RunRefusedError, runs.ConfigError, runs.ContractError, TemplateInvalid, BasisInvalid) as exc:
            raise GatewayError(str(exc)) from exc
        run_id = runs.new_run_id(self._services)
        self._exchange.set_confirmed(run_id, tuple(confirmed))

        def work(ports: EngineerPorts) -> None:
            runs.start_run(
                self._services, config, workspace, request, ports, run_id=run_id, wait=True, report=self._report
            )

        thread = self._launch(run_id, config.engine.engineer, work)

        def journal_exists() -> bool:
            """True once the run's journal can be read: its file appears before its schema is written."""
            try:
                with closing(runs.open_journal(workspace, run_id)) as journal:
                    journal.run()
            except runs.RunRefusedError, JournalIntegrityError, sqlite3.Error, OSError:
                return False
            return True

        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and thread.is_alive() and not journal_exists():
            time.sleep(0.05)
        if not thread.is_alive() and not journal_exists() and (error := self._exchange.error_for(run_id)) is not None:
            raise GatewayError(error)
        return run_id

    def resume(self, run_id: str) -> None:
        """Resume a paused run on a worker thread; refuse a run that is already running, then wait until it runs."""
        try:
            workspace = runs.open_workspace(self._environ)
            config = runs.load_config(runs.resolve_config_path(None, self._environ, workspace.root))
            running = runs.is_running(workspace, run_id)
        except (runs.RunRefusedError, runs.ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc
        if running:
            raise GatewayError(f"run {run_id} is already running")

        def work(ports: EngineerPorts) -> None:
            runs.resume_run(self._services, config, workspace, run_id, ports, report=self._report)

        thread = self._launch(run_id, config.engine.engineer, work)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and thread.is_alive():
            try:
                if runs.is_running(workspace, run_id):
                    return
            except runs.RunRefusedError:
                pass  # the journal is not there yet; the worker may still be starting it
            time.sleep(0.05)

    def approval(self, request_id: str) -> ApprovalView | None:
        """The presented approval `request_id` as the screen shows it; None when this process has not presented it."""
        presented = self._exchange.presented_approval(request_id)
        if presented is None:
            return None
        run_id, request = presented
        return ApprovalView(
            request_id=request.request_id,
            run_id=run_id,
            title=request.title,
            shown_sha256=request.shown_sha256,
            host_model=", ".join(binding.model_key for binding in request.binding),
            changes=(),  # the preview's changes are linking item 13
            counts={"items": len(request.items)},
        )

    def input_request(self, request_id: str) -> InputRequestView | None:
        """The presented input request `request_id` as the ask card shows it; None when not presented here."""
        presented = self._exchange.presented_input(request_id)
        if presented is None:
            return None
        run_id, request = presented
        return InputRequestView(
            request_id=request.request_id,
            run_id=run_id,
            title=request.title,
            reason=request.title,
            fields=_input_fields(request),
            step_id="",
            asked_by=request.kind,
        )

    def answer_approval(self, request_id: str, *, shown_sha256: str, approve: bool, reason: str, engineer: str) -> None:
        """Answer a presented approval as the screens answer it; the port of its run takes the answer there."""
        presented = self._exchange.presented_approval(request_id)
        if presented is None:
            raise GatewayError(f"no open approval {request_id} in this session: resume the run to show it again")
        request = presented[1]
        try:
            answer = answers.approval_answer(
                request, shown_sha256=shown_sha256, approve=approve, by=engineer, reason=reason or None
            )
        except answers.AnswerRefusedError as exc:
            raise GatewayError(str(exc)) from exc
        self._exchange.store_answer(request_id, answer)

    def answer_input(self, request_id: str, values: dict[str, str], engineer: str) -> None:
        """Answer a presented input request: a data request takes the engineer's values, a choice their picks."""
        presented = self._exchange.presented_input(request_id)
        if presented is None:
            raise GatewayError(f"no open input {request_id} in this session: resume the run to show it again")
        request = presented[1]
        shown = answers.answer_sha256(request)
        try:
            if request.kind == "block":
                answer = answers.data_answer(
                    request, shown_sha256=shown, values=_converted_values(request, values), by=engineer
                )
            else:
                answer = answers.choice_answer(request, shown_sha256=shown, choices=values, by=engineer)
        except answers.AnswerRefusedError as exc:
            raise GatewayError(str(exc)) from exc
        self._exchange.store_answer(request_id, answer)

    def sign_off(self, run_id: str, engineer: str, exceptions: dict[str, str]) -> None:
        """Sign off a run awaiting it: approve its presented sign-off request with the hash that was shown."""
        presented = self._exchange.sign_off_request(run_id)
        if presented is None:
            raise GatewayError("the run is not waiting for a sign-off")
        if exceptions:
            raise GatewayError("sign-off exceptions are not linked to the harness yet")
        request_id, request = presented
        try:
            answer = answers.approval_answer(request, shown_sha256=request.shown_sha256, approve=True, by=engineer)
        except answers.AnswerRefusedError as exc:
            raise GatewayError(str(exc)) from exc
        self._exchange.store_answer(request_id, answer)
