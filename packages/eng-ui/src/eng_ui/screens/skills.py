"""Skills: the library (installed skills, where each came from, its version, what it needs, enabled or not), adding
skills from a folder, a file or a repository, a skill's page (its text and files, what it needs here, its links to
workflows and to the leader and executor roles, its checks, the runs that loaded it), and the run tab that shows which
skill a run loaded, when and why (docs/linking.md item 19).

A skill is instructions to the model. The interface shows its text as text and never runs, copies or installs it.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from nicegui import events, ui

from eng_ui.context import UiContext
from eng_ui.engineering import TeamPreset
from eng_ui.gateway import ConnState, GatewayError, RunDetail, ServerEntry
from eng_ui.screens._common import (
    act,
    badge,
    badge_column,
    button,
    card,
    confirm,
    conn_badge,
    details,
    empty,
    go,
    linked_or_note,
    mono,
    note,
    notify_error,
    notify_ok,
    open_rows,
    page_header,
    run_title,
    section,
    stamp,
    step_title,
    table,
    workflow_title,
)
from eng_ui.skills import (
    SKILL_FILE,
    IssueLevel,
    LoadOutcome,
    SkillIssue,
    SkillRole,
    SkillSourceKind,
    SkillView,
    category_name,
)

CATEGORY_ICONS = {"general": "flag", "modeling": "view_in_ar", "drawing": "draw", "documents": "description"}
ISSUE_STATE = {IssueLevel.ERROR: "error", IssueLevel.WARNING: "warn"}
OUTCOME_STATE = {LoadOutcome.LOADED: "ok", LoadOutcome.SKIPPED: "idle"}
SERVER_STATE = {ConnState.CONNECTED: "ok", ConnState.ERROR: "error"}
STATE_FILTERS = ("all", "enabled", "disabled", "problems")
ALL = "all"


def category_label(ctx: UiContext, category: str) -> str:
    name = category_name(category)
    if not name:
        return ctx.tr("skillcat.none")
    key = f"skillcat.{name}"
    text = ctx.tr(key)
    return name if text == key else text


def issue_text(ctx: UiContext, issue: SkillIssue) -> str:
    return ctx.tr(f"skillissue.{issue.code}", detail=issue.detail)


def size_text(size: int) -> str:
    return f"{size / 1024:.1f} KB" if size >= 1024 else f"{size} B"


def matches(skill: SkillView, category: str, state: str, text: str) -> bool:
    """Whether a skill passes the library's filters: its category, its state, and words in its name or triggers."""
    if category != ALL and category_name(skill.category) != category:
        return False
    if state == "enabled" and not skill.enabled:
        return False
    if state == "disabled" and skill.enabled:
        return False
    if state == "problems" and not skill.issues:
        return False
    words = text.strip().lower()
    haystack = " ".join((skill.name, skill.description, *skill.doc.triggers)).lower()
    return not words or all(w in haystack for w in words.split())


def state_badges(ctx: UiContext, skill: SkillView) -> None:
    if skill.errors:
        badge(ctx.tr("skills.errors", n=len(skill.errors)), "error")
    elif skill.warnings:
        badge(ctx.tr("skills.warnings", n=len(skill.warnings)), "warn")
    badge(ctx.tr("skills.enabled" if skill.enabled else "skills.disabled"), "ok" if skill.enabled else "idle")


def _server_badges(skill: SkillView, servers: dict[str, ServerEntry]) -> None:
    for name in skill.doc.servers:
        entry = servers.get(name)
        badge(name, SERVER_STATE.get(entry.state, "idle") if entry else "warn")


def _roles_text(ctx: UiContext, skill: SkillView) -> str:
    return " · ".join(ctx.tr(f"skillrole.{r.value}") for r in skill.roles)


