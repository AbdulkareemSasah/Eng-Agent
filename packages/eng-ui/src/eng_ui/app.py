"""Entry point: ``eng-ui`` opens the interface in a native window (pywebview over WebView2) or, without it, in the
browser on 127.0.0.1. Until linking it runs on ``DemoGateway``."""

from __future__ import annotations

import argparse
import functools
import importlib
import importlib.util
import os
import socket
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from nicegui import app as nicegui_app
from nicegui import background_tasks, run, ui
from nicegui.translations import translations as _nicegui_words

from eng_ui import applog, hosts, project_folders, theme
from eng_ui.context import UiContext
from eng_ui.gateway import ConnState, HarnessGateway, LinkState, RunSummary
from eng_ui.gateways import GATEWAYS, GatewayUnavailableError, select_gateway
from eng_ui.i18n import LANGS, Lang, direction
from eng_ui.launch import choose_start
from eng_ui.screens._common import (
    act,
    act_busy,
    badge,
    button,
    clickable,
    failure,
    go,
    linked_or_note,
    note,
    project_title,
    run_title,
    serves,
)
from eng_ui.screens.approval import approval, sign_off
from eng_ui.screens.audit import audit
from eng_ui.screens.connectors import connector, connector_new, connectors
from eng_ui.screens.conversation import conversation_new, conversation_page
from eng_ui.screens.decisions import decisions
from eng_ui.screens.ecosystem import ecosystem
from eng_ui.screens.home import home
from eng_ui.screens.input_request import input_request
from eng_ui.screens.maintenance import about_page, logs_page
from eng_ui.screens.notifications import SCRIPT as NOTIFY_SCRIPT
from eng_ui.screens.notifications import Notifier, bell_menu, notifications
from eng_ui.screens.palette import Palette
from eng_ui.screens.previews import SCRIPT as VIEWER_SCRIPT
from eng_ui.screens.previews import preview_page, results, serve_previews
from eng_ui.screens.programs import programs
from eng_ui.screens.projects import project_new, project_page, projects_page
from eng_ui.screens.providers import provider, provider_new, providers
from eng_ui.screens.run_engineering import calc_note_page
from eng_ui.screens.run_setup import run_setup
from eng_ui.screens.run_view import run_view
from eng_ui.screens.settings import settings
from eng_ui.screens.skills import skill_new, skill_page, skills_page
from eng_ui.screens.start import start as start_screen
from eng_ui.screens.system import doctor, profile, welcome, workflows
from eng_ui.screens.thread_cards import ReadingContext
from eng_ui.screens.usage import usage_page
from eng_ui.security import LaunchTokenMiddleware, new_token

_log = applog.logger("app")

# Each route's own title key, for the neutral line a not-linked part shows; a route with no title names itself.
_SCREEN_TITLES: dict[str, str] = {
    "/": "conv.title",
    "/c/{conversation_id}": "conv.title",
    "/home": "nav.home",
    "/projects": "projects.title",
    "/projects/new": "projects.new",
    "/projects/{project_id}": "projects.title",
    "/runs/new": "setup.title",
    "/runs/{run_id}": "run.title",
    "/runs/{run_id}/sign-off": "run.sign_off",
    "/runs/{run_id}/calc-note": "eng.calc.note",
    "/approvals/{request_id}": "approval.title",
    "/inputs/{request_id}": "input.title",
    "/audit": "audit.title",
    "/results": "results.title",
    "/previews/{preview_id}": "preview.title",
    "/notifications": "notices.title",
    "/settings": "settings.title",
    "/workflows": "workflows.title",
    "/connectors": "connectors.title",
    "/connectors/new": "connectors.add",
    "/connectors/{name}": "connectors.title",
    "/programs": "programs.title",
    "/providers": "providers.title",
    "/providers/new": "providers.add",
    "/providers/{name}": "providers.title",
    "/decisions": "decisions.title",
    "/skills": "skills.title",
    "/skills/new": "skills.add",
    "/skills/{name}": "skills.title",
    "/usage": "usage.title",
    "/profile": "profile.title",
    "/doctor": "doctor.title",
    "/welcome": "welcome.title",
    "/start": "start.title",
    "/ecosystem": "eco.title",
    "/logs": "logs.title",
    "/about": "about.title",
}


