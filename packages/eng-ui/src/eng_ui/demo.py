"""Demo implementation of ``HarnessGateway``, used until the interface is linked to the harness.

Every value here is a placeholder marked as demo. None is an engineering value: element names, values, ratios and
clauses read ``demo-…`` on purpose, so a screenshot can never pass for a real result (P1). The refusals are the ones
the harness makes (stale approval, missing reason, field limits, unconfirmed basis, unanswered reconciliation).
"""

from __future__ import annotations

import hashlib
import html
import itertools
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timedelta

from eng_ui.demo_system import DemoSystem, Scanner
from eng_ui.gateway import (
    ApprovalView,
    AuditEntry,
    BasisSection,
    BasisValue,
    ChangeRow,
    Check,
    DecisionTier,
    GatewayError,
    InputField,
    InputRequestView,
    PermissionMode,
    ReconcileQuestion,
    RunDetail,
    RunState,
    RunSummary,
    StepState,
    StepView,
    StopMode,
    Verdict,
    WorkflowOption,
)

_TEMPLATE = "blank@0.1.0"
_WORKFLOWS = (
    WorkflowOption(
        "model_edit_cycle",
        _TEMPLATE,
        "Model edit cycle",
        "etabs-mcp",
        templates=(_TEMPLATE,),
        description="Read the model, plan the changes, dry run, approval, apply, read back, report.",
    ),
    WorkflowOption(
        "isolated_footing_design",
        _TEMPLATE,
        "Isolated footing design",
        "etabs-mcp",
        note="The SAFE stage needs two servers in one run, not wired yet.",
        templates=(_TEMPLATE,),
        description="Read the reactions, size the footings, check them, report.",
    ),
    WorkflowOption(
        "column_design",
        _TEMPLATE,
        "Column design",
        "etabs-mcp",
        templates=(_TEMPLATE,),
        description="Read the forces, design the columns, check them, report.",
    ),
)

_STEP_TITLES = ("Read model", "Plan changes", "Dry run", "Approval", "Apply", "Read back", "Report")
_DESIGN_TITLES = ("Read model", "Read forces", "Design", "Check", "Report")


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _basis() -> tuple[BasisSection, ...]:
    return (
        BasisSection(
            "code",
            "Code and materials (demo)",
            (
                BasisValue("code_pack", "Code pack", "demo-code-a", "template", choices=("demo-code-a", "demo-code-b")),
                BasisValue(
                    "material", "Material grade", "demo-grade-1", "project", choices=("demo-grade-1", "demo-grade-2")
                ),
            ),
        ),
        BasisSection(
            "model",
            "From the model (demo)",
            (BasisValue("units", "Model units", "demo-units", "detected"),),
        ),
        BasisSection(
            "run",
            "Asked each run (demo)",
            (BasisValue("demo_cover", "Demo cover", "", "asked each run", unit="demo-unit", minimum=0.0),),
        ),
    )


def _check_value(label: str, raw: str, *, choices: Sequence[str], minimum: float | None, maximum: float | None) -> None:
    """The field checks the harness makes on an engineer's value: required, one of the choices, a number in bounds."""
    if not raw:
        raise GatewayError(f"{label}: required")
    if choices and raw not in choices:
        raise GatewayError(f"{label}: not one of the choices")
    if not choices and (minimum is not None or maximum is not None):
        try:
            number = float(raw)
        except ValueError as exc:
            raise GatewayError(f"{label}: enter a number") from exc
        if minimum is not None and number < minimum:
            raise GatewayError(f"{label}: below the minimum")
        if maximum is not None and number > maximum:
            raise GatewayError(f"{label}: above the maximum")


