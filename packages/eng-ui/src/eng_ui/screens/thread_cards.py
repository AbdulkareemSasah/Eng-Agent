"""A run read as the assistant's reply in the conversation, at the density of a chat reply.

``run_reply`` draws the whole reply: one sentence saying what the run does, the steps as one collapsed activity line
(a live line naming the current step while it runs), the small cards the run stopped for, answered in place, the
result in a few lines of prose with the harness's own counts, and the files as attachment chips. Its parts are also
usable alone: ``run_progress`` (the activity), ``pending_cards`` (what waits) and ``result_messages`` (the result
and the files).

The sentences are fixed (Arabic or English, the interface's language) and filled only with what the gateway gives:
step titles, statuses, counts, names and notes are copied, never worked out or changed. Ids, hashes and server
section names appear only in a step's expanded details. The run page stays reachable from "Open full details".
"""

from __future__ import annotations

import asyncio
import weakref
from collections.abc import Callable, Sequence
from typing import cast

from nicegui import background_tasks, run, ui

from eng_ui import applog
from eng_ui.context import UiContext
from eng_ui.engineering import CheckStatus, RunEngineering, Verdict
from eng_ui.gateway import (
    AgentReply,
    GatewayError,
    HarnessGateway,
    RunDetail,
    RunState,
    ServerEntry,
    StepState,
    StepView,
)
from eng_ui.i18n import counted
from eng_ui.i18n_requests import shown, shown_in
from eng_ui.not_linked import NOT_LINKED
from eng_ui.screens._common import (
    STEP_ICONS,
    answering_name,
    button,
    clickable,
    details,
    engineer_name_card,
    go,
    is_not_linked,
    mono,
    note,
    notify_error,
    run_title,
)
from eng_ui.screens.approval import approval_answer, sign_off_exceptions, sign_off_form
from eng_ui.screens.ask import ask_inline
from eng_ui.screens.previews import run_outputs
from eng_ui.screens.run_engineering import calc_note_html
from eng_ui.screens.run_view import reconcile_card, step_name

_CURRENT = (StepState.RUNNING, StepState.WAITING, StepState.FAILED)
_FINISHED = (StepState.DONE, StepState.SKIPPED)
_LIVE = (RunState.RUNNING, RunState.WAITING)
# The order the engineer reads the checks in: what failed or errored, then what needs the engineer.
_ATTENTION = (CheckStatus.FAILED, CheckStatus.ERROR, CheckStatus.NEEDS_ENGINEER)


# Each open request's card on a page, by request id: a second draw (two redraws racing) replaces it, never adds one.
_DRAWN: weakref.WeakValueDictionary[tuple[str, str], ui.element] = weakref.WeakValueDictionary()


def _once(element: ui.element, key: str) -> ui.element:
    """Keep ``element`` as the one card for ``key`` on this page, removing an earlier copy still drawn."""
    slot = (ui.context.client.id, key)
    earlier = _DRAWN.get(slot)
    if earlier is not None and earlier is not element and not earlier.is_deleted:
        earlier.delete()
    _DRAWN[slot] = element
    return element


def _detail(ctx: UiContext, run_id: str) -> RunDetail | None:
    try:
        return ctx.gateway.run(run_id)
    except GatewayError:
        return None


def _sep(ctx: UiContext) -> str:
    return "، " if ctx.lang == "ar" else ", "


def _iso(value: str) -> str:
    """A copied value inside a sentence, isolated so a Latin name keeps its order in an Arabic sentence."""
    return f"⁨{value}⁩"


def _say(text: str, *, muted: bool = False) -> ui.label:
    """One sentence of the reply, at body size; it lays out by its own text (Arabic right to left in an English
    interface, and the other way round)."""
    return ui.label(text).classes("eng-reply-text" + (" eng-muted" if muted else "")).props('dir="auto"')


def _bullet(text: str) -> ui.label:
    """One line of a list in the reply, laid out by its own text."""
    return ui.label(text).props('dir="auto"')


# ---- the whole reply -----------------------------------------------------------------------------------------------
def run_key(detail: RunDetail) -> object:
    """What a redraw of the reply would change: the run's state, its steps' states, what waits on the engineer
    and whether it was signed. A poll comparing this refreshes only when the run moved, so a tick while the
    engineer is typing (or has picked a choice) into a pending card leaves that card — and its half-typed
    answer — alone."""
    return (
        detail.summary.state,
        tuple(st.state for st in detail.steps),
        detail.approvals,
        detail.inputs,
        detail.awaiting_sign_off,
        tuple(q.step_id for q in detail.reconcile),
        detail.signed_by,
    )


