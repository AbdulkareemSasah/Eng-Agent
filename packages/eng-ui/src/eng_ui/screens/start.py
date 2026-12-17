"""The first screen (route /start, lane 15): choose any folder as the project folder.

Shown first when the start plan is ``ask`` (``eng_ui.launch.choose_start``): the app runs on ``DemoGateway``
behind this screen until the engineer chooses, but no demo choice is offered here. Opening a folder builds the
real gateway over it (``ENG_WORKSPACE`` in the environ passed to ``select_gateway``, never the user's shell;
the gateway turns the folder into its ``.eng`` working folder and points ``ENG_HARNESS_CONFIG`` at the app's
own file), records the folder in ``projects.json`` so it opens there next time, and goes Home. Any existing
folder opens as a project; nothing is needed in it beforehand and nothing is written into it by opening.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from nicegui import run, ui

from eng_ui import hosts, project_folders
from eng_ui.context import UiContext
from eng_ui.gateway import GatewayError, HarnessGateway
from eng_ui.gateways import GatewayUnavailableError, select_gateway
from eng_ui.screens._common import button, card, note, page_header


def _browse(ctx: UiContext, target: ui.input) -> Callable[[], object]:
    async def browse() -> None:
        if ctx.pick_folder is None:
            return
        picked = await ctx.pick_folder()
        if picked:
            target.value = picked

    return browse


def _gateway_environ(ctx: UiContext, folder: str) -> dict[str, str]:
    """The environ for a gateway built from this screen: the folder, and the app's own data folder made explicit."""
    environ = dict(ctx.effective_environ)
    environ.setdefault("ENG_UI_HOME", str(project_folders.app_data_folder(environ)))
    environ["ENG_WORKSPACE"] = folder
    environ["ENG_HARNESS_CONFIG"] = str(project_folders.app_harness_toml(environ))
    return environ


def _harness_gateway(ctx: UiContext, folder: str) -> HarnessGateway:
    """The real gateway for `folder`, over an environ that names it (the process environ is not relied on)."""
    registry = hosts.system_registry()
    return select_gateway("harness", scanner=lambda: hosts.scan(registry), environ=_gateway_environ(ctx, folder))


def start(ctx: UiContext) -> None:
    """Ask for the project folder (مجلد المشروع), once, at the door: any folder opens as a project."""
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

            async def open_folder() -> None:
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
                try:  # building it scans the installed programs: off the page's loop, so the page stays connected
                    gateway = await run.io_bound(_harness_gateway, ctx, absolute)
                except GatewayUnavailableError as exc:
                    message["text"] = ctx.tr("start.harness_unavailable", detail=str(exc))
                    body.refresh()
                    return
                except GatewayError as exc:
                    message["text"] = ctx.tr("start.failed", folder=absolute, detail=str(exc))
                    body.refresh()
                    return
                if gateway is None:  # the app is closing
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
                ctx.environ = _gateway_environ(ctx, absolute)
                ui.navigate.to("/")

            if message["text"]:
                note(message["text"], kind="warn").mark("start-message")
            with ui.row().classes("gap-2"):
                button(ctx.tr("start.open"), kind="primary", icon="folder_open", on_click=open_folder).mark(
                    "start-open"
                )

    body()
