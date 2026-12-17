"""Settings: the workspace, the default permission mode, language and theme, and the way into every setup page.

Every change goes through the gateway, which writes ``harness.toml`` with the harness's own validation once linked
(docs/linking.md); keys and secret values go to the system key store, never to the file.
"""

from __future__ import annotations

from collections.abc import Callable

from nicegui import ui

from eng_ui.context import UiContext
from eng_ui.gateway import ConnState, PermissionMode
from eng_ui.i18n import LANGS
from eng_ui.screens._common import act, button, card, clickable, field_pair, go, mono, note, page_header, section
from eng_ui.screens.maintenance import settings_files


def _opener(ctx: UiContext, path: str, refresh: Callable[[], object]) -> Callable[[], None]:
    def open_it() -> None:
        act(ctx, lambda: ctx.gateway.open_workspace(path), refresh)

    return open_it


def settings(ctx: UiContext) -> None:
    gw = ctx.gateway

    @ui.refreshable
    def body() -> None:
        s = gw.settings()
        page_header(ctx.tr("settings.title"), ctx.tr("settings.subtitle"))

        section(ctx.tr("settings.workspace"))
        with card().classes("max-w-3xl"):
            with ui.row().classes("w-full gap-10"):
                field_pair(ctx.tr("settings.workspace"), s.workspace, mono_value=True)
                field_pair(ctx.tr("settings.config"), s.config_path, mono_value=True)
                field_pair(ctx.tr("settings.engine"), s.engine_version, mono_value=True)
            with ui.row().classes("w-full items-start no-wrap gap-2"):
                path = (
                    ui.input(ctx.tr("settings.open_path"))
                    .props("outlined dense")
                    .classes("col eng-mono-input")
                    .mark("workspace-path")
                )
                button(
                    ctx.tr("settings.open"),
                    kind="secondary",
                    icon="folder_open",
                    on_click=lambda: act(ctx, lambda: gw.open_workspace(str(path.value or "")), body.refresh),
                ).mark("workspace-open")
            recent = [p for p in s.recent_workspaces if p != s.workspace]
            if recent:
                ui.label(ctx.tr("settings.recent")).classes("eng-label eng-muted")
                for n, p in enumerate(recent, 1):
                    with ui.row().classes("w-full items-center no-wrap"):
                        mono(p).classes("col")
                        button(ctx.tr("open"), kind="ghost", small=True, on_click=_opener(ctx, p, body.refresh)).mark(
                            f"recent-{n}"
                        )

        section(ctx.tr("settings.general"))
        with card().classes("max-w-3xl gap-4"):
            supported = gw.run_modes()  # a saved default the gateway cannot run shows as none chosen
            ui.select(
                {m.value: ctx.tr(f"mode.{m.value}") for m in supported},
                label=ctx.tr("settings.mode"),
                value=(None if s.default_mode_raw else (s.default_mode.value if s.default_mode in supported else None)),
                on_change=lambda e: act(ctx, lambda: gw.set_default_mode(PermissionMode(str(e.value))), body.refresh),
            ).props("outlined").classes("w-full").mark("default-mode")
            if s.default_mode_raw:
                note(ctx.tr("settings.mode.autonomous_note"), kind="warn").mark("default-mode-raw")
            ui.label(ctx.tr("settings.mode.scope")).classes("eng-small eng-subtle").mark("default-mode-note")
            with ui.row().classes("items-center gap-4"):
                ui.label(ctx.tr("settings.language")).classes("eng-label eng-muted")

                def switch_lang(value: object) -> None:
                    ctx.lang = value if value in LANGS else ctx.lang
                    ui.navigate.reload()

                ui.toggle(
                    {"ar": "العربية", "en": "English"}, value=ctx.lang, on_change=lambda e: switch_lang(e.value)
                ).props("dense no-caps unelevated toggle-color=none").classes("eng-seg")

        section(ctx.tr("settings.setup"))
        servers = gw.servers()
        providers = gw.providers()
        decisions = gw.decisions()
        tiles = (
            (
                "connectors.title",
                "/connectors",
                "dns",
                ctx.tr(
                    "connectors.count",
                    n=sum(1 for e in servers if e.state is ConnState.CONNECTED),
                    total=len(servers),
                ),
            ),
            ("programs.title", "/programs", "apps", ctx.tr("programs.count", n=len(gw.programs()))),
            ("providers.title", "/providers", "hub", ctx.tr("providers.count", n=len(providers))),
            (
                "decisions.title",
                "/decisions",
                "alt_route",
                ctx.tr("decisions.count", n=sum(1 for p in decisions.points if p.shadow), total=len(decisions.points)),
            ),
            ("profile.title", "/profile", "badge", gw.profile().name or ctx.tr("profile.unset")),
            ("doctor.title", "/doctor", "health_and_safety", ctx.tr("doctor.subtitle")),
            ("welcome.title", "/welcome", "flag", ctx.tr("welcome.subtitle")),
        )
        with ui.grid(columns="repeat(auto-fill, minmax(240px, 1fr))").classes("w-full gap-3"):
            for key, target, icon, line in tiles:
                with clickable(
                    ui.column().classes("eng-card eng-tile gap-1 cursor-pointer").mark(f"tile-{target}"),
                    go(target),
                ):
                    ui.icon(icon).classes("eng-muted text-2xl")
                    ui.label(ctx.tr(key)).classes("eng-body text-weight-bold")
                    ui.label(line).classes("eng-small eng-muted")

        settings_files(ctx, body.refresh)

    body()