def run_reply(ctx: UiContext, run_id: str, on_done: Callable[[], object] | None = None) -> None:
    """The run as one reply: what it does, the activity, what it stopped for, the result and the files.

    The reply's own container is drawn at once; what it reads from the gateway (the run, its summary, which may ask
    the language model, its engineering, files and open requests) is fetched off the event loop, then drawn into it.
    A fill for a container the thread has since replaced is dropped; a run that cannot be read yet says so in one
    line and is read again shortly (a busy journal under load); any failure is logged and said in the thread, never
    lost. The conversation's own poll draws the reply anew when the run moves."""
    box = ui.column().classes("w-full gap-3").mark(f"reply-box-{run_id}")

    async def fill(attempt: int = 0) -> None:
        try:
            kept = _ENDED.get((run_id, ctx.lang))
            reading = kept if kept is not None else _Reading(ctx.gateway, run_id, ctx.lang)
            failed = ""
            try:  # the quick reads first, then the summary, which may ask the language model or wait on a live run
                if kept is None:  # a run that has ended draws from what was read once; a live one reads again
                    await asyncio.wait_for(run.io_bound(reading.prefetch), _READ_S)
                    try:
                        await asyncio.wait_for(run.io_bound(reading.prefetch_summary), _SUMMARY_S)
                    except TimeoutError:
                        reading.no_summary()  # the fixed sentences stand in this time; the next draw asks again
                    else:
                        reading.keep_if_ended()
            except TimeoutError:
                failed = ctx.tr("reply.slow")
            if box.is_deleted:
                return  # the thread drew a newer reply meanwhile: that one fills itself
            box.clear()
            with box:
                rctx = ReadingContext(ctx, reading)
                detail = None if failed else _detail(rctx, run_id)
                if detail is None:  # not read (yet): say so, and read again shortly
                    reason = failed or reading.refusal("run", run_id) or ctx.tr("reply.reading")
                    _log.warning("the reply of run %s is not drawn yet (attempt %d): %s", run_id, attempt + 1, reason)
                    note(reason, kind="info").mark(f"reply-pending-{run_id}")
                    if attempt < _RETRIES:
                        ui.timer(
                            _RETRY_S * (attempt + 1), lambda: background_tasks.create(fill(attempt + 1)), once=True
                        )
                    return
                _draw_reply(rctx, detail, answered)
        except Exception as exc:  # a draw that fails says so in the thread; it is never lost in a background task
            _log.exception("the reply of run %s could not be drawn", run_id)
            if not box.is_deleted:
                with box:
                    note(str(exc) or type(exc).__name__, kind="error").mark(f"reply-error-{run_id}")

    def answered() -> None:
        background_tasks.create(fill(), name=f"reply {run_id}")
        if on_done is not None:
            on_done()

    background_tasks.create(fill(), name=f"reply {run_id}")


def _draw_reply(ctx: UiContext, detail: RunDetail, answered: Callable[[], object]) -> None:
    run_id = detail.summary.run_id
    summary, refused = _run_summary(ctx, run_id)
    e = _engineering(ctx, run_id)
    with ui.column().classes("w-full gap-3 eng-reply").mark(f"reply-{run_id}"):
        if summary is not None:  # the model's words on what the run did and found, numbers as stored
            with ui.column().classes("w-full gap-3").mark(f"reply-summary-{run_id}"):
                agent_prose(ctx, summary)
        else:  # the fixed sentences, in the same places
            _say(_intro(ctx, detail)).mark(f"reply-intro-{run_id}")
            _fixed_prose(ctx, detail, e)
            if refused:
                _say(refused, muted=True).classes("eng-small").mark(f"reply-summary-refused-{run_id}")
        run_progress(ctx, run_id)
        _escalation(ctx, detail)
        if summary is not None:  # what it needs and the next step, then the cards they point to
            agent_asks(ctx, summary)
        pending_cards(ctx, run_id, on_done=answered, lead_in=summary is None)
        with ui.column().classes("w-full gap-2").mark(f"thread-results-{run_id}"):
            if summary is not None:
                agent_rest(ctx, summary, _project_folder(ctx), asks=False)
                _signed_line(ctx, detail)
            else:
                _fixed_rest(ctx, detail, e)
            _files_and_link(ctx, detail, e)


def _escalation(ctx: UiContext, detail: RunDetail) -> None:
    """Why the run stopped for the engineer, as its journal records it: the reason in words, the detail as written
    (lane 15's walk: the next step said 'the reason below' with no reason below it)."""
    reason = detail.escalation_reason
    if not reason:
        return
    words = shown(reason, ctx.lang)
    if words == reason:  # a reason the table does not word: its code, readable
        words = reason.replace("_", " ")
    run_id = detail.summary.run_id
    with ui.column().classes("w-full gap-1").mark(f"reply-escalation-{run_id}"):
        note(ctx.tr("reply.escalated", reason=words), kind="warn")
        if detail.escalation_detail:
            _say(shown_in(detail.escalation_detail, ctx.lang), muted=True).classes("eng-small")


# The reads of runs that have ended, kept for later draws (a long thread redraws its finished runs from memory).
_ENDED: dict[tuple[str, str], _Reading] = {}
_RETRIES = 5  # a run not read yet is read again this many times, a little later each time
_RETRY_S = 2.0
_READ_S = 20.0  # the quick reads of one draw; longer means the gateway is stuck, and the thread says so
_SUMMARY_S = 8.0  # the summary may ask the language model; past this the fixed sentences stand in for this draw
_log = applog.logger("thread")

# The gateway reads a reply's draw makes, answered from one fetch made off the event loop (``_Reading.prefetch``).
_CHANGES_SHOWN = 5  # the first change rows an approval card lists; the count and the full page give the rest
_READS = frozenset({"run", "run_summary", "run_engineering", "servers", "active_project", "report_html", "previews",
                    "approval", "input_request", "profile"})  # fmt: skip


