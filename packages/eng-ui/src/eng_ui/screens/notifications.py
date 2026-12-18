"""Notifications: what waits on the engineer, runs that failed or finished, servers whose test failed, and the
alerts that tell the engineer about a new one.

Every new notification shows inside the app. A desktop alert, when the engineer turns it on, goes through the window's
own notification service (the browser Notification API, which the native window's WebView2 provides); no package is
added for it. The page asks the window for permission when the engineer turns alerts on, because a window only asks
after a click.
"""

from __future__ import annotations

import json
import weakref
from collections.abc import Callable, Sequence

from nicegui import Client, background_tasks, run, ui

from eng_ui.context import UiContext
from eng_ui.gateway import Notice, NoticeKind, NotifyPrefs
from eng_ui.i18n_requests import shown as harness_text
from eng_ui.screens._common import (
    badge,
    button,
    card,
    clickable,
    details,
    empty,
    go,
    mono,
    notice_run_title,
    page_header,
    section,
    stamp,
)

APP_NAME = "Eng-Agent"
PERMISSIONS = ("granted", "denied", "default", "unsupported")

# Defined once in the page head. The functions return the window's permission state, so the page can show it.
SCRIPT = """<script>
window.engNotify = function (title, body) {
  if (!("Notification" in window)) return "unsupported";
  if (Notification.permission === "granted") { new Notification(title, { body: body }); }
  return Notification.permission;
};
window.engAskNotify = async function () {
  if (!("Notification" in window)) return "unsupported";
  return await Notification.requestPermission();
};
</script>"""

_ICONS: dict[NoticeKind, str] = {
    NoticeKind.APPROVAL: "fact_check",
    NoticeKind.INPUT: "edit_note",
    NoticeKind.SIGN_OFF: "verified",
    NoticeKind.RECONCILE: "help",
    NoticeKind.RUN_FAILED: "error",
    NoticeKind.RUN_DONE: "task_alt",
    NoticeKind.SERVER_ERROR: "dns",
    NoticeKind.BUDGET: "payments",
}


def notice_text(ctx: UiContext, notice: Notice) -> str:
    # A subject that is only the run's raw title (the fallback a gateway gives) is shown by the run's readable
    # title in this language, so a pop-up or a bell row never names a run by its internal workflow name.
    subject = notice.subject
    shown = notice_run_title(ctx, notice)
    if subject and subject in (notice.run_title, notice.run_title_en, notice.run_title_ar) and shown:
        subject = shown
    return ctx.tr(f"notice.{notice.kind.value}", subject=harness_text(subject, ctx.lang))


def _path_only(path: str) -> str:
    return path.split("?", 1)[0].split("#", 1)[0].rstrip("/") or "/"


def _run_id(path: str) -> str:
    parts = [p for p in _path_only(path).split("/") if p]
    return parts[1] if len(parts) >= 2 and parts[0] == "runs" else ""


def _conversation_id(path: str) -> str:
    parts = [p for p in _path_only(path).split("/") if p]
    return parts[1] if len(parts) >= 2 and parts[0] == "c" else ""


def _live_path(ctx: UiContext) -> str:
    """The page this window is on: the router's live path, else the path the app shell recorded."""
    try:
        path = ui.context.client.sub_pages_router.current_path
    except Exception:  # no client here (a poll outside a page): the recorded path is what there is
        return ctx.current_path
    if path:
        ctx.current_path = path
    return ctx.current_path


def on_notice_page(
    current_path: str,
    link: str,
    conversation_run_id: str = "",
    *,
    notice_run_id: str = "",
) -> bool:
    """True when the engineer is already on the page that answers a notice: the notice's own link, anywhere
    under the same run (the run page or any of its tabs and sub-pages), or the conversation of that run
    (``/c/<conversation_id>`` whose run is ``conversation_run_id``). The notice's run is the one in its link,
    or ``notice_run_id`` when the link names none (an approval or input page)."""
    if not link:
        return False
    current, target = _path_only(current_path), _path_only(link)
    if current == target:
        return True
    link_run_id = _run_id(target)
    if link_run_id and link_run_id == _run_id(current):
        return True
    run_id = link_run_id or notice_run_id
    return bool(conversation_run_id) and run_id == conversation_run_id and bool(_conversation_id(current))


