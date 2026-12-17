"""MCP servers: the list, adding any server (stdio or HTTP), editing, secret values, testing, the tool list with
its declarations, and the pinned fingerprint (ADR-0037, ADR-0038).

A server is untrusted until its tools are declared: an undeclared tool counts as a write that needs approval, an
escape hatch is never allowed, and a run refuses a server whose tool list no longer matches the pinned fingerprint.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping

from nicegui import ui

from eng_ui.context import UiContext
from eng_ui.demo_system import PROGRAM_NAMES
from eng_ui.gateway import (
    PROGRAM_ADAPTERS,
    SERVER_ADAPTERS,
    Confirm,
    ConnState,
    GatewayError,
    ServerDraft,
    ServerEntry,
    ServerStatus,
    ServerTool,
    ToolEffect,
    Transport,
)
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
    header_pairs,
    lines,
    ltr,
    mono,
    note,
    notify_error,
    notify_ok,
    open_rows,
    page_header,
    pairs,
    section,
    stamp,
    table,
)


def _where(entry: ServerEntry) -> str:
    return entry.url if entry.transport.remote else entry.command


def _pin_lines(ctx: UiContext, entry: ServerEntry) -> None:
    """The card's Details fingerprint lines: the pin, the packaged fingerprint, and whether they match."""
    with ui.column().classes("gap-1"):
        ui.label(ctx.tr("server.pinned")).classes("eng-label eng-muted")
        mono(entry.pinned_fingerprint or "-")
        if entry.packaged_fingerprint:
            ui.label(ctx.tr("server.packaged")).classes("eng-label eng-muted")
            mono(entry.packaged_fingerprint)
        if not entry.pinned_fingerprint:
            ui.label(ctx.tr("server.pin_none")).classes("eng-small eng-muted")
        elif not entry.packaged_fingerprint:
            ui.label(ctx.tr("server.pin_no_packaged")).classes("eng-small eng-muted")
        elif entry.pinned_fingerprint == entry.packaged_fingerprint:
            ui.label(ctx.tr("server.pin_matches")).classes("eng-small eng-muted")
        else:
            ui.label(ctx.tr("server.pin_differs")).classes("eng-small eng-muted")


def _card_secrets(ctx: UiContext, entry: ServerEntry, refresh: Callable[[], object]) -> None:
    """The card's Secrets area: names with their stored/missing status, a password field, and delete buttons.

    A value is typed into a password field, stored by the gateway (the credential store, never a file), and
    cleared from the screen at once; it is never shown again.
    """
    gw = ctx.gateway
    remote = entry.transport.remote
    with ui.column().classes("gap-1 w-full").mark(f"secrets-{entry.name}"):
        ui.label(ctx.tr("server.secrets")).classes("eng-label eng-muted")
        if not entry.secret_env:
            ui.label(ctx.tr("server.no_secrets")).classes("eng-small eng-muted")
        for stored in entry.secret_env:
            with ui.row().classes("w-full items-center no-wrap gap-2").mark(f"secret-{entry.name}-{stored}"):
                ui.label(stored).classes("eng-mono col")
                if stored in entry.secrets_stored:
                    badge(ctx.tr("settings.key_stored"), "ok")
                else:
                    badge(ctx.tr("server.secret_missing"), "warn")
                button(
                    ctx.tr("delete"),
                    kind="danger",
                    small=True,
                    on_click=_remover(ctx, entry.name, stored, refresh),
                ).mark(f"secret-delete-{entry.name}-{stored}")
        with ui.row().classes("w-full items-start gap-2 no-wrap"):
            variable = (
                ui.input(ctx.tr("server.secret_header" if remote else "server.secret_name"))
                .props("outlined dense")
                .classes("eng-mono-input")
                .mark(f"secret-name-{entry.name}")
            )
            value = (
                ui.input(ctx.tr("server.secret_value"), password=True)
                .props("outlined dense autocomplete=off")
                .classes("col")
                .mark(f"secret-value-{entry.name}")
            )

            def store() -> None:
                try:
                    gw.set_server_secret(entry.name, str(variable.value or ""), str(value.value or ""))
                except GatewayError as exc:
                    notify_error(str(exc))
                    return
                value.value = ""  # the value leaves the screen as soon as it is stored
                notify_ok(ctx)
                refresh()

            button(ctx.tr("store"), kind="secondary", small=True, icon="key", on_click=store).mark(
                f"secret-store-{entry.name}"
            )


