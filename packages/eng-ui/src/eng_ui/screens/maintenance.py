"""Looking after this copy: the interface's log, the diagnostics file, the settings file, working offline, and what
version runs with which parts.

The diagnostics file holds what the engineer would send when asking for help: this copy's versions, the doctor's
findings, the settings without any secret or key, and the interface's log. It is saved on the engineer's own machine;
the interface never sends it anywhere.
"""

from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime

from nicegui import events, ui

from eng_ui import applog
from eng_ui.context import UiContext
from eng_ui.gateway import GatewayError, HarnessGateway
from eng_ui.i18n import source_word
from eng_ui.screens._common import (
    act,
    button,
    card,
    details,
    empty,
    field_pair,
    note,
    notify_error,
    page_header,
    section,
    table,
)

LEVELS = ("ALL", "INFO", "WARNING", "ERROR")
_RANK = {"DEBUG": 0, "INFO": 1, "WARNING": 2, "ERROR": 3, "CRITICAL": 4}


def diagnostics(gw: HarnessGateway, *, now: datetime | None = None) -> bytes:
    """The diagnostics file as zip bytes: about.json, doctor.json, settings.json (no secrets), interface.log."""
    at = now or datetime.now(UTC)
    about = asdict(gw.about())
    doctor = [asdict(r) for r in gw.doctor()]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr("about.json", json.dumps({"made_at": at.isoformat(), **about}, indent=2, default=str))
        bundle.writestr("doctor.json", json.dumps(doctor, indent=2, ensure_ascii=False))
        bundle.writestr("settings.json", json.dumps(gw.export_settings(), indent=2, ensure_ascii=False))
        bundle.writestr("interface.log", applog.as_text(applog.memory().entries()))
    return buffer.getvalue()


def _stamp_name(prefix: str, ext: str) -> str:
    return f"{prefix}-{datetime.now(UTC):%Y%m%d-%H%M%S}.{ext}"


def logs_page(ctx: UiContext) -> None:
    state = {"level": "ALL", "text": ""}

    @ui.refreshable
    def body() -> None:
        entries = applog.memory().entries()
        floor = _RANK.get(state["level"], 0) if state["level"] != "ALL" else -1
        words = state["text"].casefold()
        shown = [
            e
            for e in reversed(entries)
            if _RANK.get(e.level, 0) >= floor and (not words or words in f"{e.source} {e.message}".casefold())
        ]
        ui.label(ctx.tr("logs.count", n=len(shown), total=len(entries))).classes("eng-small eng-muted").mark(
            "logs-count"
        )
        if not shown:
            empty(ctx.tr("logs.empty"), "receipt_long")
            return
        grid = table(
            [
                ("at", ctx.tr("col.at")),
                ("level", ctx.tr("logs.level")),
                ("source", ctx.tr("col.source")),
                ("message", ctx.tr("col.text")),
            ],
            [
                {
                    "i": i,
                    "at": f"{e.at:%Y-%m-%d %H:%M:%S}",
                    "level": e.level,
                    "source": source_word(e.source, ctx.lang),
                    "message": e.message,
                }
                for i, e in enumerate(shown[:500])
            ],
            row_key="i",
            mono_columns=("at", "level", "source", "message"),
        ).mark("logs-table")
        grid.props("wrap-cells")

    def level(value: object) -> None:
        state["level"] = str(value)
        body.refresh()

    def search(value: object) -> None:
        state["text"] = str(value or "")
        body.refresh()

    def save() -> None:
        text = applog.as_text(applog.memory().entries())
        ui.download.content(text.encode("utf-8"), _stamp_name("eng-ui-log", "txt"))

    with page_header(ctx.tr("logs.title"), ctx.tr("logs.subtitle")):
        button(ctx.tr("logs.save"), kind="secondary", icon="download", on_click=save).mark("logs-save")
        button(
            ctx.tr("diag.save"),
            kind="primary",
            icon="medical_information",
            on_click=lambda: ui.download.content(diagnostics(ctx.gateway), _stamp_name("eng-ui-diagnostics", "zip")),
        ).mark("diag-save")
    note(ctx.tr("logs.note"))
    with ui.row().classes("w-full items-center gap-3 q-my-md no-wrap"):
        ui.toggle(
            {lv: ctx.tr(f"logs.level.{lv.lower()}") for lv in LEVELS}, value="ALL", on_change=lambda e: level(e.value)
        ).props("dense no-caps unelevated toggle-color=none").classes("eng-seg").mark("logs-level")
        ui.input(placeholder=ctx.tr("logs.search"), on_change=lambda e: search(e.value)).props(
            "outlined dense clearable"
        ).classes("col").mark("logs-search")
    body()


