"""MCP servers: the list, adding any server (stdio or HTTP), editing, secret values, testing, the tool list with
its declarations, and the pinned fingerprint (ADR-0037, ADR-0038).

A server is untrusted until its tools are declared: an undeclared tool counts as a write that needs approval, an
escape hatch is never allowed, and a run refuses a server whose tool list no longer matches the pinned fingerprint.
"""

from __future__ import annotations

from collections.abc import Callable

from nicegui import ui

from eng_ui.context import UiContext
from eng_ui.demo_system import PROGRAM_NAMES
from eng_ui.gateway import Confirm, ConnState, GatewayError, ServerDraft, ServerEntry, ServerTool, ToolEffect, Transport
from eng_ui.screens._common import (
    act,
    badge,
    button,
    card,
    confirm,
    conn_badge,
    empty,
    go,
    header_pairs,
    lines,
    mono,
    note,
    notify_error,
    notify_ok,
    page_header,
    pairs,
    section,
    stamp,
)


def _where(entry: ServerEntry) -> str:
    return entry.url if entry.transport.remote else entry.command


def _server_row(ctx: UiContext, entry: ServerEntry, refresh: Callable[[], object]) -> None:
    gw = ctx.gateway
    with ui.row().classes("eng-row w-full items-center no-wrap gap-3").mark(f"server-{entry.name}"):
        ui.icon("cloud" if entry.transport.remote else "terminal").classes("eng-muted text-xl")
        with ui.column().classes("gap-1 col"):
            with ui.row().classes("items-center gap-2"):
                ui.label(entry.name).classes("eng-mono text-weight-bold")
                badge(ctx.tr("server.dedicated" if entry.adapter != "generic-mcp" else "server.generic"), "idle")
                if entry.third_party:
                    badge(ctx.tr("server.third_party"), "warn")
                if entry.program:
                    badge(entry.program, "info")
            mono(_where(entry), muted=True).classes("ellipsis")
            if entry.error:
                ui.label(entry.error).classes("eng-small is-error")
            if entry.drifted:
                ui.label(ctx.tr("server.drifted")).classes("eng-small is-error")
        with ui.column().classes("items-end gap-1"):
            conn_badge(ctx, entry.state.value)
            if entry.checked_at is not None:
                ui.label(stamp(entry.checked_at)).classes("eng-small eng-subtle")
        ui.switch(
            value=entry.enabled,
            on_change=lambda e: act(
                ctx, lambda: gw.set_server_enabled(entry.name, bool(e.value)), refresh, revert=True
            ),
        ).props("dense").mark(f"enable-{entry.name}")
        button(
            ctx.tr("test"),
            kind="secondary",
            small=True,
            on_click=lambda: act(ctx, lambda: gw.test_server(entry.name), refresh),
        ).mark(f"test-{entry.name}")
        button(ctx.tr("open"), kind="ghost", small=True, on_click=go(f"/connectors/{entry.name}")).mark(
            f"open-{entry.name}"
        )


