"""Decision models: which provider serves the decision model (tier 2) and the language model (tier 3), local-only
mode, and the policy of every decision point with its shadow state and evaluation (ADR-0012, spec 0005, spec 0009).

A model never decides a point until the point passes its evaluation, or the owner releases it with a written record;
until then both tiers run in shadow and the engineer answers. Phase 1 runs rules and the engineer only (ADR-0025).
"""

from __future__ import annotations

from collections.abc import Callable

from nicegui import ui

from eng_ui.context import UiContext
from eng_ui.engineering import TeamPreset
from eng_ui.gateway import ROLE_KINDS, GatewayError, PointPolicy, ProviderKind, ProviderRole, ProviderView
from eng_ui.screens._common import (
    act,
    badge,
    button,
    card,
    details,
    go,
    mono,
    note,
    notify_error,
    notify_ok,
    page_header,
    section,
)
from eng_ui.skills import SkillRole


def _role_picker(ctx: UiContext, role: ProviderRole, current: str, refresh: Callable[[], object]) -> None:
    gw = ctx.gateway
    options = {"": ctx.tr("decisions.none")}
    options.update({p.name: p.name for p in gw.providers() if p.kind in ROLE_KINDS[role]})
    with ui.column().classes("gap-1 col"):
        ui.label(ctx.tr(f"role.{role.value}")).classes("eng-label eng-muted")
        ui.label(ctx.tr(f"role.{role.value}_hint")).classes("eng-small eng-subtle")
        ui.select(
            options,
            value=current if current in options else "",
            on_change=lambda e: act(ctx, lambda: gw.assign_role(role, str(e.value or "")), refresh, revert=True),
        ).props("outlined dense").classes("w-full").mark(f"role-{role.value}")
        if role is ProviderRole.DECISION and current:
            _decision_status(ctx, next((p for p in gw.providers() if p.name == current), None))


def _decision_status(ctx: UiContext, provider: ProviderView | None) -> None:
    """How the chosen decision model answers: in shadow over the OpenAI-compatible style, with the last provider check;
    for any other style the wire format is not built yet, so it does not answer."""
    if provider is None:
        return
    if provider.kind is ProviderKind.OPENAI_COMPATIBLE:
        text = ctx.tr("role.decision_shadow", state=ctx.tr(f"conn.{provider.state.value}"))
    else:
        text = ctx.tr("role.decision_not_built", kind=ctx.tr(f"kind.{provider.kind.value}"))
    ui.label(text).classes("eng-small eng-muted").mark("role-decision-status")


