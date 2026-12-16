"""Settings: read-only view of the harness configuration in v1. Editing ``harness.toml`` and keys stays in the
harness (``doctor``, keyring) until linking adds safe writers."""

from __future__ import annotations

from nicegui import ui

from eng_ui.context import UiContext
from eng_ui.screens._common import badge, card, field_pair, page_header, section


def settings(ctx: UiContext) -> None:
    s = ctx.gateway.settings()
    page_header(ctx.tr("settings.title"), ctx.tr("settings.subtitle"))

    section(ctx.tr("settings.general"))
    with card(), ui.grid(columns="repeat(auto-fill, minmax(220px, 1fr))").classes("w-full gap-6"):
        field_pair(ctx.tr("settings.workspace"), s.workspace, mono_value=True)
        field_pair(ctx.tr("settings.config"), s.config_path, mono_value=True)
        field_pair(ctx.tr("settings.engine"), s.engine_version, mono_value=True)
        field_pair(ctx.tr("settings.mode"), ctx.tr(f"mode.{s.default_mode.value}"))

    section(ctx.tr("settings.servers"))
    with card().classes("gap-0 q-py-sm"):
        for server in s.servers:
            with ui.row().classes("eng-row w-full items-center no-wrap").mark(f"server-{server.name}"):
                ui.icon("dns").classes("eng-muted text-xl")
                ui.label(server.name).classes("eng-mono text-weight-bold col")
                ui.label(server.version).classes("eng-mono eng-muted")
                if server.pinned:
                    badge(ctx.tr("settings.pinned"), "idle")
                if server.reachable is None:
                    badge(ctx.tr("settings.unchecked"), "idle")
                elif server.reachable:
                    badge(ctx.tr("server.ok"), "ok")
                else:
                    badge(ctx.tr("server.error"), "error")

    section(ctx.tr("settings.providers"))
    with card().classes("gap-0 q-py-sm"):
        for p in s.providers:
            with ui.row().classes("eng-row w-full items-center no-wrap").mark(f"provider-{p.name}"):
                ui.icon("hub").classes("eng-muted text-xl")
                with ui.column().classes("gap-1 col"):
                    ui.label(p.name).classes("eng-body text-weight-bold")
                    ui.label(p.base_url).classes("eng-mono eng-muted")
                ui.label(p.model).classes("eng-mono")
                if p.key_stored:
                    badge(ctx.tr("settings.key_stored"), "ok")
                else:
                    badge(ctx.tr("settings.key_missing"), "warn")

    section(ctx.tr("settings.policy"))
    with card().classes("gap-0 q-py-sm"):
        for point, tier in s.decision_policy.items():
            with ui.row().classes("eng-row w-full items-center no-wrap"):
                ui.label(point).classes("eng-mono col")
                badge(ctx.tr(f"tier.{tier.value}"), "info" if tier.value == "engineer" else "idle")