def _test(ctx: UiContext, name: str, refresh: Callable[[], object]) -> None:
    """Test one server and say what the test found: a server that does not answer is an error shown as one,
    not a success message over a refreshed page that still says "not checked"."""
    try:
        result = ctx.gateway.test_server(name)
    except GatewayError as exc:
        notify_error(str(exc))
        return
    if result.state is ConnState.ERROR:
        notify_error(result.error or ctx.tr("server.error"))
    else:
        notify_ok(ctx)
    refresh()


def _toolset_switches(entry: ServerEntry, mark_suffix: str) -> dict[str, ui.switch]:
    """One switch per toolset the server offers (from `entry.toolset_counts`); `core` is checked and locked."""
    switches: dict[str, ui.switch] = {}
    for name, count in entry.toolset_counts:
        switch = ui.switch(f"{name} ({count})", value=name == "core" or name in entry.toolsets)
        switch.props("dense").classes("eng-mono").mark(f"toolset-{name}{mark_suffix}")
        if name == "core":
            switch.disable()
        switches[name] = switch
    return switches


def _check_result(ctx: UiContext, entry: ServerEntry, status: ServerStatus) -> None:
    """One server's Test-all result on its card: tested or not, with the reason and the pointer to Test."""
    if status.reachable is None:
        reason = status.detail or ctx.tr("server.not_tested")
        note(f"{reason} {ctx.tr('server.check_use_test')}", kind="warn").mark(f"check-{entry.name}")
    elif status.reachable:
        badge(ctx.tr("server.check_ok"), "ok").mark(f"check-{entry.name}")
    else:
        note(status.detail or ctx.tr("server.error"), kind="error").mark(f"check-{entry.name}")


def _declared_tools_card(ctx: UiContext, entry: ServerEntry, refresh: Callable[[], object]) -> None:
    """A generic-mcp card's declared tools and its Declare-a-tool form (lane 18 D5); other adapters show nothing."""
    if entry.adapter != "generic-mcp":
        return
    gw = ctx.gateway
    listed = entry.declared_tools or tuple(tool for tool in entry.tools if tool.declared)
    with ui.column().classes("gap-1 w-full").mark(f"declared-{entry.name}"):
        ui.label(ctx.tr("server.declared_title")).classes("eng-label eng-muted")
        if not listed:
            ui.label(ctx.tr("server.declared_none")).classes("eng-small eng-muted")
        for tool in listed:
            with ui.row().classes("items-center gap-2 no-wrap").mark(f"declared-tool-{entry.name}-{tool.name}"):
                mono(tool.name)
                badge(ctx.tr(f"effect.{tool.effect.value}"), "idle")
                badge(ctx.tr(f"confirm.{tool.confirm.value}"), "idle")
        with ui.row().classes("w-full items-start gap-2 no-wrap"):
            tool_name = (
                ui.input(ctx.tr("server.declare_tool"))
                .props("outlined dense")
                .classes("eng-mono-input")
                .mark(f"declare-tool-{entry.name}")
            )
            effect = (
                ui.select({e.value: ctx.tr(f"effect.{e.value}") for e in ToolEffect}, value=ToolEffect.WRITE.value)
                .props("outlined dense")
                .classes("w-32")
                .mark(f"declare-effect-{entry.name}")
            )
            confirm = (
                ui.select({c.value: ctx.tr(f"confirm.{c.value}") for c in Confirm}, value=Confirm.APPROVED.value)
                .props("outlined dense")
                .classes("w-44")
                .mark(f"declare-confirm-{entry.name}")
            )

            def declare() -> None:
                act(
                    ctx,
                    lambda: gw.declare_tool(
                        entry.name,
                        str(tool_name.value or ""),
                        ToolEffect(str(effect.value)),
                        Confirm(str(confirm.value)),
                    ),
                    refresh,
                )

            button(ctx.tr("tool.declare"), kind="secondary", small=True, on_click=declare).mark(
                f"declare-new-{entry.name}"
            )