def _point_card(ctx: UiContext, point: PointPolicy, refresh: Callable[[], object]) -> None:
    gw = ctx.gateway
    with card().mark(f"point-{point.point}"):
        with ui.row().classes("w-full items-start justify-between no-wrap"):
            with ui.column().classes("gap-1"):
                ui.label(point.title).classes("eng-body text-weight-bold")
            if point.shadow:
                badge(ctx.tr("decisions.shadow"), "waiting")
            else:
                badge(ctx.tr("decisions.released"), "ok")
        # The controls only offer the stricter choices (lane 18 D3): a tier that is off cannot be turned on, the
        # engineer once required cannot be un-required, and the confidence floor is the effective policy's own.
        with ui.row().classes("w-full items-center gap-4"):
            model = ui.switch(ctx.tr("tier.model"), value=point.model).mark(f"model-{point.point}")
            if not point.model:
                model.disable()
            llm = ui.switch(ctx.tr("tier.llm"), value=point.llm).mark(f"llm-{point.point}")
            if not point.llm:
                llm.disable()
            engineer = ui.switch(ctx.tr("decisions.require_engineer"), value=point.require_engineer).mark(
                f"engineer-{point.point}"
            )
            if point.require_engineer:
                engineer.disable()
        ui.label(ctx.tr("decisions.stricter_hint")).classes("eng-small eng-subtle w-full")
        with ui.row().classes("w-full gap-3 no-wrap"):
            confidence = (
                ui.number(
                    ctx.tr("decisions.min_confidence"),
                    value=point.min_confidence,
                    min=point.min_confidence,
                    max=1.0,
                    step=0.01,
                )
                .props("outlined dense")
                .classes("col")
                .mark(f"confidence-{point.point}")
            )
            t_model = (
                ui.number(
                    ctx.tr("decisions.timeout_model"),
                    value=point.timeout_ms_model,
                    min=1,
                    step=1,
                    format="%.0f",
                    suffix="ms",
                )
                .props("outlined dense")
                .classes("col")
            )
            t_llm = (
                ui.number(
                    ctx.tr("decisions.timeout_llm"),
                    value=point.timeout_ms_llm,
                    min=1,
                    step=1,
                    format="%.0f",
                    suffix="ms",
                )
                .props("outlined dense")
                .classes("col")
            )

        def save() -> None:
            try:
                gw.set_point_policy(
                    PointPolicy(
                        point.point,
                        point.title,
                        point.workflow,
                        model=bool(model.value),
                        llm=bool(llm.value),
                        min_confidence=float(confidence.value or 0),
                        timeout_ms_model=int(t_model.value or 0),
                        timeout_ms_llm=int(t_llm.value or 0),
                        require_engineer=bool(engineer.value),
                    )
                )
            except GatewayError as exc:
                notify_error(str(exc))
                return
            notify_ok(ctx)
            refresh()

        button(ctx.tr("save"), kind="secondary", icon="save", small=True, on_click=save).mark(f"save-{point.point}")

        ev = point.evaluation
        if ev is not None:
            ui.element("div").classes("eng-rule w-full")
            with ui.row().classes("w-full items-center gap-4"):
                ui.label(ctx.tr("decisions.evaluation")).classes("eng-label eng-muted")
                ui.label(ctx.tr("decisions.cases", n=ev.cases)).classes("eng-small")
                ui.label(
                    ctx.tr("decisions.agreement", v="-" if ev.agreement is None else f"{ev.agreement:.2f}")
                ).classes("eng-small")
                badge(
                    ctx.tr("decisions.eligible" if ev.eligible else "decisions.not_eligible"),
                    "ok" if ev.eligible else "idle",
                )
                for reason in ev.reasons:
                    badge(ctx.tr(f"reason.{reason}"), "idle")
        if point.shadow:
            ui.label(ctx.tr("decisions.shadow_suggestion")).classes("eng-small eng-muted w-full")
            with ui.row().classes("w-full items-start gap-2 no-wrap"):
                record = (
                    ui.input(ctx.tr("decisions.record"))
                    .props("outlined dense")
                    .classes("col")
                    .mark(f"record-{point.point}")
                )

                def release() -> None:
                    act(ctx, lambda: gw.release_point(point.point, str(record.value or "")), refresh)

                button(ctx.tr("decisions.release"), kind="danger", small=True, on_click=release).mark(
                    f"release-{point.point}"
                )
        else:
            with ui.row().classes("w-full items-center gap-2 no-wrap"):
                ui.label(ctx.tr("decisions.record_shown", record=point.released)).classes("eng-small eng-muted col")
                button(
                    ctx.tr("decisions.to_shadow"),
                    kind="secondary",
                    small=True,
                    on_click=lambda: act(ctx, lambda: gw.return_to_shadow(point.point), refresh),
                ).mark(f"shadow-{point.point}")
        with details(ctx).mark(f"details-point-{point.point}"), ui.column().classes("w-full gap-1"):
            mono(point.point)
            mono(point.workflow, muted=True)


