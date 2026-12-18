"""Profile, the system check, the workflow catalog and the first-run guide."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from nicegui import ui

from eng_ui.context import UiContext
from eng_ui.gateway import ConnState, DoctorRow, GatewayError
from eng_ui.screens._common import (
    act,
    act_busy,
    badge,
    badge_column,
    button,
    card,
    conn_badge,
    details,
    empty,
    go,
    mono,
    note,
    notify_error,
    notify_ok,
    page_header,
    table,
    workflow_purpose,
    workflow_title,
)
from eng_ui.skills import SkillView


def profile(ctx: UiContext) -> None:
    gw = ctx.gateway
    current = gw.profile()
    page_header(ctx.tr("profile.title"), ctx.tr("profile.subtitle"))
    with card().classes("max-w-2xl gap-4"):
        name = ui.input(ctx.tr("engineer"), value=current.name).props("outlined").classes("w-full").mark("profile-name")
        role = (
            ui.input(ctx.tr("profile.role"), value=current.role)
            .props("outlined")
            .classes("w-full")
            .mark("profile-role")
        )

        def save() -> None:
            try:
                gw.save_profile(str(name.value or ""), str(role.value or ""))
            except GatewayError as exc:
                notify_error(str(exc))
                return
            ctx.engineer = str(name.value or "").strip()
            notify_ok(ctx)

        button(ctx.tr("save"), kind="primary", icon="save", on_click=save).mark("profile-save")
    note(ctx.tr("profile.note"))


def doctor(ctx: UiContext) -> None:
    gw = ctx.gateway
    rows: dict[str, list[dict[str, object]]] = {"rows": []}

    @ui.refreshable
    def results() -> None:
        if not rows["rows"]:
            empty(ctx.tr("doctor.empty"), "health_and_safety")
            return
        grid = table(
            [
                ("area", ctx.tr("doctor.area")),
                ("name", ctx.tr("settings.name")),
                ("state", ctx.tr("col.state")),
                ("detail", ctx.tr("doctor.detail")),
            ],
            rows["rows"],
            row_key="i",
            mono_columns=("name", "detail"),
        )
        badge_column(grid, "state")

    found: list[DoctorRow] = []

    def check() -> None:
        found[:] = gw.doctor()

    def run() -> None:
        rows["rows"] = [
            {
                "i": i,
                "area": ctx.tr(f"area.{r.area}"),
                "name": r.name,
                "state": ctx.tr(f"check.{r.state}"),
                "state_key": r.state,
                "detail": r.detail,
            }
            for i, r in enumerate(found)
        ]
        results.refresh()

    with page_header(ctx.tr("doctor.title"), ctx.tr("doctor.subtitle")):
        drop = getattr(gw, "drop_connection", None)
        if ctx.demo and callable(drop):

            def lose() -> None:
                drop()
                ui.navigate.reload()

            button(ctx.tr("link.simulate"), kind="ghost", icon="link_off", on_click=lose).mark("doctor-drop")
        doctor_button = button(ctx.tr("doctor.run"), kind="primary", icon="health_and_safety").mark("doctor-run")

        async def run_busy() -> None:
            await act_busy(ctx, doctor_button, check, run)

        doctor_button.on_click(run_busy)
    results()


def workflows(ctx: UiContext) -> None:
    gw = ctx.gateway
    page_header(ctx.tr("workflows.title"), ctx.tr("workflows.subtitle"))
    installed = gw.skills()
    for w in gw.workflows():
        with card().classes("q-mb-md").mark(f"workflow-{w.workflow_id}"):
            with ui.row().classes("w-full items-start justify-between no-wrap"):
                with ui.column().classes("gap-1"):
                    ui.label(workflow_title(ctx, w)).classes("eng-h2")
                    with ui.row().classes("items-center gap-2"):
                        badge(w.server, "info")
                    purpose = workflow_purpose(ctx, w)
                    if purpose:
                        ui.label(purpose).classes("eng-body eng-muted")
                    _workflow_skills(ctx, w.workflow_id, installed)

                button(
                    ctx.tr("workflows.start"),
                    kind="secondary",
                    icon="play_arrow",
                    on_click=_starter(ctx, w.workflow_id),
                ).mark(f"start-{w.workflow_id}")
            if w.note:
                note(w.note, kind="warn")
            for template in w.templates or (w.template_id,):
                with ui.expansion(ctx.tr("workflows.template", t=template)).classes("w-full eng-expansion"):
                    for sec in gw.design_basis(w.workflow_id, template):
                        ui.label(sec.title).classes("eng-label eng-muted q-mt-sm")
                        for v in sec.values:
                            with ui.row().classes("w-full items-center no-wrap gap-3"):
                                ui.label(v.label).classes("eng-body col")
                                mono(v.value or "-")
                                if v.unit:
                                    mono(v.unit, muted=True)
                                badge(ctx.tr(f"source.{v.source}"), "idle")
            with details(ctx).mark(f"details-workflow-{w.workflow_id}"):
                mono(w.workflow_id)


def _workflow_skills(ctx: UiContext, workflow_id: str, installed: Sequence[SkillView]) -> None:
    """The skills linked to this workflow, and how many more any workflow may load on a trigger."""
    linked = [s for s in installed if workflow_id in s.workflows]
    anywhere = sum(1 for s in installed if s.enabled and not s.workflows)
    with ui.row().classes("items-center gap-1").mark(f"workflow-skills-{workflow_id}"):
        ui.icon("school").classes("eng-muted")
        ui.label(ctx.tr("skills.for_workflow")).classes("eng-small eng-muted")
        for skill in linked:
            button(skill.name, kind="ghost", small=True, on_click=go(f"/skills/{skill.name}")).classes(
                "eng-mono" + ("" if skill.enabled else " eng-subtle")
            )
        if not linked:
            ui.label(ctx.tr("skills.none_linked")).classes("eng-small eng-subtle")
        ui.label(ctx.tr("skills.any_workflow", n=anywhere)).classes("eng-small eng-subtle")


def _starter(ctx: UiContext, workflow_id: str) -> Callable[[], None]:
    def start() -> None:
        ctx.next_workflow = workflow_id
        ui.navigate.to("/runs/new")

    return start


def welcome(ctx: UiContext) -> None:
    """Three steps: a model provider (optional in phase 1), the programs and their servers, then the profile."""
    gw = ctx.gateway
    step = {"n": 1}

    @ui.refreshable
    def body() -> None:
        state = gw.setup_state()
        page_header(ctx.tr("welcome.title"), ctx.tr("welcome.subtitle"))
        with ui.row().classes("gap-2 q-mb-md"):
            for n, key in ((1, "welcome.provider"), (2, "welcome.programs"), (3, "welcome.profile")):
                badge(f"{n} · {ctx.tr(key)}", "running" if n == step["n"] else ("ok" if n < step["n"] else "idle"))
        with card().classes("max-w-3xl gap-4").mark(f"welcome-step-{step['n']}"):
            if step["n"] == 1:
                ui.label(ctx.tr("welcome.provider_text")).classes("eng-body")
                for p in gw.providers():
                    with ui.row().classes("w-full items-center no-wrap gap-2"):
                        mono(p.name).classes("col")
                        conn_badge(ctx, p.state.value)
                        button(
                            ctx.tr("test"),
                            kind="secondary",
                            small=True,
                            on_click=_tester(ctx, p.name, body.refresh),
                        ).mark(f"welcome-test-{p.name}")
                button(ctx.tr("providers.add"), kind="ghost", icon="add", on_click=go("/providers/new"))
                if not state.provider_ok:
                    note(ctx.tr("welcome.provider_optional"))
            elif step["n"] == 2:
                ui.label(ctx.tr("welcome.programs_text")).classes("eng-body")
                for prog in gw.programs():
                    with ui.column().classes("w-full gap-1"):
                        with ui.row().classes("w-full items-center no-wrap gap-2"):
                            ui.label(prog.program).classes("eng-body col")
                            if prog.server:
                                mono(prog.server, muted=True)
                                conn_badge(ctx, prog.server_state.value)
                        with details(ctx).mark(f"details-program-{prog.program}"):
                            mono(prog.version)
                with ui.row().classes("gap-2"):
                    button(
                        ctx.tr("programs.scan"),
                        kind="secondary",
                        icon="radar",
                        on_click=lambda: act(ctx, gw.scan_programs, body.refresh),
                    )
                    button(
                        ctx.tr("test_all"),
                        kind="secondary",
                        icon="network_check",
                        on_click=lambda: act(ctx, gw.check_servers, body.refresh),
                    )
                    button(ctx.tr("connectors.title"), kind="ghost", on_click=go("/connectors"))
                if not state.server_ok:
                    note(ctx.tr("welcome.no_server"), kind="warn")
            else:
                ui.label(ctx.tr("welcome.profile_text")).classes("eng-body")
                name = (
                    ui.input(ctx.tr("engineer"), value=gw.profile().name)
                    .props("outlined")
                    .classes("w-full")
                    .mark("welcome-name")
                )

                def finish() -> None:
                    try:
                        gw.save_profile(str(name.value or ""), gw.profile().role)
                        gw.finish_setup()
                    except GatewayError as exc:
                        notify_error(str(exc))
                        return
                    ctx.engineer = str(name.value or "").strip()
                    notify_ok(ctx)
                    ui.navigate.to("/runs/new")

            with ui.row().classes("gap-2 q-mt-sm"):
                if step["n"] > 1:
                    button(ctx.tr("back"), kind="ghost", on_click=_mover(step, -1, body.refresh)).mark("welcome-back")
                if step["n"] < 3:
                    button(ctx.tr("next"), kind="primary", on_click=_mover(step, 1, body.refresh)).mark("welcome-next")
                else:
                    button(ctx.tr("welcome.finish"), kind="primary", icon="play_arrow", on_click=finish).mark(
                        "welcome-finish"
                    )
                button(ctx.tr("welcome.skip"), kind="ghost", on_click=_skipper(ctx)).mark("welcome-skip")
        if state.server_ok and any(p.state is ConnState.CONNECTED for p in gw.providers()):
            note(ctx.tr("welcome.ready"))

    body()


def _tester(ctx: UiContext, name: str, refresh: Callable[[], object]) -> Callable[[], None]:
    def test() -> None:
        act(ctx, lambda: ctx.gateway.test_provider(name), refresh)

    return test


def _mover(step: dict[str, int], delta: int, refresh: Callable[[], object]) -> Callable[[], None]:
    def move() -> None:
        step["n"] = max(1, min(3, step["n"] + delta))
        refresh()

    return move


def _skipper(ctx: UiContext) -> Callable[[], None]:
    def skip() -> None:
        ctx.gateway.finish_setup()
        ui.navigate.to("/")

    return skip
