from __future__ import annotations

from nicegui import ui

from eng_ui.context import UiContext
from eng_ui.gateway import GatewayError, PermissionMode
from eng_ui.screens._common import heading


def run_setup(ctx: UiContext) -> None:
    gw = ctx.gateway
    heading(ctx.tr("setup.title"))
    options = {w.template_id + "|" + w.workflow_id: w.title for w in gw.workflows()}
    notes = {w.template_id + "|" + w.workflow_id: w.note for w in gw.workflows()}
    with ui.column().classes("w-full max-w-xl gap-3"):
        workflow = ui.select(options, label=ctx.tr("setup.workflow"), value=next(iter(options), None)).classes("w-full")
        note = ui.label("").classes("eng-small eng-muted")
        workflow.on_value_change(lambda e: note.set_text(notes.get(str(e.value), "")))
        note.set_text(notes.get(str(workflow.value), ""))
        model = ui.input(ctx.tr("setup.model")).classes("w-full")
        modes = {m.value: ctx.tr(f"mode.{m.value}") for m in PermissionMode}
        mode = ui.select(modes, label=ctx.tr("setup.mode"), value=PermissionMode.DRY_RUN.value).classes("w-full")

        def start() -> None:
            key = str(workflow.value or "")
            template_id = key.split("|", 1)[0]
            try:
                run_id = gw.start_run(template_id, str(model.value or ""), PermissionMode(str(mode.value)))
            except GatewayError as exc:
                ui.notify(str(exc), type="negative")
                return
            ui.navigate.to(f"/runs/{run_id}")

        ui.button(ctx.tr("setup.start"), on_click=start).props("unelevated color=primary")
