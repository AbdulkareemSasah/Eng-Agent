"""The real gateway: the screens over eng-harness's public surface (ADR-0002; docs/linking.md).

This is the only module of eng-ui that imports eng_harness, and it is imported only when the real gateway is chosen
(`eng_ui.gateways.select_gateway("harness")`). Each method it serves translates harness records into the screens'
types and designs nothing; every other method still refuses through `NotLinkedGateway`, naming itself.
"""

from __future__ import annotations

import asyncio
import io
import itertools
import json
import os
import re
import sqlite3
import threading
import time
import tomllib
import traceback
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing, suppress
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path, PureWindowsPath
from typing import Any, ClassVar, Literal, cast
from urllib.parse import urlsplit

import httpx2
from eng_contract.canonical import payload_sha256
from eng_contract.kinds.basis import DesignBasis
from eng_contract.kinds.issues import ModelCheck
from eng_contract.kinds.verdicts import VerdictSet
from eng_harness import agent, answers, doctor, providers, runs, server_probe, settings
from eng_harness.basis import (
    BasisInvalid,
    BasisSetupAnswer,
    BasisSetupView,
    EngineerEntry,
    EngineerValues,
    SetupSection,
)
from eng_harness.block import WorkflowDef, discover
from eng_harness.decisions._points import DecisionPoint
from eng_harness.decisions._policy import DecisionPolicy, DecisionSettings, PointPolicyOverride, stricter_policy
from eng_harness.decisions.interfaces import ProviderError, ProviderErrorCode
from eng_harness.errors import JournalIntegrityError
from eng_harness.journal import Event, EventType, RunView, StepView
from eng_harness.kinds.calcs import DesignSummary, ModelDiff
from eng_harness.kinds.edit_cycle import AnalysisSummary, HostDesignVerdicts
from eng_harness.kinds.footing import FootingSchedule
from eng_harness.ports import ApprovalAnswer, ApprovalRequest, InputAnswer, InputRequest
from eng_harness.providers import (
    CredentialStore,
    DecisionProviderConfig,
    KeyringCredentialStore,
    LLMProviderConfig,
    ProvidersConfig,
    key_status,
    server_secret_key_ref,
)
from eng_harness.report import localized as localized_report
from eng_harness.runs import EngineerPorts, StartRequest
from eng_harness.servers import ConfigError, ServerConfig, load_servers_config
from eng_harness.servers._buildcheck import observe_checkout, standalone_checkout
from eng_harness.settings import SettingsFile
from eng_harness.templates import TemplateInvalid
from eng_harness.workflows.column_design import _points as _column_points
from eng_harness.workflows.column_design._points import COLUMN_POLICY
from eng_harness.workflows.isolated_footing import _points as _footing_points
from eng_harness.workflows.isolated_footing._points import FIX_STRATEGY_POLICY, REVIEW_POLICY
from eng_harness.workflows.model_edit_cycle import _points as _edit_points
from eng_harness.workflows.model_edit_cycle._points import ANALYSIS_POLICY, READBACK_POLICY, TURN_POLICY
from pydantic import BaseModel, JsonValue, SecretStr, ValidationError

from eng_ui import project_folders, settings_file
from eng_ui.catalog import catalog as _catalog
from eng_ui.demo_skills import SkillStore
from eng_ui.demo_system import PERIOD_DAYS, Scanner
from eng_ui.engineering import (
    Actor,
    Assumption,
    Budget,
    BudgetPeriod,
    CalcStep,
    CalcTrace,
    CalcValue,
    ChangeKind,
    CheckCounts,
    CheckStatus,
    DriftRow,
    GateEvent,
    GateKind,
    HostMessage,
    MemberChange,
    MemberResult,
    ModelRevision,
    Price,
    RevisionRole,
    RunEngineering,
    ScheduleRow,
    Severity,
    SourceKind,
    TeamPreset,
    TeamView,
    TimelineEntry,
    UsageRecord,
    Verdict,
)
from eng_ui.gateway import (
    PROGRAM_ADAPTERS,
    SERVER_ADAPTERS,
    AboutView,
    AgentReply,
    ApprovalView,
    AuditEntry,
    BasisSection,
    BasisValue,
    Capabilities,
    Component,
    Confirm,
    ConnectionView,
    ConnState,
    DecisionsView,
    DoctorRow,
    FieldKind,
    GatewayError,
    InputField,
    InputRequestView,
    InstalledProgram,
    LastRun,
    LinkState,
    MemoryDone,
    MemoryFact,
    MemoryView,
    ModelOption,
    Notice,
    NoticeKind,
    NotifyPrefs,
    PermissionMode,
    PointPolicy,
    Preview,
    PreviewSummary,
    Profile,
    ProviderDraft,
    ProviderKind,
    ProviderPreset,
    ProviderRefusedError,
    ProviderRole,
    ProviderView,
    ReconcileQuestion,
    RunDetail,
    RunProposal,
    RunServer,
    RunState,
    RunSummary,
    ServerDraft,
    ServerEntry,
    ServerStatus,
    ServerTool,
    SettingsView,
    SetupQuestion,
    SetupState,
    ShownItem,
    StepState,
    StopMode,
    ToolEffect,
    Transport,
    WorkflowOption,
)
from eng_ui.gateway import Check as SignOffCheck
from eng_ui.gateway import StepView as ScreenStep
from eng_ui.gateway import Suggestion as SetupSuggestion
from eng_ui.gateway import Verdict as CheckVerdict
from eng_ui.i18n_requests import shown_in
from eng_ui.not_linked import NotLinkedGateway
from eng_ui.projects import ProjectFile, ProjectView
from eng_ui.skills import NAME, SKILL_FILE, SkillLoad, SkillRole, SkillSourceKind, SkillView, parse, read_text
from eng_ui.version import app_version


def _version_of(distribution: str) -> str:
    """An installed distribution's version, or "" when this copy has no metadata for it."""
    try:
        return version(distribution)
    except PackageNotFoundError:
        return ""


# The workflow policy of each shipped decision point (its `_points.py` constant) and the workflow that declares
# it: the base policies `decisions()` merges `[decisions.point_policies]` onto and the writes check against.
_POINT_POLICIES: dict[str, DecisionPolicy] = {
    "footing_fix_strategy": FIX_STRATEGY_POLICY,
    "footing_review": REVIEW_POLICY,
    "edit_cycle_readback_result": READBACK_POLICY,
    "edit_cycle_analysis_messages": ANALYSIS_POLICY,
    "edit_cycle_engineer_turn": TURN_POLICY,
    "column_design_member_action": COLUMN_POLICY,
    "column_design_engineer_turn": COLUMN_POLICY,
    "column_revit_map_result": COLUMN_POLICY,
    "column_revit_readback_result": COLUMN_POLICY,
}
_POINT_MODULES: tuple[tuple[object, str], ...] = (
    (_footing_points, "isolated_footing_design"),
    (_edit_points, "model_edit_cycle"),
    (_column_points, "column_design"),
)
_MODEL_SUFFIXES = frozenset({".edb", ".fdb", ".sdb", ".rvt", ".ideacon"})  # the model files a folder may hold


def _point_catalog() -> tuple[tuple[DecisionPoint, DecisionPolicy, str], ...]:
    """Every shipped decision point with its workflow policy and workflow id, sorted by point name."""
    rows: list[tuple[DecisionPoint, DecisionPolicy, str]] = []
    for module, workflow in _POINT_MODULES:
        for value in vars(module).values():  # the points the module declares, as `discover()` collects them
            if isinstance(value, DecisionPoint):
                rows.append((value, _POINT_POLICIES.get(value.name, DecisionPolicy()), workflow))
    return tuple(sorted(rows, key=lambda row: row[0].name))


def _point_view(
    point: DecisionPoint, base: DecisionPolicy, workflow: str, decisions_settings: DecisionSettings
) -> PointPolicy:
    """One point as the screen shows it: the effective (workflow merged with the stricter override) policy and,
    when a release of the point's current version stands in `harness.toml`, its written record."""
    effective = stricter_policy(base, decisions_settings.point_policies.get(point.name))
    release = decisions_settings.shadow_released.get(point.name)
    released = (
        release.record
        if release is not None and release.point_version == point.version and release.record.strip()
        else ""
    )
    return PointPolicy(
        point.name,
        point.title,
        workflow,
        model=effective.model,
        llm=effective.llm,
        min_confidence=effective.min_confidence,
        timeout_ms_model=effective.timeout_ms_model,
        timeout_ms_llm=effective.timeout_ms_llm,
        require_engineer=effective.require_engineer,
        released=released,
        title_ar=titles.ar if (titles := runs.point_title(point.name)) is not None else "",
    )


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


def _as_text(value: object) -> str:
    return "" if value is None else str(value)


def _preview_ref_text(value: object) -> str:
    """One stored preview ref as its text: the string itself, or the ``$ref`` of its mapping."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, Mapping):
        return _as_text(value.get("$ref"))
    ref = getattr(value, "ref", None)
    return _as_text(ref) if ref is not None else str(value)


def _preview_model_text(value: object) -> str:
    """One stored preview model as its text: the key string itself, or its ``model_key``."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, Mapping):
        return _as_text(value.get("model_key"))
    key = getattr(value, "model_key", None)
    return _as_text(key) if key is not None else str(value)


def _shown_preview(payload: Mapping[str, object]) -> tuple[tuple[ShownItem, ...], tuple[str, ...], str]:
    """The preview the hash covers, as shown items, model keys and the diff ref, each copied as text."""
    items: list[ShownItem] = []
    raw_items = payload.get("items")
    if isinstance(raw_items, list):
        for entry in raw_items:
            if isinstance(entry, Mapping):
                raw_refs = entry.get("refs")
                refs = tuple(_preview_ref_text(ref) for ref in raw_refs) if isinstance(raw_refs, list) else ()
                items.append(ShownItem(id=_as_text(entry.get("id")), label=_as_text(entry.get("label")), refs=refs))
    raw_models = payload.get("models")
    models = tuple(_preview_model_text(model) for model in raw_models) if isinstance(raw_models, list) else ()
    return tuple(items), models, _preview_ref_text(payload.get("diff_ref"))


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
_IN_FLIGHT = "engine.in_flight"  # the engine's question whether an interrupted write reached the model


def _counted(suggestion: object) -> bool:
    """A suggestion that carries the provider's own token figures."""
    return isinstance(suggestion, dict) and any(
        isinstance(suggestion.get(key), int) for key in ("input_tokens", "output_tokens")
    )


def _usage_record(at: datetime, run_id: str, step_id: str, suggestion: Any) -> UsageRecord:
    """A usage record from a suggestion: `by` is `model:<provider>/<model>@<version>` (tier 2, the decision model)
    or `llm:...` (tier 3, the team leader)."""
    by = str(suggestion.get("by", ""))
    kind, _, named = by.partition(":")
    provider, _, model = named.partition("/")
    return UsageRecord(
        at=at,
        run_id=run_id,
        step_id=step_id,
        role="decision" if kind == "model" else "leader",
        provider=provider,
        model=model.rpartition("@")[0] or model,
        input_tokens=int(suggestion.get("input_tokens") or 0),
        output_tokens=int(suggestion.get("output_tokens") or 0),
    )


def _when(text: str) -> datetime:
    at = datetime.fromisoformat(text)
    return at if at.tzinfo else at.replace(tzinfo=UTC)


def _state(view: RunView) -> RunState:
    # A completed run whose calcs are draft is DONE, not waiting: the sign-off it waited on is a step
    # inside the workflow, so by RUN_COMPLETED nothing is pending; the Draft/Signed badge says the rest.
    if view.pending:
        return RunState.WAITING
    return _RUN_STATES.get(view.status, RunState.FAILED)


def _summary(view: RunView, titles: dict[str, tuple[str, str]] | None = None) -> RunSummary:
    """The run listed by its workflow's readable titles, as the harness declares them (English and Arabic)."""
    title_en, title_ar = (titles or {}).get(view.workflow, ("", ""))
    return RunSummary(
        run_id=view.run_id,
        workflow_id=view.workflow,
        title=title_en or view.workflow,  # the journal names the workflow; it holds no separate title
        state=_state(view),
        started_at=_when(view.started_at),
        model_file="",  # linking item 11 reads the run's input; nothing is shown until then
        pending=len(view.pending),
        title_en=title_en,
        title_ar=title_ar,
    )


def _unreadable(folder: Path, run_id: str, error: str) -> RunSummary:
    """A run whose journal cannot be read: listed with its error, dated by its folder (the journal holds the date)."""
    return RunSummary(
        run_id=run_id,
        workflow_id="",
        title=error,  # the error, never the run's id: a list shows a readable name, not an internal id
        state=RunState.FAILED,
        started_at=datetime.fromtimestamp(folder.stat().st_mtime, UTC),
        model_file="",
    )


def _step(step: StepView, server: str = "", workflow: str = "", started_at: datetime | None = None) -> ScreenStep:
    titled = runs.step_title(workflow, step.kind, step.name)  # copied from the workflow's declaration, never generated
    return ScreenStep(
        step_id=f"{step.path}#{step.attempt}" if step.attempt > 1 else step.path,
        title=step.name,
        state=_STEP_STATES.get(step.status, StepState.PENDING),
        seconds=step.duration_ms / 1000 if step.duration_ms is not None else None,
        detail=step.error.message if step.error is not None else "",
        result=step.result_ref or "",
        server=server,
        title_en=titled.en if titled is not None else "",
        title_ar=titled.ar if titled is not None else "",
        started_at=started_at,
    )


def _server_name_for_host_key(host_key: str, sections: Sequence[RunServer]) -> str:
    """The section that served a host, by its host_key; the host_key itself when none or several sections claim it."""
    matching = [s.name for s in sections if s.host_key == host_key]
    return matching[0] if len(matching) == 1 else host_key


def _run_servers(sections: Sequence[RunServer], seen_host_keys: set[str]) -> tuple[RunServer, ...]:
    """The sections this run used: those whose host_key the journal names, or every section when none appears."""
    if not seen_host_keys:
        return tuple(sections)
    used = tuple(s for s in sections if s.host_key in seen_host_keys)
    return used or tuple(sections)


_PROFILE_REFUSAL = (
    "only a generic-mcp server declares tools in harness.toml: this adapter's allowlist is packaged and "
    "reviewed, so a tool declaration is a reviewed edit to the profile file, not a setting"
)
_HOST_TEST_NOTE = "testing starts this server, which starts its host program (a hidden program per test)"
_LAUNCH_ADAPTERS = ("safe-mcp", "sap2000-mcp", "etabs-mcp")
_LAUNCH_PROGRAMS = {"etabs-mcp": "ETABS", "safe-mcp": "SAFE", "sap2000-mcp": "SAP2000", "revit-mcp": "Revit"}


def _without_running_loop[Result](work: Callable[[], Result]) -> Result:
    """Run `work` in a thread with no running event loop when this thread has one (the harness's checks run their
    own loop); on a thread without a loop, `work` runs here as it is."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return work()
    outcome: list[tuple[bool, object]] = []

    def target() -> None:
        try:
            outcome.append((True, work()))
        except BaseException as exc:  # handed back to the calling thread below, never swallowed
            outcome.append((False, exc))

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join()
    succeeded, value = outcome[0] if outcome else (False, RuntimeError("the check did not run"))
    if not succeeded:
        raise value if isinstance(value, BaseException) else RuntimeError("the check did not run")
    return cast(Result, value)


def _launches_host(section: ServerConfig) -> bool:
    """Whether starting `section`'s server starts its host program (the decision `test_server`'s note reads)."""
    args = tuple(section.args)
    launches = any(arg == "--host-mode" and following == "launch" for arg, following in itertools.pairwise(args))
    return launches or section.adapter in _LAUNCH_ADAPTERS


def _test_blocked_reason(section: ServerConfig) -> str:
    """Why a test started from here must not start `section`; "" when its test starts no host program.

    This is the one decision both the card's test note and `check_servers` read: an attaching server is
    refused by the harness (`server_probe.attach_refusal`), and a server whose start launches its host
    program names that program. A server with no reason here may be tested from here.
    """
    refusal = server_probe.attach_refusal(section)
    if refusal is not None:
        return refusal
    if _launches_host(section):
        program = section.product or _LAUNCH_PROGRAMS.get(section.adapter, section.adapter)
        return f"testing this server would start {program} (a hidden program per test)"
    return ""


def _test_note(section: ServerConfig) -> str:
    """Why testing `section` needs care: the harness's attach refusal, else that a test launches its host program."""
    refusal = server_probe.attach_refusal(section)
    if refusal is not None:
        return refusal
    if _launches_host(section):
        return _HOST_TEST_NOTE
    return ""


# Defaults for a new `[servers.<name>]` section (lane 7, v1; HANDOFF.md). Every value is copied from the
# known-good sections of eng-harness's own test_config.py (tests/unit/servers): `_etabs`, `_safe`, `_sap2000`,
# `_revit_mcp`, `_idea_statica` and `_generic` there — host_key, product, client_grace_s = 5, audit_log = false
# for the standalone adapters, one `main` role (session/call/long, call_timeout_s = 10; revit-mcp 1200), and for
# idea-statica-mcp its `legacy21` route and toolsets, for revit-mcp its toolsets, for generic-mcp the `dxf_mcp`
# profile (the one packaged profile, adapters/generic_mcp/profiles/dxf_mcp.toml). The build pin is never copied:
# it is computed from the checkout the command runs (see `_build_pin`).
@dataclass(frozen=True)
class _NewServerDefaults:
    host_key: str
    product: str = ""
    audit_log: bool | None = None
    profile: str = ""
    route: str = ""
    toolsets: tuple[str, ...] = ()
    call_timeout_s: int = 10


_NEW_SERVER_DEFAULTS: dict[str, _NewServerDefaults] = {
    "etabs-mcp": _NewServerDefaults(host_key="etabs", product="ETABS", audit_log=False),
    "safe-mcp": _NewServerDefaults(host_key="safe", product="SAFE", audit_log=False),
    "sap2000-mcp": _NewServerDefaults(host_key="sap2000", product="SAP2000", audit_log=False),
    "revit-mcp": _NewServerDefaults(
        host_key="revit",
        product="Revit",
        audit_log=False,
        toolsets=("core", "read", "structure_read"),
        call_timeout_s=1200,
    ),
    "idea-statica-mcp": _NewServerDefaults(
        host_key="idea",
        product="IDEA",
        audit_log=False,
        route="legacy21",
        toolsets=("core", "file", "read", "edit", "link", "analysis", "results", "define"),
    ),
    "generic-mcp": _NewServerDefaults(host_key="dxf", profile="dxf_mcp"),
}