def _row(ctx: UiContext, skill: SkillView, servers: dict[str, ServerEntry], refresh: Callable[[], object]) -> None:
    gw = ctx.gateway
    icon = CATEGORY_ICONS.get(category_name(skill.category), "school")
    with ui.row().classes("eng-row w-full items-center no-wrap gap-3").mark(f"skill-{skill.name}"):
        ui.icon(icon).classes("eng-muted text-xl")
        with ui.column().classes("gap-1 col"):
            with ui.row().classes("items-center gap-2"):
                ui.label(skill.name).classes("eng-mono text-weight-bold")
                badge(ctx.tr(f"skillsrc.{skill.source_kind.value}"), "info")
                badge(category_label(ctx, skill.category), "idle")
            ui.label(skill.description).classes("eng-small eng-muted ellipsis-2-lines")
            with ui.row().classes("items-center gap-2"):
                ui.label(_roles_text(ctx, skill)).classes("eng-small eng-subtle")
                _server_badges(skill, servers)
            with details(ctx).mark(f"details-skill-{skill.name}"):
                mono(skill.version, muted=True)
        with ui.column().classes("items-end gap-1"):
            state_badges(ctx, skill)
        ui.switch(
            value=skill.enabled,
            on_change=lambda e: act(ctx, lambda: gw.set_skill_enabled(skill.name, bool(e.value)), refresh, revert=True),
        ).props("dense").mark(f"enable-skill-{skill.name}")
        button(ctx.tr("open"), kind="ghost", small=True, on_click=go(f"/skills/{skill.name}")).mark(
            f"open-skill-{skill.name}"
        )


def skills_page(ctx: UiContext) -> None:
    gw = ctx.gateway
    chosen = {"category": ALL, "state": ALL}

    with page_header(ctx.tr("skills.title"), ctx.tr("skills.subtitle")), ui.row().classes("gap-2"):
        button(
            ctx.tr("skills.check_all"),
            kind="secondary",
            icon="rule",
            on_click=lambda: act(ctx, gw.validate_skills, listing.refresh),
        ).mark("skills-check-all")
        button(ctx.tr("skills.add"), kind="primary", icon="add", on_click=go("/skills/new")).mark("skills-add")

    categories = sorted({category_name(s.category) for s in gw.skills() if s.category})
    with ui.row().classes("w-full items-center gap-3 q-mb-sm"):
        (
            ui.toggle(
                {ALL: ctx.tr("eng.filter.all"), **{c: category_label(ctx, c) for c in categories}},
                value=ALL,
                on_change=lambda e: (chosen.update(category=str(e.value)), listing.refresh()),
            )
            .props("dense no-caps unelevated")
            .classes("eng-seg")
            .mark("skills-category")
        )
        (
            ui.toggle(
                {s: ctx.tr(f"skills.filter.{s}") for s in STATE_FILTERS},
                value=ALL,
                on_change=lambda e: (chosen.update(state=str(e.value)), listing.refresh()),
            )
            .props("dense no-caps unelevated")
            .classes("eng-seg")
            .mark("skills-state")
        )
        search = (
            ui.input(ctx.tr("skills.search"), on_change=lambda _e: listing.refresh())
            .props("outlined dense clearable")
            .classes("col")
            .mark("skills-search")
        )

    @ui.refreshable
    def listing() -> None:
        installed = gw.skills()
        if not installed:
            empty(ctx.tr("skills.empty"), "school")
            return
        servers = {s.name: s for s in gw.servers()}
        enabled = sum(1 for s in installed if s.enabled)
        ui.label(ctx.tr("skills.count", n=enabled, total=len(installed))).classes("eng-small eng-muted q-mb-sm")
        shown = [s for s in installed if matches(s, chosen["category"], chosen["state"], str(search.value or ""))]
        if not shown:
            empty(ctx.tr("skills.none_match"), "filter_alt_off")
            return
        with card().classes("gap-0 q-py-sm").mark("skills-list"):
            for skill in shown:
                _row(ctx, skill, servers, listing.refresh)

    listing()
    note(ctx.tr("skills.rules"))


# ---- adding ----------------------------------------------------------------------------------------------------------
def _added(ctx: UiContext, added: Sequence[SkillView]) -> None:
    names = [s.name for s in added]
    notify_ok(ctx)
    ui.navigate.to(f"/skills/{names[0]}" if len(names) == 1 else "/skills")