def about_page(ctx: UiContext) -> None:
    gw = ctx.gateway
    view = gw.about()
    page_header(ctx.tr("about.title"), ctx.tr("about.subtitle"))
    with card().classes("max-w-4xl"), details(ctx), ui.column().classes("w-full gap-3"):
        with ui.row().classes("w-full gap-10"):
            field_pair(ctx.tr("about.app"), view.app_version, mono_value=True)
            field_pair(ctx.tr("settings.engine"), view.engine_version, mono_value=True)
        field_pair(ctx.tr("settings.config"), view.config_path, mono_value=True)
        field_pair(ctx.tr("about.data"), view.data_folder, mono_value=True)
        field_pair(ctx.tr("about.logs"), view.log_folder, mono_value=True)
    note(ctx.tr("about.updates")).classes("max-w-4xl q-mt-md").mark("about-updates")
    section(ctx.tr("about.components"), ctx.tr("about.components_hint"))
    table(
        [("name", ctx.tr("settings.name")), ("version", ctx.tr("about.version")), ("commit", ctx.tr("about.commit"))],
        [{"name": c.name, "version": c.version, "commit": c.commit} for c in view.components],
        row_key="name",
        mono_columns=("version", "commit"),
    ).mark("about-components")
    with ui.row().classes("gap-2 q-mt-md"):
        button(
            ctx.tr("diag.save"),
            kind="secondary",
            icon="medical_information",
            on_click=lambda: ui.download.content(diagnostics(gw), _stamp_name("eng-ui-diagnostics", "zip")),
        ).mark("about-diag")
        button(ctx.tr("logs.title"), kind="ghost", icon="receipt_long", on_click=lambda: ui.navigate.to("/logs"))


def settings_files(ctx: UiContext, refresh: Callable[[], object]) -> None:
    """Settings section: save the settings to a file, load them from one, and work offline."""
    gw = ctx.gateway
    section(ctx.tr("settings.files"), ctx.tr("settings.files_hint"))
    with card().classes("max-w-3xl gap-3"):
        changes = ui.column().classes("w-full gap-1").mark("import-changes")

        def save() -> None:
            data = json.dumps(gw.export_settings(), indent=2, ensure_ascii=False)
            ui.download.content(data.encode("utf-8"), _stamp_name("eng-ui-settings", "json"))

        async def received(event: events.UploadEventArguments) -> None:
            try:
                raw = json.loads((await event.file.read()).decode("utf-8"))
            except UnicodeDecodeError, json.JSONDecodeError:
                notify_error(ctx.tr("settings.import_bad"))
                return
            if not isinstance(raw, dict):
                notify_error(ctx.tr("settings.import_bad"))
                return
            try:
                done = gw.import_settings(raw)
            except GatewayError as exc:
                notify_error(str(exc))
                return
            changes.clear()
            with changes:
                ui.label(ctx.tr("settings.import_done", n=len(done))).classes("eng-body")
                for line in done:
                    ui.label(line).classes("eng-mono eng-small eng-muted")
            refresh()

        with ui.row().classes("items-center gap-2"):
            button(ctx.tr("settings.export"), kind="secondary", icon="download", on_click=save).mark("settings-export")
        ui.upload(on_upload=received, auto_upload=True, max_files=1).props(
            f'flat bordered accept=".json" label="{ctx.tr("settings.import")}"'
        ).classes("w-full").mark("settings-import")
        ui.label(ctx.tr("settings.import_hint")).classes("eng-small eng-subtle")

    section(ctx.tr("settings.offline"))
    with card().classes("max-w-3xl gap-2"):
        offline = gw.connection().offline
        ui.switch(
            ctx.tr("settings.offline_switch"),
            value=offline,
            on_change=lambda e: act(ctx, lambda: gw.set_offline(bool(e.value)), refresh, revert=True),
        ).mark("offline-switch")
        ui.label(ctx.tr("settings.offline_hint")).classes("eng-small eng-muted")
        with ui.row().classes("gap-2"):
            button(
                ctx.tr("logs.title"),
                kind="ghost",
                small=True,
                icon="receipt_long",
                on_click=lambda: ui.navigate.to("/logs"),
            )
            button(
                ctx.tr("about.title"), kind="ghost", small=True, icon="info", on_click=lambda: ui.navigate.to("/about")
            )