class _Reading:
    """A read-only view of the gateway for one draw of a run's reply: the reads are fetched together off the event
    loop, then answered from memory; any other call (an answer, a resume) goes to the gateway itself and forgets
    what was read, so whatever draws next reads the run as it is now."""

    def __init__(self, gateway: HarnessGateway, run_id: str, lang: str) -> None:
        self.real = gateway
        self._run_id = run_id
        self._lang = lang
        self._kept: dict[tuple[object, ...], tuple[bool, object]] = {}

    def _read(self, name: str, *args: object) -> object:
        key = (name, *args)
        if key not in self._kept:
            try:
                self._kept[key] = (True, getattr(self.real, name)(*args))
            except GatewayError as exc:
                self._kept[key] = (False, exc)
        ok, value = self._kept[key]
        if not ok:
            raise cast(GatewayError, value)
        return value

    def prefetch(self) -> None:
        """The reads the reply's draw makes, all but the summary, done now (call it through run.io_bound)."""
        detail = self._read_quietly("run", self._run_id)
        self._read_quietly("run_engineering", self._run_id)
        for name in ("servers", "active_project", "profile"):
            self._read_quietly(name)
        self._read_quietly("report_html", self._run_id)
        self._read_quietly("previews", self._run_id)
        if isinstance(detail, RunDetail):
            for request_id in (*detail.approvals, *((detail.sign_off_request,) if detail.sign_off_request else ())):
                self._read_quietly("approval", request_id)
            for request_id in detail.inputs:
                self._read_quietly("input_request", request_id)

    def prefetch_summary(self) -> None:
        """The run's summary (worded by the language model when one is set up), done now (through run.io_bound)."""
        self._read_quietly("run_summary", self._run_id, self._lang)

    def keep_if_ended(self) -> None:
        """Keep these reads for later draws when the run has ended (nothing it shows can change any more)."""
        detail = self._kept.get(("run", self._run_id))
        if detail is not None and detail[0] and isinstance(detail[1], RunDetail):
            ended = detail[1].summary.state in (RunState.DONE, RunState.FAILED, RunState.CANCELLED)
            if ended and not detail[1].awaiting_sign_off and not detail[1].approvals and not detail[1].inputs:
                _ENDED[(self._run_id, self._lang)] = self

    def refusal(self, name: str, *args: object) -> str:
        """Why the read ``name`` gave nothing, in words, or "" when it was not refused."""
        kept = self._kept.get((name, *args))
        return str(kept[1]) if kept is not None and not kept[0] else ""

    def no_summary(self) -> None:
        """The summary did not come in time: this draw uses the fixed sentences."""
        self._kept[("run_summary", self._run_id, self._lang)] = (False, GatewayError(NOT_LINKED))

    def _read_quietly(self, name: str, *args: object) -> object:
        try:
            return self._read(name, *args)
        except GatewayError:
            return None
        except Exception as exc:  # any failure of a read is kept as the gateway's refusal, in words, and logged
            _log.warning("reading %s for the reply failed: %s", name, exc)
            self._kept[(name, *args)] = (False, GatewayError(str(exc) or type(exc).__name__))
            return None

    def __getattr__(self, name: str) -> object:
        if name in _READS:
            return lambda *args: self._read(name, *args)
        self._kept.clear()  # a write: what was read may no longer hold
        _ENDED.pop((self._run_id, self._lang), None)
        return getattr(self.real, name)


class ReadingContext(UiContext):
    """The interface's context with its gateway replaced by ``reading`` (reads fetched off the event loop, answered
    from memory); every other attribute, read or set, is the real context's (so the language, the engineer's name and
    the stores are the ones the page uses)."""

    def __init__(self, ctx: UiContext, reading: object) -> None:  # the real context holds the state
        object.__setattr__(self, "_real", ctx)
        object.__setattr__(self, "_reading", reading)

    def __getattribute__(self, name: str) -> object:
        if name == "gateway":
            return object.__getattribute__(self, "_reading")
        if name in ("_real", "_reading", "__class__"):
            return object.__getattribute__(self, name)
        return getattr(object.__getattribute__(self, "_real"), name)

    def __setattr__(self, name: str, value: object) -> None:
        setattr(object.__getattribute__(self, "_real"), name, value)


def _run_summary(ctx: UiContext, run_id: str) -> tuple[AgentReply | None, str]:
    """The gateway's reply for the run (the model's words when linked), or None with the refusal in words; a part
    not linked yet is no refusal: the fixed sentences stand in, so the layout is the same either way."""
    try:
        return ctx.gateway.run_summary(run_id, ctx.lang), ""
    except GatewayError as exc:
        return None, "" if is_not_linked(exc) else str(exc)


def _project_folder(ctx: UiContext) -> str:
    try:
        project = ctx.gateway.active_project()
    except GatewayError:
        return ""
    return project.folder if project is not None else ""


def _intro(ctx: UiContext, detail: RunDetail) -> str:
    s = detail.summary
    model = s.model_file.replace("\\", "/").rsplit("/", 1)[-1]
    title = _iso(run_title(ctx, s))
    return (
        ctx.tr("reply.intro", title=title, model=_iso(model)) if model else ctx.tr("reply.intro_no_model", title=title)
    )


# ---- activity ------------------------------------------------------------------------------------------------------
def _programs(ctx: UiContext) -> dict[str, str]:
    """Each server section's program, as the server list gives it."""
    try:
        servers: Sequence[ServerEntry] = ctx.gateway.servers()
    except GatewayError:
        return {}
    return {e.name: e.program for e in servers if e.program}


