"""Approval screen, with the run sign-off. Values are shown, never edited here (ADR-0027)."""

from __future__ import annotations

from nicegui import ui

from eng_ui.context import UiContext
from eng_ui.gateway import GatewayError
from eng_ui.screens._common import heading, subheading, table


def _engineer_input(ctx: UiContext) -> ui.input:
    return ui.input(ctx.tr("engineer"), value=ctx.engineer).classes("w-full max-w-sm")


def approval(ctx: UiContext, request_id: str) -> None:
    gw = ctx.gateway
    view = gw.approval(request_id)
    heading(ctx.tr("approval.title"))
    if view is None:
        ui.label(ctx.tr("approval.not_found")).classes("eng-muted")
        return
    ui.label(view.title).classes("eng-h2")
    ui.label(f"{ctx.tr('approval.host')}: {view.host_model}").classes("eng-small eng-muted")
    if view.counts:
        subheading(ctx.tr("approval.counts"))
        for kind, count in view.counts.items():
            ui.label(f"{kind}: {count}")
    if view.sheets:
        subheading(ctx.tr("approval.sheets"))
        ui.label("، ".join(view.sheets) if ctx.lang == "ar" else ", ".join(view.sheets))
    rows: list[dict[str, object]] = [
        {"i": i, "element": c.element, "kind": c.kind, "field": c.field, "before": c.before, "after": c.after}
        for i, c in enumerate(view.changes)
    ]
    table(
        [
            ("element", ctx.tr("col.element")),
            ("kind", ctx.tr("col.kind")),
            ("field", ctx.tr("col.field")),
            ("before", ctx.tr("col.before")),
            ("after", ctx.tr("col.after")),
        ],
        rows,
        row_key="i",
    )

    with ui.column().classes("w-full max-w-xl gap-2 q-mt-md"):
        engineer = _engineer_input(ctx)
        reason = ui.textarea(ctx.tr("approval.reason")).classes("w-full")

        def answer(approve: bool) -> None:
            try:
                gw.answer_approval(
                    request_id,
                    shown_sha256=view.shown_sha256,
                    approve=approve,
                    reason=str(reason.value or ""),
                    engineer=str(engineer.value or ""),
                )
            except GatewayError as exc:
                ui.notify(str(exc), type="negative")
                return
            ctx.engineer = str(engineer.value or "")
            ui.notify(ctx.tr("done"), type="positive")
            ui.navigate.to(f"/runs/{view.run_id}")

        with ui.row().classes("gap-2"):
            ui.button(ctx.tr("approval.approve"), on_click=lambda: answer(True)).props("unelevated color=primary")
            ui.button(ctx.tr("approval.reject"), on_click=lambda: answer(False)).props("outline color=negative")


def sign_off(ctx: UiContext, run_id: str) -> None:
    gw = ctx.gateway
    heading(ctx.tr("run.sign_off"))
    detail = gw.run(run_id)
    if detail is None or not detail.awaiting_sign_off:
        ui.label(ctx.tr("run.not_found") if detail is None else ctx.tr("home.nothing_pending")).classes("eng-muted")
        return
    ui.label(detail.summary.title).classes("eng-h2")
    engineer = _engineer_input(ctx)

    def sign() -> None:
        try:
            gw.sign_off(run_id, str(engineer.value or ""))
        except GatewayError as exc:
            ui.notify(str(exc), type="negative")
            return
        ctx.engineer = str(engineer.value or "")
        ui.notify(ctx.tr("done"), type="positive")
        ui.navigate.to(f"/runs/{run_id}")

    ui.button(ctx.tr("run.sign_off"), on_click=sign).props("unelevated color=primary")
