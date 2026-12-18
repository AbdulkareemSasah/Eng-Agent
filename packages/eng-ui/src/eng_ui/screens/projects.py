"""Projects: the list (the open one first), a new project, and one project's files, runs and outputs.

A project is the folder the harness works in. Model and drawing files are linked where they are, or dropped onto the
page to be copied into the folder. A new run starts in the open project with one of its model files.
"""

from __future__ import annotations

from collections.abc import Callable

from nicegui import events, ui

from eng_ui.context import UiContext
from eng_ui.gateway import GatewayError
from eng_ui.projects import FileKind, ProjectFile, ProjectView, size_text
from eng_ui.screens._common import (
    act,
    badge,
    badge_column,
    button,
    card,
    clickable,
    confirm,
    details,
    empty,
    go,
    note,
    notify_error,
    notify_ok,
    open_rows,
    page_header,
    project_title,
    run_title,
    section,
    stamp,
    table,
)
from eng_ui.screens.memory import memory_section
from eng_ui.screens.previews import result_group, run_outputs

FILE_ICONS = {
    FileKind.MODEL: "view_in_ar",
    FileKind.DRAWING: "architecture",
    FileKind.CONNECTION: "hub",
    FileKind.DOCUMENT: "description",
    FileKind.DATA: "table_chart",
    FileKind.OTHER: "insert_drive_file",
}


def _browse(ctx: UiContext, target: ui.input) -> Callable[[], object]:
    async def browse() -> None:
        if ctx.pick_file is None:
            return
        picked = await ctx.pick_file()
        if picked:
            target.value = picked

    return browse


def open_and_go(ctx: UiContext, project_id: str, path: str) -> Callable[[], None]:
    def run() -> None:
        try:
            ctx.gateway.open_project(project_id)
        except GatewayError as exc:
            notify_error(str(exc))
            return
        ui.navigate.to(path)

    return run


def _project_card(ctx: UiContext, project: ProjectView) -> None:
    models = sum(1 for f in project.files if f.kind in (FileKind.MODEL, FileKind.CONNECTION))
    with clickable(
        card(raised=project.active).classes("eng-project-card cursor-pointer").mark(f"project-{project.project_id}"),
        go(f"/projects/{project.project_id}"),
    ):
        with ui.row().classes("w-full items-start justify-between no-wrap"):
            with ui.column().classes("gap-1 col"):
                ui.label(project_title(project)).classes("eng-h2")
            if project.active:
                badge(ctx.tr("projects.open_now"), "ok")
        ui.label(
            ctx.tr("projects.counts", files=models, runs=len(project.run_ids), outputs=len(project.outputs))
        ).classes("eng-small eng-muted")
        ui.label(ctx.tr("projects.opened", at=stamp(project.opened_at))).classes("eng-small eng-subtle")
        mine = [r for r in ctx.gateway.runs() if r.run_id in project.run_ids]
        if mine:
            last = max(mine, key=lambda r: r.started_at)
            with ui.row().classes("items-center gap-2").mark(f"project-last-run-{project.project_id}"):
                ui.label(ctx.tr("projects.last_run", title=run_title(ctx, last))).classes("eng-small")
                badge(ctx.tr(f"state.{last.state.value}"), last.state.value)
        if not project.active:
            button(
                ctx.tr("projects.open"),
                kind="secondary",
                small=True,
                icon="folder_open",
                on_click=open_and_go(ctx, project.project_id, f"/projects/{project.project_id}"),
            ).mark(f"project-open-{project.project_id}").on("click.stop", lambda: None)
        with details(ctx).mark(f"details-project-{project.project_id}").on("click.stop", lambda: None):
            ui.label(project.folder).classes("eng-mono eng-small eng-muted ellipsis")


def projects_page(ctx: UiContext) -> None:
    found = ctx.gateway.projects()
    with page_header(ctx.tr("projects.title"), ctx.tr("projects.subtitle")):
        button(ctx.tr("projects.new"), kind="primary", icon="create_new_folder", on_click=go("/projects/new")).mark(
            "projects-new"
        )
    if not found:
        empty(ctx.tr("projects.empty"), "folder_off")
        return
    with ui.grid(columns="repeat(auto-fill, minmax(320px, 1fr))").classes("w-full gap-4").mark("projects-list"):
        for project in found:
            _project_card(ctx, project)