def skill_new(ctx: UiContext) -> None:
    gw = ctx.gateway
    page_header(ctx.tr("skills.add"), ctx.tr("skills.add_subtitle"), back=(ctx.tr("back"), "/skills"))
    with card().classes("max-w-3xl gap-4"):
        kind = (
            ui.toggle(
                {k.value: ctx.tr(f"skillsrc.{k.value}") for k in SkillSourceKind},
                value=SkillSourceKind.FOLDER.value,
            )
            .props("dense no-caps unelevated toggle-color=none")
            .classes("eng-seg")
            .mark("skill-kind")
        )
        with ui.column().classes("w-full gap-2") as folder_box:
            with ui.row().classes("w-full items-start no-wrap gap-2"):
                folder = (
                    ui.input(ctx.tr("skills.folder"))
                    .props("outlined")
                    .classes("col eng-mono-input")
                    .mark("skill-folder")
                )
                if ctx.pick_file is not None:
                    button(ctx.tr("setup.browse"), kind="secondary", icon="folder_open", on_click=_browse(ctx, folder))
            ui.label(ctx.tr("skills.folder_hint")).classes("eng-small eng-subtle")
        with ui.column().classes("w-full gap-2") as file_box:
            path = ui.input(ctx.tr("skills.file")).props("outlined").classes("w-full eng-mono-input").mark("skill-file")

            async def received(event: events.UploadEventArguments) -> None:
                try:
                    added = gw.add_skill(SkillSourceKind.FILE, event.file.name, await event.file.read())
                except GatewayError as exc:
                    notify_error(str(exc))
                    return
                _added(ctx, added)

            upload = (
                ui.upload(on_upload=received, auto_upload=True, max_files=1)
                .props('flat bordered accept=".md"')
                .classes("w-full")
                .mark("skill-upload")
            )
            upload.props(f'label="{ctx.tr("skills.upload")}"')
            ui.label(ctx.tr("skills.file_hint")).classes("eng-small eng-subtle")
        with ui.column().classes("w-full gap-2") as repo_box:
            repo = (
                ui.input(ctx.tr("skills.repo"), placeholder="https://github.com/owner/name@ref")
                .props("outlined")
                .classes("w-full eng-mono-input")
                .mark("skill-repo")
            )
            ui.label(ctx.tr("skills.repo_hint")).classes("eng-small eng-subtle")
        folder_box.bind_visibility_from(kind, "value", value=SkillSourceKind.FOLDER.value)
        file_box.bind_visibility_from(kind, "value", value=SkillSourceKind.FILE.value)
        repo_box.bind_visibility_from(kind, "value", value=SkillSourceKind.REPO.value)
        note(ctx.tr("skills.add_note"))

        def add() -> None:
            source = SkillSourceKind(str(kind.value))
            field = {SkillSourceKind.FOLDER: folder, SkillSourceKind.FILE: path, SkillSourceKind.REPO: repo}[source]
            try:
                added = gw.add_skill(source, str(field.value or ""))
            except GatewayError as exc:
                notify_error(str(exc))
                return
            _added(ctx, added)

        with ui.row().classes("gap-2"):
            button(ctx.tr("skills.add_button"), kind="primary", icon="add", on_click=add).mark("skill-add")
            button(ctx.tr("cancel"), kind="ghost", on_click=go("/skills"))


def _browse(ctx: UiContext, target: ui.input) -> Callable[[], object]:
    """The native dialog picks a file: picking a skill's SKILL.md adds its folder."""

    async def browse() -> None:
        if ctx.pick_file is None:
            return
        picked = await ctx.pick_file()
        if picked:
            target.value = picked[: -len(SKILL_FILE) - 1] if picked.endswith(SKILL_FILE) else picked

    return browse


# ---- one skill -------------------------------------------------------------------------------------------------------
def _fact(label: str, value: str, *, mono_value: bool = False, marker: str = "") -> None:
    with ui.column().classes("gap-0 col"):
        ui.label(label).classes("eng-label eng-muted")
        shown = mono(value) if mono_value else ui.label(value).classes("eng-body")
        if marker:
            shown.mark(marker)


def _summary(ctx: UiContext, skill: SkillView) -> None:
    with card().mark("skill-summary"):
        with ui.row().classes("w-full gap-6 no-wrap"):
            _fact(ctx.tr("skills.source"), ctx.tr(f"skillsrc.{skill.source_kind.value}"))
            _fact(ctx.tr("skills.category"), category_label(ctx, skill.category))
            _fact(ctx.tr("skills.added"), stamp(skill.added_at))
        with ui.row().classes("w-full gap-6 no-wrap"):
            _fact(ctx.tr("skills.files"), str(len(skill.files)))
            _fact(ctx.tr("skills.size"), size_text(skill.size))
            _fact(ctx.tr("skills.lines"), str(skill.doc.lines))
            _fact(ctx.tr("skills.roles"), _roles_text(ctx, skill))
        ui.label(ctx.tr("skills.description")).classes("eng-label eng-muted")
        ui.label(skill.description).classes("eng-body").mark("skill-description")
        if skill.doc.triggers:
            ui.label(ctx.tr("skills.triggers")).classes("eng-label eng-muted")
            with ui.row().classes("gap-2").mark("skill-triggers"):
                for trigger in skill.doc.triggers:
                    badge(trigger, "info")
        with details(ctx), ui.column().classes("w-full gap-1"):
            _fact(ctx.tr("skills.version"), skill.version, mono_value=True, marker="skill-version")
            mono(skill.source, muted=True).classes("ellipsis").mark("skill-source")