def _server_row(
    ctx: UiContext,
    entry: ServerEntry,
    refresh: Callable[[], object],
    checked: Mapping[str, ServerStatus] | None = None,
) -> None:
    gw = ctx.gateway
    muted = "" if entry.enabled else " opacity-60"
    with ui.row().classes(f"eng-row w-full items-center no-wrap gap-3{muted}").mark(f"server-{entry.name}"):
        ui.icon("cloud" if entry.transport.remote else "terminal").classes("eng-muted text-xl")
        with ui.column().classes("gap-1 col"):
            with ui.row().classes("items-center gap-2"):
                ui.label(entry.name).classes("eng-mono text-weight-bold")
                badge(ctx.tr("server.dedicated" if entry.adapter != "generic-mcp" else "server.generic"), "idle")
                if not entry.enabled:
                    badge(ctx.tr("conn.disabled"), "idle")
                if entry.third_party:
                    badge(ctx.tr("server.third_party"), "warn")
                if entry.program:
                    badge(entry.program, "info")
            if entry.transport.remote:
                mono(ltr(_where(entry)), muted=True).classes("ellipsis")
            else:
                with details(ctx).mark(f"details-server-{entry.name}"):
                    mono(ltr(entry.command), muted=True).classes("ellipsis")
                    _pin_lines(ctx, entry)
            if entry.error:
                ui.label(entry.error).classes("eng-small is-error")
            if entry.drifted:
                ui.label(ctx.tr("server.drifted")).classes("eng-small is-error")
            if entry.test_note:
                note(entry.test_note, kind="error" if not entry.testable else "warn")
            if checked is not None and entry.name in checked:
                _check_result(ctx, entry, checked[entry.name])
            if entry.toolset_counts:
                with ui.row().classes("w-full items-center gap-x-4 gap-y-1").mark(f"toolset-switches-{entry.name}"):
                    row_switches = _toolset_switches(entry, f"-{entry.name}")

                    def save_row_toolsets() -> None:
                        chosen = [n for n, sw in row_switches.items() if sw.value and n != "core"]
                        act(ctx, lambda: gw.set_server_toolsets(entry.name, chosen), refresh)

                    button(ctx.tr("save"), kind="ghost", small=True, icon="save", on_click=save_row_toolsets).mark(
                        f"toolsets-save-{entry.name}"
                    )
            _card_secrets(ctx, entry, refresh)
            _declared_tools_card(ctx, entry, refresh)
            button(
                ctx.tr("server.pin_current"),
                kind="ghost",
                small=True,
                icon="push_pin",
                on_click=lambda: confirm(
                    ctx,
                    ctx.tr("server.pin_q", name=entry.name),
                    lambda: gw.pin_fingerprint(entry.name),
                    refresh,
                ),
            ).mark(f"pin-{entry.name}")
        with ui.column().classes("items-end gap-1"):
            conn_badge(ctx, entry.state.value)
            if entry.checked_at is not None:
                ui.label(stamp(entry.checked_at)).classes("eng-small eng-subtle")
        if gw.capabilities().enable_servers:
            ui.switch(
                value=entry.enabled,
                on_change=lambda e: act(
                    ctx, lambda: gw.set_server_enabled(entry.name, bool(e.value)), refresh, revert=True
                ),
            ).props("dense").mark(f"enable-{entry.name}")
        test_button = button(
            ctx.tr("test"),
            kind="secondary",
            small=True,
            on_click=lambda: _test(ctx, entry.name, refresh),
        ).mark(f"test-{entry.name}")
        if not entry.testable:
            test_button.disable()
        button(ctx.tr("open"), kind="ghost", small=True, on_click=go(f"/connectors/{entry.name}")).mark(
            f"open-{entry.name}"
        )


def connectors(ctx: UiContext) -> None:
    gw = ctx.gateway
    checked: dict[str, ServerStatus] = {}  # the last Test-all result, shown on each card until the next one

    @ui.refreshable
    def body() -> None:
        entries = gw.servers()

        def run_check() -> None:
            try:
                results = gw.check_servers()
            except GatewayError as exc:
                notify_error(str(exc))
                return
            checked.clear()
            checked.update({status.name: status for status in results})
            notify_ok(ctx)
            body.refresh()

        with page_header(ctx.tr("connectors.title"), ctx.tr("connectors.subtitle")), ui.row().classes("gap-2"):
            if gw.capabilities().check_all_servers:
                button(
                    ctx.tr("test_all"),
                    kind="secondary",
                    icon="network_check",
                    on_click=run_check,
                ).mark("test-all-servers")
            button(ctx.tr("connectors.add"), kind="primary", icon="add", on_click=go("/connectors/new"))
        if not entries:
            empty(ctx.tr("connectors.empty"), "dns")
            return
        connected = sum(1 for e in entries if e.state is ConnState.CONNECTED)
        ui.label(ctx.tr("connectors.count", n=connected, total=len(entries))).classes("eng-small eng-muted q-mb-sm")
        with card().classes("gap-0 q-py-sm"):
            for entry in entries:
                _server_row(ctx, entry, body.refresh, checked)
        note(ctx.tr("connectors.rules"))

    body()