def _flag_arg(args: Sequence[str], flag: str) -> str | None:
    """The value of `--flag value` or `--flag=value` in `args`; `None` when absent or bare."""
    for index, arg in enumerate(args):
        if arg == flag and index + 1 < len(args) and not args[index + 1].startswith("--"):
            return args[index + 1]
        if arg.startswith(flag + "="):
            return arg.partition("=")[2] or None
    return None


def _named_checkout(command: str, args: Sequence[str]) -> Path | None:
    """The checkout a new section's command runs from: `--project`/`--directory`, else a `.venv` entry point."""
    for flag in ("--project", "--directory"):
        value = _flag_arg(args, flag)
        if value:
            return Path(value)
    return standalone_checkout(command, tuple(args))


def _checkout_version(checkout: Path, adapter: str, commit: str, current: SettingsFile) -> str | None:
    """The pinned `version` of a checkout: its `pyproject.toml` `[project] version`, else the version an
    existing section for the same adapter already pins at the same commit (never an invented one)."""
    try:
        data = tomllib.loads((checkout / "pyproject.toml").read_text(encoding="utf-8"))
    except OSError, tomllib.TOMLDecodeError:
        data = {}
    project = data.get("project")
    if isinstance(project, Mapping):
        version = project.get("version")
        if isinstance(version, str) and version:
            return version
    servers = current.data.get("servers")
    if isinstance(servers, Mapping):
        for section in servers.values():
            if not isinstance(section, Mapping) or section.get("adapter") != adapter:
                continue
            build = section.get("build")
            if isinstance(build, Mapping) and build.get("server_commit") == commit:
                pinned = build.get("version")
                if isinstance(pinned, str) and pinned:
                    return pinned
    return None


def _build_pin(adapter: str, checkout: Path | None, current: SettingsFile) -> dict[str, str]:
    """The owner build pin of the checkout a new section runs from, read as the harness's build check reads it
    (`observe_checkout`: git HEAD and the `uv.lock` SHA-256). A missing piece refuses the save in words."""
    if checkout is None:
        raise GatewayError(
            "a new server needs its build pin (server commit, uv.lock hash and version), which is read from"
            " the checkout it runs: start it with uv run --project or --directory <checkout>, or name its"
            " installed entry point inside the checkout's .venv; nothing was written"
        )
    observed = observe_checkout(checkout)
    if observed.head is None:
        raise GatewayError(
            f"a new server needs its build pin, but the checkout {checkout} has no .git, so its HEAD cannot"
            " be read; nothing was written"
        )
    if observed.lock_sha256 is None:
        raise GatewayError(
            f"a new server needs its build pin, but the checkout {checkout} has no uv.lock that can be read;"
            " nothing was written"
        )
    version = _checkout_version(checkout, adapter, observed.head, current)
    if version is None:
        raise GatewayError(
            f"a new server needs its build pin version, but it cannot be read from {checkout / 'pyproject.toml'}"
            " (no [project] version, and no existing section pins this checkout); nothing was written"
        )
    return {"server_commit": observed.head, "uv_lock_sha256": observed.lock_sha256, "version": version}


HIDDEN = "•••"  # what the screens show in place of a value that may be a credential
# An argument whose flag names one of these words carries a value that may be a credential.
_CREDENTIAL_FLAG = re.compile(r"key|token|secret|passw|auth|credential|bearer|cookie", re.IGNORECASE)
_URL_CREDENTIALS = re.compile(r"(?P<scheme>[a-z][a-z0-9+.-]*://)[^/@\s]+@", re.IGNORECASE)


def _hidden_args(args: Sequence[str]) -> tuple[tuple[str, ...], bool]:
    """The arguments as a reveal shows them, and whether any was masked: the second layer behind the reveal.

    Masked: the value of a flag that names a credential (`--api-key=v`, or `--token v`), any argument whose own text
    names one (`Authorization: Bearer v`), and the user and password of a URL (`https://user:pass@host`). A value that
    names nothing (a positional secret) cannot be told apart, which is why no argument value is in a server entry and
    the reveal is an explicit request.
    """
    shown: list[str] = []
    hidden = False
    value_next = False
    for arg in args:
        if value_next:
            shown.append(HIDDEN)
            hidden, value_next = True, False
            continue
        masked = _URL_CREDENTIALS.sub(lambda m: f"{m.group('scheme')}{HIDDEN}@", arg)
        flag, equals, _value = masked.partition("=")
        if flag.startswith("-") and _CREDENTIAL_FLAG.search(flag):
            if equals:
                masked = f"{flag}={HIDDEN}"
            else:
                value_next = True
        elif _CREDENTIAL_FLAG.search(masked):
            masked = HIDDEN  # an argument that names a credential in its own text, such as an Authorization header
        hidden = hidden or masked != arg
        shown.append(masked)
    return tuple(shown), hidden


_ARGS_TOOLSETS = ("etabs-mcp", "safe-mcp", "sap2000-mcp")  # their sections carry `--toolsets` in `args`
_FIELD_TOOLSETS = ("revit-mcp", "idea-statica-mcp")  # their launchers build `--toolsets` from the `toolsets` key


def _flag_toolsets(args: Sequence[str]) -> tuple[str, ...] | None:
    """The `--toolsets` value in `args` (either spelling) as names; `None` when the flag is absent."""
    for index, arg in enumerate(args):
        if arg == "--toolsets" and index + 1 < len(args) and not args[index + 1].startswith("--"):
            return tuple(item.strip() for item in args[index + 1].split(",") if item.strip())
        if arg.startswith("--toolsets="):
            return tuple(item.strip() for item in arg.partition("=")[2].split(",") if item.strip())
    return None


def _effective_toolsets(section: ServerConfig) -> tuple[str, ...]:
    """The toolsets the section serves: its `--toolsets` argument when it carries one, else its `toolsets` key."""
    flagged = _flag_toolsets(section.args)
    return flagged if flagged is not None else tuple(section.toolsets)


def _toolset_counts(section: ServerConfig) -> tuple[tuple[str, int], ...]:
    """Every toolset the adapter offers with its tool count, from the interface's catalog of the server's tools.

    The catalog is keyed by adapter (or, for generic-mcp, by its profile's server); an adapter it does not
    list offers the picker no known toolsets, so the counts stay empty and no picker is shown.
    """
    found = None
    if section.adapter in _ARGS_TOOLSETS or section.adapter in _FIELD_TOOLSETS:
        found = _catalog(section.adapter)
    elif section.adapter == "generic-mcp" and section.profile:
        found = _catalog(section.profile.replace("_", "-"))
    return tuple((name, found.count(name)) for name in found.toolsets) if found is not None else ()


def _chosen_toolsets(toolsets: Sequence[str]) -> tuple[str, ...]:
    """A toolset choice as written: `core` first (it always stays on), then the rest once, in the order given."""
    chosen = ["core"]
    for item in toolsets:
        name = item.strip()
        if name and name.lower() != "core" and name not in chosen:
            chosen.append(name)
    return tuple(chosen)


def _apply_toolsets(table: dict[str, Any], adapter: str, chosen: Sequence[str], name: str) -> None:
    """Rewrite `table`'s toolsets the way `adapter` keeps them; a server with no toolsets setting is refused."""
    args = table.get("args")
    stored = [arg for arg in args if isinstance(arg, str)] if isinstance(args, list | tuple) else []
    if adapter in _ARGS_TOOLSETS or (adapter == "generic-mcp" and _flag_toolsets(stored) is not None):
        value = ",".join(chosen)
        rewritten: list[str] = []
        found = False
        index = 0
        while index < len(stored):
            arg = stored[index]
            if arg == "--toolsets":
                rewritten += ["--toolsets", value]
                found = True
                index += 2 if index + 1 < len(stored) and not stored[index + 1].startswith("--") else 1
            elif arg.startswith("--toolsets="):
                rewritten.append(f"--toolsets={value}")
                found = True
                index += 1
            else:
                rewritten.append(arg)
                index += 1
        if not found:
            rewritten += ["--toolsets", value]
        table["args"] = rewritten
        return
    if adapter in _FIELD_TOOLSETS:
        table["toolsets"] = list(chosen)
        return
    raise GatewayError(
        f"server {name!r} ({adapter}) has no toolsets setting: its tools are not chosen by toolsets in harness.toml"
    )


_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _packaged_fingerprint(section: ServerConfig) -> str:
    """The fingerprint the packaged allowlist or profile pins for this adapter; "" when none can be read."""
    try:
        if section.adapter == "generic-mcp":
            profile = doctor._doctor_profile(section.profile)
            return profile.fingerprint if profile is not None else ""
        allowlist = doctor._doctor_allowlist(section.adapter)
        return allowlist.tool_fingerprint if allowlist is not None else ""
    except Exception:  # a load with several products or routes pins none the card can name
        return ""


def _secret_stored(store: CredentialStore | None, name: str, variable: str) -> bool:
    """Whether `variable`'s value is in the credential store (the value itself is never returned here)."""
    if store is None:
        return False
    try:
        secret = store.get(server_secret_key_ref(name, variable))
    except ProviderError, ValueError:
        return False
    return secret is not None and bool(secret.get_secret_value())


def _server(name: str, section: ServerConfig, credentials: CredentialStore | None = None) -> ServerEntry:
    """A `[servers.<name>]` section for the screens: no value of `env` and no argument is ever copied here (any of
    them may be a credential kept in harness.toml); the names of the set variables and the number of arguments are.
    The arguments are shown only by `reveal_server_args`, on the engineer's request. Secret values likewise never
    reach here: only their names (`secret_env`), which of them are stored, the section's fingerprint pin and the
    packaged fingerprint (for the Details expander) are carried."""
    return ServerEntry(
        name=name,
        transport=Transport.STDIO,  # the harness runs stdio servers only (ADR-0038)
        adapter=section.adapter,
        command=_URL_CREDENTIALS.sub(lambda m: f"{m.group('scheme')}{HIDDEN}@", section.command),
        args=(),
        env={},
        env_set=tuple(section.env),
        secret_env=tuple(section.secret_env),
        secrets_stored=tuple(v for v in section.secret_env if _secret_stored(credentials, name, v)),
        pinned_fingerprint=section.tool_fingerprint_pin or "",
        packaged_fingerprint=_packaged_fingerprint(section),
        args_hidden=bool(section.args),
        arg_count=len(section.args),
        testable=section.enabled and server_probe.attach_refusal(section) is None,
        reviewed_edits_only=section.adapter != "generic-mcp",
        declared_tools=tuple(
            ServerTool(
                name=tool_name,
                effect=ToolEffect(declaration.effect),
                confirm=Confirm(declaration.confirm or ("never" if declaration.effect == "read" else "approved")),
                declared=True,
            )
            for tool_name, declaration in sorted(section.declared_tools.items())
        ),
        toolsets=_effective_toolsets(section),
        toolset_counts=_toolset_counts(section),
        enabled=section.enabled,
        program=section.product,
        third_party=section.adapter == "generic-mcp",
        state=ConnState.UNCHECKED,  # reading the file tests nothing
        test_note=_test_note(section),
    )


_STORE_DOWN = "credential_store"  # spec 0009 ProviderErrorCode.CREDENTIAL_STORE
_MODEL_CACHE_TTL_S = 300  # lane 18 P1: a model list is cached for a few minutes; Refresh fetches it again


def url_no_local(base_url: str) -> bool:
    """True when the base URL is not a loopback one (the listing is then a network call)."""
    host = (urlsplit(base_url).hostname or "").lower()
    return host not in ("127.0.0.1", "localhost", "::1")


def _provider(section: DecisionProviderConfig | LLMProviderConfig, store: CredentialStore) -> ProviderView:
    """One `[providers.*]` table; whether its key is set comes from `key_status`, which never returns the key."""
    status = key_status(store, section.key_ref) if section.key_ref is not None else "key absent"
    if isinstance(section, DecisionProviderConfig):
        if section.backend == "typesafe":
            kind = ProviderKind.TYPESAFE
        elif section.style == "anthropic":
            kind = ProviderKind.ANTHROPIC_COMPATIBLE
        else:
            kind = ProviderKind.OPENAI_COMPATIBLE
        max_output = None
        effort: str | None = None
    else:
        kind = ProviderKind.ANTHROPIC_COMPATIBLE if section.style == "anthropic" else ProviderKind.OPENAI_COMPATIBLE
        max_output = section.max_output_tokens
        effort = section.reasoning_effort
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
        reasoning_effort=effort,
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
            self._keep_if_same(request.request_id, request.shown_sha256)

    def present_input(self, run_id: str, request: InputRequest) -> None:
        with self.lock:
            self.inputs[request.request_id] = (run_id, request)
            self._keep_if_same(request.request_id, request.fields_schema_sha256)

    def _keep_if_same(self, request_id: str, shown_sha256: str) -> None:
        """A fresh showing takes no stale answer; an answer given to this same request as shown (the same hash), for
        example in the moment between a resume and the engine showing it again, is kept, and the engine checks it."""
        given = self.answers.get(request_id)
        if given is not None and given.shown_sha256 != shown_sha256:
            self.answers.pop(request_id, None)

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
            # The presented request stays in the exchange: the engine may refuse the answer and keep the
            # request open, and then the card must show again. The run page only draws it while the journal
            # still lists the request open, and a fresh presentation clears any stale stored answer.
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
    """The default run input: the first model-file field of the workflow named with the model file, else nothing.

    A workflow with a second model-file field (the footing design's SAFE model) names it when the model file's
    folder holds exactly one other model file of a different kind: the folder's own contents, never a guess
    between several. With none or several, the field stays unset and the workflow simply does not cross-check.
    """

    def build(workflow_id: str, model_file: str) -> Mapping[str, JsonValue]:
        if not model_file:
            return {}
        fields = runs.model_file_fields(runs.workflow_for_start(services, workflow_id))
        if not fields:
            return {}
        given: dict[str, JsonValue] = {fields[0]: model_file}
        if len(fields) == 2:
            folder = Path(model_file).parent
            siblings = (
                [
                    str(path)
                    for path in folder.iterdir()
                    if path.is_file()
                    and path.suffix.lower() in _MODEL_SUFFIXES
                    and path.suffix.lower() != Path(model_file).suffix.lower()
                    and path != Path(model_file)
                ]
                if folder.is_dir()
                else []
            )
            if len(siblings) == 1:
                given[fields[1]] = siblings[0]
        return given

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


def _is_path(raw: Mapping[str, object]) -> bool:
    """Whether a JSON-schema property names a file path (`format: path`, alone or in an `anyOf` with null)."""
    if raw.get("format") == "path":
        return True
    alternatives = raw.get("anyOf")
    return isinstance(alternatives, list) and any(
        isinstance(item, dict) and item.get("format") == "path" for item in alternatives
    )


def _shadow_suggestions(request: InputRequest) -> tuple[str, ...]:
    """The texts of the shadow suggestions the engine put on a decision request as read-only evidence."""
    properties = request.fields_schema.get("properties")
    if not isinstance(properties, dict):
        return ()
    return tuple(
        str(raw["default"])
        for raw in properties.values()
        if isinstance(raw, dict)
        and raw.get("x-eng-evidence") is True
        and raw.get("title") == runs.SHADOW_SUGGESTION_LABEL
        and isinstance(raw.get("default"), str)
    )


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
                kind=(
                    FieldKind.FILE
                    if _is_path(raw)
                    else FieldKind.TEXT
                    if raw.get("type") == "string" and not choices
                    else None
                ),
            )
        )
    return tuple(fields)


def _converted_values(request: InputRequest, values: Mapping[str, str]) -> dict[str, JsonValue]:
    """A data answer's texts converted by each property's JSON type: a number, an integer, a boolean, an object
    or array parsed from the JSON text the engineer typed, else text. An object or array that is not valid JSON
    (or not of that kind) is refused here, so the ask card stays and can be corrected."""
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
            elif kind in ("object", "array"):
                parsed = json.loads(text)
                if kind == "object" and not isinstance(parsed, dict):
                    raise GatewayError(f"the answer to {name} is refused: expected a JSON object")
                if kind == "array" and not isinstance(parsed, list):
                    raise GatewayError(f"the answer to {name} is refused: expected a JSON array")
                converted[name] = parsed
            elif kind is None:
                # A nested model property carries a $ref (or a union), not a type: the typed JSON text is the
                # value when it parses to an object or array, else the text itself (the engine validates).
                try:
                    parsed = json.loads(text)
                except ValueError:
                    converted[name] = text
                else:
                    converted[name] = parsed if isinstance(parsed, (dict, list)) else text
            else:
                converted[name] = text
        except ValueError as exc:
            raise GatewayError(f"the answer to {name} is refused: {text!r} is not a {kind}") from exc
    return converted


def _changes_from_model_diff(payload: ModelDiff) -> tuple[MemberChange, ...]:
    """One row per property of each changed change of a model diff; a property the payload lacks stays empty."""
    rows: list[MemberChange] = []
    for change in payload.changes:
        if change.change != "changed":
            continue
        for prop in change.properties:
            rows.append(
                MemberChange(
                    member="/".join(change.key),
                    member_kind=change.section,
                    prop=prop.pointer,
                    before="" if prop.before is None else str(prop.before),
                    after="" if prop.after is None else str(prop.after),
                    unit=prop.unit or "",
                    kind=ChangeKind(change.change),
                    by="agent",
                    step_id="",
                )
            )
    return tuple(rows)


def _drifts_from_analysis_summary(payload: AnalysisSummary) -> tuple[DriftRow, ...]:
    """One row per governing-drift entry of an analysis summary, by direction, against the summary's own limit.

    A row's status is the harness's, never ratio against limit worked out here: it fails when the harness lists it as
    exceeding, passes when the harness's summary says PASS, and has no status otherwise.
    """
    exceeding = {(e.direction, e.story, e.case) for e in payload.exceeding}
    rows: list[DriftRow] = []
    for direction in sorted(payload.governing_drift):
        governing = payload.governing_drift[direction]
        status: CheckStatus | None = None
        if (direction, governing.story, governing.case) in exceeding:
            status = CheckStatus.FAILED
        elif payload.status == "PASS":
            status = CheckStatus.PASSED
        rows.append(
            DriftRow(
                story=governing.story,
                direction=direction,
                ratio=governing.ratio,
                limit=payload.limit_ratio,
                limit_ref=payload.limit_ref,
                ratio_before=None,
                status=status,
            )
        )
    return tuple(rows)


