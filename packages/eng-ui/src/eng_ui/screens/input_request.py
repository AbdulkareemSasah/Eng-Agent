"""An open question from the agent on its own page: the same ask card the run view shows inline."""

from __future__ import annotations

from nicegui import ui

from eng_ui.context import UiContext
from eng_ui.screens._common import empty, page_header
from eng_ui.screens.ask import ask_card


def input_request(ctx: UiContext, request_id: str) -> None:
    view = ctx.gateway.input_request(request_id)
    if view is None:
        page_header(ctx.tr("input.title"), back=(ctx.tr("back"), "/"))
        empty(ctx.tr("input.not_found"), "search_off")
        return
    page_header(ctx.tr("input.title"), back=(ctx.tr("back"), f"/runs/{view.run_id}"))
    ask_card(ctx, view, lambda: ui.navigate.to(f"/runs/{view.run_id}"))
