"""Demo implementation of ``HarnessGateway``, used until the interface is linked to the harness.

Every value here is a placeholder marked as demo. None is an engineering value: element names and values read
``demo-…`` on purpose, so a screenshot can never pass for a real result (P1).
"""

from __future__ import annotations

import hashlib
import itertools
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from eng_ui.gateway import (
    ApprovalView,
    AuditEntry,
    ChangeRow,
    DecisionTier,
    GatewayError,
    InputField,
    InputRequestView,
    PermissionMode,
    ProviderView,
    RunDetail,
    RunState,
    RunSummary,
    ServerStatus,
    SettingsView,
    StepState,
    StepView,
    StopMode,
    WorkflowOption,
)

_WORKFLOWS = (
    WorkflowOption("model_edit_cycle", "blank@0.1.0", "Model edit cycle", "etabs-mcp"),
    WorkflowOption(
        "isolated_footing_design",
        "blank@0.1.0",
        "Isolated footing design",
        "etabs-mcp",
        note="The SAFE stage needs two servers in one run, not wired yet.",
    ),
    WorkflowOption("column_design", "blank@0.1.0", "Column design", "etabs-mcp"),
)

_STEP_TITLES = ("Read model", "Plan changes", "Dry run", "Approval", "Apply", "Read back", "Report")


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


