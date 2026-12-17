"""Run setup (doc 14 section 4): workflow, template, every design basis value grouped by section with its source,
the engineer's confirmation of each section, the model file and the permission mode, then start. Starting freezes
the basis. Values asked each run are empty and required; values detected from the model are confirmed like any other.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from nicegui import ui
from nicegui.elements.mixins.value_element import ValueElement

from eng_ui.context import UiContext
from eng_ui.gateway import BasisSection, BasisValue, ConnState, GatewayError, PermissionMode, WorkflowOption
from eng_ui.projects import FileKind
from eng_ui.screens._common import badge, button, card, go, note, notify_error, page_header, section

_SOURCE_STATE = {"template": "idle", "project": "idle", "detected": "info", "asked each run": "waiting"}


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


def run_setup(ctx: UiContext) -> None:
    gw = ctx.gateway
    page_header(ctx.tr("setup.title"), ctx.tr("setup.subtitle"), back=(ctx.tr("back"), "/"))
    flows = {w.workflow_id: w for w in gw.workflows()}
    first = ctx.next_workflow if ctx.next_workflow in flows else next(iter(flows), "")
    ctx.next_workflow = ""
    first_model = ctx.next_model
    ctx.next_model = ""
    values: dict[str, ValueElement[Any]] = {}
    confirmed: dict[str, ui.checkbox] = {}
    basis_hooks: list[Callable[[], object]] = []

    section(ctx.tr("setup.step_workflow"))
    with card().classes("max-w-3xl gap-4"):
        workflow = (
            ui.select({k: w.title for k, w in flows.items()}, label=ctx.tr("setup.workflow"), value=first or None)
            .props("outlined")
            .classes("w-full")
            .mark("setup-workflow")
        )
        template = (
            ui.select([], label=ctx.tr("setup.template")).props("outlined").classes("w-full").mark("setup-template")
        )
        ui.label(ctx.tr("setup.template_hint")).classes("eng-small eng-subtle")

        @ui.refreshable
        def about() -> None:
            chosen = flows.get(str(workflow.value))
            if chosen is None:
                return
            with ui.row().classes("items-center gap-2"):
                badge(chosen.server, "info")
                if chosen.description:
                    ui.label(chosen.description).classes("eng-small eng-muted eng-data")
            if chosen.note:
                note(chosen.note, kind="warn")

        about()

    section(ctx.tr("setup.step_basis"), ctx.tr("setup.basis_hint"))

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
        _basis(ctx, sections, values, confirmed)
        for hook in basis_hooks:
            hook()  # a basis value or confirmation changes whether the harness would accept the start

    with ui.column().classes("w-full max-w-3xl gap-0"):
        basis()

    def on_workflow() -> None:
        chosen = flows.get(str(workflow.value))
        options = list(chosen.templates or (chosen.template_id,)) if chosen else []
        template.set_options(options, value=chosen.template_id if chosen else None)  # last used offered first
        about.refresh()
        basis.refresh()

    workflow.on_value_change(lambda _e: on_workflow())
    template.on_value_change(lambda _e: basis.refresh())
    on_workflow()

    section(ctx.tr("setup.step_model"))
    with card().classes("max-w-3xl gap-4"):
        with ui.row().classes("w-full items-start no-wrap gap-2"):
            model = (
                ui.input(ctx.tr("setup.model"), value=first_model)
                .props("outlined")
                .classes("col eng-mono-input")
                .mark("setup-model")
            )
            if ctx.pick_file is not None:
                button(ctx.tr("setup.browse"), kind="secondary", icon="folder_open", on_click=_browse(ctx, model)).mark(
                    "setup-browse"
                )
        active = gw.active_project()
        model_files = (
            [f for f in active.files if f.kind in (FileKind.MODEL, FileKind.CONNECTION) and f.size is not None]
            if active is not None
            else []
        )
        if model_files:
            with ui.row().classes("items-center gap-2").mark("setup-model-files"):
                ui.label(ctx.tr("setup.from_project")).classes("eng-small eng-muted")
                for f in model_files:

                    def choose(path: str = f.path) -> None:
                        model.value = path

                    button(f.name, kind="secondary", small=True, on_click=choose).mark(f"setup-model-file-{f.name}")
        ui.label(ctx.tr("setup.model_hint")).classes("eng-small eng-subtle")
        supported = gw.run_modes()  # offer only what the gateway can run (the harness has no dry run)
        modes = {m.value: ctx.tr(f"mode.{m.value}") for m in supported}
        default = gw.settings().default_mode
        mode = (
            ui.select(
                modes, label=ctx.tr("setup.mode"), value=(default if default in supported else supported[0]).value
            )
            .props("outlined")
            .classes("w-full")
            .mark("setup-mode")
        )

        @ui.refreshable
        def mode_note() -> None:
            note(ctx.tr(f"setup.mode_note.{mode.value}"), kind="warn" if mode.value == "production" else "info")

        mode_note()
        mode.on_value_change(lambda _e: mode_note.refresh())

        def start() -> None:
            basis_values = {name: "" if f.value is None else _text(f.value) for name, f in values.items()}
            try:
                run_id = gw.start_run(
                    str(workflow.value or ""),
                    str(template.value or ""),
                    str(model.value or ""),
                    PermissionMode(str(mode.value)),
                    basis_values,
                    [sid for sid, box in confirmed.items() if box.value],
                )
            except GatewayError as exc:
                notify_error(str(exc))
                return
            ui.navigate.to(f"/runs/{run_id}")

        def refusal() -> str:
            basis_values = {name: "" if f.value is None else _text(f.value) for name, f in values.items()}
            try:
                return gw.start_refusal(
                    str(workflow.value or ""),
                    str(template.value or ""),
                    str(model.value or ""),
                    PermissionMode(str(mode.value)),
                    basis_values,
                    [sid for sid, box in confirmed.items() if box.value],
                )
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

        with ui.column().classes("w-full max-w-3xl gap-2").mark("ready"):
            readiness()
        ui.label(ctx.tr("setup.freeze_note")).classes("eng-small eng-subtle")
        with ui.row().classes("gap-2"):
            holder["start"] = button(ctx.tr("setup.start"), kind="primary", icon="play_arrow", on_click=start).mark(
                "setup-start"
            )
            button(ctx.tr("back"), kind="ghost", on_click=go("/"))
        readiness.refresh()

        def recheck(_e: object = None) -> None:
            readiness.refresh()

        for element in (workflow, template, model, mode):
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
