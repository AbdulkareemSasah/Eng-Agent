"""Approval screen, with the run sign-off. Values are shown, never edited here (ADR-0027)."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from nicegui import ui

from eng_ui.context import UiContext
from eng_ui.gateway import ApprovalView, Check, GatewayError, RunDetail, Verdict
from eng_ui.i18n import LABELS
from eng_ui.screens._common import (
    badge,
    button,
    card,
    details,
    empty,
    field_pair,
    mono,
    note,
    notify_error,
    notify_ok,
    page_header,
    run_crumb,
    section,
    table,
)
from eng_ui.screens.run_view import checks_table, mode_label_key


def _shown_preview(ctx: UiContext, view: ApprovalView, *, show_title: bool = False) -> None:
    """What the approval's hash covers, shown before the answer buttons: the title (the sign-off page repeats
    it, its own header being the run's), then each item's label with its id and refs in small mono text, the
    models and the diff ref when present. A sign-off request that holds nothing says so in a plain line."""
    empty_preview = not view.shown_items and not view.shown_models and not view.shown_diff
    if empty_preview and not show_title:
        return
    with card():
        if show_title:
            ui.label(view.title).classes("eng-h2")
        for item in view.shown_items:
            ui.label(item.label).classes("eng-body")
        if view.shown_items or view.shown_models or view.shown_diff:
            with details(ctx):  # ids, result refs, model keys and the diff ref: never under the labels
                for item in view.shown_items:
                    mono(" ".join((item.id, *item.refs)), muted=True).classes("eng-small")
                for model in view.shown_models:
                    mono(model, muted=True).classes("eng-small")
                if view.shown_diff:
                    mono(view.shown_diff, muted=True).classes("eng-small")
        if show_title and empty_preview:
            ui.label(ctx.tr("signoff.empty_preview")).classes("eng-body")


def _results_link(ctx: UiContext, run_id: str) -> None:
    ui.link(ctx.tr("results.title"), f"/runs/{run_id}").classes("eng-body")


def _engineer_input(ctx: UiContext) -> ui.input:
    """Who answers: shown as read-only attribution with a small 'change' link that opens the field; with no name
    known yet, the field itself."""
    name = ctx.engineer_name
    attribution = ui.row().classes("items-center gap-2").mark("engineer-attribution")
    field = ui.input(ctx.tr("engineer"), value=name).props("outlined").classes("w-full max-w-sm").mark("engineer")
    if not name:
        attribution.set_visibility(False)
        return field
    field.set_visibility(False)

    def open_field() -> None:
        attribution.set_visibility(False)
        field.set_visibility(True)

    with attribution:
        ui.label(ctx.tr("answer.as", name=name)).classes("eng-body")
        ui.button(ctx.tr("answer.change"), on_click=open_field).props("flat dense no-caps size=sm").classes(
            "eng-small"
        ).mark("engineer-change")
    return field


def approval_summary(ctx: UiContext, view: ApprovalView) -> None:
    """What the approval changes, in the harness's own words first: each item's label, the models it is on, and
    how many changes the harness gave. Ids and refs sit behind Details."""
    with card().mark("approval-summary"):
        ui.label(ctx.tr("approval.summary")).classes("eng-h2")
        if not view.shown_items:
            ui.label(ctx.tr("approval.summary_empty")).classes("eng-body eng-muted")
        for item in view.shown_items:
            ui.label(item.label).classes("eng-body")
        if view.shown_models:
            ui.label(ctx.tr("approval.on_models", models=", ".join(view.shown_models))).classes("eng-small eng-muted")
        if view.changes_given:
            badge(ctx.tr("approval.total", n=len(view.changes)), "waiting")
        if view.shown_items or view.shown_diff:
            with ui.expansion(ctx.tr("details")).props("dense").classes("w-full eng-details").mark("summary-details"):
                for item in view.shown_items:
                    mono(" ".join((item.id, *item.refs)), muted=True).classes("eng-small")
                if view.shown_diff:
                    mono(view.shown_diff, muted=True).classes("eng-small")


def approval(ctx: UiContext, request_id: str) -> None:
    gw = ctx.gateway
    view = gw.approval(request_id)
    if view is None:
        page_header(ctx.tr("approval.title"), back=(ctx.tr("back"), "/"))
        empty(ctx.tr("approval.not_found"), "search_off")
        return
    page_header(view.title, ctx.tr("approval.subtitle"), crumb=run_crumb(ctx, view.run_id))
    if view.preview_error:  # what the hash binds could not be shown as checked: no answer is offered
        note(view.preview_error, kind="error").mark("preview-mismatch")
        return
    approval_summary(ctx, view)  # what changes comes first, in the harness's words; a count only when it gave one

    with card():
        if view.host_model:  # only the model the request binds, when it names one
            with ui.row().classes("w-full gap-10"):
                field_pair(ctx.tr("approval.host"), view.host_model, mono_value=True)
        with (
            ui.expansion(ctx.tr("details")).props("dense").classes("w-full eng-details").mark("approval-details"),
            ui.row().classes("w-full gap-10"),
        ):
            field_pair(ctx.tr("col.run"), view.run_id, mono_value=True)
            field_pair(ctx.tr("approval.shown"), view.shown_sha256[:12], mono_value=True)
        if view.counts or view.sheets:
            ui.element("div").classes("eng-rule w-full")
        with ui.row().classes("w-full gap-10"):
            if view.counts:
                with ui.column().classes("gap-1"):
                    ui.label(ctx.tr("approval.counts")).classes("eng-label eng-muted")
                    for kind, count in view.counts.items():
                        key = f"approval.count.{kind}"  # a count the interface names has its label; else as given
                        shown = ctx.tr(key, n=count) if key in LABELS else f"{kind}: {count}"
                        ui.label(shown).classes("eng-body")  # words, not code: no mono font for an Arabic label
            if view.sheets:
                with ui.column().classes("gap-1"):
                    ui.label(ctx.tr("approval.sheets")).classes("eng-label eng-muted")
                    with ui.row().classes("gap-2"):
                        for sheet in view.sheets:
                            badge(sheet, "idle").classes("eng-sheet")

    section(ctx.tr("approval.changes"))
    if view.changes_given:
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
            mono_columns=("element", "field", "before", "after"),
        )
    else:
        note(ctx.tr("approval.changes_not_linked"), kind="info").mark("changes-not-linked")

    section(ctx.tr("approval.answer"))
    approval_answer(ctx, view, lambda: ui.navigate.to(f"/runs/{view.run_id}"))


def approval_answer(
    ctx: UiContext, view: ApprovalView, on_done: Callable[[], object], *, compact: bool = False
) -> None:
    """Approve or Reject, bound to the hash of what was shown (``view.shown_sha256``), with the engineer's name and
    an optional reason. ``on_done`` runs once the gateway accepted the answer. Used by the approval page and by the
    approval card in the conversation."""
    gw = ctx.gateway
    box = ui.column().classes("w-full gap-2") if compact else card(raised=True).classes("max-w-2xl")
    with box.mark(f"approval-answer-{view.request_id}"):  # compact: inside the reply's own card, no second box
        engineer = _engineer_input(ctx)
        reason = ui.textarea(ctx.tr("approval.reason")).props("outlined autogrow" + (" dense" if compact else ""))
        reason.classes("w-full").mark(f"approval-reason-{view.request_id}")

        def answer(approve: bool) -> None:
            try:
                gw.answer_approval(
                    view.request_id,
                    shown_sha256=view.shown_sha256,
                    approve=approve,
                    reason=str(reason.value or ""),
                    engineer=str(engineer.value or ""),
                )
            except GatewayError as exc:
                notify_error(str(exc))
                return
            ctx.engineer = str(engineer.value or "")
            notify_ok(ctx)
            on_done()

        with ui.row().classes("gap-2"):
            button(ctx.tr("approval.approve"), kind="primary", icon="check", on_click=lambda: answer(True)).mark(
                f"approve-{view.request_id}"
            )
            button(ctx.tr("approval.reject"), kind="danger-outline", icon="close", on_click=lambda: answer(False)).mark(
                f"reject-{view.request_id}"
            )


def sign_off(ctx: UiContext, run_id: str) -> None:
    """Sign-off (doc 14 section 6): allowed when every check passes, or each exception is accepted with a written
    reason. The outputs stay DRAFT until then."""
    gw = ctx.gateway
    detail = gw.run(run_id)
    if detail is None or not detail.awaiting_sign_off:
        page_header(ctx.tr("run.sign_off"), back=(ctx.tr("back"), "/"))
        empty(ctx.tr("run.not_found") if detail is None else ctx.tr("home.nothing_pending"), "search_off")
        return
    page_header(ctx.tr("run.sign_off"), ctx.tr("signoff.subtitle"), crumb=(detail.summary.title, f"/runs/{run_id}"))
    checks = detail.checks
    # the harness lists the sign-off's own exceptions (its exc_<n> items); a gateway without them uses its checks
    exceptions = sign_off_exceptions(detail)
    with card():
        with ui.row().classes("w-full gap-10"):
            field_pair(ctx.tr("col.run"), detail.summary.title)
            field_pair(ctx.tr("col.model"), detail.summary.model_file, mono_value=True)
            field_pair(ctx.tr("setup.mode"), ctx.tr(mode_label_key(detail)))
        if checks:
            ui.label(ctx.tr("signoff.summary", passed=len(checks) - len(exceptions), total=len(checks))).classes(
                "eng-body"
            )
    if checks:
        section(ctx.tr("signoff.checks"))
        checks_table(ctx, checks)
    if detail.sign_off_request:
        sign_off_view = gw.approval(detail.sign_off_request)
        if sign_off_view is not None:
            if sign_off_view.preview_error:  # what the hash binds could not be shown as checked: no sign-off
                note(sign_off_view.preview_error, kind="error").mark("preview-mismatch")
                return
            _shown_preview(ctx, sign_off_view, show_title=True)
            _results_link(ctx, run_id)
    sign_off_form(ctx, detail, exceptions, lambda: ui.navigate.to(f"/runs/{run_id}"))


def sign_off_exceptions(detail: RunDetail) -> list[Check]:
    """The checks the sign-off asks a reason for: the harness's own exceptions, else every check that did not pass."""
    return list(detail.sign_off_exceptions) or [c for c in detail.checks if c.verdict is not Verdict.PASSED]