class DemoGateway:
    """In-memory gateway with a waiting, a failed and a finished run. Actions change the in-memory state only."""

    def __init__(self, now: datetime | None = None) -> None:
        self._now = now or datetime(2026, 12, 16, 9, 0, tzinfo=UTC)
        self._ids = itertools.count(4)
        self._details: dict[str, RunDetail] = {}
        self._approvals: dict[str, ApprovalView] = {}
        self._inputs: dict[str, InputRequestView] = {}
        self._audit: list[AuditEntry] = []
        self._seed()

    # ---- seed -------------------------------------------------------------------------------------------------------
    def _seed(self) -> None:
        waiting = RunSummary(
            "run-demo-1",
            "model_edit_cycle",
            "Model edit cycle (demo)",
            RunState.WAITING,
            self._now - timedelta(minutes=12),
            "demo-model.EDB",
            pending=2,
        )
        steps = tuple(
            StepView(
                f"s{i}", title, state, tier, seconds, warnings=("demo: a warning from the dry run",) if i == 3 else ()
            )
            for i, (title, state, tier, seconds) in enumerate(
                (
                    ("Read model", StepState.DONE, DecisionTier.RULE, 4.0),
                    ("Plan changes", StepState.DONE, DecisionTier.RULE, 1.0),
                    ("Dry run", StepState.DONE, DecisionTier.RULE, 6.0),
                    ("Approval", StepState.WAITING, DecisionTier.ENGINEER, None),
                    ("Apply", StepState.PENDING, None, None),
                    ("Read back", StepState.PENDING, None, None),
                    ("Report", StepState.PENDING, None, None),
                ),
                start=1,
            )
        )
        self._details[waiting.run_id] = RunDetail(
            waiting, steps, PermissionMode.TRIAL, approvals=("apr-demo-1",), inputs=("inp-demo-1",)
        )
        changes = tuple(
            ChangeRow(f"demo-element-{n}", "frame section", "section", f"demo-a{n}", f"demo-b{n}") for n in range(1, 5)
        )
        self._approvals["apr-demo-1"] = ApprovalView(
            "apr-demo-1",
            "run-demo-1",
            "Apply 4 demo changes",
            _sha("apr-demo-1:v1"),
            "demo-model.EDB @ demo-rev",
            changes,
            counts={"frame section": 4},
            sheets=("demo-story-1", "demo-story-2"),
        )
        self._inputs["inp-demo-1"] = InputRequestView(
            "inp-demo-1",
            "run-demo-1",
            "Engineer input (demo)",
            "The design basis does not name this value.",
            (
                InputField("demo_value", "Demo value", unit="demo-unit", minimum=0.0),
                InputField("demo_choice", "Demo choice", choices=("demo-option-a", "demo-option-b")),
            ),
        )
        done = RunSummary(
            "run-demo-2",
            "column_design",
            "Column design (demo)",
            RunState.DONE,
            self._now - timedelta(days=1),
            "demo-model.EDB",
        )
        self._details[done.run_id] = RunDetail(
            done,
            tuple(StepView(f"s{i}", t, StepState.DONE, DecisionTier.RULE, 2.0) for i, t in enumerate(_STEP_TITLES, 1)),
            PermissionMode.TRIAL,
        )
        failed = RunSummary(
            "run-demo-3",
            "isolated_footing_design",
            "Isolated footing design (demo)",
            RunState.FAILED,
            self._now - timedelta(hours=2),
            "demo-model.FDB",
        )
        self._details[failed.run_id] = RunDetail(
            failed,
            (
                StepView("s1", "Read model", StepState.DONE, DecisionTier.RULE, 3.0),
                StepView(
                    "s2", "Read reactions", StepState.FAILED, DecisionTier.RULE, 1.0, "demo: the host did not answer"
                ),
                *(StepView(f"s{i}", t, StepState.PENDING) for i, t in enumerate(_STEP_TITLES[2:], 3)),
            ),
            PermissionMode.DRY_RUN,
        )
        self._log("run-demo-3", "journal", "event", "step s2 failed", self._now - timedelta(hours=2))
        for minutes, text in (
            (12, "run started"),
            (11, "read model"),
            (8, "dry run: 4 changes"),
            (7, "approval requested apr-demo-1"),
            (7, "input requested inp-demo-1"),
        ):
            self._log("run-demo-1", "journal", "event", text, self._now - timedelta(minutes=minutes))
        self._log("run-demo-1", "etabs-mcp", "audit", "tool call: demo_read", self._now - timedelta(minutes=11))

    def _log(self, run_id: str, source: str, kind: str, text: str, at: datetime | None = None) -> None:
        self._audit.append(AuditEntry(at or self._now, run_id, source, kind, text))

    def _detail(self, run_id: str) -> RunDetail:
        detail = self._details.get(run_id)
        if detail is None:
            raise GatewayError(f"no run {run_id}")
        return detail

    def _set_state(self, run_id: str, state: RunState) -> None:
        d = self._detail(run_id)
        self._details[run_id] = replace(d, summary=replace(d.summary, state=state))

    def _refresh_pending(self, run_id: str) -> None:
        d = self._detail(run_id)
        pending = len(d.approvals) + len(d.inputs) + int(d.awaiting_sign_off)
        state = (
            RunState.WAITING
            if pending
            else (RunState.RUNNING if d.summary.state is RunState.WAITING else d.summary.state)
        )
        self._details[run_id] = replace(d, summary=replace(d.summary, pending=pending, state=state))

    # ---- reads ------------------------------------------------------------------------------------------------------
    def workspace(self) -> str:
        return "demo-workspace"

    def workflows(self) -> Sequence[WorkflowOption]:
        return _WORKFLOWS

    def runs(self) -> Sequence[RunSummary]:
        return sorted((d.summary for d in self._details.values()), key=lambda s: s.started_at, reverse=True)

    def run(self, run_id: str) -> RunDetail | None:
        return self._details.get(run_id)

    def approval(self, request_id: str) -> ApprovalView | None:
        return self._approvals.get(request_id)

    def input_request(self, request_id: str) -> InputRequestView | None:
        return self._inputs.get(request_id)

    def audit(self, run_id: str | None = None) -> Sequence[AuditEntry]:
        rows = [e for e in self._audit if run_id is None or e.run_id == run_id]
        return sorted(rows, key=lambda e: e.at)

    def settings(self) -> SettingsView:
        return SettingsView(
            workspace="demo-workspace",
            config_path="demo-workspace/harness.toml",
            engine_version="demo",
            default_mode=PermissionMode.TRIAL,
            language="ar",
            servers=(
                ServerStatus("etabs-mcp", "demo", pinned=True, reachable=None),
                ServerStatus("safe-mcp", "demo", pinned=True, reachable=None),
            ),
            providers=(ProviderView("demo-provider", "https://example.invalid/v1", "demo-model", key_stored=False),),
            decision_policy={"approval": DecisionTier.ENGINEER, "plan": DecisionTier.RULE},
        )

    # ---- control ----------------------------------------------------------------------------------------------------
    def start_run(self, template_id: str, model_file: str, mode: PermissionMode) -> str:
        workflow = next((w for w in _WORKFLOWS if w.template_id == template_id), None)
        if workflow is None:
            raise GatewayError(f"no template {template_id}")
        if not model_file.strip():
            raise GatewayError("choose a model file")
        run_id = f"run-demo-{next(self._ids)}"
        summary = RunSummary(
            run_id, workflow.workflow_id, f"{workflow.title} (demo)", RunState.RUNNING, self._now, model_file.strip()
        )
        steps = tuple(
            StepView(f"s{i}", t, StepState.RUNNING if i == 1 else StepState.PENDING)
            for i, t in enumerate(_STEP_TITLES, 1)
        )
        self._details[run_id] = RunDetail(summary, steps, mode)
        self._log(run_id, "journal", "event", "run started")
        return run_id

    def request_stop(self, run_id: str, mode: StopMode) -> None:
        d = self._detail(run_id)
        if d.summary.state in (RunState.DONE, RunState.CANCELLED):
            raise GatewayError("the run has ended")
        self._set_state(run_id, RunState.PAUSED if mode is StopMode.PAUSE else RunState.CANCELLED)
        self._log(run_id, "journal", "control", f"stop requested: {mode.value}")

    def resume(self, run_id: str) -> None:
        if self._detail(run_id).summary.state is not RunState.PAUSED:
            raise GatewayError("only a paused run resumes")
        self._set_state(run_id, RunState.RUNNING)
        self._refresh_pending(run_id)
        self._log(run_id, "journal", "control", "resumed")

    def retry_step(self, run_id: str, step_id: str) -> None:
        d = self._detail(run_id)
        step = next((s for s in d.steps if s.step_id == step_id), None)
        if step is None or step.state is not StepState.FAILED:
            raise GatewayError("only a failed step can be retried")
        steps = tuple(replace(s, state=StepState.RUNNING) if s.step_id == step_id else s for s in d.steps)
        self._details[run_id] = replace(d, steps=steps, summary=replace(d.summary, state=RunState.RUNNING))
        self._log(run_id, "journal", "control", f"retry {step_id}")

    def take_over(self, run_id: str, step_id: str) -> None:
        d = self._detail(run_id)
        steps = tuple(replace(s, tier=DecisionTier.ENGINEER) if s.step_id == step_id else s for s in d.steps)
        self._details[run_id] = replace(d, steps=steps)
        self._log(run_id, "journal", "control", f"engineer took over {step_id}")

    # ---- answers ----------------------------------------------------------------------------------------------------
    def answer_approval(self, request_id: str, *, shown_sha256: str, approve: bool, reason: str, engineer: str) -> None:
        view = self._approvals.get(request_id)
        if view is None:
            raise GatewayError(f"no approval {request_id}")
        if shown_sha256 != view.shown_sha256:
            raise GatewayError("what you saw has changed; reload before answering")
        if not engineer.strip():
            raise GatewayError("enter your name")
        if not approve and not reason.strip():
            raise GatewayError("a rejection needs a reason")
        del self._approvals[request_id]
        d = self._detail(view.run_id)
        self._details[view.run_id] = replace(
            d, approvals=tuple(a for a in d.approvals if a != request_id), awaiting_sign_off=approve
        )
        self._refresh_pending(view.run_id)
        self._log(
            view.run_id,
            "journal",
            "answer",
            f"{'approved' if approve else 'rejected'} {request_id} by {engineer.strip()}",
        )

    def answer_input(self, request_id: str, values: dict[str, str], engineer: str) -> None:
        view = self._inputs.get(request_id)
        if view is None:
            raise GatewayError(f"no input request {request_id}")
        for f in view.fields:
            raw = values.get(f.name, "").strip()
            if f.required and not raw:
                raise GatewayError(f"{f.label}: required")
            if f.choices and raw and raw not in f.choices:
                raise GatewayError(f"{f.label}: not one of the choices")
            if not f.choices and raw:
                try:
                    number = float(raw)
                except ValueError as exc:
                    raise GatewayError(f"{f.label}: enter a number") from exc
                if f.minimum is not None and number < f.minimum:
                    raise GatewayError(f"{f.label}: below the minimum")
                if f.maximum is not None and number > f.maximum:
                    raise GatewayError(f"{f.label}: above the maximum")
        if not engineer.strip():
            raise GatewayError("enter your name")
        del self._inputs[request_id]
        d = self._detail(view.run_id)
        self._details[view.run_id] = replace(d, inputs=tuple(i for i in d.inputs if i != request_id))
        self._refresh_pending(view.run_id)
        self._log(view.run_id, "journal", "answer", f"input {request_id} by {engineer.strip()}")

    def sign_off(self, run_id: str, engineer: str) -> None:
        d = self._detail(run_id)
        if not d.awaiting_sign_off:
            raise GatewayError("nothing to sign off")
        if not engineer.strip():
            raise GatewayError("enter your name")
        self._details[run_id] = replace(d, awaiting_sign_off=False)
        self._refresh_pending(run_id)
        self._log(run_id, "journal", "answer", f"signed off by {engineer.strip()}")