def _permission(value: object) -> str:
    return value if isinstance(value, str) and value in PERMISSIONS else "unknown"


def _alert_code(text: str) -> str:
    return f"engNotify({json.dumps(APP_NAME)}, {json.dumps(text)})"  # JSON-quoted: the text cannot become code


async def desktop_alert(text: str) -> str:
    """Show one desktop alert; returns the window's permission state ("unknown" when the window did not answer)."""
    try:
        state = await ui.run_javascript(_alert_code(text))
    except TimeoutError:
        return "unknown"
    return _permission(state)


class Notifier:
    """Per window: remembers which notifications it has seen, and alerts on the ones that are new."""

    def __init__(self, ctx: UiContext, on_change: Callable[[], object]) -> None:
        self.ctx = ctx
        self.on_change = on_change
        self.client = ui.context.client
        self.seen: set[str] | None = None  # what was there when the window opened raises no alert (first read)
        self.unread = 0
        self._busy = False
        _NOTIFIERS[self.client] = self
        self.poll_soon()  # the bell's count comes with the first read, off the event loop

    def poll_soon(self) -> None:
        """Read again now, without waiting for the next tick (a new page, notifications just read)."""
        background_tasks.create(self.poll(), name="notifications")

    async def poll(self) -> None:
        """Reads the notifications off the event loop (each run's journal: seconds on a busy machine, and a loop held
        that long drops the window's connection), then alerts on the new ones; one read at a time per window."""
        if self._busy:
            return
        self._busy = True
        try:
            gw = self.ctx.gateway
            read = await run.io_bound(lambda: (gw.notices(), gw.notify_prefs()))
        finally:
            self._busy = False
        if read is None or self.client.is_deleted:  # the app is shutting down, or the window has closed
            return
        with self.client:
            self._show(*read)

    def _show(self, notices: Sequence[Notice], prefs: NotifyPrefs) -> None:
        if self.seen is None:
            self.seen = {n.notice_id for n in notices}
        fresh = [n for n in notices if n.notice_id not in self.seen and not n.read]
        self.seen.update(n.notice_id for n in notices)
        current_path = _live_path(self.ctx)
        conversation_run_id = ""
        conversation_id = _conversation_id(current_path)
        if conversation_id:
            conversation = self.ctx.conversations.get(conversation_id)
            if conversation is not None:
                conversation_run_id = conversation.run_id
        for notice in fresh:
            if on_notice_page(current_path, notice.link, conversation_run_id, notice_run_id=notice.run_id):
                continue  # already on the page that answers it: no pop-up, no desktop alert (still seen, still unread)
            text = notice_text(self.ctx, notice)
            ui.notify(text, type="info", icon=_ICONS[notice.kind], timeout=8000)
            if prefs.desktop and notice.kind in prefs.kinds:
                ui.run_javascript(_alert_code(text))  # sent without waiting: the poll never blocks the page
        unread = sum(not n.read for n in notices)
        if unread != self.unread:
            self.unread = unread
            self.on_change()


_NOTIFIERS: weakref.WeakKeyDictionary[Client, Notifier] = weakref.WeakKeyDictionary()


def recount() -> None:
    """After the engineer read notifications on a page, the bell of this window counts again at once."""
    notifier = _NOTIFIERS.get(ui.context.client)
    if notifier is not None:
        notifier.poll_soon()


def _opener(ctx: UiContext, notice: Notice) -> Callable[[], None]:
    def open_notice() -> None:
        ctx.gateway.mark_read(notice.notice_id)
        recount()
        ui.navigate.to(notice.link)

    return open_notice


