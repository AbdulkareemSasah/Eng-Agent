"""Model providers: add any provider by its API style (OpenAI-compatible, Anthropic-compatible, or the TypeSafe Jev
API) with a free base address, key and model; store or delete its key, test it in its style, and see which decision
role it serves. There is no fixed list of providers.

Keys go to the system key store (Windows Credential Manager through keyring, spec 0009 section 4.4): never into
``harness.toml``, a log or the journal, and never back onto the screen.
"""

from __future__ import annotations

from collections.abc import Callable

from nicegui import ui

from eng_ui.context import UiContext
from eng_ui.engineering import Price, grand_total
from eng_ui.gateway import TEST_REQUESTS, GatewayError, ProviderDraft, ProviderKind, ProviderView
from eng_ui.screens._common import (
    act,
    badge,
    button,
    card,
    confirm,
    conn_badge,
    details,
    empty,
    go,
    mono,
    note,
    notify_error,
    notify_ok,
    page_header,
    section,
)
from eng_ui.screens.run_engineering import money


def _int(value: object) -> int | None:
    try:
        return int(float(str(value)))
    except TypeError, ValueError:
        return None


def _roles_of(ctx: UiContext, name: str) -> list[str]:
    d = ctx.gateway.decisions()
    return [role for role, p in (("decision", d.decision_provider), ("llm", d.llm_provider)) if p == name]


def _provider_row(ctx: UiContext, p: ProviderView, refresh: Callable[[], object]) -> None:
    gw = ctx.gateway
    with ui.row().classes("eng-row w-full items-center no-wrap gap-3").mark(f"provider-{p.name}"):
        ui.icon("hub").classes("eng-muted text-xl")
        with ui.column().classes("gap-1 col"):
            with ui.row().classes("items-center gap-2"):
                ui.label(p.name).classes("eng-mono text-weight-bold")
                badge(ctx.tr(f"kind.{p.kind.value}"), "idle")
                if p.local:
                    badge(ctx.tr("provider.local"), "info")
                for role in _roles_of(ctx, p.name):
                    badge(ctx.tr(f"role.{role}"), "ok")
            mono(f"{p.model} · {p.base_url}", muted=True).classes("ellipsis")
            if p.error:
                ui.label(ctx.tr(f"perr.{p.error}")).classes("eng-small is-error")
        if not p.local:
            badge(
                ctx.tr("settings.key_stored" if p.key_stored else "settings.key_missing"),
                "ok" if p.key_stored else "warn",
            )
        conn_badge(ctx, p.state.value)
        button(
            ctx.tr("test"),
            kind="secondary",
            small=True,
            on_click=lambda: act(ctx, lambda: gw.test_provider(p.name), refresh),
        ).mark(f"ptest-{p.name}")
        button(ctx.tr("open"), kind="ghost", small=True, on_click=go(f"/providers/{p.name}")).mark(f"popen-{p.name}")


def providers(ctx: UiContext) -> None:
    gw = ctx.gateway

    @ui.refreshable
    def body() -> None:
        with page_header(ctx.tr("providers.title"), ctx.tr("providers.subtitle")):
            button(ctx.tr("providers.add"), kind="primary", icon="add", on_click=go("/providers/new"))
        items = gw.providers()
        if not items:
            empty(ctx.tr("providers.empty"), "hub")
        else:
            with card().classes("gap-0 q-py-sm"):
                for p in items:
                    _provider_row(ctx, p, body.refresh)
        note(ctx.tr("providers.keys_note"))
        note(ctx.tr("providers.phase_note"))

    body()


