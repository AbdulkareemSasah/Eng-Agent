"""Run view: the goal and the agent's task list, state and progress, the questions the agent asks inline, each step
with how it was decided and what the agent did inside it, the drawings and models it produced, and the controls the
harness accepts. The view follows the run live and redraws only when something changed, so an answer being typed
into an ask card or an open panel is kept."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime

from nicegui import ui

from eng_ui.context import UiContext
from eng_ui.gateway import (
    Check,
    GatewayError,
    ReconcileQuestion,
    RunDetail,
    RunState,
    StepState,
    StepView,
    StopMode,
    TaskState,
    Thought,
    ThoughtKind,
    Verdict,
)
from eng_ui.i18n_requests import shown
from eng_ui.screens._common import (
    STEP_ICONS,
    act,
    badge,
    badge_column,
    button,
    card,
    details,
    empty,
    go,
    linked_or_note,
    ltr,
    mono,
    note,
    notify_error,
    notify_ok,
    page_header,
    reconcile_title,
    remember_name,
    run_title,
    section,
    serves,
    stamp,
    state_badge,
    step_title,
    table,
    task_title,
)
from eng_ui.screens.ask import ask_card
from eng_ui.screens.previews import preview_cards
from eng_ui.screens.run_activity import run_activity_panel
from eng_ui.screens.run_engineering import (
    ACTOR_ICONS,
    TABS,
    agent_panel,
    changes_panel,
    checks_panel,
    programs_panel,
    quantities_panel,
    results_panel,
    usage_panel,
)
from eng_ui.screens.skills import run_skills_panel


def mode_label_key(detail: RunDetail) -> str:
    """The label key for a run's mode: the harness's own mode when it names the run, else the interface mode."""
    if detail.harness_mode == "autonomous_logged":
        return "mode.autonomous_logged"
    return f"mode.{detail.mode.value}"


_LIVE = (RunState.RUNNING, RunState.WAITING)
TASK_ICONS = {
    TaskState.DONE: ("check_circle", "is-done"),
    TaskState.RUNNING: ("autorenew", "is-running"),
    TaskState.NEXT: ("radio_button_unchecked", "is-pending"),
    TaskState.FAILED: ("cancel", "is-failed"),
}
THOUGHT_ICONS = {
    ThoughtKind.RULE: "rule",
    ThoughtKind.THOUGHT: "psychology",
    ThoughtKind.TOOL_CALL: "build",
    ThoughtKind.TOOL_RESULT: "output",
    ThoughtKind.DECISION: "alt_route",
}


def _goal(ctx: UiContext, detail: RunDetail) -> None:
    """What the run is for, and the agent's tasks toward it: done, running, next."""
    if not detail.goal and not detail.tasks:
        return
    with card().mark("run-goal"):
        if detail.goal:
            with ui.row().classes("items-start no-wrap gap-3"):
                ui.icon("flag").classes("eng-accent text-xl q-mt-xs")
                with ui.column().classes("gap-0"):
                    ui.label(ctx.tr("run.goal")).classes("eng-label eng-muted")
                    ui.label(detail.goal).classes("eng-body").mark("run-goal-text")
        if detail.tasks:
            finished = sum(1 for t in detail.tasks if t.state is TaskState.DONE)
            with ui.row().classes("w-full items-center justify-between"):
                ui.label(ctx.tr("run.tasks")).classes("eng-label eng-muted")
                ui.label(ctx.tr("run.tasks_progress", done=finished, total=len(detail.tasks))).classes(
                    "eng-small eng-muted"
                )
            with ui.column().classes("w-full gap-1"):
                for i, task in enumerate(detail.tasks):
                    icon, state_class = TASK_ICONS[task.state]
                    with ui.row().classes("items-center no-wrap gap-2").mark(f"task-{i}-{task.state.value}"):
                        ui.icon(icon).classes(f"{state_class} text-lg")
                        ui.label(task_title(ctx, task)).classes(
                            "eng-body" + (" text-weight-bold" if task.state is TaskState.RUNNING else "")
                        )
                        ui.label(ctx.tr(f"task.{task.state.value}")).classes(f"eng-small {state_class}")