def _is_remote(value: object) -> bool:
    return value in (Transport.HTTP.value, Transport.SSE.value)


def _form(ctx: UiContext, entry: ServerEntry | None) -> None:
    """Add (``entry`` is None) or change a server's section."""
    gw = ctx.gateway
    new = entry is None
    start_name, start_program = ctx.next_server if new else ("", "")
    ctx.next_server = ("", "")
    with card().classes("max-w-3xl gap-4"):
        name = (
            ui.input(ctx.tr("settings.name"), value=start_name if entry is None else entry.name)
            .props("outlined" + ("" if new else " readonly"))
            .classes("w-full eng-mono-input")
            .mark("server-name")
        )
        transport_options: dict[str, str] = {Transport.STDIO.value: ctx.tr("server.stdio")}
        if gw.capabilities().remote_servers:
            transport_options[Transport.HTTP.value] = ctx.tr("server.http")
            transport_options[Transport.SSE.value] = ctx.tr("server.sse")
        start_transport = Transport.STDIO if entry is None else entry.transport
        if start_transport.value not in transport_options:
            start_transport = Transport.STDIO
        transport = (
            ui.toggle(
                transport_options,
                value=start_transport.value,
            )
            .props("dense no-caps unelevated toggle-color=none")
            .classes("eng-seg")
            .mark("server-transport")
        )
        if len(transport_options) == 1:  # only a local program is offered: one line, no one-choice toggle
            transport.set_visibility(False)  # it stays for the fields that bind to its value
            ui.label(ctx.tr("server.stdio")).classes("eng-small eng-muted").mark("server-transport-only")
        command = (
            ui.input(ctx.tr("server.command"), value="" if entry is None else entry.command)
            .props("outlined")
            .classes("w-full eng-mono-input")
            .mark("server-command")
        )
        # Arguments may hold a credential: a server whose argument values are not carried shows them only when the
        # engineer asks, and what the gateway reveals stays in this open editor alone (never stored or logged).
        args_hidden = entry is not None and entry.args_hidden
        args_box = ui.column().classes("w-full gap-1")
        held: dict[str, ui.textarea | None] = {"field": None}
        revealed: dict[str, tuple[str, ...] | None] = {"args": None}

        def args_field(value: str) -> ui.textarea:
            with args_box:
                field = (
                    ui.textarea(ctx.tr("server.args"), value=value)
                    .props("outlined autogrow")
                    .classes("w-full eng-mono-input")
                    .mark("server-args")
                )
            held["field"] = field
            return field

        if entry is not None and args_hidden:
            with args_box:
                count = ui.label(ctx.tr("server.args_count", n=entry.arg_count)).classes("eng-small eng-muted")

                def show() -> None:
                    try:
                        shown = gw.reveal_server_args(entry.name)
                    except GatewayError as exc:
                        notify_error(str(exc))
                        return
                    revealed["args"] = shown
                    show_button.set_visibility(False)
                    count.set_visibility(False)
                    args_field("\n".join(shown))

                show_button = button(ctx.tr("server.args_show"), kind="secondary", small=True, on_click=show).mark(
                    "server-args-show"
                )
        else:
            args_field("" if entry is None else "\n".join(entry.args))
        env = (
            ui.textarea(
                ctx.tr("server.env"),
                # a variable whose value is not shown is listed by its name alone; saving keeps its stored value
                value="" if entry is None else "\n".join([*(f"{k}={v}" for k, v in entry.env.items()), *entry.env_set]),
            )
            .props("outlined autogrow")
            .classes("w-full eng-mono-input")
            .mark("server-env")
        )
        url = (
            ui.input(ctx.tr("server.url"), value="" if entry is None else entry.url)
            .props("outlined")
            .classes("w-full eng-mono-input")
            .mark("server-url")
        )
        headers = (
            ui.textarea(
                ctx.tr("server.headers"),
                value="" if entry is None else "\n".join(f"{k}: {v}" for k, v in entry.headers.items()),
            )
            .props("outlined autogrow")
            .classes("w-full eng-mono-input")
            .mark("server-headers")
        )
        for shown_field in (command, args_box, env):
            shown_field.bind_visibility_from(transport, "value", value=Transport.STDIO.value)
        if args_hidden:
            note(ctx.tr("server.args_hidden"), kind="info")
        if entry is not None and entry.env_set:
            note(ctx.tr("server.env_hidden"), kind="info")
        http_note = note(ctx.tr("server.http_note"), kind="warn")
        for shown in (url, headers, http_note):
            shown.bind_visibility_from(transport, "value", backward=_is_remote)
        toolsets = (
            ui.input(ctx.tr("server.toolsets"), value="" if entry is None else ", ".join(entry.toolsets))
            .props("outlined")
            .classes("w-full eng-mono-input")
            .mark("server-toolsets")
        )
        adapter_options = {a: a for a in SERVER_ADAPTERS}
        if entry is not None and entry.adapter not in adapter_options:
            adapter_options[entry.adapter] = entry.adapter
        start_adapter = PROGRAM_ADAPTERS.get(start_program, SERVER_ADAPTERS[0]) if entry is None else entry.adapter
        adapter = (
            ui.select(adapter_options, label=ctx.tr("server.adapter"), value=start_adapter)
            .props("outlined")
            .classes("w-full")
            .mark("server-adapter")
        )
        if entry is not None:
            adapter.disable()
        program = (
            ui.select(
                {"": ctx.tr("server.no_program"), **{p: p for p in PROGRAM_NAMES}},
                label=ctx.tr("server.program"),
                value=start_program if entry is None else entry.program,
            )
            .props("outlined")
            .classes("w-full")
            .mark("server-program")
        )
        if new:

            def _prefill_adapter() -> None:
                mapped = PROGRAM_ADAPTERS.get(str(program.value or ""))
                if mapped:
                    adapter.value = mapped

            program.on_value_change(lambda _e: _prefill_adapter())
        hint = "server.reviewed_hint" if entry is not None and entry.reviewed_edits_only else "server.secrets_hint"
        ui.label(ctx.tr(hint)).classes("eng-small eng-subtle")

        def save() -> None:
            field = held["field"]
            draft = ServerDraft(
                name=str(name.value or ""),
                transport=Transport(str(transport.value)),
                command=str(command.value or ""),
                args=() if field is None else lines(field.value),
                args_shown=revealed["args"] or (),
                env=pairs(env.value),
                keep_env=tuple(
                    n for n, v in pairs(env.value).items() if entry is not None and n in entry.env_set and not v
                ),
                keep_args=args_hidden and revealed["args"] is None,  # never revealed: kept as stored
                url=str(url.value or ""),
                headers=header_pairs(headers.value),
                toolsets=tuple(t.strip() for t in str(toolsets.value or "").split(",") if t.strip()),
                program=str(program.value or ""),
                adapter=str(adapter.value or "") if new else "",
            )
            try:
                gw.save_server(draft, new=new)
            except GatewayError as exc:
                notify_error(str(exc))
                return
            notify_ok(ctx)
            ui.navigate.to(f"/connectors/{draft.name.strip()}")

        with ui.row().classes("gap-2"):
            button(ctx.tr("save"), kind="primary", icon="save", on_click=save).mark("server-save")
            button(ctx.tr("cancel"), kind="ghost", on_click=go("/connectors"))