def guarded(builder: Callable[..., None], route: str = "") -> Callable[..., None]:
    """Build a screen so that a failure shows on that screen, with a retry and the way to the log, instead of
    leaving the window blank; the rest of the window keeps working."""

    @functools.wraps(builder)
    def screen(**kwargs: object) -> None:
        ctx = kwargs.get("ctx")
        holder = ui.column().classes("w-full gap-0")

        def build() -> None:
            holder.clear()
            with holder:
                try:
                    builder(**kwargs)
                except Exception as exc:  # any failure: shown on the screen, the details in the log
                    _log.exception("screen %s failed", builder.__name__)
                    holder.clear()
                    if isinstance(ctx, UiContext):
                        title_key = _SCREEN_TITLES.get(route)
                        what = ctx.tr(title_key) if title_key else route
                        with holder:
                            failure(ctx, exc, build, what=what)

        build()

    return screen


def home_or_start(ctx: UiContext) -> None:
    """The conversation (owner's order of 2026-12-17), unless the start plan is still ``ask``: then the first screen
    (``/start``) comes first, until the engineer chooses a project folder."""
    if ctx.start_pending:
        ui.navigate.to("/start")
        return
    conversation_new(ctx)  # the fallback line and the one-time import offer show quietly in its greeting


SCREENS: dict[str, Callable[..., None]] = {
    "/": home_or_start,
    "/start": start_screen,
    "/c/{conversation_id}": conversation_page,
    "/home": home,
    "/projects": projects_page,
    "/projects/new": project_new,
    "/projects/{project_id}": project_page,
    "/runs/new": run_setup,
    "/runs/{run_id}": run_view,
    "/runs/{run_id}/sign-off": sign_off,
    "/runs/{run_id}/calc-note": calc_note_page,
    "/approvals/{request_id}": approval,
    "/inputs/{request_id}": input_request,
    "/audit": audit,
    "/results": results,
    "/previews/{preview_id}": preview_page,
    "/notifications": notifications,
    "/settings": settings,
    "/workflows": workflows,
    "/connectors": connectors,
    "/connectors/new": connector_new,
    "/connectors/{name}": connector,
    "/programs": programs,
    "/providers": providers,
    "/providers/new": provider_new,
    "/providers/{name}": provider,
    "/decisions": decisions,
    "/skills": skills_page,
    "/skills/new": skill_new,
    "/skills/{name}": skill_page,
    "/usage": usage_page,
    "/profile": profile,
    "/doctor": doctor,
    "/welcome": welcome,
    "/ecosystem": ecosystem,
    "/logs": logs_page,
    "/about": about_page,
}
_NAV = (  # level 1: what an engineer uses daily (label, path, icon); everything that configures is under Settings
    ("projects.title", "/projects", "folder_special"),
    ("results.title", "/results", "photo_library"),
)
RECENT_RUNS = 8  # runs listed under the waiting ones in the side bar

Probe = Callable[[HarnessGateway], object]
# Settings: one entry at level 1, with its own inner menu (group label, ((label, path, icon, probe), ...)). A section
# whose probe the gateway refuses as not linked yet is not listed; None means always listed.
_SETTINGS: tuple[tuple[str, tuple[tuple[str, str, str, Probe | None], ...]], ...] = (
    (
        "settings.group.app",
        (
            ("settings.general", "/settings", "tune", None),
            ("profile.title", "/profile", "badge", lambda gw: gw.profile()),
        ),
    ),
    (
        "settings.group.connect",
        (
            ("providers.title", "/providers", "hub", lambda gw: gw.providers()),
            ("decisions.title", "/decisions", "alt_route", lambda gw: gw.decisions()),
            ("connectors.title", "/connectors", "dns", lambda gw: gw.servers()),
            ("programs.title", "/programs", "apps", lambda gw: gw.programs()),
        ),
    ),
    (
        "settings.group.work",
        (
            ("workflows.title", "/workflows", "account_tree", lambda gw: gw.workflows()),
            ("skills.title", "/skills", "school", lambda gw: gw.skills()),
        ),
    ),
    (
        "settings.group.records",
        (
            ("usage.title", "/usage", "payments", lambda gw: gw.usage()),
            ("nav.audit", "/audit", "history", lambda gw: gw.audit()),
            ("logs.title", "/logs", "receipt_long", None),
        ),
    ),
    (
        "settings.group.care",
        (
            ("doctor.title", "/doctor", "health_and_safety", None),
            ("eco.title", "/ecosystem", "lan", None),
            ("about.title", "/about", "info", None),
        ),
    ),
)
SETTINGS_PATHS = tuple(path for _, items in _SETTINGS for _, path, _, _ in items)


