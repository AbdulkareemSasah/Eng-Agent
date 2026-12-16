"""Input request: a form built from the field schema, with units and limits from the harness."""

from __future__ import annotations

from nicegui import ui

from eng_ui.context import UiContext
from eng_ui.gateway import GatewayError
from eng_ui.screens._common import heading


def input_request(ctx: UiContext, request_id: str) -> None:
    gw = ctx.gateway
    view = gw.input_request(request_id)
    heading(ctx.tr("input.title"))
    if view is None:
        ui.label(ctx.tr("input.not_found")).classes("eng-muted")
        return
    ui.label(view.title).classes("eng-h2")
    ui.label(view.reason).classes("eng-muted")
    widgets: dict[str, ui.input | ui.select] = {}
    with ui.column().classes("w-full max-w-xl gap-2 q-mt-md"):
        for f in view.fields:
            label = f"{f.label} ({f.unit})" if f.unit else f.label
            if f.choices:
                widgets[f.name] = ui.select(list(f.choices), label=label).classes("w-full")
            else:
                limits = " ".join(
                    x
                    for x in (
                        f"≥ {f.minimum:g}" if f.minimum is not None else "",
                        f"≤ {f.maximum:g}" if f.maximum is not None else "",
                    )
                    if x
                )
                widgets[f.name] = ui.input(label, placeholder=limits).classes("w-full")
        engineer = ui.input(ctx.tr("engineer"), value=ctx.engineer).classes("w-full max-w-sm")

        def submit() -> None:
            values = {name: str(w.value or "") for name, w in widgets.items()}
            try:
                gw.answer_input(request_id, values, str(engineer.value or ""))
            except GatewayError as exc:
                ui.notify(str(exc), type="negative")
                return
            ctx.engineer = str(engineer.value or "")
            ui.notify(ctx.tr("done"), type="positive")
            ui.navigate.to(f"/runs/{view.run_id}")

        ui.button(ctx.tr("input.submit"), on_click=submit).props("unelevated color=primary")
