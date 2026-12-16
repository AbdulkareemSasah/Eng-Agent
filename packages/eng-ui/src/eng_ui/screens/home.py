from __future__ import annotations

from nicegui import ui

from eng_ui.context import UiContext
from eng_ui.screens._common import heading, stamp, subheading, table


def home(ctx: UiContext) -> None:
    gw = ctx.gateway
    heading(ctx.tr("nav.home"))
    runs = list(gw.runs())

    subheading(ctx.tr("home.pending"))
    waiting = [r for r in runs if r.pending]
    if not waiting:
        ui.label(ctx.tr("home.nothing_pending")).classes("eng-muted")
    for r in waiting:
        detail = gw.run(r.run_id)
        with ui.row().classes("items-center gap-2"):
            ui.link(f"{r.title} · {r.pending}", f"/runs/{r.run_id}")
            if detail:
                for request_id in detail.approvals:
                    ui.link(ctx.tr("run.open_approval"), f"/approvals/{request_id}").classes("eng-small")
                for request_id in detail.inputs:
                    ui.link(ctx.tr("run.open_input"), f"/inputs/{request_id}").classes("eng-small")

    subheading(ctx.tr("home.runs"))
    if not runs:
        ui.label(ctx.tr("home.none")).classes("eng-muted")
        return
    rows: list[dict[str, object]] = [
        {
            "run_id": r.run_id,
            "title": r.title,
            "state": ctx.tr(f"state.{r.state.value}"),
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
    )
    grid.on("rowClick", lambda e: ui.navigate.to(f"/runs/{e.args[1]['run_id']}"))