def _row(ctx: UiContext, notice: Notice) -> None:
    """One notice in words: what waits or what happened, when, unread marked; its id only behind Details. A click
    anywhere on the row opens the request inside its run. Its id is in the group's Details."""
    row = ui.row().classes(
        "eng-row w-full items-center no-wrap gap-3 cursor-pointer" + ("" if notice.read else " is-unread")
    )
    with clickable(row.mark(f"notice-{notice.notice_id}"), _opener(ctx, notice)):
        ui.icon(_ICONS[notice.kind]).classes(("is-waiting" if not notice.read else "eng-muted") + " text-xl")
        with ui.column().classes("gap-0 col"):
            ui.label(notice_text(ctx, notice)).classes("eng-body" + ("" if notice.read else " text-weight-bold"))
            ui.label(stamp(notice.at)).classes("eng-small eng-subtle")
        if not notice.read:
            badge(ctx.tr("notices.new"), "waiting").mark(f"notice-unread-{notice.notice_id}")
        button(ctx.tr("open"), kind="ghost", small=True, on_click=_opener(ctx, notice)).mark(
            f"notice-open-{notice.notice_id}"
        )


def group_by_run(notices: Sequence[Notice], ctx: UiContext | None = None) -> list[tuple[str, str, list[Notice]]]:
    """The notices grouped by their run, newest first: each group placed by its newest notice, each group's notices
    newest first. Notices with no run (a server, the spending) form one group of their own. The group's title is
    the run's readable title in the interface's language when a context is given."""
    groups: dict[str, tuple[str, list[Notice]]] = {}
    for notice in sorted(notices, key=lambda n: n.at, reverse=True):
        title = notice_run_title(ctx, notice) if ctx is not None else notice.run_title
        groups.setdefault(notice.run_id, (title, []))[1].append(notice)
    return [(run_id, title, items) for run_id, (title, items) in groups.items()]


def notice_list(ctx: UiContext, notices: Sequence[Notice]) -> None:
    for run_id, title, items in group_by_run(notices, ctx):
        unread = sum(not n.read for n in items)
        with card().classes("gap-0 q-py-sm q-mb-md").mark(f"notices-group-{run_id or 'other'}"):
            with ui.row().classes("w-full items-center no-wrap gap-2 q-pb-xs"):
                if run_id:
                    ui.link(title or ctx.tr("notices.run"), f"/runs/{run_id}").classes("eng-h2 col").mark(
                        f"notices-run-{run_id}"
                    )
                else:
                    ui.label(ctx.tr("notices.other")).classes("eng-h2 col")
                if unread:
                    badge(ctx.tr("notices.unread", n=unread), "waiting")
            for notice in items:
                _row(ctx, notice)
            with details(ctx).mark(f"details-notices-{run_id or 'other'}"):
                if run_id:
                    mono(run_id, muted=True)
                for notice in items:
                    mono(notice.notice_id, muted=True)


def bell_menu(ctx: UiContext, notices: Sequence[Notice]) -> ui.menu:
    """The bell's menu: the newest notices in words, each opening its request inside its run, Mark all read and the
    page with every notice."""
    newest = sorted(notices, key=lambda n: n.at, reverse=True)[:6]
    with (
        ui.menu().props("anchor='bottom end' self='top end'").classes("eng-raised").mark("bell-menu") as menu,
        ui.column().classes("gap-0 q-pa-sm").style("width: 380px; max-width: 90vw"),
    ):
        ui.label(ctx.tr("notices.title")).classes("eng-h2 q-px-sm q-pb-xs")
        if not newest:
            ui.label(ctx.tr("notices.empty")).classes("eng-small eng-muted q-pa-sm")
        for notice in newest:
            with clickable(
                ui.row().classes("w-full items-start no-wrap gap-2 q-pa-sm cursor-pointer eng-bell-item"),
                _opener(ctx, notice),
            ).mark(f"bell-{notice.notice_id}"):
                ui.icon(_ICONS[notice.kind]).classes(("is-waiting" if not notice.read else "eng-muted") + " text-lg")
                with ui.column().classes("gap-0 col"):
                    ui.label(notice_text(ctx, notice)).classes(
                        "eng-small" + ("" if notice.read else " text-weight-bold")
                    )
                    shown_run = notice_run_title(ctx, notice)
                    if shown_run and shown_run not in notice_text(ctx, notice):
                        ui.label(shown_run).classes("eng-small eng-muted")
                if not notice.read:
                    ui.element("span").classes("eng-dot is-waiting q-mt-xs")
        with ui.row().classes("w-full justify-between q-pt-xs"):

            def read_all() -> None:
                ctx.gateway.mark_read(None)
                recount()

            button(ctx.tr("notices.read_all"), kind="ghost", small=True, icon="done_all", on_click=read_all).mark(
                "bell-read-all"
            )
            button(ctx.tr("notices.all"), kind="ghost", small=True, on_click=go("/notifications")).mark("bell-all")
    return menu