def _verdicts(payload: VerdictSet | HostDesignVerdicts) -> tuple[Verdict, ...]:
    """The verdicts as the screens show them: every value and status copied from the payload, host verdicts kept as
    the program's own. The interface never decides a status: an unconfirmed SBC 304 clause arrives as the code pack's
    own NEEDS_ENGINEER, and a confirmed one as its own PASS or FAIL."""
    rows: list[Verdict] = []
    for verdict in payload.verdicts:
        unit = ""
        if verdict.demand is not None:
            unit = verdict.demand.unit
        elif verdict.capacity is not None:
            unit = verdict.capacity.unit
        rows.append(
            Verdict(
                check_id=verdict.check_id,
                code=verdict.code,
                clause=verdict.clause or "",
                title=verdict.check_id,
                subject=verdict.subject.id,
                demand=verdict.demand.value if verdict.demand is not None else None,
                capacity=verdict.capacity.value if verdict.capacity is not None else None,
                unit=unit,
                ratio=verdict.ratio,
                status=CheckStatus(verdict.status.value.lower()),
                combo=verdict.subject.case or "",
                trace_id=verdict.trace_ref or "",
                note="; ".join(verdict.assumptions),
                source=verdict.source.value,
                ratio_limit=verdict.ratio_limit,
            )
        )
    return tuple(rows)


def _check_counts(payload: VerdictSet | HostDesignVerdicts, kind: str) -> CheckCounts:
    """The payload's own count of verdicts per status, copied; the screens never count the verdicts again."""
    return CheckCounts(
        counts=tuple((CheckStatus(status.value.lower()), n) for status, n in payload.counts.items()), source=kind
    )


def _traces(payload: VerdictSet | HostDesignVerdicts) -> tuple[CalcTrace, ...]:
    """The traces as the screens show them: the payload's inputs, cited constants and steps copied, the fields it does
    not carry (clause, title, demand, capacity, a substituted text) empty, and a trace with no status listed with
    no status, never dropped and never given one here."""
    rows: list[CalcTrace] = []
    for index, trace in enumerate(payload.traces):
        rows.append(
            CalcTrace(
                trace_id=f"#/traces/{index}",
                check_id=trace.calc_id,
                clause="",
                title="",
                subject=trace.subject.id if trace.subject is not None else "",
                inputs=tuple(
                    CalcValue(
                        symbol=item.name,
                        value=str(item.value),
                        unit=item.unit or "",
                        source=item.ref or "",
                    )
                    for item in trace.inputs
                ),
                constants=tuple(
                    CalcValue(
                        symbol=constant.name,
                        value=str(constant.cited.value),
                        unit=constant.cited.unit,
                        source=constant.cited.source,
                    )
                    for constant in trace.constants
                ),
                steps=tuple(
                    CalcStep(
                        symbol=step.name,
                        formula=step.formula,
                        substituted="",
                        value=str(step.value),
                        unit=step.unit or "",
                        source=step.source,
                    )
                    for step in trace.steps
                ),
                demand="",
                capacity="",
                ratio=None,
                status=CheckStatus(trace.status.value.lower()) if trace.status is not None else None,
                assumptions=(),
                gaps=(),
                messages=tuple(trace.messages),  # the calculation's own messages, as written
            )
        )
    return tuple(rows)


def _assumptions_from_design_basis(payload: DesignBasis) -> tuple[Assumption, ...]:
    """One assumption per design-basis field, in payload order: its value, unit, source scheme, source and citation."""
    rows: list[Assumption] = []
    for path, field in payload.fields.items():
        detail = field.source if field.citation is None else f"{field.source}; {field.citation}"
        rows.append(
            Assumption(
                name=path,
                value=field.value if isinstance(field.value, str) else str(field.value),
                unit=field.unit or "",
                source=SourceKind(field.source.split(":", 1)[0]),
                detail=detail,
                confirmed=field.confirmed,
                confidence=None,
                used_by=(),
            )
        )
    return tuple(rows)


def _members_from_design_summary(payload: DesignSummary) -> tuple[MemberResult, ...]:
    """One member result per member of a design summary: its ratio and status copied, an absent ratio staying absent."""
    return tuple(
        MemberResult(
            member=member.subject_id,
            member_kind=member.subject_kind.value,
            story="",
            section="",
            ratio=member.ratio,
            status=CheckStatus(member.status.value.lower()),
            check_id=member.check_id,
            combo="",
            ratio_before=None,
        )
        for member in payload.members
    )


def _messages_from_model_check(payload: ModelCheck) -> tuple[HostMessage, ...]:
    """One host message per issue of a model check."""
    return tuple(
        HostMessage(
            program="",
            severity=Severity(issue.severity.value),
            text=issue.message,
            subject=issue.subject.id,
            code=issue.code,
            step_id="",
        )
        for issue in payload.issues
    )


def _schedule_from_footing_schedule(payload: FootingSchedule) -> tuple[ScheduleRow, ...]:
    """One schedule row per footing: its mark, the plan size and depth the design row names, and its source; the payload
    carries no concrete class, so that stays empty."""
    rows: list[ScheduleRow] = []
    for footing in payload.footings:
        design = footing.design
        rows.append(
            ScheduleRow(
                mark=design.id,
                member_kind="footing",
                size=f"{design.Lx_mm:g}x{design.Ly_mm:g}x{design.h_mm:g}",
                longitudinal="",
                transverse="",
                count=0,
                concrete="",
                source=design.source,
                at_bound=design.plan_at_max or design.depth_at_max,
            )
        )
    return tuple(rows)


# The result kinds this gateway translates, by name, each with the public model that validates its payload. A kind
# with no translation here is ignored: absent in the run shows as absent on the screens.
_KIND_MODELS: dict[str, type[BaseModel]] = {
    "basis.design_basis/1": DesignBasis,
    "harness.analysis_summary/1": AnalysisSummary,
    "harness.design_summary/1": DesignSummary,
    "harness.footing_schedule/1": FootingSchedule,
    "harness.host_design_verdicts/1": HostDesignVerdicts,
    "harness.model_diff/1": ModelDiff,
    "issues.model_check/1": ModelCheck,
    "verdicts.set/1": VerdictSet,
}


def _audit_text(event: Event) -> str:
    """An audit entry's text from the event payload's safe fields only: the step path and, where the payload carries
    them, its title, request id, author, reason and decision; step arguments never reach the audit log."""
    parts: list[str] = []
    if event.path:
        parts.append(event.path)
    for field in ("title", "request_id", "by", "reason", "decision"):
        value = getattr(event.payload, field, None)
        if isinstance(value, str) and value:
            parts.append(value)
    return " ".join(parts)  # empty when the payload has none: the kind column already says what happened


SKILLS_FOLDER = "skills"  # under the workspace: uploaded skills, and the list of skills with their settings
SKILLS_STATE = "skills.json"


