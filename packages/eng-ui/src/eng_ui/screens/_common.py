"""Building blocks shared by the screens, each one styled by the identity rules in ``eng_ui.theme``.

Buttons come in five kinds: ``primary`` (coral, the one action that moves the work on), ``secondary`` (neutral),
``ghost`` (blue text, a link-like action), ``danger`` (outlined, the action that rejects or stops) and
``danger-outline`` (the same danger outline, for a rejection beside a primary action). A state is always a dot or
an icon plus its word, never color alone.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from typing import Literal

from nicegui import events, run, ui

from eng_ui import applog
from eng_ui.context import UiContext
from eng_ui.display import (
    notice_run_title,
    project_title,
    reconcile_title,
    run_title,
    step_title,
    task_title,
    workflow_purpose,
    workflow_title,
)
from eng_ui.gateway import GatewayError
from eng_ui.not_linked import NOT_LINKED

__all__ = [
    "notice_run_title",
    "project_title",
    "reconcile_title",
    "run_title",
    "step_title",
    "task_title",
    "workflow_purpose",
    "workflow_title",
]

_log = applog.logger("screens")

ButtonKind = Literal["primary", "secondary", "ghost", "danger", "danger-outline"]

STEP_ICONS = {  # step state -> (icon, state class); the step's word stays beside the icon
    "done": ("check_circle", "is-done"),
    "running": ("play_circle", "is-running"),
    "waiting": ("pause_circle", "is-waiting"),
    "pending": ("schedule", "is-pending"),
    "failed": ("cancel", "is-failed"),
    "skipped": ("remove_circle_outline", "is-skipped"),
}


def go(path: str) -> Callable[[], None]:
    """A click handler that opens ``path``."""

    def open_path() -> None:
        ui.navigate.to(path)

    return open_path


def page_header(
    title: str,
    subtitle: str = "",
    *,
    back: tuple[str, str] | None = None,
    crumb: tuple[str, str] | None = None,
) -> ui.row:
    """Title row of a screen; the returned row's end holds the screen's actions. `crumb` (a parent's title and path)
    draws a breadcrumb 'parent > title' in place of a Back button, for the pages inside one run."""
    if crumb is not None:
        parent, path = crumb
        with ui.row().classes("items-center gap-1 q-mb-sm eng-small eng-no-print").mark("breadcrumb"):
            ui.link(parent, path).classes("eng-muted")
            ui.icon("chevron_right").classes("eng-subtle eng-flip")  # points the reading way in right-to-left
            ui.label(title).classes("eng-muted")
    elif back is not None:
        label, path = back
        button(label, kind="ghost", icon="arrow_back", small=True, on_click=go(path)).classes("eng-back q-mb-sm")
    row = ui.row().classes("w-full items-start justify-between no-wrap gap-4 q-mb-lg")
    with row, ui.column().classes("gap-1"):
        ui.label(title).classes("eng-h1")
        if subtitle:
            ui.label(subtitle).classes("eng-body eng-muted")
    return row


def run_crumb(ctx: UiContext, run_id: str) -> tuple[str, str]:
    """The run's title and page, for the breadcrumb of a page inside it (the run's own words, else 'Run')."""
    try:
        detail = ctx.gateway.run(run_id)
    except GatewayError:
        detail = None
    title = run_title(ctx, detail.summary) if detail is not None else ctx.tr("run.title")
    return title, f"/runs/{run_id}"


def section(title: str, hint: str = "") -> None:
    with ui.row().classes("w-full items-baseline justify-between q-mt-lg q-mb-sm"):
        ui.label(title).classes("eng-h2")
        if hint:
            ui.label(hint).classes("eng-small eng-muted")


def heading(text: str) -> None:
    ui.label(text).classes("eng-h1")


def subheading(text: str) -> None:
    section(text)


def card(*, raised: bool = False) -> ui.column:
    return ui.column().classes(("eng-raised" if raised else "eng-card") + " w-full gap-3")


def details(ctx: UiContext) -> ui.expansion:
    """A closed 'Details' expander for ids, hashes, fingerprints, raw arguments, env names, paths and versions."""
    return ui.expansion(ctx.tr("details")).classes("w-full eng-expansion").mark("details")


def inset() -> ui.column:
    return ui.column().classes("eng-inset w-full gap-1")


def note(text: str, *, kind: Literal["info", "warn", "error"] = "info") -> ui.row:
    """A message that informs (blue), warns (amber) or reports a failure (red), with its icon."""
    icon = {"info": "info", "warn": "warning", "error": "error"}[kind]
    with ui.row().classes(f"eng-inset w-full items-start no-wrap gap-2 eng-note-{kind}") as row:
        ui.icon(icon).classes(f"is-{kind} text-lg")
        ui.label(text).classes("eng-body")
    return row


def empty(text: str, icon: str = "inbox") -> None:
    with ui.column().classes("eng-card w-full items-center gap-2 q-py-xl eng-empty"):
        ui.icon(icon).classes("eng-subtle text-4xl")
        ui.label(text).classes("eng-body eng-muted")


def linked_or_note[Result](ctx: UiContext, call: Callable[[], Result]) -> Result | None:
    """Run a gateway read the harness may not serve yet; show its refusal in place and return None.

    The linked gateway refuses what the harness does not hold yet (`GatewayError`); the rest of the page still
    works. The demo gateway never refuses, so a demo page is unchanged.
    """
    try:
        return call()
    except GatewayError as exc:
        _log.warning("not linked: %s", exc)
        if str(exc).endswith(NOT_LINKED):  # a part the harness does not serve yet: a note, not an error
            note(ctx.tr("not_linked.part"), kind="info")
        else:
            note(str(exc), kind="error")
        return None


def button(
    text: str,
    *,
    kind: ButtonKind = "secondary",
    on_click: Callable[[], object] | None = None,
    icon: str | None = None,
    small: bool = False,
) -> ui.button:
    # color=None: no Quasar colour class, whose `bg-primary` would paint every kind as the primary button
    b = ui.button(text, on_click=on_click, icon=icon, color=None).props("unelevated no-caps")
    b.classes(f"eng-btn-{kind}" + (" eng-btn-small" if small else ""))
    return b


def badge(text: str, state: str) -> ui.element:
    """A state pill: colored dot plus the state's word."""
    with ui.element("span").classes(f"eng-badge is-{state}") as pill:
        ui.element("span").classes("eng-dot")
        ui.label(text).classes("eng-label")
    return pill