def _server_adder(ctx: UiContext, server: str) -> Callable[[], None]:
    def add() -> None:
        ctx.next_server = (server, "")
        ui.navigate.to("/connectors/new")

    return add


def _needs(ctx: UiContext, skill: SkillView) -> None:
    gw = ctx.gateway
    servers = {s.name: s for s in gw.servers()}
    installed = {p.program for p in gw.programs()}
    section(ctx.tr("skills.needs"), ctx.tr("skills.needs_hint"))
    with card().classes("gap-0 q-py-sm").mark("skill-needs"):
        if not skill.doc.servers and not skill.doc.programs:
            ui.label(ctx.tr("skills.needs_nothing")).classes("eng-small eng-muted q-pa-sm")
        for name in skill.doc.servers:
            entry = servers.get(name)
            with ui.row().classes("eng-row w-full items-center no-wrap gap-3").mark(f"need-{name}"):
                ui.icon("dns").classes("eng-muted")
                ui.label(name).classes("eng-mono col")
                if entry is None:
                    badge(ctx.tr("skills.server_missing"), "warn")
                    button(ctx.tr("skills.add_server"), kind="secondary", small=True, on_click=_server_adder(ctx, name))
                else:
                    conn_badge(ctx, entry.state.value)
                    button(ctx.tr("open"), kind="ghost", small=True, on_click=go(f"/connectors/{name}"))
        for program in skill.doc.programs:
            with ui.row().classes("eng-row w-full items-center no-wrap gap-3").mark(f"need-{program}"):
                ui.icon("apps").classes("eng-muted")
                ui.label(program).classes("eng-body col")
                found = program in installed
                badge(ctx.tr("skills.program_found" if found else "skills.program_missing"), "ok" if found else "warn")
    if skill.related:
        ui.label(ctx.tr("skills.related")).classes("eng-label eng-muted q-mt-sm")
        with ui.row().classes("gap-2").mark("skill-related"):
            for other in skill.related:
                button(other, kind="ghost", small=True, on_click=go(f"/skills/{other}")).classes("eng-mono")


def _links(ctx: UiContext, skill: SkillView, refresh: Callable[[], object]) -> None:
    gw = ctx.gateway
    section(ctx.tr("skills.links"), ctx.tr("skills.links_hint"))
    with card().classes("gap-3").mark("skill-links"):
        options = {w.workflow_id: workflow_title(ctx, w) for w in gw.workflows()}
        workflows = (
            ui.select(
                options,
                value=[w for w in skill.workflows if w in options],
                multiple=True,
                label=ctx.tr("skills.workflows"),
            )
            .props("outlined dense use-chips")
            .classes("w-full")
            .mark("skill-workflows")
        )
        ui.label(ctx.tr("skills.workflows_hint")).classes("eng-small eng-subtle")
        ui.label(ctx.tr("skills.who")).classes("eng-label eng-muted")
        with ui.row().classes("gap-4"):
            boxes = {
                role: ui.checkbox(ctx.tr(f"skillrole.{role.value}"), value=role in skill.roles).mark(
                    f"skill-role-{role.value}"
                )
                for role in SkillRole
            }
        ui.label(ctx.tr("skills.roles_hint")).classes("eng-small eng-subtle")
        if gw.team().preset is TeamPreset.SINGLE:
            note(ctx.tr("skills.team_single"))

        def save() -> None:
            chosen = workflows.value if isinstance(workflows.value, list) else []
            roles = [role for role, box in boxes.items() if box.value]
            try:
                gw.set_skill_links(skill.name, [str(w) for w in chosen], roles)
            except GatewayError as exc:
                notify_error(str(exc))
                return
            notify_ok(ctx)
            refresh()

        button(ctx.tr("save"), kind="secondary", icon="save", on_click=save).mark("skill-links-save")


