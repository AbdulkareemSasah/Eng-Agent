"""The conversation: the app's main surface (owner's order of 2026-12-17), like the desktop agent apps.

The engineer writes what he wants in his own words. The gateway's `propose_run` says what the run still needs
(workflow, model file, design basis, write mode); each question shows its suggested answers, each labelled with where
it comes from, answered with one click or by typing. When nothing is missing, three lines say what will run and one
Start starts it. The run then lives in the same thread (the thread cards: progress, what waits, the results).

Nothing here decides an engineering value: a suggestion is the last run's, the template's, a file found in the
project folder, or the model's pick among those; the engineer confirms by clicking.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from functools import partial
from pathlib import Path

from nicegui import run, ui
from nicegui.events import UploadEventArguments

from eng_ui.context import UiContext
from eng_ui.conversations import Conversation
from eng_ui.display import run_title
from eng_ui.gateway import (
    SETUP_KEYS,
    AgentReply,
    BasisValue,
    GatewayError,
    PermissionMode,
    RunProposal,
    RunState,
    SetupQuestion,
    WorkflowOption,
)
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
        except GatewayError:
            return
        if detail is None:
            return
        seen = run_key(detail)  # redraw only when the run moved: a tick must not wipe a half-typed answer (walk3)
        if "run" not in last_seen:  # the first tick only learns what the page already drew
            last_seen["run"] = seen
            return
        if seen != last_seen["run"]:
            last_seen["run"] = seen
            await run.io_bound(_prefetch, ctx, current.conversation_id)  # the run's new reply, off the event loop
            changed()

    last_seen: dict[str, object] = {}
    ui.timer(POLL_S, poll)


# ---- pieces --------------------------------------------------------------------------------------------------------
def _greeting(ctx: UiContext) -> None:
    ui.label(ctx.tr("conv.hello")).classes("eng-greeting").mark("conv-hello")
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


def _messages(ctx: UiContext, conv: Conversation, changed: Callable[[], object]) -> None:
    def open_to_read(path: str) -> None:  # the engineer's own action: the next turn reads that model file
        name = path.replace(chr(92), "/").rsplit("/", 1)[-1]
        said = ctx.tr("agent.open_to_read_said", name=name)
        ctx.conversations.add_message(conv.conversation_id, "engineer", said)
        settle(ctx, conv.conversation_id, changed, lambda: _agent_turn(ctx, conv.conversation_id, said, (path,)))

    for n, m in enumerate(conv.messages):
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
        if q.key == "model_file":
            if not q.suggestions:
                ui.label(ctx.tr("conv.no_files")).classes("eng-small eng-muted")
            with ui.row().classes("w-full items-center no-wrap gap-2"):
                path = ui.input(ctx.tr("conv.file_path")).props("outlined dense").classes("col").mark("conv-path")

                def use() -> None:
                    typed = str(path.value or "").strip()
                    if typed:
                        ctx.conversations.answer(conv.conversation_id, "model_file", typed)
                        settle(ctx, conv.conversation_id, refresh)

                button(ctx.tr("conv.use"), kind="secondary", small=True, on_click=use).mark("conv-path-use")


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
    lines = (
        ("workflow", _workflow_title(ctx, wf) if wf is not None else proposal.workflow_id),
        ("model_file", Path(a.get("model_file", "")).name or a.get("model_file", "")),
        ("basis", _suggestion_label(ctx, "basis", a.get("basis", ""), a.get("basis", ""))),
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
        for missing in _missing_values(ctx, conv, proposal):  # asked each run: typed by the engineer, never filled in
            with ui.row().classes("w-full items-center no-wrap gap-2"):
                box = (
                    ui.input(
                        basis_label(ctx, missing.name, missing.label) + (f" ({missing.unit})" if missing.unit else "")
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
        refusal = _refusal(ctx, conv, proposal)
        if refusal:
            note(refusal, kind="warn").mark("conv-refusal")
        with ui.row().classes("items-center gap-3 q-mt-sm"):
            start = button(ctx.tr("conv.start"), kind="primary", icon="play_arrow").mark("conv-start")
            start.on_click(lambda: _start(ctx, conv, proposal, refresh))
            if refusal:
                start.disable()
            ui.link(ctx.tr("conv.advanced"), "/runs/new").classes("eng-small").mark("conv-advanced")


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
            proposal.workflow_id, proposal.template_id, conv.answers.get("model_file", ""), mode, basis, confirmed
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


def _start(ctx: UiContext, conv: Conversation, proposal: RunProposal, refresh: Callable[[], object]) -> None:
    args = _start_args(ctx, conv, proposal)
    mode = _mode(conv)
    if args is None or mode is None:
        return
    basis, confirmed = args
    try:
        run_id = ctx.gateway.start_run(
            proposal.workflow_id, proposal.template_id, conv.answers.get("model_file", ""), mode, basis, confirmed
        )
    except GatewayError as exc:
        notify_error(str(exc))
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

        async def received(event: UploadEventArguments) -> None:
            """A file the engineer adds from the message box: copied into the project folder (his own action, the
            one write there), then named in the thread so the next message can refer to it."""
            project = _safe(ctx.gateway.active_project)
            if project is None:
                notify_error(ctx.tr("conv.no_project"))
                return
            name = event.file.name
            try:
                ctx.gateway.add_project_file(project.project_id, name, await event.file.read())
            except GatewayError as exc:
                notify_error(str(exc))
                return
            if not state["id"]:
                state["id"] = ctx.conversations.start(
                    ctx.tr("conv.attached", name=name), project.folder
                ).conversation_id
                ui.navigate.to(f"/c/{state['id']}")
                return
            ctx.conversations.add_message(state["id"], "engineer", ctx.tr("conv.attached", name=name))
            refresh()

        upload = ui.upload(on_upload=received, auto_upload=True, multiple=True).classes("hidden").mark("conv-upload")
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


ProposalKey = tuple[str, str, tuple[tuple[str, str], ...]]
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
            ctx.gateway.run_summary(conv.run_id, ctx.lang)
        elif conv.setup and _proposal_key(conv) not in _PROPOSALS:
            _PROPOSALS[_proposal_key(conv)] = ctx.gateway.propose_run(conv.request, _setup_answers(conv))
    except GatewayError:
        return


def settle(
    ctx: UiContext, conversation_id: str, redraw: Callable[[], object], work: Callable[[], object] | None = None
) -> None:
    """Redraw after the slow part (an agent turn, a model-worded reply, a proposal) ran off the event loop: a long
    model call never stalls the window's connection."""

    async def later() -> None:
        if work is not None:
            await run.io_bound(work)
        await run.io_bound(_prefetch, ctx, conversation_id)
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
