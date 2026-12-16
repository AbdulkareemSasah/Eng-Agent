"""Run setup: workflow, model file and permission mode, then start."""

from __future__ import annotations

from nicegui import ui

from eng_ui.context import UiContext
from eng_ui.gateway import GatewayError, PermissionMode
from eng_ui.screens._common import button, card, go, note, notify_error, page_header


def run_setup(ctx: UiContext) -> None:
    gw = ctx.gateway
    page_header(ctx.tr("setup.title"), ctx.tr("setup.subtitle"), back=(ctx.tr("back"), "/"))
    workflows = {w.template_id + "|" + w.workflow_id: w for w in gw.workflows()}
    options = {key: w.title for key, w in workflows.items()}
    with card().classes("max-w-2xl gap-4"):
        workflow = (
            ui.select(options, label=ctx.tr("setup.workflow"), value=next(iter(options), None))
            .props("outlined")
            .classes("w-full")
        )
        with ui.row().classes("w-full items-center gap-2"):
            ui.label("").classes("eng-mono eng-muted").bind_text_from(
                workflow, "value", lambda v: workflows[v].server if v in workflows else ""
            )
            ui.label("").classes("eng-mono eng-subtle").bind_text_from(
                workflow, "value", lambda v: workflows[v].template_id if v in workflows else ""
            )

        @ui.refreshable
        def workflow_note() -> None:
            chosen = workflows.get(str(workflow.value))
            if chosen and chosen.note:
                note(chosen.note, kind="warn")

        workflow_note()
        workflow.on_value_change(lambda _e: workflow_note.refresh())
        model = ui.input(ctx.tr("setup.model")).props("outlined").classes("w-full eng-mono-input")
        ui.label(ctx.tr("setup.model_hint")).classes("eng-small eng-subtle")
        modes = {m.value: ctx.tr(f"mode.{m.value}") for m in PermissionMode}
        mode = (
            ui.select(modes, label=ctx.tr("setup.mode"), value=PermissionMode.DRY_RUN.value)
            .props("outlined")
            .classes("w-full")
        )

        def start() -> None:
            key = str(workflow.value or "")
            template_id = key.split("|", 1)[0]
            try:
                run_id = gw.start_run(template_id, str(model.value or ""), PermissionMode(str(mode.value)))
            except GatewayError as exc:
                notify_error(str(exc))
                return
            ui.navigate.to(f"/runs/{run_id}")

        with ui.row().classes("gap-2 q-mt-sm"):
            button(ctx.tr("setup.start"), kind="primary", icon="play_arrow", on_click=start)
            button(ctx.tr("back"), kind="ghost", on_click=go("/"))