def state_badge(ctx: UiContext, state: str) -> ui.element:
    return badge(ctx.tr(f"state.{state}"), state)


CONN_STATES = {"unchecked": "idle", "connected": "ok", "error": "error", "disabled": "idle"}


def conn_badge(ctx: UiContext, state: str) -> ui.element:
    """Health of a server or a provider: connected, error, not checked or disabled."""
    return badge(ctx.tr(f"conn.{state}"), CONN_STATES[state])


def lines(text: object) -> tuple[str, ...]:
    """The non-empty lines of a text field."""
    return tuple(line.strip() for line in str(text or "").splitlines() if line.strip())


def pairs(text: object) -> dict[str, str]:
    """``NAME=value`` lines of a text field; a line without ``=`` is refused by the caller's gateway as a bad name."""
    out: dict[str, str] = {}
    for line in lines(text):
        name, _sep, value = line.partition("=")
        out[name.strip()] = value.strip()
    return out


def header_pairs(text: object) -> dict[str, str]:
    """``Name: value`` lines of a text field; a line without ``:`` keeps an empty value, which the gateway refuses."""
    out: dict[str, str] = {}
    for line in lines(text):
        name, _sep, value = line.partition(":")
        out[name.strip()] = value.strip()
    return out


def confirm(ctx: UiContext, text: str, action: Callable[[], object], then: Callable[[], object] | None = None) -> None:
    """Ask before an action that cannot be undone (remove a server, a provider); the gateway still decides."""
    with ui.dialog() as dialog, ui.card().classes("eng-raised gap-4").mark("confirm-dialog"):
        ui.label(text).classes("eng-body")
        with ui.row().classes("gap-2 justify-end w-full"):
            button(ctx.tr("cancel"), kind="ghost", on_click=dialog.close)

            def yes() -> None:
                dialog.close()
                act(ctx, action, then)

            button(ctx.tr("confirm"), kind="danger", on_click=yes).mark("confirm-yes")
    dialog.open()


