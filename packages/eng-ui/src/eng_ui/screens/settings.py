"""Settings: the workspace, the default permission mode, language and theme, and the way into every setup page.

Every change goes through the gateway, which writes ``harness.toml`` with the harness's own validation once linked
(docs/linking.md); keys and secret values go to the system key store, never to the file.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import PureWindowsPath

from nicegui import ui

from eng_ui.context import UiContext
from eng_ui.gateway import GatewayError, PermissionMode
from eng_ui.i18n import LANGS
from eng_ui.screens._common import act, badge, button, card, details, field_pair, note, page_header, section
from eng_ui.screens.maintenance import settings_files


def _folder_name(path: str) -> str:
    """The folder's own name, as the engineer knows it; the full path is behind Details."""
    return PureWindowsPath(path).name or path if path else ""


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

        section(ctx.tr("settings.workspace"), ctx.tr("settings.workspace_hint"))
        with card().classes("max-w-3xl gap-3"):
            with ui.row().classes("w-full items-center no-wrap gap-3"):
                ui.icon("folder").classes("eng-muted text-2xl")
                with ui.column().classes("gap-0 col"):
                    ui.label(_folder_name(s.workspace) or ctx.tr("settings.no_workspace")).classes("eng-h2").mark(
                        "workspace-name"
                    )
                    ui.label(ctx.tr("settings.workspace_is")).classes("eng-small eng-muted")
            with details(ctx).mark("details-workspace"):
                field_pair(ctx.tr("settings.folder"), s.workspace, mono_value=True)
                field_pair(ctx.tr("settings.config"), s.config_path, mono_value=True)
                field_pair(ctx.tr("settings.engine"), s.engine_version, mono_value=True)
            ui.label(ctx.tr("settings.open_another")).classes("eng-label eng-muted")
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
                    with ui.row().classes("w-full items-center no-wrap gap-2"):
                        ui.label(_folder_name(p)).classes("eng-body col").tooltip(p)
                        button(ctx.tr("open"), kind="ghost", small=True, on_click=_opener(ctx, p, body.refresh)).mark(
                            f"recent-{n}"
                        )

        section(ctx.tr("settings.general"))
        with card().classes("max-w-3xl gap-4"):
            try:
                name = gw.profile().name
            except GatewayError as exc:
                name, said = "", str(exc)
            else:
                said = ""
            with ui.row().classes("w-full items-center no-wrap gap-3").mark("settings-name"):
                with ui.column().classes("gap-0 col"):
                    ui.label(ctx.tr("settings.your_name")).classes("eng-label eng-muted")
                    ui.label(name or said or ctx.tr("settings.name_missing")).classes(
                        "eng-body" if name else "eng-body is-warn"
                    )
                ui.link(ctx.tr("answer.change"), "/profile").classes("eng-small").mark("settings-name-change")
            ui.label(ctx.tr("settings.your_name_hint")).classes("eng-small eng-subtle")
            ui.element("div").classes("eng-rule w-full")
            supported = gw.run_modes()  # a saved default the gateway cannot run shows as none chosen
            ui.label(ctx.tr("settings.mode")).classes("eng-label eng-muted")
            ui.radio(
                {m.value: ctx.tr(f"setup.mode_plain.{m.value}") for m in supported},
                value=(None if s.default_mode_raw else (s.default_mode.value if s.default_mode in supported else None)),
                on_change=lambda e: act(ctx, lambda: gw.set_default_mode(PermissionMode(str(e.value))), body.refresh),
            ).mark("default-mode")
            if PermissionMode.DRY_RUN not in supported:
                with ui.row().classes("items-center no-wrap gap-2").mark("default-mode-dry-run"):
                    badge(ctx.tr("setup.not_available"), "idle")
                    ui.label(ctx.tr("setup.dry_run_why")).classes("eng-small eng-muted")
            if s.default_mode_raw:
                note(ctx.tr("settings.mode.autonomous_note"), kind="warn").mark("default-mode-raw")
            ui.label(ctx.tr("settings.mode.scope")).classes("eng-small eng-subtle").mark("default-mode-note")
            ui.element("div").classes("eng-rule w-full")
            with ui.row().classes("items-center gap-4"):
                ui.label(ctx.tr("settings.language")).classes("eng-label eng-muted")

                def switch_lang(value: object) -> None:
                    ctx.lang = value if value in LANGS else ctx.lang
                    # Mirror Quasar's direction with the words at once; the reload below re-renders every
                    # screen in the new language and its root sets Quasar's lang the same way.
                    ui.run_javascript(
                        "if (window.Quasar) { Quasar.lang.set({"
                        f"rtl: {str(ctx.lang == 'ar').lower()}, isoName: '{'ar' if ctx.lang == 'ar' else 'en-US'}'"
                        "}); }"
                    )
                    ui.navigate.reload()

                ui.toggle(
                    {"ar": "العربية", "en": "English"}, value=ctx.lang, on_change=lambda e: switch_lang(e.value)
                ).props("dense no-caps unelevated toggle-color=none").classes("eng-seg").mark("settings-lang")

            def switch_dark(value: object) -> None:
                ctx.dark = bool(value)
                ui.dark_mode(ctx.dark)

            ui.switch(ctx.tr("settings.dark"), value=ctx.dark, on_change=lambda e: switch_dark(e.value)).props(
                "dense"
            ).mark("settings-dark")

        settings_files(ctx, body.refresh)

    body()