def run_progress(ctx: UiContext, run_id: str) -> None:
    """The steps as one quiet line ("Read model, Plan changes, … · 7 steps", with a chevron) and, while the run is on
    a step, one live line naming it. Opening the line shows one thin line per step: a small status mark, the step's
    title, its program and its duration when given; opening a step shows its details in place."""
    detail = _detail(ctx, run_id)
    if detail is None:
        return
    steps = detail.steps
    if not steps:
        _say(ctx.tr(f"run.doing.{detail.summary.state.value}"), muted=True).classes("eng-reply").mark(
            f"thread-progress-{run_id}"
        )
        return
    current = next((st for st in steps if st.state in _CURRENT), None)
    programs = _programs(ctx)
    done = sum(1 for st in steps if st.state in _FINISHED)
    named: dict[str, int] = {}  # each step name once, in order, with how many steps carry it (lane 15's walk)
    for st in steps:
        named[step_name(ctx, st)] = named.get(step_name(ctx, st), 0) + 1
    titles = _sep(ctx).join(
        ctx.tr("reply.step_times", name=_iso(name), n=n) if n > 1 else _iso(name) for name, n in named.items()
    )
    count = (
        ctx.tr("reply.steps", n=len(steps)) if done == len(steps) else ctx.tr("reply.steps_of", done=done, n=len(steps))
    )
    opened = {"value": False}
    with ui.column().classes("w-full gap-0 eng-reply").mark(f"thread-progress-{run_id}"):
        line = ui.row().classes("eng-activity items-center no-wrap gap-2 cursor-pointer")
        with line:
            ui.icon("checklist").classes("eng-reply-icon")
            ui.label(titles).classes("ellipsis col").mark(f"thread-progress-titles-{run_id}")
            ui.label(count).classes("eng-nowrap").mark(f"thread-progress-count-{run_id}")
            chevron = ui.icon("expand_more").classes("eng-reply-icon")
        if current is not None and detail.summary.state in _LIVE and current.state is not StepState.FAILED:
            with ui.row().classes("eng-activity items-center no-wrap gap-2").mark(f"thread-live-{run_id}"):
                if current.state is StepState.RUNNING:
                    ui.spinner(size="14px").classes("eng-muted")
                else:
                    ui.icon("pause_circle").classes("eng-reply-icon is-waiting")
                ui.label(ctx.tr(f"reply.now.{current.state.value}", step=_iso(step_name(ctx, current))))
        steps_box = ui.column().classes("gap-0 eng-step-lines").mark(f"thread-steps-{run_id}")
        with steps_box:
            for st in steps:
                _step_line(ctx, run_id, st, programs)
        steps_box.set_visibility(False)

    def toggle() -> None:
        opened["value"] = not opened["value"]
        steps_box.set_visibility(opened["value"])
        chevron.name = "expand_less" if opened["value"] else "expand_more"
        line.props["aria-expanded"] = "true" if opened["value"] else "false"
        line.update()

    clickable(line, toggle, role="button").mark(f"thread-progress-toggle-{run_id}")
    line.props["aria-expanded"] = "false"


def _step_line(ctx: UiContext, run_id: str, st: StepView, programs: dict[str, str]) -> None:
    icon, state_class = STEP_ICONS[st.state.value]
    has_more = bool(st.detail or st.warnings or st.result or st.checks or st.server or st.inputs)
    with ui.column().classes("w-full gap-0").mark(f"thread-step-{run_id}-{st.step_id}"):
        row = ui.row().classes("eng-step-line w-full items-center no-wrap gap-2")
        with row:
            ui.icon(icon).classes(f"eng-reply-icon {state_class}")
            ui.label(step_name(ctx, st)).classes("col")
            program = programs.get(st.server, "")
            if program:
                ui.label(program).classes("eng-muted")
            if st.seconds:  # only a duration the harness gave
                ui.label(ctx.tr("reply.seconds", n=f"{st.seconds:g}")).classes("eng-muted")
            if st.state in (StepState.FAILED, StepState.WAITING):
                ui.label(ctx.tr(f"state.{st.state.value}")).classes(state_class)
        if not has_more:
            return
        more = ui.column().classes("w-full gap-0 eng-step-more").mark(f"thread-step-more-{run_id}-{st.step_id}")
        with more:
            if st.detail:
                ui.label(st.detail).classes("eng-muted")
            for warning in st.warnings:
                ui.label(f"⚠ {warning}").classes("is-warn")
            if st.result:
                ui.label(st.result)
            for check in st.checks:
                ui.label(f"{check.title}: {ctx.tr(f'verdict.{check.verdict.value}')}").classes("eng-muted")
            ids = [x for x in (st.server, st.step_id, *st.inputs) if x]
            if ids:
                mono(" · ".join(ids), muted=True).classes("eng-ltr")
        more.set_visibility(False)

        def toggle() -> None:
            more.set_visibility(not more.visible)

        clickable(row.classes("cursor-pointer"), toggle, role="button")


# ---- what waits on the engineer --------------------------------------------------------------------------------------
def pending_cards(
    ctx: UiContext, run_id: str, on_done: Callable[[], object] | None = None, *, lead_in: bool = True
) -> None:
    """What the run stopped for, each as a small card answered in place, after one sentence saying what is needed.
    After an answer the cards draw again (the answered one is gone) and ``on_done`` runs. When an answer needs
    the engineer's name and none is known, one plain name card asks for it first instead of any pending card."""

    @ui.refreshable
    def cards() -> None:
        detail = _detail(ctx, run_id)
        if detail is None:
            return
        waiting = bool(detail.approvals or detail.inputs or detail.reconcile or detail.awaiting_sign_off)
        if waiting and not answering_name(ctx).strip():
            engineer_name_card(ctx, answered)
            return
        unshown = 0  # open requests the gateway lists but cannot present: no worker holds the run (the app closed)
        for request_id in detail.approvals:
            unshown += not _approval_card(ctx, request_id, answered, lead_in=lead_in)
        for request_id in detail.inputs:
            try:
                view = ctx.gateway.input_request(request_id)
            except GatewayError as exc:
                note(str(exc), kind="error")
                continue
            if view is None:
                unshown += 1
            else:
                if lead_in:
                    _say(ctx.tr("reply.needs_input"))
                with _once(ui.column().classes("w-full gap-1").mark(f"thread-input-{request_id}"), request_id):
                    ask_inline(ctx, view, answered)
        for question in detail.reconcile:
            if lead_in:
                _say(ctx.tr("reply.needs_reconcile"))
            with _once(ui.column().classes("w-full"), f"{run_id}:reconcile:{question.step_id}"):
                reconcile_card(ctx, run_id, question, answered)
        if detail.awaiting_sign_off:
            _sign_off_card(ctx, detail, answered, lead_in=lead_in)
        open_requests = detail.approvals or detail.inputs or detail.reconcile or detail.awaiting_sign_off
        if unshown or (detail.summary.state is RunState.PAUSED and not open_requests):
            _resume_card(ctx, run_id, answered)

    def answered() -> None:
        cards.refresh()
        if on_done is not None:
            on_done()

    with ui.column().classes("w-full gap-2 eng-reply").mark(f"thread-pending-{run_id}"):
        cards()