def project_new(ctx: UiContext) -> None:
    page_header(ctx.tr("projects.new"), ctx.tr("projects.new_subtitle"), back=(ctx.tr("back"), "/projects"))
    with card().classes("max-w-3xl gap-4"):
        name = ui.input(ctx.tr("projects.name")).props("outlined").classes("w-full").mark("project-name")
        with ui.row().classes("w-full items-start gap-2 no-wrap"):
            folder = (
                ui.input(ctx.tr("projects.folder"), placeholder=r"C:\Projects\…")
                .props("outlined")
                .classes("col eng-mono-input")
                .mark("project-folder")
            )
            if ctx.pick_file is not None:
                button(ctx.tr("setup.browse"), kind="secondary", icon="folder_open", on_click=_browse(ctx, folder))
        ui.label(ctx.tr("projects.folder_hint")).classes("eng-small eng-subtle")

        def create() -> None:
            try:
                project_id = ctx.gateway.create_project(str(name.value or ""), str(folder.value or ""))
            except GatewayError as exc:
                notify_error(str(exc))
                return
            notify_ok(ctx)
            ui.navigate.to(f"/projects/{project_id}")

        with ui.row().classes("gap-2"):
            button(ctx.tr("projects.create"), kind="primary", icon="check", on_click=create).mark("project-create")
            button(ctx.tr("cancel"), kind="ghost", on_click=go("/projects"))


def _file_row(ctx: UiContext, project: ProjectView, item: ProjectFile, refresh: Callable[[], object]) -> None:
    with ui.row().classes("eng-row w-full items-center no-wrap gap-3").mark(f"file-{item.name}"):
        ui.icon(FILE_ICONS[item.kind]).classes("eng-muted text-xl")
        with ui.column().classes("gap-0 col"):
            ui.label(item.name).classes("eng-mono text-weight-bold ellipsis")
            with details(ctx).mark(f"details-file-{item.name}"):
                ui.label(item.path).classes("eng-mono eng-small eng-subtle ellipsis")
        badge(ctx.tr(f"filekind.{item.kind.value}"), "idle")
        if item.program:
            badge(item.program, "info")
        if item.missing:
            badge(ctx.tr("projects.missing"), "error")
        elif item.copied:
            badge(ctx.tr("projects.copied"), "idle")
        ui.label(size_text(item.size)).classes("eng-mono eng-small eng-muted w-20 text-right")
        ui.label(stamp(item.added_at)).classes("eng-mono eng-small eng-subtle")
        button(
            ctx.tr("projects.unlink"),
            kind="ghost",
            small=True,
            on_click=lambda: confirm(
                ctx,
                ctx.tr("projects.unlink_q", name=item.name),
                lambda: ctx.gateway.unlink_project_file(project.project_id, item.path),
                refresh,
            ),
        ).mark(f"unlink-{item.name}")


