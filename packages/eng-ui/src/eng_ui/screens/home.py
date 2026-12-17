"""Home: what waits on the engineer first, then every run."""

from __future__ import annotations

from nicegui import ui

from eng_ui.context import UiContext
from eng_ui.screens._common import (
    badge_column,
    button,
    card,
    empty,
    go,
    open_rows,
    page_header,
    section,
    stamp,
    state_badge,
    table,
)


def home(ctx: UiContext) -> None:
    gw = ctx.gateway
    runs = list(gw.runs())
    with page_header(ctx.tr("nav.home"), ctx.tr("home.subtitle")):
        button(ctx.tr("nav.new_run"), kind="primary", icon="add", on_click=go("/runs/new"))

    if not gw.setup_state().done:
        with (
            card(raised=True).classes("q-mb-md").mark("home-guide"),
            ui.row().classes("w-full items-center no-wrap gap-3"),
        ):
            ui.icon("flag").classes("is-info text-2xl")
            with ui.column().classes("gap-1 col"):
                ui.label(ctx.tr("welcome.title")).classes("eng-h2")
                ui.label(ctx.tr("home.guide")).classes("eng-small eng-muted")
            button(ctx.tr("home.open_guide"), kind="primary", on_click=go("/welcome")).mark("open-guide")

    active = gw.active_project()
    if active is None:
        with (
            card(raised=True).classes("q-mb-md").mark("home-no-project"),
            ui.row().classes("w-full items-center no-wrap gap-3"),
        ):
            ui.icon("folder_off").classes("is-waiting text-2xl")
            ui.label(ctx.tr("home.no_project")).classes("eng-body col")
            button(ctx.tr("projects.new"), kind="primary", on_click=go("/projects/new")).mark("home-new-project")
    else:
        with ui.row().classes("w-full items-center no-wrap gap-2 q-mb-md").mark("home-project"):
            ui.icon("folder_special").classes("eng-muted")
            ui.label(ctx.tr("home.in_project", name=active.name)).classes("eng-body")
            button(ctx.tr("projects.files"), kind="ghost", small=True, on_click=go(f"/projects/{active.project_id}"))

    stopped = [r for r in runs if (d := gw.run(r.run_id)) is not None and d.reconcile]
    if stopped:
        with card(raised=True).classes("q-mb-md").mark("home-interrupted"):
            with ui.row().classes("w-full items-center no-wrap gap-3"):
                ui.icon("restart_alt").classes("is-waiting text-2xl")
                with ui.column().classes("gap-1 col"):
                    ui.label(ctx.tr("home.interrupted", n=len(stopped))).classes("eng-h2")
                    ui.label(ctx.tr("home.interrupted_hint")).classes("eng-small eng-muted")
            for r in stopped:
                with ui.row().classes("w-full items-center no-wrap gap-2"):
                    ui.label(r.title).classes("eng-body col ellipsis")
                    button(ctx.tr("home.recover"), kind="primary", small=True, on_click=go(f"/runs/{r.run_id}")).mark(
                        f"recover-{r.run_id}"
                    )

    section(ctx.tr("home.pending"))
    waiting = [r for r in runs if r.pending]
    if not waiting:
        empty(ctx.tr("home.nothing_pending"), "task_alt")
    with ui.grid(columns="repeat(auto-fill, minmax(320px, 1fr))").classes("w-full gap-4"):
        for r in waiting:
            detail = gw.run(r.run_id)
            with card().classes("eng-pending-card"):
                with ui.row().classes("w-full items-start justify-between no-wrap"):
                    with ui.column().classes("gap-1"):
                        ui.label(r.title).classes("eng-h2")
                        ui.label(r.model_file).classes("eng-mono eng-muted")
                    state_badge(ctx, r.state.value)
                ui.label(ctx.tr("home.pending_count", n=r.pending)).classes("eng-small eng-muted")
                for request_id in detail.inputs if detail else ():
                    asked = gw.input_request(request_id)
                    if asked is not None:
                        with ui.row().classes("items-center gap-2 no-wrap").mark(f"home-ask-{request_id}"):
                            ui.icon("help").classes("eng-accent")
                            ui.label(asked.title).classes("eng-body ellipsis")
                with ui.row().classes("gap-2"):
                    if detail:
                        for request_id in detail.approvals:
                            button(
                                ctx.tr("run.open_approval"),
                                kind="primary",
                                small=True,
                                on_click=go(f"/approvals/{request_id}"),
                            )
                        for request_id in detail.inputs:
                            button(
                                ctx.tr("run.open_input"),
                                kind="secondary",
                                small=True,
                                on_click=go(f"/inputs/{request_id}"),
                            )
                        if detail.awaiting_sign_off:
                            button(
                                ctx.tr("run.sign_off"),
                                kind="primary",
                                small=True,
                                on_click=go(f"/runs/{r.run_id}/sign-off"),
                            )
                    button(
                        ctx.tr("run.title"),
                        kind="ghost",
                        small=True,
                        on_click=go(f"/runs/{r.run_id}"),
                    )

    section(ctx.tr("home.runs"))
    if not runs:
        empty(ctx.tr("home.none"))
        return
    rows: list[dict[str, object]] = [
        {
            "run_id": r.run_id,
            "title": r.title,
            "state": ctx.tr(f"state.{r.state.value}"),
            "state_key": r.state.value,
            "started": stamp(r.started_at),
            "model": r.model_file,
        }
        for r in runs
    ]
    grid = table(
        [
            ("title", ctx.tr("col.run")),
            ("state", ctx.tr("col.state")),
            ("started", ctx.tr("col.started")),
            ("model", ctx.tr("col.model")),
        ],
        rows,
        row_key="run_id",
        mono_columns=("started", "model"),
        clickable=True,
    ).mark("home-runs")
    badge_column(grid, "state")
    open_rows(grid, "title", lambda row: ui.navigate.to(f"/runs/{row['run_id']}"))
