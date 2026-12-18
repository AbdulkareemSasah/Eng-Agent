"""Demo implementation of ``HarnessGateway``, used until the interface is linked to the harness.

Every value here is a placeholder marked as demo. None is an engineering value: element names, values, ratios and
clauses read ``demo-…`` on purpose, so a screenshot can never pass for a real result (P1). The refusals are the ones
the harness makes (stale approval, missing reason, field limits, unconfirmed basis, unanswered reconciliation).
"""

from __future__ import annotations

import hashlib
import html
import itertools
import time
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import datetime, timedelta

from eng_ui import demo_engineering as eng
from eng_ui import demo_previews, settings_file
from eng_ui.catalog import catalogs
from eng_ui.demo_projects import ProjectStore
from eng_ui.demo_skills import SkillStore
from eng_ui.demo_system import DemoSystem, Scanner
from eng_ui.ecosystem import PARTS
from eng_ui.engineering import (
    Actor,
    CheckCounts,
    CheckStatus,
    Handoff,
    HandoffKind,
    ModelRevision,
    RevisionRole,
    RunEngineering,
    TimelineEntry,
)
from eng_ui.gateway import (
    AboutView,
    AgentReply,
    ApprovalView,
    AuditEntry,
    BasisSection,
    BasisValue,
    ChangeRow,
    Check,
    Component,
    ConnectionView,
    DecisionTier,
    DoctorRow,
    FieldKind,
    GatewayError,
    InputField,
    InputRequestView,
    LastRun,
    LinkState,
    MemoryView,
    Notice,
    NoticeKind,
    PermissionMode,
    Preview,
    PreviewKind,
    PreviewSummary,
    ReconcileQuestion,
    RunDetail,
    RunProposal,
    RunServer,
    RunState,
    RunSummary,
    RunTask,
    SettingsView,
    StepState,
    StepView,
    StopMode,
    TaskState,
    Thought,
    ThoughtKind,
    Verdict,
    WorkflowOption,
)
from eng_ui.not_linked import not_linked
from eng_ui.projects import ProjectFile, ProjectView
from eng_ui.proposals import fixed_proposal
from eng_ui.skills import SkillLoad, SkillRole, SkillSourceKind, SkillView
from eng_ui.version import app_version

_TEMPLATE = "blank@0.1.0"
_WORKFLOWS = (
    WorkflowOption(
        "model_edit_cycle",
        _TEMPLATE,
        "Model edit cycle",
        "etabs-mcp",
        templates=(_TEMPLATE,),
        description="Read the model, plan the changes, dry run, approval, apply, read back, report.",
        title_ar="تعديل النموذج",
    ),
    WorkflowOption(
        "isolated_footing_design",
        _TEMPLATE,
        "Isolated footing design",
        "etabs-mcp",
        note="The SAFE stage needs two servers in one run, not wired yet.",
        templates=(_TEMPLATE,),
        description="Read the reactions, size the footings, check them, report.",
        title_ar="تصميم القواعد المنفصلة",
    ),
    WorkflowOption(
        "column_design",
        _TEMPLATE,
        "Column design",
        "etabs-mcp",
        templates=(_TEMPLATE,),
        description="Read the forces, design the columns, check them, report.",
        title_ar="تصميم الأعمدة",
    ),
)

LIVE_SECONDS = 2.0  # a started demo run moves one step on at most this often, as the view refreshes
_TASK_STATE = {
    StepState.DONE: TaskState.DONE,
    StepState.SKIPPED: TaskState.DONE,
    StepState.RUNNING: TaskState.RUNNING,
    StepState.WAITING: TaskState.RUNNING,
    StepState.FAILED: TaskState.FAILED,
    StepState.PENDING: TaskState.NEXT,
}
_ETABS_SERVER = RunServer("etabs_mcp", "etabs-mcp", "etabs")  # demo section names, adapters and host keys
_SAFE_SERVER = RunServer("safe", "safe-mcp", "safe")
_STEP_TITLES = ("Read model", "Plan changes", "Dry run", "Approval", "Apply", "Read back", "Report")
_DESIGN_TITLES = ("Read model", "Read forces", "Design", "Check", "Report")
_FOOTING_TITLES = ("Read model", "Read reactions", "Size and check", "Fix", "Check again", "SAFE cross-check", "Report")
# The demo steps' titles in both languages, as a workflow declares them for a linked run (decided for v1).
_STEP_TITLES_AR = {
    "Read model": "قراءة النموذج",
    "Plan changes": "إعداد مجموعة التعديلات",
    "Dry run": "تشغيل تجريبي",
    "Approval": "الموافقة على مجموعة التعديلات",
    "Apply": "تطبيق مجموعة التعديلات",
    "Read back": "القراءة الراجعة",
    "Report": "التقرير",
    "Read forces": "قراءة القوى",
    "Design": "التصميم",
    "Check": "التحقق",
    "Read reactions": "قراءة ردود الأفعال",
    "Size and check": "تحديد الأبعاد والتحقق",
    "Fix": "المعالجة",
    "Check again": "إعادة التحقق",
    "SAFE cross-check": "التحقق المقابل في SAFE",
}