def _presented_now(gateway: HarnessGateway, run_id: str) -> bool:
    """True when the run's open approvals and data requests can all be shown (read from the gateway itself)."""
    try:
        detail = gateway.run(run_id)
        if detail is None:
            return False
        return all(gateway.approval(a) is not None for a in detail.approvals) and all(
            gateway.input_request(i) is not None for i in detail.inputs
        )
    except GatewayError:
        return True  # refused in words when drawn


def _resume_card(ctx: UiContext, run_id: str, on_done: Callable[[], object]) -> None:
    """A paused or interrupted run (the app closed while it ran): one quiet prompt to continue it where it stopped;
    what it asked for shows again once it runs."""

    async def go_on() -> None:
        gw = ctx.gateway
        real = gw.real if isinstance(gw, _Reading) else gw
        try:
            await run.io_bound(real.resume, run_id)
        except GatewayError as exc:
            notify_error(str(exc))
            return
        for _ in range(50):  # the resumed run presents its requests a moment after it runs: draw them then
            if await run.io_bound(_presented_now, real, run_id):
                break
            await asyncio.sleep(0.2)
        on_done()

    with _once(
        ui.column().classes("w-full gap-2 eng-reply-prompt").mark(f"thread-resume-{run_id}"), f"{run_id}:resume"
    ):
        ui.label(ctx.tr("reply.paused")).classes("eng-reply-title")
        ui.label(ctx.tr("reply.paused_hint")).classes("eng-muted")
        button(ctx.tr("reply.resume"), kind="primary", icon="play_arrow", small=True, on_click=go_on).classes(
            "self-start eng-flip"
        ).mark(f"thread-resume-go-{run_id}")


def _approval_card(ctx: UiContext, request_id: str, on_done: Callable[[], object], *, lead_in: bool = True) -> bool:
    """The approval as a quiet prompt; False when the gateway lists it but cannot present it (the run must resume)."""
    try:
        view = ctx.gateway.approval(request_id)
    except GatewayError as exc:
        note(str(exc), kind="error")
        return True  # refused in words, shown above
    if view is None:
        return False
    if lead_in:
        _say(ctx.tr("reply.needs_approval"))
    with _once(ui.column().classes("w-full gap-2 eng-reply-prompt").mark(f"thread-approval-{request_id}"), request_id):
        ui.label(shown(view.title, ctx.lang)).classes("eng-reply-title")
        if view.preview_error:  # what the hash binds could not be shown as checked: no answer is offered here
            note(view.preview_error, kind="error")
            return True
        with ui.column().classes("w-full gap-1").mark(f"thread-approval-changes-{request_id}"):
            for item in view.shown_items:  # each item the hash covers on its own line, as the preview names it
                ui.label(shown(item.label, ctx.lang)).classes("eng-muted").mark(
                    f"thread-approval-item-{request_id}-{item.id}"
                )
            for row in view.changes[:_CHANGES_SHOWN]:  # what a change does, as the harness lists it: copied
                before = _iso(row.before) if row.before else "—"
                ui.label(f"{_iso(row.element)} · {shown(row.field, ctx.lang)}: {before} → {_iso(row.after)}").classes(
                    "eng-small eng-muted"
                ).mark(f"thread-approval-row-{request_id}")
            if view.changes_given:
                ui.label(ctx.tr("approval.total", n=len(view.changes))).classes("eng-small eng-subtle")
        approval_answer(ctx, view, on_done, compact=True)
    return True


def _sign_off_card(ctx: UiContext, detail: RunDetail, on_done: Callable[[], object], *, lead_in: bool = True) -> None:
    run_id = detail.summary.run_id
    exceptions = sign_off_exceptions(detail)
    if lead_in:
        _say(ctx.tr("reply.needs_sign_off"))
    with _once(ui.column().classes("w-full gap-2").mark(f"thread-sign-off-{run_id}"), f"{run_id}:sign-off"):
        if detail.sign_off_request:
            try:
                view = ctx.gateway.approval(detail.sign_off_request)
            except GatewayError:
                view = None
            if view is not None and view.preview_error:  # what the hash binds could not be shown: no sign-off here
                note(view.preview_error, kind="error")
                return
            if view is not None:  # what is signed, as the preview names it: the outputs and the outcome (lane 15)
                with ui.column().classes("w-full gap-1").mark(f"thread-sign-off-items-{run_id}"):
                    for item in view.shown_items:
                        if item.id.startswith("exc_"):
                            continue  # an exception is asked for a reason in the form below
                        ui.label(shown_in(item.label, ctx.lang)).classes(
                            "eng-body" if item.id == "outcome" else "eng-muted"
                        ).mark(f"thread-sign-off-item-{run_id}-{item.id}")
        sign_off_form(ctx, detail, exceptions, on_done, compact=True)


