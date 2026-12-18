"""The conversation: the app's main surface (owner's order of 2026-12-17), like the desktop agent apps.

The engineer writes what he wants in his own words. The gateway's `propose_run` says what the run still needs
(workflow, model file, design basis, write mode); each question shows its suggested answers, each labelled with where
it comes from, answered with one click or by typing. When nothing is missing, three lines say what will run and one
Start starts it. The run then lives in the same thread (the thread cards: progress, what waits, the results).

Nothing here decides an engineering value: a suggestion is the last run's, the template's, a file found in the
project folder, or the model's pick among those; the engineer confirms by clicking.
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Sequence
from functools import partial
from pathlib import Path

from nicegui import run, ui
from nicegui.events import MultiUploadEventArguments

from eng_ui import applog
from eng_ui.context import UiContext
from eng_ui.conversations import Conversation
from eng_ui.display import run_title
from eng_ui.gateway import (
    SETUP_KEYS,
    WORKFLOW_SETUP_KEYS,
    AgentReply,
    BasisValue,
    GatewayError,
    PermissionMode,
    RunDetail,
    RunProposal,
    RunState,
    SetupQuestion,
    WorkflowOption,
)
from eng_ui.i18n_requests import shown
from eng_ui.screens._common import basis_label, button, go, is_not_linked, note, notify_error
from eng_ui.screens.home import project_notes
from eng_ui.screens.thread_cards import agent_reply, reply_from_parts, reply_parts, run_key, run_reply

LIVE = (RunState.RUNNING, RunState.WAITING)
POLL_S = 3.0


def conversation_new(ctx: UiContext) -> None:
    """A new conversation: the greeting, the line about the model key when none is set, and the message box."""
    _thread_column(ctx, None)


def conversation_page(ctx: UiContext, conversation_id: str) -> None:
    conv = ctx.sync_conversations().get(conversation_id)
    if conv is None:
        with ui.column().classes("eng-thread w-full"):
            note(ctx.tr("conv.not_found"), kind="info")
        return
    _thread_column(ctx, conv)


def _thread_column(ctx: UiContext, conv: Conversation | None) -> None:
    ctx.sync_conversations()
    state: dict[str, str] = {"id": conv.conversation_id if conv is not None else ""}
    last_seen: dict[str, object] = {}  # the run's key as last drawn: the poll redraws exactly when the run moved

    def changed() -> None:  # the thread and the side bar (what waits, the conversation's state) redraw together
        thread.refresh()
        if ctx.side_refresh is not None:
            ctx.side_refresh()

    @ui.refreshable
    def thread() -> None:
        current = ctx.conversations.get(state["id"]) if state["id"] else None
        if current is None:
            _greeting(ctx)
            return
        _messages(ctx, current, changed)
        if current.run_id:
            # the run as the prefetch read it off the event loop (a journal read takes seconds on a busy machine);
            # read here only when no prefetch ran (the page's first draw)
            drawn = _RUN_READ.pop(current.run_id, None) or _safe(partial(ctx.gateway.run, current.run_id))
            if drawn is not None:
                last_seen["run"] = run_key(drawn)
            _run(ctx, current, changed)
        elif current.setup:
            _setup(ctx, current, changed)

    empty = not state["id"]
    with ui.column().classes("eng-thread w-full gap-4" + (" is-empty" if empty else "")).mark("conversation"):
        with ui.column().classes("eng-thread-body w-full gap-4"):
            thread()
        _composer(ctx, state, changed)

    async def poll() -> None:
        """Reads the run off the event loop and redraws only when something the thread shows moved (its state, what
        waits, the steps done), with the run's reply fetched first; a half-typed answer is never wiped by a tick."""
        current = ctx.conversations.get(state["id"]) if state["id"] else None
        if current is None or not current.run_id:
            return
        try:
            detail = await run.io_bound(ctx.gateway.run, current.run_id)
        except Exception as exc:  # a busy journal under load (not only a refusal): this tick passes, the next reads
            if not isinstance(exc, GatewayError):
                _log.warning("the conversation could not read run %s: %r", current.run_id, exc)
            return
        if detail is None:
            return
        # redraw exactly when the run moved since it was drawn (a waiting card that appeared after Start is never
        # missed), and never otherwise: a tick must not wipe a half-typed answer (walk3)
        if run_key(detail) != last_seen.get("run"):
            await run.io_bound(_prefetch, ctx, current.conversation_id)  # the run's new reply, off the event loop
            changed()  # the draw records the key it drew

    ui.timer(POLL_S, poll)
    _redraw_on_reconnect(changed)


