from __future__ import annotations

from nicegui import ui

from eng_ui.context import UiContext
from eng_ui.screens._common import heading, stamp, table


def audit(ctx: UiContext) -> None:
    gw = ctx.gateway
    heading(ctx.tr("audit.title"))
    choices = {"": ctx.tr("audit.all"), **{r.run_id: r.title for r in gw.runs()}}

    @ui.refreshable
    def rows(run_id: str) -> None:
        data: list[dict[str, object]] = [
            {"i": i, "at": stamp(e.at), "run": e.run_id, "source": e.source, "text": e.text}
            for i, e in enumerate(gw.audit(run_id or None))
        ]
        table(
            [
                ("at", ctx.tr("col.at")),
                ("run", ctx.tr("col.run")),
                ("source", ctx.tr("col.source")),
                ("text", ctx.tr("col.text")),
            ],
            data,
            row_key="i",
        )

    ui.select(
        choices, label=ctx.tr("audit.filter"), value="", on_change=lambda e: rows.refresh(str(e.value or ""))
    ).classes("max-w-sm")
    rows("")