def connectors(ctx: UiContext) -> None:
    gw = ctx.gateway

    @ui.refreshable
    def body() -> None:
        entries = gw.servers()
        with page_header(ctx.tr("connectors.title"), ctx.tr("connectors.subtitle")), ui.row().classes("gap-2"):
            button(
                ctx.tr("test_all"),
                kind="secondary",
                icon="network_check",
                on_click=lambda: act(ctx, gw.check_servers, body.refresh),
            )
            button(ctx.tr("connectors.add"), kind="primary", icon="add", on_click=go("/connectors/new"))
        if not entries:
            empty(ctx.tr("connectors.empty"), "dns")
            return
        connected = sum(1 for e in entries if e.state is ConnState.CONNECTED)
        ui.label(ctx.tr("connectors.count", n=connected, total=len(entries))).classes("eng-small eng-muted q-mb-sm")
        with card().classes("gap-0 q-py-sm"):
            for entry in entries:
                _server_row(ctx, entry, body.refresh)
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
        transport = (
            ui.toggle(
                {
                    Transport.STDIO.value: ctx.tr("server.stdio"),
                    Transport.HTTP.value: ctx.tr("server.http"),
                    Transport.SSE.value: ctx.tr("server.sse"),
                },
                value=(Transport.STDIO if entry is None else entry.transport).value,
            )
            .props("dense no-caps unelevated toggle-color=none")
            .classes("eng-seg")
            .mark("server-transport")
        )
        command = (
            ui.input(ctx.tr("server.command"), value="" if entry is None else entry.command)
            .props("outlined")
            .classes("w-full eng-mono-input")
            .mark("server-command")
        )
        args = (
            ui.textarea(ctx.tr("server.args"), value="" if entry is None else "\n".join(entry.args))
            .props("outlined autogrow")
            .classes("w-full eng-mono-input")
            .mark("server-args")
        )
        env = (
            ui.textarea(
                ctx.tr("server.env"),
                value="" if entry is None else "\n".join(f"{k}={v}" for k, v in entry.env.items()),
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
        for field in (command, args, env):
            field.bind_visibility_from(transport, "value", value=Transport.STDIO.value)
        http_note = note(ctx.tr("server.http_note"), kind="warn")
        for shown in (url, headers, http_note):
            shown.bind_visibility_from(transport, "value", backward=_is_remote)
        toolsets = (
            ui.input(ctx.tr("server.toolsets"), value="" if entry is None else ", ".join(entry.toolsets))
            .props("outlined")
            .classes("w-full eng-mono-input")
            .mark("server-toolsets")
        )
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
        ui.label(ctx.tr("server.secrets_hint")).classes("eng-small eng-subtle")

        def save() -> None:
            draft = ServerDraft(
                name=str(name.value or ""),
                transport=Transport(str(transport.value)),
                command=str(command.value or ""),
                args=lines(args.value),
                env=pairs(env.value),
                url=str(url.value or ""),
                headers=header_pairs(headers.value),
                toolsets=tuple(t.strip() for t in str(toolsets.value or "").split(",") if t.strip()),
                program=str(program.value or ""),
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

        button(ctx.tr("tool.declare"), kind="ghost", small=True, on_click=declare).mark(f"declare-{tool.name}")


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
            page_header(entry.name, _where(entry), back=(ctx.tr("back"), "/connectors")),
            ui.row().classes("items-center gap-2"),
        ):
            conn_badge(ctx, entry.state.value)
            button(
                ctx.tr("test"),
                kind="secondary",
                icon="network_check",
                on_click=lambda: act(ctx, lambda: gw.test_server(name), body.refresh),
            ).mark("server-test")
            button(
                ctx.tr("remove"),
                kind="danger",
                icon="delete",
                on_click=lambda: confirm(
                    ctx, ctx.tr("connectors.remove_q", name=name), lambda: gw.remove_server(name), go("/connectors")
                ),
            ).mark("server-remove")
        if entry.error:
            note(entry.error, kind="error")
        if entry.third_party:
            note(ctx.tr("server.third_party_note"), kind="warn")

        section(ctx.tr("server.tools"), ctx.tr("server.tools_hint"))
        with card().classes("gap-0 q-py-sm"):
            if not entry.tools:
                ui.label(ctx.tr("server.no_tools")).classes("eng-small eng-muted q-pa-sm")
            for tool in entry.tools:
                _tool_row(ctx, entry, tool, body.refresh)
        with card().classes("q-mt-md"):
            with ui.row().classes("w-full items-center gap-6"):
                with ui.column().classes("gap-1 col"):
                    ui.label(ctx.tr("server.fingerprint")).classes("eng-label eng-muted")
                    mono(entry.fingerprint[:16] or "-")
                with ui.column().classes("gap-1 col"):
                    ui.label(ctx.tr("server.pinned")).classes("eng-label eng-muted")
                    mono(entry.pinned_fingerprint[:16] or "-")
                button(
                    ctx.tr("server.pin"),
                    kind="primary",
                    icon="push_pin",
                    on_click=lambda: act(ctx, lambda: gw.pin_fingerprint(name), body.refresh),
                ).mark("server-pin")
            if entry.drifted:
                note(ctx.tr("server.drifted"), kind="error")

        _secrets(ctx, entry, body.refresh)
        section(ctx.tr("server.settings"))
        _form(ctx, entry)

    body()
