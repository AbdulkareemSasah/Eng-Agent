"""The run inside the conversation: the pieces the thread places by run id.

- ``run_progress``: one compact line (the current step's title, n of m) that expands to the steps.
- ``pending_cards``: what waits on the engineer, answered in place: each approval (what it changes, Approve or
  Reject bound to the shown hash), each data request or decision point (``ask_card``), a question after a stop while
  writing, and the sign-off.
- ``result_messages``: the run's results as messages: the checks summary line, the calculation note and the report,
  each with Open (and Download where there is a file).

Each draws only what the gateway gives; a part the gateway does not serve draws nothing. Every card links to the run
page, which stays the full view of the run.
"""

from __future__ import annotations

from collections.abc import Callable

from nicegui import ui

from eng_ui.context import UiContext
from eng_ui.gateway import GatewayError, RunDetail, StepState
from eng_ui.screens._common import STEP_ICONS, badge, button, card, go, note
from eng_ui.screens.approval import approval_answer, approval_summary, sign_off_exceptions, sign_off_form
from eng_ui.screens.ask import ask_card
from eng_ui.screens.run_engineering import calc_note_html, checks_summary
from eng_ui.screens.run_view import reconcile_card, step_name

_CURRENT = (StepState.RUNNING, StepState.WAITING, StepState.FAILED)
_FINISHED = (StepState.DONE, StepState.SKIPPED)


def _detail(ctx: UiContext, run_id: str) -> RunDetail | None:
    try:
        return ctx.gateway.run(run_id)
    except GatewayError:
        return None


def _open_run(ctx: UiContext, run_id: str) -> None:
    ui.link(ctx.tr("thread.open_run"), f"/runs/{run_id}").classes("eng-small").mark(f"thread-open-run-{run_id}")


# ---- progress ------------------------------------------------------------------------------------------------------
def run_progress(ctx: UiContext, run_id: str) -> None:
    """One line: the run's state, the step it is on (its title as the harness gives it) and n of m steps; opening it
    lists every step with its state. A run without steps says what it is doing instead; no '0 of 0'."""
    detail = _detail(ctx, run_id)
    if detail is None:
        return
    s = detail.summary
    steps = detail.steps
    current = next((st for st in steps if st.state in _CURRENT), None)
    done = sum(1 for st in steps if st.state in _FINISHED)
    parts = [s.title]
    if current is not None:
        parts.append(step_name(ctx, current))
    elif not steps:
        parts.append(ctx.tr(f"run.doing.{s.state.value}"))
    with ui.expansion().classes("w-full eng-expansion eng-thread-progress").mark(f"thread-progress-{run_id}") as line:
        with line.add_slot("header"), ui.row().classes("w-full items-center no-wrap gap-2"):
            badge(ctx.tr(f"state.{s.state.value}"), s.state.value)
            ui.label(" · ".join(parts)).classes("eng-body col ellipsis")
            if steps:
                ui.label(ctx.tr("run.progress", done=done, total=len(steps))).classes("eng-small eng-muted").mark(
                    f"thread-progress-count-{run_id}"
                )
        with ui.column().classes("w-full gap-1"):
            for st in steps:
                icon, state_class = STEP_ICONS[st.state.value]
                with ui.row().classes("items-center no-wrap gap-2").mark(f"thread-step-{run_id}-{st.step_id}"):
                    ui.icon(icon).classes(f"{state_class} text-lg")
                    ui.label(step_name(ctx, st)).classes("eng-body")
                    ui.label(ctx.tr(f"state.{st.state.value}")).classes(f"eng-small {state_class}")
            _open_run(ctx, run_id)


# ---- what waits on the engineer --------------------------------------------------------------------------------------
def pending_cards(ctx: UiContext, run_id: str, on_done: Callable[[], object] | None = None) -> None:
    """Every open request of the run, answered in place. After an answer the cards draw again (an answered request
    is gone) and ``on_done`` runs, so the thread can move on."""

    @ui.refreshable
    def cards() -> None:
        detail = _detail(ctx, run_id)
        if detail is None:
            return
        for request_id in detail.approvals:
            _approval_card(ctx, run_id, request_id, answered)
        for request_id in detail.inputs:
            try:
                view = ctx.gateway.input_request(request_id)
            except GatewayError as exc:
                note(str(exc), kind="error")
                continue
            if view is not None:
                with ui.column().classes("w-full gap-1").mark(f"thread-input-{request_id}"):
                    ask_card(ctx, view, answered, compact=True)
                    _open_run(ctx, run_id)
        for question in detail.reconcile:
            reconcile_card(ctx, run_id, question, answered)
        if detail.awaiting_sign_off:
            _sign_off_card(ctx, detail, answered)

    def answered() -> None:
        cards.refresh()
        if on_done is not None:
            on_done()

    with ui.column().classes("w-full gap-3").mark(f"thread-pending-{run_id}"):
        cards()


