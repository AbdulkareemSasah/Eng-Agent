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

from eng_ui import theme
from eng_ui.context import UiContext
from eng_ui.demo import DemoGateway
from eng_ui.i18n import LANGS, Lang, direction
from eng_ui.screens._common import badge, button, go
from eng_ui.screens.approval import approval, sign_off
from eng_ui.screens.audit import audit
from eng_ui.screens.home import home
from eng_ui.screens.input_request import input_request
from eng_ui.screens.run_setup import run_setup
from eng_ui.screens.run_view import run_view
from eng_ui.screens.settings import settings
from eng_ui.security import LaunchTokenMiddleware, new_token

ROUTES: dict[str, Callable[..., None]] = {
    "/": home,
    "/runs/new": run_setup,
    "/runs/{run_id}": run_view,
    "/runs/{run_id}/sign-off": sign_off,
    "/approvals/{request_id}": approval,
    "/inputs/{request_id}": input_request,
    "/audit": audit,
    "/settings": settings,
}

_NAV = (
    ("nav.home", "/", "home"),
    ("nav.audit", "/audit", "history"),
    ("nav.settings", "/settings", "tune"),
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
    with ui.column().classes("w-full gap-1 q-mt-md"):
        for key, path, icon in _NAV:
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

    ui.label(ctx.tr("settings.servers")).classes("eng-label eng-section")
    with ui.column().classes("eng-inset w-full gap-2"):
        for server in gw.settings().servers:
            state, word = (
                ("idle", "settings.unchecked")
                if server.reachable is None
                else (("ok", "server.ok") if server.reachable else ("error", "server.error"))
            )
            with ui.row().classes("w-full items-center justify-between no-wrap"):
                ui.label(server.name).classes("eng-mono")
                with ui.row().classes(f"items-center gap-1 no-wrap is-{state}"):
                    ui.element("span").classes("eng-dot")
                    ui.label(ctx.tr(word)).classes("eng-small")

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
    with ui.row().classes("w-full items-center justify-between no-wrap q-mt-sm"):
        ui.label(gw.workspace()).classes("eng-mono eng-muted ellipsis")
        if ctx.demo:
            badge(ctx.tr("demo.pill"), "waiting").tooltip(ctx.tr("demo.banner"))


def build_root(ctx: UiContext) -> Callable[[], None]:
    """The single page: start-side bar around client-side routed screens."""
    nicegui_app.add_static_files(STATIC_URL, STATIC_DIR)  # the bundled fonts

    def root() -> None:
        ui.add_head_html(f'<link rel="stylesheet" href="{theme.FONTS_URL}">')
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
        with ui.column().classes("eng-main w-full gap-0"):
            if ctx.demo:
                with ui.row().classes("eng-badge is-waiting q-mb-lg eng-demo-banner"):
                    ui.icon("science").classes("text-base")
                    ui.label(ctx.tr("demo.banner")).classes("eng-label")
            ui.sub_pages(ROUTES, data={"ctx": ctx}).classes("w-full")

    return root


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
    ctx = UiContext(gateway=DemoGateway(), lang=lang, demo=True, dark=args.theme == "dark")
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
