"""Run view: state, progress, each step with how it was decided, and the controls the harness accepts."""

from __future__ import annotations

from collections.abc import Callable

from nicegui import ui

from eng_ui.context import UiContext
from eng_ui.gateway import RunDetail, RunState, StepState, StepView, StopMode
from eng_ui.screens._common import (
    STEP_ICONS,
    act,
    badge,
    button,
    card,
    empty,
    go,
    note,
    page_header,
    section,
    stamp,
    state_badge,
)

_LIVE = (RunState.RUNNING, RunState.WAITING)


def _requests(ctx: UiContext, detail: RunDetail) -> None:
    """Buttons that open what waits on the engineer; the first one is the primary action."""
    targets = [
        *((ctx.tr("run.open_approval"), f"/approvals/{r}") for r in detail.approvals),
        *((ctx.tr("run.open_input"), f"/inputs/{r}") for r in detail.inputs),
    ]
    if detail.awaiting_sign_off:
        targets.append((ctx.tr("run.sign_off"), f"/runs/{detail.summary.run_id}/sign-off"))
    for i, (label, path) in enumerate(targets):
        button(
            label,
            kind="primary" if i == 0 else "secondary",
            small=True,
            on_click=go(path),
        )


def _step_row(ctx: UiContext, run_id: str, live: bool, step: StepView, refresh: Callable[[], object]) -> None:
    gw = ctx.gateway
    icon, state_class = STEP_ICONS[step.state.value]
    with ui.row().classes("eng-row w-full items-start no-wrap").mark(f"step-{step.step_id}"):
        ui.icon(icon).classes(f"{state_class} text-xl q-mt-xs")
        with ui.column().classes("gap-1 col"):
            with ui.row().classes("items-center gap-2"):
                ui.label(step.title).classes("eng-body text-weight-bold").mark("step-title")
                ui.label(ctx.tr(f"state.{step.state.value}")).classes(f"eng-small {state_class}")
            if step.detail:
                ui.label(step.detail).classes("eng-small eng-muted")
            for warning in step.warnings:
                with ui.row().classes("items-center gap-1 no-wrap is-warn"):
                    ui.icon("warning").classes("text-sm")
                    ui.label(warning).classes("eng-small")
        with ui.row().classes("items-center gap-3 no-wrap"):
            if step.tier is not None:
                badge(ctx.tr(f"tier.{step.tier.value}"), "idle")
            if step.seconds is not None:
                ui.label(f"{step.seconds:g} s").classes("eng-mono eng-muted")
            if step.state is StepState.FAILED:
                button(
                    ctx.tr("run.retry"),
                    kind="ghost",
                    icon="replay",
                    small=True,
                    on_click=lambda: act(ctx, lambda: gw.retry_step(run_id, step.step_id), refresh),
                )
            if step.state in (StepState.WAITING, StepState.PENDING) and live:
                button(
                    ctx.tr("run.take_over"),
                    kind="ghost",
                    small=True,
                    on_click=lambda: act(ctx, lambda: gw.take_over(run_id, step.step_id), refresh),
                )


def run_view(ctx: UiContext, run_id: str) -> None:
    gw = ctx.gateway

    @ui.refreshable
    def body() -> None:
        detail = gw.run(run_id)
        if detail is None:
            page_header(ctx.tr("run.title"), back=(ctx.tr("back"), "/"))
            empty(ctx.tr("run.not_found"), "search_off")
            return
        s = detail.summary
        live = s.state in _LIVE
        subtitle = f"{ctx.tr('mode.' + detail.mode.value)} · {ctx.tr('run.started')} {stamp(s.started_at)}"
        with page_header(s.title, subtitle, back=(ctx.tr("back"), "/")):
            state_badge(ctx, s.state.value)

        done = sum(1 for step in detail.steps if step.state in (StepState.DONE, StepState.SKIPPED))
        total = len(detail.steps)
        with card():
            with ui.row().classes("w-full items-center justify-between"):
                ui.label(s.model_file).classes("eng-mono")
                ui.label(ctx.tr("run.progress", done=done, total=total)).classes("eng-small eng-muted")
            with ui.element("div").classes("eng-progress w-full"):
                ui.element("div").style(f"width: {100 * done / total if total else 0:.0f}%")

            if s.state is RunState.WAITING:
                key = "run.waiting_note" if detail.approvals or detail.inputs else "run.sign_off_note"
                with note(ctx.tr(key)):
                    ui.space()
                    _requests(ctx, detail)
            elif s.state is RunState.FAILED:
                note(ctx.tr("run.failed_note"), kind="error")
            elif s.state is RunState.PAUSED:
                note(ctx.tr("run.paused_note"))

        section(ctx.tr("col.step"))
        with card().classes("gap-0 q-py-sm"):
            for step in detail.steps:
                _step_row(ctx, run_id, live, step, body.refresh)

        if live or s.state is RunState.PAUSED:
            section(ctx.tr("run.controls"))
            with ui.row().classes("gap-2"):
                if live:
                    button(
                        ctx.tr("run.pause"),
                        kind="secondary",
                        icon="pause",
                        on_click=lambda: act(ctx, lambda: gw.request_stop(run_id, StopMode.PAUSE), body.refresh),
                    )
                    button(
                        ctx.tr("run.cancel"),
                        kind="danger",
                        icon="stop",
                        on_click=lambda: act(ctx, lambda: gw.request_stop(run_id, StopMode.CANCEL), body.refresh),
                    )
                else:
                    button(
                        ctx.tr("run.resume"),
                        kind="primary",
                        icon="play_arrow",
                        on_click=lambda: act(ctx, lambda: gw.resume(run_id), body.refresh),
                    )

    body()
    ui.timer(2.0, body.refresh)  # live view; the linked gateway reads the journal on each tick
