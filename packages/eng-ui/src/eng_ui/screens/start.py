"""The first screen (route /start, lane 15): open the workspace folder, or open the demo data.

Shown first when the start plan is ``ask`` (``eng_ui.launch.choose_start``): the app runs on ``DemoGateway`` behind
this screen until the engineer chooses. Opening a folder builds the real gateway over it (``ENG_WORKSPACE`` in the
environ passed to ``select_gateway``, never the user's shell), records the folder in ``projects.json`` so it opens
there next time, and goes Home. A folder without ``harness.toml`` is refused in words on this screen; the app
never creates or writes ``harness.toml``.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from nicegui import ui

from eng_ui import hosts, project_folders
from eng_ui.context import UiContext
from eng_ui.demo import DemoGateway
from eng_ui.gateway import GatewayError, HarnessGateway
from eng_ui.gateways import GatewayUnavailableError, select_gateway
from eng_ui.launch import has_harness_toml
from eng_ui.screens._common import button, card, note, page_header


def _browse(ctx: UiContext, target: ui.input) -> Callable[[], object]:
    async def browse() -> None:
        if ctx.pick_folder is None:
            return
        picked = await ctx.pick_folder()
        if picked:
            target.value = picked

    return browse


def _harness_gateway(ctx: UiContext, folder: str) -> HarnessGateway:
    """The real gateway for `folder`, over an environ that names it (the process environ is not relied on)."""
    environ = {**ctx.effective_environ, "ENG_WORKSPACE": folder}
    registry = hosts.system_registry()
    return select_gateway("harness", scanner=lambda: hosts.scan(registry), environ=environ)


def start(ctx: UiContext) -> None:
    """Ask for the workspace folder (مجلد العمل) or for the demo data (البيانات التجريبية), once, at the door."""
    message: dict[str, str] = {"text": ""}
    suggested = ctx.effective_environ.get("ENG_WORKSPACE", "")

    @ui.refreshable
    def body() -> None:
        page_header(ctx.tr("start.title"), ctx.tr("start.subtitle"))
        with card().classes("max-w-3xl gap-4").mark("start-screen"):
            with ui.row().classes("w-full items-start gap-2 no-wrap"):
                folder = (
                    ui.input(ctx.tr("start.folder"), value=suggested, placeholder=r"C:\…")
                    .props("outlined")
                    .classes("col eng-mono-input")
                    .mark("start-folder")
                )
                if ctx.pick_folder is not None:
                    button(
                        ctx.tr("start.browse"), kind="secondary", icon="folder_open", on_click=_browse(ctx, folder)
                    ).mark("start-browse")

            def open_folder() -> None:
                entered = str(folder.value or "").strip().strip('"')
                if not entered:
                    message["text"] = ctx.tr("start.no_folder")
                    body.refresh()
                    return
                path = Path(entered)
                if not path.is_dir():
                    message["text"] = ctx.tr("start.missing", folder=entered)
                    body.refresh()
                    return
                absolute = str(path.resolve())
                if not has_harness_toml(absolute):
                    message["text"] = ctx.tr("start.no_harness", folder=absolute)
                    body.refresh()
                    return
                try:
                    gateway = _harness_gateway(ctx, absolute)
                except GatewayUnavailableError as exc:
                    message["text"] = ctx.tr("start.harness_unavailable", detail=str(exc))
                    body.refresh()
                    return
                except GatewayError as exc:
                    message["text"] = ctx.tr("start.failed", folder=absolute, detail=str(exc))
                    body.refresh()
                    return
                try:
                    project_folders.open_workspace_folder(ctx.effective_environ, absolute)
                except GatewayError as exc:
                    message["text"] = ctx.tr("start.failed", folder=absolute, detail=str(exc))
                    body.refresh()
                    return
                ctx.gateway = gateway
                ctx.demo = False
                ctx.start_pending = False
                ctx.served.clear()
                ctx.environ = {**ctx.effective_environ, "ENG_WORKSPACE": absolute}
                ui.navigate.to("/")

            def open_demo() -> None:
                if not isinstance(ctx.gateway, DemoGateway):
                    ctx.gateway = select_gateway("demo")
                ctx.demo = True
                ctx.start_pending = False
                ctx.served.clear()
                ui.navigate.to("/")

            if message["text"]:
                note(message["text"], kind="warn").mark("start-message")
            with ui.row().classes("gap-2"):
                button(ctx.tr("start.open"), kind="primary", icon="folder_open", on_click=open_folder).mark(
                    "start-open"
                )
                button(ctx.tr("start.demo"), kind="secondary", icon="science", on_click=open_demo).mark("start-demo")
            ui.label(ctx.tr("start.demo_note")).classes("eng-small eng-subtle")

    body()