# ---- the result ----------------------------------------------------------------------------------------------------
def result_messages(ctx: UiContext, run_id: str) -> None:
    """The result in a few lines: how many checks and how they ended, as the harness counted them; the items that need
    the engineer first, by name, with the note the harness gave; how the run ended when it did not finish; then the
    files as attachment chips and a small link to the full details."""
    detail = _detail(ctx, run_id)
    if detail is None:
        return
    e = _engineering(ctx, run_id)
    with ui.column().classes("w-full gap-2 eng-reply").mark(f"thread-results-{run_id}"):
        _fixed_prose(ctx, detail, e)
        _fixed_rest(ctx, detail, e)
        _files_and_link(ctx, detail, e)


def _engineering(ctx: UiContext, run_id: str) -> RunEngineering | None:
    try:
        return ctx.gateway.run_engineering(run_id)
    except GatewayError:
        return None


def _fixed_prose(ctx: UiContext, detail: RunDetail, e: RunEngineering | None) -> None:
    """Without a model's words: how the run ended when it did not finish, and the harness's counts of the checks."""
    run_id = detail.summary.run_id
    if detail.summary.state is RunState.FAILED:
        failed = next((st for st in detail.steps if st.state is StepState.FAILED), None)
        if failed is not None:
            _say(ctx.tr("reply.failed_at", step=_iso(step_name(ctx, failed)))).mark(f"reply-failed-{run_id}")
            if failed.detail:
                _say(failed.detail, muted=True)
        else:
            _say(ctx.tr("reply.failed")).mark(f"reply-failed-{run_id}")
        if detail.error:  # the engine's own text and traceback, only behind Details
            with details(ctx):
                _say(detail.error, muted=True).mark(f"reply-error-{run_id}")
    if e is not None and e.verdicts:
        _checks_counts(ctx, run_id, e)


def _fixed_rest(ctx: UiContext, detail: RunDetail, e: RunEngineering | None) -> None:
    """Without a model's words: what needs the engineer first, by name, then whether the results are signed."""
    if e is not None and e.verdicts:
        _attention(ctx, detail.summary.run_id, e)
    _signed_line(ctx, detail)


def _signed_line(ctx: UiContext, detail: RunDetail) -> None:
    if detail.summary.state is RunState.DONE:
        if detail.signed_by:
            _say(ctx.tr("reply.signed", name=_iso(detail.signed_by)), muted=True)
        elif not detail.awaiting_sign_off:
            _say(ctx.tr("reply.draft"), muted=True)


def _files_and_link(ctx: UiContext, detail: RunDetail, e: RunEngineering | None) -> None:
    run_id = detail.summary.run_id
    _file_chips(ctx, detail, e)
    ui.link(ctx.tr("reply.full_details"), f"/runs/{run_id}").classes("eng-reply-link").mark(f"thread-open-run-{run_id}")


def _checks_counts(ctx: UiContext, run_id: str, e: RunEngineering) -> None:
    sep = _sep(ctx)
    for i, c in enumerate(e.check_counts):
        parts = [
            f"{n} {ctx.tr(f'cstatus.{status.value}')}"
            for status in (*_ATTENTION, CheckStatus.PASSED, CheckStatus.NOT_APPLICABLE)
            if (n := c.of(status))
        ]
        _say(ctx.tr("reply.checks", counted=counted(c.total, "check", ctx.lang), parts=sep.join(parts))).mark(
            f"thread-checks-{run_id}-{i}"
        )
    if not e.check_counts:
        _say(ctx.tr("eng.checks.no_counts"), muted=True).mark(f"thread-checks-{run_id}-none")


def _attention(ctx: UiContext, run_id: str, e: RunEngineering) -> None:
    first: list[Verdict] = [v for status in _ATTENTION for v in e.verdicts if v.status is status]
    if first:
        _say(ctx.tr("reply.attention"))
        with ui.column().classes("w-full gap-0 eng-reply-list").mark(f"thread-attention-{run_id}"):
            for v in first:
                ratio = f"{v.ratio:.2f}" if v.ratio is not None else ""  # as given, two places
                status = ctx.tr(f"cstatus.{v.status.value}")
                tail = f" · {_iso(ratio)}" if ratio else ""
                _bullet(f"• {status}: {_iso(v.subject)} · {_iso(v.title or v.check_id)}{tail}")
                if v.note:
                    ui.label(v.note).classes("eng-muted eng-reply-indent")