def _listed(ctx: UiContext, path: str, probe: Probe | None) -> bool:
    if path not in ctx.served:
        gw = ctx.gateway
        ctx.served[path] = probe is None or serves(lambda: probe(gw))
    return ctx.served[path]


def in_settings(route: str) -> bool:
    """True for a route that belongs to Settings (its own path, or a page under it such as `/connectors/{name}`)."""
    path = route.split("?", 1)[0]
    return any(path == p or path.startswith(p + "/") for p in SETTINGS_PATHS)


def _settings_menu(ctx: UiContext, route: str) -> None:
    """Settings' inner menu, at the start side of every Settings page."""
    with ui.column().classes("eng-settings-nav gap-1").mark("settings-nav"):
        ui.label(ctx.tr("nav.settings")).classes("eng-h2 q-mb-sm")
        for group, items in _SETTINGS:
            shown = [(k, p, i) for k, p, i, probe in items if _listed(ctx, p, probe)]
            if not shown:
                continue
            ui.label(ctx.tr(group)).classes("eng-label eng-section")
            for key, path, icon in shown:
                active = route == path or route.startswith(path + "/")
                with clickable(
                    ui.element("div").classes("eng-nav" + (" is-active" if active else "")).mark(f"nav-{path}"),
                    go(path),
                ):
                    ui.icon(icon)
                    ui.label(ctx.tr(key)).classes("eng-body")


def settings_page(builder: Callable[..., None], route: str) -> Callable[..., None]:
    """A Settings section drawn beside Settings' inner menu."""

    @functools.wraps(builder)
    def page(**kwargs: object) -> None:
        ctx = kwargs.get("ctx")
        if not isinstance(ctx, UiContext):
            builder(**kwargs)
            return
        with ui.row().classes("w-full no-wrap items-start gap-6"):
            _settings_menu(ctx, route)
            with ui.column().classes("col gap-0 eng-settings-body"):
                builder(**kwargs)

    return page


ROUTES: dict[str, Callable[..., None]] = {
    path: guarded(settings_page(builder, path) if in_settings(path) else builder, path)
    for path, builder in SCREENS.items()
}
STATIC_URL = "/eng-static"
STATIC_DIR = Path(__file__).parent / "static"


def _active(path: str, current: str) -> bool:
    current = current.split("?", 1)[0]
    return current == "/" if path == "/" else current.startswith(path)


def _nav_item(ctx: UiContext, key: str, path: str, icon: str, *, active: bool, marker: str = "") -> None:
    with clickable(
        ui.element("div").classes("eng-nav" + (" is-active" if active else "")).mark(marker or f"nav-{path}"),
        go(path),
    ):
        ui.icon(icon)
        ui.label(ctx.tr(key)).classes("eng-body")


def _run_item(ctx: UiContext, run: RunSummary, current: str) -> None:
    """One run in the side bar: its title, and what waits on the engineer or its state."""
    path = f"/runs/{run.run_id}"
    with clickable(
        ui.column()
        .classes("eng-session w-full gap-1" + (" is-active" if _active(path, current) else ""))
        .mark(f"session-{run.run_id}"),
        go(path),
    ):
        ui.label(run_title(ctx, run)).classes("eng-body ellipsis")
        with ui.row().classes("items-center gap-2 no-wrap"):
            if run.pending:
                ui.element("span").classes("eng-dot is-waiting")
                ui.label(ctx.tr("home.pending_count", n=run.pending)).classes("eng-small eng-muted")
            else:
                ui.element("span").classes(f"eng-dot is-{run.state.value}")
                ui.label(ctx.tr(f"state.{run.state.value}")).classes("eng-small eng-muted")


def _conversation_item(ctx: UiContext, conversation_id: str, title: str, run: RunSummary | None, current: str) -> None:
    """One conversation in the side bar: what was asked, and its run's state when it started one."""
    path = f"/c/{conversation_id}"
    with clickable(
        ui.column()
        .classes("eng-session w-full gap-1" + (" is-active" if _active(path, current) else ""))
        .mark(f"conv-item-{conversation_id}"),
        go(path),
    ):
        ui.label(title).classes("eng-body ellipsis")
        if run is not None:
            with ui.row().classes("items-center gap-2 no-wrap"):
                if run.pending:
                    ui.element("span").classes("eng-dot is-waiting")
                    ui.label(ctx.tr("home.pending_count", n=run.pending)).classes("eng-small eng-muted")
                else:
                    ui.element("span").classes(f"eng-dot is-{run.state.value}")
                    ui.label(ctx.tr(f"state.{run.state.value}")).classes("eng-small eng-muted")