def _redraw_on_reconnect(changed: Callable[[], object]) -> None:
    """After the page's connection dropped and came back, the thread is drawn anew: on reconnect NiceGUI may replay
    an older update after a newer one (walk: the run's reply drawn during the drop, then wiped by the replayed
    empty container), so the thread must not rely on what the page kept."""
    connects = {"n": 0}

    def connected() -> None:
        connects["n"] += 1
        if connects["n"] > 1:  # not the first connection: a reconnect
            ui.timer(0.2, changed, once=True)

    ui.context.client.on_connect(connected)


# ---- pieces --------------------------------------------------------------------------------------------------------
def _greeting(ctx: UiContext) -> None:
    ui.label(ctx.tr("conv.hello")).classes("eng-greeting").mark("conv-hello")
    project = _safe(ctx.gateway.active_project)
    if project is not None:  # what the project remembers, one click away (lane 22)
        ui.link(ctx.tr("memory.link"), f"/projects/{project.project_id}#memory").classes("eng-small").mark(
            "conv-memory"
        )
    project_notes(ctx, quiet=True)  # the workspace fallback line and the one-time import offer, quietly
    _model_key_line(ctx)
    _interrupted_line(ctx)


def _interrupted_line(ctx: UiContext) -> None:
    """Runs a stop left asking whether a write reached the model: one quiet line each, opening the run."""
    runs = _safe(ctx.gateway.runs) or ()
    for r in runs:
        detail = _safe(partial(ctx.gateway.run, r.run_id))
        if detail is None or not detail.reconcile:
            continue
        with ui.row().classes("items-center gap-2 eng-small eng-muted").mark(f"conv-interrupted-{r.run_id}"):
            ui.icon("restart_alt").classes("is-waiting")
            ui.label(ctx.tr("conv.interrupted", title=run_title(ctx, r)))
            button(ctx.tr("home.recover"), kind="ghost", small=True, on_click=go(f"/runs/{r.run_id}"))


def _model_key_line(ctx: UiContext) -> None:
    """One line when no language model reads the messages yet, with the way to add the key."""
    key: ProposalKey = ("", "", ())
    if key not in _PROPOSALS:
        found = _safe(lambda: ctx.gateway.propose_run("", {}))
        if found is None:
            return
        _PROPOSALS[key] = found
    if _PROPOSALS[key].by_model:
        return
    with ui.row().classes("items-center gap-2 eng-small eng-muted").mark("conv-no-model"):
        ui.label(ctx.tr("conv.no_model"))
        button(ctx.tr("conv.add_key"), kind="ghost", small=True, on_click=go("/providers/new")).mark("conv-add-key")


_SHOWN = 20  # the newest messages a conversation draws at first: a long thread opens without a stall
_EARLIER_SHOWN: dict[str, int] = {}  # per conversation, once the engineer asked for the older messages


def _messages(ctx: UiContext, conv: Conversation, changed: Callable[[], object]) -> None:
    def open_to_read(path: str) -> None:  # the engineer's own action: the next turn reads that model file
        name = path.replace(chr(92), "/").rsplit("/", 1)[-1]
        said = ctx.tr("agent.open_to_read_said", name=name)
        ctx.conversations.add_message(conv.conversation_id, "engineer", said)
        settle(ctx, conv.conversation_id, changed, lambda: _agent_turn(ctx, conv.conversation_id, said, (path,)))

    start = _EARLIER_SHOWN.get(conv.conversation_id, max(0, len(conv.messages) - _SHOWN))
    if start:  # a long conversation draws its newest messages; the older ones on the engineer's click

        def show_earlier() -> None:
            _EARLIER_SHOWN[conv.conversation_id] = 0
            changed()

        with ui.row().classes("w-full justify-center"):
            button(
                ctx.tr("conv.earlier", n=start), kind="ghost", small=True, icon="expand_less", on_click=show_earlier
            ).mark("conv-earlier")
    for n, m in enumerate(conv.messages):
        if n < start:
            continue
        if m.role == "engineer":
            with ui.row().classes("w-full justify-end"):
                ui.label(m.text).classes("eng-bubble eng-body").props('dir="auto"').mark(f"conv-msg-{n}")
        else:
            reply = reply_from_parts(m.parts)
            if reply is not None:  # the agent's reply, drawn part by part at the reply's density
                with ui.column().classes("w-full").mark(f"conv-msg-{n}"):
                    agent_reply(ctx, reply, conv.project, on_open=open_to_read)
            else:
                ui.label(m.text).classes("eng-body eng-reply").props('dir="auto"').mark(f"conv-msg-{n}")