def _thoughts(ctx: UiContext, step: StepView) -> None:
    """What the agent did inside the step, in order; folded until the engineer opens it."""
    with (
        ui.expansion(ctx.tr("run.thoughts", n=len(step.thoughts)), icon="psychology")
        .classes("w-full eng-expansion")
        .mark(f"thoughts-{step.step_id}"),
        ui.column().classes("w-full gap-2"),
    ):
        for thought in step.thoughts:
            _thought(ctx, thought)


def _thought(ctx: UiContext, thought: Thought) -> None:
    with ui.row().classes("eng-thought w-full items-start no-wrap gap-2"):
        ui.icon(THOUGHT_ICONS[thought.kind]).classes("eng-muted text-base q-mt-xs")
        with ui.column().classes("gap-0 col"):
            with ui.row().classes("items-center gap-2"):
                ui.label(ctx.tr(f"thought.{thought.kind.value}")).classes("eng-label eng-muted")
                if thought.tool:
                    mono(thought.tool, muted=True)
                if thought.ms is not None:
                    ui.label(f"+{thought.ms} ms").classes("eng-mono eng-subtle eng-small")
            text = ui.label(thought.text).classes("eng-small" + (" eng-mono" if thought.tool else ""))
            if thought.kind is ThoughtKind.THOUGHT:
                text.classes("eng-muted")


def _waiting_cards(ctx: UiContext, detail: RunDetail, refresh: Callable[[], object]) -> None:
    """What waits on the engineer, at the top of Overview: a data request keeps its own form here; an approval or
    the sign-off shows its essentials and a secondary button to its page (the routes stay; the header's first
    request button is the screen's one primary action)."""
    gw = ctx.gateway
    for request_id in detail.approvals:
        try:
            view = gw.approval(request_id)
        except GatewayError:
            view = None
        with card(raised=True).classes("q-mb-md").mark(f"waiting-approval-{request_id}"):
            ui.label(shown(view.title, ctx.lang) if view is not None else ctx.tr("approval.title")).classes("eng-h2")
            if view is not None and view.host_model:
                mono(view.host_model, muted=True).classes("eng-small")
            button(
                ctx.tr("run.open_approval"),
                kind="secondary",
                icon="how_to_reg",
                small=True,
                on_click=go(f"/approvals/{request_id}"),
            )
    for request_id in detail.inputs:
        with ui.column().classes("w-full gap-3 q-mb-md").mark(f"waiting-input-{request_id}"):
            input_view = gw.input_request(request_id)
            if input_view is not None:
                ask_card(ctx, input_view, refresh, compact=True)
    if detail.awaiting_sign_off:
        passed = sum(1 for c in detail.checks if c.verdict is Verdict.PASSED)
        with card(raised=True).classes("q-mb-md").mark("waiting-signoff"):
            ui.label(ctx.tr("run.sign_off")).classes("eng-h2")
            if detail.checks:
                ui.label(ctx.tr("signoff.summary", passed=passed, total=len(detail.checks))).classes("eng-body")
            button(
                ctx.tr("run.sign_off"),
                kind="secondary",
                icon="draw",
                small=True,
                on_click=go(f"/runs/{detail.summary.run_id}/sign-off"),
            )


@contextmanager
def _marked_section(ctx: UiContext, name: str, label_key: str = "") -> Iterator[None]:
    """One stacked section of a consolidated tab, under its heading and its old ``tab-<name>`` marker."""
    with ui.column().classes("w-full gap-3").mark(f"tab-{name}"):
        section(ctx.tr(label_key or f"eng.tab.{name}"))
        yield


def _elapsed_text(ctx: UiContext, started_at: datetime) -> str:
    """Seconds since the journaled start, by this clock; never negative, and nothing is worked out beyond that."""
    now = datetime.now(UTC) if started_at.tzinfo else datetime.now()
    seconds = max(0, int((now - started_at).total_seconds()))
    return ltr(ctx.tr("run.step_elapsed", seconds=seconds))