def project_page(ctx: UiContext, project_id: str) -> None:
    gw = ctx.gateway

    @ui.refreshable
    def body() -> None:
        project = gw.project(project_id)
        if project is None:
            page_header(ctx.tr("projects.title"), back=(ctx.tr("back"), "/projects"))
            empty(ctx.tr("projects.not_found"), "search_off")
            return
        with page_header(project_title(project), "", back=(ctx.tr("back"), "/projects")), ui.row().classes("gap-2"):
            if project.active:
                badge(ctx.tr("projects.open_now"), "ok").mark("project-active")
            else:
                button(
                    ctx.tr("projects.open"),
                    kind="secondary",
                    icon="folder_open",
                    on_click=lambda: act(ctx, lambda: gw.open_project(project_id), body.refresh),
                ).mark("project-activate")
                button(
                    ctx.tr("projects.forget"),
                    kind="danger",
                    icon="playlist_remove",
                    on_click=lambda: confirm(
                        ctx,
                        ctx.tr("projects.forget_q", name=project_title(project)),
                        lambda: gw.forget_project(project_id),
                        go("/projects"),
                    ),
                ).mark("project-forget")
            # the one primary action: the run setup opens with this project (its models offered first)
            button(
                ctx.tr("projects.new_run"),
                kind="primary",
                icon="add",
                on_click=open_and_go(ctx, project_id, "/runs/new"),
            ).mark("project-new-run")
        with details(ctx).mark(f"details-project-{project_id}"):
            ui.label(project.folder).classes("eng-mono eng-small eng-muted ellipsis")
        if project.description:
            ui.label(project.description).classes("eng-body eng-muted q-mb-md")
        fallback_reason = gw.workspace_fallback_reason() if project.active else ""
        if fallback_reason:
            note(ctx.tr("home.workspace_fallback", reason=fallback_reason), kind="warn").mark(
                "project-workspace-fallback"
            )

        if project.active:  # the memory is the open project's own (its folder's .eng)
            memory_section(ctx, body.refresh)

        section(ctx.tr("projects.files"), ctx.tr("projects.files_hint"))
        with card().classes("gap-0 q-py-sm").mark("project-files"):
            if not project.files:
                ui.label(ctx.tr("projects.no_files")).classes("eng-small eng-muted q-pa-sm")
            for item in sorted(project.files, key=lambda f: (f.kind.value, f.name.lower())):
                _file_row(ctx, project, item, body.refresh)
        missing = [f for f in project.files if f.missing]
        if missing:
            note(ctx.tr("projects.missing_note", n=len(missing)), kind="warn")
        with card().classes("q-mt-md gap-3"):
            with ui.row().classes("w-full items-start gap-2 no-wrap"):
                path = (
                    ui.input(ctx.tr("projects.link_path"), placeholder=r"C:\…\model.EDB")
                    .props("outlined dense")
                    .classes("col eng-mono-input")
                    .mark("project-link-path")
                )
                if ctx.pick_file is not None:
                    button(ctx.tr("setup.browse"), kind="secondary", icon="folder_open", on_click=_browse(ctx, path))

                def link() -> None:
                    act(ctx, lambda: gw.link_project_file(project_id, str(path.value or "")), body.refresh)

                button(ctx.tr("projects.link"), kind="secondary", icon="link", on_click=link).mark("project-link")

            async def received(event: events.UploadEventArguments) -> None:
                # The one write into the engineer's folder, named before it happens.
                name, data = event.file.name, await event.file.read()
                confirm(
                    ctx,
                    ctx.tr("projects.copy_into", name=name, folder=project.folder),
                    lambda: gw.add_project_file(project_id, name, data),
                    body.refresh,
                )

            drop = (
                ui.upload(on_upload=received, auto_upload=True, multiple=True)
                .props("flat bordered")
                .classes("w-full eng-drop")
                .mark("project-drop")
            )
            drop.props(f'label="{ctx.tr("projects.drop")}"')
            ui.label(ctx.tr("projects.drop_hint")).classes("eng-small eng-subtle")

        section(ctx.tr("home.runs"))
        runs = sorted((r for r in gw.runs() if r.run_id in project.run_ids), key=lambda r: r.started_at, reverse=True)
        details_of = {r.run_id: gw.run(r.run_id) for r in runs}
        if not runs:
            empty(ctx.tr("projects.no_runs"), "play_circle")
        else:
            grid = table(
                [
                    ("title", ctx.tr("col.run")),
                    ("state", ctx.tr("col.state")),
                    ("signed", ctx.tr("run.signed")),
                    ("started", ctx.tr("col.started")),
                    ("model", ctx.tr("col.model")),
                ],
                [
                    {
                        "run_id": r.run_id,
                        "title": run_title(ctx, r),
                        "state": ctx.tr(f"state.{r.state.value}"),
                        "state_key": r.state.value,
                        "signed": (
                            ctx.tr("run.draft")
                            if (d := details_of.get(r.run_id)) is None or d.draft
                            else ctx.tr("run.signed")
                        ),
                        "signed_key": "waiting" if (d := details_of.get(r.run_id)) is None or d.draft else "ok",
                        "started": stamp(r.started_at),
                        "model": r.model_file,
                    }
                    for r in runs
                ],
                row_key="run_id",
                mono_columns=("started", "model"),
                clickable=True,
            ).mark("project-runs")
            badge_column(grid, "state")
            badge_column(grid, "signed")
            open_rows(grid, "title", lambda row: ui.navigate.to(f"/runs/{row['run_id']}"))

        section(ctx.tr("projects.results"))
        groups = [g for g in (run_outputs(ctx, r.run_id) for r in runs) if g is not None]
        if not groups:
            empty(ctx.tr("projects.no_results"), "inventory_2")
        for group in groups:  # the Results page's cards, only this project's runs
            result_group(ctx, group)

        section(ctx.tr("projects.outputs"), ctx.tr("projects.outputs_hint"))
        if not project.outputs:
            empty(ctx.tr("projects.no_outputs"), "inventory_2")
            return
        rows: list[dict[str, object]] = [
            {
                "key": f"{o.source}/{o.name}",
                "name": o.name,
                "kind": ctx.tr(f"outkind.{o.kind.value}"),
                "source": o.source,
                "at": stamp(o.at),
                "state": ctx.tr("run.draft") if o.draft else ctx.tr("run.signed"),
                "state_key": "waiting" if o.draft else "ok",
                "link": o.link,
            }
            for o in project.outputs
        ]
        out = table(
            [
                ("name", ctx.tr("projects.col.output")),
                ("kind", ctx.tr("col.kind")),
                ("source", ctx.tr("col.source")),
                ("at", ctx.tr("col.at")),
                ("state", ctx.tr("col.state")),
            ],
            rows,
            row_key="key",
            mono_columns=("name", "source", "at"),
            clickable=True,
        ).mark("project-outputs")
        badge_column(out, "state")

        def open_output(row: dict[str, object]) -> None:
            link = row.get("link")
            if link:
                ui.navigate.to(str(link))
            else:
                ui.notify(ctx.tr("projects.output_outside"), type="info")

        open_rows(out, "name", open_output)
        ui.label(ctx.tr("projects.calcnote_note")).classes("eng-small eng-subtle q-mt-sm")

    body()