def _setup_answers(conv: Conversation) -> dict[str, str]:
    """The four setup answers only; the basis values the engineer typed stay with the conversation."""
    return {k: v for k, v in conv.answers.items() if k in SETUP_KEYS}


def _missing_values(ctx: UiContext, conv: Conversation, proposal: RunProposal) -> list[BasisValue]:
    """The basis values the chosen basis leaves empty ("asked each run"), not yet typed by the engineer."""
    args = _start_args(ctx, conv, proposal)
    if args is None:
        return []
    basis, _ = args
    sections = _safe(lambda: ctx.gateway.design_basis(proposal.workflow_id, proposal.template_id)) or ()
    return [v for sec in sections for v in sec.values if not basis.get(v.name, "").strip()]


def _setup(ctx: UiContext, conv: Conversation, refresh: Callable[[], object]) -> None:
    """The app's turn before a run: what was understood, the open questions with suggestions, or the summary."""
    proposal = _proposal(ctx, conv)
    if proposal is None:
        return
    conv = ctx.conversations.get(conv.conversation_id) or conv  # settled answers were just recorded on it
    agent_spoke = any(m.role == "app" for m in conv.messages)  # its reply already says why no model read it
    if proposal.understood:
        ui.label(proposal.understood).classes("eng-body").props('dir="auto"').mark("conv-understood")
    elif not proposal.by_model and not agent_spoke:
        _model_key_line(ctx)
    open_questions = [q for q in proposal.questions if not q.answer]
    if open_questions:
        ui.label(ctx.tr("conv.fixed_intro")).classes("eng-body")
        with ui.column().classes("eng-questions w-full gap-0").mark("conv-questions"):
            for q in open_questions:
                _question(ctx, conv, q, refresh)
        return
    _summary(ctx, conv, proposal, refresh)


def _question(ctx: UiContext, conv: Conversation, q: SetupQuestion, refresh: Callable[[], object]) -> None:
    with ui.column().classes("eng-question w-full gap-2").mark(f"conv-q-{q.key}"):
        ui.label(q.prompt or ctx.tr(f"conv.q.{q.key}")).classes("eng-body text-weight-bold").props('dir="auto"')
        with ui.row().classes("gap-2 wrap"):
            for n, s in enumerate(q.suggestions):

                def pick(value: str = s.value) -> None:
                    ctx.conversations.answer(conv.conversation_id, q.key, value)
                    settle(ctx, conv.conversation_id, refresh)

                chip = ui.button(on_click=pick, color=None).props("unelevated no-caps").classes("eng-suggestion")
                chip.mark(f"conv-s-{q.key}-{n}")
                with chip, ui.column().classes("gap-0 items-start"):
                    ui.label(_suggestion_label(ctx, q.key, s.value, s.label)).classes("eng-body").props('dir="auto"')
                    ui.label(ctx.tr(f"conv.src.{s.source}")).classes("eng-small eng-muted")
        if q.key == "from_run" and not q.suggestions:  # nothing to update from yet: say what comes first
            ui.label(ctx.tr("conv.no_designs")).classes("eng-small eng-muted").mark("conv-no-designs")
        if q.key in ("model_file", "second_model_file"):
            if not q.suggestions:
                ui.label(ctx.tr("conv.no_files")).classes("eng-small eng-muted")
            tail = "" if q.key == "model_file" else f"-{q.key}"
            with ui.row().classes("w-full items-center no-wrap gap-2"):
                path = (
                    ui.input(ctx.tr("conv.file_path")).props("outlined dense").classes("col").mark(f"conv-path{tail}")
                )

                def use(key: str = q.key) -> None:
                    typed = str(path.value or "").strip()
                    if typed:
                        ctx.conversations.answer(conv.conversation_id, key, typed)
                        settle(ctx, conv.conversation_id, refresh)

                button(ctx.tr("conv.use"), kind="secondary", small=True, on_click=use).mark(f"conv-path-use{tail}")