def _form(ctx: UiContext, p: ProviderView | None) -> None:
    gw = ctx.gateway
    new = p is None
    with card().classes("max-w-3xl gap-4"):
        name = (
            ui.input(ctx.tr("settings.name"), value="" if p is None else p.name)
            .props("outlined" + ("" if new else " readonly"))
            .classes("w-full eng-mono-input")
            .mark("provider-name")
        )
        kind = (
            ui.select(
                {k.value: ctx.tr(f"kind.{k.value}") for k in ProviderKind},
                label=ctx.tr("provider.kind"),
                value=(ProviderKind.OPENAI_COMPATIBLE if p is None else p.kind).value,
            )
            .props("outlined")
            .classes("w-full")
            .mark("provider-kind")
        )
        url = (
            ui.input(ctx.tr("settings.base_url"), value="" if p is None else p.base_url)
            .props("outlined")
            .classes("w-full eng-mono-input")
            .mark("provider-url")
        )
        local = ui.switch(ctx.tr("provider.local_switch"), value=False if p is None else p.local).mark("provider-local")
        with ui.row().classes("w-full gap-3 no-wrap"):
            model = (
                ui.input(ctx.tr("settings.model"), value="" if p is None else p.model)
                .props("outlined")
                .classes("col eng-mono-input")
                .mark("provider-model")
            )
            version = (
                ui.input(ctx.tr("provider.model_version"), value="" if p is None else p.model_version)
                .props("outlined")
                .classes("col eng-mono-input")
                .mark("provider-version")
            )
        with ui.row().classes("w-full gap-3 no-wrap"):
            timeout = (
                ui.number(
                    ctx.tr("provider.timeout"),
                    value=None if p is None else p.request_timeout_ms,
                    min=1,
                    step=1,
                    format="%.0f",
                    suffix="ms",
                )
                .props("outlined")
                .classes("col")
                .mark("provider-timeout")
            )
            tokens = (
                ui.number(
                    ctx.tr("provider.tokens"),
                    value=None if p is None else p.max_output_tokens,
                    min=1,
                    step=1,
                    format="%.0f",
                )
                .props("outlined")
                .classes("col")
                .mark("provider-tokens")
            )
        ui.label(ctx.tr("provider.timeout_hint")).classes("eng-small eng-subtle")
        anthropic = note(ctx.tr("provider.anthropic_note"), kind="warn")
        anthropic.bind_visibility_from(kind, "value", value=ProviderKind.ANTHROPIC_COMPATIBLE.value)

        def save() -> None:
            draft = ProviderDraft(
                name=str(name.value or ""),
                kind=ProviderKind(str(kind.value)),
                base_url=str(url.value or ""),
                model=str(model.value or ""),
                model_version=str(version.value or ""),
                request_timeout_ms=_int(timeout.value),
                max_output_tokens=_int(tokens.value),
                local=bool(local.value),
            )
            try:
                gw.save_provider(draft, new=new)
            except GatewayError as exc:
                notify_error(str(exc))
                return
            notify_ok(ctx)
            ui.navigate.to(f"/providers/{draft.name.strip()}")

        with ui.row().classes("gap-2"):
            button(ctx.tr("save"), kind="primary", icon="save", on_click=save).mark("provider-save")
            button(ctx.tr("cancel"), kind="ghost", on_click=go("/providers"))


def provider_new(ctx: UiContext) -> None:
    page_header(ctx.tr("providers.add"), ctx.tr("providers.add_subtitle"), back=(ctx.tr("back"), "/providers"))
    _form(ctx, None)