def _prefs(ctx: UiContext) -> None:
    gw = ctx.gateway
    prefs = gw.notify_prefs()
    section(ctx.tr("notices.prefs"), ctx.tr("notices.prefs_hint"))
    with card().classes("max-w-3xl gap-3"):
        state = ui.label(ctx.tr("notices.permission", state=ctx.tr("notices.perm.unknown"))).classes(
            "eng-small eng-muted"
        )
        state.mark("notices-permission")

        def show(permission: str) -> None:
            state.text = ctx.tr("notices.permission", state=ctx.tr(f"notices.perm.{permission}"))

        async def set_desktop(value: object) -> None:
            on = bool(value)
            gw.set_notify_prefs(NotifyPrefs(desktop=on, kinds=gw.notify_prefs().kinds))
            if on:
                try:
                    show(_permission(await ui.run_javascript("engAskNotify()", timeout=30.0)))
                except TimeoutError:
                    show("unknown")

        ui.switch(ctx.tr("notices.desktop"), value=prefs.desktop, on_change=lambda e: set_desktop(e.value)).mark(
            "notices-desktop"
        )
        ui.label(ctx.tr("notices.kinds")).classes("eng-label eng-muted")
        with ui.row().classes("gap-4"):
            for kind in NoticeKind:
                ui.checkbox(
                    ctx.tr(f"notify.{kind.value}"),
                    value=kind in prefs.kinds,
                    on_change=_kind_toggle(ctx, kind),
                ).mark(f"notify-{kind.value}")

        async def test_alert() -> None:
            text = ctx.tr("notices.test_body")
            ui.notify(text, type="info", icon="notifications")
            show(await desktop_alert(text))

        button(ctx.tr("notices.test"), kind="secondary", icon="notifications_active", on_click=test_alert).mark(
            "notices-test"
        )
        ui.label(ctx.tr("notices.native_note")).classes("eng-small eng-subtle")


def _kind_toggle(ctx: UiContext, kind: NoticeKind) -> Callable[..., None]:
    def toggle(event: object) -> None:
        on = bool(getattr(event, "value", False))
        current = ctx.gateway.notify_prefs()
        kinds = current.kinds | {kind} if on else current.kinds - {kind}
        ctx.gateway.set_notify_prefs(NotifyPrefs(desktop=current.desktop, kinds=frozenset(kinds)))

    return toggle


def notifications(ctx: UiContext) -> None:
    gw = ctx.gateway

    @ui.refreshable
    def body() -> None:
        notices = gw.notices()
        unread = sum(not n.read for n in notices)

        def read_all() -> None:
            gw.mark_read(None)
            recount()
            body.refresh()

        with page_header(ctx.tr("notices.title"), ctx.tr("notices.subtitle")), ui.row().classes("gap-2 items-center"):
            if unread:
                badge(ctx.tr("notices.unread", n=unread), "waiting")
            button(ctx.tr("notices.read_all"), kind="secondary", icon="done_all", on_click=read_all).mark(
                "notices-read-all"
            )
        if not notices:
            empty(ctx.tr("notices.empty"), "notifications_none")
        else:
            notice_list(ctx, notices)

    body()
    _prefs(ctx)