def _suggestion_label(ctx: UiContext, key: str, value: str, label: str) -> str:
    if key == "basis" and value in ("last", "template"):
        return ctx.tr(f"conv.basis.{value}")
    if key == "mode" and f"conv.mode.{value}" in _known_mode_keys():
        return ctx.tr(f"conv.mode.{value}")
    if key == "workflow":
        wf = _workflow(ctx, value)
        if wf is not None:
            return _workflow_title(ctx, wf)
    return label


def _known_mode_keys() -> frozenset[str]:
    return frozenset({"conv.mode.trial", "conv.mode.production"})


def _workflow(ctx: UiContext, workflow_id: str) -> WorkflowOption | None:
    workflows = _safe(ctx.gateway.workflows) or ()
    return next((w for w in workflows if w.workflow_id == workflow_id), None)


def _workflow_title(ctx: UiContext, wf: WorkflowOption) -> str:
    return wf.title_ar if ctx.lang == "ar" and wf.title_ar else wf.title


def _summary(ctx: UiContext, conv: Conversation, proposal: RunProposal, refresh: Callable[[], object]) -> None:
    a = conv.answers
    wf = _workflow(ctx, proposal.workflow_id)
    extra = WORKFLOW_SETUP_KEYS.get(proposal.workflow_id, ())
    lines = (
        ("workflow", _workflow_title(ctx, wf) if wf is not None else proposal.workflow_id),
        ("model_file", Path(a.get("model_file", "")).name or a.get("model_file", "")),
        *(
            (key, Path(a.get(key, "")).name if key == "second_model_file" else _run_label(ctx, a.get(key, "")))
            for key in extra
        ),
        ("basis", _basis_label(ctx, proposal, a.get("basis", ""))),
        ("mode", _suggestion_label(ctx, "mode", a.get("mode", ""), a.get("mode", ""))),
    )
    with ui.column().classes("eng-question w-full gap-1").mark("conv-summary"):
        ui.label(ctx.tr("conv.summary")).classes("eng-body text-weight-bold")
        for key, value in lines:
            with ui.row().classes("items-center gap-2"):
                ui.label(ctx.tr(f"conv.sum.{key}", v=value)).classes("eng-body").mark(f"conv-sum-{key}")

                def change(k: str = key) -> None:
                    ctx.conversations.answer(conv.conversation_id, k, "")
                    settle(ctx, conv.conversation_id, refresh)

                ui.link(ctx.tr("conv.change")).classes("eng-small").on("click", change).mark(f"conv-change-{key}")
        missing_values = _missing_values(ctx, conv, proposal)
        suggested = _suggested_values(ctx, proposal.workflow_id, missing_values)
        if suggested:  # one click for every value the last run of this workflow used; the rest stay questions

            def use_all(values: dict[str, str] = suggested) -> None:
                for name, value in values.items():
                    ctx.conversations.answer(conv.conversation_id, f"basis.{name}", value)
                settle(ctx, conv.conversation_id, refresh)

            button(
                ctx.tr("conv.use_all", n=len(suggested)),
                kind="secondary",
                small=True,
                icon="done_all",
                on_click=use_all,
            ).classes("self-start").mark("conv-use-all")
        for missing in missing_values:  # asked each run: typed by the engineer, or the last run's value on a click
            with ui.row().classes("w-full items-center no-wrap gap-2"):
                box = (
                    ui.input(
                        basis_label(ctx, missing.name, shown(missing.label, ctx.lang))
                        + (f" ({missing.unit})" if missing.unit else "")
                    )
                    .props("outlined dense")
                    .classes("col")
                    .mark(f"conv-value-{missing.name}")
                )

                def keep(name: str = missing.name, field: ui.input = box) -> None:
                    typed = str(field.value or "").strip()
                    if typed:
                        ctx.conversations.answer(conv.conversation_id, f"basis.{name}", typed)
                        settle(ctx, conv.conversation_id, refresh)

                button(ctx.tr("conv.use"), kind="secondary", small=True, on_click=keep).mark(
                    f"conv-value-use-{missing.name}"
                )
                if missing.name in suggested:  # the last run's value, with where it came from, taken on a click

                    def take(name: str = missing.name, value: str = suggested[missing.name]) -> None:
                        ctx.conversations.answer(conv.conversation_id, f"basis.{name}", value)
                        settle(ctx, conv.conversation_id, refresh)

                    chip = ui.button(on_click=take, color=None).props("unelevated no-caps").classes("eng-suggestion")
                    chip.mark(f"conv-value-suggested-{missing.name}")
                    with chip:
                        ui.label(ctx.tr("conv.suggested_last", v=suggested[missing.name])).classes("eng-small")
        refusal = _refusal(ctx, conv, proposal)
        if refusal:  # values still asked above: say so plainly, with the missing fields in the interface's words
            words = f"{ctx.tr('conv.fill_values')} {refusal}" if missing_values else shown(refusal, ctx.lang)
            note(words, kind="warn").mark("conv-refusal")
        with ui.row().classes("items-center gap-3 q-mt-sm"):
            start = button(ctx.tr("conv.start"), kind="primary", icon="play_arrow").mark("conv-start")
            start.on_click(functools.partial(_start, ctx, conv, proposal, refresh, start))
            if refusal:
                start.disable()
            ui.link(ctx.tr("conv.advanced"), "/runs/new").classes("eng-small").mark("conv-advanced")