def _sidebar(ctx: UiContext, current: str, read: Sequence[RunSummary]) -> None:
    """Start-side bar, as in the desktop agent apps: the one primary action, the few daily places, the runs (those
    waiting on the engineer first), and one Settings entry at the foot. Everything that configures is in Settings."""
    gw = ctx.gateway
    with ui.row().classes("items-center no-wrap gap-2 q-mb-md"):
        ui.label("E").classes("eng-brand-mark eng-h2")
        with ui.column().classes("gap-0"):
            ui.label(ctx.tr("app.brand")).classes("eng-h2")
            ui.label(ctx.tr("app.title")).classes("eng-small eng-muted")
    button(ctx.tr("conv.new"), kind="primary", icon="add", on_click=go("/")).classes("w-full eng-new-run").mark(
        "conv-new"
    )
    with ui.column().classes("w-full gap-1 q-mt-md"):
        for key, path, icon in _NAV:
            _nav_item(ctx, key, path, icon, active=_active(path, current) and not in_settings(current))

    runs = {r.run_id: r for r in read}  # read off the event loop (`side_redraw`)
    conversations = ctx.sync_conversations().all()
    in_threads = {c.run_id for c in conversations if c.run_id}
    waiting = [r for r in runs.values() if r.pending and r.run_id not in in_threads]  # runs started elsewhere
    with ui.column().classes("w-full gap-1 col eng-side-runs"):
        if waiting:
            ui.label(ctx.tr("home.pending")).classes("eng-label eng-section")
            for r in waiting:
                _run_item(ctx, r, current)
        ui.label(ctx.tr("nav.recent")).classes("eng-label eng-section")
        if not conversations and not waiting:
            ui.label(ctx.tr("conv.none")).classes("eng-small eng-subtle q-px-sm")
        for c in conversations[: RECENT_RUNS * 2]:
            _conversation_item(ctx, c.conversation_id, c.title, runs.get(c.run_id), current)

    ui.element("div").classes("eng-rule w-full")
    _nav_item(ctx, "nav.settings", "/settings", "settings", active=in_settings(current), marker="nav-settings")
    profile = linked_or_note(ctx, gw.profile)
    shown_name = ((profile.name if profile is not None else "") or ctx.engineer).strip()
    if shown_name or ctx.demo:
        row = ui.row().classes("w-full items-center no-wrap gap-2 q-px-sm q-mt-xs")
        if shown_name:
            row.mark("side-engineer")
        with row:
            ui.icon("person").classes("eng-muted")
            if shown_name:
                ui.label(shown_name).classes("eng-small eng-muted ellipsis col")
            if ctx.demo:
                badge(ctx.tr("demo.pill"), "waiting").tooltip(ctx.tr("demo.banner"))


def _project_switch(ctx: UiContext) -> None:
    """The open project, and a menu to open another one or manage them."""
    gw = ctx.gateway
    active = gw.active_project()
    switch = (
        ui.button(icon="folder").props("flat no-caps dense").classes("eng-project-switch eng-muted").mark("top-project")
    )
    switch.props["aria-label"] = (
        ctx.tr("top.project", name=project_title(active)) if active else ctx.tr("projects.none_open")
    )
    with switch:
        ui.label(project_title(active) if active else ctx.tr("projects.none_open")).classes("eng-body ellipsis q-mx-xs")
        with ui.menu().classes("eng-menu"):
            if active is not None:  # the folder is detail: in the menu, not in the bar
                ui.label(active.folder).classes("eng-mono eng-small eng-subtle q-px-md q-py-xs").mark("top-workspace")
                ui.separator()
            for p in gw.projects()[:8]:

                def pick(project_id: str = p.project_id) -> None:
                    act(ctx, lambda: gw.open_project(project_id), go(f"/projects/{project_id}"))

                ui.menu_item(project_title(p) + ("  ✓" if p.active else ""), on_click=pick).mark(
                    f"top-project-{p.project_id}"
                )
            ui.separator()
            ui.menu_item(ctx.tr("projects.new"), on_click=go("/projects/new")).mark("top-project-new")
            ui.menu_item(ctx.tr("projects.all"), on_click=go("/projects")).mark("top-projects")


