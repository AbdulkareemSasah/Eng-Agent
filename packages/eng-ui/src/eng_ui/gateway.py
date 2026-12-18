"""The port between the interface and the harness, and the view models the screens show.

The screens read and act only through ``HarnessGateway``. Until the harness work is merged, ``DemoGateway``
(``eng_ui.demo``) implements it with clearly marked demo data. Linking means writing a second implementation over the
harness (journal, result store, run lock, ``stop.json``, the approval and input ports) and changes no screen.

Rules the port keeps from the harness design:
- An approval answer names the ``shown_sha256`` of what the engineer saw; the harness refuses a stale one (ADR-0027).
- The interface holds no engineering value of its own: every value on a screen comes from the gateway (P1).
- Approvals come from the interface only, never from a model.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from eng_ui.engineering import Budget, BudgetPeriod, Price, RunEngineering, TeamPreset, TeamView, UsageRecord
from eng_ui.projects import ProjectFile, ProjectView
from eng_ui.skills import SkillLoad, SkillRole, SkillSourceKind, SkillView


class RunState(StrEnum):
    RUNNING = "running"
    WAITING = "waiting"  # waits on the engineer: an approval, an input or a sign-off
    PAUSED = "paused"
    FAILED = "failed"
    CANCELLED = "cancelled"
    DONE = "done"


class StepState(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    WAITING = "waiting"
    DONE = "done"
    FAILED = "failed"
    SKIPPED = "skipped"


class DecisionTier(StrEnum):
    """Where a decision was taken in the cascade (P10). Phase 1 uses rules and the engineer only (ADR-0025)."""

    RULE = "rule"
    MODEL = "model"
    LLM = "llm"
    ENGINEER = "engineer"


@dataclass(frozen=True)
class MemoryFact:
    """A fact or decision the engineer stated, as the project memory keeps it (lane 22)."""

    text: str
    source: str  # "engineer, turn N" or "engineer, correction N"
    at: str
    state: str = "current"  # current, superseded (he corrected it) or forgotten (he asked it be forgotten)


@dataclass(frozen=True)
class MemoryDone:
    what: str
    run_id: str
    result: str
    at: str


@dataclass(frozen=True)
class MemoryView:
    """What the project remembers: his facts and decisions, its files and what each is, and what was done."""

    facts: tuple[MemoryFact, ...] = ()
    decisions: tuple[MemoryFact, ...] = ()
    files: tuple[tuple[str, str], ...] = ()
    done: tuple[MemoryDone, ...] = ()


class StopMode(StrEnum):
    """What the stop request asks for; the harness reads it from ``stop.json`` in the run folder."""

    PAUSE = "pause"  # stop at the next safe point, resumable
    CANCEL = "cancel"


class PermissionMode(StrEnum):
    DRY_RUN = "dry_run"
    TRIAL = "trial"
    PRODUCTION = "production"


@dataclass(frozen=True)
class WorkflowOption:
    workflow_id: str
    template_id: str  # the template used last for this project, offered first
    title: str
    server: str
    note: str = ""
    templates: tuple[str, ...] = ()  # every template that fits this workflow
    description: str = ""  # the workflow's one-line purpose as the harness gives it
    title_ar: str = ""  # the title and purpose in Arabic when the harness gives them; "" means none was given
    description_ar: str = ""


@dataclass(frozen=True)
class BasisValue:
    """One value of the design basis the workflow will use, with where it comes from (doc 13 section 4)."""

    name: str
    label: str
    value: str  # empty when the value is asked each run
    source: str  # "template", "project", "detected" or "asked each run"
    unit: str = ""
    choices: tuple[str, ...] = ()
    minimum: float | None = None
    maximum: float | None = None


@dataclass(frozen=True)
class BasisSection:
    section_id: str
    title: str
    values: tuple[BasisValue, ...]


@dataclass(frozen=True)
class RunSummary:
    run_id: str
    workflow_id: str
    title: str
    state: RunState
    started_at: datetime
    model_file: str
    pending: int = 0  # approvals, inputs and sign-offs waiting on the engineer
    project_id: str = ""  # the project (workspace) the run belongs to
    title_en: str = ""  # the run's workflow title in English as the harness gives it; "" when none was given
    title_ar: str = ""  # the same in Arabic; "" when none was given (the English title is shown instead)


class Verdict(StrEnum):
    PASSED = "pass"
    FAILED = "fail"
    NEEDS_ENGINEER = "needs_engineer"


@dataclass(frozen=True)
class Check:
    """One row of a step's verdict table. Every value comes from the harness's calculation trace."""

    check_id: str
    title: str
    verdict: Verdict
    ratio: str = ""
    clause: str = ""


@dataclass(frozen=True)
class ReconcileQuestion:
    """A write that started before a stop and was not confirmed: the engineer says whether it reached the model."""

    step_id: str
    title: str
    status: str  # "partial" or "unknown", as the harness's reconciliation reports it
    detail: str = ""
    title_en: str = ""  # the step's readable title in English when one is declared; "" falls back to ``title``
    title_ar: str = ""


class ThoughtKind(StrEnum):
    """One line of what the agent did inside a step, in the order it happened."""

    RULE = "rule"  # a rule of the workflow decided
    THOUGHT = "thought"  # the model's own reasoning text, when the provider returns it
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    DECISION = "decision"  # what was decided and by which tier


@dataclass(frozen=True)
class Thought:
    kind: ThoughtKind
    text: str
    tool: str = ""  # the server tool, for a call or its result
    ms: int | None = None  # time since the step started


class TaskState(StrEnum):
    DONE = "done"
    RUNNING = "running"
    NEXT = "next"
    FAILED = "failed"


@dataclass(frozen=True)
class RunTask:
    """One task of the run's plan, as the agent tracks it toward the goal."""

    title: str
    state: TaskState
    step_id: str = ""  # the step that does it, when one does
    title_en: str = ""  # the step's readable title in English when this task is that step; "" falls back to ``title``
    title_ar: str = ""


