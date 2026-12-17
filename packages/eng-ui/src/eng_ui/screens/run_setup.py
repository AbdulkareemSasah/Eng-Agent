"""New run (doc 14 section 4), one calm page in five steps: what to do (the workflows as the harness declares them, each
with its purpose and the program it needs), on which model (the open project's model files first, then browse), the
design basis (template, then every value with its source and the engineer's confirmation of each section), how the run
may write (the run modes in plain words; one the harness cannot run is shown as not available, with why), and the
readiness card with Start, the page's one primary action. Starting freezes the basis. Values asked each run are empty
and required; values detected from the model are confirmed like any other. Nothing here is computed: every title,
purpose, program and value is shown as given.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from nicegui import ui
from nicegui.elements.mixins.value_element import ValueElement

from eng_ui.context import UiContext
from eng_ui.gateway import (
    BasisSection,
    BasisValue,
    ConnState,
    GatewayError,
    PermissionMode,
    ServerEntry,
    WorkflowOption,
)
from eng_ui.projects import FileKind
from eng_ui.screens._common import badge, button, card, clickable, go, note, notify_error, page_header, section

_SOURCE_STATE = {"template": "idle", "project": "idle", "detected": "info", "asked each run": "waiting"}


def workflow_title(ctx: UiContext, w: WorkflowOption) -> str:
    """The workflow's title in the interface's language when the harness gives one, else the title as given."""
    return w.title_ar if ctx.lang == "ar" and w.title_ar else w.title


def workflow_purpose(ctx: UiContext, w: WorkflowOption) -> str:
    """The workflow's one-line purpose in the interface's language when the harness gives one, else as given."""
    return w.description_ar if ctx.lang == "ar" and w.description_ar else w.description


class _Choice:
    """The chosen workflow: a value with listeners, like a value element, for a choice drawn as cards."""

    def __init__(self, value: str) -> None:
        self.value = value
        self._listeners: list[Callable[[object], object]] = []

    def on_value_change(self, listener: Callable[[object], object]) -> None:
        self._listeners.append(listener)

    def set(self, value: str) -> None:
        if value == self.value:
            return
        self.value = value
        for listener in list(self._listeners):
            listener(None)


def _value_field(ctx: UiContext, v: BasisValue) -> ValueElement[Any]:
    if v.choices:
        return ui.select(list(v.choices), value=v.value or None).props("outlined dense").classes("w-56")
    if v.minimum is not None or v.maximum is not None:
        field = (
            ui.number(value=float(v.value) if v.value else None, min=v.minimum, max=v.maximum)
            .props("outlined dense")
            .classes("w-56")
        )
        if v.unit:
            field.props(f'suffix="{v.unit}"')
        return field
    return ui.input(value=v.value).props("outlined dense").classes("w-56 eng-mono-input")


def _basis(
    ctx: UiContext,
    sections: list[BasisSection],
    values: dict[str, ValueElement[Any]],
    confirmed: dict[str, ui.checkbox],
) -> None:
    for sec in sections:
        with card().classes("q-mb-md").mark(f"basis-{sec.section_id}"):
            ui.label(sec.title).classes("eng-h2")
            for v in sec.values:
                with ui.row().classes("w-full items-center no-wrap gap-3").mark(f"value-{v.name}"):
                    with ui.column().classes("gap-0 col"):
                        ui.label(v.label).classes("eng-body")
                        if v.minimum is not None:
                            ui.label(ctx.tr("input.min", v=f"{v.minimum:g}")).classes("eng-small eng-subtle")
                    badge(ctx.tr(f"source.{v.source}"), _SOURCE_STATE.get(v.source, "idle"))
                    values[v.name] = _value_field(ctx, v).mark(f"basis-value-{v.name}")
            if any(v.source == "detected" for v in sec.values):
                note(ctx.tr("setup.detected_note"))
            confirmed[sec.section_id] = ui.checkbox(ctx.tr("setup.confirm_section")).mark(f"confirm-{sec.section_id}")


def _servers(ctx: UiContext) -> Sequence[ServerEntry] | GatewayError:
    try:
        return ctx.gateway.servers()
    except GatewayError as exc:
        return exc


def _needs(ctx: UiContext, w: WorkflowOption, servers: Sequence[ServerEntry] | GatewayError) -> None:
    """The programs the workflow needs: each server the harness names, shown by the program the server list gives."""
    names = [n.strip() for n in w.server.split(",") if n.strip()]
    with ui.row().classes("items-center gap-2").mark(f"setup-needs-{w.workflow_id}"):
        ui.label(ctx.tr("setup.needs")).classes("eng-small eng-muted")
        if not names:
            ui.label(ctx.tr("setup.needs_none")).classes("eng-small eng-subtle")
        for name in names:
            entry = None if isinstance(servers, GatewayError) else next((s for s in servers if s.name == name), None)
            badge(entry.program if entry is not None and entry.program else name, "info")


def _workflow_cards(
    ctx: UiContext, flows: dict[str, WorkflowOption], chosen: _Choice, servers: Sequence[ServerEntry] | GatewayError
) -> None:
    if not flows:
        note(ctx.tr("setup.no_workflows"), kind="warn").mark("setup-no-workflows")
        return
    rows: dict[str, tuple[ui.element, ui.icon]] = {}

    def mark_chosen() -> None:
        for workflow_id, (row, mark) in rows.items():
            active = workflow_id == chosen.value
            if active:
                row.classes(add="is-active")
            else:
                row.classes(remove="is-active")
            row.props["aria-checked"] = "true" if active else "false"
            mark.name = "radio_button_checked" if active else "radio_button_unchecked"
            row.update()

    def pick(workflow_id: str) -> Callable[[], None]:
        return lambda: chosen.set(workflow_id)

    with ui.element("div").classes("w-full eng-choice-grid").props('role="radiogroup"').mark("setup-workflow"):
        for w in flows.values():
            with clickable(
                ui.column().classes("eng-option gap-1 cursor-pointer").mark(f"setup-workflow-{w.workflow_id}"),
                pick(w.workflow_id),
                role="radio",
            ) as row:
                with ui.row().classes("w-full items-center no-wrap gap-2"):
                    mark = ui.icon("radio_button_unchecked").classes("eng-option-mark eng-muted text-lg")
                    ui.label(workflow_title(ctx, w)).classes("eng-body text-weight-medium col")
                purpose = workflow_purpose(ctx, w)
                if purpose:
                    ui.label(purpose).classes("eng-small eng-muted")
                _needs(ctx, w, servers)
                if w.note:
                    note(w.note, kind="warn")
            rows[w.workflow_id] = (row, mark)
    mark_chosen()
    chosen.on_value_change(lambda _e: mark_chosen())


def run_setup(ctx: UiContext) -> None:
    gw = ctx.gateway
    page_header(ctx.tr("setup.title"), ctx.tr("setup.subtitle"), back=(ctx.tr("back"), "/"))
    flows = {w.workflow_id: w for w in gw.workflows()}
    workflow = _Choice(ctx.next_workflow if ctx.next_workflow in flows else next(iter(flows), ""))
    ctx.next_workflow = ""  # Home's New run card and the catalog hand over their choice once
    first_model = ctx.next_model
    ctx.next_model = ""
    values: dict[str, ValueElement[Any]] = {}
    confirmed: dict[str, ui.checkbox] = {}
    basis_hooks: list[Callable[[], object]] = []
    servers = _servers(ctx)

    with ui.column().classes("w-full max-w-3xl gap-0"):
        # 1. What to do
        section(ctx.tr("setup.step_what"), ctx.tr("setup.step_what_hint"))
        _workflow_cards(ctx, flows, workflow, servers)

        # 2. On which model
        section(ctx.tr("setup.step_model"))
        with card().classes("gap-3"):
            active = gw.active_project()
            model_files = (
                [f for f in active.files if f.kind in (FileKind.MODEL, FileKind.CONNECTION) and f.size is not None]
                if active is not None
                else []
            )
            if model_files:
                ui.label(ctx.tr("setup.from_project")).classes("eng-small eng-muted")
                with ui.row().classes("items-center gap-2").mark("setup-model-files"):
                    for f in model_files:

                        def choose(path: str = f.path) -> None:
                            model.value = path

                        button(f.name, kind="secondary", small=True, icon="description", on_click=choose).mark(
                            f"setup-model-file-{f.name}"
                        )
            with ui.row().classes("w-full items-start no-wrap gap-2"):
                model = (
                    ui.input(ctx.tr("setup.model"), value=first_model)
                    .props("outlined")
                    .classes("col eng-mono-input")
                    .mark("setup-model")
                )
                if ctx.pick_file is not None:
                    button(
                        ctx.tr("setup.browse"), kind="secondary", icon="folder_open", on_click=_browse(ctx, model)
                    ).mark("setup-browse")
            ui.label(ctx.tr("setup.model_hint")).classes("eng-small eng-subtle")

        # 3. The design basis
        section(ctx.tr("setup.step_basis"), ctx.tr("setup.basis_hint"))
        with card().classes("gap-2 q-mb-md"):
            template = (
                ui.select([], label=ctx.tr("setup.template")).props("outlined").classes("w-full").mark("setup-template")
            )
            ui.label(ctx.tr("setup.template_hint")).classes("eng-small eng-subtle")

        @ui.refreshable
        def basis() -> None:
            values.clear()
            confirmed.clear()
            wf, tpl = str(workflow.value or ""), str(template.value or "")
            if not wf or not tpl:
                return
            try:
                sections = list(gw.design_basis(wf, tpl))
            except GatewayError as exc:
                note(str(exc), kind="error")
                return
            if not sections:
                note(ctx.tr("setup.no_basis")).mark("setup-no-basis")
            _basis(ctx, sections, values, confirmed)
            for hook in basis_hooks:
                hook()  # a basis value or confirmation changes whether the harness would accept the start

        with ui.column().classes("w-full gap-0"):
            basis()

        def on_workflow() -> None:
            chosen = flows.get(str(workflow.value))
            options = list(chosen.templates or (chosen.template_id,)) if chosen else []
            template.set_options(options, value=chosen.template_id if chosen else None)  # last used offered first
            basis.refresh()

        workflow.on_value_change(lambda _e: on_workflow())
        template.on_value_change(lambda _e: basis.refresh())
        on_workflow()

        # 4. How it may write
        section(ctx.tr("setup.step_write"))
        with card().classes("gap-3"):
            supported = gw.run_modes()  # offer only what the gateway can run
            default = gw.settings().default_mode
            mode = ui.radio(
                {m.value: ctx.tr(f"setup.mode_plain.{m.value}") for m in supported},
                value=(default if default in supported else supported[0]).value,
            ).mark("setup-mode")

            @ui.refreshable
            def mode_note() -> None:
                note(ctx.tr(f"setup.mode_note.{mode.value}"), kind="warn" if mode.value == "production" else "info")

            mode_note()
            mode.on_value_change(lambda _e: mode_note.refresh())
            if PermissionMode.DRY_RUN not in supported:
                with ui.row().classes("items-center no-wrap gap-2").mark("setup-dry-run-unavailable"):
                    badge(ctx.tr("setup.not_available"), "idle")
                    ui.label(ctx.tr("setup.dry_run_why")).classes("eng-small eng-muted")

        # 5. Ready to start
        section(ctx.tr("setup.step_start"))

        def chosen_start() -> tuple[str, str, str, PermissionMode, dict[str, str], list[str]]:
            return (
                str(workflow.value or ""),
                str(template.value or ""),
                str(model.value or ""),
                PermissionMode(str(mode.value)),
                {name: "" if f.value is None else _text(f.value) for name, f in values.items()},
                [sid for sid, box in confirmed.items() if box.value],
            )

        def start() -> None:
            try:
                run_id = gw.start_run(*chosen_start())
            except GatewayError as exc:
                notify_error(str(exc))
                return
            ui.navigate.to(f"/runs/{run_id}")

        def refusal() -> str:
            try:
                return gw.start_refusal(*chosen_start())
            except GatewayError as exc:
                return str(exc)

        holder: dict[str, ui.button] = {}

        @ui.refreshable
        def readiness() -> None:
            _readiness(ctx, flows.get(str(workflow.value)))
            reason = refusal()  # the harness's own word on this start is the final one
            if reason:
                note(ctx.tr("ready.refused", reason=reason), kind="warn").mark("ready-refused")
            else:
                note(ctx.tr("ready.accepts")).mark("ready-accepts")
            if "start" in holder:
                holder["start"].set_enabled(not reason)

        with ui.column().classes("w-full gap-2").mark("ready"):
            readiness()
        ui.label(ctx.tr("setup.freeze_note")).classes("eng-small eng-subtle q-mt-sm")
        with ui.row().classes("gap-2 q-mt-sm"):
            holder["start"] = button(ctx.tr("setup.start"), kind="primary", icon="play_arrow", on_click=start).mark(
                "setup-start"
            )
            button(ctx.tr("back"), kind="ghost", on_click=go("/"))
        readiness.refresh()

        def recheck(_e: object = None) -> None:
            readiness.refresh()

        workflow.on_value_change(recheck)
        for element in (template, model, mode):
            element.on_value_change(recheck)
        basis_hooks.append(lambda: [f.on_value_change(recheck) for f in (*values.values(), *confirmed.values())])
        for hook in basis_hooks:
            hook()


def _readiness(ctx: UiContext, chosen: WorkflowOption | None) -> None:
    """What the run needs, each item as the gateway reports it (never guessed), with a link to where it is set."""
    gw = ctx.gateway
    rows: list[tuple[str, str, str, str]] = []  # (label, state text, badge state, settings path)

    def read[T](call: Callable[[], T]) -> T | GatewayError:
        try:
            return call()
        except GatewayError as exc:
            return exc

    decisions = read(gw.decisions)
    for key, attr in (("ready.decision", "decision_provider"), ("ready.llm", "llm_provider")):
        if isinstance(decisions, GatewayError):
            rows.append((ctx.tr(key), str(decisions), "idle", "/providers"))
        else:
            given = str(getattr(decisions, attr))
            rows.append((ctx.tr(key), given or ctx.tr("ready.missing"), "ok" if given else "waiting", "/providers"))
    names = [n.strip() for n in (chosen.server if chosen else "").split(",") if n.strip()]
    servers = read(gw.servers)
    for name in names:
        label = ctx.tr("ready.server", name=name)
        if isinstance(servers, GatewayError):
            rows.append((label, str(servers), "idle", "/connectors"))
            continue
        entry = next((s for s in servers if s.name == name), None)
        if entry is None:
            rows.append((label, ctx.tr("ready.missing"), "waiting", "/connectors"))
        elif entry.state is ConnState.CONNECTED:
            rows.append((label, ctx.tr("ready.connected"), "ok", f"/connectors/{name}"))
        elif entry.state is ConnState.ERROR:
            rows.append((label, ctx.tr("ready.failed"), "error", f"/connectors/{name}"))
        else:
            rows.append((label, ctx.tr("ready.untested"), "waiting", f"/connectors/{name}"))
    profile = read(gw.profile)
    if isinstance(profile, GatewayError):
        rows.append((ctx.tr("ready.engineer"), str(profile), "idle", "/profile"))
    else:
        rows.append(
            (ctx.tr("ready.engineer"), profile.name or ctx.tr("ready.missing"), "ok" if profile.name else "waiting",
             "/profile")
        )  # fmt: skip
    settings = read(gw.settings)
    if isinstance(settings, GatewayError):
        rows.append((ctx.tr("ready.workspace"), str(settings), "idle", "/settings"))
    else:
        given = settings.workspace
        rows.append(
            (ctx.tr("ready.workspace"), ctx.tr("ready.set") if given else ctx.tr("ready.missing"),
             "ok" if given else "waiting", "/settings")
        )  # fmt: skip
    with card().classes("w-full gap-1").mark("ready-card"):
        ui.label(ctx.tr("ready.title")).classes("eng-h2")
        for label, text, state, path in rows:
            with ui.row().classes("w-full items-center no-wrap gap-3"):
                badge(text, state).classes("eng-ready-state")
                ui.label(label).classes("eng-body col")
                if state != "ok":
                    ui.link(ctx.tr("ready.open"), path).classes("eng-small")


def _text(value: object) -> str:
    return f"{value:g}" if isinstance(value, float) else str(value)


def _browse(ctx: UiContext, target: ui.input) -> Callable[[], object]:
    async def browse() -> None:
        if ctx.pick_file is None:
            return
        chosen = await ctx.pick_file()
        if chosen:
            target.value = chosen

    return browse