def _suggested_values(ctx: UiContext, workflow_id: str, missing: Sequence[BasisValue]) -> dict[str, str]:
    """For each value asked each run, the value the last run of this workflow used, when it used one: a suggestion
    with its source, never a value made up; a value no run gave stays a question."""
    if not missing:
        return {}
    last = _safe(lambda: ctx.gateway.last_run(workflow_id))
    if last is None or last.workflow_id != workflow_id:
        return {}
    return {v.name: last.basis[v.name] for v in missing if str(last.basis.get(v.name, "")).strip()}


def _start_args(ctx: UiContext, conv: Conversation, proposal: RunProposal) -> tuple[dict[str, str], list[str]] | None:
    """The basis values and the confirmed sections the run starts with: the last run's, or the template's."""
    gw = ctx.gateway
    sections = _safe(lambda: gw.design_basis(proposal.workflow_id, proposal.template_id))
    if sections is None:
        return None
    basis = {v.name: v.value for s in sections for v in s.values}
    if conv.answers.get("basis") == "last":
        last = _safe(lambda: gw.last_run(proposal.workflow_id))
        if last is not None:
            basis.update(last.basis)
    basis.update({k.removeprefix("basis."): v for k, v in conv.answers.items() if k.startswith("basis.") and v})
    return basis, [s.section_id for s in sections]


def _mode(conv: Conversation) -> PermissionMode | None:
    try:
        return PermissionMode(conv.answers.get("mode", ""))
    except ValueError:
        return None


def _refusal(ctx: UiContext, conv: Conversation, proposal: RunProposal) -> str:
    args = _start_args(ctx, conv, proposal)
    mode = _mode(conv)
    if args is None or mode is None:
        return ""
    basis, confirmed = args
    try:
        message = ctx.gateway.start_refusal(
            proposal.workflow_id,
            proposal.template_id,
            conv.answers.get("model_file", ""),
            mode,
            basis,
            confirmed,
            inputs=_inputs(conv, proposal),
        )
    except GatewayError as exc:
        message = str(exc)
    return _refusal_words(ctx, message)


_MISSING_BASIS_PREFIX = "missing required basis fields:"


def _refusal_words(ctx: UiContext, message: str) -> str:
    """The harness refusal in the interface's words: its missing-basis list names fields by path, which the
    summary already shows labelled above, so say it in those labels instead of the raw sentence."""
    if not message.startswith(_MISSING_BASIS_PREFIX):
        return message
    names = [p.strip() for p in message.removeprefix(_MISSING_BASIS_PREFIX).split(",") if p.strip()]
    if not names:
        return message
    return ctx.tr("conv.refusal_missing_basis", v=", ".join(basis_label(ctx, name, name) for name in names))


def _basis_label(ctx: UiContext, proposal: RunProposal, basis: str) -> str:
    """The basis line: a workflow with no template takes only the values the engineer enters, not template defaults."""
    if basis == "template" and not proposal.template_id:
        return ctx.tr("conv.basis.entered")
    return _suggestion_label(ctx, "basis", basis, basis)


def _run_label(ctx: UiContext, run_id: str) -> str:
    """An earlier run as the engineer knows it: its workflow title and start date; the id when it cannot be read."""
    detail = _safe(lambda: ctx.gateway.run(run_id)) if run_id else None
    if detail is None:
        return run_id
    summary = detail.summary
    title = (summary.title_ar if ctx.lang == "ar" and summary.title_ar else summary.title_en) or summary.title
    return f"{title} · {summary.started_at:%Y-%m-%d}"


