"""What the project remembers (lane 22): the open project's memory on its page, visible and correctable.

The facts he stated, each with its source (his message, or his correction) and time; the decisions; the files and what
each is; and what was done with its run. A current fact can be corrected (his new words are a new statement; the old
one stays, marked corrected) or forgotten (marked, never deleted). The agent uses current facts only.
"""

from collections.abc import Callable

from nicegui import ui

from eng_ui.context import UiContext
from eng_ui.gateway import GatewayError, MemoryFact, MemoryView
from eng_ui.screens._common import act, badge, button, card, confirm, section

MEMORY_ANCHOR = "memory"


def _source(ctx: UiContext, fact: MemoryFact) -> str:
    kind, _, number = fact.source.rpartition(" ")
    key = "memory.correction" if kind.endswith("correction") else "memory.turn"
    return ctx.tr(key, n=number)


def _fact_row(ctx: UiContext, fact: MemoryFact, n: int, refresh: Callable[[], object], *, editable: bool) -> None:
    gw = ctx.gateway
    standing = fact.state == "current"
    with ui.column().classes("w-full gap-1 q-py-xs").mark(f"memory-fact-{n}"):
        with ui.row().classes("w-full items-start no-wrap gap-2"):
            ui.label(fact.text).classes("eng-body col" + ("" if standing else " eng-muted")).props('dir="auto"').style(
                "" if standing else "text-decoration: line-through"
            )
            if not standing:
                badge(ctx.tr(f"memory.{fact.state}"), "idle").mark(f"memory-state-{n}")
        ui.label(f"{_source(ctx, fact)} · {fact.at[:16].replace('T', ' ')}").classes("eng-small eng-muted")
        if not (editable and standing):
            return
        with ui.row().classes("gap-2"):
            words = ui.input(ctx.tr("memory.new_words"), value=fact.text).props("outlined dense").classes("w-96")
            words.mark(f"memory-words-{n}")
            button(
                ctx.tr("memory.correct"),
                kind="secondary",
                small=True,
                on_click=lambda: act(ctx, lambda: gw.correct_fact(fact.text, str(words.value or "")), refresh),
            ).mark(f"memory-correct-{n}")
            button(
                ctx.tr("memory.forget"),
                kind="ghost",
                small=True,
                on_click=lambda: confirm(ctx, ctx.tr("memory.forget_q"), lambda: gw.forget_fact(fact.text), refresh),
            ).mark(f"memory-forget-{n}")


def memory_section(ctx: UiContext, refresh: Callable[[], object]) -> None:
    """The open project's memory, under its own heading; nothing when the gateway keeps none (the demo)."""
    try:
        view: MemoryView = ctx.gateway.project_memory()
    except GatewayError:
        return
    ui.element("a").props(f'id="{MEMORY_ANCHOR}"')
    section(ctx.tr("memory.title"), ctx.tr("memory.hint"))
    with card().classes("gap-3").mark("project-memory"):
        ui.label(ctx.tr("memory.facts")).classes("eng-label")
        if not view.facts:
            ui.label(ctx.tr("memory.none")).classes("eng-small eng-muted")
        for n, fact in enumerate(view.facts):
            _fact_row(ctx, fact, n, refresh, editable=True)
        ui.label(ctx.tr("memory.decisions")).classes("eng-label")
        if not view.decisions:
            ui.label(ctx.tr("memory.none")).classes("eng-small eng-muted")
        for n, decision in enumerate(view.decisions):
            _fact_row(ctx, decision, 1000 + n, refresh, editable=False)
        ui.label(ctx.tr("memory.files")).classes("eng-label")
        if not view.files:
            ui.label(ctx.tr("memory.none")).classes("eng-small eng-muted")
        for path, what in view.files:
            with ui.row().classes("w-full gap-2 no-wrap"):
                ui.label(path).classes("eng-mono eng-small")
                ui.label(what).classes("eng-small eng-muted col").props('dir="auto"')
        ui.label(ctx.tr("memory.done")).classes("eng-label")
        if not view.done:
            ui.label(ctx.tr("memory.none")).classes("eng-small eng-muted")
        for done in view.done:
            with ui.row().classes("w-full gap-2 items-center no-wrap"):
                ui.label(done.what).classes("eng-small col").props('dir="auto"')
                if done.run_id:
                    ui.link(ctx.tr("memory.open_run"), f"/runs/{done.run_id}").classes("eng-small")