def _top_bar(
    ctx: UiContext,
    refresh: Callable[[], object],
    unread: int,
    palette: Palette | None,
    toggle_side: Callable[[], object] | None = None,
) -> None:
    """The open project, search, one chip for the servers and model roles (doc 14 section 2), and the bell."""
    with ui.row().classes("eng-topbar w-full items-center wrap gap-3 q-mb-lg").mark("top-bar"):
        if toggle_side is not None:
            side = ui.button(icon="menu", on_click=toggle_side).props("flat round dense").classes("eng-muted")
            side.props["aria-label"] = ctx.tr("top.side")
            side.mark("top-side")
        _project_switch(ctx)
        if palette is not None:
            search_button = (
                ui.button(icon="search", on_click=palette.open)
                .props("flat no-caps dense")
                .classes("eng-search-btn eng-muted")
                .mark("top-search")
            )
            search_button.props["aria-label"] = ctx.tr("top.search")
            with search_button:
                ui.label(ctx.tr("palette.open")).classes("eng-small q-mx-xs gt-sm")
                ui.label("Ctrl+K").classes("eng-mono eng-kbd gt-sm")
        ui.space()
        _status_chip(ctx, refresh)
        bell = (
            ui.button(icon="notifications" if unread else "notifications_none")
            .props("flat round dense")
            .classes("eng-muted")
            .tooltip(ctx.tr("top.notices"))
            .mark("top-bell")
        )
        bell.props["aria-label"] = ctx.tr("top.notices")
        with bell:
            if unread:
                ui.badge(str(unread), color="negative").props("floating").mark("top-unread")
            menu = bell_menu(ctx, ctx.gateway.notices())  # the newest notices in words, Mark all read, then the page
        bell.on_click(menu.open)
    _link_banner(ctx, refresh)


def work_to_open(ctx: UiContext) -> str:
    """Where the app opens, as the agent desktop apps do: the run waiting on the engineer, else the latest run, else
    Home (an empty string)."""
    runs = {r.run_id: r for r in ctx.gateway.runs()}
    for conv in ctx.conversations.all():  # the conversation whose run waits on the engineer
        run = runs.get(conv.run_id)
        if run is not None and run.pending:
            return f"/c/{conv.conversation_id}"
    waiting = [r for r in runs.values() if r.pending]
    return f"/runs/{waiting[0].run_id}" if waiting else ""  # else the conversation box


_TOP_READS = ("active_project", "projects", "servers", "decisions", "capabilities", "notices", "connection")


def _read_top(gateway: HarnessGateway) -> dict[str, object]:
    """In a worker thread: the top bar's reads; one the gateway refuses is left out, and the draw reads it itself and
    shows the refusal where it always did."""
    values: dict[str, object] = {}
    for name in _TOP_READS:
        try:
            values[name] = getattr(gateway, name)()
        except Exception as exc:  # read again by the draw, which says why
            _log.debug("the top bar's read %s failed off the loop: %r", name, exc)
    return values


class _Prefetched:
    """The gateway with the reads in ``values`` answered from memory (fetched together off the event loop); every
    other call (an action, a read with arguments) goes to the gateway itself."""

    def __init__(self, gateway: HarnessGateway, values: dict[str, object]) -> None:
        self._gateway = gateway
        self._values = values

    def __getattr__(self, name: str) -> object:
        if name in self._values:
            value = self._values[name]
            return lambda: value
        return getattr(self._gateway, name)