def _issues(ctx: UiContext, skill: SkillView) -> None:
    section(ctx.tr("skills.checks"), ctx.tr("skills.checks_hint"))
    with card().classes("gap-0 q-py-sm").mark("skill-issues"):
        if not skill.issues:
            with ui.row().classes("items-center gap-2 q-pa-sm"):
                ui.icon("check_circle").classes("is-ok")
                ui.label(ctx.tr("skills.valid")).classes("eng-body").mark("skill-valid")
        for issue in skill.issues:
            with ui.row().classes("eng-row w-full items-center no-wrap gap-3").mark(f"issue-{issue.code}"):
                badge(ctx.tr(f"skills.level.{issue.level.value}"), ISSUE_STATE[issue.level])
                ui.label(issue_text(ctx, issue)).classes("eng-body col")


def _content(ctx: UiContext, skill: SkillView) -> None:
    gw = ctx.gateway
    section(ctx.tr("skills.content"), ctx.tr("skills.content_hint"))
    if skill.outline:
        note(ctx.tr("skills.outline_note"))
    with card().classes("gap-3").mark("skill-content-card"):
        if skill.doc.fields:
            ui.label(ctx.tr("skills.frontmatter")).classes("eng-label eng-muted")
            for key, value in skill.doc.fields:
                with ui.row().classes("w-full no-wrap gap-3 items-start"):
                    mono(key, muted=True).classes("w-32")
                    ui.label(value).classes("eng-small col")
        if skill.doc.headings:
            ui.label(ctx.tr("skills.sections")).classes("eng-label eng-muted")
            with ui.column().classes("gap-0").mark("skill-sections"):
                for heading in skill.doc.headings:
                    ui.label(heading).classes("eng-small")
        files = {f.path: f"{f.path} ({size_text(f.size)})" for f in skill.files}
        picked = (
            ui.select(files, value=SKILL_FILE if SKILL_FILE in files else next(iter(files), None))
            .props("outlined dense")
            .classes("w-full max-w-md")
            .mark("skill-file-pick")
        )

        @ui.refreshable
        def shown() -> None:
            if not picked.value:
                return
            try:
                text = gw.skill_file(skill.name, str(picked.value))
            except GatewayError as exc:
                note(str(exc), kind="warn")
                return
            ui.code(text, language="markdown").classes("w-full eng-skill-text").mark("skill-text")

        picked.on_value_change(lambda _e: shown.refresh())
        shown()


def _skill_loads(ctx: UiContext, skill: SkillView) -> None:
    loads = ctx.gateway.skill_loads(skill=skill.name)
    section(ctx.tr("skills.loads"), ctx.tr("skills.loads_hint"))
    if not loads:
        ui.label(ctx.tr("skills.no_loads")).classes("eng-small eng-muted")
        return
    gw = ctx.gateway
    run_titles = {r.run_id: run_title(ctx, r) for r in gw.runs()}
    step_titles: dict[tuple[str, str], str] = {}
    for loaded_run_id in {x.run_id for x in loads}:

        def load_run(rid: str = loaded_run_id) -> RunDetail | None:
            return gw.run(rid)

        detail = linked_or_note(ctx, load_run)
        if detail is not None:
            step_titles.update({(loaded_run_id, s.step_id): step_title(ctx, s) for s in detail.steps})
    grid = table(
        [
            ("at", ctx.tr("skills.col.at")),
            ("run", ctx.tr("skills.col.run")),
            ("step", ctx.tr("col.step")),
            ("role", ctx.tr("skills.col.role")),
            ("reason", ctx.tr("skills.col.reason")),
            ("outcome", ctx.tr("skills.col.outcome")),
        ],
        [
            {
                "key": f"{x.run_id}-{i}",
                "run_id": x.run_id,  # kept in the row's data, not shown
                "at": stamp(x.at),
                "run": run_titles.get(x.run_id, ctx.tr("notices.run")),
                "step": step_titles.get((x.run_id, x.step_id), x.step_id),
                "role": ctx.tr(f"skillrole.{x.role.value}"),
                "reason": ctx.tr(f"loadreason.{x.reason.value}"),
                "outcome": ctx.tr(f"loadout.{x.outcome.value}"),
                "outcome_key": OUTCOME_STATE[x.outcome],
            }
            for i, x in enumerate(reversed(loads))
        ],
        row_key="key",
        mono_columns=("at",),
        clickable=True,
    ).mark("skill-loads")
    badge_column(grid, "outcome")
    open_rows(grid, "run", lambda row: ui.navigate.to(f"/runs/{row['run_id']}"))


