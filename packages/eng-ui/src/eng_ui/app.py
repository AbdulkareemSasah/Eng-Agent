"""Entry point: ``eng-ui`` opens the interface in a native window (pywebview over WebView2) or, without it, in the
browser on 127.0.0.1. Until linking it runs on ``DemoGateway``."""

from __future__ import annotations

import argparse
import importlib.util
import socket
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from nicegui import app as nicegui_app
from nicegui import ui

from eng_ui import hosts, theme
from eng_ui.context import UiContext
from eng_ui.demo import DemoGateway
from eng_ui.i18n import LANGS, Lang, direction
from eng_ui.screens._common import act, badge, button, go
from eng_ui.screens.approval import approval, sign_off
from eng_ui.screens.audit import audit
from eng_ui.screens.connectors import connector, connector_new, connectors
from eng_ui.screens.decisions import decisions
from eng_ui.screens.home import home
from eng_ui.screens.input_request import input_request
from eng_ui.screens.notifications import SCRIPT as NOTIFY_SCRIPT
from eng_ui.screens.notifications import Notifier, notifications
from eng_ui.screens.previews import SCRIPT as VIEWER_SCRIPT
from eng_ui.screens.previews import preview_page, results, serve_previews
from eng_ui.screens.programs import programs
from eng_ui.screens.providers import provider, provider_new, providers
from eng_ui.screens.run_engineering import calc_note_page
from eng_ui.screens.run_setup import run_setup
from eng_ui.screens.run_view import run_view
from eng_ui.screens.settings import settings
from eng_ui.screens.skills import skill_new, skill_page, skills_page
from eng_ui.screens.system import doctor, profile, welcome, workflows
from eng_ui.screens.usage import usage_page
from eng_ui.security import LaunchTokenMiddleware, new_token

ROUTES: dict[str, Callable[..., None]] = {
    "/": home,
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
}

_NAV = (  # (group label, items)
    (
        "nav.work",
        (
            ("nav.home", "/", "home"),
            ("results.title", "/results", "photo_library"),
            ("workflows.title", "/workflows", "account_tree"),
            ("nav.audit", "/audit", "history"),
            ("usage.title", "/usage", "payments"),
        ),
    ),
    (
        "nav.setup",
        (
            ("connectors.title", "/connectors", "dns"),
            ("programs.title", "/programs", "apps"),
            ("providers.title", "/providers", "hub"),
            ("decisions.title", "/decisions", "alt_route"),
            ("skills.title", "/skills", "school"),
            ("nav.settings", "/settings", "tune"),
        ),
    ),
)
STATIC_URL = "/eng-static"
STATIC_DIR = Path(__file__).parent / "static"


def _active(path: str, current: str) -> bool:
    current = current.split("?", 1)[0]
    return current == "/" if path == "/" else current.startswith(path)


def _sidebar(ctx: UiContext, current: str, dark: ui.dark_mode) -> None:
    """Start-side bar: brand, the one primary action, navigation, what waits on the engineer, servers, footer."""
    gw = ctx.gateway
    with ui.row().classes("items-center no-wrap gap-2 q-mb-md"):
        ui.label("E").classes("eng-brand-mark eng-h2")
        with ui.column().classes("gap-0"):
            ui.label(ctx.tr("app.brand")).classes("eng-h2")
            ui.label(ctx.tr("app.title")).classes("eng-small eng-muted")
    button(ctx.tr("nav.new_run"), kind="primary", icon="add", on_click=go("/runs/new")).classes("w-full eng-new-run")
    for group, items in _NAV:
        ui.label(ctx.tr(group)).classes("eng-label eng-section")
        with ui.column().classes("w-full gap-1"):
            for key, path, icon in items:
                with (
                    ui.element("div")
                    .classes("eng-nav" + (" is-active" if _active(path, current) else ""))
                    .mark(f"nav-{path}")
                    .on("click", go(path))
                ):
                    ui.icon(icon)
                    ui.label(ctx.tr(key)).classes("eng-body")

    ui.label(ctx.tr("home.pending")).classes("eng-label eng-section")
    waiting = [r for r in gw.runs() if r.pending]
    if not waiting:
        ui.label(ctx.tr("side.none_waiting")).classes("eng-small eng-subtle q-px-sm")
    for r in waiting:
        path = f"/runs/{r.run_id}"
        with (
            ui.column()
            .classes("eng-session w-full gap-1" + (" is-active" if _active(path, current) else ""))
            .mark(f"session-{r.run_id}")
            .on("click", go(path))
        ):
            ui.label(r.title).classes("eng-body ellipsis")
            with ui.row().classes("items-center gap-2"):
                ui.element("span").classes("eng-dot is-waiting")
                ui.label(ctx.tr("home.pending_count", n=r.pending)).classes("eng-small eng-muted")

    ui.space()
    ui.element("div").classes("eng-rule w-full")
    with ui.row().classes("w-full items-center justify-between no-wrap"):
        ui.switch(ctx.tr("settings.dark")).bind_value(dark, "value").bind_value(ctx, "dark").props("dense")

        def switch_lang(value: object) -> None:
            ctx.lang = value if value in LANGS else ctx.lang
            ui.navigate.reload()

        ui.toggle({"ar": "ع", "en": "EN"}, value=ctx.lang, on_change=lambda e: switch_lang(e.value)).props(
            "dense no-caps unelevated toggle-color=none"
        ).classes("eng-seg")
    with (
        ui.row()
        .classes("eng-nav w-full items-center no-wrap q-mt-sm" + (" is-active" if _active("/profile", current) else ""))
        .mark("nav-/profile")
        .on("click", go("/profile"))
    ):
        ui.icon("badge")
        ui.label(gw.profile().name or ctx.tr("profile.unset")).classes("eng-body ellipsis col")
        if ctx.demo:
            badge(ctx.tr("demo.pill"), "waiting").tooltip(ctx.tr("demo.banner"))


