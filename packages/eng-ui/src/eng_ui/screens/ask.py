"""The ask card: when the agent needs a decision or a value from the engineer, it asks with this card, inside the run
and on its own page. Choices show what each one does and which one the agent would take, numbers carry their unit and
limits, a long answer gets a text box, and a file goes to the run folder through the gateway.

Nothing is preselected: the agent's suggestion is marked, and the engineer picks.
"""

from __future__ import annotations

from collections.abc import Callable

from nicegui import events, ui

from eng_ui.context import UiContext
from eng_ui.gateway import FieldKind, GatewayError, InputField, InputRequestView
from eng_ui.i18n_requests import shown
from eng_ui.screens._common import (
    badge,
    button,
    card,
    clickable,
    engineer_field,
    notify_error,
    notify_ok,
    number,
    remember_name,
)

ValueReader = Callable[[], str]


def _limits(ctx: UiContext, f: InputField) -> str:
    parts = []
    if f.minimum is not None:
        parts.append(ctx.tr("input.min", v=number(f.minimum)))
    if f.maximum is not None:
        parts.append(ctx.tr("input.max", v=number(f.maximum)))
    return " · ".join(parts)


def _known(ctx: UiContext, key: str, fallback: str) -> str:
    """The interface's words for a harness string it knows by key, else the string as given."""
    text = ctx.tr(key)
    return fallback if text == key else text


_TITLE_KEYS = {
    "Footing cases and early dimensions": "ask.title.footing_cases",
    "Review of the footing schedule": "ask.title.review_schedule",
}


def _ask_title(ctx: UiContext, title: str) -> str:
    """A card title the interface knows, in its language; any other title stands as the harness gave it."""
    key = _TITLE_KEYS.get(title)
    return _known(ctx, key, title) if key else title


def _label(ctx: UiContext, f: InputField, said: frozenset[str] = frozenset()) -> None:
    """The field's label, its optional mark and its help; a label that repeats what the card already said is left
    out (the harness may give one string as the title, the reason and the field's label)."""
    with ui.row().classes("items-center gap-2"):
        if f.label.strip() not in said:
            ui.label(_known(ctx, f"ask.field.{f.name}", shown(f.label, ctx.lang))).classes("eng-body text-weight-bold")
        if not f.required:
            ui.label(ctx.tr("ask.optional")).classes("eng-small eng-subtle")
    if f.help:
        ui.label(shown(f.help, ctx.lang)).classes("eng-small eng-muted")


def _choice(ctx: UiContext, f: InputField, marker: str) -> ValueReader:
    picked = {"value": ""}
    rows: dict[str, ui.element] = {}

    def pick(choice: str) -> Callable[[], None]:
        def select() -> None:
            picked["value"] = choice
            for name, row in rows.items():
                if name == choice:
                    row.classes(add="is-active")
                    row.props["aria-checked"] = "true"
                else:
                    row.classes(remove="is-active")
                    row.props["aria-checked"] = "false"
                row.update()

        return select

    with ui.column().classes("w-full gap-2"):
        for i, choice in enumerate(f.choices):
            with clickable(
                ui.row()
                .classes("eng-option w-full items-center no-wrap gap-3 cursor-pointer")
                .mark(f"{marker}-{f.name}-{choice}"),
                pick(choice),
                role="radio",
            ) as row:
                row.props["aria-checked"] = "false"
                ui.icon("radio_button_unchecked").classes("eng-option-mark eng-muted")
                with ui.column().classes("gap-0 col"):
                    ui.label(_known(ctx, f"ask.choice.{choice}", shown(choice, ctx.lang))).classes("eng-body")
                    if i < len(f.choice_notes) and f.choice_notes[i]:
                        ui.label(f.choice_notes[i]).classes("eng-small eng-muted")
                if choice == f.suggested:
                    badge(ctx.tr("ask.suggested"), "info")
            rows[choice] = row
    return lambda: picked["value"]


def _number(ctx: UiContext, f: InputField, marker: str) -> ValueReader:
    widget = (
        ui.input(placeholder=ctx.tr("ask.number")).props("outlined dense").classes("w-full max-w-sm eng-mono-input")
    )
    widget.mark(f"{marker}-{f.name}")
    if f.unit:
        widget.props(f'suffix="{f.unit}"')
    limits = _limits(ctx, f)
    if limits:
        widget.props(f'hint="{limits}"')
    return lambda: str(widget.value or "")