def _inputs(conv: Conversation, proposal: RunProposal) -> dict[str, str]:
    """The answers a workflow takes beyond workflow, model file, basis and mode (`WORKFLOW_SETUP_KEYS`)."""
    return {k: conv.answers[k] for k in WORKFLOW_SETUP_KEYS.get(proposal.workflow_id, ()) if conv.answers.get(k)}


async def _start(
    ctx: UiContext, conv: Conversation, proposal: RunProposal, refresh: Callable[[], object], start: ui.button
) -> None:
    """Start the run off the event loop: the harness waits until the run's journal can be read (seconds on a busy
    machine), and a loop held that long drops the page's connection, which then loses the reply drawn meanwhile."""
    args = _start_args(ctx, conv, proposal)
    mode = _mode(conv)
    if args is None or mode is None:
        return
    basis, confirmed = args
    start.disable()  # one run per click: a second click while the first starts is not a second run
    try:
        run_id = await run.io_bound(
            functools.partial(
                ctx.gateway.start_run,
                proposal.workflow_id,
                proposal.template_id,
                conv.answers.get("model_file", ""),
                mode,
                basis,
                confirmed,
                inputs=_inputs(conv, proposal),
            )
        )
    except GatewayError as exc:
        notify_error(str(exc))
        start.enable()
        return
    if run_id is None:  # the app is closing
        return
    ctx.conversations.set_run(conv.conversation_id, run_id)
    ctx.conversations.add_message(conv.conversation_id, "app", ctx.tr("conv.started"))
    refresh()


def _run(ctx: UiContext, conv: Conversation, refresh: Callable[[], object]) -> None:
    """The run as the app's reply (lane 24's run_reply): a sentence, the activity line, what waits, the results. After
    an answer the thread redraws once the run's new reply is fetched off the event loop."""
    run_reply(ctx, conv.run_id, on_done=lambda: settle(ctx, conv.conversation_id, refresh))


def _composer(ctx: UiContext, state: dict[str, str], refresh: Callable[[], object]) -> None:
    """The message box at the bottom: Enter sends, Shift+Enter starts a new line."""
    with ui.column().classes("eng-composer w-full gap-0"), ui.column().classes("eng-composer-box w-full gap-1"):
        box = (
            ui.textarea(placeholder=ctx.tr("conv.placeholder"))
            .props("borderless autogrow dense rows=1")
            .classes("w-full eng-composer-input")
            .mark("conv-input")
        )

        async def send() -> None:
            text = str(box.value or "").strip()
            if not text:
                return
            box.value = ""
            project = _safe(ctx.gateway.active_project)
            folder = project.folder if project is not None else ""
            new = not state["id"]
            if new:
                state["id"] = ctx.conversations.start(text, folder).conversation_id
            else:
                ctx.conversations.add_message(state["id"], "engineer", text)
            await run.io_bound(_agent_turn, ctx, state["id"], text)  # a model call: never on the event loop
            await run.io_bound(_prefetch, ctx, state["id"])
            if new:  # the conversation gets its own address, and the side bar lists it
                ui.navigate.to(f"/c/{state['id']}")
                return
            refresh()

        box.on("keydown.enter.exact.prevent", send)

        async def received(event: MultiUploadEventArguments) -> None:
            """Files the engineer adds from the message box or drops onto the conversation: each copied into the
            project folder (his own action, the one write there), off the event loop; a refused file is named with
            the reason in words; then one message names what was added, so the next message can refer to it."""
            project = _safe(ctx.gateway.active_project)
            if project is None:
                notify_error(ctx.tr("conv.no_project"))
                return
            added: list[str] = []
            for file in event.files:
                data = await file.read()
                try:
                    await run.io_bound(ctx.gateway.add_project_file, project.project_id, file.name, data)
                except GatewayError as exc:
                    notify_error(ctx.tr("conv.file_refused", name=file.name, reason=str(exc)))
                    continue
                added.append(file.name)
            if not added:
                return
            names = ("، " if ctx.lang == "ar" else ", ").join(added)
            said = ctx.tr("conv.attached" if len(added) == 1 else "conv.attached_many", name=names)
            if not state["id"]:
                state["id"] = ctx.conversations.start(said, project.folder).conversation_id
                ui.navigate.to(f"/c/{state['id']}")
                return
            ctx.conversations.add_message(state["id"], "engineer", said)
            refresh()

        upload = ui.upload(on_multi_upload=received, auto_upload=True, multiple=True).props("batch")
        upload.classes("hidden").mark("conv-upload")
        # Files dropped anywhere over the conversation take the paperclip's path: a quiet overlay while dragging,
        # then the same uploader, every dropped file in one batch.
        with (
            ui.element("div").classes("eng-drop-overlay").mark("conv-drop") as overlay,
            ui.column().classes("eng-drop-card items-center gap-2"),
        ):
            ui.icon("upload_file").classes("text-3xl")
            ui.label(ctx.tr("conv.drop")).classes("eng-body")
        overlay.props(f'data-upload="{upload.id}"')
        ui.run_javascript(_DROP_JS)
        with ui.row().classes("w-full items-center no-wrap"):
            attach = ui.button(icon="attach_file", on_click=lambda: upload.run_method("pickFiles"), color=None)
            attach.props("flat round dense").classes("eng-muted")
            attach.props["aria-label"] = ctx.tr("conv.attach")
            attach.tooltip(ctx.tr("conv.attach"))
            attach.mark("conv-attach")
            ui.space()
            send_button = ui.button(icon="arrow_upward", on_click=send, color=None).props("unelevated round dense")
            send_button.classes("eng-send")
            send_button.props["aria-label"] = ctx.tr("conv.send")
            send_button.mark("conv-send")