def _status_chip(ctx: UiContext, refresh: Callable[[], object]) -> None:
    """One chip for the servers and the model roles; its menu lists each server, the roles and the check."""
    gw = ctx.gateway
    servers = [e for e in gw.servers() if e.enabled]
    attention = sum(1 for e in servers if e.state is ConnState.ERROR)  # an unchecked server is not a fault
    if not servers:
        state, text = "idle", ctx.tr("top.status_none")
    elif attention:
        state, text = "warn", ctx.tr("top.status_attention", n=attention)
    elif all(e.state is ConnState.CONNECTED for e in servers):
        state, text = "ok", ctx.tr("top.status_ok")
    else:
        state, text = "idle", ctx.tr("top.status")
    chip = ui.button().props("flat no-caps dense").classes("eng-status-chip").mark("top-status")
    chip.props["aria-label"] = f"{ctx.tr('top.status')}: {text}"
    with chip:
        with ui.element("span").classes(f"eng-badge is-{state}"):
            ui.element("span").classes("eng-dot")
            ui.label(text).classes("eng-label")
        with ui.menu().classes("eng-menu q-pa-sm"), ui.column().classes("gap-2 q-pa-xs"):
            ui.label(ctx.tr("top.status")).classes("eng-label eng-muted")
            for entry in servers:
                dot = {"connected": "ok", "error": "error"}.get(entry.state.value, "idle")
                with clickable(
                    ui.element("span").classes(f"eng-badge is-{dot} cursor-pointer").mark(f"top-server-{entry.name}"),
                    go(f"/connectors/{entry.name}"),
                ):
                    ui.element("span").classes("eng-dot")
                    ui.label(entry.program or entry.name).classes("eng-label")
            roles = gw.decisions()
            assigned = sum(1 for p in (roles.decision_provider, roles.llm_provider) if p)
            with clickable(ui.element("span").classes("cursor-pointer"), go("/decisions")):
                badge(ctx.tr("top.roles", n=assigned), "info" if assigned else "idle").mark("top-roles")
            if gw.capabilities().check_all_servers:
                check = button(ctx.tr("top.check"), kind="ghost", icon="network_check", small=True).mark("top-check")

                async def run_check() -> None:
                    await act_busy(ctx, check, gw.check_servers, refresh)

                check.on_click(run_check)


def _link_banner(ctx: UiContext, refresh: Callable[[], object]) -> None:
    """When the harness cannot be reached, or the engineer works offline, say so above every screen."""
    gw = ctx.gateway
    link = gw.connection()
    if link.state is LinkState.DISCONNECTED:
        with note(ctx.tr("link.lost", detail=link.detail), kind="error").classes("q-mb-md").mark("link-lost"):
            ui.space()

            def again() -> None:
                if gw.reconnect().state is LinkState.CONNECTED:
                    ui.notify(ctx.tr("link.back"), type="positive")
                else:
                    ui.notify(ctx.tr("link.still_lost"), type="warning")
                refresh()

            button(ctx.tr("link.retry"), kind="primary", small=True, icon="refresh", on_click=again).mark("link-retry")
    if link.offline:
        with note(ctx.tr("link.offline"), kind="warn").classes("q-mb-md").mark("link-offline"):
            ui.space()
            button(
                ctx.tr("link.go_online"),
                kind="secondary",
                small=True,
                on_click=lambda: act(ctx, lambda: gw.set_offline(False), refresh),
            ).mark("link-online")