def connector_new(ctx: UiContext) -> None:
    page_header(ctx.tr("connectors.add"), ctx.tr("connectors.add_subtitle"), back=(ctx.tr("back"), "/connectors"))
    _form(ctx, None)


def _remover(ctx: UiContext, server: str, variable: str, refresh: Callable[[], object]) -> Callable[[], None]:
    def remove() -> None:
        act(ctx, lambda: ctx.gateway.delete_server_secret(server, variable), refresh)

    return remove


def _secrets(ctx: UiContext, entry: ServerEntry, refresh: Callable[[], object]) -> None:
    gw = ctx.gateway
    remote = entry.transport.remote
    section(ctx.tr("server.secrets"), ctx.tr("server.secrets_remote" if remote else "server.secrets_store"))
    with card().classes("max-w-3xl"):
        if not entry.secret_env:
            ui.label(ctx.tr("server.no_secrets")).classes("eng-small eng-muted")
        for stored in entry.secret_env:
            with ui.row().classes("w-full items-center no-wrap").mark(f"secret-{stored}"):
                ui.label(stored).classes("eng-mono col")
                badge(ctx.tr("settings.key_stored"), "ok")
                button(
                    ctx.tr("delete"), kind="danger", small=True, on_click=_remover(ctx, entry.name, stored, refresh)
                ).mark(f"secret-delete-{stored}")
        with ui.row().classes("w-full items-start gap-2 no-wrap"):
            variable = (
                ui.input(ctx.tr("server.secret_header" if remote else "server.secret_name"))
                .props("outlined dense")
                .classes("eng-mono-input")
                .mark("secret-name")
            )
            value = (
                ui.input(ctx.tr("server.secret_value"), password=True)
                .props("outlined dense autocomplete=off")
                .classes("col")
                .mark("secret-value")
            )

            def store() -> None:
                try:
                    gw.set_server_secret(entry.name, str(variable.value or ""), str(value.value or ""))
                except GatewayError as exc:
                    notify_error(str(exc))
                    return
                value.value = ""  # the value leaves the screen as soon as it is stored
                notify_ok(ctx)
                refresh()

            button(ctx.tr("store"), kind="secondary", icon="key", on_click=store).mark("secret-store")