def _titled(detail: RunDetail) -> RunDetail:
    """The run with each step's English and Arabic title; a step not in the table keeps only its identifier."""
    steps = tuple(
        replace(step, title_en=step.title, title_ar=_STEP_TITLES_AR[step.title])
        if step.title in _STEP_TITLES_AR
        else step
        for step in detail.steps
    )
    by_id = {step.step_id: step for step in steps}

    def titled_task(task: RunTask) -> RunTask:
        step = by_id.get(task.step_id)
        if step is None or not step.title_en or task.title != step.title_en:
            return task  # the task's own words, not the step's title copied
        return replace(task, title_en=step.title_en, title_ar=step.title_ar)

    tasks = tuple(titled_task(task) for task in detail.tasks)
    reconcile = tuple(
        replace(q, title_en=q.title, title_ar=_STEP_TITLES_AR[q.title]) if q.title in _STEP_TITLES_AR else q
        for q in detail.reconcile
    )
    return replace(detail, steps=steps, tasks=tasks, reconcile=reconcile)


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


def _tasks(steps: Sequence[StepView]) -> tuple[RunTask, ...]:
    """A started demo run's plan follows its steps; the harness keeps its own task list (docs/linking.md)."""
    return tuple(RunTask(s.title, _TASK_STATE[s.state], s.step_id) for s in steps)