def sign_off_form(
    ctx: UiContext, detail: RunDetail, exceptions: Sequence[Check], on_done: Callable[[], object]
) -> None:
    """The reasons for each exception, the engineer's name and Sign, bound to the hash of what was shown
    (``detail.sign_off_sha256``, never looked up at the click). Used by the sign-off page and the conversation."""
    gw = ctx.gateway
    run_id = detail.summary.run_id
    shown = detail.sign_off_sha256
    reasons: dict[str, ui.textarea] = {}
    with card(raised=True).classes("max-w-2xl q-mt-md").mark(f"sign-off-form-{run_id}"):
        if exceptions:
            note(ctx.tr("signoff.exceptions_note"), kind="warn")
        for c in exceptions:
            reasons[c.check_id] = (
                ui.textarea(ctx.tr("signoff.reason", title=c.title))
                .props("outlined autogrow")
                .classes("w-full")
                .mark(f"reason-{c.check_id}")
            )
        engineer = _engineer_input(ctx)
        ui.label(ctx.tr("signoff.draft_note")).classes("eng-small eng-subtle")

        def sign() -> None:
            try:
                gw.sign_off(
                    run_id,
                    str(engineer.value or ""),
                    {check_id: str(box.value or "") for check_id, box in reasons.items()},
                    shown_sha256=shown,
                )
            except GatewayError as exc:
                notify_error(str(exc))
                return
            ctx.engineer = str(engineer.value or "").strip()
            notify_ok(ctx)
            on_done()

        button(ctx.tr("run.sign_off"), kind="primary", icon="draw", on_click=sign).mark("sign")
