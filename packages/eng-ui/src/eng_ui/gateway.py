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

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Protocol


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
    template_id: str
    title: str
    server: str
    note: str = ""


@dataclass(frozen=True)
class RunSummary:
    run_id: str
    workflow_id: str
    title: str
    state: RunState
    started_at: datetime
    model_file: str
    pending: int = 0  # approvals, inputs and sign-offs waiting on the engineer


@dataclass(frozen=True)
class StepView:
    step_id: str
    title: str
    state: StepState
    tier: DecisionTier | None = None
    seconds: float | None = None
    detail: str = ""
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class RunDetail:
    summary: RunSummary
    steps: tuple[StepView, ...]
    mode: PermissionMode
    approvals: tuple[str, ...] = ()  # request ids of open approvals
    inputs: tuple[str, ...] = ()  # request ids of open input requests
    awaiting_sign_off: bool = False


@dataclass(frozen=True)
class ChangeRow:
    element: str
    kind: str
    field: str
    before: str
    after: str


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


@dataclass(frozen=True)
class InputField:
    name: str
    label: str
    unit: str = ""
    choices: tuple[str, ...] = ()
    minimum: float | None = None
    maximum: float | None = None
    required: bool = True


@dataclass(frozen=True)
class InputRequestView:
    request_id: str
    run_id: str
    title: str
    reason: str
    fields: tuple[InputField, ...]


@dataclass(frozen=True)
class AuditEntry:
    at: datetime
    run_id: str
    source: str  # "journal" or a server name
    kind: str
    text: str


@dataclass(frozen=True)
class ServerStatus:
    name: str
    version: str
    pinned: bool
    reachable: bool | None  # None until doctor runs


@dataclass(frozen=True)
class ProviderView:
    name: str
    base_url: str
    model: str
    key_stored: bool


@dataclass(frozen=True)
class SettingsView:
    workspace: str
    config_path: str
    engine_version: str
    default_mode: PermissionMode
    language: str
    servers: tuple[ServerStatus, ...]
    providers: tuple[ProviderView, ...]
    decision_policy: dict[str, DecisionTier]


class GatewayError(Exception):
    """A refused action, with a message the screen can show as is."""


class HarnessGateway(Protocol):
    """Everything the screens need from the harness. Implementations must not block the event loop for long."""

    # reads
    def workspace(self) -> str: ...
    def workflows(self) -> Sequence[WorkflowOption]: ...
    def runs(self) -> Sequence[RunSummary]: ...
    def run(self, run_id: str) -> RunDetail | None: ...
    def approval(self, request_id: str) -> ApprovalView | None: ...
    def input_request(self, request_id: str) -> InputRequestView | None: ...
    def audit(self, run_id: str | None = None) -> Sequence[AuditEntry]: ...
    def settings(self) -> SettingsView: ...

    # run setup and control (doc 14 section 4)
    def start_run(self, template_id: str, model_file: str, mode: PermissionMode) -> str: ...
    def request_stop(self, run_id: str, mode: StopMode) -> None: ...
    def resume(self, run_id: str) -> None: ...
    def retry_step(self, run_id: str, step_id: str) -> None: ...
    def take_over(self, run_id: str, step_id: str) -> None: ...

    # answers from the engineer
    def answer_approval(
        self, request_id: str, *, shown_sha256: str, approve: bool, reason: str, engineer: str
    ) -> None: ...
    def answer_input(self, request_id: str, values: dict[str, str], engineer: str) -> None: ...
    def sign_off(self, run_id: str, engineer: str) -> None: ...
