"""Input request: a form built from the field schema, with units and limits from the harness."""

from __future__ import annotations

from nicegui import ui

from eng_ui.context import UiContext
from eng_ui.gateway import GatewayError, InputField
from eng_ui.screens._common import button, card, empty, note, notify_error, notify_ok, page_header


def _limits(ctx: UiContext, f: InputField) -> str:
    parts = []
    if f.minimum is not None:
        parts.append(ctx.tr("input.min", v=f"{f.minimum:g}"))
    if f.maximum is not None:
        parts.append(ctx.tr("input.max", v=f"{f.maximum:g}"))
    return " · ".join(parts)


def input_request(ctx: UiContext, request_id: str) -> None:
    gw = ctx.gateway
    view = gw.input_request(request_id)
    if view is None:
        page_header(ctx.tr("input.title"), back=(ctx.tr("back"), "/"))
        empty(ctx.tr("input.not_found"), "search_off")
        return
    page_header(view.title, ctx.tr("input.title"), back=(ctx.tr("back"), f"/runs/{view.run_id}"))
    widgets: dict[str, ui.input | ui.select] = {}
    with card(raised=True).classes("max-w-2xl gap-4"):
        note(view.reason)
        for f in view.fields:
            if f.choices:
                widgets[f.name] = ui.select(list(f.choices), label=f.label).props("outlined").classes("w-full")
                continue
            widget = ui.input(f.label).props("outlined").classes("w-full eng-mono-input")
            if f.unit:
                widget.props(f'suffix="{f.unit}"')
            limits = _limits(ctx, f)
            if limits:
                widget.props(f'hint="{limits}"')
            widgets[f.name] = widget
        engineer = ui.input(ctx.tr("engineer"), value=ctx.engineer_name).props("outlined").classes("w-full max-w-sm")

        def submit() -> None:
            values = {name: str(w.value or "") for name, w in widgets.items()}
            try:
                gw.answer_input(request_id, values, str(engineer.value or ""))
            except GatewayError as exc:
                notify_error(str(exc))
                return
            ctx.engineer = str(engineer.value or "")
            notify_ok(ctx)
            ui.navigate.to(f"/runs/{view.run_id}")

        button(ctx.tr("input.submit"), kind="primary", icon="send", on_click=submit).classes("eng-flip")
