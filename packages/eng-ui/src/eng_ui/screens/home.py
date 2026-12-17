"""Home: when a run waits, what waits on the engineer first; when nothing waits, one calm New run panel."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path

from nicegui import ui

from eng_ui import project_folders
from eng_ui.context import UiContext
from eng_ui.gateway import GatewayError, RunSummary
from eng_ui.projects import FileKind, ProjectView
from eng_ui.screens._common import (
    ButtonKind,
    act,
    badge_column,
    button,
    card,
    details,
    go,
    mono,
    note,
    open_rows,
    page_header,
    project_title,
    run_title,
    section,
    stamp,
    state_badge,
    table,
    workflow_title,
)


def _browse(ctx: UiContext, target: ui.input) -> Callable[[], object]:
    async def browse() -> None:
        if ctx.pick_file is None:
            return
        chosen = await ctx.pick_file()
        if chosen:
            target.value = chosen

    return browse


def _new_run_card(ctx: UiContext, active: ProjectView | None) -> None:
    """The calm centre when nothing waits: the workflow picker and the model file (as in run setup's first steps),
    and the one primary button that carries both choices into run setup."""
    gw = ctx.gateway
    flows = {w.workflow_id: w for w in gw.workflows()}
    first = ctx.next_workflow if ctx.next_workflow in flows else next(iter(flows), "")
    with card(raised=True).classes("max-w-3xl gap-4 q-mb-md").mark("home-new-run"):
        ui.label(ctx.tr("nav.new_run")).classes("eng-h2")
        ui.label(ctx.tr("home.nothing_pending")).classes("eng-small eng-muted")
        workflow = (
            ui.select(
                {k: workflow_title(ctx, w) for k, w in flows.items()},
                label=ctx.tr("setup.workflow"),
                value=first or None,
            )
            .props("outlined")
            .classes("w-full")
            .mark("home-workflow")
        )
        with ui.row().classes("w-full items-start no-wrap gap-2"):
            model = ui.input(ctx.tr("setup.model")).props("outlined").classes("col eng-mono-input").mark("home-model")
            if ctx.pick_file is not None:
                button(ctx.tr("setup.browse"), kind="secondary", icon="folder_open", on_click=_browse(ctx, model)).mark(
                    "home-browse"
                )
        model_files = (
            [f for f in active.files if f.kind in (FileKind.MODEL, FileKind.CONNECTION) and f.size is not None]
            if active is not None
            else []
        )
        if model_files:
            with ui.row().classes("items-center gap-2").mark("home-model-files"):
                ui.label(ctx.tr("setup.from_project")).classes("eng-small eng-muted")
                for f in model_files:

                    def choose(path: str = f.path) -> None:
                        model.value = path

                    button(f.name, kind="secondary", small=True, on_click=choose).mark(f"home-model-file-{f.name}")
        ui.label(ctx.tr("setup.model_hint")).classes("eng-small eng-subtle")

        def continue_setup() -> None:
            ctx.next_workflow = str(workflow.value or "")
            ctx.next_model = str(model.value or "")
            ui.navigate.to("/runs/new")

        button(ctx.tr("home.continue"), kind="primary", icon="arrow_forward", on_click=continue_setup).classes(
            "eng-flip"
        ).mark("home-continue")


def workspace_fallback(ctx: UiContext) -> None:
    """One plain line when this project's runs are kept in the app's data folder (the harness refused its
    ``.eng`` folder as a workspace), naming the harness's reason."""
    reason = ctx.gateway.workspace_fallback_reason()
    if reason:
        note(ctx.tr("home.workspace_fallback", reason=reason), kind="warn").mark("home-workspace-fallback")


def import_card(ctx: UiContext, active: ProjectView | None, *, quiet: bool = False) -> None:
    """The one-time offer to import an existing ``harness.toml`` into the app's own configuration.

    Shown only on the harness gateway with the app's data folder named in the environ, while that file holds
    no servers and no providers and the source has not been answered before (see `project_folders`).
    """
    if ctx.demo or "ENG_UI_HOME" not in ctx.effective_environ:
        return
    environ = ctx.effective_environ

    @ui.refreshable
    def import_card() -> None:
        source = project_folders.pending_import(environ, active.folder if active is not None else None)
        if source is None:
            return
        if quiet:  # in the conversation: one quiet line, the path behind Details
            _import_line(ctx, environ, source, import_card.refresh)
            return
        with card(raised=True).classes("q-mb-md").mark("home-import-card"):
            ui.label(ctx.tr("home.import_title", folder=source.parent)).classes("eng-h2")
            ui.label(ctx.tr("home.import_body", source=source)).classes("eng-small eng-muted")
            with ui.row().classes("gap-2"):
                button(
                    ctx.tr("home.import"),
                    kind="primary",
                    icon="input",
                    on_click=lambda: act(
                        ctx, lambda: project_folders.import_harness_toml(environ, source), import_card.refresh
                    ),
                ).mark("home-import")
                button(
                    ctx.tr("home.import_not_now"),
                    kind="secondary",
                    on_click=lambda: act(
                        ctx,
                        lambda: project_folders.dismiss_harness_import(environ, source),
                        import_card.refresh,
                    ),
                ).mark("home-import-dismiss")

    import_card()


def _guide(ctx: UiContext) -> None:
    with (
        card(raised=True).classes("q-mb-md").mark("home-guide"),
        ui.row().classes("w-full items-center no-wrap gap-3"),
    ):
        ui.icon("flag").classes("is-info text-2xl")
        with ui.column().classes("gap-1 col"):
            ui.label(ctx.tr("welcome.title")).classes("eng-h2")
            ui.label(ctx.tr("home.guide")).classes("eng-small eng-muted")
        button(ctx.tr("home.open_guide"), kind="secondary", on_click=go("/welcome")).mark("open-guide")


def _project_banner(ctx: UiContext, active: ProjectView | None) -> None:
    if active is None:
        with (
            card(raised=True).classes("q-mb-md").mark("home-no-project"),
            ui.row().classes("w-full items-center no-wrap gap-3"),
        ):
            ui.icon("folder_off").classes("is-waiting text-2xl")
            ui.label(ctx.tr("home.no_project")).classes("eng-body col")
            button(ctx.tr("projects.new"), kind="secondary", on_click=go("/projects/new")).mark("home-new-project")
    else:
        with ui.row().classes("w-full items-center no-wrap gap-2 q-mb-md").mark("home-project"):
            ui.icon("folder_special").classes("eng-muted")
            ui.label(ctx.tr("home.in_project", name=project_title(active))).classes("eng-body")
            button(ctx.tr("projects.files"), kind="ghost", small=True, on_click=go(f"/projects/{active.project_id}"))


def _interrupted(ctx: UiContext, stopped: list[RunSummary]) -> None:
    with card(raised=True).classes("q-mb-md").mark("home-interrupted"):
        with ui.row().classes("w-full items-center no-wrap gap-3"):
            ui.icon("restart_alt").classes("is-waiting text-2xl")
            with ui.column().classes("gap-1 col"):
                ui.label(ctx.tr("home.interrupted", n=len(stopped))).classes("eng-h2")
                ui.label(ctx.tr("home.interrupted_hint")).classes("eng-small eng-muted")
        for r in stopped:
            with ui.row().classes("w-full items-center no-wrap gap-2"):
                ui.label(run_title(ctx, r)).classes("eng-body col ellipsis")
                button(ctx.tr("home.recover"), kind="secondary", small=True, on_click=go(f"/runs/{r.run_id}")).mark(
                    f"recover-{r.run_id}"
                )


def _pending(ctx: UiContext, waiting: list[RunSummary]) -> None:
    """The waiting cards: the first thing that answers one is the screen's one primary button, the rest secondary."""
    gw = ctx.gateway
    primary_left = [True]

    def next_kind() -> ButtonKind:
        if primary_left[0]:
            primary_left[0] = False
            return "primary"
        return "secondary"

    section(ctx.tr("home.pending"))
    with ui.grid(columns="repeat(auto-fill, minmax(320px, 1fr))").classes("w-full gap-4"):
        for r in waiting:
            detail = gw.run(r.run_id)
            with card().classes("eng-pending-card"):
                with ui.row().classes("w-full items-start justify-between no-wrap"):
                    with ui.column().classes("gap-1"):
                        ui.label(run_title(ctx, r)).classes("eng-h2")
                        ui.label(r.model_file).classes("eng-mono eng-muted")
                    state_badge(ctx, r.state.value)
                ui.label(ctx.tr("home.pending_count", n=r.pending)).classes("eng-small eng-muted")
                for request_id in detail.inputs if detail else ():
                    asked = gw.input_request(request_id)
                    if asked is not None:
                        with ui.row().classes("items-center gap-2 no-wrap").mark(f"home-ask-{request_id}"):
                            ui.icon("help").classes("eng-accent")
                            ui.label(asked.title).classes("eng-body ellipsis")
                with ui.row().classes("gap-2"):
                    if detail:
                        for request_id in detail.approvals:
                            button(
                                ctx.tr("run.open_approval"),
                                kind=next_kind(),
                                small=True,
                                on_click=go(f"/approvals/{request_id}"),
                            )
                        for request_id in detail.inputs:
                            button(
                                ctx.tr("run.open_input"),
                                kind=next_kind(),
                                small=True,
                                on_click=go(f"/inputs/{request_id}"),
                            )
                        if detail.awaiting_sign_off:
                            button(
                                ctx.tr("run.sign_off"),
                                kind=next_kind(),
                                small=True,
                                on_click=go(f"/runs/{r.run_id}/sign-off"),
                            )
                    button(
                        ctx.tr("run.title"),
                        kind="ghost",
                        small=True,
                        on_click=go(f"/runs/{r.run_id}"),
                    )


def _runs_strip(ctx: UiContext, runs: list[RunSummary]) -> None:
    """The runs table, only when there are runs to show."""
    if not runs:
        return
    section(ctx.tr("home.runs"))
    rows: list[dict[str, object]] = [
        {
            "run_id": r.run_id,
            "title": run_title(ctx, r),
            "state": ctx.tr(f"state.{r.state.value}"),
            "state_key": r.state.value,
            "started": stamp(r.started_at),
            "model": r.model_file,
        }
        for r in runs
    ]
    grid = table(
        [
            ("title", ctx.tr("col.run")),
            ("state", ctx.tr("col.state")),
            ("started", ctx.tr("col.started")),
            ("model", ctx.tr("col.model")),
        ],
        rows,
        row_key="run_id",
        mono_columns=("started", "model"),
        clickable=True,
    ).mark("home-runs")
    badge_column(grid, "state")
    open_rows(grid, "title", lambda row: ui.navigate.to(f"/runs/{row['run_id']}"))


def _import_line(ctx: UiContext, environ: Mapping[str, str], source: Path, refresh: Callable[[], object]) -> None:
    with ui.column().classes("w-full gap-1 items-center").mark("home-import-card"):
        with ui.row().classes("items-center gap-2 eng-small eng-muted no-wrap"):
            ui.icon("input").classes("eng-muted")
            ui.label(ctx.tr("home.import_quiet"))
            button(
                ctx.tr("home.import"),
                kind="ghost",
                small=True,
                on_click=lambda: act(ctx, lambda: project_folders.import_harness_toml(environ, source), refresh),
            ).mark("home-import")
            button(
                ctx.tr("home.import_not_now"),
                kind="ghost",
                small=True,
                on_click=lambda: act(ctx, lambda: project_folders.dismiss_harness_import(environ, source), refresh),
            ).mark("home-import-dismiss")
        with details(ctx):
            mono(str(source), muted=True).classes("eng-small")


def project_notes(ctx: UiContext, *, quiet: bool = False) -> None:
    """The project's one-line workspace fallback and its one-time import offer, for the first surface (the
    conversation) as well as Home; a refused read draws nothing here, so the page below still draws."""
    try:
        active = ctx.gateway.active_project()
    except GatewayError:
        return
    workspace_fallback(ctx)
    import_card(ctx, active, quiet=quiet)


def home(ctx: UiContext) -> None:
    gw = ctx.gateway
    runs = list(gw.runs())
    page_header(ctx.tr("nav.home"), ctx.tr("home.subtitle"))

    if not gw.setup_state().done:
        _guide(ctx)

    active = gw.active_project()
    _project_banner(ctx, active)
    workspace_fallback(ctx)
    import_card(ctx, active)

    waiting = [r for r in runs if r.pending]
    stopped = [r for r in runs if (d := gw.run(r.run_id)) is not None and d.reconcile]
    if waiting:
        if stopped:
            _interrupted(ctx, stopped)
        _pending(ctx, waiting)
    else:
        _new_run_card(ctx, active)
        if stopped:
            _interrupted(ctx, stopped)
    _runs_strip(ctx, runs)