class _WorkspaceSkills(SkillStore):
    """The engineer's skills for the linked app (decided for v1, owner may change): kept under the workspace.

    A folder on this computer is read in place, as in the demo; an uploaded SKILL.md is saved as
    `<workspace>/skills/<name>/SKILL.md` and read from there. Which skills are on the list, enabled, and linked to
    which workflows and roles is kept in `<workspace>/skills/skills.json`. A repository is not fetched (no network
    from the interface). The harness does not load skills into a run yet, so no load is recorded.
    """

    def __init__(
        self,
        root: Path,
        servers: Callable[[], Sequence[ServerEntry]],
        programs: Callable[[], Sequence[InstalledProgram]],
        workflows: Callable[[], Sequence[WorkflowOption]],
    ) -> None:
        super().__init__(datetime.now(UTC), servers, programs, workflows, lambda *_: None, seed=False)
        self._folder = root / SKILLS_FOLDER
        self._loading = True
        try:
            self._load()
        finally:
            self._loading = False

    def _load(self) -> None:
        try:
            raw = json.loads((self._folder / SKILLS_STATE).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as exc:
            raise GatewayError(f"the list of skills cannot be read: {exc}") from exc
        entries = raw.get("skills") if isinstance(raw, dict) else None
        for entry in entries if isinstance(entries, list) else []:
            if not isinstance(entry, dict) or not isinstance(entry.get("source"), str):
                continue
            try:
                added = self._add_folder(entry["source"])
            except GatewayError:
                continue  # a folder that is gone is dropped from the list; adding it again brings it back
            for skill in added:
                if skill.name != entry.get("name"):
                    continue
                roles = tuple(SkillRole(r) for r in entry.get("roles", []) if r in {x.value for x in SkillRole})
                workflows = tuple(str(w) for w in entry.get("workflows", []))
                self._skills[skill.name] = replace(
                    self._skills[skill.name],
                    enabled=bool(entry.get("enabled")) and not self._view(self._skills[skill.name]).errors,
                    roles=roles or (SkillRole.EXECUTOR,),
                    workflows=workflows,
                    added_at=_when(str(entry.get("added_at", ""))) if entry.get("added_at") else skill.added_at,
                )

    def _save(self) -> None:
        if self._loading:
            return
        entries = [
            {
                "name": skill.name,
                "source": skill.source,
                "enabled": skill.enabled,
                "roles": [r.value for r in skill.roles],
                "workflows": list(skill.workflows),
                "added_at": skill.added_at.isoformat(),
            }
            for skill in sorted(self._skills.values(), key=lambda x: x.name)
        ]
        self._folder.mkdir(parents=True, exist_ok=True)
        target = self._folder / SKILLS_STATE
        temporary = self._folder / f".{SKILLS_STATE}.{os.getpid()}.tmp"
        try:
            temporary.write_text(json.dumps({"skills": entries}, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(temporary, target)
        except OSError as exc:
            temporary.unlink(missing_ok=True)
            raise GatewayError(f"the list of skills cannot be saved: {exc}") from exc

    def _add_repo(self, location: str) -> Sequence[SkillView]:
        raise GatewayError(
            "fetching a repository is not offered yet: clone it on this computer and add its folder instead"
        )

    def _add_file(self, location: str, data: bytes | None) -> SkillView:
        """Save the uploaded SKILL.md under the workspace's skills folder, then read it from there as a folder."""
        if data is None:
            path = Path(location).expanduser()
            if not location or not path.is_absolute() or not path.is_file():
                raise GatewayError(f"no file at {location or '(empty)'}")
            data = path.read_bytes()
        try:
            doc = parse(read_text(data, location or SKILL_FILE))
        except ValueError as exc:
            raise GatewayError(str(exc)) from exc
        if not doc.name or not NAME.match(doc.name):
            raise GatewayError(f"{location or SKILL_FILE}: the front matter needs a valid name (lowercase, digits, -)")
        folder = self._folder / doc.name
        old = self._skills.get(doc.name)
        if old is not None and Path(old.source) != folder:
            raise GatewayError(
                f"a skill named {doc.name} is already installed from {old.source}; remove it first to replace it"
            )
        folder.mkdir(parents=True, exist_ok=True)
        (folder / SKILL_FILE).write_bytes(data)
        added = self._add_folder(str(folder))
        return next(s for s in added if s.name == doc.name)

    def add_skill(self, kind: SkillSourceKind, location: str, data: bytes | None = None) -> Sequence[SkillView]:
        added = super().add_skill(kind, location, data)
        self._save()
        return added

    def set_skill_enabled(self, name: str, enabled: bool) -> None:
        super().set_skill_enabled(name, enabled)
        self._save()

    def set_skill_links(self, name: str, workflows: Sequence[str], roles: Sequence[SkillRole]) -> None:
        super().set_skill_links(name, workflows, roles)
        self._save()

    def remove_skill(self, name: str) -> None:
        super().remove_skill(name)  # the folder itself is left as it is
        self._save()

    def validate_skill(self, name: str) -> SkillView:
        checked = super().validate_skill(name)
        self._save()
        return checked

    def skill_loads(self, run_id: str | None = None, skill: str | None = None) -> Sequence[SkillLoad]:
        return ()  # the harness does not load skills into a run yet, so none is recorded


def _proposal_view(proposal: runs.RunSetupProposal) -> RunProposal:
    """The harness's run setup proposal as the conversation's record; only the unanswered questions are asked."""
    return RunProposal(
        understood=proposal.understood,
        workflow_id=proposal.workflow,
        template_id=proposal.template,
        questions=tuple(
            SetupQuestion(
                key=q.key,
                prompt=q.prompt,
                suggestions=tuple(SetupSuggestion(s.value, s.label, s.source) for s in q.suggestions),
                answer=q.answer,
            )
            for q in proposal.questions
            if not q.answer  # the screen asks only what is still unknown
        ),
        by_model=proposal.by_model,
        model_note=proposal.note,
        settled={q.key: q.answer for q in proposal.questions if q.answer},
    )


def _reply_view(turn: agent.AgentTurn) -> AgentReply:
    """The harness's checked reply as the thread's record, field for field; its note is kept with what it understood."""
    return AgentReply(
        understood=chr(10).join(part for part in (turn.understood, turn.note) if part),
        result=turn.result,
        sources=tuple(turn.sources),
        needs=tuple(turn.needs),
        wrote=tuple(turn.wrote),
        next_step=turn.next_step,
        proposal=_proposal_view(turn.proposal) if turn.proposal is not None else None,
        unread=tuple(turn.unread),
        read=tuple(turn.read),
        compacted=turn.compacted,
        to_open=tuple(turn.to_open),
    )


class LinkedGateway(NotLinkedGateway):
    """`HarnessGateway` over eng-harness. Served so far: `workspace`, `workflows` and `design_basis` (docs/linking.md
    item 3), `run_modes`, `stop_modes` and `request_stop` (item 1), `runs` and `run` (item 2, journal reads),
    `start_run`, `resume`, `approval`, `input_request`, `answer_approval`, `answer_input` and `sign_off` (items 1 to
    2, the run layer over the exchange), `servers`, `server` and `providers` from `harness.toml` (items 21 and 4)
    with their writes through the harness's own writers: `save_server` (an existing stdio section's command, args
    and env), `remove_server`, `test_server`, `set_server_enabled` (the section's `enabled` switch),
    `set_server_toolsets` (written the way the adapter keeps them), `save_provider` (an existing provider's table),
    `remove_provider`, `set_key`, `delete_key`, `test_provider`, `assign_role` when the provider already holds the
    role, and `set_local_only`, plus the decision points' writes (lane 18 D3): `release_point` and
    `return_to_shadow` (the owner's release in `[decisions.shadow_released]`, verified again at each run) and
    `set_point_policy` (a stricter-only override in `[decisions.point_policies]`); `set_server_secret`,
    `delete_server_secret` (the value in the credential store, its name in the section's `secret_env`) and
    `pin_fingerprint` (the live tool list's fingerprint written as the section's pin), `check_servers` (the
    safe check-all: only servers whose test starts no host program are started, lane 18 D5) and
    `declare_tool` for a generic-mcp section (written in `harness.toml`; every other adapter still refuses
    in words), and the shell
    reads: `profile`, `connection` and `reconnect`,
    `decisions` and `settings` from `harness.toml`, `notices` from the open
    requests of readable runs with its read marks and prefs kept in memory here, and `setup_state`; the projects
    (item 20) as folders opened as the workspace, with each project's name and files in its `eng-project.json` and
    the known list in this app's own `projects.json`: `projects`, `project`, `active_project`, `create_project`,
    `open_project`, `link_project_file`, `add_project_file`, `unlink_project_file` and `forget_project`, with
    `open_workspace` making its folder the workspace and `finish_setup` storing nothing; and the
    engineering reads `audit` (item 24, from the journal) and `run_engineering` (item 13, from the journal and the
    result store, translating its records and designing nothing)."""

    STOP_ORIGIN: ClassVar[runs.StopOrigin] = "interface"  # who asks, in stop.json (spec 0006 4.4.8)

    def __init__(
        self,
        environ: Mapping[str, str] | None = None,
        *,
        credentials: CredentialStore | None = None,
        scanner: Scanner | None = None,
        services: runs.RunServices | None = None,
        run_input: Callable[[str, str], Mapping[str, Any]] | None = None,
        report: bool = True,
        provider_transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        """``environ`` names the workspace (``ENG_WORKSPACE``) as for the command line; the process's by default.

        ``services`` are the run's collaborators (the command line's by default); ``run_input`` builds a workflow's
        input object from its name and model file — the workflow options the setup screen does not ask yet — and
        defaults to naming the model file in the workflow's first model-file field; ``report`` asks each run for
        its report page.
        """
        self._environ = dict(os.environ if environ is None else environ)
        self._fallback_reason = ""
        self._project_folder: str | None = None
        # A gateway the app builds (main and the first screen name the app's data folder or its config file in
        # the environ) owns one configuration: `ENG_HARNESS_CONFIG` points at `<app data folder>/harness.toml`,
        # created with the harness defaults on first start, and the project folder's `.eng` working folder is
        # the workspace. A gateway built without either (direct harness tests) keeps the workspace semantics
        # the harness itself gives the environ.
        self._app_configured = bool(self._environ.get("ENG_UI_HOME") or self._environ.get("ENG_HARNESS_CONFIG"))
        if self._app_configured:
            named_config = self._environ.get("ENG_HARNESS_CONFIG", "").strip()
            config_path = Path(named_config) if named_config else project_folders.app_harness_toml(self._environ)
            self._ensure_app_config(config_path)
            self._environ["ENG_HARNESS_CONFIG"] = str(config_path)
            raw_workspace = self._environ.get("ENG_WORKSPACE", "").strip()
            if raw_workspace:
                self._apply_project_folder(self._folder_from_workspace(raw_workspace))
        else:
            raw_workspace = self._environ.get("ENG_WORKSPACE", "").strip()
            self._project_folder = raw_workspace or None
        self._credentials: CredentialStore = credentials or KeyringCredentialStore()
        self._scanner = scanner  # eng_ui.hosts' read-only scan of this computer (main passes it)
        self._programs: tuple[InstalledProgram, ...] | None = None
        self._services: runs.RunServices = services or runs.production_services()
        self._run_input = run_input or _default_run_input(self._services)
        self._report = report
        self._exchange = _Exchange()
        self._attached: dict[tuple[str, str], Path] = {}
        self._skills_store: _WorkspaceSkills | None = None
        self._tested: dict[str, ServerEntry] = {}  # server name -> its last test in this session
        self._provider_tested: dict[str, ProviderView] = {}  # provider name -> its last test in this session
        self._skills_root: Path | None = None  # (request id, field) -> the file saved in the run folder
        self._read_notices: set[str] = set()  # notice ids the engineer marked read in this session
        self._notify_prefs = NotifyPrefs()  # the interface's own prefs, kept in memory until they are stored
        self._offline = False  # the engineer's offline choice (lane 7): kept in memory on this gateway
        self._provider_transport = provider_transport  # fake transport in tests; None reaches the real provider
        # preset/provider name -> (deadline, models): the brief model-list cache of lane 18 P1
        self._model_cache: dict[str, tuple[float, tuple[ModelOption, ...]]] = {}
        # The last test of each server in this session: reading harness.toml tests nothing, so without this the
        # result a test returned would be lost on the next read and the page would still say "not checked".

    @staticmethod
    def _ensure_app_config(config_path: Path) -> None:
        """Create the app's own ``harness.toml`` with the harness defaults when it does not exist yet.

        Written through the harness's own settings writer (which validates the result), checked with
        ``runs.load_config``; when that cannot create the file, the smallest text the harness accepts (every
        section a default) is written instead. An existing file is never touched here.
        """
        if config_path.is_file():
            return
        config_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            settings.save_engineer(settings.read_settings(config_path), None)
            runs.load_config(config_path)
        except (
            settings.SettingsRefusedError,
            settings.SettingsConflictError,
            runs.ConfigError,
            runs.ContractError,
            OSError,
        ):
            config_path.write_text("# Eng-Agent configuration; the harness defaults apply.\n", encoding="utf-8")

    def _folder_from_workspace(self, raw: str) -> str:
        """The project folder an ``ENG_WORKSPACE`` value names: a ``.eng`` folder or an app-data fallback
        workspace (``workspaces/<project id>``) is mapped back to its project folder; anything else is itself."""
        folder = Path(raw.strip())
        if folder.name == project_folders.WORKING_DIRNAME:
            return str(folder.parent)
        workspaces = project_folders.app_data_folder(self._environ) / "workspaces"
        if project_folders.same_folder(str(folder.parent), str(workspaces)):
            for entry in project_folders.load_known_projects(self._environ):
                if entry.project_id == folder.name:
                    return entry.folder
        return str(folder)

    def _apply_project_folder(self, folder: str) -> None:
        """Make `folder` the project: its ``.eng`` working folder becomes the workspace, or, when the harness
        refuses that folder as a workspace, ``<app data folder>/workspaces/<project id>`` does instead and the
        refusal is kept for the screens to show."""
        self._project_folder = folder
        candidate = project_folders.working_folder(folder)
        try:
            runs.open_workspace({**self._environ, "ENG_WORKSPACE": str(candidate)})
        except (runs.RunRefusedError, runs.ConfigError, runs.ContractError) as exc:
            self._fallback_reason = str(exc)
            with suppress(OSError):  # the probe created the empty folder; an accepted fallback needs no trace of it
                candidate.rmdir()
            fallback = (
                project_folders.app_data_folder(self._environ) / "workspaces" / project_folders.project_id_for(folder)
            )
            self._environ["ENG_WORKSPACE"] = str(fallback)
            return
        self._fallback_reason = ""
        self._environ["ENG_WORKSPACE"] = str(candidate)

    def _open_project_folder(self, folder: str) -> None:
        """Open `folder` as the project (see `_apply_project_folder`; a non-app gateway keeps the folder itself)."""
        if self._app_configured:
            self._apply_project_folder(folder)
        else:
            self._project_folder = folder
            self._fallback_reason = ""
            self._environ["ENG_WORKSPACE"] = folder

    def _current_folder(self) -> str:
        """The open project folder (the workspace itself for a gateway built without the app's data folder)."""
        return self._project_folder if self._project_folder is not None else self.workspace()

    def workspace_fallback_reason(self) -> str:
        """Why this project's runs are kept in the app's data folder instead of its ``.eng`` folder ("" when not)."""
        return self._fallback_reason

    def _workflow_titles(self) -> dict[str, tuple[str, str]]:
        """Each shipped workflow's (English, Arabic) titles, as the harness declares them; {} when it cannot."""
        try:
            flows = runs.list_workflows(self._services)
        except Exception:  # listing runs must not fail because the titles cannot be read
            return {}
        return {flow.name: (flow.title_en, flow.title_ar) for flow in flows}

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

    def capabilities(self) -> Capabilities:
        """The harness offers the enable switch (`enabled` in the section) and the safe check-all (lane 18 D5:
        only servers whose test starts no host program are started), but no remote servers, and records each
        model call's tokens (lane 22). The decision wire format is built for the OpenAI-compatible and the
        Anthropic styles, so it counts as built when a decision provider of either style is chosen (none chosen, or
        TypeSafe: not built)."""
        return Capabilities(
            check_all_servers=True,
            enable_servers=True,
            remote_servers=False,
            usage_recorded=True,
            decision_wire_built=self._decision_wire_built(),
        )

    def _decision_wire_built(self) -> bool:
        try:
            chosen = self.decisions().decision_provider
            kinds = {p.name: p.kind for p in self.providers()}
        except GatewayError:
            return False
        styles = (ProviderKind.OPENAI_COMPATIBLE, ProviderKind.ANTHROPIC_COMPATIBLE)  # both wire formats are built
        return bool(chosen) and kinds.get(chosen) in styles

    def connection(self) -> ConnectionView:
        """The gateway runs in this process, so the link is the connection: always connected."""
        return ConnectionView(state=LinkState.CONNECTED, offline=self._offline)

    def reconnect(self) -> ConnectionView:
        """Nothing to reconnect: the in-process gateway is connected, as `connection` says."""
        return self.connection()

    def set_offline(self, offline: bool) -> None:
        """Keep the engineer's offline choice on this gateway; `connection` and `reconnect` report it."""
        self._offline = offline

    def decisions(self) -> DecisionsView:
        """The provider roles, `local_only` and every shipped point's effective policy from `harness.toml`:
        the workflow's policy merged with its `[decisions.point_policies]` override (stricter fields only), and
        its shadow release when one of the point's current version stands there. Phase 1 (ADR-0025)."""
        config = self._harness_config()
        try:
            providers = runs.load_providers(self._services, config)
        except (runs.ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc
        return DecisionsView(
            decision_provider=providers.decision.name if providers.decision else "",
            llm_provider=providers.llm.name if providers.llm else "",
            local_only=config.decisions.local_only,
            phase=1,
            points=tuple(
                _point_view(point, base, workflow, config.decisions) for point, base, workflow in _point_catalog()
            ),
        )

    def team(self) -> TeamView:
        """The team of phase 1: a single model, the provider holding the language-model role, and no executors.

        The harness holds no team setting of its own yet: its decisions name that one provider (see `decisions`),
        so the leader is its name, or empty when no provider holds the role."""
        return TeamView(
            preset=TeamPreset.SINGLE,
            leader=self.decisions().llm_provider,
            executors=(),
            review=True,
        )

    def set_team(self, preset: TeamPreset, executors: Sequence[str], *, review: bool) -> None:
        """Phase 1 runs one model: the single preset with no executors is accepted as a no-op; anything else is
        refused in these words (lane 7)."""
        chosen = tuple(dict.fromkeys(e for e in executors if e))
        if preset is TeamPreset.SINGLE and not chosen:
            return
        raise GatewayError("phase 1 runs one model: executors are not available yet")

    # ---- usage, prices and budget (lane 7): the harness records no tokens; prices and the limit are the
    # interface's own file in the workspace data folder (`about().data_folder` is the workspace root) ---------------

    def usage(self, since: datetime | None = None, run_id: str | None = None) -> Sequence[UsageRecord]:
        """One record per model call the journals hold with its tokens: each `decision_made` suggestion that carries
        the provider's own usage figures (lane 22). A run whose journal cannot be read contributes nothing; a named run
        that cannot be read is a refusal in the harness's own words. Nothing is estimated: a call without figures is
        not counted."""
        try:
            workspace = runs.open_workspace(self._environ)
            run_ids = [run_id] if run_id is not None else [item.run_id for item in runs.list_runs(workspace)]
        except (runs.RunRefusedError, runs.ConfigError, runs.ContractError) as exc:
            if run_id is None:  # no workspace configured yet: nothing was recorded, so there is nothing to show
                return ()
            raise GatewayError(str(exc)) from exc
        records: list[UsageRecord] = []
        for one_id in run_ids:
            try:
                with closing(runs.open_journal(workspace, one_id)) as journal:
                    events = journal.events()
            except (
                runs.RunRefusedError,
                JournalIntegrityError,
                runs.ConfigError,
                runs.ContractError,
                sqlite3.Error,
                OSError,
            ) as exc:
                if run_id is None:
                    continue
                raise GatewayError(str(exc)) from exc
            for event in events:
                if event.type is not EventType.DECISION_MADE:
                    continue
                at = _when(event.at)
                if since is not None and at < since:
                    continue
                suggestions = getattr(event.payload, "suggestions", [])
                records.extend(_usage_record(at, one_id, event.path or "", s) for s in suggestions if _counted(s))
        records += self._conversation_usage(since, run_id)
        return tuple(records)

    def _conversation_usage(self, since: datetime | None, run_id: str | None) -> list[UsageRecord]:
        """The conversation layer's model calls (turns, run replies, proposals) from the project's usage ledger, each
        with the provider's own figures (lane 22); a run's tab shows the replies about that run."""
        try:
            project = self.active_project()
        except GatewayError:
            return []
        if project is None:
            return []
        found: list[UsageRecord] = []
        for entry in agent.usage(Path(project.folder)):
            at = datetime.fromisoformat(entry.at)
            about = entry.ref if entry.kind == "run_reply" else ""
            if (since is not None and at < since) or (run_id is not None and about != run_id):
                continue
            found.append(
                UsageRecord(
                    at=at,
                    run_id=about,
                    step_id=entry.kind,
                    role="leader",
                    provider=entry.provider,
                    model=entry.model,
                    input_tokens=entry.input_tokens,
                    output_tokens=entry.output_tokens,
                    cached_tokens=entry.cache_read_tokens,
                )
            )
        return found

    def _costs_path(self) -> Path:
        return Path(self.workspace()) / ".eng-ui" / "costs.json"

    def _load_costs(self) -> tuple[dict[str, Price], Budget]:
        path = self._costs_path()
        if not path.is_file():
            return {}, Budget()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            prices = {
                str(item["provider"]): Price(
                    str(item["provider"]),
                    str(item["model"]),
                    float(item["input_per_mtok"]),
                    float(item["output_per_mtok"]),
                    str(item["currency"]),
                )
                for item in data["prices"]
            }
            raw_budget = data["budget"]
            budget = Budget(
                None if raw_budget["limit"] is None else float(raw_budget["limit"]),
                BudgetPeriod(str(raw_budget["period"])),
                float(raw_budget["warn_ratio"]),
                str(raw_budget["currency"]),
            )
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise GatewayError(f"the costs file {path} cannot be read: {exc}") from exc
        return prices, budget

    def _save_costs(self, prices: dict[str, Price], budget: Budget) -> None:
        path = self._costs_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "prices": [
                {
                    "provider": p.provider,
                    "model": p.model,
                    "input_per_mtok": p.input_per_mtok,
                    "output_per_mtok": p.output_per_mtok,
                    "currency": p.currency,
                }
                for p in sorted(prices.values(), key=lambda item: item.provider)
            ],
            "budget": {
                "limit": budget.limit,
                "period": budget.period.value,
                "warn_ratio": budget.warn_ratio,
                "currency": budget.currency,
            },
        }
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(temporary, path)

    def _known_provider(self, name: str) -> ProviderView:
        provider = next((p for p in self.providers() if p.name == name), None)
        if provider is None:
            raise GatewayError(f"no provider {name}")
        return provider

    def prices(self) -> Sequence[Price]:
        prices, _budget = self._load_costs()
        return tuple(prices[name] for name in sorted(prices))

    def set_price(self, price: Price) -> None:
        """The demo's validation and refusals (`demo_system.set_price`), stored in the costs file."""
        provider = self._known_provider(price.provider)
        if price.input_per_mtok < 0 or price.output_per_mtok < 0:
            raise GatewayError("prices: 0 or more per million tokens")
        currency = price.currency.strip().upper()
        if not re.fullmatch(r"[A-Z]{3}", currency):
            raise GatewayError("currency: a three-letter code such as USD or SAR")
        prices, budget = self._load_costs()
        if budget.limit is not None and currency != budget.currency:
            raise GatewayError(f"the budget is in {budget.currency}: price in the same currency")
        others = {p.currency for p in prices.values() if p.provider != price.provider}
        if others and currency not in others:
            raise GatewayError(f"the other prices are in {', '.join(sorted(others))}: use one currency")
        prices[price.provider] = replace(price, model=provider.model, currency=currency)
        self._save_costs(prices, budget)

    def clear_price(self, provider: str) -> None:
        self._known_provider(provider)
        prices, budget = self._load_costs()
        prices.pop(provider, None)
        self._save_costs(prices, budget)

    def budget(self) -> Budget:
        _prices, budget = self._load_costs()
        return budget

    def set_budget(self, budget: Budget) -> None:
        """The demo's validation and refusals (`demo_system.set_budget`), stored in the costs file."""
        if budget.limit is not None and budget.limit <= 0:
            raise GatewayError("spend limit: more than 0, or none")
        if not 0 < budget.warn_ratio <= 1:
            raise GatewayError("warn at: a share above 0 and up to 1 (100 %)")
        prices, _current = self._load_costs()
        currencies = {p.currency for p in prices.values()}
        if budget.limit is not None and currencies and budget.currency not in currencies:
            raise GatewayError(f"the prices are in {', '.join(sorted(currencies))}: set the limit in the same currency")
        self._save_costs(prices, budget)

    def period_start(self, period: BudgetPeriod) -> datetime:
        """The start of the window ending now, by this gateway's clock, with the demo's `PERIOD_DAYS`."""
        return datetime.now(UTC) - timedelta(days=PERIOD_DAYS[period])

    # ---- the settings file (lane 7): exactly as the demo does it -----------------------------------------------------

    def export_settings(self) -> dict[str, object]:
        """`settings_file.export(self)`: software settings only, never a secret value or a key."""
        return settings_file.export(self)

    def import_settings(self, data: dict[str, object]) -> Sequence[str]:
        """`settings_file.apply(self, data)`: every change goes through this gateway, so its refusals surface in
        `settings_file`'s words where they stop the import; the changes before them stay applied."""
        return settings_file.apply(self, data)

    def settings(self) -> SettingsView:
        """The workspace, its config file and version, and the default mode as `harness.toml` names it.

        A harness default the interface cannot offer (`autonomous_logged`) is exposed by its raw name in
        `default_mode_raw` and maps to no interface default the screen can select; reading changes nothing."""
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
            default_mode_raw=config.engine.default_mode if config.engine.default_mode == "autonomous_logged" else "",
        )

    def open_workspace(self, path: str) -> None:
        """Open an existing folder as the project folder: a known project, its ``.eng`` folder the workspace."""
        self._open_project_folder(project_folders.open_workspace_folder(self._environ, path))

    def _workspace_project(self) -> ProjectView:
        """The open workspace as a project: ``workspace`` until it is known by its folder's hashed id."""
        view = next((project for project in self.projects() if project.active), None)
        if view is None:  # the open workspace is always among the projects, active
            raise GatewayError("no active project")
        return view

    def projects(self) -> Sequence[ProjectView]:
        """The known projects, most recently opened first, plus the open project folder when it is not known yet."""
        return project_folders.list_project_views(self._environ, self._current_folder(), self._run_ids())

    def _run_ids(self) -> tuple[str, ...]:
        """The workspace's runs by their folders, as `list_runs` finds them, without reading any journal: a project
        counts its runs by id, and verifying every journal on each `active_project` held the page for seconds."""
        try:
            workspace = runs.open_workspace(self._environ)
        except (runs.RunRefusedError, runs.ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc
        runs_dir = workspace.root / "runs"
        if not runs_dir.is_dir():
            return ()
        found = (
            folder.name
            for folder in runs_dir.iterdir()
            if folder.is_dir() and runs.is_valid_run_id(folder.name) and (folder / "journal.sqlite").is_file()
        )
        return tuple(sorted(found, reverse=True))

    def project(self, project_id: str) -> ProjectView | None:
        """The project `project_id` names, from `projects`, or None when there is none."""
        return next((project for project in self.projects() if project.project_id == project_id), None)

    def active_project(self) -> ProjectView | None:
        """The open workspace's project: the active one among `projects`."""
        return next((project for project in self.projects() if project.active), None)

    def create_project(self, name: str, folder: str) -> str:
        """Create the project in `folder` and open it, and return its id (see `project_folders`)."""
        project_id, opened_folder = project_folders.create_project(self._environ, name, folder)
        self._open_project_folder(opened_folder)
        return project_id

    def open_project(self, project_id: str) -> None:
        """Make a known project the open one, recording it as most recently opened."""
        folder = project_folders.open_known_project(self._environ, self._current_folder(), project_id)
        if folder is not None:
            self._open_project_folder(folder)

    def link_project_file(self, project_id: str, path: str) -> None:
        """Link an absolute file path to a project in place; the file stays where it is."""
        project_folders.link_project_file(self._environ, self._current_folder(), project_id, path)

    def add_project_file(self, project_id: str, name: str, data: bytes) -> ProjectFile:
        """Copy `data` into a project's folder under `name` and return the copied file."""
        return project_folders.add_project_file(self._environ, self._current_folder(), project_id, name, data)

    def unlink_project_file(self, project_id: str, path: str) -> None:
        """Remove a file from a project's list; the file stays on disk."""
        project_folders.unlink_project_file(self._environ, self._current_folder(), project_id, path)

    def forget_project(self, project_id: str) -> None:
        """Drop a project from the known list; its folder and files stay, and the open project is refused."""
        project_folders.forget_project(self._environ, self._current_folder(), project_id)

    def notices(self) -> Sequence[Notice]:
        """One notice per open request of every readable run; a run that cannot be read is skipped.

        The subject is what the request asks (its title), never its raw id: a notice is read in a pop-up and on
        the notices page, where an id like ``ask_dd4a…`` says nothing."""
        found: list[Notice] = []

        run: dict[str, str] = {"id": "", "title": "", "title_en": "", "title_ar": ""}

        def add(kind: NoticeKind, notice_id: str, subject: str, at: datetime, link: str) -> None:
            found.append(
                Notice(
                    notice_id=notice_id,
                    kind=kind,
                    at=at,
                    subject=subject,
                    link=link,
                    read=notice_id in self._read_notices,
                    run_id=run["id"],
                    run_title=run["title"],
                    run_title_en=run["title_en"],
                    run_title_ar=run["title_ar"],
                )
            )

        def approval_title(request_id: str, fallback: str) -> str:
            try:
                view = self.approval(request_id)
            except GatewayError:
                return fallback
            return view.title if view is not None and view.title else fallback

        def input_title(request_id: str, fallback: str) -> str:
            try:
                view = self.input_request(request_id)
            except GatewayError:
                return fallback
            return view.title if view is not None and view.title else fallback

        for summary in self.runs():
            try:
                detail = self.run(summary.run_id)
            except GatewayError:
                continue  # not readable: it has no open request to show here
            if detail is None:
                continue
            title, at = detail.summary.title, detail.summary.started_at
            run["id"], run["title"] = detail.summary.run_id, title
            run["title_en"], run["title_ar"] = detail.summary.title_en, detail.summary.title_ar
            for request_id in detail.approvals:
                add(
                    NoticeKind.APPROVAL,
                    f"approval:{request_id}",
                    approval_title(request_id, title),
                    at,
                    f"/approvals/{request_id}",
                )
            for request_id in detail.inputs:
                add(
                    NoticeKind.INPUT,
                    f"input:{request_id}",
                    input_title(request_id, title),
                    at,
                    f"/inputs/{request_id}",
                )
            if detail.awaiting_sign_off:
                add(
                    NoticeKind.SIGN_OFF,
                    f"sign_off:{detail.summary.run_id}",
                    approval_title(detail.sign_off_request, title) if detail.sign_off_request else title,
                    at,
                    f"/runs/{detail.summary.run_id}/sign-off",
                )
        found.sort(key=lambda n: n.at, reverse=True)  # newest first; the sort keeps each run's own order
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

    def finish_setup(self) -> None:
        """Nothing to store: the linked app already treats setup as done (`setup_state`), so this writes nothing."""
        return None

    def runs(self) -> Sequence[RunSummary]:
        """Every run of the workspace, newest first; a run whose journal cannot be read is a row with its error."""
        try:
            workspace = runs.open_workspace(self._environ)
            listed = runs.list_runs(workspace)
        except (runs.RunRefusedError, runs.ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc
        titles = self._workflow_titles()
        rows = []
        for item in listed:
            if item.view is not None:
                rows.append(_summary(item.view, titles))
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
                events = journal.events()
                resolved_at = {
                    getattr(e.payload, "request_id", ""): e.at for e in events if e.type is EventType.APPROVAL_RESOLVED
                }
                # Which server served each tool step, and which hosts the run used at all, from the journal's
                # own records: a tool step_started names its host_key, and model_bound names the host a model
                # was bound to. The journal reader's StepView carries no host_key, so it is read here, the way
                # run() already reads the steps themselves (journal.events()).
                step_host_keys: dict[tuple[str, int], str] = {}
                step_starts: dict[tuple[str, int], str] = {}
                seen_host_keys: set[str] = set()
                for e in events:
                    payload = e.payload
                    if e.type is EventType.STEP_STARTED and e.path is not None and e.attempt is not None:
                        step_starts[(e.path, e.attempt)] = e.at  # the journaled start, copied as written
                    if e.type is EventType.STEP_STARTED and getattr(payload, "kind", "") == "tool":
                        host_key = str(getattr(payload, "host_key", "") or "")
                        if host_key and e.path is not None and e.attempt is not None:
                            step_host_keys[(e.path, e.attempt)] = host_key
                            seen_host_keys.add(host_key)
                    elif e.type is EventType.MODEL_BOUND:
                        host_key = str(getattr(payload, "host_key", "") or "")
                        if host_key:
                            seen_host_keys.add(host_key)
        except runs.RunRefusedError as exc:
            if exc.kind is runs.RefusalKind.NOT_FOUND:
                return None
            raise GatewayError(str(exc)) from exc
        except (JournalIntegrityError, runs.ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc
        except (sqlite3.Error, OSError) as exc:  # a journal being written: as list_runs reports it
            raise GatewayError(f"journal cannot be read: {exc}") from exc
        open_requests = [r for r in requests if r.resolution is None]
        presented = self._exchange.sign_off_request(run_id)  # the sign-off as this session shows it
        # Who signed off and when, from the journal: the sign-off request approved, by its engineer.
        signed_by, signed_id = "", ""
        for r in requests:
            resolution = r.resolution
            if r.kind == "sign_off" and getattr(resolution, "decision", None) == "approve":
                by = str(getattr(resolution, "by", ""))
                signed_by, signed_id = (by.split(":", 1)[1] if by.startswith("engineer:") else by), r.request_id
        # A write interrupted by a stop is asked on the run's reconcile card (applied or not), not as a plain question.
        reconcile = tuple(
            ReconcileQuestion(step_id=r.request_id, title=r.title, status="unknown")
            for r in open_requests
            if r.kind == _IN_FLIGHT
        )
        inputs = tuple(r.request_id for r in open_requests if r.kind.startswith(_INPUT_KINDS) and r.kind != _IN_FLIGHT)
        # The sign-off is an open request too, but not also an approval: it has its own page and waiting card.
        approvals = tuple(
            r.request_id for r in open_requests if r.kind != "sign_off" and not r.kind.startswith(_INPUT_KINDS)
        )
        summary = _summary(view, self._workflow_titles())
        if open_requests and summary.state is RunState.RUNNING:  # the journal view above can predate the request
            # events read here: a running run with an open request waits on the engineer; paused or ended stay as read
            summary = replace(summary, state=RunState.WAITING)
        # The engine's own failure text goes in the run's error, shown as a failure note; never in the run's title
        error = self._exchange.error_for(run_id) or ""
        # The run's [servers.<name>] sections, read from the workspace's harness.toml as servers() reads them;
        # a config the harness refuses leaves the run viewable, with no section to name (servers() still refuses).
        sections: tuple[RunServer, ...] = ()
        try:
            config_path = self._config_path()
            if config_path is not None:
                config = load_servers_config(config_path)
                sections = tuple(
                    RunServer(name=name, adapter=section.adapter, host_key=section.host_key)
                    for name, section in config.servers.items()
                )
        except GatewayError, ConfigError:
            sections = ()
        return RunDetail(
            error=error,
            summary=summary,
            steps=tuple(
                _step(
                    s,
                    server=_server_name_for_host_key(step_host_keys[(s.path, s.attempt)], sections)
                    if (s.path, s.attempt) in step_host_keys
                    else "",
                    workflow=view.workflow,
                    started_at=_when(step_starts[(s.path, s.attempt)])
                    if (s.path, s.attempt) in step_starts
                    else (_when(s.started_at) if s.started_at else None),
                )
                for s in steps
                if not s.inserted
            ),
            mode=_MODES.get(view.mode, PermissionMode.PRODUCTION),
            harness_mode=view.mode,
            approvals=approvals,
            inputs=inputs,
            reconcile=reconcile,
            awaiting_sign_off=any(r.kind == "sign_off" for r in open_requests),
            sign_off_request=presented[0] if presented is not None else "",
            sign_off_sha256=presented[1].shown_sha256 if presented is not None else "",
            sign_off_exceptions=self._sign_off_exceptions(presented[1]) if presented is not None else (),
            signed_by=signed_by,
            signed_at=_when(resolved_at[signed_id]) if signed_id in resolved_at else None,
            servers=_run_servers(sections, seen_host_keys),
        )

    def audit(self, run_id: str | None = None) -> Sequence[AuditEntry]:
        """One entry per journal event, in journal order: the event's time, type and safe payload fields as its text.

        With no run id, every readable run of the workspace contributes its events (a run whose journal cannot be
        read is skipped); a named run that cannot be read is a refusal, in the harness's own words.
        """
        try:
            workspace = runs.open_workspace(self._environ)
            run_ids = [run_id] if run_id is not None else [item.run_id for item in runs.list_runs(workspace)]
        except (runs.RunRefusedError, runs.ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc
        entries: list[AuditEntry] = []
        for one_id in run_ids:
            try:
                with closing(runs.open_journal(workspace, one_id)) as journal:
                    events = journal.events()
            except (
                runs.RunRefusedError,
                JournalIntegrityError,
                runs.ConfigError,
                runs.ContractError,
                sqlite3.Error,
                OSError,
            ) as exc:
                if run_id is None:  # not readable: it has no events to show here
                    continue
                raise GatewayError(str(exc)) from exc
            entries.extend(
                AuditEntry(
                    at=_when(event.at),
                    run_id=one_id,
                    source="journal",
                    kind=event.type.value,
                    text=_audit_text(event),
                )
                for event in events
            )
        return entries

    def report_html(self, run_id: str, lang: str = "") -> str:
        """The run's report as the harness wrote it (`runs.report_path`, written when the run finishes); in Arabic
        wording, right to left, when the screen is Arabic (`eng_harness.report.localized`, lane 22)."""
        try:
            path = runs.report_path(runs.open_workspace(self._environ), run_id)
        except (runs.RunRefusedError, runs.ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc
        if not path.is_file():
            raise GatewayError(
                "the harness wrote no report for this run: a report is written when a run finishes and asks for one, "
                "and a workflow without a design basis has none yet (spec 0006 Q23)"
            )
        try:
            return localized_report(path.read_text(encoding="utf-8"), lang)
        except OSError as exc:
            raise GatewayError(f"the report cannot be read: {exc}") from exc

    def run_engineering(self, run_id: str) -> RunEngineering:
        """The engineering of a run, translated from its journal and its stored results; nothing is designed here.

        Gates come from the journal's approval requests and the timeline from its steps; revisions from its
        `model_saved` events. Each step result the journal names, and that record's parents, are read from the result
        store, validated with the public model of their kind and translated; a kind with no translation is absent.
        """
        try:
            workspace = runs.open_workspace(self._environ)
        except (runs.RunRefusedError, runs.ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc
        try:
            with closing(runs.open_journal(workspace, run_id)) as journal:
                events = journal.events()
                steps = journal.steps()
                saved_models = journal.models()
        except (
            runs.RunRefusedError,
            JournalIntegrityError,
            runs.ConfigError,
            runs.ContractError,
            sqlite3.Error,
            OSError,
        ) as exc:
            raise GatewayError(str(exc)) from exc
        gates: list[GateEvent] = []
        for event in events:
            if event.type is not EventType.APPROVAL_REQUESTED:
                continue
            title = getattr(event.payload, "title", None)
            request_id = getattr(event.payload, "request_id", None)
            gates.append(
                GateEvent(
                    at=_when(event.at),
                    kind=GateKind.APPROVAL,
                    title=title if isinstance(title, str) else "",
                    reason=(
                        f"approval requested ({request_id})" if isinstance(request_id, str) else "approval requested"
                    ),
                    outcome="awaiting approval",
                    step_id=event.path or "",
                    stopped=True,
                )
            )
        at_by_seq = {event.seq: event.at for event in events}
        revisions = tuple(
            ModelRevision(
                revision=view.saved.revision,
                role=RevisionRole(view.saved.role),
                at=_when(at_by_seq[view.seq]),
                program="",
                fingerprint=view.saved.fingerprint,
                file_sha256=view.saved.file_sha256,
            )
            for view in saved_models
            if view.seq in at_by_seq
        )
        timeline = tuple(
            TimelineEntry(
                at=_when(step.started_at),
                actor=Actor.ENGINE,
                title=(named.en if (named := runs.step_title("", step.kind, step.name)) else step.name),
                title_ar=named.ar if named else "",
                ms=step.duration_ms or 0,
                step_id=f"{step.path}#{step.attempt}" if step.attempt > 1 else step.path,
                waiting=False,
            )
            for step in steps
            if not step.inserted
        )
        store = runs.open_store(self._services, workspace)
        changes: list[MemberChange] = []
        members: list[MemberResult] = []
        drifts: list[DriftRow] = []
        verdicts: list[Verdict] = []
        traces: list[CalcTrace] = []
        messages: list[HostMessage] = []
        assumptions: list[Assumption] = []
        schedule: list[ScheduleRow] = []
        counts: list[CheckCounts] = []
        seen: set[str] = set()

        def visit(root_id: str) -> None:
            """Translate the record `root_id` and, depth-first, each of its parents the store still holds."""
            stack = [root_id]
            while stack:
                result_id = stack.pop()
                if not result_id or result_id in seen:
                    continue
                seen.add(result_id)
                try:
                    record = store.get(result_id)
                except runs.ContractError:  # a record the store no longer holds shows as absent, not as an error
                    continue
                stack.extend(reversed(record.parents))
                model = _KIND_MODELS.get(record.kind)
                if model is None:
                    continue
                try:
                    payload = model.model_validate(store.payload(result_id))
                except ValidationError, runs.ContractError:  # likewise: an unreadable payload shows as absent
                    continue
                if isinstance(payload, ModelDiff):
                    changes.extend(_changes_from_model_diff(payload))
                elif isinstance(payload, AnalysisSummary):
                    drifts.extend(_drifts_from_analysis_summary(payload))
                elif isinstance(payload, (VerdictSet, HostDesignVerdicts)):
                    verdicts.extend(_verdicts(payload))
                    traces.extend(_traces(payload))
                    counts.append(_check_counts(payload, record.kind))
                elif isinstance(payload, DesignBasis):
                    assumptions.extend(_assumptions_from_design_basis(payload))
                elif isinstance(payload, DesignSummary):
                    members.extend(_members_from_design_summary(payload))
                elif isinstance(payload, ModelCheck):
                    messages.extend(_messages_from_model_check(payload))
                elif isinstance(payload, FootingSchedule):
                    schedule.extend(_schedule_from_footing_schedule(payload))

        for step in steps:
            if step.result_ref:
                visit(step.result_ref.split("#", 1)[0])
        return RunEngineering(
            run_id=run_id,
            changes=tuple(changes),
            members=tuple(members),
            drifts=tuple(drifts),
            verdicts=tuple(verdicts),
            traces=tuple(traces),
            messages=tuple(messages),
            revisions=revisions,
            assumptions=tuple(assumptions),
            gates=tuple(gates),
            timeline=timeline,
            schedule=tuple(schedule),
            check_counts=tuple(counts),
            model_id=saved_models[-1].saved.model_id if saved_models else "",
        )

    def servers(self) -> Sequence[ServerEntry]:
        """The `[servers.*]` sections of `harness.toml`, read only; no file means no server is configured.

        A server tested in this session keeps that test's state, checked time and error: reading the file alone
        tests nothing, so without the kept result every read would fall back to "not checked" again."""
        path = self._config_path()
        if path is None:
            return []
        try:
            config = load_servers_config(path)
        except ConfigError as exc:
            raise GatewayError(str(exc)) from exc
        shown = []
        for name, section in config.servers.items():
            entry = _server(name, section, self._credentials)
            last = self._tested.get(name)
            if last is not None and replace(last, state=entry.state, checked_at=None, error="") == entry:
                entry = last  # the last test this session, while the section is unchanged
            shown.append(entry)
        return shown

    def providers(self) -> Sequence[ProviderView]:
        """The `[providers.decision]` and `[providers.llm]` tables, read only; a key's value never reaches here."""
        path = self._config_path()
        if path is None:
            return []
        try:
            config = runs.load_providers(self._services, runs.load_config(path))
        except (runs.ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc
        shown = []
        for section in (config.decision, config.llm):
            if section is None:
                continue
            entry = _provider(section, self._credentials)
            last = self._provider_tested.get(section.name)
            if last is not None and replace(last, state=entry.state, checked_at=None, error="") == entry:
                entry = last  # the last test this session, while the section and its key are unchanged
            shown.append(entry)
        return shown

    def provider_presets(self) -> Sequence[ProviderPreset]:
        """The ready-made providers (lane 18 P1), Anthropic first; the catalog in the harness holds them."""
        return tuple(
            ProviderPreset(
                name=preset.name,
                display_name=preset.display_name,
                style=preset.style,
                base_url=preset.base_url,
                request_timeout_ms=preset.request_timeout_ms,
                levels_reported=preset.levels_reported,
            )
            for preset in providers.PROVIDER_PRESETS
        )

    def _listed_models(self, name: str, *, refresh: bool = False) -> tuple[ModelOption, ...]:
        """The models `name`'s stored key may use, from the provider's listing endpoint; cached for a few
        minutes per provider, and a refresh bypasses the cache. Raises ProviderError (a code, never a text)."""
        if not refresh:
            cached = self._model_cache.get(name)
            if cached is not None and cached[0] > time.monotonic():
                return cached[1]
        preset = providers.provider_preset(name)
        if preset is not None:
            source: Any = preset
            key_ref: str | None = preset.name
            base_url = preset.base_url
            timeout_ms = preset.request_timeout_ms
        else:
            _, section = self._provider_section(name)
            source = section
            key_ref = section.key_ref
            base_url = section.base_url
            timeout_ms = section.request_timeout_ms
        if key_ref is None:
            raise ProviderError(ProviderErrorCode.NO_KEY)
        secret = self._credentials.get(key_ref)
        if secret is None:
            raise ProviderError(ProviderErrorCode.NO_KEY)
        if self._offline and url_no_local(base_url):
            raise ProviderError(ProviderErrorCode.NETWORK)

        async def fetch() -> tuple[providers.ModelOption, ...]:
            async with httpx2.AsyncClient(
                base_url=base_url,
                transport=self._provider_transport,
                timeout=httpx2.Timeout(timeout_ms / 1000),
                follow_redirects=False,
                trust_env=False,
            ) as client:
                return await providers.list_models(source, secret, client=client)

        listed = _without_running_loop(lambda: asyncio.run(fetch()))
        models = tuple(
            ModelOption(
                id=option.id,
                display_name=option.display_name,
                created=option.created,
                levels=option.levels,
                levels_reported=option.levels_reported,
                max_output_tokens=option.max_output_tokens,
                recommended=option.recommended,
            )
            for option in listed
        )
        self._model_cache[name] = (time.monotonic() + _MODEL_CACHE_TTL_S, models)
        return models

    def list_provider_models(self, name: str, refresh: bool = False) -> Sequence[ModelOption]:
        """The listed models for a preset (or a saved provider), in words of refusal when the listing fails:
        a code from the harness, never the provider's own text beyond its status."""
        try:
            return self._listed_models(name, refresh=refresh)
        except ProviderError as error:
            if error.code is ProviderErrorCode.NO_KEY:
                raise ProviderRefusedError(
                    "no_key", f"no key stored for {name}: paste the provider key first"
                ) from None
            raise ProviderRefusedError(
                error.code.value,
                f"the provider did not list its models ({error.code.value}): check the key, then try Refresh",
            ) from None
        except GatewayError:
            raise
        except (TimeoutError, httpx2.HTTPError, OSError) as exc:
            code = ProviderErrorCode.TIMEOUT if isinstance(exc, TimeoutError) else ProviderErrorCode.NETWORK
            raise ProviderRefusedError(
                code.value,
                f"the provider did not list its models ({code.value}): check the key, then try Refresh",
            ) from None

    def server(self, name: str) -> ServerEntry | None:
        return next((s for s in self.servers() if s.name == name), None)

    def _writable_config_path(self) -> Path:
        """The config file a write goes to: the resolved `harness.toml`, or the app's own file when there is
        none yet (a gateway built without the app's data folder keeps the workspace's, as the harness does)."""
        path = self._config_path()
        if path is not None:
            return path
        if self._app_configured:
            return project_folders.app_harness_toml(self._environ)
        return Path(self.workspace()) / "harness.toml"

    def _read_settings(self) -> SettingsFile:
        """`harness.toml` read again just before a write, so a change made since any earlier read is a conflict."""
        try:
            return settings.read_settings(self._writable_config_path())
        except settings.SettingsRefusedError as exc:
            raise GatewayError(str(exc)) from exc

    def _providers_config(self) -> ProvidersConfig:
        """The `[providers.*]` tables as the harness validates them."""
        try:
            return runs.load_providers(self._services, self._harness_config())
        except (runs.ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc

    def _provider_section(
        self, name: str
    ) -> tuple[Literal["decision", "llm"], DecisionProviderConfig | LLMProviderConfig]:
        """The role holding the provider called `name`, and its section; a refusal when no section has that name."""
        config = self._providers_config()
        options: tuple[tuple[Literal["decision", "llm"], DecisionProviderConfig | LLMProviderConfig | None], ...] = (
            ("decision", config.decision),
            ("llm", config.llm),
        )
        for role, section in options:
            if section is not None and section.name == name:
                return role, section
        raise GatewayError(f"no provider {name}")

    def _save_new_server(self, draft: ServerDraft) -> None:
        """Add a new stdio server section: name, command, args and plain env are the engineer's; the adapter
        (from the draft or its program), the defaults of `_NEW_SERVER_DEFAULTS` and the build pin computed from
        the checkout the command runs fill the rest. Toolsets are the defaults', never the draft's."""
        name = draft.name.strip()
        if not name:
            raise GatewayError("give the new server a name")
        command = draft.command.strip()
        if not command:
            raise GatewayError("give the new server its command (the full path of the server program)")
        adapter = draft.adapter.strip() or PROGRAM_ADAPTERS.get(draft.program.strip(), "")
        defaults = _NEW_SERVER_DEFAULTS.get(adapter)
        if defaults is None:
            known = ", ".join(SERVER_ADAPTERS)
            raise GatewayError(
                f"choose an adapter for the new server ({known}), or pick the program it serves so one is filled in"
            )
        current = self._read_settings()
        servers = current.data.get("servers")
        if isinstance(servers, Mapping) and name in servers:
            raise GatewayError(f"a server section {name!r} already exists: open it to change it")
        checkout = _named_checkout(command, draft.args)
        table: dict[str, object] = {
            "adapter": adapter,
            "command": command,
            "args": list(draft.args),
            "env": {key: value for key, value in draft.env.items() if key not in draft.keep_env},
            "client_grace_s": 5,  # every fixture section of test_config.py above
            "build": _build_pin(adapter, checkout, current),
            "host_key": defaults.host_key,
            "roles": {
                "main": {
                    "classes": ["session", "call", "long"],
                    "call_timeout_s": defaults.call_timeout_s,
                }
            },
        }
        if defaults.profile:
            table["profile"] = defaults.profile
        if defaults.product:
            table["product"] = defaults.product
        if defaults.audit_log is not None:
            table["audit_log"] = defaults.audit_log
        if defaults.route:
            table["route"] = defaults.route
        if defaults.toolsets:
            table["toolsets"] = list(defaults.toolsets)
        if adapter == "revit-mcp":
            table["checkout"] = str(checkout)  # not None: `_build_pin` refused above without a checkout
        try:
            settings.save_server(current, name, table)
        except (settings.SettingsRefusedError, settings.SettingsConflictError, ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc

    def save_server(self, draft: ServerDraft, *, new: bool) -> None:
        """Change an existing stdio server section's command, args and env, or add a new one (`_save_new_server`)."""
        self._tested.pop(draft.name.strip(), None)  # a changed section must be tested again to claim a state
        if draft.transport.remote or draft.headers:
            raise GatewayError("the harness runs stdio servers only (ADR-0038)")
        if new:
            self._save_new_server(draft)
            return
        current = self._read_settings()
        servers = current.data.get("servers")
        section = servers.get(draft.name) if isinstance(servers, Mapping) else None
        if not isinstance(section, Mapping):
            raise GatewayError(f"there is no server section {draft.name!r}")
        listed = section.get("toolsets", [])
        field_toolsets = (
            tuple(item for item in listed if isinstance(item, str))
            if isinstance(listed, list | tuple)
            else (str(listed),)
        )
        stored_for_toolsets = section.get("args", [])
        stored_flag = (
            _flag_toolsets([a for a in stored_for_toolsets if isinstance(a, str)])
            if isinstance(stored_for_toolsets, list | tuple)
            else None
        )
        existing = stored_flag if stored_flag is not None else field_toolsets
        chosen_toolsets = _chosen_toolsets(draft.toolsets)
        toolsets_changed = chosen_toolsets != _chosen_toolsets(existing)
        table = dict(section)
        stored_env = section.get("env", {})
        stored_env = stored_env if isinstance(stored_env, Mapping) else {}
        # A variable the engineer did not retype keeps its stored value byte for byte; it was never shown.
        env = {name: stored_env[name] for name in draft.keep_env if name in stored_env}
        env |= {name: value for name, value in draft.env.items() if name not in draft.keep_env}
        stored_args = section.get("args", [])
        stored_args = list(stored_args) if isinstance(stored_args, list | tuple) else []
        if draft.keep_args:
            args = stored_args  # never revealed: kept as stored
        else:
            # An argument left exactly as revealed, at its place, keeps its stored value byte for byte; a masked one
            # that moved or was changed cannot be told back and is refused.
            args = [
                stored_args[i]
                if i < len(draft.args_shown) and i < len(stored_args) and arg == draft.args_shown[i]
                else arg
                for i, arg in enumerate(draft.args)
            ]
            if any(HIDDEN in arg for arg in args):
                raise GatewayError("retype the masked arguments, or leave them where they were shown")
        if HIDDEN in draft.command:
            table["command"] = section.get("command", draft.command)
        else:
            table["command"] = draft.command
        table["args"] = args
        table["env"] = env
        if toolsets_changed:
            # The toolsets field is a harness setting, written the way the adapter keeps them; the writer's
            # validation still refuses what the configuration refuses (for example `plans` on etabs-mcp).
            _apply_toolsets(table, str(section.get("adapter", "")), chosen_toolsets, draft.name)
        try:
            settings.save_server(current, draft.name, table)
        except (settings.SettingsRefusedError, settings.SettingsConflictError, ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc

    def programs(self) -> Sequence[InstalledProgram]:
        """The programs found on this computer by the last scan (a scan when there was none); never demo programs."""
        if self._programs is None:
            return self.scan_programs()
        states = {s.name: s.state for s in self.servers()} if self._config_path() is not None else {}
        return tuple(replace(p, server_state=states.get(p.server, ConnState.UNCHECKED)) for p in self._programs)

    def scan_programs(self) -> Sequence[InstalledProgram]:
        """Read this computer's installed programs again (eng_ui.hosts reads the registry only, it starts nothing)."""
        found = tuple(self._scanner()) if self._scanner is not None else ()
        self._programs = tuple(InstalledProgram(f.program, f.version, f.path, "this computer", f.server) for f in found)
        return self.programs()

    def check_servers(self) -> Sequence[ServerStatus]:
        """Test every server whose test starts no host program, one after another; never start the others.

        The decision is `_test_blocked_reason`'s, the same one `test_server`'s card note reads: a server
        that attaches to a running program or whose start launches its host program is not started and
        carries that reason, and a switched-off server is not started either. Each tested server goes
        through `test_server` itself, so its result is kept for the session as a single test's is.
        """
        path = self._config_path()
        if path is None:
            return ()
        try:
            config = load_servers_config(path)
        except ConfigError as exc:
            raise GatewayError(str(exc)) from exc
        statuses: list[ServerStatus] = []
        for name, section in config.servers.items():
            entry = _server(name, section, self._credentials)
            pinned = bool(entry.pinned_fingerprint)
            if not section.enabled:
                statuses.append(
                    ServerStatus(name, entry.version, pinned, None, "not tested: this server is switched off")
                )
                continue
            blocked = _test_blocked_reason(section)
            if blocked:
                statuses.append(ServerStatus(name, entry.version, pinned, None, f"not tested: {blocked}"))
                continue
            try:
                tested = self.test_server(name)
            except GatewayError as exc:
                statuses.append(ServerStatus(name, entry.version, pinned, False, str(exc)))
                continue
            statuses.append(
                ServerStatus(name, tested.version, pinned, tested.state is ConnState.CONNECTED, tested.error)
            )
        return tuple(statuses)

    def doctor(self) -> Sequence[DoctorRow]:
        """The harness's doctor over harness.toml, without starting any server (`no_servers`); read only."""
        path = self._config_path()
        out = io.StringIO()
        try:
            doctor.run(path, json_output=True, show_paths=False, out=out, env=self._environ, no_servers=True)
            checks = json.loads(out.getvalue())["checks"]
        except (ConfigError, runs.ContractError, ValueError, KeyError) as exc:
            raise GatewayError(str(exc)) from exc
        states = {"ok": "ok", "warn": "warn", "fail": "error"}
        return [
            DoctorRow(
                area="harness", name=str(c["name"]), state=states.get(str(c["status"]), "idle"), detail=str(c["detail"])
            )
            for c in checks
        ]

    def about(self) -> AboutView:
        """This copy and the harness it runs with: versions, the configuration, and where runs and their logs live."""
        root = Path(self.workspace()).resolve()
        path = self._config_path()
        parts = ("eng-harness", "eng-contract", "eng-ui")
        return AboutView(
            app_version=app_version(),
            engine_version=_harness_version(),
            config_path=str(path.resolve()) if path is not None else "",
            data_folder=str(root),
            log_folder=str(root / "runs"),  # each run's journal and logs are in its folder under runs/
            components=tuple(Component(name, _version_of(name)) for name in parts),
        )

    def reveal_server_args(self, name: str) -> tuple[str, ...]:
        """The section's arguments for the open editor, on the engineer's request; credentials named are still masked.

        Nothing of the result is kept, cached or logged here: the editor holds it while it is open.
        """
        path = self._config_path()
        if path is None:
            raise GatewayError(f"there is no server section {name!r}")
        try:
            section = load_servers_config(path).servers.get(name)
        except ConfigError as exc:
            raise GatewayError(str(exc)) from exc
        if section is None:
            raise GatewayError(f"there is no server section {name!r}")
        return _hidden_args(section.args)[0]

    def remove_server(self, name: str) -> None:
        """Remove the `[servers.<name>]` section through the harness's own writer."""
        current = self._read_settings()
        self._tested.pop(name, None)
        try:
            settings.remove_server(current, name)
        except (settings.SettingsRefusedError, settings.SettingsConflictError, ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc

    def set_server_enabled(self, name: str, enabled: bool) -> None:
        """Switch the section on or off through the harness's own writer (`enabled` key; on removes it)."""
        current = self._read_settings()
        try:
            settings.save_server_enabled(current, name, enabled)
        except (settings.SettingsRefusedError, settings.SettingsConflictError, ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc

    def _section_named(self, name: str) -> tuple[Any, ServerConfig]:
        """The loaded config and one section; a refusal in words when there is no such section."""
        path = self._config_path()
        if path is None:
            raise GatewayError(f"there is no server section {name!r}")
        try:
            config = load_servers_config(path)
        except ConfigError as exc:
            raise GatewayError(str(exc)) from exc
        section = config.servers.get(name)
        if section is None:
            raise GatewayError(f"there is no server section {name!r}")
        return config, section

    def set_server_secret(self, name: str, variable: str, value: str) -> None:
        """Store a server secret's value in the credential store and its name in `[servers.<name>] secret_env`.

        The value goes only to the store, under `server/<name>/<variable>`; the file records the name alone, and
        the value never reaches a screen, log or message again. A variable already in the section's plain `env`
        is refused: a variable is either plain or secret, never both.
        """
        _, section = self._section_named(name)
        variable = variable.strip()
        if not _ENV_NAME.fullmatch(variable):
            raise GatewayError(f"{variable}: not a valid variable name")
        if not value.strip():
            raise GatewayError("enter the value")
        if "\r" in value or "\n" in value:
            raise GatewayError("the value must be on one line")
        if variable.upper() in {key.upper() for key in section.env}:
            raise GatewayError(
                f"{variable} is already a plain variable of {name!r} (in env): "
                "a variable is either plain or secret, never both"
            )
        key_ref = server_secret_key_ref(name, variable)
        try:
            self._credentials.set(key_ref, SecretStr(value))
        except (ProviderError, ValueError) as exc:
            raise GatewayError(str(exc)) from exc
        try:
            settings.save_server_secret_name(self._read_settings(), name, variable)
        except (settings.SettingsRefusedError, settings.SettingsConflictError, ConfigError, runs.ContractError) as exc:
            with suppress(ProviderError, ValueError):  # best effort: never leave the stored value nameless on purpose
                self._credentials.delete(key_ref)
            raise GatewayError(str(exc)) from exc
        self._tested.pop(name, None)

    def delete_server_secret(self, name: str, variable: str) -> None:
        """Delete a server secret from the credential store and its name from `[servers.<name>] secret_env`."""
        key_ref = server_secret_key_ref(name, variable)
        try:
            self._credentials.delete(key_ref)
        except (ProviderError, ValueError) as exc:
            raise GatewayError(str(exc)) from exc
        path = self._config_path()
        if path is not None:
            try:
                section = load_servers_config(path).servers.get(name)
            except ConfigError as exc:
                raise GatewayError(str(exc)) from exc
            if section is not None and variable in section.secret_env:
                try:
                    settings.remove_server_secret_name(self._read_settings(), name, variable)
                except (
                    settings.SettingsRefusedError,
                    settings.SettingsConflictError,
                    ConfigError,
                    runs.ContractError,
                ) as exc:
                    raise GatewayError(str(exc)) from exc
        self._tested.pop(name, None)

    def declare_tool(self, name: str, tool: str, effect: ToolEffect, confirm: Confirm) -> None:
        """Declare one tool of a generic-mcp server in `harness.toml` through the harness's writer (lane 18 D5).

        Only generic-mcp sections take a declaration here; every other adapter keeps today's refusal in
        words (its allowlist is packaged and reviewed). The writer refuses a declaration looser than the
        packaged profile's and never edits the profile file.
        """
        _, section = self._section_named(name)
        if section.adapter != "generic-mcp":
            raise GatewayError(_PROFILE_REFUSAL)
        try:
            settings.save_server_declared_tool(self._read_settings(), name, tool.strip(), effect.value, confirm.value)
        except (settings.SettingsRefusedError, settings.SettingsConflictError, ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc
        self._tested.pop(name, None)

    def set_server_toolsets(self, name: str, toolsets: Sequence[str]) -> None:
        """Write the section's toolsets through the harness's own writer, the way its adapter keeps them;
        `core` always stays on, and a server with no toolsets setting is refused in words."""
        current = self._read_settings()
        try:
            settings.save_server_toolsets(current, name, tuple(toolsets))
        except (settings.SettingsRefusedError, settings.SettingsConflictError, ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc

    def _probe_once(self, name: str) -> tuple[Any, ServerConfig, server_probe.ServerProbe]:
        """Start server `name` once and list its tools, as `test_server` does; refused in words when it may not run.

        A switched-off server is refused here exactly as `test_server` refused it, before any process starts.
        """
        config, section = self._section_named(name)
        if not section.enabled:
            raise GatewayError(f"server {name!r} is switched off (enabled = false); switch it on to test it")
        if (refusal := server_probe.attach_refusal(section)) is not None:
            raise GatewayError(refusal)
        try:
            workspace = runs.open_workspace(self._environ)
        except (runs.RunRefusedError, runs.ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc
        try:
            probe = _without_running_loop(
                lambda: server_probe.probe_server(workspace, config, name, timeout_s=60, credentials=self._credentials)
            )
        except server_probe.ServerProbeRefusedError as exc:
            raise GatewayError(str(exc)) from exc
        except (ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc
        return config, section, probe

    def pin_fingerprint(self, name: str) -> None:
        """Pin the fingerprint of the tools the server serves now: start it once, then write that fingerprint.

        The start is `test_server`'s own (a switched-off server is refused in the same words, before anything
        starts); the fingerprint written is the probe's over the listed tools, recorded by the harness's writer
        as the section's `tool_fingerprint_pin`, which then replaces the packaged fingerprint in the build
        check and in doctor.
        """
        _, _, probe = self._probe_once(name)
        fingerprint = next((role.fingerprint for role in probe.roles if role.fingerprint), "")
        if not fingerprint:
            detail = next((role.detail for role in probe.roles if role.detail), "")
            raise GatewayError(detail or f"{name!r} gave no tool list to pin: test the server first")
        try:
            settings.save_server_fingerprint_pin(self._read_settings(), name, fingerprint)
        except (settings.SettingsRefusedError, settings.SettingsConflictError, ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc
        self._tested.pop(name, None)

    def test_server(self, name: str) -> ServerEntry:
        """Start the server once, list its tools and compare their pin; only ever run when this is called."""
        _, section, probe = self._probe_once(name)
        connected = bool(probe.roles) and all(role.tools and not role.drifted for role in probe.roles)
        error = "" if connected else next((role.detail for role in probe.roles if role.detail), "")
        tested = replace(
            _server(name, section, self._credentials),
            state=ConnState.CONNECTED if connected else ConnState.ERROR,
            checked_at=datetime.now(UTC),
            error=error,
        )
        self._tested[name] = tested  # shown by servers() for the rest of this session; a later edit resets it
        return tested

    def set_key(self, provider: str, key: str) -> None:
        """Store a provider's key in the credential store under its `key_ref`; the key itself never reaches a screen.

        A ready-made provider with no saved section yet stores under its preset name (the `key_ref` its saved
        section will name), so the model list can be fetched before Save.
        """
        self._provider_tested.pop(provider, None)  # a changed provider or key is tested again
        try:
            _, section = self._provider_section(provider)
        except GatewayError:
            preset = providers.provider_preset(provider)
            if preset is None:
                raise
            try:
                self._credentials.set(preset.name, SecretStr(key))
            except (ProviderError, ValueError) as exc:
                raise GatewayError(str(exc)) from exc
            self._model_cache.pop(provider, None)
            return
        if section.key_ref is None:
            raise GatewayError("this provider takes no key")
        try:
            self._credentials.set(section.key_ref, SecretStr(key))
        except (ProviderError, ValueError) as exc:
            raise GatewayError(str(exc)) from exc

    def delete_key(self, provider: str) -> None:
        """Delete a provider's key from the credential store, by the `key_ref` its section names."""
        self._provider_tested.pop(provider, None)  # a changed provider or key is tested again
        try:
            _, section = self._provider_section(provider)
        except GatewayError:
            preset = providers.provider_preset(provider)
            if preset is None:
                raise
            try:
                self._credentials.delete(preset.name)
            except (ProviderError, ValueError) as exc:
                raise GatewayError(str(exc)) from exc
            self._model_cache.pop(provider, None)
            return
        if section.key_ref is None:
            raise GatewayError("this provider takes no key")
        try:
            self._credentials.delete(section.key_ref)
        except (ProviderError, ValueError) as exc:
            raise GatewayError(str(exc)) from exc

    def save_provider(self, draft: ProviderDraft, *, new: bool) -> None:
        """Add a provider to a free role, or change an existing one's software settings (its `key_ref` stays).

        A new provider takes the language-model role when it names an output token limit, else the decision role
        (a TypeSafe provider is always the decision model); the harness holds one provider per role, so a taken role
        is refused in words. Its key is stored by `set_key` under a `key_ref` named after the provider.
        """
        self._provider_tested.pop(draft.name.strip(), None)  # a changed provider or key is tested again
        if new:
            self._add_provider(draft)
            return
        role, _section = self._provider_section(draft.name)
        current = self._read_settings()
        tables = current.data.get("providers")
        existing = tables.get(role) if isinstance(tables, Mapping) else None
        if not isinstance(existing, Mapping):
            raise GatewayError(f"no provider {draft.name}")
        table = dict(existing)
        table["base_url"] = draft.base_url
        table["model"] = draft.model
        table["model_version"] = draft.model_version
        if draft.request_timeout_ms is not None:
            table["request_timeout_ms"] = draft.request_timeout_ms
        if role == "llm" and draft.max_output_tokens is not None:
            table["max_output_tokens"] = draft.max_output_tokens
        if role == "llm" and draft.reasoning_effort and draft.reasoning_effort.strip():
            table["reasoning_effort"] = draft.reasoning_effort.strip()
        table["local"] = draft.local
        if draft.kind is ProviderKind.ANTHROPIC_COMPATIBLE:
            table["style"] = "anthropic"
        elif draft.kind is ProviderKind.OPENAI_COMPATIBLE and "style" in table:
            table["style"] = "openai"
        if role == "decision" and draft.kind is ProviderKind.TYPESAFE:
            table["backend"] = "typesafe"
        try:
            settings.save_provider(current, role, table)
        except (settings.SettingsRefusedError, settings.SettingsConflictError, ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc

    def _add_provider(self, draft: ProviderDraft) -> None:
        config = self._providers_config()
        present = [s for s in (config.decision, config.llm) if s is not None]
        if any(s.name == draft.name for s in present):
            raise GatewayError(f"a provider named {draft.name} exists already: edit it instead")
        role: Literal["decision", "llm"] = (
            "llm" if draft.max_output_tokens is not None and draft.kind is not ProviderKind.TYPESAFE else "decision"
        )
        holder = config.llm if role == "llm" else config.decision
        if holder is not None:
            what = "language model" if role == "llm" else "decision model"
            raise GatewayError(
                f"the harness holds one {what} provider and {holder.name} is it: edit or remove it first"
            )
        if draft.request_timeout_ms is None:
            raise GatewayError("give the request timeout in ms: the harness has no default for it (spec 0009)")
        table: dict[str, Any] = {
            "name": draft.name,
            "base_url": draft.base_url,
            "model": draft.model,
            "model_version": draft.model_version,
            "request_timeout_ms": draft.request_timeout_ms,
            "local": draft.local,
        }
        key_ref = re.sub(r"[^a-z0-9_-]", "-", draft.name.strip().lower())[:32]
        if not draft.local:
            if not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", key_ref):
                raise GatewayError(f"{draft.name}: a provider's name must start with a letter to name its stored key")
            table["key_ref"] = key_ref
        if role == "llm":
            table["max_output_tokens"] = draft.max_output_tokens
            if draft.reasoning_effort and draft.reasoning_effort.strip():
                table["reasoning_effort"] = draft.reasoning_effort.strip()
        elif draft.kind is ProviderKind.TYPESAFE:
            table["backend"] = "typesafe"
        if draft.kind is ProviderKind.ANTHROPIC_COMPATIBLE:
            table["style"] = "anthropic"
        current = self._read_settings()
        try:
            settings.save_provider(current, role, table)
        except (settings.SettingsRefusedError, settings.SettingsConflictError, ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc

    def remove_provider(self, name: str) -> None:
        """Remove the provider section of the role that holds it; its stored key stays in the credential store."""
        self._provider_tested.pop(name, None)  # a changed provider or key is tested again
        role, _section = self._provider_section(name)
        current = self._read_settings()
        try:
            settings.remove_provider(current, role)
        except (settings.SettingsRefusedError, settings.SettingsConflictError, ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc

    def test_provider(self, name: str) -> ProviderView:
        """The provider's test (`_test_provider`), kept for `providers()` for the rest of this session."""
        view = self._test_provider(name)
        self._provider_tested[name] = view
        return view

    def _test_provider(self, name: str) -> ProviderView:
        """Make spec 0009's one synthetic request for this provider and report its status code, only when called.

        A ready-made provider with no saved section yet is tested by listing its models with the stored key:
        the listing authenticates the same way, and a refusal comes back as this view's error code.
        """
        preset = providers.provider_preset(name)
        if preset is not None:
            try:
                self._provider_section(name)
            except GatewayError:
                if self._offline:
                    raise GatewayError("working offline: only a provider on this computer is reached") from None
                kind = (
                    ProviderKind.ANTHROPIC_COMPATIBLE if preset.style == "anthropic" else ProviderKind.OPENAI_COMPATIBLE
                )
                view = ProviderView(
                    name=preset.name,
                    base_url=preset.base_url,
                    model="",
                    key_stored=self._credentials.get(preset.name) is not None,
                    kind=kind,
                    request_timeout_ms=preset.request_timeout_ms,
                )
                try:
                    self._listed_models(name, refresh=True)
                except ProviderError as error:
                    return replace(view, state=ConnState.ERROR, error=error.code.value, checked_at=datetime.now(UTC))
                return replace(view, state=ConnState.CONNECTED, error="", checked_at=datetime.now(UTC))
        role, section = self._provider_section(name)
        if self._offline and not _provider(section, self._credentials).local:
            raise GatewayError("working offline: only a provider on this computer is reached")
        harness_config = self._harness_config()
        try:
            config = runs.load_providers(self._services, harness_config)
        except (runs.ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc
        build = providers.build_providers(
            config, harness_config.decisions, self._credentials, transport=self._provider_transport
        )
        checks = _without_running_loop(lambda: providers.check_providers(build))
        view = _provider(section, self._credentials)
        check = next((item for item in checks if item.tier == role), None)
        if check is not None and check.passed:
            return replace(view, state=ConnState.CONNECTED, error="", checked_at=datetime.now(UTC))
        if check is not None:
            error_text = check.status
        else:  # the provider was not built (local-only, or its build failed): the build summary holds its status
            summary = build.summary.get(role)
            status = summary.get("status") if isinstance(summary, dict) else None
            error_text = status if isinstance(status, str) and status else "failed"
        return replace(view, state=ConnState.ERROR, error=error_text, checked_at=datetime.now(UTC))

    def assign_role(self, role: ProviderRole, provider: str) -> None:
        """Move `provider` to `role` (nothing when it holds it already); the role must be free, as the harness holds
        one provider per role. A language model needs its output token limit, which a decision model has none of."""
        self._provider_tested.pop(provider, None)  # a changed provider or key is tested again
        config = self._providers_config()
        holder = config.decision if role is ProviderRole.DECISION else config.llm
        if holder is not None and holder.name == provider:
            return
        if holder is not None:
            raise GatewayError(f"{holder.name} holds that role: remove it first, then move {provider} there")
        source, _section = self._provider_section(provider)
        target: Literal["decision", "llm"] = "decision" if role is ProviderRole.DECISION else "llm"
        current = self._read_settings()
        tables = current.data.get("providers")
        existing = tables.get(source) if isinstance(tables, Mapping) else None
        if not isinstance(existing, Mapping):
            raise GatewayError(f"no provider {provider}")
        table = dict(existing)
        if target == "llm":
            if "max_output_tokens" not in table:
                raise GatewayError(
                    f"{provider} has no output token limit, which a language model needs: remove it and add it again "
                    "with one"
                )
            table.pop("backend", None)
        else:
            table.pop("max_output_tokens", None)
            table.pop("reasoning_effort", None)
        try:
            moved = settings.save_provider(current, target, table)
            settings.remove_provider(moved, source)
        except (settings.SettingsRefusedError, settings.SettingsConflictError, ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc

    def set_local_only(self, local_only: bool) -> None:
        """Set `[decisions] local_only` through the harness's own writer."""
        current = self._read_settings()
        try:
            settings.save_local_only(current, local_only)
        except (settings.SettingsRefusedError, settings.SettingsConflictError, ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc

    def save_profile(self, name: str, role: str) -> None:
        """Write the engineer's name into `[engine]` through the harness's own writer; a role is refused, since the
        harness keeps the engineer's name only and holds no role for them."""
        if role.strip():
            raise GatewayError("the harness keeps the engineer's name only: it holds no role for the engineer")
        path = self._writable_config_path()
        try:
            settings.save_engineer(settings.read_settings(path), name.strip() or None)
        except (settings.SettingsRefusedError, settings.SettingsConflictError) as exc:
            raise GatewayError(str(exc)) from exc

    def set_default_mode(self, mode: PermissionMode) -> None:
        """Write the harness mode behind the interface mode as `[engine] default_mode`, through the harness's writer.

        The interface mode is translated by the harness's own mapping, which refuses the modes it cannot run; a
        harness mode the interface cannot offer is never written from here."""
        try:
            permission, _run_class = runs.interface_run_settings(mode.value)
        except runs.RunRefusedError as exc:
            raise GatewayError(str(exc)) from exc
        path = self._writable_config_path()
        try:
            settings.save_default_mode(settings.read_settings(path), permission.value)
        except (settings.SettingsRefusedError, settings.SettingsConflictError) as exc:
            raise GatewayError(str(exc)) from exc

    def _catalog_point(self, name: str) -> tuple[DecisionPoint, DecisionPolicy, str]:
        """The shipped point called `name` with its workflow policy; unknown names are refused in words."""
        for row in _point_catalog():
            if row[0].name == name:
                return row
        raise GatewayError(f"no decision point {name}")

    def set_point_policy(self, policy: PointPolicy) -> None:
        """Write the point's stricter-only override through the harness's own writer: the screen's effective
        policy over the workflow's base, refused in words when any field would loosen it."""
        point, base, _workflow = self._catalog_point(policy.point)
        if not 0.85 <= policy.min_confidence <= 1.0:
            raise GatewayError("minimum confidence: from 0.85 to 1.0; it can be raised, never lowered (12 section 6)")
        if policy.timeout_ms_model < 1 or policy.timeout_ms_llm < 1:
            raise GatewayError("timeouts: 1 millisecond or more")
        override = PointPolicyOverride(
            model=policy.model,
            llm=policy.llm,
            min_confidence=policy.min_confidence,
            timeout_ms_model=policy.timeout_ms_model,
            timeout_ms_llm=policy.timeout_ms_llm,
            require_engineer=policy.require_engineer,
        )
        current = self._read_settings()
        try:
            settings.save_point_policy(current, point.name, override, base)
        except (settings.SettingsRefusedError, settings.SettingsConflictError, ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc

    def release_point(self, point: str, record: str) -> None:
        """Release the point from shadow mode through the harness's own writer (basis `owner`, the engineer's
        written record at the point's current version); a blank record is refused in words."""
        found, _base, _workflow = self._catalog_point(point)
        if not record.strip():
            raise GatewayError("write why this point may leave shadow mode: the record is kept with the release")
        current = self._read_settings()
        try:
            settings.save_shadow_release(current, found.name, found.version, record)
        except (settings.SettingsRefusedError, settings.SettingsConflictError, ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc

    def return_to_shadow(self, point: str) -> None:
        """Return the point to shadow mode through the harness's own writer: its release entry is removed."""
        found, _base, _workflow = self._catalog_point(point)
        current = self._read_settings()
        try:
            settings.remove_shadow_release(current, found.name)
        except (settings.SettingsRefusedError, settings.SettingsConflictError, ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc

    def workspace(self) -> str:
        try:
            return str(runs.open_workspace(self._environ).root)
        except (runs.RunRefusedError, runs.ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc

    def run_modes(self) -> tuple[PermissionMode, ...]:
        """The interface's run modes the harness maps to a permission mode and run class (ADR-0007, Proposed)."""
        return tuple(m for m in PermissionMode if _harness_maps(m))

    def stop_modes(self) -> tuple[StopMode, ...]:
        """The one stop the screen offers: at the run's next safe point (spec 0006 4.4.8). A cancel is that same stop
        (`request_stop`), so the screen shows one button worded as a stop at a safe point, not two that do the same."""
        return (StopMode.PAUSE,)

    def request_stop(self, run_id: str, mode: StopMode) -> None:
        """Stop the run at its next safe point, for a pause and for a cancel alike (lane 22, decided for v1): the step
        that is running finishes, nothing is undone, and the run can be resumed or left as it is. The harness writes
        ``stop.json`` only while the run is live."""
        try:
            workspace = runs.open_workspace(self._environ)
            outcome = runs.request_stop(workspace, run_id, self._services.clock, by=self.STOP_ORIGIN)
        except (runs.RunRefusedError, runs.ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc
        if outcome is runs.StopOutcome.NOT_RUNNING:
            raise GatewayError("the run is not running, so there is nothing to pause")

    def workflows(self) -> Sequence[WorkflowOption]:
        """The shipped workflows of the harness registry, each offered with every shipped template.

        Each title and one-line purpose is copied as the harness declares it, in English and in Arabic; a workflow the
        harness gives no title is shown by its name and its registry description. Which template fits which workflow
        is not recorded in the harness, so every shipped template is offered, the first one first; the harness checks
        the template against the workflow when the run starts.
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
                title=flow.title_en or flow.name,
                server=", ".join(sorted(servers.get(flow.name, {}))),
                templates=templates,
                description=flow.purpose_en or flow.description,
                title_ar=flow.title_ar,
                description_ar=flow.purpose_ar,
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
                self._exchange.record_error(run_id, _failure_text(exc))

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
        inputs: Mapping[str, str] | None = None,
    ) -> str:
        """Start a run on a worker thread and return its id once its journal exists; every refusal is raised first.

        The checks a start can meet are made here, synchronously, before any thread or journal exists; the run
        itself then runs in the worker (an approval or a data request without an answer holds it there, a stop
        pauses it), and the screens answer it through the exchange.
        """
        workspace, config, request = self._checked_start(workflow_id, template_id, model_file, mode, basis, inputs)
        run_id = runs.new_run_id(self._services)
        self._exchange.set_confirmed(run_id, tuple(confirmed))

        def work(ports: EngineerPorts) -> None:
            runs.start_run(
                self._services, config, workspace, request, ports, run_id=run_id, wait=True, report=self._report
            )

        return self._started(run_id, workspace, config, work)

    def propose_run(self, text: str, answers: Mapping[str, str]) -> RunProposal:
        """The harness's reading of the message (runs.propose_run_setup, lane 22): the workflow and the questions
        still unanswered, each with suggestions from the project folder, the last run, the template and a trial; the
        language-model role reads the message when one is set up, else the questions are asked in full."""
        project = self.active_project()
        try:
            workspace = runs.open_workspace(self._environ)
            proposal = runs.propose_run_setup(
                self._services, self._harness_config(), workspace, text, dict(answers),
                project_folder=Path(project.folder) if project is not None else None,
            )  # fmt: skip
        except (runs.RunRefusedError, runs.ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc
        return _proposal_view(proposal)

    def converse(self, conversation_id: str, text: str, open_models: Sequence[str] = ()) -> AgentReply:
        """The harness's agent turn (eng_harness.agent.converse, lane 22): the reply in its fixed order, every number
        sourced, what it read and at which level; the harness refuses a reply its records do not hold."""
        project = self.active_project()
        if project is None:
            raise GatewayError("open a project folder first")
        try:
            workspace = runs.open_workspace(self._environ)
            turn = agent.converse(
                self._services,
                self._harness_config(),
                workspace,
                Path(project.folder),
                conversation_id,
                text,
                open_models=tuple(open_models),
            )
        except (runs.RunRefusedError, runs.ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc
        return _reply_view(turn)

    def run_summary(self, run_id: str, lang: str = "") -> AgentReply:
        """The run's reply in the thread (eng_harness.agent.run_reply, lane 22): worded by the model and checked against
        the run's journal and stored results, else the same parts in fixed sentences; the note says which and why."""
        project = self.active_project()
        if project is None:
            raise GatewayError("open a project folder first")
        try:
            workspace = runs.open_workspace(self._environ)
            arabic = {"ar": True, "en": False}.get(lang)  # unset: the thread's own language, as the harness reads it
            turn = agent.run_reply(
                self._services, self._harness_config(), workspace, Path(project.folder), run_id, arabic=arabic
            )
        except (runs.RunRefusedError, runs.ConfigError, runs.ContractError, JournalIntegrityError) as exc:
            raise GatewayError(str(exc)) from exc
        view = _reply_view(turn)
        if arabic:  # the run's request titles inside the fixed sentences, in Arabic as the cards show them
            view = replace(
                view,
                understood=shown_in(view.understood, "ar"),
                result=shown_in(view.result, "ar"),
                needs=tuple(shown_in(need, "ar") for need in view.needs),
                next_step=shown_in(view.next_step, "ar"),
            )
        return view

    def _memory_folder(self) -> Path:
        project = self.active_project()
        if project is None:
            raise GatewayError("open a project folder first")
        return Path(project.folder)

    def project_memory(self) -> MemoryView:
        """What the open project remembers (eng_harness.agent.memory, lane 22): his facts and decisions with their
        source, time and state, the files and what each is, and what was done with its run."""
        memory = agent.memory(self._memory_folder())

        def fact(q: Any) -> MemoryFact:
            return MemoryFact(text=q.text, source=q.source, at=q.at, state=q.state)

        return MemoryView(
            facts=tuple(fact(q) for q in memory.facts),
            decisions=tuple(fact(q) for q in memory.decisions),
            files=tuple(sorted(memory.files.items())),
            done=tuple(MemoryDone(what=d.what, run_id=d.run_id, result=d.result, at=d.at) for d in memory.done),
        )

    def correct_fact(self, old: str, new: str) -> None:
        """His correction: a new statement of his; the old fact is kept, marked superseded, and no longer used."""
        try:
            agent.correct_fact(self._memory_folder(), old, new, at=datetime.now(UTC).isoformat(timespec="seconds"))
        except agent.MemoryRefusedError as exc:
            raise GatewayError(str(exc)) from exc

    def forget_fact(self, text: str) -> None:
        """Forget a fact at his request: marked, never deleted, and no longer used."""
        try:
            agent.forget_fact(self._memory_folder(), text)
        except agent.MemoryRefusedError as exc:
            raise GatewayError(str(exc)) from exc

    def deliver(self, draft_name: str, target: str) -> str:
        """agent.deliver: the one write into the engineer's folder, on his action; a replace or a target outside the
        folder or inside .eng is refused in words."""
        project = self.active_project()
        if project is None:
            raise GatewayError("open a project folder first")
        try:
            written = agent.deliver(Path(project.folder), draft_name, target)
        except agent.ReadRefusedError as exc:
            raise GatewayError(str(exc)) from exc
        return str(written)

    def last_run(self, workflow_id: str = "") -> LastRun | None:
        """This project's last run of `workflow_id` (any workflow when empty), read from its journal."""
        try:
            last = runs.last_run_settings(self._services, runs.open_workspace(self._environ), workflow_id)
        except (runs.RunRefusedError, runs.ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc
        if last is None:
            return None
        return LastRun(
            run_id=last.run_id,
            workflow_id=last.workflow,
            template_id=last.template,
            model_file=last.model_file,
            mode=PermissionMode(last.mode) if last.mode in {m.value for m in PermissionMode} else None,
            basis=dict(last.basis),
            ended_at=_when(last.ended_at) if last.ended_at else None,
        )

    def start_refusal(
        self,
        workflow_id: str,
        template_id: str,
        model_file: str,
        mode: PermissionMode,
        basis: dict[str, str],
        confirmed: Sequence[str],
        inputs: Mapping[str, str] | None = None,
    ) -> str:
        """The harness's own refusal of this start in words (`runs.check_start` and the checks before it), or ""
        when it would accept it; nothing is created."""
        try:
            self._checked_start(workflow_id, template_id, model_file, mode, basis, inputs)
        except GatewayError as exc:
            return str(exc)
        return ""

    def _checked_start(
        self,
        workflow_id: str,
        template_id: str,
        model_file: str,
        mode: PermissionMode,
        basis: dict[str, str],
        inputs: Mapping[str, str] | None = None,
    ) -> tuple[Any, Any, StartRequest]:
        """Every refusal a start can meet, raised as `GatewayError`: the workspace, config, request and its checks."""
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
            given: Mapping[str, Any] = self._run_input(workflow_id, model_file)
            ref_files: dict[str, Path] = {}
            if workflow_id in runs.REF_SETUP_KEYS:  # files given as stored records, plus an earlier run's design record
                extra = inputs or {}
                given, ref_files = runs.revit_update_input(
                    workspace,
                    runs.open_store(self._services, workspace),
                    model_file,
                    extra.get("second_model_file", ""),
                    extra.get("from_run", ""),
                )
            request = runs.StartRequest(
                workflow=workflow_id,
                mode=permission,
                run_class=run_class,
                input=given,
                ref_files=ref_files,
                template=template_id or None,
                basis_values=_basis_values(self._services, workflow_id, template_id, basis),
            )
            runs.check_start(self._services, config, workspace, request)
        except (runs.RunRefusedError, runs.ConfigError, runs.ContractError, TemplateInvalid, BasisInvalid) as exc:
            raise GatewayError(str(exc)) from exc
        return workspace, config, request

    def _started(self, run_id: str, workspace: Any, config: Any, work: Callable[[EngineerPorts], object]) -> str:
        """Launch `work` for `run_id` and return once its journal can be read, or raise the worker's error."""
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
        """The presented approval `request_id` as the screen shows it; None when this process has not presented it.

        The shown items, models and diff are the stored preview the hash covers, read back from the result store and
        checked against the request's `shown_sha256` (the hash an answer quotes). A preview that cannot be read, or
        whose hash is not the request's, is not shown: `preview_error` says why and the page draws no answer button.
        """
        presented = self._exchange.presented_approval(request_id)
        if presented is None:
            return None
        run_id, request = presented
        error = ""
        shown_items: tuple[ShownItem, ...] = ()
        shown_models: tuple[str, ...] = ()
        shown_diff = ""
        try:
            workspace = runs.open_workspace(self._environ)
            payload = runs.open_store(self._services, workspace).payload(request.preview_ref)
        except Exception as exc:  # the store's own refusal (a damaged or missing record), shown in its words
            error = f"the stored preview of this request cannot be read: {exc}"
        else:
            if payload_sha256(payload) != request.shown_sha256:
                error = "the stored preview does not match this request: it was changed after it was shown"
            else:
                shown_items, shown_models, shown_diff = _shown_preview(payload)
        return ApprovalView(
            request_id=request.request_id,
            run_id=run_id,
            title=request.title,
            shown_sha256=request.shown_sha256,
            host_model=", ".join(binding.model_key for binding in request.binding),
            changes=(),
            counts={"items": len(request.items)},
            shown_items=shown_items,
            shown_models=shown_models,
            shown_diff=shown_diff,
            changes_given=False,  # the change list is linking item 13: not given, so no count is shown
            preview_error=error,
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
            shown_sha256=answers.answer_sha256(request),  # what the ask card shows; an answer quotes it
            suggestions=_shadow_suggestions(request),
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

    def answer_input(self, request_id: str, values: dict[str, str], engineer: str, *, shown_sha256: str) -> None:
        """Answer a presented input request: a data request takes the engineer's values, a choice their picks."""
        presented = self._exchange.presented_input(request_id)
        if presented is None:
            raise GatewayError(f"no open input {request_id} in this session: resume the run to show it again")
        request = presented[1]
        shown = shown_sha256  # the hash the ask card drew; a stale one is refused
        try:
            if request.kind == "block":
                given = dict(values)
                for (attached_to, field), path in self._attached.items():
                    if attached_to == request_id and field in given:
                        given[field] = str(path)  # the file as saved in the run folder, not the name typed
                answer = answers.data_answer(
                    request, shown_sha256=shown, values=_converted_values(request, given), by=engineer
                )
            else:
                answer = answers.choice_answer(request, shown_sha256=shown, choices=values, by=engineer)
        except answers.AnswerRefusedError as exc:
            raise GatewayError(str(exc)) from exc
        self._exchange.store_answer(request_id, answer)

    def sign_off(self, run_id: str, engineer: str, exceptions: dict[str, str], *, shown_sha256: str) -> None:
        """Sign off a run awaiting it: approve its presented sign-off request with the hash that was shown, each
        exception (`exc_<n>` item of the preview, from the run's own results) accepted with the engineer's written
        reason. Signing is refused until every exception has a reason; no verdict is changed."""
        presented = self._exchange.sign_off_request(run_id)
        if presented is None:
            raise GatewayError("the run is not waiting for a sign-off")
        request_id, request = presented
        given = {item: text.strip() for item, text in exceptions.items()}
        listed = [check.check_id for check in self._sign_off_exceptions(request)]
        if stray := sorted(set(given) - set(listed)):
            raise GatewayError(f"{', '.join(stray)}: not an exception of this sign-off")
        if missing := [item for item in listed if not given.get(item)]:
            raise GatewayError(f"write a reason for each exception before signing: {', '.join(missing)}")
        try:
            answer = answers.approval_answer(
                request, shown_sha256=shown_sha256, approve=True, by=engineer, item_reasons=given or None
            )
        except answers.AnswerRefusedError as exc:
            raise GatewayError(str(exc)) from exc
        self._exchange.store_answer(request_id, answer)

    def _sign_off_exceptions(self, request: ApprovalRequest) -> tuple[SignOffCheck, ...]:
        """The exceptions of a sign-off: its `exc_<n>` preview items, each labelled `<subject> <check> <status>` by
        the harness from the run's stored verdicts (spec 0006 4.4.6); the verdict is shown as recorded."""
        try:
            payload = runs.open_store(self._services, runs.open_workspace(self._environ)).payload(request.preview_ref)
        except (runs.RunRefusedError, runs.ConfigError, runs.ContractError, OSError) as exc:
            raise GatewayError(f"the sign-off preview cannot be read: {exc}") from exc
        items = payload.get("items") if isinstance(payload, dict) else None
        found: list[SignOffCheck] = []
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict) or not str(item.get("id", "")).startswith("exc_"):
                continue
            label = str(item.get("label", ""))
            status = label.rpartition(" ")[2]
            verdict = CheckVerdict.NEEDS_ENGINEER if status == "NEEDS_ENGINEER" else CheckVerdict.FAILED
            found.append(SignOffCheck(check_id=str(item["id"]), title=label, verdict=verdict))
        return tuple(found)

    # ---- the run's own actions (linking items 9, 12 and 14; decided for v1 with lane 22, see HANDOFF.md) ----------

    def _run_status(self, run_id: str) -> str:
        """The run's status as its journal folds it (RUNNING, PAUSED, NEEDS_ENGINEER, COMPLETED, FAILED, ...)."""
        try:
            with closing(runs.open_journal(runs.open_workspace(self._environ), run_id)) as journal:
                return journal.run().status
        except (runs.RunRefusedError, runs.ConfigError, runs.ContractError, JournalIntegrityError) as exc:
            raise GatewayError(str(exc)) from exc

    def retry_step(self, run_id: str, step_id: str) -> None:
        """Run again what the engine left unfinished: the run resumes from its journal (`runs.resume_run`).

        The engine decides what reruns; an ended run (completed or failed) reruns nothing, so it is refused in words.
        """
        status = self._run_status(run_id)
        if status in ("COMPLETED", "FAILED"):
            raise GatewayError(f"the run has ended ({status.lower()}); the harness reruns nothing in an ended run")
        self.resume(run_id)

    def take_over(self, run_id: str, step_id: str) -> None:
        """Pause the run at its next safe point so the engineer can work by hand (`runs.request_stop`)."""
        self.request_stop(run_id, StopMode.PAUSE)

    def answer_reconcile(self, run_id: str, step_id: str, *, applied: bool, engineer: str) -> None:
        """Answer the engine's question whether an interrupted write reached the model (lane 22): `step_id` is the
        `engine.in_flight` request the reconcile card showed; the answer is the engineer's `applied` or `not_applied`,
        bound to that request as presented, and the run takes it when it resumes."""
        presented = self._exchange.presented_input(step_id)
        if presented is None or presented[0] != run_id or presented[1].kind != _IN_FLIGHT:
            raise GatewayError(
                f"no open question about an interrupted write {step_id}: resume the run to show it again"
            )
        request = presented[1]
        outcome = "applied" if applied else "not_applied"
        try:
            answer = answers.choice_answer(
                request, shown_sha256=answers.answer_sha256(request), choices={"outcome": outcome}, by=engineer
            )
        except answers.AnswerRefusedError as exc:
            raise GatewayError(str(exc)) from exc
        self._exchange.store_answer(step_id, answer)

    def restore_revision(self, run_id: str, revision: int, engineer: str) -> None:
        """Refused in words for v1: putting a saved revision back writes the model file, and the harness has no
        public call for it outside its own resume of a run whose host died."""
        raise GatewayError(
            "restoring a saved revision is not offered yet: it writes the model file, and the harness does it only "
            "itself, when it resumes a run whose program stopped"
        )

    def previews(self, run_id: str | None = None) -> Sequence[PreviewSummary]:
        """None: the harness exports no drawing or model view as a result yet, so there is nothing to list."""
        return ()

    def preview(self, preview_id: str) -> Preview | None:
        """None: the harness exports no preview yet (see `previews`)."""
        return None

    def attach_file(self, request_id: str, field: str, name: str, data: bytes) -> None:
        """Save a file the engineer gives for a path field of a data request into the run folder; the answer then
        names that saved file (`answer_input`). Only the file's own name is kept, never a folder from it."""
        presented = self._exchange.presented_input(request_id)
        if presented is None:
            raise GatewayError(f"no open input {request_id} in this session: resume the run to show it again")
        run_id, request = presented
        properties = request.fields_schema.get("properties")
        raw = properties.get(field) if isinstance(properties, dict) else None
        if request.kind != "block" or not isinstance(raw, dict) or not _is_path(raw):
            raise GatewayError(f"{field}: this answer takes no file")
        base = PureWindowsPath(name).name  # no folder from the browser's name, on either separator
        if not base or base in (".", ".."):
            raise GatewayError(f"{field}: the file has no name")
        if not data:
            raise GatewayError(f"{field}: the file is empty")
        try:
            folder = runs.run_folder(runs.open_workspace(self._environ), run_id) / "attachments" / request_id
        except (runs.RunRefusedError, runs.ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc
        target = folder / base
        temporary = folder / f".{base}.{os.getpid()}.tmp"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            temporary.write_bytes(data)
            os.replace(temporary, target)
        except OSError as exc:
            temporary.unlink(missing_ok=True)
            raise GatewayError(f"{field}: the file could not be saved in the run folder: {exc}") from exc
        self._attached[(request_id, field)] = target

    # ---- skills (linking item 19; decided for v1, see HANDOFF.md) ---------------------------------------------------

    def _skill_store(self) -> _WorkspaceSkills:
        try:
            root = runs.open_workspace(self._environ).root
        except (runs.RunRefusedError, runs.ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc
        if self._skills_store is None or self._skills_root != root:

            def servers() -> Sequence[ServerEntry]:
                try:
                    return self.servers()
                except GatewayError:
                    return ()

            def programs() -> Sequence[InstalledProgram]:
                try:
                    return self.programs()
                except GatewayError:
                    return ()

            def workflows() -> Sequence[WorkflowOption]:
                try:
                    return self.workflows()
                except GatewayError:
                    return ()

            self._skills_store, self._skills_root = _WorkspaceSkills(root, servers, programs, workflows), root
        return self._skills_store

    def skills(self) -> Sequence[SkillView]:
        return self._skill_store().skills()

    def skill(self, name: str) -> SkillView | None:
        return self._skill_store().skill(name)

    def skill_file(self, name: str, path: str) -> str:
        return self._skill_store().skill_file(name, path)

    def add_skill(self, kind: SkillSourceKind, location: str, data: bytes | None = None) -> Sequence[SkillView]:
        return self._skill_store().add_skill(kind, location, data)

    def set_skill_enabled(self, name: str, enabled: bool) -> None:
        self._skill_store().set_skill_enabled(name, enabled)

    def set_skill_links(self, name: str, workflows: Sequence[str], roles: Sequence[SkillRole]) -> None:
        self._skill_store().set_skill_links(name, workflows, roles)

    def remove_skill(self, name: str) -> None:
        self._skill_store().remove_skill(name)

    def validate_skill(self, name: str) -> SkillView:
        return self._skill_store().validate_skill(name)

    def validate_skills(self) -> Sequence[SkillView]:
        return self._skill_store().validate_skills()

    def skill_loads(self, run_id: str | None = None, skill: str | None = None) -> Sequence[SkillLoad]:
        return self._skill_store().skill_loads(run_id, skill)


def _failure_text(error: BaseException) -> str:
    """A worker's failure as Details show it: the real cause first (a task group's wrapper unwrapped to its first
    sub-exception, lane 22), then its traceback."""
    while isinstance(error, BaseExceptionGroup) and error.exceptions:
        error = error.exceptions[0]
    head = f"{type(error).__name__}: {error}" if str(error) else type(error).__name__
    trace = "".join(traceback.format_exception(error)).strip()
    return f"{head}{chr(10) * 2}{trace}" if trace else head