def _step_row(
    ctx: UiContext, run_id: str, live: bool, step: StepView, refresh: Callable[[], object], current: bool = False
) -> None:
    gw = ctx.gateway
    icon, state_class = STEP_ICONS[step.state.value]
    row = ui.row().classes("eng-row w-full items-start no-wrap" + (" eng-step-current" if current else ""))
    row.mark(f"step-{step.step_id}", "step-current") if current else row.mark(f"step-{step.step_id}")
    with row:
        ui.icon(icon).classes(f"{state_class} text-xl q-mt-xs")
        with ui.column().classes("gap-1 col"):
            with ui.row().classes("items-center gap-2"):
                ui.label(step_name(ctx, step)).classes("eng-body text-weight-bold").mark("step-title")
                ui.label(ctx.tr(f"state.{step.state.value}")).classes(f"eng-small {state_class}")
                if step.server:
                    ui.label(step.server).classes("eng-small eng-muted").mark("step-server")
            if step.detail:
                ui.label(step.detail).classes("eng-small eng-muted")
            for warning in step.warnings:
                with ui.row().classes("items-center gap-1 no-wrap is-warn"):
                    ui.icon("warning").classes("text-sm")
                    ui.label(warning).classes("eng-small")
            if step.thoughts:
                _thoughts(ctx, step)
            if step.inputs or step.result or step.checks or step_name(ctx, step) != step.title:
                with (
                    ui.expansion(ctx.tr("run.details")).classes("w-full eng-expansion").mark(f"details-{step.step_id}")
                ):
                    _step_detail(ctx, step)
        with ui.row().classes("items-center gap-3 no-wrap"):
            if step.tier is not None:
                badge(ctx.tr(f"tier.{step.tier.value}"), "idle")
            if current and live and step.started_at is not None:
                started_at = step.started_at
                elapsed = ui.label(_elapsed_text(ctx, started_at)).classes("eng-mono eng-muted").mark("step-elapsed")
                timers: list[ui.timer] = []

                def tick_elapsed() -> None:
                    if elapsed.is_deleted:
                        if timers:
                            timers[0].deactivate()
                        return
                    elapsed.text = _elapsed_text(ctx, started_at)

                timers.append(ui.timer(1.0, tick_elapsed))
            if step.seconds:  # only a duration the harness gave; an instant step shows none
                ui.label(ltr(f"{step.seconds:g} s")).classes("eng-mono eng-muted").mark("step-seconds")
            if step.state is StepState.FAILED:
                button(
                    ctx.tr("run.retry"),
                    kind="ghost",
                    icon="replay",
                    small=True,
                    on_click=lambda: act(ctx, lambda: gw.retry_step(run_id, step.step_id), refresh),
                )
            if step.state in (StepState.WAITING, StepState.PENDING) and live:
                button(
                    ctx.tr("run.take_over"),
                    kind="ghost",
                    small=True,
                    on_click=lambda: act(ctx, lambda: gw.take_over(run_id, step.step_id), refresh),
                )


VERDICT_STATE = {Verdict.PASSED: "ok", Verdict.FAILED: "error", Verdict.NEEDS_ENGINEER: "waiting"}


def step_name(ctx: UiContext, step: StepView) -> str:
    """The workflow's title of the step in the interface's language, else in the other one, else its identifier."""
    return step_title(ctx, step)


def _step_detail(ctx: UiContext, step: StepView) -> None:
    """The step's identifier when a title is shown, what it read (result references), produced, and its checks."""
    if step_name(ctx, step) != step.title:
        with ui.row().classes("items-center gap-2"):
            ui.label(ctx.tr("run.step_id")).classes("eng-label eng-muted")
            mono(step.title).classes("eng-ref").mark("step-id")
    if step.inputs:
        with ui.row().classes("items-center gap-2"):
            ui.label(ctx.tr("run.inputs")).classes("eng-label eng-muted")
            for ref in step.inputs:
                mono(ref).classes("eng-ref")
    if step.result:
        with ui.row().classes("items-center gap-2"):
            ui.label(ctx.tr("run.result")).classes("eng-label eng-muted")
            ui.label(step.result).classes("eng-small")
    if step.checks:
        checks_table(ctx, step.checks)


def checks_table(ctx: UiContext, checks: Sequence[Check]) -> None:
    rows: list[dict[str, object]] = [
        {
            "id": c.check_id,
            "title": c.title,
            "verdict": ctx.tr(f"verdict.{c.verdict.value}"),
            "verdict_key": VERDICT_STATE[c.verdict],
            "ratio": c.ratio,
            "clause": c.clause,
        }
        for c in checks
    ]
    grid = table(
        [
            ("title", ctx.tr("col.check")),
            ("verdict", ctx.tr("col.verdict")),
            ("ratio", ctx.tr("col.ratio")),
            ("clause", ctx.tr("col.clause")),
        ],
        rows,
        row_key="id",
        mono_columns=("ratio", "clause"),
    )
    badge_column(grid, "verdict")