def _top_bar(ctx: UiContext, refresh: Callable[[], object], unread: int) -> None:
    """The active workspace and the state of every program's server and of the model roles (doc 14 section 2)."""
    gw = ctx.gateway
    with ui.row().classes("eng-topbar w-full items-center no-wrap gap-3 q-mb-lg").mark("top-bar"):
        ui.icon("folder").classes("eng-muted")
        ui.label(gw.workspace()).classes("eng-mono eng-muted ellipsis").mark("top-workspace")
        ui.space()
        for entry in gw.servers():
            if not entry.enabled:
                continue
            state = {"connected": "ok", "error": "error"}.get(entry.state.value, "idle")
            with (
                ui.element("span")
                .classes(f"eng-badge is-{state} cursor-pointer")
                .mark(f"top-server-{entry.name}")
                .on("click", go(f"/connectors/{entry.name}"))
            ):
                ui.element("span").classes("eng-dot")
                ui.label(entry.program or entry.name).classes("eng-label")
        roles = gw.decisions()
        assigned = sum(1 for p in (roles.decision_provider, roles.llm_provider) if p)
        badge(ctx.tr("top.roles", n=assigned), "info" if assigned else "idle").mark("top-roles")
        with (
            ui.button(icon="notifications" if unread else "notifications_none", on_click=go("/notifications"))
            .props("flat round dense")
            .classes("eng-muted")
            .tooltip(ctx.tr("top.notices"))
            .mark("top-bell")
        ):
            if unread:
                ui.badge(str(unread), color="negative").props("floating").mark("top-unread")

        def check() -> None:
            act(ctx, gw.check_servers, refresh)

        button(ctx.tr("top.check"), kind="ghost", icon="network_check", small=True, on_click=check).mark("top-check")


def build_root(ctx: UiContext) -> Callable[[], None]:
    """The single page: start-side bar around client-side routed screens."""
    nicegui_app.add_static_files(STATIC_URL, STATIC_DIR)  # the bundled fonts
    serve_previews(ctx.gateway)  # drawing bytes for the viewer, sandboxed

    def root() -> None:
        ui.add_head_html(f'<link rel="stylesheet" href="{theme.FONTS_URL}">')
        ui.add_head_html(NOTIFY_SCRIPT)
        ui.add_head_html(VIEWER_SCRIPT)
        ui.add_css(theme.css())
        ui.colors(**theme.brand_colors())
        dark = ui.dark_mode(ctx.dark)
        ui.query("body").props(f"dir={direction(ctx.lang)}")
        router = ui.context.client.sub_pages_router

        @ui.refreshable
        def sidebar() -> None:
            with ui.column().classes("w-full h-full no-wrap gap-0 q-pa-md"):
                _sidebar(ctx, router.current_path, dark)

        with (
            ui.left_drawer(value=True, fixed=True, bordered=False)
            .props(("side=right " if ctx.lang == "ar" else "") + "width=272 behavior=desktop")
            .classes("eng-side q-pa-none")
        ):
            sidebar()

        def follow(_path: str) -> None:
            sidebar.refresh()

        router.on_path_changed(follow)

        notifier = Notifier(ctx, lambda: top.refresh())

        @ui.refreshable
        def top() -> None:
            _top_bar(ctx, top.refresh, notifier.unread)

        def follow_top(_path: str) -> None:
            notifier.poll()  # a new notification shows on the next page, not only on the next timer tick
            top.refresh()

        router.on_path_changed(follow_top)
        ui.timer(5.0, notifier.poll)
        with ui.column().classes("eng-main w-full gap-0"):
            top()
            if ctx.demo:
                with ui.row().classes("eng-badge is-waiting q-mb-lg eng-demo-banner"):
                    ui.icon("science").classes("text-base")
                    ui.label(ctx.tr("demo.banner")).classes("eng-label")
            ui.sub_pages(ROUTES, data={"ctx": ctx}).classes("w-full")

    return root


MODEL_FILE_TYPES = ("Model files (*.EDB;*.FDB;*.SDB;*.rvt;*.dxf)", "All files (*.*)")


async def native_file_picker() -> str | None:
    """The native window's open-file dialog; the chosen path, or None when the engineer closes it."""
    window = nicegui_app.native.main_window
    if window is None:
        return None
    chosen = await window.create_file_dialog(allow_multiple=False, file_types=MODEL_FILE_TYPES)
    return str(chosen[0]) if chosen else None


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="eng-ui", description="Eng-Agent desktop interface (demo data until linked)")
    parser.add_argument("--browser", action="store_true", help="open in the browser instead of a native window")
    parser.add_argument("--port", type=int, default=0, help="loopback port; 0 picks a free one")
    parser.add_argument("--lang", choices=LANGS, default="ar")
    parser.add_argument("--theme", choices=("dark", "light"), default="dark")
    args = parser.parse_args(argv)

    lang: Lang = args.lang
    registry = hosts.system_registry()
    gateway = DemoGateway(scanner=lambda: hosts.scan(registry))  # the program scan is real; it only reads
    ctx = UiContext(gateway=gateway, lang=lang, demo=True, dark=args.theme == "dark")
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
