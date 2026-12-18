"""Audit log: the journal and the servers' audit records in one list, filtered by run, exported as CSV."""

from __future__ import annotations

import csv
import io
from collections.abc import Callable, Sequence

from nicegui import ui

from eng_ui.context import UiContext
from eng_ui.gateway import AuditEntry
from eng_ui.i18n import event_word, source_word
from eng_ui.screens._common import badge_column, button, empty, page_header, run_title, stamp, table


def to_csv(entries: Sequence[AuditEntry]) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(("at", "run_id", "source", "kind", "text"))
    for e in entries:
        writer.writerow((e.at.isoformat(), e.run_id, e.source, e.kind, e.text))
    return out.getvalue()


def audit(ctx: UiContext) -> None:
    gw = ctx.gateway
    chosen: dict[str, str] = {"run": "", "source": "", "text": ""}

    def visible() -> list[AuditEntry]:
        needle = chosen["text"].casefold()
        return [
            e
            for e in gw.audit(chosen["run"] or None)
            if (not chosen["source"] or e.source == chosen["source"])
            and (not needle or needle in f"{e.run_id} {e.source} {e.kind} {e.text}".casefold())
        ]

    def export() -> None:
        name = f"audit-{chosen['run'] or 'all'}.csv"
        ui.download.content(to_csv(visible()), name, media_type="text/csv")

    with page_header(ctx.tr("audit.title"), ctx.tr("audit.subtitle")):
        button(ctx.tr("audit.export"), kind="secondary", icon="download", on_click=export)

    def search(value: object) -> None:
        chosen["text"] = str(value or "")
        view.refresh()

    ui.input(ctx.tr("audit.search"), on_change=lambda e: search(e.value)).props("outlined dense clearable").classes(
        "w-full max-w-md q-mb-sm"
    ).mark("audit-search")

    @ui.refreshable
    def view() -> None:
        with ui.row().classes("gap-2 q-mb-md").mark("audit-filter"):
            for run_id, label in (("", ctx.tr("audit.all")), *((r.run_id, run_title(ctx, r)) for r in gw.runs())):
                ui.button(label, on_click=picker("run", run_id), color=None).props("unelevated no-caps").classes(
                    "eng-pill" + (" is-active" if chosen["run"] == run_id else "")
                )
        sources = sorted({e.source for e in gw.audit()})
        with ui.row().classes("gap-2 q-mb-md").mark("audit-source"):
            for source, label in (("", ctx.tr("audit.all_sources")), *((x, source_word(x, ctx.lang)) for x in sources)):
                ui.button(label, on_click=picker("source", source), color=None).props("unelevated no-caps").classes(
                    "eng-pill" + (" is-active" if chosen["source"] == source else "")
                ).mark(f"source-{source or 'all'}")
        entries = visible()
        # a run is named by its title; the id stays in search and CSV
        titles = {r.run_id: run_title(ctx, r) for r in gw.runs()}
        if not entries:
            empty(ctx.tr("audit.empty"))
            return
        data: list[dict[str, object]] = [
            {
                "i": i,
                "at": stamp(e.at),
                "run": titles.get(e.run_id, ctx.tr("notices.run")) if e.run_id else "-",
                "run_id": e.run_id,  # kept in the row's data, not shown
                "source": source_word(e.source, ctx.lang),
                "source_key": "idle" if e.source == "journal" else "info",
                "kind": event_word(e.kind, ctx.lang),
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
            mono_columns=("at", "kind"),
        )
        grid.props("wrap-cells").classes("eng-audit")  # a long event text wraps in its cell, the time never
        badge_column(grid, "source")

    def picker(key: str, value: str) -> Callable[[], None]:
        def pick() -> None:
            chosen[key] = value
            view.refresh()

        return pick

    view()
