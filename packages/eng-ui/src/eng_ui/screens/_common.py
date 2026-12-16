from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from nicegui import ui

from eng_ui.context import UiContext
from eng_ui.gateway import GatewayError


def heading(text: str) -> None:
    ui.label(text).classes("eng-h1")


def subheading(text: str) -> None:
    ui.label(text).classes("eng-h2 q-mt-md")


def stamp(at: datetime) -> str:
    return at.strftime("%Y-%m-%d %H:%M")


def act(ctx: UiContext, action: Callable[[], object], then: Callable[[], object] | None = None) -> None:
    """Run a gateway action; show a refusal as a message instead of an error page."""
    try:
        action()
    except GatewayError as exc:
        ui.notify(str(exc), type="negative")
        return
    ui.notify(ctx.tr("done"), type="positive")
    if then is not None:
        then()


def table(columns: list[tuple[str, str]], rows: list[dict[str, object]], *, row_key: str) -> ui.table:
    cols = [{"name": key, "label": label, "field": key, "align": "left"} for key, label in columns]
    return ui.table(columns=cols, rows=rows, row_key=row_key).classes("w-full").props("flat bordered dense")