def reconcile_card(ctx: UiContext, run_id: str, q: ReconcileQuestion, refresh: Callable[[], object]) -> None:
    """After a stop, a write whose outcome is partial or unknown is asked of the engineer before the run resumes."""
    gw = ctx.gateway
    with card(raised=True).classes("q-mt-md").mark(f"reconcile-{q.step_id}"):
        note(ctx.tr("run.reconcile_q", step=reconcile_title(ctx, q), status=ctx.tr(f"write.{q.status}")), kind="warn")
        if q.detail:
            ui.label(q.detail).classes("eng-small eng-muted")
        engineer = (
            ui.input(ctx.tr("engineer"), value=ctx.engineer)
            .props("outlined dense")
            .classes("w-full max-w-sm")
            .mark(f"reconcile-engineer-{q.step_id}")
        )

        def answer(applied: bool) -> None:
            try:
                gw.answer_reconcile(run_id, q.step_id, applied=applied, engineer=str(engineer.value or ""))
            except GatewayError as exc:
                notify_error(str(exc))
                return
            remember_name(ctx, str(engineer.value or ""))
            notify_ok(ctx)
            refresh()

        with ui.row().classes("gap-2"):
            button(ctx.tr("run.applied"), kind="primary", on_click=lambda: answer(True)).mark(f"applied-{q.step_id}")
            button(ctx.tr("run.not_applied"), kind="secondary", on_click=lambda: answer(False)).mark(
                f"not-applied-{q.step_id}"
            )