def _file_chips(ctx: UiContext, detail: RunDetail, e: RunEngineering | None) -> None:
    """The run's files as attachment chips: the report, the calculation note, the schedules and each drawing."""
    run_id = detail.summary.run_id
    outputs = run_outputs(ctx, run_id)
    if outputs is None:
        return
    with ui.row().classes("gap-2 q-mt-xs").mark(f"thread-files-{run_id}"):
        if outputs.report:

            def report_file(content: str = outputs.report) -> None:
                ui.download.content(content, f"{run_id}-report.html", media_type="text/html")

            _chip(
                ctx,
                "description",
                ctx.tr("run.report"),
                ctx.tr("reply.kind.page"),
                report_file,
                f"thread-file-report-{run_id}",
            )
        if outputs.calc_note and e is not None:
            engineering = e

            def note_file() -> None:
                ui.download.content(
                    calc_note_html(ctx, detail, engineering), f"{run_id}-calc-note.html", media_type="text/html"
                )

            _chip(ctx, "calculate", ctx.tr("eng.calc.note"), ctx.tr("reply.kind.page"), go(f"/runs/{run_id}/calc-note"),
                  f"thread-file-calc-note-{run_id}", download=note_file)  # fmt: skip
        if outputs.schedule:
            _chip(ctx, "table_chart", ctx.tr("eng.schedule.title"), ctx.tr("reply.rows", n=outputs.schedule),
                  go(f"/runs/{run_id}"), f"thread-file-schedule-{run_id}")  # fmt: skip
        if outputs.quantities:
            _chip(ctx, "straighten", ctx.tr("eng.qty.title"), ctx.tr("reply.rows", n=outputs.quantities),
                  go(f"/runs/{run_id}"), f"thread-file-quantities-{run_id}")  # fmt: skip
        for p in outputs.previews:
            _chip(ctx, "draft", p.title, ctx.tr(f"preview.kind.{p.kind.value}"), go(f"/previews/{p.preview_id}"),
                  f"thread-file-preview-{p.preview_id}")  # fmt: skip


def _chip(
    ctx: UiContext,
    icon: str,
    name: str,
    kind: str,
    on_open: Callable[[], object],
    marker: str,
    *,
    download: Callable[[], None] | None = None,
) -> None:
    with clickable(ui.row().classes("eng-file-chip items-center no-wrap gap-2 cursor-pointer"), on_open).mark(marker):
        ui.icon(icon).classes("eng-reply-icon")
        with ui.column().classes("gap-0"):
            ui.label(name).classes("eng-file-name")
            ui.label(kind).classes("eng-file-kind")
        if download is not None:
            save = ui.button(icon="download").props("flat round dense size=sm").classes("eng-muted")
            save.on("click.stop", lambda _e: download())  # the chip itself opens the file; this one saves it
            save.mark(f"{marker}-download").tooltip(ctx.tr("thread.download"))


# ---- the agent's reply to a message ----------------------------------------------------------------------------------
_REPLY_LISTS = ("sources", "needs", "wrote", "unread", "read", "to_open")


def reply_parts(reply: AgentReply) -> dict[str, object]:
    """The reply's text parts as plain JSON values, kept with the message so the thread can draw them again."""
    return {
        "understood": reply.understood,
        "result": reply.result,
        "next_step": reply.next_step,
        **{name: list(getattr(reply, name)) for name in _REPLY_LISTS},
        "compacted": reply.compacted,
    }


def reply_from_parts(parts: dict[str, object] | None) -> AgentReply | None:
    """The reply kept with a message, or None for a message that kept no parts (a plain line)."""
    if not parts or not isinstance(parts.get("understood"), str):
        return None

    def items(name: str) -> tuple[str, ...]:
        value = parts.get(name)
        return tuple(str(v) for v in value) if isinstance(value, list) else ()

    return AgentReply(
        understood=str(parts["understood"]),
        result=str(parts.get("result") or ""),
        next_step=str(parts.get("next_step") or ""),
        sources=items("sources"),
        needs=items("needs"),
        wrote=items("wrote"),
        unread=items("unread"),
        read=items("read"),
        to_open=items("to_open"),
        compacted=folded if isinstance(folded := parts.get("compacted"), int) else 0,
    )


def agent_reply(
    ctx: UiContext, reply: AgentReply, project: str = "", on_open: Callable[[str], object] | None = None
) -> None:
    """The agent's reply in its fixed order, at the reply's density: what it understood and the result as prose, the
    sources and what it read as a quiet small list, what needs the engineer as the same list as a run's, what it wrote
    as file chips (each with Put in project folder), and the next step as one line. Every part is shown as given."""
    with ui.column().classes("w-full gap-3 eng-reply").mark("agent-reply"):
        agent_prose(ctx, reply)
        agent_rest(ctx, reply, project, on_open=on_open)


def agent_prose(ctx: UiContext, reply: AgentReply) -> None:
    """What the agent understood and the result, as prose."""
    if reply.understood:
        _say(reply.understood).classes("eng-prewrap").mark("agent-understood")
    if reply.result:
        _say(reply.result).classes("eng-prewrap").mark("agent-result")


def agent_asks(ctx: UiContext, reply: AgentReply) -> None:
    """What needs the engineer and the next step: in a run's reply they come before the cards they point to."""
    if reply.needs:
        _say(ctx.tr("conv.r.needs"))
        with ui.column().classes("w-full gap-0 eng-reply-list").mark("agent-needs"):
            for need in reply.needs:
                _bullet(f"• {need}")
    if reply.next_step:
        _say(f"{ctx.tr('conv.r.next')} {reply.next_step}").mark("agent-next")


