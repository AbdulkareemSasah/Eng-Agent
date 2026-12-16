"""Entry point: ``eng-ui`` opens the interface in a native window (pywebview over WebView2) or, without it, in the
browser on 127.0.0.1. Until linking it runs on ``DemoGateway``."""

from __future__ import annotations

import argparse
import importlib.util
import socket
import sys
from collections.abc import Callable, Sequence

from nicegui import app as nicegui_app
from nicegui import ui

from eng_ui import theme
from eng_ui.context import UiContext
from eng_ui.demo import DemoGateway
from eng_ui.i18n import LANGS, Lang, direction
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
    ("nav.new_run", "/runs/new", "play_arrow"),
    ("nav.audit", "/audit", "history"),
    ("nav.settings", "/settings", "settings"),
)


def build_root(ctx: UiContext) -> Callable[[], None]:
    """The single page: shell (header, navigation drawer) around client-side routed screens."""

    def root() -> None:
        ui.add_css(theme.css())
        ui.colors(**theme.brand_colors())
        dark = ui.dark_mode()
        ui.query("body").props(f"dir={direction(ctx.lang)}")
        with ui.header().classes("items-center justify-between px-4"):
            ui.label(ctx.tr("app.title")).classes("eng-h2")
            with ui.row().classes("items-center gap-2"):
                ui.label(ctx.gateway.workspace()).classes("eng-mono eng-muted")
                ui.switch(ctx.tr("settings.dark")).bind_value(dark, "value")

                def switch_lang(value: object) -> None:
                    ctx.lang = value if value in LANGS else ctx.lang
                    ui.navigate.reload()

                ui.toggle({"ar": "ع", "en": "EN"}, value=ctx.lang, on_change=lambda e: switch_lang(e.value)).props(
                    "dense"
                )
        with ui.left_drawer(value=True).props("side=right" if ctx.lang == "ar" else "").classes("q-pa-sm"):
            for key, path, icon in _NAV:
                with (
                    ui.row()
                    .classes("items-center gap-2 cursor-pointer q-pa-xs")
                    .on("click", lambda p=path: ui.navigate.to(p))
                ):
                    ui.icon(icon)
                    ui.label(ctx.tr(key))
        if ctx.demo:
            ui.label(ctx.tr("demo.banner")).classes("w-full text-center q-pa-xs bg-warning text-black eng-label")
        with ui.column().classes("w-full q-pa-md"):
            ui.sub_pages(ROUTES, data={"ctx": ctx})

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
    args = parser.parse_args(argv)

    lang: Lang = args.lang
    ctx = UiContext(gateway=DemoGateway(), lang=lang, demo=True)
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