def build_root(ctx: UiContext) -> Callable[[], None]:
    """The single page: start-side bar around client-side routed screens."""
    applog.install()
    nicegui_app.add_static_files(STATIC_URL, STATIC_DIR)  # the bundled fonts
    serve_previews(ctx)  # drawing bytes for the viewer, sandboxed; resolved per request, so a /start switch applies

    def root() -> None:
        ui.add_head_html(f'<link rel="stylesheet" href="{theme.FONTS_URL}">')
        ui.add_head_html(NOTIFY_SCRIPT)
        ui.add_head_html(VIEWER_SCRIPT)
        ui.add_css(theme.css())
        ui.colors(**theme.brand_colors())
        ui.dark_mode(ctx.dark)
        ui.query("body").props(f"dir={direction(ctx.lang)}")
        # Quasar's own direction follows the language pack loaded for the launch language, so switching the
        # interface language in Settings would translate every word but leave the layout mirrored. Setting
        # Quasar's lang here (queued for the connected client, after mount) mirrors layout and text together.
        ui.run_javascript(
            "if (window.Quasar) { Quasar.lang.set({"
            f"rtl: {str(ctx.lang == 'ar').lower()}, isoName: '{'ar' if ctx.lang == 'ar' else 'en-US'}'"
            "}); }"
        )
        router = ui.context.client.sub_pages_router
        ctx.current_path = router.current_path

        side_read: dict[str, Sequence[RunSummary]] = {}  # the runs as last read off the event loop

        @ui.refreshable
        def sidebar() -> None:
            if ctx.start_pending:  # the first screen is the folder picker alone: no runs, projects or names yet
                return
            read = side_read.get("runs")
            if read is None:  # the first draw: at once, without the runs' states; they follow, read off the loop
                side_refresh()
            with ui.column().classes("w-full h-full no-wrap gap-0 q-pa-md"):
                _sidebar(ctx, router.current_path, () if read is None else read)

        side_client = ui.context.client

        async def side_redraw() -> None:
            """The runs read off the event loop (every run's journal: seconds on a busy machine), then drawn."""
            try:
                read = await run.io_bound(ctx.gateway.runs)
            except Exception as exc:  # the side bar lists the conversations without their runs' states
                _log.warning("the side bar could not read the runs: %r", exc)
                read = ()
            if side_client.is_deleted or read is None:  # the window closed, or the app is shutting down
                return
            side_read["runs"] = read
            with side_client:
                sidebar.refresh()

        def side_refresh() -> None:
            background_tasks.create(side_redraw(), name="side bar")

        with (
            ui.left_drawer(value=not ctx.start_pending, fixed=True, bordered=False)
            .props("width=272 behavior=desktop")  # the start side: Quasar mirrors it to the right in Arabic
            .classes("eng-side q-pa-none") as drawer
        ):
            sidebar()

        def follow(_path: str) -> None:
            if not ctx.start_pending and not drawer.value:
                drawer.set_value(True)  # a project folder was chosen on the first screen: the side bar appears
            sidebar.refresh()  # the active entry follows the page at once, with the runs as last read
            side_refresh()  # then the runs read again, off the event loop

        router.on_path_changed(follow)
        ctx.side_refresh = side_refresh

        notifier = Notifier(ctx, lambda: top_refresh())
        palette = Palette(ctx, lambda: top_refresh())
        top_read: dict[str, dict[str, object]] = {}

        @ui.refreshable
        def top() -> None:
            if ctx.start_pending:  # nothing above the folder picker on the very first start
                return
            values = top_read.pop("values", None)  # read off the event loop by `top_redraw`; the first draw reads
            view = ctx if values is None else ReadingContext(ctx, _Prefetched(ctx.gateway, values))
            _top_bar(view, top_refresh, notifier.unread, palette, drawer.toggle)
            if ctx.demo:  # inside the refreshable: choosing a workspace folder on /start drops the demo banner
                with ui.row().classes("eng-badge is-waiting q-mb-lg eng-demo-banner"):
                    ui.icon("science").classes("text-base")
                    ui.label(ctx.tr("demo.banner")).classes("eng-label")

        async def top_redraw() -> None:
            """The top bar's reads off the event loop (servers, roles, notices: seconds when busy), then drawn."""
            values = await run.io_bound(_read_top, ctx.gateway)
            if side_client.is_deleted or values is None:  # the window closed, or the app is shutting down
                return
            top_read["values"] = values
            with side_client:
                top.refresh()

        def top_refresh() -> None:
            background_tasks.create(top_redraw(), name="top bar")

        def follow_top(path: str) -> None:
            ctx.current_path = path
            notifier.poll_soon()  # a new notification shows on the next page, not only on the next timer tick
            top_refresh()

        router.on_path_changed(follow_top)
        ui.timer(5.0, notifier.poll)
        with ui.column().classes("eng-main w-full gap-0"):
            top()
            ui.sub_pages(ROUTES, data={"ctx": ctx}).classes("w-full")
        if ctx.open_on_work and not ctx.start_pending and router.current_path.split("?", 1)[0] == "/":
            ctx.open_on_work = False  # only the first window opens on the work; Home stays reachable
            target = work_to_open(ctx)
            if target:
                ui.navigate.to(target)

    return root


MODEL_FILE_TYPES = ("Model files (*.EDB;*.FDB;*.SDB;*.rvt;*.dxf)", "All files (*.*)")


async def native_file_picker() -> str | None:
    """The native window's open-file dialog; the chosen path, or None when the engineer closes it."""
    window = nicegui_app.native.main_window
    if window is None:
        return None
    chosen = await window.create_file_dialog(allow_multiple=False, file_types=MODEL_FILE_TYPES)
    return str(chosen[0]) if chosen else None


