"""Usage and cost: tokens and cost over a period, by provider, model, role and run, and the spend limit with its alert.

Cost is tokens times the engineer's own prices (providers are free, so prices are typed in on each provider's page).
A provider without a price shows its tokens and "not priced": its cost is not guessed, and a total that includes it
is a lower bound. The harness does not meter tokens yet (spec 0009 lists it as a non-goal): see docs/linking.md.
"""

from __future__ import annotations

from collections.abc import Callable

from nicegui import ui

from eng_ui.context import UiContext
from eng_ui.engineering import Budget, BudgetPeriod, grand_total
from eng_ui.gateway import GatewayError
from eng_ui.screens._common import (
    button,
    card,
    empty,
    go,
    note,
    notify_error,
    notify_ok,
    page_header,
    run_title,
    section,
)
from eng_ui.screens.run_engineering import money, usage_figures, usage_table

PERIODS = ("day", "week", "month", "all")


def _budget_card(ctx: UiContext, refresh: Callable[[], object]) -> None:
    gw = ctx.gateway
    budget = gw.budget()
    prices = {p.provider: p for p in gw.prices()}
    spent = grand_total(list(gw.usage(gw.period_start(budget.period))), prices).cost
    with card().mark("budget"):
        if budget.limit is None:
            ui.label(ctx.tr("usage.no_limit")).classes("eng-body eng-muted").mark("budget-none")
        elif not gw.capabilities().usage_recorded:
            ui.label(ctx.tr("usage.not_recorded")).classes("eng-body eng-muted").mark("budget-not-recorded")
        else:
            share = spent / budget.limit
            state = "error" if share >= 1 else ("warn" if share >= budget.warn_ratio else "ok")
            with ui.row().classes("w-full items-center justify-between"):
                ui.label(
                    ctx.tr(
                        "usage.spent_of",
                        spent=money(spent, budget.currency),
                        limit=money(budget.limit, budget.currency),
                        period=ctx.tr(f"usage.period.{budget.period.value}"),
                    )
                ).classes(f"eng-body is-{state}").mark(f"budget-{state}")
                ui.label(f"{share:.0%}").classes("eng-mono")
            with ui.element("div").classes("eng-dc-track eng-budget-track w-full"):
                ui.element("div").classes(f"eng-dc-bar is-bg-{state}").style(f"width:{min(share, 1) * 100:.0f}%")
                ui.element("div").classes("eng-dc-mark").style(f"inset-inline-start:{budget.warn_ratio * 100:.0f}%")
        with ui.row().classes("w-full items-end gap-3 no-wrap q-mt-sm"):
            limit = (
                ui.number(ctx.tr("usage.limit"), value=budget.limit, min=0, step=1)
                .props("outlined dense clearable")
                .classes("col")
                .mark("budget-limit")
            )
            period = (
                ui.select(
                    {p.value: ctx.tr(f"usage.period.{p.value}") for p in BudgetPeriod},
                    value=budget.period.value,
                    label=ctx.tr("usage.period"),
                )
                .props("outlined dense")
                .classes("col")
                .mark("budget-period")
            )
            warn = (
                ui.number(ctx.tr("usage.warn_at"), value=round(budget.warn_ratio * 100), min=1, max=100, step=5)
                .props("outlined dense suffix=%")
                .classes("col")
                .mark("budget-warn")
            )
            currency = (
                ui.input(ctx.tr("usage.currency"), value=budget.currency)
                .props("outlined dense maxlength=3")
                .classes("col")
                .mark("budget-currency")
            )

            def save() -> None:
                raw = limit.value
                try:
                    gw.set_budget(
                        Budget(
                            None if raw in (None, "") else float(raw),
                            BudgetPeriod(str(period.value)),
                            float(warn.value or 0) / 100,
                            str(currency.value or "").strip().upper(),
                        )
                    )
                except (GatewayError, ValueError) as exc:
                    notify_error(str(exc))
                    return
                notify_ok(ctx)
                refresh()

            button(ctx.tr("save"), kind="primary", icon="save", on_click=save).mark("budget-save")
        ui.label(ctx.tr("usage.limit_hint")).classes("eng-small eng-subtle")


def usage_page(ctx: UiContext) -> None:
    gw = ctx.gateway
    shown = {"period": "month"}

    @ui.refreshable
    def body() -> None:
        page_header(ctx.tr("usage.title"), ctx.tr("usage.subtitle"))
        note(ctx.tr("usage.demo_note" if ctx.demo else "usage.cost_note"))  # never "demo" on a linked screen
        ui.toggle(
            {p: ctx.tr(f"usage.period.{p}") for p in PERIODS},
            value=shown["period"],
            on_change=lambda e: pick(str(e.value)),
        ).props("dense no-caps unelevated").classes("eng-seg q-my-md").mark("usage-period")
        since = None if shown["period"] == "all" else gw.period_start(BudgetPeriod(shown["period"]))
        records = list(gw.usage(since))
        prices = {p.provider: p for p in gw.prices()}
        section(ctx.tr("usage.budget"), ctx.tr("usage.budget_hint"))
        _budget_card(ctx, body.refresh)
        if not records:
            if not gw.capabilities().usage_recorded:
                empty(ctx.tr("usage.not_recorded"), "payments")
            else:
                empty(ctx.tr("usage.none"), "payments")
            return
        section(ctx.tr("usage.total"))
        usage_figures(ctx, records, prices, "usage-total")
        section(ctx.tr("usage.by_provider"), ctx.tr("usage.by_provider_hint"))
        usage_table(ctx, records, prices, "provider", ctx.tr("eng.col.provider"), "usage-providers")
        button(ctx.tr("providers.title"), kind="ghost", small=True, icon="hub", on_click=go("/providers"))
        section(ctx.tr("usage.by_model"))
        usage_table(ctx, records, prices, "model", ctx.tr("eng.col.model"), "usage-models")
        section(ctx.tr("usage.by_role"), ctx.tr("usage.by_role_hint"))
        usage_table(ctx, records, prices, "role", ctx.tr("eng.col.role"), "usage-roles")
        section(ctx.tr("usage.by_run"))
        run_labels = {r.run_id: run_title(ctx, r) for r in gw.runs()}
        usage_table(ctx, records, prices, "run_id", ctx.tr("eng.col.run"), "usage-runs", run_labels)

    def pick(value: str) -> None:
        shown["period"] = value
        body.refresh()

    body()