def _team_card(ctx: UiContext, llm_provider: str, refresh: Callable[[], object]) -> None:
    """The agent team on top of the language-model role: one model does everything, or that model leads (plans, hands
    out sub-tasks, reviews) and other models execute. The leader is the language-model role above, not a second
    setting, so the two can never disagree."""
    gw = ctx.gateway
    team = gw.team()
    capable = [p.name for p in gw.providers() if p.kind in ROLE_KINDS[ProviderRole.LLM] and p.name != llm_provider]
    section(ctx.tr("team.title"), ctx.tr("team.hint"))
    with card().mark("team"):
        preset = (
            ui.toggle(
                {x.value: ctx.tr(f"preset.{x.value}") for x in TeamPreset},
                value=team.preset.value,
            )
            .props("dense no-caps unelevated")
            .classes("eng-seg")
            .mark("team-preset")
        )
        with ui.row().classes("w-full gap-6 no-wrap items-start"):
            with ui.column().classes("gap-1 col"):
                ui.label(ctx.tr("team.leader")).classes("eng-label eng-muted")
                ui.label(llm_provider or ctx.tr("decisions.none")).classes("eng-mono").mark("team-leader")
                ui.label(ctx.tr("team.leader_hint")).classes("eng-small eng-subtle")
            with ui.column().classes("gap-1 col") as executor_box:
                ui.label(ctx.tr("team.executors")).classes("eng-label eng-muted")
                executors = (
                    ui.select(capable, value=[e for e in team.executors if e in capable], multiple=True)
                    .props("outlined dense use-chips")
                    .classes("w-full")
                    .mark("team-executors")
                )
                ui.label(ctx.tr("team.executors_hint")).classes("eng-small eng-subtle")
                review = ui.switch(ctx.tr("team.review"), value=team.review).mark("team-review")
        executor_box.bind_visibility_from(preset, "value", value=TeamPreset.LEADER_EXECUTOR.value)
        enabled = [s for s in gw.skills() if s.enabled]
        with ui.row().classes("items-center gap-2").mark("team-skills"):
            ui.icon("school").classes("eng-muted")
            ui.label(
                ctx.tr(
                    "skills.team_line",
                    leader=sum(1 for s in enabled if SkillRole.LEADER in s.roles),
                    executor=sum(1 for s in enabled if SkillRole.EXECUTOR in s.roles),
                )
            ).classes("eng-small eng-muted")
            button(ctx.tr("skills.open_library"), kind="ghost", small=True, on_click=go("/skills"))
        if not llm_provider:
            note(ctx.tr("team.needs_llm"), kind="warn")

        def save() -> None:
            chosen = executors.value if isinstance(executors.value, list) else []
            try:
                gw.set_team(TeamPreset(str(preset.value)), [str(x) for x in chosen], review=bool(review.value))
            except GatewayError as exc:
                notify_error(str(exc))
                return
            notify_ok(ctx)
            refresh()

        button(ctx.tr("save"), kind="secondary", on_click=save).mark("team-save")


def decisions(ctx: UiContext) -> None:
    gw = ctx.gateway

    @ui.refreshable
    def body() -> None:
        view = gw.decisions()
        page_header(ctx.tr("decisions.title"), ctx.tr("decisions.subtitle"))
        if view.phase == 1:
            note(ctx.tr("decisions.phase1"), kind="warn")
        if not gw.capabilities().decision_wire_built:
            note(ctx.tr("decisions.wire_not_built"), kind="warn")
        section(ctx.tr("decisions.roles"))
        with card():
            with ui.row().classes("w-full gap-6 no-wrap"):
                _role_picker(ctx, ProviderRole.DECISION, view.decision_provider, body.refresh)
                _role_picker(ctx, ProviderRole.LLM, view.llm_provider, body.refresh)
            ui.switch(
                ctx.tr("decisions.local_only"),
                value=view.local_only,
                on_change=lambda e: act(ctx, lambda: gw.set_local_only(bool(e.value)), body.refresh, revert=True),
            ).mark("local-only")
            ui.label(ctx.tr("decisions.local_only_hint")).classes("eng-small eng-subtle")
            button(ctx.tr("providers.title"), kind="ghost", small=True, icon="hub", on_click=go("/providers"))
        _team_card(ctx, view.llm_provider, body.refresh)
        section(ctx.tr("decisions.points"), ctx.tr("decisions.points_hint"))
        with ui.column().classes("w-full gap-3"):
            for point in view.points:
                _point_card(ctx, point, body.refresh)

    body()