class PreviewKind(StrEnum):
    DRAWING = "drawing"  # a sheet or plan: SVG, PNG, JPEG or PDF exported by a server
    MODEL = "model"  # the analysis model as frame lines


@dataclass(frozen=True)
class Segment:
    """One frame member of a model preview, in model units."""

    start: tuple[float, float, float]
    end: tuple[float, float, float]
    role: str  # "column", "beam" or "brace"
    label: str = ""
    changed: bool = False  # touched by this run's change set
    ratio: float | None = None  # the member's governing design ratio, when it was designed


@dataclass(frozen=True)
class PreviewSummary:
    preview_id: str
    run_id: str
    step_id: str
    title: str
    kind: PreviewKind
    media: str  # image/svg+xml, image/png, image/jpeg, application/pdf, or model/frames
    source: str  # the server that exported it
    file_name: str = ""
    at: datetime | None = None


@dataclass(frozen=True)
class Preview:
    summary: PreviewSummary
    data: bytes = b""  # the exported file for a drawing; shown as an image or a PDF, never run as a page
    frames: tuple[Segment, ...] = ()  # for a model


@dataclass(frozen=True)
class StepView:
    step_id: str
    title: str
    state: StepState
    tier: DecisionTier | None = None
    seconds: float | None = None
    detail: str = ""
    warnings: tuple[str, ...] = ()
    inputs: tuple[str, ...] = ()  # result references (res_...) the step read
    result: str = ""  # summary of what the step produced
    checks: tuple[Check, ...] = ()
    thoughts: tuple[Thought, ...] = ()
    server: str = ""  # the [servers.<name>] section that served a tool step; "" for a step no server served
    title_en: str = ""  # the workflow's readable title of the step, copied from the harness; "" when none is declared
    title_ar: str = ""
    started_at: datetime | None = None  # the time the harness journaled the step's start; None when it is not known


@dataclass(frozen=True)
class RunServer:
    """One `[servers.<name>]` section of the run: its section name, adapter and host key (multi-server runs)."""

    name: str
    adapter: str
    host_key: str


@dataclass(frozen=True)
class RunDetail:
    summary: RunSummary
    steps: tuple[StepView, ...]
    mode: PermissionMode
    approvals: tuple[str, ...] = ()  # request ids of open approvals
    inputs: tuple[str, ...] = ()  # request ids of open input requests
    awaiting_sign_off: bool = False
    reconcile: tuple[ReconcileQuestion, ...] = ()
    template_id: str = ""
    signed_by: str = ""
    signed_at: datetime | None = None
    goal: str = ""  # what the run is for, in the engineer's terms
    sign_off_sha256: str = ""  # the hash of what the sign-off page shows; a sign-off must quote it
    sign_off_request: str = ""  # the open sign-off approval's request id; "" when none is open
    # The exceptions the open sign-off asks a reason for, from the run's own results (its `exc_<n>` items); empty for
    # a gateway that lists its exceptions as step checks instead
    sign_off_exceptions: tuple[Check, ...] = ()
    tasks: tuple[RunTask, ...] = ()
    harness_mode: str = ""  # the harness's own permission mode for the run, as its journal names it; "" when none
    servers: tuple[RunServer, ...] = ()  # the [servers.<name>] sections the run spans; () when none are known
    error: str = ""  # the engine's failure text for a run that died, as it gave it; shown in a failure note only

    @property
    def checks(self) -> tuple[Check, ...]:
        return tuple(c for step in self.steps for c in step.checks)

    @property
    def draft(self) -> bool:
        """Outputs stay DRAFT until the engineer signs off (doc 14 section 6)."""
        return not self.signed_by


@dataclass(frozen=True)
class ChangeRow:
    element: str
    kind: str
    field: str
    before: str
    after: str


@dataclass(frozen=True)
class ShownItem:
    """One item of the stored preview an approval's hash covers, as the page shows it."""

    id: str
    label: str
    refs: tuple[str, ...]