def _approval_card(ctx: UiContext, run_id: str, request_id: str, on_done: Callable[[], object]) -> None:
    try:
        view = ctx.gateway.approval(request_id)
    except GatewayError as exc:
        note(str(exc), kind="error")
        return
    if view is None:
        return
    with ui.column().classes("w-full gap-2 eng-thread-card").mark(f"thread-approval-{request_id}"):
        ui.label(view.title).classes("eng-h2")
        if view.preview_error:  # what the hash binds could not be shown as checked: no answer is offered here
            note(view.preview_error, kind="error")
        else:
            approval_summary(ctx, view)  # what it changes, in the harness's words
            approval_answer(ctx, view, on_done, compact=True)
        with ui.row().classes("items-center gap-3"):
            ui.link(ctx.tr("thread.open_approval"), f"/approvals/{request_id}").classes("eng-small")
            _open_run(ctx, run_id)


def _sign_off_card(ctx: UiContext, detail: RunDetail, on_done: Callable[[], object]) -> None:
    run_id = detail.summary.run_id
    exceptions = sign_off_exceptions(detail)
    with ui.column().classes("w-full gap-2 eng-thread-card").mark(f"thread-sign-off-{run_id}"):
        ui.label(ctx.tr("run.sign_off")).classes("eng-h2")
        if detail.checks:
            passed = len(detail.checks) - len(exceptions)
            ui.label(ctx.tr("signoff.summary", passed=passed, total=len(detail.checks))).classes("eng-body")
        if detail.sign_off_request:
            try:
                view = ctx.gateway.approval(detail.sign_off_request)
            except GatewayError:
                view = None
            if view is not None and view.preview_error:  # what the hash binds could not be shown: no sign-off here
                note(view.preview_error, kind="error")
                return
        sign_off_form(ctx, detail, exceptions, on_done)
        with ui.row().classes("items-center gap-3"):
            ui.link(ctx.tr("thread.open_sign_off"), f"/runs/{run_id}/sign-off").classes("eng-small")
            _open_run(ctx, run_id)


# ---- results -------------------------------------------------------------------------------------------------------
def result_messages(ctx: UiContext, run_id: str) -> None:
    """The run's results as messages, each only when the gateway gives it: the checks summary line (the harness's
    own counts) with Open, the calculation note with Open and Download, and the report with Open and Download."""
    detail = _detail(ctx, run_id)
    if detail is None:
        return
    gw = ctx.gateway
    try:
        e = gw.run_engineering(run_id)
    except GatewayError:
        e = None
    try:
        report = gw.report_html(run_id)
    except GatewayError:
        report = ""
    with ui.column().classes("w-full gap-2").mark(f"thread-results-{run_id}"):
        if e is not None and e.verdicts:
            with card().classes("gap-2 eng-thread-card").mark(f"thread-checks-{run_id}"):
                checks_summary(ctx, e)
                button(
                    ctx.tr("thread.open_checks"), kind="secondary", small=True, icon="fact_check",
                    on_click=go(f"/runs/{run_id}"),
                ).mark(f"thread-checks-open-{run_id}")  # fmt: skip
        if e is not None and (e.traces or e.verdicts):

            def note_file() -> None:
                ui.download.content(calc_note_html(ctx, detail, e), f"{run_id}-calc-note.html", media_type="text/html")

            _file_message(
                ctx, "calculate", ctx.tr("eng.calc.note"), detail, f"/runs/{run_id}/calc-note", note_file, "calc-note"
            )
        if report:

            def report_file() -> None:
                ui.download.content(report, f"{run_id}-report.html", media_type="text/html")

            _file_message(ctx, "description", ctx.tr("run.report"), detail, f"/runs/{run_id}", report_file, "report")


def _file_message(
    ctx: UiContext,
    icon: str,
    title: str,
    detail: RunDetail,
    open_path: str,
    download: Callable[[], None],
    kind: str,
) -> None:
    run_id = detail.summary.run_id
    with card().classes("gap-2 eng-thread-card").mark(f"thread-{kind}-{run_id}"):
        with ui.row().classes("w-full items-center no-wrap gap-2"):
            ui.icon(icon).classes("eng-muted text-xl")
            ui.label(title).classes("eng-body text-weight-medium col")
            if detail.draft:
                badge(ctx.tr("run.draft"), "waiting")
            else:
                badge(ctx.tr("run.signed"), "ok")
        with ui.row().classes("gap-2"):
            button(ctx.tr("open"), kind="secondary", small=True, on_click=go(open_path)).mark(
                f"thread-{kind}-open-{run_id}"
            )
            button(ctx.tr("thread.download"), kind="ghost", small=True, icon="download", on_click=download).mark(
                f"thread-{kind}-download-{run_id}"
            )