def _tool_row(ctx: UiContext, entry: ServerEntry, tool: ServerTool, refresh: Callable[[], object]) -> None:
    gw = ctx.gateway
    with ui.row().classes("eng-row w-full items-center no-wrap gap-3").mark(f"tool-{tool.name}"):
        with ui.column().classes("gap-0 col"):
            ui.label(tool.name).classes("eng-mono text-weight-bold")
            if tool.description:
                ui.label(tool.description).classes("eng-small eng-muted")
        if tool.refused:
            badge(ctx.tr("tool.refused"), "error")
            return
        if not tool.declared:
            badge(ctx.tr("tool.undeclared"), "warn")
        effect = (
            ui.select({e.value: ctx.tr(f"effect.{e.value}") for e in ToolEffect}, value=tool.effect.value)
            .props("outlined dense")
            .classes("w-32")
            .mark(f"effect-{tool.name}")
        )
        approval = (
            ui.select({c.value: ctx.tr(f"confirm.{c.value}") for c in Confirm}, value=tool.confirm.value)
            .props("outlined dense")
            .classes("w-44")
            .mark(f"confirm-{tool.name}")
        )

        def declare() -> None:
            act(
                ctx,
                lambda: gw.declare_tool(
                    entry.name, tool.name, ToolEffect(str(effect.value)), Confirm(str(approval.value))
                ),
                refresh,
            )

        if not entry.reviewed_edits_only:
            button(ctx.tr("tool.declare"), kind="ghost", small=True, on_click=declare).mark(f"declare-{tool.name}")


def _toolsets(ctx: UiContext, entry: ServerEntry, refresh: Callable[[], object]) -> None:
    """Which of the server's toolsets are on; ``core`` always is. The tool list, and so the fingerprint, follows."""
    total = sum(n for _, n in entry.toolset_counts)
    listed = sum(n for t, n in entry.toolset_counts if t == "core" or t in entry.toolsets)
    section(ctx.tr("server.toolsets_title"), ctx.tr("server.toolsets_count", n=listed, total=total))
    with card().classes("gap-2"):
        with ui.row().classes("w-full gap-x-6 gap-y-1").mark("server-toolset-switches"):
            switches = _toolset_switches(entry, "")
        ui.label(ctx.tr("server.toolsets_note")).classes("eng-small eng-muted")

        def save() -> None:
            chosen = [n for n, sw in switches.items() if sw.value and n != "core"]
            act(ctx, lambda: ctx.gateway.set_server_toolsets(entry.name, chosen), refresh)

        button(ctx.tr("save"), kind="secondary", icon="save", small=True, on_click=save).mark("toolsets-save")
        if entry.catalog_commit:
            with details(ctx).mark(f"details-toolsets-{entry.name}"):
                ui.label(ctx.tr("server.catalog_source", commit=entry.catalog_commit)).classes("eng-small eng-subtle")


_EFFECT_FILTERS = ("all", "read", "write", "destructive", "attention")


def _tool_state(ctx: UiContext, tool: ServerTool) -> tuple[str, str]:
    if tool.refused:
        return ctx.tr("tool.refused"), "error"
    if not tool.declared:
        return ctx.tr("tool.undeclared"), "warn"
    if tool.destructive:
        return ctx.tr("tool.destructive"), "warn"
    return ctx.tr("tool.declared"), "ok"