@dataclass(frozen=True)
class ApprovalView:
    request_id: str
    run_id: str
    title: str
    shown_sha256: str
    host_model: str
    changes: tuple[ChangeRow, ...]
    counts: dict[str, int] = field(default_factory=dict)
    sheets: tuple[str, ...] = ()
    shown_items: tuple[ShownItem, ...] = ()
    shown_models: tuple[str, ...] = ()
    shown_diff: str = ""
    changes_given: bool = True  # False when the change list is not given (linked: item 13); then no count is shown
    preview_error: str = ""  # why the bound preview is not shown; the page then draws no answer button


class FieldKind(StrEnum):
    TEXT = "text"
    NUMBER = "number"
    CHOICE = "choice"
    FILE = "file"


@dataclass(frozen=True)
class InputField:
    """One answer the agent asks for. The kind follows the schema: choices make a choice, a unit or a limit a number."""

    name: str
    label: str
    unit: str = ""
    choices: tuple[str, ...] = ()
    minimum: float | None = None
    maximum: float | None = None
    required: bool = True
    kind: FieldKind | None = None  # set for a file or a long text; otherwise read from the fields above
    help: str = ""
    choice_notes: tuple[str, ...] = ()  # one line per choice: what picking it does
    suggested: str = ""  # the choice the agent would take; shown as a suggestion, never preselected
    accept: tuple[str, ...] = ()  # file extensions for a file field

    @property
    def field_kind(self) -> FieldKind:
        if self.kind is not None:
            return self.kind
        if self.choices:
            return FieldKind.CHOICE
        if self.unit or self.minimum is not None or self.maximum is not None:
            return FieldKind.NUMBER
        return FieldKind.TEXT


@dataclass(frozen=True)
class InputRequestView:
    request_id: str
    run_id: str
    title: str
    reason: str
    fields: tuple[InputField, ...]
    step_id: str = ""
    asked_by: str = ""  # the decision point or step that asks
    shown_sha256: str = ""  # the hash of the request as shown; an answer must quote it
    suggestions: tuple[str, ...] = ()  # what a decision model suggested in shadow, as recorded; never an answer


@dataclass(frozen=True)
class AuditEntry:
    at: datetime
    run_id: str
    source: str  # "journal" or a server name
    kind: str
    text: str


class ConnState(StrEnum):
    """Health of a server or a provider as the last check found it."""

    UNCHECKED = "unchecked"
    CONNECTED = "connected"
    ERROR = "error"
    DISABLED = "disabled"


class Transport(StrEnum):
    STDIO = "stdio"  # a process the harness launches (the only transport the harness speaks today)
    HTTP = "http"  # a remote MCP server over streamable HTTP; the harness has no HTTP transport yet (docs/linking.md)
    SSE = "sse"  # a remote MCP server over the older HTTP with server-sent events; same gap

    @property
    def remote(self) -> bool:
        return self is not Transport.STDIO


class ToolEffect(StrEnum):
    READ = "read"
    WRITE = "write"


class Confirm(StrEnum):
    """When a tool call needs the engineer's approval (the ``ToolDescriptor.confirm`` values of ADR-0038)."""

    NEVER = "never"
    APPROVED = "approved"
    OWNED = "owned"
    HOST_DIALOG = "host_dialog"


@dataclass(frozen=True)
class ServerTool:
    """One tool a server lists, with the declaration the profile gives it (ADR-0038 item 3)."""

    name: str
    description: str = ""
    effect: ToolEffect = ToolEffect.WRITE  # an undeclared tool is treated as a write (ADR-0038 item 6)
    confirm: Confirm = Confirm.APPROVED
    declared: bool = False
    refused: bool = False  # an escape hatch: never allowlisted, whatever the declaration says
    toolset: str = ""  # the group the server lists it under; empty when the server does not group its tools
    destructive: bool = False  # deletes or overwrites what cannot be read back (the server's own annotation)


# The stdio adapters a new section may name in v1, and the adapter each scanned program maps to. The linked
# gateway fills every other section field for these (see LinkedGateway.save_server); the demo only carries the name.
SERVER_ADAPTERS = ("etabs-mcp", "safe-mcp", "sap2000-mcp", "revit-mcp", "idea-statica-mcp", "generic-mcp")
PROGRAM_ADAPTERS = {
    "ETABS": "etabs-mcp",
    "SAFE": "safe-mcp",
    "SAP2000": "sap2000-mcp",
    "Revit": "revit-mcp",
    "IDEA StatiCa": "idea-statica-mcp",
    "AutoCAD": "generic-mcp",
}


@dataclass(frozen=True)
class ServerDraft:
    """What the engineer types to add or change a server. Secrets are not here: they go to ``set_server_secret``."""

    name: str
    transport: Transport
    command: str = ""
    args: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict)
    url: str = ""
    headers: dict[str, str] = field(default_factory=dict)  # plain request headers of a remote server, never secrets
    toolsets: tuple[str, ...] = ()
    program: str = ""  # the host program it drives, if any
    adapter: str = ""  # for a new section: the adapter to write; "" derives it from `program`
    keep_env: tuple[str, ...] = ()  # variables whose stored value is kept as it is (it was never shown)
    keep_args: bool = False  # the stored arguments are kept as they are (they were never revealed)
    args_shown: tuple[str, ...] = ()  # the arguments as revealed; an argument left as revealed keeps its stored value