class DemoGateway(DemoSystem):
    """In-memory gateway with one run in each state. Actions change the in-memory state only."""

    def __init__(self, now: datetime | None = None, scanner: Scanner | None = None) -> None:
        super().__init__(now, scanner)
        self._ids = itertools.count(6)
        self._details: dict[str, RunDetail] = {}
        self._approvals: dict[str, ApprovalView] = {}
        self._inputs: dict[str, InputRequestView] = {}
        self._seed()

    # ---- seed -------------------------------------------------------------------------------------------------------
    def _seed(self) -> None:
        self._seed_waiting()
        self._seed_sign_off()
        self._seed_failed()
        self._seed_done()
        self._seed_paused()

    def _seed_waiting(self) -> None:
        summary = RunSummary(
            "run-demo-1",
            "model_edit_cycle",
            "Model edit cycle (demo)",
            RunState.WAITING,
            self._now - timedelta(minutes=12),
            "demo-model.EDB",
            pending=2,
        )
        steps = (
            StepView("s1", "Read model", StepState.DONE, DecisionTier.RULE, 4.0, result="demo: model read"),
            StepView(
                "s2",
                "Plan changes",
                StepState.DONE,
                DecisionTier.RULE,
                1.0,
                inputs=("res_demo_model",),
                result="demo: 4 changes planned",
            ),
            StepView(
                "s3",
                "Dry run",
                StepState.DONE,
                DecisionTier.RULE,
                6.0,
                warnings=("demo: a warning from the dry run",),
                inputs=("res_demo_plan",),
                result="demo: 4 changes, none refused",
            ),
            StepView("s4", "Approval", StepState.WAITING, DecisionTier.ENGINEER, inputs=("res_demo_dry_run",)),
            *(StepView(f"s{i}", t, StepState.PENDING) for i, t in enumerate(_STEP_TITLES[4:], 5)),
        )
        self._details[summary.run_id] = RunDetail(
            summary,
            steps,
            PermissionMode.TRIAL,
            approvals=("apr-demo-1",),
            inputs=("inp-demo-1",),
            template_id=_TEMPLATE,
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
        for minutes, text in (
            (12, "run started"),
            (11, "read model"),
            (8, "dry run: 4 changes"),
            (7, "approval requested apr-demo-1"),
            (7, "input requested inp-demo-1"),
        ):
            self._log("run-demo-1", "journal", "event", text, self._now - timedelta(minutes=minutes))
        self._log("run-demo-1", "etabs-mcp", "audit", "tool call: demo_read", self._now - timedelta(minutes=11))

    def _seed_sign_off(self) -> None:
        summary = RunSummary(
            "run-demo-2",
            "column_design",
            "Column design (demo)",
            RunState.WAITING,
            self._now - timedelta(days=1),
            "demo-model.EDB",
            pending=1,
        )
        checks = (
            Check("c1", "demo check 1", Verdict.PASSED, "demo-ratio-1", "demo-clause-1"),
            Check("c2", "demo check 2", Verdict.FAILED, "demo-ratio-2", "demo-clause-2"),
            Check("c3", "demo check 3", Verdict.NEEDS_ENGINEER, "", "demo-clause-3"),
        )
        steps = tuple(
            StepView(
                f"s{i}",
                t,
                StepState.DONE,
                DecisionTier.RULE,
                2.0,
                inputs=(f"res_demo_{i - 1}",) if i > 1 else (),
                result=f"demo: {t.lower()} done",
                checks=checks if t == "Check" else (),
            )
            for i, t in enumerate(_DESIGN_TITLES, 1)
        )
        self._details[summary.run_id] = RunDetail(
            summary, steps, PermissionMode.TRIAL, awaiting_sign_off=True, template_id=_TEMPLATE
        )
        self._log("run-demo-2", "journal", "event", "run finished, waiting for sign-off", self._now - timedelta(days=1))

    def _seed_failed(self) -> None:
        summary = RunSummary(
            "run-demo-3",
            "isolated_footing_design",
            "Isolated footing design (demo)",
            RunState.FAILED,
            self._now - timedelta(hours=2),
            "demo-model.FDB",
        )
        steps = (
            StepView("s1", "Read model", StepState.DONE, DecisionTier.RULE, 3.0, result="demo: model read"),
            StepView(
                "s2",
                "Read reactions",
                StepState.FAILED,
                DecisionTier.RULE,
                1.0,
                "demo: the host did not answer",
                inputs=("res_demo_model",),
            ),
            *(StepView(f"s{i}", t, StepState.PENDING) for i, t in enumerate(_STEP_TITLES[2:], 3)),
        )
        self._details[summary.run_id] = RunDetail(summary, steps, PermissionMode.DRY_RUN, template_id=_TEMPLATE)
        self._log("run-demo-3", "journal", "event", "step s2 failed", self._now - timedelta(hours=2))

    def _seed_done(self) -> None:
        summary = RunSummary(
            "run-demo-4",
            "model_edit_cycle",
            "Model edit cycle, earlier (demo)",
            RunState.DONE,
            self._now - timedelta(days=3),
            "demo-model.EDB",
        )
        steps = tuple(
            StepView(f"s{i}", t, StepState.DONE, DecisionTier.RULE, 2.0, result="demo: done")
            for i, t in enumerate(_STEP_TITLES, 1)
        )
        self._details[summary.run_id] = RunDetail(
            summary,
            steps,
            PermissionMode.TRIAL,
            template_id=_TEMPLATE,
            signed_by="demo-engineer",
            signed_at=self._now - timedelta(days=3) + timedelta(hours=1),
        )
        self._log("run-demo-4", "journal", "answer", "signed off by demo-engineer", self._now - timedelta(days=3))

    def _seed_paused(self) -> None:
        summary = RunSummary(
            "run-demo-5",
            "model_edit_cycle",
            "Model edit cycle, stopped while writing (demo)",
            RunState.PAUSED,
            self._now - timedelta(hours=5),
            "demo-model-2.EDB",
            pending=1,
        )
        steps = (
            *(StepView(f"s{i}", t, StepState.DONE, DecisionTier.RULE, 2.0) for i, t in enumerate(_STEP_TITLES[:3], 1)),
            StepView("s4", "Approval", StepState.DONE, DecisionTier.ENGINEER, 30.0),
            StepView(
                "s5", "Apply", StepState.WAITING, DecisionTier.RULE, detail="demo: the run stopped during the write"
            ),
            *(StepView(f"s{i}", t, StepState.PENDING) for i, t in enumerate(_STEP_TITLES[5:], 6)),
        )
        question = ReconcileQuestion("s5", "Apply", "partial", "demo: 2 of 4 changes confirmed before the stop")
        self._details[summary.run_id] = RunDetail(
            summary, steps, PermissionMode.TRIAL, reconcile=(question,), template_id=_TEMPLATE
        )
        self._log("run-demo-5", "journal", "event", "reconciliation: s5 partial", self._now - timedelta(hours=4))

    # ---- helpers ----------------------------------------------------------------------------------------------------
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
        pending = len(d.approvals) + len(d.inputs) + int(d.awaiting_sign_off) + len(d.reconcile)
        state = d.summary.state
        if state not in (RunState.PAUSED, RunState.CANCELLED, RunState.FAILED):
            if pending:
                state = RunState.WAITING
            elif all(s.state in (StepState.DONE, StepState.SKIPPED) for s in d.steps):
                state = RunState.DONE
            else:
                state = RunState.RUNNING
        self._details[run_id] = replace(d, summary=replace(d.summary, pending=pending, state=state))

    @staticmethod
    def _engineer(engineer: str) -> str:
        if not engineer.strip():
            raise GatewayError("enter your name")
        return engineer.strip()

    # ---- reads ------------------------------------------------------------------------------------------------------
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

    def design_basis(self, workflow_id: str, template_id: str) -> Sequence[BasisSection]:
        workflow = next((w for w in _WORKFLOWS if w.workflow_id == workflow_id), None)
        if workflow is None:
            raise GatewayError(f"no workflow {workflow_id}")
        if template_id not in workflow.templates:
            raise GatewayError(f"template {template_id} does not fit {workflow_id}")
        return _basis()

    def report_html(self, run_id: str) -> str:
        d = self._detail(run_id)
        s = d.summary
        e = html.escape

        def rows(cells: Sequence[Sequence[str]]) -> str:
            return "".join("<tr>" + "".join(f"<td>{e(c)}</td>" for c in row) + "</tr>" for row in cells)

        steps = rows(
            [
                (st.title, st.state.value, st.tier.value if st.tier else "", f"{st.seconds:g}" if st.seconds else "")
                for st in d.steps
            ]
        )
        checks = rows([(c.title, c.verdict.value, c.ratio, c.clause) for c in d.checks])
        signed = (
            f"Signed off by {e(d.signed_by)} at {d.signed_at:%Y-%m-%d %H:%M}"
            if d.signed_by and d.signed_at
            else "DRAFT: not signed off"
        )
        return (
            "<!DOCTYPE html><html><head><meta charset='utf-8'>"
            f"<title>{e(s.title)}</title></head><body>"
            "<p><strong>DEMO DATA: not a real run.</strong></p>"
            f"<h1>{e(s.title)}</h1>"
            f"<p>{e(s.run_id)} · {e(s.workflow_id)} · {e(d.template_id)} · {e(d.mode.value)} · {e(s.model_file)}</p>"
            f"<p>{signed}</p>"
            f"<h2>Steps</h2><table><tr><th>Step</th><th>State</th><th>Decision</th><th>Seconds</th></tr>{steps}</table>"
            f"<h2>Checks</h2><table><tr><th>Check</th><th>Verdict</th><th>Ratio</th><th>Clause</th></tr>{checks}</table>"
            "</body></html>"
        )

    # ---- control ----------------------------------------------------------------------------------------------------
    def start_run(
        self,
        workflow_id: str,
        template_id: str,
        model_file: str,
        mode: PermissionMode,
        basis: dict[str, str],
        confirmed: Sequence[str],
    ) -> str:
        sections = self.design_basis(workflow_id, template_id)
        workflow = next(w for w in _WORKFLOWS if w.workflow_id == workflow_id)
        if not model_file.strip():
            raise GatewayError("choose a model file")
        for section in sections:
            if section.section_id not in confirmed:
                raise GatewayError(f"confirm the section: {section.title}")
            for v in section.values:
                raw = basis.get(v.name, v.value).strip()
                _check_value(v.label, raw, choices=v.choices, minimum=v.minimum, maximum=v.maximum)
        run_id = f"run-demo-{next(self._ids)}"
        summary = RunSummary(
            run_id, workflow.workflow_id, f"{workflow.title} (demo)", RunState.RUNNING, self._now, model_file.strip()
        )
        steps = tuple(
            StepView(f"s{i}", t, StepState.RUNNING if i == 1 else StepState.PENDING)
            for i, t in enumerate(_STEP_TITLES, 1)
        )
        self._details[run_id] = RunDetail(summary, steps, mode, template_id=template_id)
        self._log(run_id, "journal", "event", f"run started, basis frozen ({len(sections)} sections confirmed)")
        return run_id

    def request_stop(self, run_id: str, mode: StopMode) -> None:
        d = self._detail(run_id)
        if d.summary.state in (RunState.DONE, RunState.CANCELLED):
            raise GatewayError("the run has ended")
        self._set_state(run_id, RunState.PAUSED if mode is StopMode.PAUSE else RunState.CANCELLED)
        self._log(run_id, "journal", "control", f"stop requested: {mode.value}")

    def resume(self, run_id: str) -> None:
        d = self._detail(run_id)
        if d.summary.state is not RunState.PAUSED:
            raise GatewayError("only a paused run resumes")
        if d.reconcile:
            raise GatewayError("answer the question about the interrupted write first")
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
        name = self._engineer(engineer)
        if not approve and not reason.strip():
            raise GatewayError("a rejection needs a reason")
        del self._approvals[request_id]
        d = self._detail(view.run_id)
        self._details[view.run_id] = replace(
            d, approvals=tuple(a for a in d.approvals if a != request_id), awaiting_sign_off=approve
        )
        self._refresh_pending(view.run_id)
        self._log(view.run_id, "journal", "answer", f"{'approved' if approve else 'rejected'} {request_id} by {name}")

    def answer_input(self, request_id: str, values: dict[str, str], engineer: str) -> None:
        view = self._inputs.get(request_id)
        if view is None:
            raise GatewayError(f"no input request {request_id}")
        for f in view.fields:
            raw = values.get(f.name, "").strip()
            if not f.required and not raw:
                continue
            _check_value(f.label, raw, choices=f.choices, minimum=f.minimum, maximum=f.maximum)
        name = self._engineer(engineer)
        del self._inputs[request_id]
        d = self._detail(view.run_id)
        self._details[view.run_id] = replace(d, inputs=tuple(i for i in d.inputs if i != request_id))
        self._refresh_pending(view.run_id)
        self._log(view.run_id, "journal", "answer", f"input {request_id} by {name}")

    def answer_reconcile(self, run_id: str, step_id: str, *, applied: bool, engineer: str) -> None:
        d = self._detail(run_id)
        question = next((q for q in d.reconcile if q.step_id == step_id), None)
        if question is None:
            raise GatewayError(f"no open question about {step_id}")
        name = self._engineer(engineer)
        new_state = StepState.DONE if applied else StepState.PENDING
        steps = tuple(replace(s, state=new_state) if s.step_id == step_id else s for s in d.steps)
        self._details[run_id] = replace(d, steps=steps, reconcile=tuple(q for q in d.reconcile if q is not question))
        self._refresh_pending(run_id)
        self._log(run_id, "journal", "answer", f"{step_id} {'applied' if applied else 'not applied'}, said {name}")

    def sign_off(self, run_id: str, engineer: str, exceptions: dict[str, str]) -> None:
        d = self._detail(run_id)
        if not d.awaiting_sign_off:
            raise GatewayError("nothing to sign off")
        name = self._engineer(engineer)
        for check in d.checks:
            if check.verdict is not Verdict.PASSED and not exceptions.get(check.check_id, "").strip():
                raise GatewayError(f"{check.title}: accepting it needs a written reason")
        self._details[run_id] = replace(d, awaiting_sign_off=False, signed_by=name, signed_at=self._now)
        self._refresh_pending(run_id)
        accepted = sorted(k for k, v in exceptions.items() if v.strip())
        self._log(run_id, "journal", "answer", f"signed off by {name}; exceptions: {', '.join(accepted) or 'none'}")