# Registered once per window: while files are dragged over a page that has the drop overlay (the conversation), show it;
# a drop hands the files to that page's uploader. Other pages have no overlay, so nothing happens there.
_DROP_JS = """
if (!window.engDropReady) {
  window.engDropReady = true;
  let depth = 0;
  const overlay = () => document.querySelector('.eng-drop-overlay');
  const hasFiles = e => [...((e.dataTransfer && e.dataTransfer.types) || [])].includes('Files');
  document.addEventListener('dragenter', e => {
    const o = overlay(); if (!o || !hasFiles(e)) return;
    depth += 1; o.classList.add('is-on'); e.preventDefault();
  });
  document.addEventListener('dragover', e => { if (overlay() && hasFiles(e)) e.preventDefault(); });
  document.addEventListener('dragleave', () => {
    const o = overlay(); if (!o) return;
    depth = Math.max(0, depth - 1); if (!depth) o.classList.remove('is-on');
  });
  document.addEventListener('drop', e => {
    const o = overlay(); if (!o || !hasFiles(e)) return;
    e.preventDefault(); depth = 0; o.classList.remove('is-on');
    runMethod(Number(o.dataset.upload), 'addFiles', [e.dataTransfer.files]);
  });
}
"""

_log = applog.logger("conversation")

ProposalKey = tuple[str, str, tuple[tuple[str, str], ...]]
_RUN_READ: dict[str, RunDetail] = {}  # a run as the last prefetch read it, taken by the draw that follows
_PROPOSALS: dict[ProposalKey, RunProposal] = {}  # what a message and its answers still need, kept per answer set


def _proposal_key(conv: Conversation) -> ProposalKey:
    return (conv.conversation_id, conv.request, tuple(sorted(_setup_answers(conv).items())))


def _proposal(ctx: UiContext, conv: Conversation) -> RunProposal | None:
    """The run setup proposal for this message and these answers: read once (it may call the language model), then
    kept, so a redraw never asks the model again. Answers the proposal itself settled (the model read the
    message, or a default) are recorded on the conversation, so the summary and Start read the same answers
    the questions were settled from; an answer the engineer already gave (or cleared) is kept as it is."""
    key = _proposal_key(conv)
    if key not in _PROPOSALS:
        found = _safe(lambda: ctx.gateway.propose_run(conv.request, _setup_answers(conv)))
        if found is None:
            return None
        _PROPOSALS[key] = found
    proposal = _PROPOSALS[key]
    for setup_key, value in proposal.settled.items():
        if setup_key not in conv.answers and value:
            ctx.conversations.answer(conv.conversation_id, setup_key, value)
    return proposal