@dataclass(frozen=True)
class ServerEntry:
    """A ``[servers.<name>]`` section as the interface shows it."""

    name: str
    transport: Transport
    adapter: str  # a dedicated CSI adapter, or "generic-mcp" for every other server (ADR-0038)
    command: str = ""
    args: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict)
    # names of values kept in the credential store, never their values: variables of a stdio server, request headers
    # (such as Authorization) of a remote one
    secret_env: tuple[str, ...] = ()
    url: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    toolsets: tuple[str, ...] = ()
    program: str = ""
    enabled: bool = True
    third_party: bool = False
    state: ConnState = ConnState.UNCHECKED
    version: str = ""
    checked_at: datetime | None = None
    error: str = ""
    tools: tuple[ServerTool, ...] = ()
    fingerprint: str = ""  # of the tool list the last test read
    pinned_fingerprint: str = ""  # what the profile pins; a run refuses a server whose fingerprint differs
    packaged_fingerprint: str = ""  # the packaged allowlist/profile fingerprint, for the Details comparison
    secrets_stored: tuple[str, ...] = ()  # secret_env names whose value is in the credential store (never the value)
    # every toolset the server offers with its tool count, enabled or not (empty when the server does not group tools)
    toolset_counts: tuple[tuple[str, int], ...] = ()
    catalog_commit: str = ""  # the server repository commit the toolset catalog comes from (demo data)
    test_note: str = ""  # why testing this server needs care, shown by its test button; "" when nothing is special
    # Names of variables that hold a value the interface does not show (it may be a credential), and whether some
    # arguments are hidden for the same reason; testable is false when the harness refuses to test the server.
    env_set: tuple[str, ...] = ()
    args_hidden: bool = False
    arg_count: int = 0  # how many arguments the section holds, when their values are not carried here
    testable: bool = True
    # Secrets, tool declarations and the pinned fingerprint are reviewed edits to the server's profile, not settings:
    # the page offers no control for them (the linked gateway; the demo keeps its own).
    reviewed_edits_only: bool = False
    # The engineer's own tool declarations in harness.toml (a generic-mcp section only, lane 18 D5):
    # shown on the card with their effect and confirm; empty for every other adapter.
    declared_tools: tuple[ServerTool, ...] = ()

    @property
    def drifted(self) -> bool:
        return bool(self.fingerprint and self.pinned_fingerprint and self.fingerprint != self.pinned_fingerprint)


@dataclass(frozen=True)
class ServerStatus:
    name: str
    version: str
    pinned: bool
    reachable: bool | None  # None when the server was not tested (see `detail`)
    detail: str = ""  # why it was not tested, or the failure seen; "" when the test answered


@dataclass(frozen=True)
class InstalledProgram:
    """An engineering program found on this computer."""

    program: str  # ETABS, SAFE, SAP2000, Revit, AutoCAD, IDEA StatiCa
    version: str
    path: str
    source: str  # "this computer" (read from the system) or "demo"
    server: str = ""  # the MCP server that drives it, "" when none does
    server_state: ConnState = ConnState.UNCHECKED
    tested_live: bool = False  # ADR-0019: a version is supported only with a live acceptance record


class ProviderKind(StrEnum):
    """The API style a provider speaks. The provider itself is free: any base address, key and model."""

    OPENAI_COMPATIBLE = "openai-compatible"  # chat completions: OpenAI, OpenRouter, a local server, any such endpoint
    ANTHROPIC_COMPATIBLE = "anthropic-compatible"  # the Messages API style: Anthropic or any endpoint that speaks it
    TYPESAFE = "typesafe"  # the Jev decision model through the TypeSafe API


class ProviderRole(StrEnum):
    """The two provider interfaces of ADR-0012: the decision model (tier 2) and the language model (tier 3)."""

    DECISION = "decision"
    LLM = "llm"


ROLE_KINDS: dict[ProviderRole, tuple[ProviderKind, ...]] = {
    ProviderRole.DECISION: (ProviderKind.OPENAI_COMPATIBLE, ProviderKind.ANTHROPIC_COMPATIBLE, ProviderKind.TYPESAFE),
    ProviderRole.LLM: (ProviderKind.OPENAI_COMPATIBLE, ProviderKind.ANTHROPIC_COMPATIBLE),
}

# The one synthetic request a provider test sends, in the provider's API style (spec 0009 AC47 for the first)
TEST_REQUESTS: dict[ProviderKind, str] = {
    ProviderKind.OPENAI_COMPATIBLE: "POST {base}/chat/completions",
    ProviderKind.ANTHROPIC_COMPATIBLE: "POST {base}/messages",
    ProviderKind.TYPESAFE: "the TypeSafe decision call",
}


@dataclass(frozen=True)
class ProviderDraft:
    """A provider as typed by the engineer. Software settings only; the key goes to ``set_key``."""

    name: str
    kind: ProviderKind
    base_url: str
    model: str
    model_version: str
    request_timeout_ms: int | None = None  # spec 0009 section 4.2: required, no default
    max_output_tokens: int | None = None  # required for a language model, no default
    local: bool = False
    reasoning_effort: str | None = None  # the language model's thinking/reasoning level; None sends nothing new