async def native_folder_picker() -> str | None:
    """The native window's folder dialog (for the first screen); the chosen folder, or None when it is closed.

    Mirrors `native_file_picker`, with pywebview's folder dialog instead of a file one. pywebview is imported
    here, inside the function, because this runs only in a native window, where it is installed.
    """
    window = nicegui_app.native.main_window
    if window is None:
        return None
    webview_module = importlib.import_module("webview")
    file_dialog = getattr(webview_module, "FileDialog", None)
    folder_type = getattr(file_dialog, "FOLDER", None) if file_dialog is not None else None
    if folder_type is None:
        folder_type = getattr(webview_module, "FOLDER_DIALOG", None)
    if folder_type is None:
        return None
    chosen = await window.create_file_dialog(dialog_type=folder_type, allow_multiple=False)
    return str(chosen[0]) if chosen else None


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="eng-ui", description="Eng-Agent desktop interface (demo data until linked)")
    parser.add_argument("--browser", action="store_true", help="open in the browser instead of a native window")
    parser.add_argument("--port", type=int, default=0, help="loopback port; 0 picks a free one")
    parser.add_argument("--lang", choices=LANGS, default="ar")
    parser.add_argument("--theme", choices=("dark", "light"), default="dark")
    parser.add_argument(
        "--gateway",
        choices=GATEWAYS,
        default=None,
        help="demo (the developer flag, in memory) or harness (the real one, over eng-harness); left out, the "
        "choice is automatic (the set or remembered project folder, else the first screen asks for a folder)",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> None:
    args = parse_args(argv)
    lang: Lang = args.lang
    registry = hosts.system_registry()
    environ = dict(os.environ)
    # The app's own data folder made explicit, so every gateway the app builds finds its one configuration
    # there (`harness.toml` in it, named by ENG_HARNESS_CONFIG) and its known-projects list.
    environ.setdefault("ENG_UI_HOME", str(project_folders.app_data_folder(environ)))
    plan = choose_start(args.gateway, environ)  # automatic when --gateway is left out (the double-click way)
    _log.info("start plan: %s (%s)", plan.gateway, plan.reason)
    start_environ = environ
    try:  # the program scan is real for the demo; it only reads
        if plan.gateway == "harness" and plan.workspace is not None:
            # The project folder is named in the environ the gateway is built with, not in the user's shell, and
            # the folder is remembered so the next start opens there too. The gateway turns the folder into its
            # `.eng` working folder and reads its configuration from the app's own file.
            start_environ = {
                **environ,
                "ENG_WORKSPACE": plan.workspace,
                "ENG_HARNESS_CONFIG": str(project_folders.app_harness_toml(environ)),
            }
            gateway = select_gateway("harness", scanner=lambda: hosts.scan(registry), environ=start_environ)
            try:
                project_folders.open_workspace_folder(environ, plan.workspace)
            except Exception as exc:  # remembering the folder must not stop the app opening in it
                _log.warning("could not remember the workspace folder %s: %s", plan.workspace, exc)
        else:  # demo, or ask: the DemoGateway behind the first screen (route /start) until the engineer chooses
            gateway = select_gateway("demo", scanner=lambda: hosts.scan(registry))
    except GatewayUnavailableError as exc:
        sys.stderr.write(f"eng-ui: {exc}\n")
        raise SystemExit(2) from None
    ctx = UiContext(
        gateway=gateway,
        lang=lang,
        demo=plan.gateway == "demo",  # only the developer flag; the first screen is not a demo
        dark=args.theme == "dark",
        environ=start_environ,
        start_pending=plan.gateway == "ask",
        open_on_work=plan.gateway != "ask",
        conversations_in_project=True,  # <project>/.eng/conversations.json, following the open project
    )
    token = new_token()
    nicegui_app.add_middleware(LaunchTokenMiddleware, token=token)
    native = not args.browser and importlib.util.find_spec("webview") is not None
    port = args.port or free_port()
    launch = f"/?launch={token}"
    if not native:
        # The browser opens on its own; the address is also printed in case it does not.
        sys.stdout.write(f"Eng-Agent: http://127.0.0.1:{port}{launch}\n")
        sys.stdout.flush()
    if native:  # the native window opens its own URL, so it must carry the launch token too
        nicegui_app.native.window_args["url"] = f"http://127.0.0.1:{port}{launch}"
        ctx.pick_file = native_file_picker
        ctx.pick_folder = native_folder_picker
    # NiceGUI has no Arabic words for its own "connection lost" box and falls back to English.
    _nicegui_words.setdefault(
        "ar",
        {
            "connection_lost": "انقطع الاتصال بالتطبيق.",
            "trying_to_reconnect": "نحاول الاتصال من جديد...",
            "message_too_long": "الرسالة طويلة جدًا",
            "message_too_long_body": "الرسالة أكبر من أن تُرسل دفعة واحدة.",
        },
    )
    ui.run(
        build_root(ctx),
        host="127.0.0.1",
        port=port,
        title="Eng-Agent",
        native=native,
        window_size=(1280, 800) if native else None,
        reload=False,
        show=launch,
        storage_secret=new_token(),
        language="ar" if lang == "ar" else "en-US",
    )


if __name__ in {"__main__", "__mp_main__"}:
    main()
