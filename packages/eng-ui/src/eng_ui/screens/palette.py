"""The command palette (Ctrl+K or the search button in the top bar) and the window's keyboard shortcuts."""

from __future__ import annotations

from collections.abc import Callable

from nicegui import events, ui

from eng_ui.context import UiContext
from eng_ui.gateway import GatewayError
from eng_ui.palette import Hit, search
from eng_ui.screens._common import act, clickable, note

# (keys, label key); shown in the shortcuts dialog, handled in ``Palette.key``
SHORTCUTS: tuple[tuple[str, str], ...] = (
    ("Ctrl+K", "palette.open"),
    ("Ctrl+N", "nav.new_run"),
    ("Ctrl+,", "nav.settings"),
    ("Ctrl+Shift+P", "projects.title"),
    ("Ctrl+L", "logs.title"),
    ("F1", "palette.shortcuts"),
    ("Enter", "palette.pick_first"),
    ("Esc", "palette.close"),
)


class Palette:
    """One per window: the dialog, the shortcuts dialog and the keyboard listener."""

    def __init__(self, ctx: UiContext, refresh: Callable[[], object]) -> None:
        self.ctx = ctx
        self.refresh = refresh
        self.query = ""
        with (
            ui.dialog().props("position=top").mark("palette") as self.dialog,
            ui.card().classes("eng-palette w-full gap-2"),
        ):
            self.field = (
                ui.input(placeholder=ctx.tr("palette.placeholder"))
                .props("outlined dense autofocus clearable")
                .classes("w-full")
                .mark("palette-input")
            )
            self.field.on_value_change(self._typed)
            self.field.on("keydown.enter", self._first)
            self.results = ui.column().classes("w-full gap-0 eng-palette-results").mark("palette-results")
        with ui.dialog().mark("shortcuts-dialog") as self.help, ui.card().classes("gap-2 min-w-[360px]"):
            ui.label(ctx.tr("palette.shortcuts")).classes("eng-h2")
            for keys, label in SHORTCUTS:
                with ui.row().classes("w-full items-center justify-between no-wrap gap-6"):
                    ui.label(ctx.tr(label)).classes("eng-body")
                    ui.label(keys).classes("eng-mono eng-kbd")
        ui.keyboard(on_key=self.key)

    def open(self) -> None:
        self.field.value = ""
        self.query = ""
        self._draw()
        self.dialog.open()

    def _typed(self, event: events.ValueChangeEventArguments[str | None]) -> None:
        self.query = str(event.value or "")
        self._draw()

    def hits(self) -> list[Hit]:
        return search(self.ctx.gateway, self.ctx.tr, self.query, lang=self.ctx.lang)

    def _draw(self) -> None:
        self.results.clear()
        try:
            found = self.hits()
        except GatewayError as exc:  # a read the harness does not serve yet: show it, keep the dialog
            with self.results:
                note(str(exc), kind="error")
            return
        with self.results:
            if not found:
                ui.label(self.ctx.tr("palette.none")).classes("eng-small eng-muted q-pa-sm").mark("palette-none")
            for hit in found:
                with clickable(
                    ui.row()
                    .classes("eng-palette-hit w-full items-center no-wrap gap-3 cursor-pointer")
                    .mark(f"hit-{hit.kind}-{hit.title}"),
                    lambda _e, h=hit: self.pick(h),
                    role="option",
                ):
                    ui.icon(hit.icon).classes("eng-muted")
                    with ui.column().classes("gap-0 col"):
                        ui.label(hit.title).classes("eng-body ellipsis")
                        if hit.detail:
                            ui.label(hit.detail).classes("eng-small eng-subtle eng-mono ellipsis")
                    ui.label(self.ctx.tr(f"palette.kind.{hit.kind}")).classes("eng-small eng-muted")
                    if hit.shortcut:
                        ui.label(hit.shortcut).classes("eng-mono eng-kbd")

    def _first(self) -> None:
        try:
            found = self.hits()
        except GatewayError:
            return
        if found:
            self.pick(found[0])

    def pick(self, hit: Hit) -> None:
        self.dialog.close()
        target = hit.target
        if target == "action:check":
            act(self.ctx, self.ctx.gateway.check_servers, self.refresh)
        elif target == "action:shortcuts":
            self.help.open()
        elif target.startswith("action:workflow:"):
            self.ctx.next_workflow = target.removeprefix("action:workflow:")
            ui.navigate.to("/runs/new")
        else:
            ui.navigate.to(target)

    def key(self, event: events.KeyEventArguments) -> None:
        if not event.action.keydown or event.action.repeat:
            return
        ctrl = event.modifiers.ctrl or event.modifiers.meta
        name = str(event.key.name)
        if ctrl and name.lower() == "k":
            self.open()
        elif ctrl and event.modifiers.shift and name.lower() == "p":
            ui.navigate.to("/projects")
        elif ctrl and name.lower() == "n":
            ui.navigate.to("/runs/new")
        elif ctrl and name == ",":
            ui.navigate.to("/settings")
        elif ctrl and name.lower() == "l":
            ui.navigate.to("/logs")
        elif name == "F1":
            self.help.open()
