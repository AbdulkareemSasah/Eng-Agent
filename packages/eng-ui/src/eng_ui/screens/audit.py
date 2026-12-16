"""Audit log: the journal and the servers' audit records in one list, filtered by run, exported as CSV."""

from __future__ import annotations

import csv
import io
from collections.abc import Callable, Sequence

from nicegui import ui

from eng_ui.context import UiContext
from eng_ui.gateway import AuditEntry
from eng_ui.screens._common import badge_column, button, empty, page_header, stamp, table


def to_csv(entries: Sequence[AuditEntry]) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(("at", "run_id", "source", "kind", "text"))
    for e in entries:
        writer.writerow((e.at.isoformat(), e.run_id, e.source, e.kind, e.text))
    return out.getvalue()


def audit(ctx: UiContext) -> None:
    gw = ctx.gateway
    chosen: dict[str, str] = {"run": ""}

    def export() -> None:
        name = f"audit-{chosen['run'] or 'all'}.csv"
        ui.download.content(to_csv(gw.audit(chosen["run"] or None)), name, media_type="text/csv")

    with page_header(ctx.tr("audit.title"), ctx.tr("audit.subtitle")):
        button(ctx.tr("audit.export"), kind="secondary", icon="download", on_click=export)

    @ui.refreshable
    def view() -> None:
        with ui.row().classes("gap-2 q-mb-md").mark("audit-filter"):
            for run_id, label in (("", ctx.tr("audit.all")), *((r.run_id, r.title) for r in gw.runs())):
                ui.button(label, on_click=picker(run_id)).props("unelevated no-caps").classes(
                    "eng-pill" + (" is-active" if chosen["run"] == run_id else "")
                )
        entries = gw.audit(chosen["run"] or None)
        if not entries:
            empty(ctx.tr("audit.empty"))
            return
        data: list[dict[str, object]] = [
            {
                "i": i,
                "at": stamp(e.at),
                "run": e.run_id,
                "source": e.source,
                "source_key": "idle" if e.source == "journal" else "info",
                "kind": e.kind,
                "text": e.text,
            }
            for i, e in enumerate(entries)
        ]
        grid = table(
            [
                ("at", ctx.tr("col.at")),
                ("run", ctx.tr("col.run")),
                ("source", ctx.tr("col.source")),
                ("kind", ctx.tr("col.kind_event")),
                ("text", ctx.tr("col.text")),
            ],
            data,
            row_key="i",
            mono_columns=("at", "run", "kind"),
        )
        badge_column(grid, "source")

    def picker(run_id: str) -> Callable[[], None]:
        def pick() -> None:
            chosen["run"] = run_id
            view.refresh()

        return pick

    view()