def _text(ctx: UiContext, f: InputField, marker: str) -> ValueReader:
    widget = ui.textarea(placeholder=ctx.tr("ask.text")).props("outlined autogrow").classes("w-full")
    widget.mark(f"{marker}-{f.name}")
    return lambda: str(widget.value or "")


def _file(ctx: UiContext, view: InputRequestView, f: InputField, marker: str) -> ValueReader:
    chosen = {"name": ""}
    shown = ui.label(ctx.tr("ask.no_file")).classes("eng-small eng-muted eng-mono").mark(f"{marker}-{f.name}-chosen")

    async def received(event: events.UploadEventArguments) -> None:
        name = event.file.name
        try:
            ctx.gateway.attach_file(view.request_id, f.name, name, await event.file.read())
        except GatewayError as exc:
            notify_error(str(exc))
            return
        chosen["name"] = name
        shown.text = ctx.tr("ask.file_attached", name=name)

    upload = (
        ui.upload(on_upload=received, auto_upload=True, max_files=1)
        .props("flat bordered" + (f' accept="{",".join(f.accept)}"' if f.accept else ""))
        .classes("w-full max-w-md")
        .mark(f"{marker}-{f.name}")
    )
    upload.props(f'label="{ctx.tr("ask.pick_file")}"')
    if f.accept:
        ui.label(ctx.tr("ask.accepts", types=", ".join(f.accept))).classes("eng-small eng-subtle")
    return lambda: chosen["name"]


def ask_card(ctx: UiContext, view: InputRequestView, on_done: Callable[[], object], *, compact: bool = False) -> None:
    """The card itself. ``on_done`` runs after the gateway accepts the answer."""
    gw = ctx.gateway
    marker = f"ask-{view.request_id}"
    readers: dict[str, ValueReader] = {}
    with card(raised=True).classes("gap-4 eng-ask" + (" max-w-3xl" if not compact else "")).mark(marker):
        with ui.row().classes("w-full items-start no-wrap gap-3"):
            ui.icon("help").classes("eng-accent text-2xl")
            with ui.column().classes("gap-1 col"):
                ui.label(shown(_ask_title(ctx, view.title), ctx.lang)).classes("eng-h2")
                ui.label(shown(view.reason, ctx.lang)).classes("eng-body eng-muted")
            if view.asked_by:
                badge(shown(view.asked_by, ctx.lang), "idle")
        if view.suggestions:  # read-only: a shadow suggestion never fills the engineer's answer
            with ui.column().classes("w-full gap-1 eng-muted").mark(f"{marker}-shadow"):
                ui.label(ctx.tr("ask.shadow_suggestion")).classes("eng-label")
                for text in view.suggestions:
                    ui.label(text).classes("eng-small")
        for f in view.fields:
            with ui.column().classes("w-full gap-2"):
                _label(ctx, f)
                kind = f.field_kind
                if kind is FieldKind.CHOICE:
                    readers[f.name] = _choice(ctx, f, marker)
                elif kind is FieldKind.NUMBER:
                    readers[f.name] = _number(ctx, f, marker)
                elif kind is FieldKind.FILE:
                    readers[f.name] = _file(ctx, view, f, marker)
                else:
                    readers[f.name] = _text(ctx, f, marker)
        engineer = (
            ui.input(ctx.tr("engineer"), value=ctx.engineer_name)
            .props("outlined dense")
            .classes("w-full max-w-sm")
            .mark(f"{marker}-engineer")
        )

        def submit() -> None:
            values = {name: read() for name, read in readers.items()}
            try:
                gw.answer_input(view.request_id, values, str(engineer.value or ""), shown_sha256=view.shown_sha256)
            except GatewayError as exc:
                notify_error(str(exc))
                return
            remember_name(ctx, str(engineer.value or ""))
            notify_ok(ctx)
            on_done()

        with ui.row().classes("items-center gap-3"):
            button(
                ctx.tr("input.submit"),
                kind="secondary" if compact else "primary",
                icon="send",
                on_click=submit,
            ).classes("eng-flip").mark(f"{marker}-submit")
            ui.label(ctx.tr("ask.signed")).classes("eng-small eng-subtle")


