from __future__ import annotations

from nicegui import ui

from eng_ui.context import UiContext
from eng_ui.gateway import RunState, StepState, StopMode
from eng_ui.screens._common import act, heading, subheading

_LIVE = (RunState.RUNNING, RunState.WAITING)


def run_view(ctx: UiContext, run_id: str) -> None:
    gw = ctx.gateway

    @ui.refreshable
    def body() -> None:
        detail = gw.run(run_id)
        if detail is None:
            ui.label(ctx.tr("run.not_found")).classes("eng-muted")
            return
        s = detail.summary
        heading(f"{ctx.tr('run.title')}: {s.title}")
        with ui.row().classes("items-center gap-3"):
            ui.badge(ctx.tr(f"state.{s.state.value}"))
            ui.label(f"{ctx.tr('setup.mode')}: {ctx.tr(f'mode.{detail.mode.value}')}").classes("eng-small eng-muted")
            ui.label(s.model_file).classes("eng-mono eng-muted")

        with ui.row().classes("gap-2 q-mt-sm"):
            if s.state in _LIVE:
                ui.button(
                    ctx.tr("run.pause"),
                    on_click=lambda: act(ctx, lambda: gw.request_stop(run_id, StopMode.PAUSE), body.refresh),
                ).props("outline")
                ui.button(
                    ctx.tr("run.cancel"),
                    on_click=lambda: act(ctx, lambda: gw.request_stop(run_id, StopMode.CANCEL), body.refresh),
                ).props("outline color=negative")
            if s.state is RunState.PAUSED:
                ui.button(
                    ctx.tr("run.resume"), on_click=lambda: act(ctx, lambda: gw.resume(run_id), body.refresh)
                ).props("unelevated color=primary")
            for request_id in detail.approvals:
                ui.button(
                    ctx.tr("run.open_approval"), on_click=lambda r=request_id: ui.navigate.to(f"/approvals/{r}")
                ).props("unelevated color=primary")
            for request_id in detail.inputs:
                ui.button(ctx.tr("run.open_input"), on_click=lambda r=request_id: ui.navigate.to(f"/inputs/{r}")).props(
                    "unelevated color=secondary"
                )
            if detail.awaiting_sign_off:
                ui.button(ctx.tr("run.sign_off"), on_click=lambda: ui.navigate.to(f"/runs/{run_id}/sign-off")).props(
                    "unelevated color=primary"
                )

        subheading(ctx.tr("col.step"))
        with ui.timeline(side="right" if ctx.lang == "ar" else "left").classes("w-full"):
            for step in detail.steps:
                tier = ctx.tr(f"tier.{step.tier.value}") if step.tier else ""
                seconds = f" · {step.seconds:g} s" if step.seconds is not None else ""
                with ui.timeline_entry(
                    title=step.title,
                    subtitle=f"{ctx.tr(f'state.{step.state.value}')}{' · ' + tier if tier else ''}{seconds}",
                ):
                    if step.detail:
                        ui.label(step.detail)
                    for warning in step.warnings:
                        ui.label(warning).classes("text-warning")
                    if step.state is StepState.FAILED:
                        ui.button(
                            ctx.tr("run.retry"),
                            on_click=lambda sid=step.step_id: act(
                                ctx, lambda: gw.retry_step(run_id, sid), body.refresh
                            ),
                        ).props("flat dense")
                    if step.state in (StepState.WAITING, StepState.PENDING) and s.state in _LIVE:
                        ui.button(
                            ctx.tr("run.take_over"),
                            on_click=lambda sid=step.step_id: act(ctx, lambda: gw.take_over(run_id, sid), body.refresh),
                        ).props("flat dense")

    body()
    ui.timer(2.0, body.refresh)  # live view; the linked gateway reads the journal on each tick
