"""The whole platform on one page: each part, how far this interface reaches it, and where it shows.

Synapse, the Sasaah add-ins and the design core run inside their programs or as commands, outside the agent; they are
listed so the engineer sees the whole platform and what the interface does not drive, said plainly.
"""

from __future__ import annotations

from nicegui import ui

from eng_ui.catalog import catalog
from eng_ui.context import UiContext
from eng_ui.ecosystem import PARTS, Link, Part, PartKind
from eng_ui.screens._common import badge, button, card, conn_badge, go, page_header, section

LINK_STATES = {Link.LINKED: "ok", Link.SHOWN: "info", Link.OUTSIDE: "idle"}
KIND_ICONS = {
    PartKind.ENGINE: "memory",
    PartKind.SERVER: "dns",
    PartKind.LIBRARY: "terminal",
    PartKind.ADDIN: "extension",
    PartKind.CONTENT: "menu_book",
}


def _server_line(ctx: UiContext, part: Part) -> None:
    entry = next((s for s in ctx.gateway.servers() if s.name == part.part_id), None)
    found = catalog(part.part_id)
    with ui.row().classes("items-center gap-2"):
        if entry is None:
            badge(ctx.tr("eco.not_added"), "idle").mark(f"eco-state-{part.part_id}")
        else:
            conn_badge(ctx, entry.state.value).mark(f"eco-state-{part.part_id}")
            ui.label(ctx.tr("eco.tools_on", n=len(entry.tools))).classes("eng-small eng-muted")
        if found is not None:
            ui.label(ctx.tr("eco.tools_all", n=len(found.tools), sets=len(found.toolsets))).classes(
                "eng-small eng-subtle"
            )
    if entry is None:
        button(
            ctx.tr("eco.add_server"),
            kind="secondary",
            small=True,
            icon="add",
            on_click=lambda: _add(ctx, part),
        ).mark(f"eco-add-{part.part_id}")


def _add(ctx: UiContext, part: Part) -> None:
    ctx.next_server = (part.part_id, part.program)
    ui.navigate.to("/connectors/new")


def _part_card(ctx: UiContext, part: Part) -> None:
    with card().classes("gap-2").mark(f"part-{part.part_id}"):
        with ui.row().classes("w-full items-start justify-between no-wrap gap-2"):
            with ui.row().classes("items-center gap-2 no-wrap"):
                ui.icon(KIND_ICONS[part.kind]).classes("eng-muted text-xl")
                ui.label(part.name).classes("eng-h2")
            badge(ctx.tr(f"eco.link.{part.link.value}"), LINK_STATES[part.link])
        ui.label(ctx.tr(f"eco.part.{part.part_id}")).classes("eng-body eng-muted")
        with ui.row().classes("items-center gap-3 eng-small eng-subtle"):
            ui.label(ctx.tr(f"eco.kind.{part.kind.value}"))
            if part.program:
                ui.label(part.program).classes("eng-mono")
            ui.label(f"{part.repo} @ {part.commit}").classes("eng-mono")
        if part.kind is PartKind.SERVER:
            _server_line(ctx, part)
        if part.route != "/ecosystem":
            button(ctx.tr("eco.open"), kind="ghost", small=True, icon="arrow_outward", on_click=go(part.route)).mark(
                f"eco-open-{part.part_id}"
            )


def ecosystem(ctx: UiContext) -> None:
    page_header(ctx.tr("eco.title"), ctx.tr("eco.subtitle"))
    with ui.row().classes("gap-2 q-mb-md"):
        for link in Link:
            n = sum(1 for p in PARTS if p.link is link)
            badge(f"{ctx.tr(f'eco.link.{link.value}')}: {n}", LINK_STATES[link]).mark(f"eco-count-{link.value}")
    for kind in PartKind:
        parts = [p for p in PARTS if p.kind is kind]
        if not parts:
            continue
        section(ctx.tr(f"eco.group.{kind.value}"))
        with ui.grid(columns="repeat(auto-fill, minmax(360px, 1fr))").classes("w-full gap-4"):
            for part in parts:
                _part_card(ctx, part)