def agent_rest(
    ctx: UiContext,
    reply: AgentReply,
    project: str = "",
    *,
    asks: bool = True,
    on_open: Callable[[str], object] | None = None,
) -> None:
    """The parts after the prose: sources and what was read, what needs the engineer, what it wrote, the next step
    (``asks=False`` when needs and the next step were drawn before the cards)."""
    if reply.unread:  # what was not read in full stays in view: it limits the answer
        with ui.column().classes("w-full gap-0 eng-quiet-list").mark("agent-unread"):
            ui.label(ctx.tr("conv.r.unread")).classes("eng-label is-warn")
            for line in reply.unread:
                _bullet(f"• {line}").classes("eng-small is-warn")
    if reply.sources or reply.read:  # sources and reads name files and runs by id: one quiet line, opened on a click
        _sources(ctx, reply)
    if asks and reply.needs:
        _say(ctx.tr("conv.r.needs"))
        with ui.column().classes("w-full gap-0 eng-reply-list").mark("agent-needs"):
            for need in reply.needs:
                _bullet(f"• {need}")
    if reply.to_open and on_open is not None:  # model files it asked to read: opened only on the engineer's click
        _say(ctx.tr("agent.to_open"))
        with ui.row().classes("gap-2").mark("agent-to-open"):
            for n, path in enumerate(reply.to_open):
                name = path.replace("\\", "/").rsplit("/", 1)[-1]

                def read_it(chosen: str = path) -> None:
                    on_open(chosen)

                with clickable(
                    ui.row().classes("eng-file-chip items-center no-wrap gap-2 cursor-pointer"), read_it, role="button"
                ).mark(f"agent-open-{n}"):
                    ui.icon("menu_open").classes("eng-reply-icon")
                    with ui.column().classes("gap-0"):
                        ui.label(ctx.tr("agent.open_to_read")).classes("eng-file-name")
                        ui.label(name).classes("eng-file-kind eng-ltr").props('dir="ltr"')
    if reply.wrote:
        _say(ctx.tr("conv.r.wrote"), muted=True)
        with ui.row().classes("gap-2").mark("agent-wrote"):
            for n, draft in enumerate(reply.wrote):
                _draft_chip(ctx, draft, project, n)
    if asks and reply.next_step:
        _say(f"{ctx.tr('conv.r.next')} {reply.next_step}").mark("agent-next")
    if reply.compacted:  # a long conversation: the older turns are kept as one line each, the stated facts exactly
        _say(ctx.tr("agent.compacted", n=reply.compacted), muted=True).classes("eng-small").mark("agent-compacted")


def _draft_chip(ctx: UiContext, draft: str, project: str, n: int) -> None:
    """A file the agent wrote, as an attachment chip: its name, the folder it sits in, and Put in project folder."""
    name = draft.replace("\\", "/").rsplit("/", 1)[-1]
    folder = draft[: len(draft) - len(name)].rstrip("/\\")
    with ui.row().classes("eng-file-chip items-center no-wrap gap-2").mark(f"agent-draft-{n}"):
        ui.icon("draft").classes("eng-reply-icon")
        with ui.column().classes("gap-0"):
            ui.label(name).classes("eng-file-name eng-ltr").props('dir="ltr"')
            if folder:
                ui.label(folder).classes("eng-file-kind eng-ltr").props('dir="ltr"')
        _deliver_action(ctx, draft, name, project, n)


def _deliver_action(ctx: UiContext, draft: str, name: str, project: str, n: int) -> None:
    """Put in project folder: a small action beside the file's name. It names the target in the project folder first
    and writes only when the engineer confirms; the gateway refuses a target that exists (never replaced), in words."""
    target = name  # the file's own name at the project folder's top
    shown = "/".join(p for p in (project.replace("\\", "/").rstrip("/"), target) if p)
    action = ui.button(icon="drive_file_move").props("flat round dense size=sm").classes("eng-muted")
    action.mark(f"agent-deliver-{n}").tooltip(ctx.tr("agent.deliver"))
    action.props["aria-label"] = ctx.tr("agent.deliver")
    with (
        action,
        ui.menu().classes("eng-raised").mark(f"agent-deliver-menu-{n}") as menu,
        ui.column().classes("gap-2 q-pa-sm eng-reply").style("max-width: 360px"),
    ):
        ui.label(ctx.tr("agent.deliver_to")).classes("eng-small eng-muted")
        ui.label(shown).classes("eng-small eng-mono eng-ltr").props('dir="ltr"').mark(f"agent-deliver-target-{n}")
        refusal = ui.label("").classes("eng-small is-error").mark(f"agent-deliver-refused-{n}")
        refusal.set_visibility(False)

        def put() -> None:
            try:
                written = ctx.gateway.deliver(draft, target)  # the path the harness wrote
            except GatewayError as exc:
                refusal.text = str(exc)
                refusal.set_visibility(True)
                return
            menu.close()
            action.props["icon"] = "check"
            action.disable()
            action.update()
            ui.notify(ctx.tr("agent.delivered", target=written or shown), type="positive", classes="eng-ok")

        with ui.row().classes("gap-2"):
            button(ctx.tr("agent.deliver_confirm"), kind="primary", small=True, on_click=put).mark(
                f"agent-deliver-confirm-{n}"
            )
            button(ctx.tr("cancel"), kind="ghost", small=True, on_click=menu.close)


def _sources(ctx: UiContext, reply: AgentReply) -> None:
    with ui.column().classes("w-full gap-0").mark("agent-sources"):
        toggle = ui.row().classes("eng-activity items-center no-wrap gap-2 cursor-pointer")
        with toggle:
            ui.icon("menu_book").classes("eng-reply-icon")
            ui.label(ctx.tr("agent.sources_line", sources=len(reply.sources), read=len(reply.read)))
            chevron = ui.icon("expand_more").classes("eng-reply-icon")
        box = ui.column().classes("gap-0 eng-quiet-list eng-step-lines").mark("agent-sources-list")
        with box:
            for key, lines in (("conv.r.sources", reply.sources), ("conv.r.read", reply.read)):
                if not lines:
                    continue
                ui.label(ctx.tr(key)).classes("eng-label eng-muted q-mt-xs")
                for line in lines:
                    _bullet(f"• {line}").classes("eng-small eng-muted")
        box.set_visibility(False)

    def flip() -> None:
        box.set_visibility(not box.visible)
        chevron.name = "expand_less" if box.visible else "expand_more"

    clickable(toggle, flip, role="button").mark("agent-sources-toggle")