def provider(ctx: UiContext, name: str) -> None:
    gw = ctx.gateway

    @ui.refreshable
    def body() -> None:
        p = next((x for x in gw.providers() if x.name == name), None)
        if p is None:
            page_header(ctx.tr("providers.title"), back=(ctx.tr("back"), "/providers"))
            empty(ctx.tr("providers.not_found"), "search_off")
            return
        with (
            page_header(p.name, f"{p.model} · {p.base_url}", back=(ctx.tr("back"), "/providers")),
            ui.row().classes("items-center gap-2"),
        ):
            conn_badge(ctx, p.state.value)
            button(
                ctx.tr("test"),
                kind="secondary",
                icon="network_check",
                on_click=lambda: act(ctx, lambda: gw.test_provider(name), body.refresh),
            ).mark("provider-test")
            button(
                ctx.tr("remove"),
                kind="danger",
                icon="delete",
                on_click=lambda: confirm(
                    ctx, ctx.tr("providers.remove_q", name=name), lambda: gw.remove_provider(name), go("/providers")
                ),
            ).mark("provider-remove")
        request = TEST_REQUESTS[p.kind].format(base=p.base_url.rstrip("/"))
        with details(ctx):
            ui.label(ctx.tr("provider.test_request", request=request)).classes("eng-small eng-muted eng-mono").mark(
                "provider-test-request"
            )
        if p.error:
            note(ctx.tr(f"perr.{p.error}"), kind="error")
        elif p.state.value == "connected":
            note(ctx.tr("provider.ok"))

        section(ctx.tr("settings.key"), ctx.tr("providers.keys_store"))
        with card().classes("max-w-3xl"):
            if p.local:
                ui.label(ctx.tr("provider.local_no_key")).classes("eng-small eng-muted")
            with ui.row().classes("w-full items-center gap-2 no-wrap"):
                badge(
                    ctx.tr("settings.key_stored" if p.key_stored else "settings.key_missing"),
                    "ok" if p.key_stored else "warn",
                )
                key = (
                    ui.input(ctx.tr("provider.new_key"), password=True)
                    .props("outlined dense autocomplete=off")
                    .classes("col")
                    .mark("provider-key")
                )

                def store() -> None:
                    try:
                        gw.set_key(name, str(key.value or ""))
                    except GatewayError as exc:
                        notify_error(str(exc))
                        return
                    key.value = ""
                    notify_ok(ctx)
                    body.refresh()

                button(ctx.tr("store"), kind="secondary", icon="key", on_click=store).mark("provider-store")
                if p.key_stored:
                    button(
                        ctx.tr("delete"),
                        kind="danger",
                        small=True,
                        on_click=lambda: act(ctx, lambda: gw.delete_key(name), body.refresh),
                    ).mark("provider-delete-key")

        _price_card(ctx, p, body.refresh)

        section(ctx.tr("server.settings"))
        _form(ctx, p)

    body()


def _price_card(ctx: UiContext, p: ProviderView, refresh: Callable[[], object]) -> None:
    """The engineer's price for this provider's model, per million tokens, and what the provider used: providers are
    free, so their prices are typed in, never looked up."""
    gw = ctx.gateway
    price = next((x for x in gw.prices() if x.provider == p.name), None)
    currency_now = price.currency if price else gw.budget().currency
    section(ctx.tr("price.title"), ctx.tr("price.hint"))
    with card().classes("max-w-3xl").mark("provider-price"):
        if price is None:
            note(ctx.tr("price.none"), kind="warn").mark("price-none")
        with ui.row().classes("w-full items-end gap-3 no-wrap"):
            inp = (
                ui.number(ctx.tr("price.input"), value=price.input_per_mtok if price else None, min=0, step=0.01)
                .props("outlined dense")
                .classes("col")
                .mark("price-input")
            )
            out = (
                ui.number(ctx.tr("price.output"), value=price.output_per_mtok if price else None, min=0, step=0.01)
                .props("outlined dense")
                .classes("col")
                .mark("price-output")
            )
            currency = (
                ui.input(ctx.tr("usage.currency"), value=currency_now)
                .props("outlined dense maxlength=3")
                .classes("col-2")
                .mark("price-currency")
            )

            def save() -> None:
                if inp.value is None or out.value is None:
                    notify_error(ctx.tr("price.both"))
                    return
                try:
                    gw.set_price(
                        Price(
                            p.name,
                            p.model,
                            float(inp.value),
                            float(out.value),
                            str(currency.value or "").strip().upper(),
                        )
                    )
                except GatewayError as exc:
                    notify_error(str(exc))
                    return
                notify_ok(ctx)
                refresh()

            button(ctx.tr("save"), kind="secondary", on_click=save).mark("price-save")
            if price is not None:
                button(
                    ctx.tr("price.clear"),
                    kind="ghost",
                    small=True,
                    on_click=lambda: act(ctx, lambda: gw.clear_price(p.name), refresh),
                ).mark("price-clear")
        used = [r for r in gw.usage() if r.provider == p.name]
        if used:
            prices = {x.provider: x for x in gw.prices()}
            total = grand_total(used, prices)
            cost = money(total.cost, currency_now) if price else ctx.tr("eng.usage.unpriced", n=total.unpriced)
            ui.label(
                ctx.tr(
                    "price.used",
                    input=f"{total.input_tokens:,}",
                    output=f"{total.output_tokens:,}",
                    calls=total.calls,
                    cost=cost,
                )
            ).classes("eng-small eng-muted").mark("price-used")
        button(ctx.tr("usage.title"), kind="ghost", small=True, icon="payments", on_click=go("/usage"))
