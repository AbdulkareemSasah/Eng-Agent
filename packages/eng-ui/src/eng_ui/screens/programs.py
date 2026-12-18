"""Engineering programs on this computer: what the scan found, its version and folder, the server that drives it and
that server's state. A version counts as supported only with a live acceptance record (ADR-0019)."""

from __future__ import annotations

from collections.abc import Callable

from nicegui import ui

from eng_ui.context import UiContext
from eng_ui.demo_system import PROGRAM_NAMES
from eng_ui.screens._common import act, badge, button, card, conn_badge, empty, mono, note, page_header, section


def _adder(ctx: UiContext, server: str, program: str) -> Callable[[], None]:
    def add() -> None:
        ctx.next_server = (server, program)
        ui.navigate.to("/connectors/new")

    return add


def programs(ctx: UiContext) -> None:
    gw = ctx.gateway

    @ui.refreshable
    def body() -> None:
        found = gw.programs()
        configured = {e.name for e in gw.servers()}
        with page_header(ctx.tr("programs.title"), ctx.tr("programs.subtitle")):
            button(
                ctx.tr("programs.scan"),
                kind="primary",
                icon="radar",
                on_click=lambda: act(ctx, gw.scan_programs, body.refresh),
            ).mark("programs-scan")
        if not found:
            empty(ctx.tr("programs.none"), "desktop_access_disabled")
        else:
            source = found[0].source
            note(
                ctx.tr("programs.demo" if source == "demo" else "programs.real"),
                kind="warn" if source == "demo" else "info",
            )
            with card().classes("gap-0 q-py-sm"):
                for p in found:
                    with ui.row().classes("eng-row w-full items-center no-wrap gap-3").mark(f"program-{p.program}"):
                        ui.icon("apps").classes("eng-muted text-xl")
                        with ui.column().classes("gap-1 col"):
                            with ui.row().classes("items-center gap-2"):
                                ui.label(p.program).classes("eng-body text-weight-bold")
                                mono(p.version or "-")
                            mono(p.path or "-", muted=True).classes("ellipsis")
                        if not p.tested_live:
                            badge(ctx.tr("programs.not_tested"), "warn")
                        if not p.server:
                            ui.label(ctx.tr("programs.no_server")).classes("eng-small eng-muted")
                        elif p.server in configured:
                            mono(p.server)
                            conn_badge(ctx, p.server_state.value)
                        else:
                            mono(p.server, muted=True)
                            button(
                                ctx.tr("connectors.add"),
                                kind="ghost",
                                small=True,
                                on_click=_adder(ctx, p.server, p.program),
                            ).mark(f"add-server-{p.program}")
        missing = [name for name in PROGRAM_NAMES if name not in {p.program for p in found}]
        if missing:
            section(ctx.tr("programs.missing"))
            with ui.row().classes("gap-2"):
                for name in missing:
                    badge(name, "idle")

    body()