def _prefetch(ctx: UiContext, conversation_id: str) -> None:
    """In a worker thread: the slow reads the next draw needs (the run's reply, or the setup proposal), so the draw
    on the event loop finds them ready (the harness keeps a run's reply per run state)."""
    conv = ctx.conversations.get(conversation_id)
    if conv is None:
        return
    try:
        if conv.run_id:
            detail = ctx.gateway.run(conv.run_id)
            if detail is not None:
                _RUN_READ[conv.run_id] = detail
            ctx.gateway.run_summary(conv.run_id, ctx.lang)
        elif conv.setup and _proposal_key(conv) not in _PROPOSALS:
            _PROPOSALS[_proposal_key(conv)] = ctx.gateway.propose_run(conv.request, _setup_answers(conv))
    except Exception as exc:  # never in the way of the redraw it prepares: the draw reads again or says why
        if not isinstance(exc, GatewayError):
            _log.warning("prefetch for conversation %s failed: %r", conversation_id, exc)


def settle(
    ctx: UiContext, conversation_id: str, redraw: Callable[[], object], work: Callable[[], object] | None = None
) -> None:
    """Redraw after the slow part (an agent turn, a model-worded reply, a proposal) ran off the event loop: a long
    model call never stalls the window's connection."""

    async def later() -> None:
        try:
            if work is not None:
                try:
                    await run.io_bound(work)
                except Exception as exc:  # said in the thread: a sentence must never vanish without a reply
                    _log.exception("the work before a redraw of conversation %s failed", conversation_id)
                    detail = f" ({exc})" if isinstance(exc, GatewayError) and str(exc) else ""
                    ctx.conversations.add_message(conversation_id, "app", ctx.tr("conv.turn_failed") + detail)
            await run.io_bound(_prefetch, ctx, conversation_id)
        except Exception:  # the slow part failed: the thread still redraws (after Start, the run's reply appears)
            _log.exception("the work before a redraw of conversation %s failed", conversation_id)
        finally:
            redraw()

    ui.timer(0.05, later, once=True)


def _agent_turn(ctx: UiContext, conversation_id: str, text: str, open_models: Sequence[str] = ()) -> None:
    """The agent's reply to this message, kept in the thread in its fixed order; without an agent (not linked, or no
    language model), the conversation asks the fixed setup questions instead."""
    try:
        if open_models:  # only a turn the engineer opened a model file for names it
            reply = ctx.gateway.converse(conversation_id, text, open_models=tuple(open_models))
        else:
            reply = ctx.gateway.converse(conversation_id, text)
    except GatewayError as exc:
        if not is_not_linked(exc):
            ctx.conversations.add_message(conversation_id, "app", str(exc))
        ctx.conversations.set_setup(conversation_id)
        return
    except Exception as exc:  # a fault behind the gateway: said in the thread and logged, never a silent stop
        _log.exception("the agent turn of conversation %s failed: %r", conversation_id, exc)
        ctx.conversations.add_message(conversation_id, "app", ctx.tr("conv.turn_failed"))
        ctx.conversations.set_setup(conversation_id)
        return
    ctx.conversations.add_message(conversation_id, "app", reply_text(ctx, reply), reply_parts(reply))
    if reply.proposal is not None:
        ctx.conversations.set_setup(conversation_id)


def reply_text(ctx: UiContext, reply: AgentReply) -> str:
    """The reply as the thread shows it, in its fixed order; empty parts are left out."""
    nl = chr(10)
    parts = [reply.understood, reply.result]
    for key, items in (
        ("conv.r.sources", reply.sources),
        ("conv.r.read", reply.read),
        ("conv.r.unread", reply.unread),
        ("conv.r.needs", reply.needs),
        ("conv.r.wrote", reply.wrote),
    ):
        if items:
            parts.append(ctx.tr(key) + nl + nl.join(f"- {item}" for item in items))
    if reply.next_step:
        parts.append(ctx.tr("conv.r.next") + " " + reply.next_step)
    return (nl + nl).join(p for p in parts if p)


def _safe[T](call: Callable[[], T]) -> T | None:
    """A gateway read the conversation can go without: a part not linked yet, or a refusal, gives None."""
    try:
        return call()
    except GatewayError as exc:
        if not is_not_linked(exc):
            note(str(exc), kind="error")
        return None
    except Exception as exc:  # any other failure of a read (a busy journal under load) is logged and said, not raised
        _log.warning("a conversation read failed: %r", exc)
        note(str(exc) or type(exc).__name__, kind="error")
        return None