@dataclass(frozen=True)
class ProviderView:
    name: str
    base_url: str
    model: str
    key_stored: bool
    kind: ProviderKind = ProviderKind.OPENAI_COMPATIBLE
    model_version: str = ""
    request_timeout_ms: int | None = None
    max_output_tokens: int | None = None
    local: bool = False
    state: ConnState = ConnState.UNCHECKED
    error: str = ""  # a ProviderErrorCode value (spec 0009 section 4.3), never a remote text
    latency_ms: int | None = None
    checked_at: datetime | None = None
    reasoning_effort: str | None = None  # the language model's level, when the saved section names one


@dataclass(frozen=True)
class ProviderPreset:
    """A ready-made provider (lane 18 P1): base URL, API style, timeout and level reporting are prefilled;
    only the key and the model choice are the engineer's. `style` is "anthropic" or "openai"."""

    name: str
    display_name: str
    style: str
    base_url: str
    request_timeout_ms: int  # unit: ms
    levels_reported: bool  # whether the provider's listing reports reasoning levels per model


@dataclass(frozen=True)
class ModelOption:
    """One model a provider's listing endpoint reported for the stored key."""

    id: str
    display_name: str
    created: str = ""
    levels: tuple[str, ...] = ()
    levels_reported: bool = False  # False: `levels` are the provider's documented levels, which it may refuse
    max_output_tokens: int | None = None
    recommended: bool = False  # only when the endpoint itself marks the model; nothing is preselected otherwise


@dataclass(frozen=True)
class Evaluation:
    """Latest evaluation of a decision point (12 section 6)."""

    cases: int
    agreement: float | None
    eligible: bool
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class PointPolicy:
    """The ``DecisionPolicy`` of one decision point (spec 0005 section 4.3) and its shadow release."""

    point: str
    title: str
    workflow: str
    model: bool = True
    llm: bool = False
    min_confidence: float = 0.85  # spec 0005 AC6, 12 section 3; bounds [0.85, 1.0]
    timeout_ms_model: int = 1500  # 12 section 3
    timeout_ms_llm: int = 20000  # 12 section 3
    require_engineer: bool = False
    released: str = ""  # the owner's written record when the point left shadow mode; "" while in shadow
    evaluation: Evaluation | None = None
    title_ar: str = ""  # the point's Arabic title (the harness's `runs.point_title`); "" when none is written

    @property
    def shadow(self) -> bool:
        return not self.released

    def shown_title(self, lang: str) -> str:
        """The title in the screen's language: the Arabic one when it is written, else the declared one."""
        return self.title_ar if lang == "ar" and self.title_ar else self.title


@dataclass(frozen=True)
class DecisionsView:
    decision_provider: str  # the provider serving tier 2, "" when none
    llm_provider: str  # the provider serving tier 3, "" when none
    local_only: bool
    phase: int  # 1: rules and the engineer decide, tiers 2 and 3 are not run (ADR-0025)
    points: tuple[PointPolicy, ...]


@dataclass(frozen=True)
class Profile:
    """The engineer who answers on this computer; the name signs approvals, inputs and sign-offs."""

    name: str = ""
    role: str = ""


@dataclass(frozen=True)
class SetupState:
    """What the first-run guide checks: a provider that passed its test, a program found, a server connected."""

    provider_ok: bool
    programs_found: bool
    server_ok: bool
    done: bool  # the engineer finished or skipped the guide


@dataclass(frozen=True)
class DoctorRow:
    area: str  # "workspace", "server", "provider", "program", "decisions", "skills"
    name: str
    state: str  # ok, warn, error, idle
    detail: str = ""


class NoticeKind(StrEnum):
    """What a notification is about. Each kind can be turned off for desktop alerts; the list keeps them all."""

    APPROVAL = "approval"
    INPUT = "input"
    SIGN_OFF = "sign_off"
    RECONCILE = "reconcile"
    RUN_FAILED = "run_failed"
    RUN_DONE = "run_done"
    SERVER_ERROR = "server_error"
    BUDGET = "budget"  # model spend in the budget period reached the warning share of the limit


@dataclass(frozen=True)
class Notice:
    """One notification: what happened, to which run or server (``subject``), and the page that answers it."""

    notice_id: str
    kind: NoticeKind
    at: datetime
    subject: str
    link: str
    read: bool = False
    run_id: str = ""  # the run the notice belongs to, "" for a server or the spending
    run_title: str = ""  # that run's title as the gateway gives it
    run_title_en: str = ""  # that run's workflow title in English; "" pulls nothing but the Arabic from ``run_title``
    run_title_ar: str = ""  # that run's workflow title in Arabic; "" when none was given


@dataclass(frozen=True)
class NotifyPrefs:
    """Whether new notifications also show as desktop alerts, and for which kinds."""

    desktop: bool = False
    kinds: frozenset[NoticeKind] = frozenset(NoticeKind)