def _tools(ctx: UiContext, entry: ServerEntry, refresh: Callable[[], object]) -> None:
    """Tools that need a declaration come first, each with its own controls; then every tool in one searchable
    table, where a click opens the declaration of that tool."""
    attention = [t for t in entry.tools if t.refused or not t.declared]
    if attention:
        with card().classes("gap-0 q-py-sm").mark("tools-attention"):
            for tool in attention:
                _tool_row(ctx, entry, tool, refresh)
    if not entry.tools:
        with card():
            ui.label(ctx.tr("server.no_tools")).classes("eng-small eng-muted")
        return
    toolsets = sorted({t.toolset for t in entry.tools if t.toolset})
    with card().classes("gap-2"):
        with ui.row().classes("w-full items-center gap-2 no-wrap"):
            search = (
                ui.input(placeholder=ctx.tr("tools.search")).props("outlined dense clearable").classes("col")
            ).mark("tools-search")
            kind = (
                ui.select({f: ctx.tr(f"tools.filter.{f}") for f in _EFFECT_FILTERS}, value="all")
                .props("outlined dense")
                .classes("w-40")
                .mark("tools-kind")
            )
            group = (
                ui.select({"": ctx.tr("tools.all_toolsets"), **{t: t for t in toolsets}}, value="")
                .props("outlined dense")
                .classes("w-44")
                .mark("tools-toolset")
            )
            if not toolsets:
                group.set_visibility(False)
        count = ui.label().classes("eng-small eng-muted").mark("tools-count")

        def rows() -> list[dict[str, object]]:
            needle = str(search.value or "").strip().lower()
            out: list[dict[str, object]] = []
            for tool in entry.tools:
                if needle and needle not in tool.name.lower() and needle not in tool.description.lower():
                    continue
                if group.value and tool.toolset != group.value:
                    continue
                wanted = kind.value
                if wanted == "read" and tool.effect is not ToolEffect.READ:
                    continue
                if wanted == "write" and tool.effect is not ToolEffect.WRITE:
                    continue
                if wanted == "destructive" and not tool.destructive:
                    continue
                if wanted == "attention" and tool.declared and not tool.refused:
                    continue
                state, key = _tool_state(ctx, tool)
                out.append(
                    {
                        "name": tool.name,
                        "toolset": tool.toolset or "-",
                        "effect": ctx.tr(f"effect.{tool.effect.value}"),
                        "confirm": ctx.tr(f"confirm.{tool.confirm.value}"),
                        "state": state,
                        "state_key": key,
                        "description": tool.description,
                    }
                )
            return out

        grid = table(
            [
                ("name", ctx.tr("tools.col.name")),
                ("toolset", ctx.tr("tools.col.toolset")),
                ("effect", ctx.tr("tools.col.effect")),
                ("confirm", ctx.tr("tools.col.confirm")),
                ("state", ctx.tr("col.state")),
            ],
            [],
            row_key="name",
            mono_columns=("name", "toolset"),
            clickable=True,
        ).mark("server-tools")
        grid.props(remove="hide-bottom")
        grid.pagination = {"rowsPerPage": 25}
        badge_column(grid, "state")

        def apply() -> None:
            found = rows()
            grid.rows = found
            grid.update()
            count.text = ctx.tr("tools.shown", n=len(found), total=len(entry.tools))

        for control in (search, kind, group):
            control.on_value_change(lambda _e: apply())
        apply()

        def open_tool(row: dict[str, object]) -> None:
            name = row.get("name")
            tool = next((t for t in entry.tools if t.name == name), None)
            if tool is not None:
                _declare_dialog(ctx, entry, tool, refresh)

        open_rows(grid, "name", open_tool)