def _thoughts(step: str) -> tuple[Thought, ...]:
    return (
        Thought(ThoughtKind.RULE, f"demo: the workflow's rule for {step.lower()} applies", ms=0),
        Thought(ThoughtKind.TOOL_CALL, "demo: read the elements this step needs", "demo_read", 40),
        Thought(ThoughtKind.TOOL_RESULT, "demo: 12 elements returned", "demo_read", 380),
        Thought(ThoughtKind.DECISION, "demo: continue; nothing needs the engineer here", ms=400),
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


def _shown_hash(*shown: object) -> str:
    """The demo's hash of what a page shows; an answer quotes it, as the harness binds `shown_sha256`."""
    return hashlib.sha256(repr(shown).encode("utf-8")).hexdigest()


class DemoGateway(DemoSystem):
    """In-memory gateway with one run in each state. Actions change the in-memory state only."""

    def __init__(self, now: datetime | None = None, scanner: Scanner | None = None) -> None:
        super().__init__(now, scanner)
        self._ids = itertools.count(7)
        self._eng: dict[str, RunEngineering] = {}
        self._details: dict[str, RunDetail] = {}
        self._approvals: dict[str, ApprovalView] = {}
        self._inputs: dict[str, InputRequestView] = {}
        self._previews: dict[str, Preview] = {}
        self._live: dict[str, float] = {}  # started runs that move on by themselves, with when they last moved
        self._seed()
        self._seed_previews()
        self._skills = SkillStore(
            self._now,
            self.servers,
            self.programs,
            self.workflows,
            lambda run_id, source, kind, text: self._log(run_id, source, kind, text),
        )
        self._projects = ProjectStore(
            self._now,
            lambda: tuple(d.summary for d in self._details.values()),
            lambda: tuple(p.summary for p in self._previews.values()),
            lambda run_id: run_id in self._eng and bool(self._eng[run_id].traces),
            lambda run_id: self._details[run_id].draft,
            lambda run_id, source, kind, text: self._log(run_id, source, kind, text),
        )
        self._link = ConnectionView(LinkState.CONNECTED, self._now)

    # ---- seed -------------------------------------------------------------------------------------------------------
    def _add_preview(self, summary: PreviewSummary, data: bytes = b"", *, model: bool = False) -> None:
        ratios = eng.ratio_map(self._eng[summary.run_id].members) if summary.run_id in self._eng else {}
        frames = demo_previews.frames(ratios) if model else ()
        self._previews[summary.preview_id] = Preview(summary, data, frames)

    def _seed_previews(self) -> None:
        now = self._now
        self._add_preview(
            PreviewSummary(
                "pv-demo-model",
                "run-demo-1",
                "s3",
                "Model after the dry run (demo)",
                PreviewKind.MODEL,
                "model/frames",
                "etabs-mcp",
                "demo-model.EDB",
                now - timedelta(minutes=8),
            ),
            model=True,
        )
        self._add_preview(
            PreviewSummary(
                "pv-demo-plan",
                "run-demo-1",
                "s3",
                "Plan with the changed columns (demo)",
                PreviewKind.DRAWING,
                "image/svg+xml",
                "dxf-mcp",
                "demo-plan.svg",
                now - timedelta(minutes=8),
            ),
            demo_previews.plan_svg(),
        )
        self._add_preview(
            PreviewSummary(
                "pv-demo-schedule",
                "run-demo-2",
                "s5",
                "Column schedule (demo)",
                PreviewKind.DRAWING,
                "application/pdf",
                "etabs-mcp",
                "demo-schedule.pdf",
                now - timedelta(days=1),
            ),
            demo_previews.schedule_pdf(),
        )
        self._add_preview(
            PreviewSummary(
                "pv-demo-sheet",
                "run-demo-4",
                "s7",
                "Sheet (demo)",
                PreviewKind.DRAWING,
                "image/png",
                "revit-mcp",
                "demo-sheet.png",
                now - timedelta(days=3),
            ),
            demo_previews.sheet_png(),
        )

    def _seed(self) -> None:
        self._seed_waiting()
        self._seed_sign_off()
        self._seed_failed()
        self._seed_done()
        self._seed_paused()
        self._seed_footing()
        now = self._now
        self._eng = {
            "run-demo-1": eng.edit_cycle_waiting("run-demo-1", now - timedelta(minutes=12)),
            "run-demo-2": eng.column_design("run-demo-2", now - timedelta(days=1)),
            "run-demo-3": eng.failed_run("run-demo-3", now - timedelta(hours=2)),
            "run-demo-4": eng.edit_cycle_done("run-demo-4", now - timedelta(days=3)),
            "run-demo-5": eng.paused_run("run-demo-5", now - timedelta(hours=5)),
            "run-demo-6": eng.footing_design("run-demo-6", now - timedelta(days=6)),
        }
        self._usage.extend(eng.seeded_usage(now))

    def _seed_waiting(self) -> None:
        summary = RunSummary(
            "run-demo-1",
            "model_edit_cycle",
            "Model edit cycle (demo)",
            RunState.WAITING,
            self._now - timedelta(minutes=12),
            "demo-model.EDB",
            pending=2,
            title_en="Model edit cycle (demo)",
            title_ar="تعديل النموذج (تجريبي)",
        )
        steps = (
            StepView(
                "s1",
                "Read model",
                StepState.DONE,
                DecisionTier.RULE,
                4.0,
                result="demo: model read",
                thoughts=_thoughts("Read model"),
                server="etabs_mcp",
                started_at=self._now - timedelta(minutes=12),
            ),
            StepView(
                "s2",
                "Plan changes",
                StepState.DONE,
                DecisionTier.RULE,
                1.0,
                inputs=("res_demo_model",),
                result="demo: 4 changes planned",
                thoughts=(
                    Thought(
                        ThoughtKind.RULE, "demo: members over the demo ratio get the next section in the list", ms=0
                    ),
                    Thought(
                        ThoughtKind.THOUGHT,
                        "demo: two of the four members share a joint, so they change together to keep the joint "
                        "consistent; the other two are independent",
                        ms=120,
                    ),
                    Thought(ThoughtKind.DECISION, "demo: 4 changes planned, decided by rule", ms=300),
                ),
                started_at=self._now - timedelta(minutes=11),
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
                thoughts=(
                    Thought(ThoughtKind.TOOL_CALL, "demo: dry run of the change set", "demo_apply_dry_run", 0),
                    Thought(ThoughtKind.TOOL_RESULT, "demo: 4 accepted, 1 warning", "demo_apply_dry_run", 5800),
                    Thought(ThoughtKind.DECISION, "demo: ask the engineer to approve before writing", ms=5900),
                ),
                server="etabs_mcp",
                started_at=self._now - timedelta(minutes=8),
            ),
            StepView(
                "s4",
                "Approval",
                StepState.WAITING,
                DecisionTier.ENGINEER,
                inputs=("res_demo_dry_run",),
                started_at=self._now - timedelta(minutes=7),
            ),
            *(StepView(f"s{i}", t, StepState.PENDING) for i, t in enumerate(_STEP_TITLES[4:], 5)),
        )
        self._details[summary.run_id] = RunDetail(
            summary,
            steps,
            PermissionMode.TRIAL,
            approvals=("apr-demo-1",),
            inputs=("inp-demo-1",),
            template_id=_TEMPLATE,
            goal="demo: bring the demo members under the demo ratio by changing their sections, with your approval",
            tasks=(
                RunTask("Read the model and its demo results", TaskState.DONE, "s1"),
                RunTask("Find the members over the demo ratio", TaskState.DONE, "s2"),
                RunTask("Plan the section changes", TaskState.DONE, "s2"),
                RunTask("Dry run the changes", TaskState.DONE, "s3"),
                RunTask("Get your answer and your approval", TaskState.RUNNING, "s4"),
                RunTask("Apply the changes and read them back", TaskState.NEXT, "s5"),
                RunTask("Write the report", TaskState.NEXT, "s7"),
            ),
            servers=(_ETABS_SERVER,),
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
                InputField("demo_value", "Demo value", unit="demo-unit", minimum=0.0, help="demo: from your basis"),
                InputField(
                    "demo_choice",
                    "Demo choice",
                    choices=("demo-option-a", "demo-option-b"),
                    choice_notes=("demo: change both members at the joint", "demo: change each member alone"),
                    suggested="demo-option-a",
                ),
                InputField(
                    "demo_drawing",
                    "Reference drawing",
                    required=False,
                    kind=FieldKind.FILE,
                    accept=(".dxf", ".pdf", ".png", ".jpg"),
                    help="demo: a sheet that shows the joint, if you have one",
                ),
                InputField("demo_note", "Note to the agent", required=False, kind=FieldKind.TEXT),
            ),
            step_id="s4",
            asked_by="demo decision point: edit_cycle_engineer_turn",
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
            title_en="Column design (demo)",
            title_ar="تصميم الأعمدة (تجريبي)",
        )
        checks = (  # the governing check of each kind from the run's verdicts (eng_ui.demo_engineering.column_design)
            Check("c1", "Maximum axial strength, demo-CB2", Verdict.PASSED, "0.324", "ACI 318-14 22.4.2.1"),
            Check(
                "c2", "Longitudinal reinforcement limits, demo-CA1-S3", Verdict.FAILED, "1.989", "ACI 318-14 10.6.1.1"
            ),
            Check(
                "c3",
                "Maximum axial strength, SBC overlay, demo-CB2",
                Verdict.NEEDS_ENGINEER,
                "",
                "SBC 304-2018 unconfirmed",
            ),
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
                started_at=self._now - timedelta(days=1) + timedelta(minutes=2 * i),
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
            title_en="Isolated footing design (demo)",
            title_ar="تصميم القواعد المنفصلة (تجريبي)",
        )
        steps = (
            StepView(
                "s1",
                "Read model",
                StepState.DONE,
                DecisionTier.RULE,
                3.0,
                result="demo: model read",
                started_at=self._now - timedelta(hours=2),
            ),
            StepView(
                "s2",
                "Read reactions",
                StepState.FAILED,
                DecisionTier.RULE,
                1.0,
                "demo: the host did not answer",
                inputs=("res_demo_model",),
                started_at=self._now - timedelta(hours=2) + timedelta(minutes=4),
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
            title_en="Model edit cycle, earlier (demo)",
            title_ar="تعديل النموذج، سابق (تجريبي)",
        )
        steps = tuple(
            StepView(
                f"s{i}",
                t,
                StepState.DONE,
                DecisionTier.RULE,
                2.0,
                result="demo: done",
                started_at=self._now - timedelta(days=3) + timedelta(minutes=2 * i),
            )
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
            title_en="Model edit cycle, stopped while writing (demo)",
            title_ar="تعديل النموذج، توقف أثناء الكتابة (تجريبي)",
        )
        steps = (
            *(
                StepView(
                    f"s{i}",
                    t,
                    StepState.DONE,
                    DecisionTier.RULE,
                    2.0,
                    started_at=self._now - timedelta(hours=5) + timedelta(minutes=2 * i),
                )
                for i, t in enumerate(_STEP_TITLES[:3], 1)
            ),
            StepView(
                "s4",
                "Approval",
                StepState.DONE,
                DecisionTier.ENGINEER,
                30.0,
                started_at=self._now - timedelta(hours=5) + timedelta(minutes=8),
            ),
            StepView(
                "s5",
                "Apply",
                StepState.WAITING,
                DecisionTier.RULE,
                detail="demo: the run stopped during the write",
                started_at=self._now - timedelta(hours=5) + timedelta(minutes=9),
            ),
            *(StepView(f"s{i}", t, StepState.PENDING) for i, t in enumerate(_STEP_TITLES[5:], 6)),
        )
        question = ReconcileQuestion("s5", "Apply", "partial", "demo: 2 of 4 changes confirmed before the stop")
        self._details[summary.run_id] = RunDetail(
            summary, steps, PermissionMode.TRIAL, reconcile=(question,), template_id=_TEMPLATE
        )
        self._log("run-demo-5", "journal", "event", "reconciliation: s5 partial", self._now - timedelta(hours=4))

    def _seed_footing(self) -> None:
        start = self._now - timedelta(days=6)
        summary = RunSummary(
            "run-demo-6",
            "isolated_footing_design",
            "Isolated footing design (demo)",
            RunState.DONE,
            start,
            "demo-foundation.FDB",
            title_en="Isolated footing design (demo)",
            title_ar="تصميم القواعد المنفصلة (تجريبي)",
        )
        steps = tuple(
            StepView(
                f"s{i}",
                t,
                StepState.DONE,
                DecisionTier.ENGINEER if t == "Fix" else DecisionTier.RULE,
                2.0,
                server="safe" if t == "SAFE cross-check" else "" if t == "Report" else "etabs_mcp",
                started_at=start + timedelta(minutes=2 * i),
            )
            for i, t in enumerate(_FOOTING_TITLES, 1)
        )
        self._details[summary.run_id] = RunDetail(
            summary,
            steps,
            PermissionMode.TRIAL,
            template_id=_TEMPLATE,
            signed_by="demo-engineer",
            signed_at=start + timedelta(hours=2),
            goal="demo: size the footing under demo-CB2 for the demo soil and check it",
            servers=(_ETABS_SERVER, _SAFE_SERVER),
        )
        self._log("run-demo-6", "journal", "answer", "fix strategy: enlarge_plan, by demo-engineer", start)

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
        found = (
            replace(d.summary, project_id=self._projects.project_of(d.summary.run_id)) for d in self._details.values()
        )
        return sorted(found, key=lambda s: s.started_at, reverse=True)

    def run(self, run_id: str) -> RunDetail | None:
        moved = self._live.get(run_id)
        if moved is not None and time.monotonic() - moved >= LIVE_SECONDS:
            self.advance(run_id)
        d = self._details.get(run_id)
        if d is None:
            return None
        if not d.awaiting_sign_off:
            return _titled(d)
        return _titled(replace(d, sign_off_sha256=_shown_hash(run_id, d.checks)))

    def previews(self, run_id: str | None = None) -> Sequence[PreviewSummary]:
        found = [p.summary for p in self._previews.values() if run_id is None or p.summary.run_id == run_id]
        return sorted(found, key=lambda p: (p.at or self._now, p.preview_id), reverse=True)

    def preview(self, preview_id: str) -> Preview | None:
        return self._previews.get(preview_id)

    def approval(self, request_id: str) -> ApprovalView | None:
        return self._approvals.get(request_id)

    def input_request(self, request_id: str) -> InputRequestView | None:
        view = self._inputs.get(request_id)
        return None if view is None else replace(view, shown_sha256=_shown_hash(view.title, view.fields))

    def audit(self, run_id: str | None = None) -> Sequence[AuditEntry]:
        rows = [e for e in self._audit if run_id is None or e.run_id == run_id]
        return sorted(rows, key=lambda e: e.at)

    def notices(self) -> Sequence[Notice]:
        """What waits on the engineer, runs that failed or finished, and servers whose last test failed."""
        found = self._server_notices() + self._budget_notices()
        for d in self._details.values():
            s = d.summary
            link = f"/runs/{s.run_id}"
            of_run: list[Notice] = []
            of_run += [
                Notice(f"approval:{r}", NoticeKind.APPROVAL, s.started_at, s.title, f"/approvals/{r}")
                for r in d.approvals
            ]
            of_run += [Notice(f"input:{r}", NoticeKind.INPUT, s.started_at, s.title, f"/inputs/{r}") for r in d.inputs]
            of_run += [
                Notice(f"reconcile:{s.run_id}:{q.step_id}", NoticeKind.RECONCILE, s.started_at, s.title, link)
                for q in d.reconcile
            ]
            if d.awaiting_sign_off:
                of_run.append(
                    Notice(f"sign_off:{s.run_id}", NoticeKind.SIGN_OFF, s.started_at, s.title, f"{link}/sign-off")
                )
            if s.state is RunState.FAILED:
                of_run.append(Notice(f"failed:{s.run_id}", NoticeKind.RUN_FAILED, s.started_at, s.title, link))
            if s.state is RunState.DONE:
                of_run.append(Notice(f"done:{s.run_id}", NoticeKind.RUN_DONE, s.started_at, s.title, link))
            found += [
                replace(n, run_id=s.run_id, run_title=s.title, run_title_en=s.title_en, run_title_ar=s.title_ar)
                for n in of_run
            ]
        found.sort(key=lambda n: (n.at, n.notice_id), reverse=True)
        return tuple(replace(n, read=n.notice_id in self._read) for n in found)

    def design_basis(self, workflow_id: str, template_id: str) -> Sequence[BasisSection]:
        workflow = next((w for w in _WORKFLOWS if w.workflow_id == workflow_id), None)
        if workflow is None:
            raise GatewayError(f"no workflow {workflow_id}")
        if template_id not in workflow.templates:
            raise GatewayError(f"template {template_id} does not fit {workflow_id}")
        return _basis()

    def report_html(self, run_id: str, lang: str = "") -> str:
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
        inputs: Mapping[str, str] | None = None,
    ) -> str:
        sections = self._checked_start(workflow_id, template_id, model_file, basis, confirmed)
        workflow = next(w for w in _WORKFLOWS if w.workflow_id == workflow_id)
        run_id = f"run-demo-{next(self._ids)}"
        summary = RunSummary(
            run_id,
            workflow.workflow_id,
            f"{workflow.title} (demo)",
            RunState.RUNNING,
            self._now,
            model_file.strip(),
            title_en=f"{workflow.title} (demo)",
            title_ar=f"{workflow.title_ar} (تجريبي)" if workflow.title_ar else "",
        )
        steps = tuple(
            StepView(
                f"s{i}", t, StepState.RUNNING if i == 1 else StepState.PENDING, started_at=self._now if i == 1 else None
            )
            for i, t in enumerate(_STEP_TITLES, 1)
        )
        goal = f"demo: {workflow.description[:1].lower()}{workflow.description[1:]} on {model_file.strip()}"
        self._details[run_id] = RunDetail(summary, steps, mode, template_id=template_id, goal=goal, tasks=_tasks(steps))
        self._live[run_id] = time.monotonic()
        self._eng[run_id] = eng.started(run_id, self._now)
        self._projects.assign(run_id)
        self._log(run_id, "journal", "event", f"run started, basis frozen ({len(sections)} sections confirmed)")
        return run_id

    def _checked_start(
        self, workflow_id: str, template_id: str, model_file: str, basis: dict[str, str], confirmed: Sequence[str]
    ) -> Sequence[BasisSection]:
        """The demo's refusals of a start, raised in words; the confirmed basis sections when it would start."""
        sections = self.design_basis(workflow_id, template_id)
        if not model_file.strip():
            raise GatewayError("choose a model file")
        for section in sections:
            if section.section_id not in confirmed:
                raise GatewayError(f"confirm the section: {section.title}")
            for v in section.values:
                raw = basis.get(v.name, v.value).strip()
                _check_value(v.label, raw, choices=v.choices, minimum=v.minimum, maximum=v.maximum)
        return sections

    def propose_run(self, text: str, answers: Mapping[str, str]) -> RunProposal:
        """The demo reads no message: the app's fixed questions, with the demo project's model files."""
        project = self.active_project()
        files = [f.path for f in project.models()] if project is not None else []
        return fixed_proposal(
            answers,
            workflows=self.workflows(),
            model_files=files,
            last=self.last_run(answers.get("workflow", "")),
            modes=self.run_modes(),
            model_note="demo data: no language model reads the message",
        )

    def run_summary(self, run_id: str, lang: str = "") -> AgentReply:
        raise not_linked("run_summary")  # the thread's fixed sentences draw the demo's runs

    def deliver(self, draft_name: str, target: str) -> str:
        raise not_linked("deliver")  # the demo writes no drafts

    def project_memory(self) -> MemoryView:
        raise not_linked("project_memory")  # the demo keeps no project memory

    def correct_fact(self, old: str, new: str) -> None:
        raise not_linked("correct_fact")

    def forget_fact(self, text: str) -> None:
        raise not_linked("forget_fact")

    def converse(self, conversation_id: str, text: str, open_models: Sequence[str] = ()) -> AgentReply:
        raise not_linked("converse")  # no agent reads the demo's messages: the fixed questions

    def last_run(self, workflow_id: str = "") -> LastRun | None:
        """The newest demo run of this workflow (any workflow when none is named), as 'same as last time'."""
        for summary in self.runs():
            if workflow_id and summary.workflow_id != workflow_id:
                continue
            detail = self.run(summary.run_id)
            if detail is None:
                continue
            return LastRun(
                summary.run_id, summary.workflow_id, "", summary.model_file, detail.mode, {}, summary.started_at
            )
        return None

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
        try:
            self._checked_start(workflow_id, template_id, model_file, basis, confirmed)
        except GatewayError as exc:
            return str(exc)
        return ""

    def advance(self, run_id: str) -> None:
        """Demo only: move a started run one step on. At the approval step it asks the engineer and waits."""
        self._live[run_id] = time.monotonic()
        d = self._detail(run_id)
        if d.summary.state is not RunState.RUNNING or d.inputs:
            return
        steps = list(d.steps)
        current = next((i for i, st in enumerate(steps) if st.state in (StepState.RUNNING, StepState.WAITING)), None)
        if current is None:
            return
        title = steps[current].title
        steps[current] = replace(
            steps[current], state=StepState.DONE, tier=DecisionTier.RULE, seconds=1.0, thoughts=_thoughts(title)
        )
        self._log(run_id, "journal", "event", f"step done: {title}")
        self._record_step(run_id, steps[current].step_id, title, current)
        if title == "Dry run":
            self._add_preview(
                PreviewSummary(
                    f"pv-{run_id}-model",
                    run_id,
                    steps[current].step_id,
                    "Model after the dry run (demo)",
                    PreviewKind.MODEL,
                    "model/frames",
                    "etabs-mcp",
                    d.summary.model_file,
                    self._now,
                ),
                model=True,
            )
        inputs = d.inputs
        if current + 1 < len(steps):
            nxt = steps[current + 1]
            if nxt.title == "Approval":
                request = f"inp-{run_id}"
                self._inputs[request] = InputRequestView(
                    request,
                    run_id,
                    "Which change set should the run apply? (demo)",
                    "demo: the dry run found two ways to change the members at the shared joint.",
                    (
                        InputField(
                            "demo_choice",
                            "Change set",
                            choices=("demo-option-a", "demo-option-b"),
                            choice_notes=("demo: both members at the joint", "demo: each member alone"),
                            suggested="demo-option-a",
                        ),
                    ),
                    step_id=nxt.step_id,
                    asked_by="demo decision point: edit_cycle_engineer_turn",
                    suggestions=(
                        "demo: both members at the joint (demo-option-a); confidence 0.74; by demo-openrouter",
                    ),
                )
                inputs = (*inputs, request)
                steps[current + 1] = replace(
                    nxt, state=StepState.WAITING, tier=DecisionTier.ENGINEER, started_at=self._now
                )
                self._log(run_id, "journal", "event", f"input requested {request}")
            else:
                steps[current + 1] = replace(nxt, state=StepState.RUNNING, started_at=self._now)
        self._details[run_id] = replace(d, steps=tuple(steps), tasks=_tasks(steps), inputs=inputs)
        self._refresh_pending(run_id)
        state = self._details[run_id].summary.state
        active = {RunState.WAITING: Actor.ENGINEER, RunState.RUNNING: Actor.EXECUTOR}.get(state)
        self._eng[run_id] = replace(self._eng[run_id], active=active)
        if self._details[run_id].summary.state is RunState.DONE:
            self._live.pop(run_id, None)
            self._log(run_id, "journal", "event", "run done")

    def _record_step(self, run_id: str, step_id: str, title: str, index: int) -> None:
        """Demo only: what a finished step adds to the run's record: its time, the hand-offs and the model calls."""
        e = self._eng.setdefault(run_id, RunEngineering(run_id))
        model = self.team().leader or eng.LEADER
        executor = self.team().provider_of(Actor.EXECUTOR) or eng.EXECUTOR
        handoffs = (
            Handoff(
                self._now, HandoffKind.SUBTASK, Actor.LEADER, Actor.EXECUTOR, model, title, f"demo: {title}", step_id
            ),
            Handoff(
                self._now,
                HandoffKind.RESULT,
                Actor.EXECUTOR,
                Actor.LEADER,
                executor,
                f"{title}: done",
                f"demo: {title.lower()} done",
                step_id,
            ),
            Handoff(
                self._now,
                HandoffKind.REVIEW,
                Actor.LEADER,
                Actor.EXECUTOR,
                model,
                "Review: accepted",
                f"demo: the result of {title.lower()} is used",
                step_id,
                accepted=True,
            ),
        )
        self._eng[run_id] = replace(
            e,
            timeline=(*e.timeline, TimelineEntry(self._now, Actor.EXECUTOR, title, 1000, step_id)),
            handoffs=e.handoffs + handoffs,
        )
        self._usage.extend(eng.step_usage(run_id, step_id, title, self._now, index))

    # ---- engineering of a run ---------------------------------------------------------------------------------------
    def run_engineering(self, run_id: str) -> RunEngineering:
        self._detail(run_id)
        e = self._eng.get(run_id, RunEngineering(run_id))
        if e.verdicts and not e.check_counts:  # the demo stands in for the harness, which gives its counts with them
            tally = tuple((s, sum(1 for v in e.verdicts if v.status is s)) for s in CheckStatus)
            e = replace(e, check_counts=(CheckCounts(tally),))
        return e

    def restore_revision(self, run_id: str, revision: int, engineer: str) -> None:
        """D-2: the engineer chooses to restore a saved revision. The run must not be writing."""
        d = self._detail(run_id)
        name = self._engineer(engineer)
        if d.summary.state is RunState.RUNNING:
            raise GatewayError("pause the run first: a revision is restored only while nothing writes to the model")
        e = self.run_engineering(run_id)
        found = next((r for r in e.revisions if r.revision == revision and r.restorable), None)
        if found is None:
            raise GatewayError(f"no saved revision {revision} to restore in this run")
        restored = ModelRevision(
            revision,
            RevisionRole.RESTORED,
            self._now,
            found.program,
            found.fingerprint,
            found.file_sha256,
            f"restored by {name}",
        )
        programs = tuple(
            replace(
                p, revision=revision, fingerprint=found.fingerprint, in_sync=p.program == found.program, dirty=False
            )
            if p.program == found.program
            else replace(p, in_sync=False, note=f"fed from {found.program} before the restore: refresh it")
            for p in e.programs
        )
        self._eng[run_id] = replace(e, revisions=(*e.revisions, restored), programs=programs)
        self._log(run_id, "journal", "answer", f"revision {revision} restored by {name}")

    def run_modes(self) -> tuple[PermissionMode, ...]:
        return tuple(PermissionMode)

    def stop_modes(self) -> tuple[StopMode, ...]:
        return (StopMode.PAUSE, StopMode.CANCEL)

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

    def answer_input(self, request_id: str, values: dict[str, str], engineer: str, *, shown_sha256: str) -> None:
        view = self._inputs.get(request_id)
        if view is None:
            raise GatewayError(f"no input request {request_id}")
        if shown_sha256 != _shown_hash(view.title, view.fields):
            raise GatewayError("the page was shown for another version of this request: open it again")
        for f in view.fields:
            raw = values.get(f.name, "").strip()
            if not f.required and not raw:
                continue
            if f.field_kind is FieldKind.FILE:
                if not raw:
                    raise GatewayError(f"{f.label}: required")
                if f.accept and not raw.lower().endswith(f.accept):
                    raise GatewayError(f"{f.label}: one of {', '.join(f.accept)}")
                continue
            _check_value(f.label, raw, choices=f.choices, minimum=f.minimum, maximum=f.maximum)
        name = self._engineer(engineer)
        del self._inputs[request_id]
        d = self._detail(view.run_id)
        self._details[view.run_id] = replace(d, inputs=tuple(i for i in d.inputs if i != request_id))
        self._refresh_pending(view.run_id)
        self._log(view.run_id, "journal", "answer", f"input {request_id} by {name}")

    def attach_file(self, request_id: str, field: str, name: str, data: bytes) -> None:
        view = self._inputs.get(request_id)
        if view is None:
            raise GatewayError(f"no input request {request_id}")
        spec = next((f for f in view.fields if f.name == field and f.field_kind is FieldKind.FILE), None)
        if spec is None:
            raise GatewayError(f"{field}: not a file field")
        if spec.accept and not name.lower().endswith(spec.accept):
            raise GatewayError(f"{spec.label}: one of {', '.join(spec.accept)}")
        if not data:
            raise GatewayError(f"{spec.label}: the file is empty")
        # the harness copies the file into the run folder; the demo keeps only its name and size
        self._log(view.run_id, "journal", "event", f"file attached to {request_id}: {name} ({len(data)} bytes)")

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

    def sign_off(self, run_id: str, engineer: str, exceptions: dict[str, str], *, shown_sha256: str) -> None:
        d = self._detail(run_id)
        if not d.awaiting_sign_off:
            raise GatewayError("nothing to sign off")
        if shown_sha256 != _shown_hash(run_id, d.checks):
            raise GatewayError("the page was shown for another version of this request: open it again")
        name = self._engineer(engineer)
        for check in d.checks:
            if check.verdict is not Verdict.PASSED and not exceptions.get(check.check_id, "").strip():
                raise GatewayError(f"{check.title}: accepting it needs a written reason")
        self._details[run_id] = replace(d, awaiting_sign_off=False, signed_by=name, signed_at=self._now)
        self._refresh_pending(run_id)
        accepted = sorted(k for k, v in exceptions.items() if v.strip())
        self._log(run_id, "journal", "answer", f"signed off by {name}; exceptions: {', '.join(accepted) or 'none'}")

    # ---- skills -----------------------------------------------------------------------------------------------------
    def skills(self) -> Sequence[SkillView]:
        return self._skills.skills()

    def skill(self, name: str) -> SkillView | None:
        return self._skills.skill(name)

    def skill_file(self, name: str, path: str) -> str:
        return self._skills.skill_file(name, path)

    def add_skill(self, kind: SkillSourceKind, location: str, data: bytes | None = None) -> Sequence[SkillView]:
        return self._skills.add_skill(kind, location, data)

    def set_skill_enabled(self, name: str, enabled: bool) -> None:
        self._skills.set_skill_enabled(name, enabled)

    def set_skill_links(self, name: str, workflows: Sequence[str], roles: Sequence[SkillRole]) -> None:
        self._skills.set_skill_links(name, workflows, roles)

    def remove_skill(self, name: str) -> None:
        self._skills.remove_skill(name)

    def validate_skill(self, name: str) -> SkillView:
        return self._skills.validate_skill(name)

    def validate_skills(self) -> Sequence[SkillView]:
        return self._skills.validate_skills()

    def skill_loads(self, run_id: str | None = None, skill: str | None = None) -> Sequence[SkillLoad]:
        if run_id is not None:
            self._detail(run_id)
        return self._skills.skill_loads(run_id, skill)

    def doctor(self) -> Sequence[DoctorRow]:
        installed = self.skills()
        enabled = [s for s in installed if s.enabled]
        broken = [s for s in installed if s.errors]
        state = "error" if broken else ("ok" if enabled else "idle")
        detail = f"{len(enabled)} of {len(installed)} enabled, {len(broken)} with errors"
        return (*super().doctor(), DoctorRow("skills", str(len(installed)), state, detail))

    # ---- projects ---------------------------------------------------------------------------------------------------
    def projects(self) -> Sequence[ProjectView]:
        return self._projects.projects()

    def project(self, project_id: str) -> ProjectView | None:
        return self._projects.project(project_id)

    def active_project(self) -> ProjectView | None:
        return self._projects.active()

    def create_project(self, name: str, folder: str) -> str:
        return self._projects.create(name, folder)

    def open_project(self, project_id: str) -> None:
        self._projects.open(project_id)

    def link_project_file(self, project_id: str, path: str) -> None:
        self._projects.link(project_id, path)

    def add_project_file(self, project_id: str, name: str, data: bytes) -> ProjectFile:
        return self._projects.add(project_id, name, data)

    def unlink_project_file(self, project_id: str, path: str) -> None:
        self._projects.unlink(project_id, path)

    def forget_project(self, project_id: str) -> None:
        self._projects.forget(project_id)

    def workspace(self) -> str:
        active = self._projects.active()
        return active.folder if active else ""

    def open_workspace(self, path: str) -> None:
        super().open_workspace(path)  # the same path rules
        self._projects.open_folder(path)

    def settings(self) -> SettingsView:
        view = super().settings()
        folders = tuple(p.folder for p in self._projects.projects())[:5]  # the five most recently opened
        return replace(
            view, workspace=self.workspace(), config_path=self.workspace() + r"\harness.toml", recent_workspaces=folders
        )

    # ---- the link, the settings file and this copy -------------------------------------------------------------------
    def connection(self) -> ConnectionView:
        return replace(self._link, offline=self._offline)

    def reconnect(self) -> ConnectionView:
        if self._link.state is LinkState.DISCONNECTED:
            self._link = ConnectionView(LinkState.CONNECTED, self._now)
            self._log("", "doctor", "event", "harness reached again")
        return self.connection()

    def drop_connection(self, detail: str = "demo: the harness process stopped answering") -> None:
        """Demo only: show the interface as it looks when the harness cannot be reached."""
        self._link = ConnectionView(LinkState.DISCONNECTED, self._now, detail)
        self._log("", "doctor", "event", "harness not reachable: " + detail)

    def export_settings(self) -> dict[str, object]:
        return settings_file.export(self)

    def import_settings(self, data: dict[str, object]) -> Sequence[str]:
        changes = settings_file.apply(self, data)
        self._log("", "settings", "event", f"settings imported: {len(changes)} changes")
        return changes

    def about(self) -> AboutView:
        commits = {c.server: c.commit for c in catalogs().values()}
        components = tuple(Component(p.name, "demo", commits.get(p.part_id, p.commit)) for p in PARTS)
        return AboutView(
            app_version=app_version(),
            engine_version="demo",
            config_path=self.workspace() + r"\harness.toml",
            data_folder=self.workspace() + r"\.eng",
            log_folder=self.workspace() + r"\.eng\logs",
            components=components,
            update_note="demo",
        )