def _line(ctx: UiContext, f: InputField, marker: str) -> ValueReader:
    """A text answer as one line at body size (the reply's form; the input page keeps the text box)."""
    widget = ui.input(placeholder=ctx.tr("ask.text")).props("outlined dense").classes("w-full")
    widget.mark(f"{marker}-{f.name}")
    return lambda: str(widget.value or "")


def _attach(ctx: UiContext, view: InputRequestView, f: InputField, marker: str) -> ValueReader:
    """A file field as a small attach chip (a paperclip and 'Attach a file', then the file's name); the picker is the
    window's own, and the file goes to the run folder through the gateway, as on the input page."""
    chosen = {"name": ""}

    async def received(event: events.UploadEventArguments) -> None:
        name = event.file.name
        try:
            ctx.gateway.attach_file(view.request_id, f.name, name, await event.file.read())
        except GatewayError as exc:
            notify_error(str(exc))
            return
        chosen["name"] = name
        label.text = name
        upload.reset()

    upload = ui.upload(on_upload=received, auto_upload=True, max_files=1).classes("hidden").mark(f"{marker}-{f.name}")
    if f.accept:
        upload.props(f'accept="{",".join(f.accept)}"')
    with clickable(
        ui.row().classes("eng-file-chip items-center no-wrap gap-2 cursor-pointer"),
        lambda: upload.run_method("pickFiles"),
        role="button",
    ).mark(f"{marker}-{f.name}-attach"):
        ui.icon("attach_file").classes("eng-reply-icon")
        label = ui.label(ctx.tr("ask.attach")).classes("eng-file-name").mark(f"{marker}-{f.name}-chosen")
    if f.accept:
        ui.label(ctx.tr("ask.accepts", types=", ".join(f.accept))).classes("eng-small eng-subtle")
    return lambda: chosen["name"]


def ask_inline(ctx: UiContext, view: InputRequestView, on_done: Callable[[], object]) -> None:
    """The data request inside a conversation reply: one quiet card, the fields at body size in one column, a file as
    a small attach chip, the engineer's name as 'answering as … · change', and one Send. The full ``ask_card`` stays
    on the input page. The answer is bound to the request as shown (``view.shown_sha256``)."""
    gw = ctx.gateway
    marker = f"ask-{view.request_id}"
    readers: dict[str, ValueReader] = {}
    with ui.column().classes("w-full gap-3 eng-reply-prompt").mark(marker):
        with ui.column().classes("gap-0"):
            ui.label(shown(_ask_title(ctx, view.title), ctx.lang)).classes("eng-reply-title")
            if view.reason and view.reason.strip() != view.title.strip():  # one string given twice is said once
                ui.label(shown(view.reason, ctx.lang)).classes("eng-muted")
        if view.suggestions:  # read-only: a shadow suggestion never fills the engineer's answer
            ui.label(f"{ctx.tr('ask.shadow_suggestion')} {' · '.join(view.suggestions)}").classes("eng-small eng-muted")
        said = frozenset(text.strip() for text in (view.title, view.reason) if text)
        for f in view.fields:
            with ui.column().classes("w-full gap-1"):
                _label(ctx, f, said)
                kind = f.field_kind
                if kind is FieldKind.CHOICE:
                    readers[f.name] = _choice(ctx, f, marker)
                elif kind is FieldKind.NUMBER:
                    readers[f.name] = _number(ctx, f, marker)
                elif kind is FieldKind.FILE:
                    readers[f.name] = _attach(ctx, view, f, marker)
                else:
                    readers[f.name] = _line(ctx, f, marker)
        engineer = engineer_field(ctx)

        def submit() -> None:
            values = {name: read() for name, read in readers.items()}
            try:
                gw.answer_input(view.request_id, values, str(engineer.value or ""), shown_sha256=view.shown_sha256)
            except GatewayError as exc:
                notify_error(str(exc))
                return
            remember_name(ctx, str(engineer.value or ""))
            notify_ok(ctx)
            on_done()

        button(ctx.tr("input.submit"), kind="primary", icon="send", small=True, on_click=submit).classes(
            "eng-flip self-start"
        ).mark(f"{marker}-submit")