def run_view(ctx: UiContext, run_id: str) -> None:
    gw = ctx.gateway

    def report() -> None:
        try:
            content = gw.report_html(run_id, ctx.lang)
        except GatewayError as exc:
            notify_error(str(exc))
            return
        ui.download.content(content, f"{run_id}-report.html", media_type="text/html")

    shown: dict[str, object] = {"state": None, "tab": "overview"}

    def current() -> object:
        # The live check polls from a timer, outside any panel: a refused read reads as None here and is
        # shown as a note where the panel is drawn, not on every poll.
        detail = gw.run(run_id)
        try:
            previews = tuple(gw.previews(run_id))
        except GatewayError:
            previews = None
        try:
            engineering = gw.run_engineering(run_id) if detail is not None else None
        except GatewayError:
            engineering = None
        return (detail, previews, engineering)

    @ui.refreshable
    def body() -> None:
        shown["state"] = current()
        detail = gw.run(run_id)
        if detail is None:
            page_header(ctx.tr("run.title"), back=(ctx.tr("back"), "/"))
            empty(ctx.tr("run.not_found"), "search_off")
            return
        s = detail.summary
        live = s.state in _LIVE
        subtitle = f"{ctx.tr(mode_label_key(detail))} · {ctx.tr('run.started')} {ltr(stamp(s.started_at))}"
        with (
            page_header(run_title(ctx, s), subtitle, back=(ctx.tr("back"), "/")),
            ui.row().classes("items-center gap-2"),
        ):
            badge(
                ctx.tr(mode_label_key(detail)),
                "warn" if detail.harness_mode == "autonomous_logged" or detail.mode.value == "production" else "info",
            )
            state_badge(ctx, s.state.value)
            if detail.draft:
                badge(ctx.tr("run.draft"), "waiting").mark("run-draft")
            else:
                badge(ctx.tr("run.signed"), "ok").mark("run-signed")
            button(ctx.tr("run.report"), kind="secondary", icon="description", small=True, on_click=report).mark(
                "run-report"
            )

        done = sum(1 for step in detail.steps if step.state in (StepState.DONE, StepState.SKIPPED))
        total = len(detail.steps)
        with card():
            with ui.row().classes("w-full items-center justify-between"):
                ui.label(s.model_file).classes("eng-mono")
                if total:  # never '0 of 0 steps'
                    ui.label(ctx.tr("run.progress", done=done, total=total)).classes("eng-small eng-muted")
            if total:
                with ui.element("div").classes("eng-progress w-full"):
                    ui.element("div").style(f"width: {100 * done / total:.0f}%")

            if s.state is RunState.WAITING:
                key = "run.waiting_note" if detail.approvals or detail.inputs else "run.sign_off_note"
                note(ctx.tr(key))  # the waiting card at the top of Overview holds the button that opens it
            elif s.state is RunState.FAILED:
                note(ctx.tr("run.failed_note"), kind="error")
                failed = next((st for st in detail.steps if st.state is StepState.FAILED), None)
                if failed is not None:  # where it stopped, in his language; the raw text stays behind Details
                    ui.label(ctx.tr("reply.failed_at", step=step_name(ctx, failed))).classes("eng-body")
                if detail.error:
                    with details(ctx):
                        mono(detail.error, muted=True).classes("eng-small").mark("run-error")
            elif s.state is RunState.PAUSED:
                note(ctx.tr("run.paused_note"))
            if not detail.draft and detail.signed_at is not None:
                ui.label(ctx.tr("run.signed_by", name=detail.signed_by, at=stamp(detail.signed_at))).classes(
                    "eng-small eng-muted"
                )
            eng = linked_or_note(ctx, lambda: gw.run_engineering(run_id))
            if eng is not None and eng.active is not None:
                team = linked_or_note(ctx, gw.team)
                with ui.row().classes("items-center gap-2").mark("run-active"):
                    ui.icon(ACTOR_ICONS[eng.active]).classes("eng-accent")
                    ui.label(ctx.tr("eng.agent.now", actor=ctx.tr(f"actor.{eng.active.value}"))).classes("eng-small")
                    if team is not None and eng.active.value in ("leader", "executor"):
                        mono(team.provider_of(eng.active), muted=True).classes("eng-small")

        made: dict[str, ui.tab] = {}
        # A tab shows only when the gateway serves something in it; a section whose part is not served is left out.
        tab_probes: dict[str, Callable[[], object]] = {
            "engineering": lambda: gw.run_engineering(run_id),
            "skills": lambda: gw.skill_loads(run_id=run_id),
            "usage": lambda: gw.usage(run_id=run_id),
            "audit": lambda: gw.audit(run_id),
            "previews": lambda: gw.previews(run_id),
        }
        for name, probe in tab_probes.items():
            if f"tab:{name}" not in ctx.served:
                ctx.served[f"tab:{name}"] = serves(probe)
        is_served = {name: ctx.served[f"tab:{name}"] for name in tab_probes}
        tab_visible = {
            "overview": True,
            "deliverables": is_served["engineering"] or is_served["previews"],
            "activity": is_served["engineering"] or is_served["skills"] or is_served["audit"],
            "usage": is_served["usage"],
        }
        hidden = {name for name, shown_tab in tab_visible.items() if not shown_tab}

        def keep(event: object) -> None:
            value = getattr(event, "value", None)  # a name from the page, the tab element when set from here
            shown["tab"] = (
                value if isinstance(value, str) else next((n for n, t in made.items() if t is value), "overview")
            )

        with (
            ui.tabs(on_change=keep)
            .props("dense no-caps align=left")
            .classes("eng-tabs w-full q-mt-md")
            .mark("run-tabs") as tabs
        ):
            for name in TABS:
                if name in hidden:
                    continue
                made[name] = ui.tab(name, label=ctx.tr(f"eng.tab.{name}")).mark(f"tab-{name}")
        opened = made.get(str(shown["tab"]), made["overview"])
        tabs.value = opened
        with ui.tab_panels(tabs, value=opened).classes("w-full eng-tab-panels"):
            with ui.tab_panel("overview").classes("q-px-none"):
                _overview(ctx, run_id, detail, live, body.refresh)
            if "deliverables" not in hidden:
                with ui.tab_panel("deliverables").classes("q-px-none"):
                    if is_served["engineering"]:
                        panel_eng = linked_or_note(ctx, lambda: gw.run_engineering(run_id))
                        if panel_eng is not None:
                            # the checks first, with their summary line; then the model changes, the results
                            with _marked_section(ctx, "checks"):
                                checks_panel(ctx, run_id, panel_eng)
                            with _marked_section(ctx, "changes"):
                                changes_panel(ctx, run_id, panel_eng)
                            with _marked_section(ctx, "results"):
                                results_panel(ctx, panel_eng)
                            with _marked_section(ctx, "quantities"):
                                quantities_panel(ctx, panel_eng)
                    if is_served["previews"]:
                        previews = linked_or_note(ctx, lambda: gw.previews(run_id)) or ()
                        if previews:
                            with ui.column().classes("w-full gap-3").mark("tab-previews"):
                                section(ctx.tr("run.previews"), ctx.tr("results.count", n=len(previews)))
                                preview_cards(ctx, previews)
            if "activity" not in hidden:
                with ui.tab_panel("activity").classes("q-px-none"):
                    panel_eng = (
                        linked_or_note(ctx, lambda: gw.run_engineering(run_id)) if is_served["engineering"] else None
                    )
                    entries = linked_or_note(ctx, lambda: gw.audit(run_id)) if is_served["audit"] else None
                    run_activity_panel(ctx, run_id, panel_eng, entries, detail.steps)
                    if panel_eng is not None:  # sync state, revisions and restore; the agent's team, handoffs,
                        # gates and assumptions: what the timeline does not list
                        programs_panel(ctx, run_id, panel_eng, body.refresh, messages=False)
                        agent_panel(ctx, panel_eng, calls=False)
                    if is_served["skills"]:
                        with _marked_section(ctx, "skills"):
                            run_skills_panel(ctx, run_id)
            if "usage" not in hidden:
                with ui.tab_panel("usage").classes("q-px-none"):
                    usage_panel(ctx, run_id)

    def _overview(ctx: UiContext, run_id: str, detail: RunDetail, live: bool, refresh: Callable[[], object]) -> None:
        s = detail.summary
        _waiting_cards(ctx, detail, refresh)
        _goal(ctx, detail)
        for question in detail.reconcile:
            reconcile_card(ctx, run_id, question, refresh)

        if detail.servers:
            with ui.row().classes("w-full items-center gap-2").mark("run-servers"):
                ui.label(ctx.tr("run.servers")).classes("eng-label eng-muted")
                for server in detail.servers:
                    badge(f"{server.name} · {server.adapter}", "info").mark(f"run-server-{server.name}")

        if detail.steps:
            section(ctx.tr("col.step"))
            current_step = next(
                (st for st in detail.steps if st.state is StepState.RUNNING),
                next((st for st in detail.steps if st.state is StepState.WAITING), None),
            )
            with card().classes("gap-0 q-py-sm"):
                for step in detail.steps:
                    _step_row(ctx, run_id, live, step, refresh, current=step is current_step)
        else:  # no empty Step box: one line says what the run is doing
            ui.label(ctx.tr(f"run.doing.{s.state.value}")).classes("eng-body eng-muted q-mt-md").mark("run-no-steps")

        if live or s.state is RunState.PAUSED:
            section(ctx.tr("run.controls"))
            with ui.row().classes("gap-2"):
                if live:
                    supported = gw.stop_modes()  # offer only what the gateway can do (the harness cannot cancel)
                    if StopMode.PAUSE in supported:
                        button(
                            ctx.tr("run.pause"),
                            kind="secondary",
                            icon="pause",
                            on_click=lambda: act(ctx, lambda: gw.request_stop(run_id, StopMode.PAUSE), refresh),
                        )
                        ui.label(ctx.tr("run.pause_hint")).classes("eng-small eng-muted").mark("run-pause-hint")
                    if StopMode.CANCEL in supported:
                        button(
                            ctx.tr("run.cancel"),
                            kind="danger",
                            icon="stop",
                            on_click=lambda: act(ctx, lambda: gw.request_stop(run_id, StopMode.CANCEL), refresh),
                        )
                else:

                    def resume() -> None:
                        act(ctx, lambda: gw.resume(run_id), refresh)
                        resumed = gw.run(run_id)
                        if resumed is not None and resumed.summary.state in _LIVE:
                            timer.activate()

                    button(
                        ctx.tr("run.resume"),
                        kind="secondary" if detail.reconcile else "primary",
                        icon="play_arrow",
                        on_click=resume,
                    )

    def shown_state() -> RunState | None:
        state = shown["state"]
        if isinstance(state, tuple) and state and isinstance(state[0], RunDetail):
            return state[0].summary.state
        return None

    def follow() -> None:
        if current() != shown["state"]:
            body.refresh()
        if shown_state() not in _LIVE:
            timer.deactivate()

    body()
    timer = ui.timer(2.0, follow)  # live view; the linked gateway reads the journal on each tick
    if shown_state() not in _LIVE:
        timer.deactivate()