def _declare_dialog(ctx: UiContext, entry: ServerEntry, tool: ServerTool, refresh: Callable[[], object]) -> None:
    with ui.dialog() as dialog, ui.card().classes("eng-raised gap-3 min-w-[28rem]").mark("tool-dialog"):
        ui.label(tool.name).classes("eng-mono text-weight-bold")
        if tool.toolset:
            badge(tool.toolset, "idle")
        if tool.description:
            ui.label(tool.description).classes("eng-body eng-muted")
        state, key = _tool_state(ctx, tool)
        badge(state, key)
        if tool.refused:
            note(ctx.tr("tool.refused_note"), kind="error")
            button(ctx.tr("close"), kind="ghost", on_click=dialog.close)
            dialog.open()
            return
        effect = (
            ui.select({e.value: ctx.tr(f"effect.{e.value}") for e in ToolEffect}, value=tool.effect.value)
            .props("outlined dense")
            .classes("w-full")
            .mark("dialog-effect")
        )
        approval = (
            ui.select({c.value: ctx.tr(f"confirm.{c.value}") for c in Confirm}, value=tool.confirm.value)
            .props("outlined dense")
            .classes("w-full")
            .mark("dialog-confirm")
        )
        if tool.destructive:
            note(ctx.tr("tool.destructive_note"), kind="warn")

        def declare() -> None:
            dialog.close()
            act(
                ctx,
                lambda: ctx.gateway.declare_tool(
                    entry.name, tool.name, ToolEffect(str(effect.value)), Confirm(str(approval.value))
                ),
                refresh,
            )

        with ui.row().classes("gap-2 justify-end w-full"):
            button(ctx.tr("cancel"), kind="ghost", on_click=dialog.close)
            if not entry.reviewed_edits_only:
                button(ctx.tr("tool.declare"), kind="primary", on_click=declare).mark("dialog-declare")
    dialog.open()


def connector(ctx: UiContext, name: str) -> None:
    gw = ctx.gateway

    @ui.refreshable
    def body() -> None:
        entry = gw.server(name)
        if entry is None:
            page_header(ctx.tr("connectors.title"), back=(ctx.tr("back"), "/connectors"))
            empty(ctx.tr("connectors.not_found"), "search_off")
            return
        with (
            page_header(
                entry.name,
                ltr(_where(entry)) if entry.transport.remote else "",
                back=(ctx.tr("back"), "/connectors"),
            ),
            ui.row().classes("items-center gap-2"),
        ):
            conn_badge(ctx, entry.state.value)
            test_button = button(
                ctx.tr("test"),
                kind="secondary",
                icon="network_check",
                on_click=lambda: _test(ctx, name, body.refresh),
            ).mark("server-test")
            if not entry.testable:
                test_button.disable()
            button(
                ctx.tr("remove"),
                kind="danger",
                icon="delete",
                on_click=lambda: confirm(
                    ctx, ctx.tr("connectors.remove_q", name=name), lambda: gw.remove_server(name), go("/connectors")
                ),
            ).mark("server-remove")
        if not entry.transport.remote:
            with details(ctx).mark(f"details-connector-{entry.name}"):
                mono(ltr(entry.command), muted=True).classes("ellipsis")
        if entry.test_note:
            note(entry.test_note, kind="error" if not entry.testable else "warn")
        if entry.error:
            note(entry.error, kind="error")
        if entry.third_party:
            note(ctx.tr("server.third_party_note"), kind="warn")

        if entry.toolset_counts:
            _toolsets(ctx, entry, body.refresh)
        section(ctx.tr("server.tools"), ctx.tr("server.tools_hint"))
        _tools(ctx, entry, body.refresh)
        with card().classes("q-mt-md"):
            with ui.row().classes("w-full items-center gap-6"):
                if not entry.reviewed_edits_only:
                    button(
                        ctx.tr("server.pin"),
                        kind="secondary",
                        icon="push_pin",
                        on_click=lambda: act(ctx, lambda: gw.pin_fingerprint(name), body.refresh),
                    ).mark("server-pin")
            if entry.drifted:
                note(ctx.tr("server.drifted"), kind="error")
            with details(ctx).mark(f"details-fingerprint-{entry.name}"), ui.row().classes("w-full items-center gap-6"):
                with ui.column().classes("gap-1 col"):
                    ui.label(ctx.tr("server.fingerprint")).classes("eng-label eng-muted")
                    mono(entry.fingerprint[:16] or "-")
                with ui.column().classes("gap-1 col"):
                    ui.label(ctx.tr("server.pinned")).classes("eng-label eng-muted")
                    mono(entry.pinned_fingerprint[:16] or "-")

        if entry.reviewed_edits_only:
            note(ctx.tr("server.reviewed_edits"), kind="info").mark("server-reviewed-note")
        else:
            _secrets(ctx, entry, body.refresh)
        section(ctx.tr("server.settings"))
        _form(ctx, entry)

    body()