@dataclass(frozen=True)
class SettingsView:
    workspace: str
    config_path: str
    engine_version: str
    default_mode: PermissionMode
    language: str
    servers: tuple[ServerStatus, ...]
    providers: tuple[ProviderView, ...]
    recent_workspaces: tuple[str, ...] = ()
    default_mode_raw: str = ""  # the harness default name the interface cannot offer; "" when it can show the default


class LinkState(StrEnum):
    """Whether the interface can reach the harness process."""

    CONNECTED = "connected"
    DISCONNECTED = "disconnected"


@dataclass(frozen=True)
class ConnectionView:
    state: LinkState
    since: datetime | None = None  # when the state last changed
    detail: str = ""  # why it is disconnected, in the harness's words
    offline: bool = False  # the engineer chose to work without the internet: only local providers and servers


SETUP_KEYS = ("workflow", "model_file", "second_model_file", "from_run", "basis", "mode")  # asked in this order
WORKFLOW_SETUP_KEYS: Mapping[str, tuple[str, ...]] = {"column_revit_update": ("second_model_file", "from_run")}
"""The setup keys a workflow asks beyond workflow, model file, basis and mode: the Revit update's Revit file and the
accepted column design run it applies (`inputs` of `start_run`)."""
SUGGESTION_SOURCES = ("last run", "template", "project folder", "model", "default")


@dataclass(frozen=True)
class Suggestion:
    """One answer offered for a setup question, with where it comes from; never an invented value."""

    value: str
    label: str
    source: str  # one of SUGGESTION_SOURCES


@dataclass(frozen=True)
class SetupQuestion:
    """One thing a run still needs, asked in the conversation with its suggested answers."""

    key: str  # one of SETUP_KEYS
    prompt: str  # the question's own words when a model wrote it; "" for the app's fixed wording of the key
    suggestions: tuple[Suggestion, ...] = ()
    answer: str = ""


@dataclass(frozen=True)
class RunProposal:
    """What a message asks for, and what is still unknown before the run can start (the conversation's next turn).

    A basis answer "last" means the last run's values, "template" the template's defaults."""

    understood: str  # one line saying what was understood; "" on the fixed path
    workflow_id: str  # "" while unknown
    template_id: str
    questions: tuple[SetupQuestion, ...]  # only what is still unknown, in SETUP_KEYS order
    by_model: bool  # False: the app's fixed questions, without a language model
    model_note: str = ""  # why no model read the message, e.g. no language-model provider
    settled: dict[str, str] = field(default_factory=dict)  # the setup answers already settled (by the engineer,
    # the model or a default), keyed by setup key; questions holds only the keys missing here


@dataclass(frozen=True)
class LastRun:
    """This project's last run settings, offered as 'same as last time'."""

    run_id: str
    workflow_id: str
    template_id: str
    model_file: str
    mode: PermissionMode | None
    basis: Mapping[str, str]
    ended_at: datetime | None = None


@dataclass(frozen=True)
class AgentReply:
    """The app's reply to one message, always in this order (owner's order of 2026-12-17): what it understood and
    did, the result with numbers and units, the sources of every engineering value, what needs the engineer, what it
    wrote and where (inside <project>/.eng unless he asked), and the next step it proposes. ``proposal`` is set when
    the message asks for a run of a shipped workflow; ``unread`` names anything not read in full."""

    understood: str
    result: str = ""
    sources: tuple[str, ...] = ()
    needs: tuple[str, ...] = ()
    wrote: tuple[str, ...] = ()
    next_step: str = ""
    proposal: RunProposal | None = None
    unread: tuple[str, ...] = ()
    read: tuple[str, ...] = ()  # each file it read and at which level (index, summary, part, full), one line each
    compacted: int = 0  # earlier turns the project memory now holds as one line each (facts and decisions exact)
    to_open: tuple[str, ...] = ()  # model files the agent asked to read: the thread offers to open each, one click


@dataclass(frozen=True)
class Capabilities:
    """Which server controls the gateway can honour; the screens offer only these."""

    check_all_servers: bool
    enable_servers: bool
    remote_servers: bool
    usage_recorded: bool = True  # False when the gateway records no model token counts (the harness, lane 7)
    decision_wire_built: bool = True  # linked: True only when the chosen decision provider is OpenAI-compatible


@dataclass(frozen=True)
class Component:
    """One part of the platform with the version this interface knows of."""

    name: str
    version: str
    commit: str = ""


@dataclass(frozen=True)
class AboutView:
    app_version: str
    engine_version: str
    config_path: str
    data_folder: str  # where runs, logs and the journal live
    log_folder: str
    components: tuple[Component, ...] = ()
    update_note: str = ""  # how this copy gets updates; no automatic check (doc 14: no network unless asked)


class GatewayError(Exception):
    """A refused action, with a message the screen can show as is."""


class ProviderRefusedError(GatewayError):
    """A provider refused, carrying its fixed code (a ProviderErrorCode value, or ``no_key``).

    ``str()`` stays a plain English sentence for logs; the screen shows the code's Arabic words and what to do.
    """

    def __init__(self, code: str, message: str | None = None) -> None:
        self.code = code
        super().__init__(message or f"the provider refused ({code})")