def skill_page(ctx: UiContext, name: str) -> None:
    gw = ctx.gateway

    @ui.refreshable
    def body() -> None:
        skill = gw.skill(name)
        if skill is None:
            page_header(ctx.tr("skills.title"), back=(ctx.tr("back"), "/skills"))
            empty(ctx.tr("skills.not_found"), "search_off")
            return
        with (
            page_header(skill.name, category_label(ctx, skill.category), back=(ctx.tr("back"), "/skills")),
            ui.row().classes("items-center gap-2"),
        ):
            state_badges(ctx, skill)
            ui.switch(
                ctx.tr("skills.enable"),
                value=skill.enabled,
                on_change=lambda e: act(
                    ctx, lambda: gw.set_skill_enabled(name, bool(e.value)), body.refresh, revert=True
                ),
            ).props("dense").mark("skill-enabled")
            button(
                ctx.tr("skills.check"),
                kind="secondary",
                icon="rule",
                on_click=lambda: act(ctx, lambda: gw.validate_skill(name), body.refresh),
            ).mark("skill-check")
            button(
                ctx.tr("remove"),
                kind="danger",
                icon="delete",
                on_click=lambda: confirm(
                    ctx, ctx.tr("skills.remove_q", name=name), lambda: gw.remove_skill(name), go("/skills")
                ),
            ).mark("skill-remove")
        if skill.errors:
            note(ctx.tr("skills.errors_block"), kind="error")
        _summary(ctx, skill)
        _needs(ctx, skill)
        _links(ctx, skill, body.refresh)
        _issues(ctx, skill)
        _content(ctx, skill)
        _skill_loads(ctx, skill)

    body()


# ---- inside a run ----------------------------------------------------------------------------------------------------
def run_skills_panel(ctx: UiContext, run_id: str) -> None:
    gw = ctx.gateway
    loads = linked_or_note(ctx, lambda: gw.skill_loads(run_id=run_id))
    if loads is None:
        return
    if not loads:
        empty(ctx.tr("eng.nothing", what=ctx.tr("eng.tab.skills")), "school")
        button(ctx.tr("skills.open_library"), kind="ghost", icon="school", small=True, on_click=go("/skills"))
        return
    detail = gw.run(run_id)
    titles = {s.step_id: step_title(ctx, s) for s in detail.steps} if detail else {}
    loaded = sum(1 for x in loads if x.outcome is LoadOutcome.LOADED)
    with ui.row().classes("w-full gap-6 q-mb-sm").mark("run-skills-figures"):
        _fact(ctx.tr("skills.loaded"), str(loaded))
        _fact(ctx.tr("skills.skipped"), str(len(loads) - loaded))
        _fact(ctx.tr("skills.distinct"), str(len({x.skill for x in loads if x.outcome is LoadOutcome.LOADED})))
    ui.label(ctx.tr("skills.run_hint")).classes("eng-small eng-subtle q-mb-sm")
    grid = table(
        [
            ("at", ctx.tr("skills.col.at")),
            ("step", ctx.tr("col.step")),
            ("role", ctx.tr("skills.col.role")),
            ("skill", ctx.tr("skills.col.skill")),
            ("version", ctx.tr("skills.version")),
            ("reason", ctx.tr("skills.col.reason")),
            ("detail", ctx.tr("skills.col.detail")),
            ("outcome", ctx.tr("skills.col.outcome")),
        ],
        [
            {
                "key": str(i),
                "at": x.at.strftime("%H:%M:%S"),
                "step": titles.get(x.step_id, x.step_id),
                "role": ctx.tr(f"skillrole.{x.role.value}"),
                "skill": x.skill,
                "version": x.version,
                "reason": ctx.tr(f"loadreason.{x.reason.value}"),
                "detail": x.detail,
                "outcome": ctx.tr(f"loadout.{x.outcome.value}"),
                "outcome_key": OUTCOME_STATE[x.outcome],
            }
            for i, x in enumerate(loads)
        ],
        row_key="key",
        mono_columns=("at", "skill", "version"),
        clickable=True,
    ).mark("run-skills")
    badge_column(grid, "outcome")
    open_rows(grid, "skill", lambda row: ui.navigate.to(f"/skills/{row['skill']}"))
    button(ctx.tr("skills.open_library"), kind="ghost", icon="school", small=True, on_click=go("/skills")).mark(
        "run-skills-library"
    )