def mono(text: str, *, muted: bool = False) -> ui.label:
    return ui.label(text).classes("eng-mono" + (" eng-muted" if muted else ""))


def field_pair(label: str, value: str, *, mono_value: bool = False) -> None:
    with ui.column().classes("gap-1"):
        ui.label(label).classes("eng-label eng-muted")
        ui.label(value).classes("eng-mono" if mono_value else "eng-body")


def stamp(at: datetime) -> str:
    return at.strftime("%Y-%m-%d %H:%M")


def number(value: float) -> str:
    """A plain number: at most six significant digits, never an exponent, no trailing zeros or dot."""
    if value == 0:
        return "0"
    if value.is_integer():
        return f"{value:.0f}"
    text = format(Decimal(f"{value:.6g}"), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def basis_label(ctx: UiContext, name: str, fallback: str) -> str:
    """A basis value's label in the interface's language when the app carries one for its path, else as given."""
    text = ctx.tr(f"basis.{name}")
    return fallback if text == f"basis.{name}" else text


def ltr(text: str) -> str:
    """Wrap text in left-to-right isolates, so numbers and times keep their order in a right-to-left page."""
    if not text:
        return text
    return "\u2066" + text + "\u2069"


def clickable(element: ui.element, on_activate: Callable[..., object], *, role: str = "link") -> ui.element:
    """Make a click-only element reachable and usable by keyboard: focusable, with a role, activated by Enter or
    space as well as by click."""
    element.props(f"tabindex=0 role={role}")
    element.on("click", on_activate)
    element.on("keydown.enter", on_activate)
    element.on("keydown.space", on_activate)
    return element


def notify_ok(ctx: UiContext) -> None:
    """A short 'done' toast, except in a conversation: there the answer shows in the thread itself."""
    path = ui.context.client.sub_pages_router.current_path.split("?", 1)[0]
    if path == "/" or path.startswith("/c/"):
        return
    ui.notify(ctx.tr("done"), type="positive", classes="eng-ok", icon="check_circle")


def notify_error(text: str) -> None:
    ui.notify(text, type="negative", classes="eng-err", icon="error")


def act(
    ctx: UiContext, action: Callable[[], object], then: Callable[[], object] | None = None, *, revert: bool = False
) -> None:
    """Run a gateway action; show a refusal as a message instead of an error page.

    ``revert`` is for a switch or a picker: on a refusal ``then`` still runs, so the control shows the real state
    again instead of the value the gateway refused.
    """
    try:
        action()
    except GatewayError as exc:
        _log.warning("refused: %s", exc)
        notify_error(str(exc))
        if revert and then is not None:
            then()
        return
    except Exception:  # an interface or harness bug: say so, keep the screen, leave the details in the log
        _log.exception("action failed")
        notify_error(ctx.tr("error.action"))
        if revert and then is not None:
            then()
        return
    notify_ok(ctx)
    if then is not None:
        then()


async def act_busy(
    ctx: UiContext,
    control: ui.button,
    action: Callable[[], object],
    then: Callable[[], object] | None = None,
) -> None:
    """``act`` for a slow action (a test, a scan, a check): it runs off the screen's thread while the button shows that
    it is working, so the window stays usable."""
    control.props("loading")
    control.disable()
    error: Exception | None = None
    try:
        await run.io_bound(action)
    except Exception as exc:  # reported below, the same way act reports it
        error = exc
    finally:
        control.props(remove="loading")
        control.enable()
    if isinstance(error, GatewayError):
        _log.warning("refused: %s", error)
        notify_error(str(error))
        return
    if error is not None:
        _log.error("action failed: %s: %s", type(error).__name__, error)
        notify_error(ctx.tr("error.action"))
        return
    notify_ok(ctx)
    if then is not None:
        then()


def is_not_linked(exc: BaseException) -> bool:
    """True when a whole-screen failure is only a part the harness does not serve yet."""
    return isinstance(exc, GatewayError) and str(exc).endswith(NOT_LINKED)


def serves(call: Callable[[], object]) -> bool:
    """False only when the gateway answers that this part is not linked to the harness yet. A menu entry or a tab
    that would open on nothing but that note is left out; any other answer, an error included, keeps it, so a real
    fault still shows on its own screen."""
    try:
        call()
    except Exception as exc:  # only the not-linked refusal hides a part; the screen shows any other failure
        return not is_not_linked(exc)
    return True


def failure(ctx: UiContext, exc: BaseException, retry: Callable[[], object] | None = None, *, what: str = "") -> None:
    """What a screen shows when it could not be built: what happened, a retry, and where the details are.

    A part the harness does not serve yet (`... eng_ui.not_linked.NOT_LINKED`) is not a failure of the screen:
    it shows one neutral line naming the part, with no error card and no raw method name.
    """
    if is_not_linked(exc):
        text = ctx.tr("not_linked.screen", what=what) if what else ctx.tr("not_linked.part")
        with (
            ui.column().classes("eng-card w-full items-start gap-3 q-pa-lg"),
            ui.row().classes("items-center gap-2 no-wrap"),
        ):
            ui.icon("info").classes("is-info text-2xl")
            ui.label(text).classes("eng-body")
        return
    refused = isinstance(exc, GatewayError)
    with ui.column().classes("eng-card w-full items-start gap-3 q-pa-lg").mark("screen-error"):
        with ui.row().classes("items-center gap-2 no-wrap"):
            ui.icon("error").classes("is-error text-2xl")
            ui.label(ctx.tr("error.screen")).classes("eng-h2")
        ui.label(str(exc) if refused else ctx.tr("error.screen_body")).classes("eng-body eng-muted")
        if not refused:
            ui.label(f"{type(exc).__name__}: {exc}").classes("eng-mono eng-small eng-subtle")
        with ui.row().classes("gap-2"):
            if retry is not None:
                button(ctx.tr("error.retry"), kind="primary", icon="refresh", on_click=retry).mark("screen-retry")
            button(ctx.tr("error.logs"), kind="ghost", icon="receipt_long", on_click=go("/logs")).mark("screen-logs")


def table(
    columns: list[tuple[str, str]],
    rows: list[dict[str, object]],
    *,
    row_key: str,
    mono_columns: tuple[str, ...] = (),
    wrap_columns: tuple[str, ...] = (),
    clickable: bool = False,
    pin_first: bool = False,
) -> ui.table:
    """A plain table. ``pin_first`` keeps the first column in view at the start side (the right in Arabic) while a
    table wider than its card scrolls inside it, and lets the headers wrap; no column is dropped."""
    cols = []
    for key, label in columns:
        classes = " ".join(
            part for part, wanted in (("eng-mono", key in mono_columns), ("eng-wrap", key in wrap_columns)) if wanted
        )
        cols.append(
            {
                "name": key,
                "label": label,
                "field": key,
                "align": "left",
                "classes": classes,
            }
        )
    grid = ui.table(columns=cols, rows=rows, row_key=row_key, pagination=0)
    grid.classes("w-full" + (" eng-clickable" if clickable else "") + (" eng-pin-first" if pin_first else ""))
    grid.props("flat dense hide-bottom")
    return grid


def open_rows(grid: ui.table, column: str, on_open: Callable[[dict[str, object]], object]) -> None:
    """Let the engineer open a row by mouse (anywhere on the row) or by keyboard: the ``column`` cell holds a focusable
    link that Enter or Space opens, so a row that opens something is never mouse-only."""
    emit = "$parent.$emit('open_row', props.row)"
    grid.add_slot(
        f"body-cell-{column}",
        f"""
        <q-td :props="props">
          <span class="eng-row-link" tabindex="0" role="link" @click.stop="{emit}"
            @keydown.enter.prevent="{emit}" @keydown.space.prevent="{emit}">{{{{ props.value }}}}</span>
        </q-td>
        """,
    )

    def by_mouse(event: events.GenericEventArguments) -> None:
        args = event.args
        row = args[1] if isinstance(args, list) and len(args) > 1 else None
        if isinstance(row, dict):
            on_open(row)

    def by_keyboard(event: events.GenericEventArguments) -> None:
        if isinstance(event.args, dict):
            on_open(event.args)

    grid.on("rowClick", by_mouse)
    grid.on("open_row", by_keyboard)


def badge_column(grid: ui.table, column: str) -> None:
    """Draw the column's cells as state pills; each row carries ``<column>`` (the word) and ``<column>_key``."""
    grid.add_slot(
        f"body-cell-{column}",
        f"""
        <q-td :props="props">
          <span :class="'eng-badge is-' + props.row.{column}_key">
            <span class="eng-dot"></span><span class="eng-label">{{{{ props.value }}}}</span>
          </span>
        </q-td>
        """,
    )


def answering_name(ctx: UiContext) -> str:
    """The name an answer is signed with: this session's, else the profile's; "" when neither is known (a gateway
    that does not serve the profile yet leaves the session's name, never a placeholder)."""
    if ctx.engineer.strip():
        return ctx.engineer
    try:
        return ctx.gateway.profile().name
    except GatewayError:
        return ctx.engineer


def engineer_name_card(ctx: UiContext, on_done: Callable[[], object]) -> None:
    """The one plain card that asks for the engineer's name when an answer in the thread needs one and none is
    known: one question, one name input and one primary button. Submitting saves the name to the profile when
    the gateway serves it (keeping its current role), else keeps it in this session; then ``on_done`` runs, so
    the pending answer goes on. Once a name exists the card is never drawn again (the thread checks first)."""
    gw = ctx.gateway
    with card().classes("gap-3").mark("answer-name-card"):
        ui.label(ctx.tr("answer.who")).classes("eng-h2")
        field = (
            ui.input(ctx.tr("engineer"), value="")
            .props("outlined")
            .classes("w-full max-w-sm")
            .mark("answer-name-input engineer")
        )

        def submit() -> None:
            name = str(field.value or "").strip()
            if not name:
                notify_error(ctx.tr("answer.name_required"))
                return
            try:
                role = gw.profile().role or ""
            except GatewayError:
                role = ""
            try:
                gw.save_profile(name, role)
            except GatewayError as exc:
                if not is_not_linked(exc):
                    _log.warning("refused: %s", exc)
                    notify_error(str(exc))
                    return
            ctx.engineer = name
            notify_ok(ctx)
            on_done()

        button(ctx.tr("save"), kind="primary", icon="save", on_click=submit).mark("answer-name-submit")


def engineer_field(ctx: UiContext) -> ui.input:
    """Who answers: shown as read-only attribution with a small 'change' link that opens the field; with no name
    known yet, the field itself."""
    name = answering_name(ctx)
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


def remember_name(ctx: UiContext, name: str) -> None:
    """The name an answer was signed with, kept for the session and saved to the profile when it differs (keeping the
    profile's role), so the side bar and the next card agree. A gateway that does not keep a profile keeps the
    session's name only; a refusal is logged and the answer, already accepted, stands."""
    name = name.strip()
    ctx.engineer = name
    if not name:
        return
    gw = ctx.gateway
    try:
        profile = gw.profile()
        if profile.name == name:
            return
        gw.save_profile(name, profile.role or "")
    except GatewayError as exc:
        if not is_not_linked(exc):
            _log.warning("the name %r was not saved to the profile: %s", name, exc)