class HarnessGateway(Protocol):
    """Everything the screens need from the harness. Implementations must not block the event loop for long."""

    # reads
    def workspace(self) -> str: ...
    def workspace_fallback_reason(self) -> str: ...  # "" unless this project's runs live in the app data folder
    def workflows(self) -> Sequence[WorkflowOption]: ...
    def runs(self) -> Sequence[RunSummary]: ...
    def run(self, run_id: str) -> RunDetail | None: ...
    def approval(self, request_id: str) -> ApprovalView | None: ...
    def input_request(self, request_id: str) -> InputRequestView | None: ...
    def audit(self, run_id: str | None = None) -> Sequence[AuditEntry]: ...
    def settings(self) -> SettingsView: ...
    def design_basis(self, workflow_id: str, template_id: str) -> Sequence[BasisSection]: ...
    def report_html(self, run_id: str, lang: str = "") -> str: ...  # lang: the screen's; Arabic wording when ar
    def previews(self, run_id: str | None = None) -> Sequence[PreviewSummary]: ...
    def preview(self, preview_id: str) -> Preview | None: ...

    # run setup and control (doc 14 section 4)
    def start_run(
        self,
        workflow_id: str,
        template_id: str,
        model_file: str,
        mode: PermissionMode,
        basis: dict[str, str],
        confirmed: Sequence[str],
        inputs: Mapping[str, str] | None = None,
    ) -> str: ...
    # the conversation: what a message asks for, and this project's last run settings
    def propose_run(self, text: str, answers: Mapping[str, str]) -> RunProposal: ...
    def last_run(self, workflow_id: str = "") -> LastRun | None: ...
    # the agent's turn (lane 22); open_models: the model files the engineer chose to open for this turn
    def converse(self, conversation_id: str, text: str, open_models: Sequence[str] = ()) -> AgentReply: ...
    # a draft of .eng/drafts put into the project folder as `target`, on the engineer's own action; the path written
    def deliver(self, draft_name: str, target: str) -> str: ...
    def project_memory(self) -> MemoryView: ...
    def correct_fact(self, old: str, new: str) -> None: ...  # his new words; the old fact is kept as superseded
    def forget_fact(self, text: str) -> None: ...  # marked forgotten, never deleted
    # a run's reply in the thread, worded through the harness's checked reply (the model with a provider, else
    # fixed sentences); every number from the run's stored results
    def run_summary(self, run_id: str, lang: str = "") -> AgentReply: ...  # lang: the interface's, else the thread's
    def start_refusal(
        self,
        workflow_id: str,
        template_id: str,
        model_file: str,
        mode: PermissionMode,
        basis: dict[str, str],
        confirmed: Sequence[str],
        inputs: Mapping[str, str] | None = None,
    ) -> str: ...  # "" when start_run would accept these, else its refusal in words; starts nothing
    def run_modes(self) -> tuple[PermissionMode, ...]: ...  # the run modes start_run accepts; setup offers only these
    def stop_modes(self) -> tuple[StopMode, ...]: ...  # what request_stop supports; the screen offers only these
    def request_stop(self, run_id: str, mode: StopMode) -> None: ...
    def resume(self, run_id: str) -> None: ...
    def retry_step(self, run_id: str, step_id: str) -> None: ...
    def take_over(self, run_id: str, step_id: str) -> None: ...

    # answers from the engineer
    def answer_approval(
        self, request_id: str, *, shown_sha256: str, approve: bool, reason: str, engineer: str
    ) -> None: ...
    def answer_input(
        self, request_id: str, values: dict[str, str], engineer: str, *, shown_sha256: str
    ) -> None: ...  # shown_sha256: the hash of the request as the ask card showed it
    def attach_file(self, request_id: str, field: str, name: str, data: bytes) -> None: ...  # into the run folder
    def answer_reconcile(self, run_id: str, step_id: str, *, applied: bool, engineer: str) -> None: ...
    def sign_off(
        self, run_id: str, engineer: str, exceptions: dict[str, str], *, shown_sha256: str
    ) -> None: ...  # shown_sha256: RunDetail.sign_off_sha256 as the sign-off page showed it

    # settings
    def set_default_mode(self, mode: PermissionMode) -> None: ...
    def open_workspace(self, path: str) -> None: ...
    def profile(self) -> Profile: ...
    def save_profile(self, name: str, role: str) -> None: ...
    def setup_state(self) -> SetupState: ...
    def finish_setup(self) -> None: ...
    def doctor(self) -> Sequence[DoctorRow]: ...

    # MCP servers (connectors)
    def servers(self) -> Sequence[ServerEntry]: ...
    def server(self, name: str) -> ServerEntry | None: ...
    def save_server(self, draft: ServerDraft, *, new: bool) -> None: ...
    def remove_server(self, name: str) -> None: ...
    def reveal_server_args(self, name: str) -> tuple[str, ...]: ...  # on request only; held by the open editor
    def set_server_enabled(self, name: str, enabled: bool) -> None: ...
    def set_server_secret(self, name: str, variable: str, value: str) -> None: ...
    def delete_server_secret(self, name: str, variable: str) -> None: ...
    def test_server(self, name: str) -> ServerEntry: ...
    def declare_tool(self, name: str, tool: str, effect: ToolEffect, confirm: Confirm) -> None: ...
    def set_server_toolsets(self, name: str, toolsets: Sequence[str]) -> None: ...  # core stays on
    def pin_fingerprint(self, name: str) -> None: ...
    def check_servers(self) -> Sequence[ServerStatus]: ...

    # engineering programs on this computer
    def programs(self) -> Sequence[InstalledProgram]: ...
    def scan_programs(self) -> Sequence[InstalledProgram]: ...

    # notifications
    def notices(self) -> Sequence[Notice]: ...
    def mark_read(self, notice_id: str | None = None) -> None: ...  # None marks every notification read
    def notify_prefs(self) -> NotifyPrefs: ...
    def set_notify_prefs(self, prefs: NotifyPrefs) -> None: ...

    # model providers
    def providers(self) -> Sequence[ProviderView]: ...
    def save_provider(self, draft: ProviderDraft, *, new: bool) -> None: ...
    def remove_provider(self, name: str) -> None: ...
    def set_key(self, provider: str, key: str) -> None: ...
    def delete_key(self, provider: str) -> None: ...
    def test_provider(self, name: str) -> ProviderView: ...
    def provider_presets(self) -> Sequence[ProviderPreset]: ...
    def list_provider_models(self, name: str, refresh: bool = False) -> Sequence[ModelOption]: ...

    # decision models (ADR-0012, spec 0005, spec 0009)
    def decisions(self) -> DecisionsView: ...
    def assign_role(self, role: ProviderRole, provider: str) -> None: ...
    def set_local_only(self, local_only: bool) -> None: ...
    def set_point_policy(self, policy: PointPolicy) -> None: ...
    def release_point(self, point: str, record: str) -> None: ...
    def return_to_shadow(self, point: str) -> None: ...

    # engineering of a run: changes, results, checks and their calculations, programs, revisions, the agent's work
    def run_engineering(self, run_id: str) -> RunEngineering: ...
    def restore_revision(self, run_id: str, revision: int, engineer: str) -> None: ...  # D-2: the engineer's decision

    # model usage and cost: tokens per call, priced by the engineer's own prices
    def usage(self, since: datetime | None = None, run_id: str | None = None) -> Sequence[UsageRecord]: ...
    def prices(self) -> Sequence[Price]: ...
    def set_price(self, price: Price) -> None: ...
    def clear_price(self, provider: str) -> None: ...
    def budget(self) -> Budget: ...
    def set_budget(self, budget: Budget) -> None: ...
    def period_start(self, period: BudgetPeriod) -> datetime: ...  # the window ending now, by the gateway's clock

    # the agent team: the leader is the language model role's provider; executors do the sub-tasks
    def team(self) -> TeamView: ...
    def set_team(self, preset: TeamPreset, executors: Sequence[str], *, review: bool) -> None: ...

    # skills (docs/linking.md item 19): read in place, never installed by the interface
    def skills(self) -> Sequence[SkillView]: ...
    def skill(self, name: str) -> SkillView | None: ...
    def skill_file(self, name: str, path: str) -> str: ...
    def add_skill(self, kind: SkillSourceKind, location: str, data: bytes | None = None) -> Sequence[SkillView]: ...
    def set_skill_enabled(self, name: str, enabled: bool) -> None: ...
    def set_skill_links(self, name: str, workflows: Sequence[str], roles: Sequence[SkillRole]) -> None: ...
    def remove_skill(self, name: str) -> None: ...
    def validate_skill(self, name: str) -> SkillView: ...
    def validate_skills(self) -> Sequence[SkillView]: ...
    def skill_loads(self, run_id: str | None = None, skill: str | None = None) -> Sequence[SkillLoad]: ...

    # ---- projects (doc 14 section 2: the active workspace) -----------------------------------------------------------
    def projects(self) -> Sequence[ProjectView]: ...  # recently opened first
    def project(self, project_id: str) -> ProjectView | None: ...
    def active_project(self) -> ProjectView | None: ...
    def create_project(self, name: str, folder: str) -> str: ...  # opens it
    def open_project(self, project_id: str) -> None: ...
    def link_project_file(self, project_id: str, path: str) -> None: ...  # the file stays where it is
    def add_project_file(self, project_id: str, name: str, data: bytes) -> ProjectFile: ...  # copied into the folder
    def unlink_project_file(self, project_id: str, path: str) -> None: ...  # the file stays on disk
    def forget_project(self, project_id: str) -> None: ...  # off the list; the folder stays

    def capabilities(self) -> Capabilities: ...

    # ---- the link to the harness, settings files and this copy -------------------------------------------------------
    def connection(self) -> ConnectionView: ...
    def reconnect(self) -> ConnectionView: ...
    def set_offline(self, offline: bool) -> None: ...
    def export_settings(self) -> dict[str, object]: ...  # never a secret value or a key
    def import_settings(self, data: dict[str, object]) -> Sequence[str]: ...  # what it changed, one line each
    def about(self) -> AboutView: ...
