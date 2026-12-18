"""The engineering panels of a run: what the agent changed in the model, what came out of the analysis and the design,
each check with its calculation step by step and the calculation note, the programs and the model revisions, how the
agent worked (who works now, the leader's plan and the executor's work, the raw tool calls, where every value came
from, where it stopped and why, the timeline), quantities, schedules and alternatives, and what the run cost.

Every value on these panels comes from the gateway (P1): the panels format and color, never compute an engineering
value. The ratio colors are a display band only (``NEAR_LIMIT``), not a design limit.
"""

from __future__ import annotations

import html
import re
from collections.abc import Callable, Sequence

from nicegui import ui

from eng_ui.context import UiContext
from eng_ui.engineering import (
    Actor,
    Alternatives,
    CalcTrace,
    CheckStatus,
    Handoff,
    HandoffKind,
    Price,
    RunEngineering,
    Severity,
    SourceKind,
    UsageRecord,
    Verdict,
    grand_total,
    totals,
)
from eng_ui.gateway import AuditEntry, GatewayError, RunDetail
from eng_ui.i18n import counted, event_word, source_word
from eng_ui.i18n_requests import shown as harness_text
from eng_ui.screens._common import (
    badge,
    badge_column,
    button,
    card,
    details,
    empty,
    go,
    linked_or_note,
    mono,
    note,
    notify_error,
    notify_ok,
    number,
    remember_name,
    run_title,
    section,
    stamp,
    step_title,
    table,
)

NEAR_LIMIT = 0.85  # display band: from here to 1.0 a ratio shows amber; not a design value
STATUS_STATE = {
    CheckStatus.PASSED: "ok",
    CheckStatus.FAILED: "error",
    CheckStatus.NEEDS_ENGINEER: "waiting",
    CheckStatus.NOT_APPLICABLE: "idle",
    CheckStatus.ERROR: "error",
}
SEVERITY_STATE = {Severity.INFO: "info", Severity.WARNING: "warn", Severity.ERROR: "error"}
SOURCE_STATE = {
    SourceKind.ENGINEER: "ok",
    SourceKind.CODE: "info",
    SourceKind.MODEL: "info",
    SourceKind.TEMPLATE: "idle",
    SourceKind.RULE: "idle",
    SourceKind.LLM: "warn",
}
ACTOR_ICONS = {
    Actor.LEADER: "account_tree",
    Actor.EXECUTOR: "construction",
    Actor.ENGINE: "settings",
    Actor.ENGINEER: "person",
    Actor.HOST: "desktop_windows",
}
HANDOFF_ICONS = {
    HandoffKind.PLAN: "map",
    HandoffKind.SUBTASK: "assignment",
    HandoffKind.RESULT: "task_alt",
    HandoffKind.REVIEW: "fact_check",
}
TABS = ("overview", "deliverables", "activity", "usage")


def ratio_state(ratio: float | None) -> str:
    """The preview's own band, where a segment carries a ratio and no status or limit of its own."""
    if ratio is None:
        return "idle"
    if ratio > 1.0:
        return "error"
    return "warn" if ratio >= NEAR_LIMIT else "ok"


# The color of every status, named one by one: a status added later has no color until it is given one here (a test
# fails when this mapping does not name every status), so nothing falls through to green.
STATUS_BAND: dict[CheckStatus, str] = {
    CheckStatus.PASSED: "ok",  # amber near the row's own limit, below
    CheckStatus.FAILED: "error",
    CheckStatus.ERROR: "error",
    CheckStatus.NEEDS_ENGINEER: "warn",
    CheckStatus.NOT_APPLICABLE: "idle",
}


def ratio_band(ratio: float | None, status: CheckStatus | None, ratio_limit: float | None) -> str:
    """A ratio's color from the row's own status: green only for a pass, amber for a pass near the row's own limit
    or a row that needs the engineer, red for a failure or an error, none without a status or for an unknown one."""
    if status is None:
        return "idle"
    band = STATUS_BAND.get(status, "idle")
    if band == "ok" and ratio is not None and ratio_limit is not None and ratio >= NEAR_LIMIT * ratio_limit:
        return "warn"
    return band


def _ratio_cells(
    ratio: float | None, status: CheckStatus | None = None, ratio_limit: float | None = None
) -> dict[str, object]:
    """The cells a ratio bar needs: the number, its color and the bar's width (a ratio of 1.25 fills the bar)."""
    if ratio is None:
        return {"ratio": "", "ratio_key": ratio_band(ratio, status, ratio_limit), "ratio_pct": 0}
    return {
        "ratio": f"{ratio:.2f}",
        "ratio_key": ratio_band(ratio, status, ratio_limit),
        "ratio_pct": round(min(ratio / 1.25, 1) * 100),
    }


def ratio_column(grid: ui.table, column: str = "ratio") -> None:
    """Draw a ratio cell as a bar in its state color with the number; the limit (1.0) is the mark at 80 %."""
    grid.add_slot(
        f"body-cell-{column}",
        f"""
        <q-td :props="props">
          <div class="eng-dc" v-if="props.value !== ''">
            <div class="eng-dc-track"><div :class="'eng-dc-bar is-bg-' + props.row.{column}_key"
              :style="{{width: props.row.{column}_pct + '%'}}"></div><div class="eng-dc-limit"></div></div>
            <span :class="'eng-mono is-' + props.row.{column}_key">{{{{ props.value }}}}</span>
          </div>
        </q-td>
        """,
    )


def _status_cells(ctx: UiContext, status: CheckStatus | None) -> dict[str, object]:
    """A row's status as given; a row the harness gave no status shows that, never one worked out here."""
    if status is None:
        return {"status": ctx.tr("cstatus.absent"), "status_key": "idle"}
    return {"status": ctx.tr(f"cstatus.{status.value}"), "status_key": STATUS_STATE[status]}


def _delta(before: float | None, after: float | None, digits: int = 2) -> str:
    if before is None or after is None:
        return ""
    change = after - before
    return f"{change:+.{digits}f}" if change else "0"


def _figure(ctx: UiContext, label: str, value: str, state: str = "", mark: str = "") -> None:
    with ui.column().classes("eng-figure gap-0") as box:
        ui.label(label).classes("eng-label eng-muted")
        ui.label(value).classes("eng-h2" + (f" is-{state}" if state else ""))
    if mark:
        box.mark(mark)


def _empty(ctx: UiContext, what: str) -> None:
    empty(ctx.tr("eng.nothing", what=ctx.tr(what)), "hourglass_empty")


# ---- changes ---------------------------------------------------------------------------------------------------------
def changes_panel(ctx: UiContext, run_id: str, e: RunEngineering) -> None:
    if not e.changes:
        _empty(ctx, "eng.tab.changes")
        return
    agent = sum(1 for c in e.changes if c.by == "agent")
    with ui.row().classes("gap-6 q-mb-md"):
        _figure(ctx, ctx.tr("eng.changes.count"), str(len(e.changes)), mark="changes-count")
        _figure(ctx, ctx.tr("eng.changes.by_agent"), str(agent))
        _figure(
            ctx,
            ctx.tr("eng.changes.by_engineer"),
            str(len(e.changes) - agent),
            "warn" if agent < len(e.changes) else "",
        )
        _figure(ctx, ctx.tr("eng.changes.members"), str(len({c.member for c in e.changes})))
    rows: list[dict[str, object]] = [
        {
            "id": f"{c.member}:{c.prop}:{i}",
            "member": c.member,
            "kind": c.member_kind,
            "prop": c.prop,
            "before": f"{c.before} {c.unit}".strip(),
            "after": f"{c.after} {c.unit}".strip(),
            "by": ctx.tr(f"eng.by.{c.by}"),
            "by_key": "warn" if c.by == "engineer" else "info",
            "step": c.step_id,
        }
        for i, c in enumerate(e.changes)
    ]
    grid = table(
        [
            ("member", ctx.tr("eng.col.member")),
            ("kind", ctx.tr("eng.col.kind")),
            ("prop", ctx.tr("eng.col.property")),
            ("before", ctx.tr("eng.col.before")),
            ("after", ctx.tr("eng.col.after")),
            ("by", ctx.tr("eng.col.by")),
            ("step", ctx.tr("col.step")),
        ],
        rows,
        row_key="id",
        mono_columns=("member", "before", "after", "step"),
    ).mark("changes-table")
    badge_column(grid, "by")
    if any(c.by == "engineer" for c in e.changes):
        note(ctx.tr("eng.changes.engineer_note"), kind="warn")
    found = linked_or_note(ctx, lambda: ctx.gateway.previews(run_id))
    models = [p for p in found or () if p.kind.value == "model"]
    if models:
        button(
            ctx.tr("eng.changes.open_model"),
            kind="ghost",
            icon="view_in_ar",
            small=True,
            on_click=go(f"/previews/{models[0].preview_id}"),
        ).mark("changes-model")


# ---- results ---------------------------------------------------------------------------------------------------------
def results_panel(ctx: UiContext, e: RunEngineering) -> None:
    if not (e.members or e.drifts or e.limits or e.messages):
        _empty(ctx, "eng.tab.results")
        return
    designed = [m for m in e.members if m.ratio is not None]
    worst = max(designed, key=lambda m: m.ratio or 0.0) if designed else None
    failing = sum(1 for m in e.members if m.status is CheckStatus.FAILED)
    drift = max(e.drifts, key=lambda d: d.ratio) if e.drifts else None  # the largest given ratio; nothing divided
    with ui.row().classes("gap-6 q-mb-md"):
        if worst is not None:
            _figure(
                ctx,
                ctx.tr("eng.results.governing"),
                f"{worst.ratio:.2f} · {worst.member}",
                ratio_band(worst.ratio, worst.status, worst.ratio_limit),
                "results-governing",
            )
        _figure(ctx, ctx.tr("eng.results.failing"), str(failing), "error" if failing else "ok", "results-failing")
        if drift is not None:
            _figure(
                ctx,
                ctx.tr("eng.results.drift"),
                f"{drift.ratio:.4f} / {drift.limit:.3f}",
                STATUS_STATE[drift.status] if drift.status is not None else "idle",
                "results-drift",
            )
    if e.members:
        section(ctx.tr("eng.results.members"), ctx.tr("eng.results.band", near=f"{NEAR_LIMIT:.2f}"))
        members_card = card().classes("q-pa-sm eng-scroll-card")
        rows: list[dict[str, object]] = [
            {
                "id": m.member,
                "member": m.member,
                "kind": m.member_kind,
                "story": m.story,
                "section": m.section,
                **_ratio_cells(m.ratio, m.status, m.ratio_limit),
                "before": f"{m.ratio_before:.2f}" if m.ratio_before is not None else "",
                "delta": _delta(m.ratio_before, m.ratio),
                "status": ctx.tr(f"cstatus.{m.status.value}"),
                "status_key": STATUS_STATE[m.status],
                "combo": m.combo,
                "check": m.check_id,
            }
            for m in e.members
        ]
        with members_card:
            grid = table(
                [
                    ("member", ctx.tr("eng.col.member")),
                    ("story", ctx.tr("eng.col.story")),
                    ("section", ctx.tr("eng.col.section")),
                    ("ratio", ctx.tr("eng.col.dc")),
                    ("before", ctx.tr("eng.col.before")),
                    ("delta", ctx.tr("eng.col.delta")),
                    ("status", ctx.tr("eng.col.status")),
                    ("combo", ctx.tr("eng.col.combo")),
                    ("check", ctx.tr("eng.col.source")),
                ],
                rows,
                row_key="id",
                mono_columns=("member", "section", "before", "delta", "combo"),
                wrap_columns=("check",),
                pin_first=True,
            ).mark("results-members")
        ratio_column(grid)
        badge_column(grid, "status")
    if e.drifts:
        section(ctx.tr("eng.results.drifts"), e.drifts[0].limit_ref)
        rows = [
            {
                "id": f"{d.story}-{d.direction}",
                "story": d.story,
                "direction": d.direction,
                "drift": f"{d.ratio:.4f}",
                "limit": f"{d.limit:.3f}",
                "before": f"{d.ratio_before:.4f}" if d.ratio_before is not None else "",
                **_status_cells(ctx, d.status),
            }
            for d in e.drifts
        ]
        grid = table(
            [
                ("story", ctx.tr("eng.col.story")),
                ("direction", ctx.tr("eng.col.direction")),
                ("drift", ctx.tr("eng.col.drift")),
                ("limit", ctx.tr("eng.col.limit")),
                ("before", ctx.tr("eng.col.before")),
                ("status", ctx.tr("eng.col.status")),
            ],
            rows,
            row_key="id",
            mono_columns=("drift", "limit", "before"),
        ).mark("results-drifts")
        badge_column(grid, "status")
    if e.limits:
        section(ctx.tr("eng.results.limits"))
        rows = [
            {
                "id": f"{x.quantity}-{i}",
                "quantity": ctx.tr(f"eng.qty.{x.quantity}"),
                "location": x.location,
                "value": f"{number(x.value)} {x.unit}",
                "limit": f"{number(x.limit)} {x.unit}",
                **_ratio_cells(x.ratio, x.status, None),
                "ref": x.limit_ref,
                "program": f"{x.program} · {x.combo}".strip(" ·"),
                **_status_cells(ctx, x.status),
            }
            for i, x in enumerate(e.limits)
        ]
        grid = table(
            [
                ("quantity", ctx.tr("eng.col.quantity")),
                ("location", ctx.tr("eng.col.location")),
                ("value", ctx.tr("eng.col.value")),
                ("limit", ctx.tr("eng.col.limit")),
                ("ratio", ctx.tr("eng.col.used")),
                ("status", ctx.tr("eng.col.status")),
                ("program", ctx.tr("eng.col.program")),
                ("ref", ctx.tr("eng.col.limit_ref")),
            ],
            rows,
            row_key="id",
            mono_columns=("value", "limit", "location"),
            wrap_columns=("ref",),
        ).mark("results-limits")
        ratio_column(grid)
        badge_column(grid, "status")
    if e.messages:
        messages_table(ctx, e)


def messages_table(ctx: UiContext, e: RunEngineering) -> None:
    section(ctx.tr("eng.messages"), ctx.tr("eng.messages_hint"))
    rows: list[dict[str, object]] = [
        {
            "id": f"m{i}",
            "program": m.program,
            "severity": ctx.tr(f"severity.{m.severity.value}"),
            "severity_key": SEVERITY_STATE[m.severity],
            "text": m.text,
            "subject": m.subject,
            "code": m.code,
            "step": m.step_id,
        }
        for i, m in enumerate(e.messages)
    ]
    grid = table(
        [
            ("severity", ctx.tr("eng.col.severity")),
            ("program", ctx.tr("eng.col.program")),
            ("text", ctx.tr("eng.col.message")),
            ("subject", ctx.tr("eng.col.member")),
            ("code", ctx.tr("eng.col.code")),
            ("step", ctx.tr("col.step")),
        ],
        rows,
        row_key="id",
        mono_columns=("subject", "code", "step"),
        wrap_columns=("text",),
    ).mark("host-messages")
    badge_column(grid, "severity")


# ---- checks and calculations ----------------------------------------------------------------------------------------
# The order an engineer reads them in: what failed or errored, what needs the engineer, then what passed. This only
# orders the rows; every status is the harness's own.
ATTENTION_ORDER: dict[CheckStatus, int] = {
    CheckStatus.FAILED: 0,
    CheckStatus.ERROR: 1,
    CheckStatus.NEEDS_ENGINEER: 2,
    CheckStatus.PASSED: 3,
    CheckStatus.NOT_APPLICABLE: 4,
}


def attention_first(verdicts: Sequence[Verdict]) -> list[Verdict]:
    """The verdicts with failures and those that need the engineer first, each group in the harness's order."""
    return sorted(verdicts, key=lambda v: ATTENTION_ORDER.get(v.status, len(ATTENTION_ORDER)))


def _verdict_rows(ctx: UiContext, verdicts: Sequence[Verdict]) -> list[dict[str, object]]:
    return [
        {
            "id": f"{v.check_id}:{v.subject}",
            "check": v.check_id,
            "title": v.title,
            "code": f"{v.code} {v.clause}".strip(),
            "subject": v.subject,
            "demand": f"{v.demand:g} {v.unit}".strip() if v.demand is not None else "",
            "capacity": f"{v.capacity:g} {v.unit}".strip() if v.capacity is not None else "",
            **_ratio_cells(v.ratio, v.status, v.ratio_limit),
            **_status_cells(ctx, v.status),
            "source": ctx.tr(f"eng.vsource.{v.source}"),
            "note": v.note,
        }
        for v in verdicts
    ]


def check_line(trace: CalcTrace, code: str) -> str:
    """The calculation note's check line: demand against capacity, the clause, and the outcome, each as given. The
    sign follows the harness's own status (at most for a pass, over for a failure); a part not given is left out."""
    outcome = "not given by the harness" if trace.status is None else _OUTCOME.get(trace.status, trace.status.value)
    parts: list[str] = []
    if trace.demand or trace.capacity:
        sign = {CheckStatus.PASSED: "≤", CheckStatus.FAILED: ">"}.get(trace.status) if trace.status else None
        parts.append(f"{trace.demand} {sign or 'vs'} {trace.capacity}".strip())
    cited = f"{code} {trace.clause}".strip()
    if cited:
        parts.append(f"({cited})")
    return " ".join([*parts, f"→ {outcome}"])


_OUTCOME = {CheckStatus.PASSED: "OK", CheckStatus.FAILED: "NOT OK"}


def _ltr(element: ui.element) -> ui.element:
    """Formulas, numbers and symbols read left to right on an Arabic page too."""
    return element.props('dir="ltr"').classes("eng-ltr")


def trace_body(ctx: UiContext, trace: CalcTrace, code: str, *, refs: bool = True) -> None:
    """One check of one member, step by step: inputs, cited constants, each step with its formula, the numbers put in,
    the result and its clause, then the check line, the assumptions and what the check does not cover."""
    state = STATUS_STATE[trace.status] if trace.status is not None else "idle"
    with ui.column().classes("w-full gap-3"):
        for key, values in (("eng.calc.inputs", trace.inputs), ("eng.calc.constants", trace.constants)):
            if not values:
                continue
            ui.label(ctx.tr(key)).classes("eng-label eng-muted")
            table(
                [
                    ("symbol", ctx.tr("eng.col.symbol")),
                    ("value", ctx.tr("eng.col.value")),
                    ("unit", ctx.tr("eng.col.unit")),
                    ("source", ctx.tr("eng.col.source")),
                ],
                [
                    {"id": f"{key}{i}", "symbol": v.symbol, "value": v.value, "unit": v.unit, "source": v.source}
                    for i, v in enumerate(values)
                ],
                row_key="id",
                mono_columns=("symbol", "value", "unit"),
            )
        if trace.steps:
            ui.label(ctx.tr("eng.calc.steps")).classes("eng-label eng-muted")
        with ui.column().classes("w-full gap-1 eng-calc").mark(f"steps-{trace.trace_id}"):
            for step in trace.steps:
                with _ltr(ui.row().classes("eng-calc-row w-full items-baseline no-wrap gap-3")):
                    ui.label(step.symbol).classes("eng-mono text-weight-bold eng-calc-symbol")
                    with ui.column().classes("gap-0 col"):
                        ui.label(f"= {step.formula}").classes("eng-mono eng-small eng-muted")
                        if step.substituted:
                            ui.label(f"= {step.substituted}").classes("eng-mono eng-small")
                        ui.label(f"= {step.value} {step.unit}".rstrip()).classes("eng-mono text-weight-bold")
                    if step.source:
                        mono(step.source, muted=True).classes("eng-small")
        with ui.row().classes(f"eng-inset w-full items-center gap-2 is-{state}").mark(f"line-{trace.trace_id}"):
            ui.icon("rule").classes("text-lg")
            _ltr(ui.label(check_line(trace, code)).classes("eng-mono"))
        for key, lines, css in (
            ("eng.calc.assumptions", trace.assumptions, "eng-small"),
            ("eng.calc.gaps", trace.gaps, "eng-small is-warn"),
            ("eng.calc.messages", trace.messages, "eng-small eng-mono"),
        ):
            if lines:
                ui.label(ctx.tr(key)).classes("eng-label eng-muted")
                for line in lines:
                    ui.label(f"· {line}").classes(css)
        if refs:  # a verdict shows the trace's refs in its own Details, so there is one Details per item
            with details(ctx).mark(f"details-trace-{trace.trace_id}"):
                mono(trace.check_id, muted=True)
                mono(trace.trace_id, muted=True)


def trace_view(ctx: UiContext, trace: CalcTrace, code: str) -> None:
    """A trace no verdict cites, behind its own expander."""
    title = " · ".join(p for p in (trace.title or trace.check_id, trace.subject) if p)
    with ui.expansion(title, icon="functions").classes("w-full eng-expansion").mark(f"trace-{trace.trace_id}"):
        with ui.row().classes("items-center gap-2"):
            state = STATUS_STATE[trace.status] if trace.status is not None else "idle"
            badge(ctx.tr("cstatus.absent") if trace.status is None else ctx.tr(f"cstatus.{trace.status.value}"), state)
        trace_body(ctx, trace, code)


def checks_summary(ctx: UiContext, e: RunEngineering) -> None:
    """One line per verdict set: how many checks, and how many pass, fail or need the engineer, as the harness
    counted them. Without the harness's counts the line says so; the verdicts are not counted here."""
    if not e.check_counts:
        note(ctx.tr("eng.checks.no_counts"), kind="warn").mark("checks-summary-none")
        return
    for i, c in enumerate(e.check_counts):
        failing = c.of(CheckStatus.FAILED) + c.of(CheckStatus.ERROR)
        kind = "error" if failing else ("warn" if c.of(CheckStatus.NEEDS_ENGINEER) else "info")
        with ui.row().classes(f"eng-inset w-full items-center gap-3 eng-note-{kind}").mark(f"checks-summary-{i}"):
            ui.label(ctx.tr("eng.checks.summary", counted=counted(c.total, "check", ctx.lang))).classes(
                "eng-body text-weight-medium"
            )
            for status in (CheckStatus.FAILED, CheckStatus.ERROR, CheckStatus.NEEDS_ENGINEER, CheckStatus.PASSED,
                           CheckStatus.NOT_APPLICABLE):  # fmt: skip
                n = c.of(status)
                if n or status in (CheckStatus.FAILED, CheckStatus.NEEDS_ENGINEER, CheckStatus.PASSED):
                    badge(f"{n} {ctx.tr(f'cstatus.{status.value}')}", STATUS_STATE[status] if n else "idle").mark(
                        f"checks-{status.value}"
                    )
            if c.source and len(e.check_counts) > 1:
                mono(c.source, muted=True).classes("eng-small")


def _verdict_header(ctx: UiContext, v: Verdict) -> None:
    state = STATUS_STATE[v.status]
    with ui.row().classes("w-full items-center no-wrap gap-3"):
        badge(ctx.tr(f"cstatus.{v.status.value}"), state).classes("eng-ready-state")
        with ui.column().classes("gap-0 col"):
            with ui.row().classes("items-baseline gap-2"):
                mono(v.subject)
                ui.label(v.title or v.check_id).classes("eng-body")
                if v.code or v.clause:
                    ui.label(f"{v.code} {v.clause}".strip()).classes("eng-small eng-muted")
            figures = [
                f"{ctx.tr('eng.col.demand')} {v.demand:g} {v.unit}".strip() if v.demand is not None else "",
                f"{ctx.tr('eng.col.capacity')} {v.capacity:g} {v.unit}".strip() if v.capacity is not None else "",
                f"{ctx.tr('eng.col.limit')} {v.ratio_limit:g}" if v.ratio_limit is not None else "",
            ]
            shown = [f for f in figures if f]
            if shown:
                _ltr(ui.label(" · ".join(shown)).classes("eng-small eng-mono eng-muted"))
        if v.ratio is not None:
            ui.label(f"{v.ratio:.2f}").classes(
                f"eng-mono text-weight-bold is-{ratio_band(v.ratio, v.status, v.ratio_limit)}"
            )


def _verdict_item(ctx: UiContext, v: Verdict, trace: CalcTrace | None) -> None:
    """One verdict: its status, governing values and ratio as given; its calculation and its refs behind a click."""
    with ui.expansion().classes("w-full eng-expansion eng-verdict").mark(f"verdict-{v.check_id}-{v.subject}") as item:
        with item.add_slot("header"):
            _verdict_header(ctx, v)
        body = ui.column().classes("w-full gap-2")

    filled = {"done": False}

    def fill() -> None:  # the calculation is drawn when the engineer opens the verdict, once
        if filled["done"] or not item.value:
            return
        filled["done"] = True
        with body:
            if v.note:
                note(v.note, kind="warn" if v.status is not CheckStatus.PASSED else "info")
            if trace is not None:
                trace_body(ctx, trace, v.code, refs=False)
            else:
                ui.label(ctx.tr("eng.calc.no_trace")).classes("eng-small eng-subtle")
            with details(ctx).mark(f"details-verdict-{v.check_id}-{v.subject}"):
                calc = trace.check_id if trace is not None and trace.check_id != v.check_id else ""
                for ref in (v.check_id, calc, v.trace_id, v.combo, ctx.tr(f"eng.vsource.{v.source}")):
                    if ref:
                        mono(ref, muted=True)

    item.on_value_change(lambda _e: fill())


def checks_panel(ctx: UiContext, run_id: str, e: RunEngineering) -> None:
    if not e.verdicts:
        _empty(ctx, "eng.tab.checks")
        return
    with ui.row().classes("w-full items-start justify-between no-wrap gap-4 q-mb-sm"):
        with ui.column().classes("col gap-2"):
            checks_summary(ctx, e)
        button(
            ctx.tr("eng.calc.note"),
            kind="secondary",
            icon="calculate",
            small=True,
            on_click=go(f"/runs/{run_id}/calc-note"),
        ).mark("calc-note-open")
    present = [s for s in ATTENTION_ORDER if any(v.status is s for v in e.verdicts)]
    shown = {"status": "all"}
    traces = {t.trace_id: t for t in e.traces}

    @ui.refreshable
    def listing() -> None:
        picked = [v for v in attention_first(e.verdicts) if shown["status"] in ("all", v.status.value)]
        with ui.column().classes("w-full gap-1").mark("checks-list"):
            for v in picked:
                _verdict_item(ctx, v, traces.get(v.trace_id))

    options = {"all": ctx.tr("eng.filter.all")} | {s.value: ctx.tr(f"cstatus.{s.value}") for s in present}

    def pick(value: object) -> None:
        shown["status"] = str(value)
        listing.refresh()

    ui.toggle(options, value="all", on_change=lambda ev: pick(ev.value)).props("dense no-caps unelevated").classes(
        "eng-seg q-mb-sm"
    ).mark("checks-filter")
    listing()
    cited = {v.trace_id for v in e.verdicts if v.trace_id}
    loose = [t for t in e.traces if t.trace_id not in cited]
    if loose:
        section(ctx.tr("eng.calc.title"), ctx.tr("eng.calc.hint"))
        with card().classes("gap-1"):
            for trace in loose:
                trace_view(ctx, trace, "")


def _note_labels(ctx: UiContext) -> dict[str, str]:
    keys = ("eng.calc.note", "eng.calc.basis", "eng.calc.summary", "eng.calc.inputs", "eng.calc.constants",
            "eng.calc.steps", "eng.calc.assumptions", "eng.calc.gaps", "eng.calc.messages", "eng.col.member",
            "col.check", "col.clause", "eng.col.dc", "eng.col.status", "eng.col.value", "eng.col.source",
            "eng.calc.demo", "run.draft")  # fmt: skip
    return {k: ctx.tr(k) for k in keys}


def calc_note_html(ctx: UiContext, detail: RunDetail, e: RunEngineering) -> str:
    """The calculation note as one HTML file in the interface's language and direction: the design basis it used, the
    verdicts with failures first, then every trace in order, step by step, the harness's own text kept as given. A
    draft until the run is signed; the signed note comes from sasaah-calc-note when linked."""
    esc = html.escape
    t = _note_labels(ctx)
    s = detail.summary
    rtl = ctx.lang == "ar"
    signed = (
        f"{esc(ctx.tr('eng.calc.signed_by', name=detail.signed_by))} {detail.signed_at:%Y-%m-%d %H:%M}"
        if detail.signed_by and detail.signed_at
        else esc(t["run.draft"])
    )
    codes = {v.trace_id: v.code for v in e.verdicts if v.trace_id}
    parts = [
        f"<!DOCTYPE html><html lang='{ctx.lang}' dir='{'rtl' if rtl else 'ltr'}'><head><meta charset='utf-8'>",
        f"<title>{esc(t['eng.calc.note'])}: {esc(run_title(ctx, s))}</title>",
        "<style>body{font-family:sans-serif;max-width:900px;margin:auto;line-height:1.5}"
        "td,th{border:1px solid #ccc;padding:4px 8px;text-align:start}table{border-collapse:collapse;margin:6px 0}"
        ".m{font-family:monospace;direction:ltr;unicode-bidi:isolate}.ok{color:#15803d}.bad{color:#b91c1c}"
        "section{break-inside:avoid}@media print{body{max-width:none}}</style>",
        "</head><body>",
    ]

    def q(text: str) -> str:
        """The calc library's own engineering text, quoted as written: marked English, left to right (lane 22)."""
        latin = re.search(r"[A-Za-z]{2,}\S*\s+\S*[A-Za-z]{2,}", text) and not re.search(r"[؀-ۿ]", text)
        return f"<span lang='en' dir='ltr'>{esc(text)}</span>" if ctx.lang == "ar" and latin else esc(text)

    def known(name: str) -> str:
        """A basis name in his words when the request texts know it; otherwise quoted as the source wrote it."""
        said = harness_text(name, ctx.lang)
        return esc(said) if said != name else q(name)

    if ctx.demo:
        parts.append(f"<p><strong>{esc(t['eng.calc.demo'])}</strong></p>")
    parts += [
        f"<h1>{esc(t['eng.calc.note'])}: {esc(run_title(ctx, s))}</h1>",
        f"<p class='m'>{esc(s.run_id)} · {esc(s.model_file)} · {esc(detail.template_id)}</p><p>{signed}</p>",
    ]
    if e.assumptions:
        parts.append(f"<h2>{esc(t['eng.calc.basis'])}</h2><table>")
        parts += [
            f"<tr><td>{known(a.name)}</td>"
            f"<td class='m'>{esc(harness_text(str(a.value), ctx.lang))} {esc(a.unit)}</td>"
            f"<td>{q(a.detail)}</td></tr>"
            for a in e.assumptions
        ]
        parts.append("</table>")
    if e.verdicts:
        parts.append(
            f"<h2>{esc(t['eng.calc.summary'])}</h2><table><tr><th>{esc(t['eng.col.member'])}</th>"
            f"<th>{esc(t['col.check'])}</th><th>{esc(t['col.clause'])}</th><th>{esc(t['eng.col.dc'])}</th>"
            f"<th>{esc(t['eng.col.status'])}</th></tr>"
        )
        for v in attention_first(e.verdicts):
            ratio = f"{v.ratio:.3f}" if v.ratio is not None else ""
            parts.append(
                f"<tr><td class='m'>{esc(v.subject)}</td><td>{q(v.title or v.check_id)}</td>"
                f"<td>{q(f'{v.code} {v.clause}'.strip())}</td><td class='m'>{ratio}</td>"
                f"<td>{esc(ctx.tr(f'cstatus.{v.status.value}'))}</td></tr>"
            )
        parts.append("</table>")
    for trace in e.traces:
        heading = " · ".join(p for p in (trace.title or trace.check_id, trace.subject) if p)
        parts.append(f"<section><h2>{q(heading)}</h2>")
        for key, values in (("eng.calc.inputs", trace.inputs), ("eng.calc.constants", trace.constants)):
            if not values:
                continue
            parts.append(f"<h3>{esc(t[key])}</h3><table>")
            parts += [
                f"<tr><td class='m'>{esc(v.symbol)}</td><td class='m'>{esc(v.value)} {esc(v.unit)}</td>"
                f"<td>{q(v.source)}</td></tr>"
                for v in values
            ]
            parts.append("</table>")
        if trace.steps:
            parts.append(f"<h3>{esc(t['eng.calc.steps'])}</h3><table>")
            for st in trace.steps:
                lines = [f"= {esc(st.formula)}"] + ([f"= {esc(st.substituted)}"] if st.substituted else [])
                lines.append(f"<b>= {esc(st.value)} {esc(st.unit)}</b>")
                parts.append(
                    f"<tr><td class='m'>{esc(st.symbol)}</td><td class='m'>{'<br>'.join(lines)}</td>"
                    f"<td>{q(st.source)}</td></tr>"
                )
            parts.append("</table>")
        css = "ok" if trace.status is CheckStatus.PASSED else ("bad" if trace.status is not None else "")
        parts.append(f"<p class='m {css}'>{q(check_line(trace, codes.get(trace.trace_id, '')))}</p>")
        for key, said in (
            ("eng.calc.assumptions", trace.assumptions),
            ("eng.calc.gaps", trace.gaps),
            ("eng.calc.messages", trace.messages),
        ):
            if said:
                parts.append(f"<p>{esc(t[key])}: " + q("; ".join(said)) + "</p>")
        parts.append("</section>")
    parts.append("</body></html>")
    return "".join(parts)


def calc_note_page(ctx: UiContext, run_id: str) -> None:
    """The calculation note as a page the engineer reads and prints: the design basis it used, the verdicts with
    failures first, then every trace in order, step by step, each text as the harness gave it. A print stylesheet
    leaves only the note on paper; the same note downloads as one HTML file."""
    from eng_ui.screens._common import page_header  # the header is the page's own, the panels do not use it

    gw = ctx.gateway
    detail = gw.run(run_id)
    if detail is None:
        page_header(ctx.tr("eng.calc.note"), back=(ctx.tr("back"), "/"))
        empty(ctx.tr("run.not_found"), "search_off")
        return
    e = linked_or_note(ctx, lambda: gw.run_engineering(run_id))
    if e is None:
        return

    def download() -> None:
        ui.download.content(calc_note_html(ctx, detail, e), f"{run_id}-calc-note.html", media_type="text/html")

    with (
        page_header(ctx.tr("eng.calc.note"), crumb=(run_title(ctx, detail.summary), f"/runs/{run_id}")),
        ui.row().classes("items-center gap-2 eng-no-print"),
    ):
        badge(ctx.tr("run.draft") if detail.draft else ctx.tr("run.signed"), "waiting" if detail.draft else "ok")
        button(
            ctx.tr("eng.calc.print"), kind="primary", icon="print", small=True,
            on_click=lambda: ui.run_javascript("window.print()"),
        ).mark("calc-note-print")  # fmt: skip
        button(ctx.tr("eng.calc.download"), kind="secondary", icon="download", small=True, on_click=download).mark(
            "calc-note-download"
        )
    if not (e.traces or e.verdicts or e.assumptions):
        _empty(ctx, "eng.calc.title")
        return
    codes = {v.trace_id: v.code for v in e.verdicts if v.trace_id}
    with card().classes("gap-4 eng-print-page").mark("calc-note"):
        with ui.column().classes("w-full gap-0"):
            ui.label(f"{ctx.tr('eng.calc.note')}: {run_title(ctx, detail.summary)}").classes("eng-h1")
            ui.label(
                ctx.tr("eng.calc.signed_by", name=detail.signed_by) if detail.signed_by else ctx.tr("run.draft")
            ).classes("eng-small eng-muted")
            if ctx.demo:
                ui.label(ctx.tr("eng.calc.demo")).classes("eng-small is-warn")
        if e.assumptions:
            with ui.column().classes("w-full gap-2 eng-print-keep").mark("calc-note-basis"):
                ui.label(ctx.tr("eng.calc.basis")).classes("eng-h2")
                table(
                    [
                        ("name", ctx.tr("eng.calc.basis_field")),
                        ("value", ctx.tr("eng.col.value")),
                        ("source", ctx.tr("eng.col.source")),
                    ],
                    [
                        {
                            "id": a.name,
                            "name": harness_text(a.name, ctx.lang),
                            "value": f"{harness_text(str(a.value), ctx.lang)} {a.unit}".strip(),
                            "source": a.detail,
                        }
                        for a in e.assumptions
                    ],
                    row_key="id",
                    mono_columns=("value",),
                    wrap_columns=("source",),
                )
        if e.verdicts:
            with ui.column().classes("w-full gap-2 eng-print-keep").mark("calc-note-summary"):
                ui.label(ctx.tr("eng.calc.summary")).classes("eng-h2")
                checks_summary(ctx, e)
                rows = [
                    r | {"title": f"{r['title'] or r['check']} · {r['code']}".strip(" ·"), "against": " / ".join(
                        str(x) for x in (r["demand"], r["capacity"]) if x)}
                    for r in _verdict_rows(ctx, attention_first(e.verdicts))
                ]  # fmt: skip
                grid = table(
                    [
                        ("subject", ctx.tr("eng.col.member")),
                        ("title", ctx.tr("col.check")),
                        ("against", f"{ctx.tr('eng.col.demand')} / {ctx.tr('eng.col.capacity')}"),
                        ("ratio", ctx.tr("eng.col.dc")),
                        ("status", ctx.tr("eng.col.status")),
                    ],
                    rows,
                    row_key="id",
                    mono_columns=("subject", "against", "ratio"),
                    wrap_columns=("title", "against"),
                ).mark("calc-note-verdicts")
                badge_column(grid, "status")
        for trace in e.traces:
            heading = " · ".join(p for p in (trace.title or trace.check_id, trace.subject) if p)
            with ui.column().classes("w-full gap-2 eng-print-keep").mark(f"calc-note-trace-{trace.trace_id}"):
                ui.element("div").classes("eng-rule w-full")
                ui.label(heading).classes("eng-h2")
                trace_body(ctx, trace, codes.get(trace.trace_id, ""))


# ---- programs and revisions -----------------------------------------------------------------------------------------
def programs_panel(
    ctx: UiContext,
    run_id: str,
    e: RunEngineering,
    refresh: Callable[[], object],
    *,
    messages: bool = True,
) -> None:
    """`messages=False` leaves the host messages to the Activity timeline, which already lists them."""
    if not (e.programs or e.revisions):
        _empty(ctx, "eng.tab.programs")
        return
    if e.programs:
        section(ctx.tr("eng.programs.sync"), ctx.tr("eng.programs.sync_hint"))
        with ui.row().classes("w-full items-stretch no-wrap gap-2 eng-flow").mark("programs-flow"):
            for i, p in enumerate(e.programs):
                if i:
                    ui.icon("arrow_forward").classes("eng-muted self-center eng-flip text-xl")
                with card().classes("col gap-2").mark(f"program-{p.program}"):
                    with ui.row().classes("items-center justify-between w-full"):
                        ui.label(p.program).classes("eng-h2")
                        badge(
                            ctx.tr("conn.connected" if p.connected else "eng.programs.offline"),
                            "ok" if p.connected else "idle",
                        )
                    with ui.row().classes("items-center gap-2"):
                        badge(
                            ctx.tr("eng.programs.in_sync" if p.in_sync else "eng.programs.out_of_sync"),
                            "ok" if p.in_sync else "warn",
                        ).mark(f"sync-{p.program}-{'yes' if p.in_sync else 'no'}")
                        if p.revision is not None:
                            mono(ctx.tr("eng.programs.revision", n=p.revision))
                        if p.dirty:
                            badge(ctx.tr("eng.programs.dirty"), "warn")
                    if p.synced_from:
                        ui.label(ctx.tr("eng.programs.from", source=p.synced_from)).classes("eng-small eng-muted")
                    if p.note:
                        ui.label(p.note).classes("eng-small" + ("" if p.in_sync else " is-warn"))
                    with details(ctx).mark(f"details-program-{p.program}"), ui.column().classes("w-full gap-1"):
                        mono(p.model_file, muted=True)
                        if p.fingerprint:
                            mono(p.fingerprint, muted=True).classes("eng-small")
    if e.revisions:
        section(ctx.tr("eng.revisions"), ctx.tr("eng.revisions_hint"))
        with card().classes("gap-0 q-py-sm").mark("revisions"):
            for i, r in enumerate(e.revisions):
                with ui.row().classes("eng-row w-full items-center no-wrap gap-3").mark(f"revision-{i}-{r.role.value}"):
                    ui.icon("restore" if r.role.value == "restored" else "save").classes("eng-muted text-xl")
                    with ui.column().classes("gap-0 col"):
                        with ui.row().classes("items-center gap-2"):
                            ui.label(ctx.tr("eng.programs.revision", n=r.revision)).classes("eng-mono text-weight-bold")
                            badge(ctx.tr(f"rev.{r.role.value}"), "info" if r.role.value == "promoted" else "idle")
                            ui.label(r.program).classes("eng-small eng-muted")
                        line = " · ".join(x for x in (stamp(r.at), r.note) if x)
                        ui.label(line).classes("eng-small eng-muted")
                        if r.fingerprint:
                            with details(ctx).mark(f"details-revision-{i}-{r.role.value}"):
                                mono(r.fingerprint, muted=True).classes("eng-small")
                    if r.changes:
                        ui.label(ctx.tr("eng.revisions.changes", n=r.changes)).classes("eng-small")
                    if r.restorable:
                        button(
                            ctx.tr("eng.revisions.restore"),
                            kind="ghost",
                            icon="history",
                            small=True,
                            on_click=_restorer(ctx, run_id, r.revision, refresh),
                        ).mark(f"restore-{i}")
    if messages and e.messages:
        messages_table(ctx, e)


def _restorer(ctx: UiContext, run_id: str, revision: int, refresh: Callable[[], object]) -> Callable[[], None]:
    """Restoring a revision replaces the working model: the engineer names themself and confirms (D-2)."""

    def ask() -> None:
        with ui.dialog() as dialog, ui.card().classes("eng-raised gap-4").mark("restore-dialog"):
            ui.label(ctx.tr("eng.revisions.confirm", n=revision)).classes("eng-body")
            engineer = ui.input(ctx.tr("engineer"), value=ctx.engineer).props("outlined dense").mark("restore-engineer")
            with ui.row().classes("gap-2 justify-end w-full"):
                button(ctx.tr("cancel"), kind="ghost", on_click=dialog.close)

                def yes() -> None:
                    try:
                        ctx.gateway.restore_revision(run_id, revision, str(engineer.value or ""))
                    except GatewayError as exc:
                        notify_error(str(exc))
                        return
                    remember_name(ctx, str(engineer.value or ""))
                    dialog.close()
                    notify_ok(ctx)
                    refresh()

                button(ctx.tr("eng.revisions.restore"), kind="danger", on_click=yes).mark("restore-yes")
        dialog.open()

    return ask


# ---- the agent's work ------------------------------------------------------------------------------------------------
def _handoff(ctx: UiContext, h: Handoff) -> None:
    with (
        ui.row()
        .classes(f"eng-handoff is-{h.from_actor.value} w-full items-start no-wrap gap-3")
        .mark(f"handoff-{h.kind.value}")
    ):
        ui.icon(HANDOFF_ICONS[h.kind]).classes("eng-accent text-xl q-mt-xs")
        with ui.column().classes("gap-1 col"):
            with ui.row().classes("items-center gap-2"):
                ui.label(ctx.tr(f"handoff.{h.kind.value}")).classes("eng-label")
                ui.label(f"{ctx.tr(f'actor.{h.from_actor.value}')} → {ctx.tr(f'actor.{h.to_actor.value}')}").classes(
                    "eng-small eng-muted"
                )
                mono(h.model, muted=True).classes("eng-small")
                if h.accepted is not None:
                    badge(
                        ctx.tr("eng.review.accepted" if h.accepted else "eng.review.sent_back"),
                        "ok" if h.accepted else "warn",
                    )
            ui.label(h.title).classes("eng-body text-weight-bold")
            ui.label(h.body).classes("eng-small eng-muted")
            if h.step_id:
                with details(ctx).mark(f"details-handoff-{h.step_id}"):
                    mono(h.step_id, muted=True).classes("eng-small")


def agent_panel(ctx: UiContext, e: RunEngineering, *, calls: bool = True) -> None:
    """`calls=False` leaves the tool calls to the Activity timeline, which already lists them."""
    team = ctx.gateway.team()
    stops = [g for g in e.gates if g.stopped and g.outcome in ("waiting", "stopped")]  # still open
    with card().mark("agent-now"):
        with ui.row().classes("items-center gap-3"):
            if e.active is None:
                ui.icon("check_circle").classes("is-done text-2xl")
                ui.label(ctx.tr("eng.agent.idle")).classes("eng-body")
            else:
                ui.icon(ACTOR_ICONS[e.active]).classes("eng-accent text-2xl")
                ui.label(ctx.tr("eng.agent.now", actor=ctx.tr(f"actor.{e.active.value}"))).classes("eng-h2").mark(
                    f"agent-active-{e.active.value}"
                )
                if e.active in (Actor.LEADER, Actor.EXECUTOR):
                    mono(team.provider_of(e.active) or ctx.tr("eng.agent.unassigned"), muted=True)
        ui.label(
            ctx.tr("eng.agent.settings")
            + " "
            + ctx.tr(f"preset.{team.preset.value}")
            + " · "
            + ctx.tr(
                "eng.agent.team",
                leader=team.leader or ctx.tr("eng.agent.unassigned"),
                executors=", ".join(team.executors) or ctx.tr("eng.agent.leader_does"),
            )
        ).classes("eng-small eng-muted").mark("agent-team")
        for g in stops:
            note(ctx.tr("eng.agent.stopped", title=g.title, reason=g.reason), kind="warn").mark("agent-stop")
    if e.handoffs:
        section(ctx.tr("eng.agent.handoffs"), ctx.tr("eng.agent.handoffs_hint"))
        shown = {"actor": "all"}

        @ui.refreshable
        def thread() -> None:
            picked = [h for h in e.handoffs if shown["actor"] in ("all", h.from_actor.value)]
            with card().classes("gap-3").mark("handoffs"):
                for h in picked:
                    _handoff(ctx, h)

        def pick(value: object) -> None:
            shown["actor"] = str(value)
            thread.refresh()

        ui.toggle(
            {"all": ctx.tr("eng.filter.all"), "leader": ctx.tr("actor.leader"), "executor": ctx.tr("actor.executor")},
            value="all",
            on_change=lambda ev: pick(ev.value),
        ).props("dense no-caps unelevated").classes("eng-seg q-mb-sm").mark("handoff-filter")
        thread()
    if e.gates:
        section(ctx.tr("eng.agent.gates"), ctx.tr("eng.agent.gates_hint"))
        rows: list[dict[str, object]] = [
            {
                "id": f"g{i}",
                "at": f"{g.at:%H:%M:%S}",
                "kind": ctx.tr(f"gate.{g.kind.value}"),
                "kind_key": "warn" if g.stopped else "idle",
                "title": g.title,
                "reason": g.reason,
                "outcome": g.outcome,
                "step": g.step_id,
            }
            for i, g in enumerate(e.gates)
        ]
        grid = table(
            [
                ("at", ctx.tr("eng.col.time")),
                ("kind", ctx.tr("eng.col.kind")),
                ("title", ctx.tr("eng.col.gate")),
                ("reason", ctx.tr("eng.col.reason")),
                ("outcome", ctx.tr("eng.col.outcome")),
                ("step", ctx.tr("col.step")),
            ],
            rows,
            row_key="id",
            mono_columns=("at", "step"),
        ).mark("gates")
        badge_column(grid, "kind")
    if e.assumptions:
        section(ctx.tr("eng.agent.assumptions"), ctx.tr("eng.agent.assumptions_hint"))
        rows = [
            {
                "id": a.name,
                "name": harness_text(a.name, ctx.lang),
                "value": f"{a.value} {a.unit}".strip(),
                "source": ctx.tr(f"asource.{a.source.value}"),
                "source_key": SOURCE_STATE[a.source],
                "detail": a.detail,
                "confirmed": ctx.tr("yes" if a.confirmed else "no"),
                "confidence": f"{a.confidence:.2f}" if a.confidence is not None else "",
                "used": ", ".join(a.used_by),
            }
            for a in e.assumptions
        ]
        grid = table(
            [
                ("name", ctx.tr("eng.col.name")),
                ("value", ctx.tr("eng.col.value")),
                ("source", ctx.tr("eng.col.source")),
                ("detail", ctx.tr("eng.col.detail")),
                ("confirmed", ctx.tr("eng.col.confirmed")),
                ("confidence", ctx.tr("eng.col.confidence")),
                ("used", col_step(ctx)),
            ],
            rows,
            row_key="id",
            mono_columns=("name", "value", "confidence", "used"),
        ).mark("assumptions")
        badge_column(grid, "source")
    if e.timeline:
        timeline(ctx, e)
    if calls and e.tool_calls:
        tool_calls(ctx, e)
    if e.task_log:
        section(ctx.tr("eng.agent.task_log"), ctx.tr("eng.agent.task_log_hint"))
        with card().classes("gap-1").mark("task-log"):
            for entry in e.task_log:
                with ui.row().classes("items-center gap-2"):
                    badge(ctx.tr(f"log.{entry.kind}"), "error" if entry.blocking else "idle")
                    ui.label(entry.text).classes("eng-small")
                    if entry.gap_id:
                        mono(entry.gap_id, muted=True)
    if e.integrity:
        with details(ctx).mark("details-integrity"):
            ui.label(ctx.tr("eng.agent.integrity", chain=e.integrity)).classes("eng-small eng-subtle")
    if not (e.handoffs or e.gates or e.assumptions or e.timeline or (calls and e.tool_calls) or e.task_log):
        _empty(ctx, "eng.tab.agent")


def col_step(ctx: UiContext) -> str:
    return ctx.tr("col.step")


def _duration(ms: int) -> str:
    if ms >= 3_600_000:
        return f"{ms / 3_600_000:.1f} h"
    if ms >= 60_000:
        return f"{ms / 60_000:.1f} min"
    return f"{ms / 1000:.1f} s"


def timeline(ctx: UiContext, e: RunEngineering) -> None:
    machine = sum(t.ms for t in e.timeline if not t.waiting)
    waiting = sum(t.ms for t in e.timeline if t.waiting)
    section(ctx.tr("eng.agent.timeline"), ctx.tr("eng.agent.timeline_hint"))
    with card().classes("gap-2").mark("timeline"):
        with ui.row().classes("gap-6"):
            _figure(ctx, ctx.tr("eng.timeline.machine"), _duration(machine), mark="timeline-machine")
            _figure(ctx, ctx.tr("eng.timeline.waiting"), _duration(waiting), "warn" if waiting else "")
        longest = max((t.ms for t in e.timeline if not t.waiting), default=1) or 1
        for t in e.timeline:
            with ui.row().classes("w-full items-center no-wrap gap-3"):
                ui.label(f"{t.at:%H:%M:%S}").classes("eng-mono eng-small eng-muted")
                ui.icon(ACTOR_ICONS[t.actor]).classes("eng-muted")
                ui.label(t.title_ar if ctx.lang == "ar" and t.title_ar else t.title).classes("eng-small col")
                width = 100 if t.waiting else max(2, round(100 * t.ms / longest))
                with ui.element("div").classes("eng-time-track"):
                    ui.element("div").classes("eng-time-bar" + (" is-waiting-bar" if t.waiting else "")).style(
                        f"width:{width}%"
                    )
                ui.label(_duration(t.ms)).classes("eng-mono eng-small")


def tool_calls(ctx: UiContext, e: RunEngineering) -> None:
    """Every call to a server tool, as the oplog keeps it: arguments and result shown raw, folded until opened."""
    section(ctx.tr("eng.agent.calls"), ctx.tr("eng.agent.calls_hint", n=len(e.tool_calls)))
    with card().classes("gap-1").mark("tool-calls"):
        for c in e.tool_calls:
            state = "ok" if c.ok else "error"
            head = f"{c.at:%H:%M:%S}  {c.server} · {c.tool}  {c.ms} ms"
            with (
                ui.expansion(head, icon="build").classes("w-full eng-expansion eng-mono").mark(f"call-{c.call_id}"),
                ui.column().classes("w-full gap-2"),
            ):
                with ui.row().classes("items-center gap-2"):
                    badge(ctx.tr("eng.call.ok" if c.ok else "eng.call.failed"), state)
                    badge(ctx.tr(f"effect.{c.effect}"), "warn" if c.effect == "write" else "idle")
                    if c.dry_run:
                        badge(ctx.tr("mode.dry_run"), "info")
                    if c.role:
                        ui.label(ctx.tr(f"actor.{c.role}")).classes("eng-small eng-muted")
                    if c.step_id:
                        mono(c.step_id, muted=True)
                ui.label(ctx.tr("eng.call.arguments")).classes("eng-label eng-muted")
                ui.code(c.arguments, language="json").classes("w-full")
                ui.label(ctx.tr("eng.call.result")).classes("eng-label eng-muted")
                ui.code(c.result, language="json").classes("w-full")


# ---- quantities, schedules and alternatives -------------------------------------------------------------------------
def _alternatives(ctx: UiContext, alt: Alternatives) -> None:
    with card().classes("gap-2").mark(f"alternatives-{alt.point}"):
        with ui.row().classes("items-center justify-between w-full"):
            ui.label(alt.title).classes("eng-body text-weight-bold")
        for option in alt.options:
            with (
                ui.row()
                .classes("eng-option w-full items-center no-wrap gap-3" + (" is-active" if option.chosen else ""))
                .mark(f"option-{option.key}")
            ):
                ui.icon("radio_button_checked" if option.chosen else "radio_button_unchecked").classes(
                    "eng-option-mark text-lg"
                )
                with ui.column().classes("gap-0 col"):
                    with ui.row().classes("items-center gap-2"):
                        ui.label(option.title).classes("eng-body text-weight-bold")
                        if option.suggested:
                            badge(ctx.tr("eng.alt.suggested"), "info")
                        if option.chosen:
                            badge(ctx.tr("eng.alt.chosen"), "ok")
                    mono(option.summary, muted=True)
                    if option.note:
                        ui.label(option.note).classes("eng-small eng-muted")
                ui.label(f"{option.concrete_m3:g} m3").classes("eng-mono eng-small")
                ui.label(f"{option.steel_kg:g} kg").classes("eng-mono eng-small")
                badge(f"{option.max_ratio:.2f}", ratio_state(option.max_ratio))
        ui.label(ctx.tr("eng.alt.decided", by=alt.decided_by) if alt.decided_by else ctx.tr("eng.alt.open")).classes(
            "eng-small eng-muted"
        )
        with details(ctx).mark(f"details-alternatives-{alt.point}"):
            mono(alt.point, muted=True)


def quantities_panel(ctx: UiContext, e: RunEngineering) -> None:
    if not (e.quantities or e.schedule or e.alternatives):
        _empty(ctx, "eng.tab.quantities")
        return
    if e.quantities:
        section(ctx.tr("eng.qty.title"), ctx.tr("eng.qty.hint"))
        table(
            [
                ("group", ctx.tr("eng.col.group")),
                ("item", ctx.tr("eng.col.item")),
                ("before", ctx.tr("eng.col.before")),
                ("quantity", ctx.tr("eng.col.after")),
                ("delta", ctx.tr("eng.col.delta")),
                ("unit", ctx.tr("eng.col.unit")),
                ("source", ctx.tr("eng.col.source")),
            ],
            [
                {
                    "id": f"{q.group}-{q.item}",
                    "group": q.group,
                    "item": q.item,
                    "before": f"{q.quantity_before:g}" if q.quantity_before is not None else "",
                    "quantity": f"{q.quantity:g}",
                    "delta": _delta(q.quantity_before, q.quantity),
                    "unit": q.unit,
                    "source": q.source,
                }
                for q in e.quantities
            ],
            row_key="id",
            mono_columns=("before", "quantity", "delta", "unit"),
        ).mark("quantities")
    if e.schedule:
        section(ctx.tr("eng.schedule.title"))
        table(
            [
                ("mark", ctx.tr("eng.col.mark")),
                ("kind", ctx.tr("eng.col.kind")),
                ("size", ctx.tr("eng.col.size")),
                ("longitudinal", ctx.tr("eng.col.longitudinal")),
                ("transverse", ctx.tr("eng.col.transverse")),
                ("count", ctx.tr("eng.col.count")),
                ("concrete", ctx.tr("eng.col.concrete")),
                ("source", ctx.tr("eng.col.source")),
            ],
            [
                {
                    "id": r.mark,
                    "mark": r.mark,
                    "kind": r.member_kind,
                    "size": r.size + (" *" if r.at_bound else ""),
                    "longitudinal": r.longitudinal,
                    "transverse": r.transverse,
                    "count": r.count,
                    "concrete": r.concrete,
                    "source": r.source,
                }
                for r in e.schedule
            ],
            row_key="id",
            mono_columns=("mark", "size", "longitudinal", "transverse"),
        ).mark("schedule")
        if any(r.at_bound for r in e.schedule):
            ui.label(ctx.tr("eng.schedule.at_bound")).classes("eng-small eng-muted")
    if e.alternatives:
        section(ctx.tr("eng.alt.title"), ctx.tr("eng.alt.hint"))
        for alt in e.alternatives:
            _alternatives(ctx, alt)


# ---- usage and cost --------------------------------------------------------------------------------------------------
def money(value: float, currency: str) -> str:
    return f"{value:,.2f} {currency}"


def usage_table(
    ctx: UiContext,
    records: Sequence[UsageRecord],
    prices: dict[str, Price],
    key: str,
    label: str,
    mark: str,
    labels: dict[str, str] | None = None,
) -> None:
    currency = next(iter(prices.values())).currency if prices else ""

    def shown_key(value: str) -> str:
        if labels and value in labels:
            return labels[value]
        if key == "role":
            return ctx.tr(f"role.{value}")
        return ctx.tr("notices.run") if key == "run_id" else value

    rows: list[dict[str, object]] = [
        {
            "id": t.key,
            "key": shown_key(t.key),
            "input": f"{t.input_tokens:,}",
            "output": f"{t.output_tokens:,}",
            "cached": f"{t.cached_tokens:,}",
            "calls": t.calls,
            "cost": money(t.cost, currency) + (" +" if t.unpriced and t.cost else ""),
            "priced": ctx.tr("eng.usage.unpriced", n=t.unpriced) if t.unpriced else ctx.tr("eng.usage.priced"),
            "priced_key": "warn" if t.unpriced else "ok",
        }
        for t in totals(list(records), prices, key)
    ]
    grid = table(
        [
            ("key", label),
            ("input", ctx.tr("eng.col.tokens_in")),
            ("output", ctx.tr("eng.col.tokens_out")),
            ("cached", ctx.tr("eng.col.tokens_cached")),
            ("calls", ctx.tr("eng.col.calls")),
            ("cost", ctx.tr("eng.col.cost")),
            ("priced", ctx.tr("eng.col.priced")),
        ],
        rows,
        row_key="id",
        mono_columns=("key", "input", "output", "cached", "calls", "cost"),
    ).mark(mark)
    badge_column(grid, "priced")


def usage_figures(ctx: UiContext, records: Sequence[UsageRecord], prices: dict[str, Price], mark: str) -> None:
    total = grand_total(list(records), prices)
    currency = next(iter(prices.values())).currency if prices else ""
    with ui.row().classes("gap-6 q-mb-md").mark(mark):
        _figure(ctx, ctx.tr("eng.col.tokens_in"), f"{total.input_tokens:,}")
        _figure(ctx, ctx.tr("eng.col.tokens_out"), f"{total.output_tokens:,}")
        _figure(ctx, ctx.tr("eng.col.tokens_cached"), f"{total.cached_tokens:,}")
        _figure(ctx, ctx.tr("eng.col.calls"), str(total.calls))
        _figure(ctx, ctx.tr("eng.col.cost"), money(total.cost, currency), mark=f"{mark}-cost")
    if total.unpriced:
        note(ctx.tr("eng.usage.unpriced_note", n=total.unpriced), kind="warn").mark(f"{mark}-unpriced")


def usage_panel(ctx: UiContext, run_id: str) -> None:
    gw = ctx.gateway
    records = linked_or_note(ctx, lambda: gw.usage(run_id=run_id))
    if records is None:
        return
    if not records:
        if not gw.capabilities().usage_recorded:
            empty(ctx.tr("usage.not_recorded"), "payments")
        else:
            _empty(ctx, "eng.tab.usage")
        return
    prices = {p.provider: p for p in gw.prices()}
    usage_figures(ctx, records, prices, "run-usage")
    section(ctx.tr("eng.usage.by_step"))
    detail = linked_or_note(ctx, lambda: gw.run(run_id))
    step_labels = {s.step_id: step_title(ctx, s) for s in detail.steps} if detail is not None else {}
    usage_table(ctx, records, prices, "step_id", ctx.tr("col.step"), "usage-by-step", step_labels)
    section(ctx.tr("eng.usage.by_role"))
    usage_table(ctx, records, prices, "role", ctx.tr("eng.col.role"), "usage-by-role")
    section(ctx.tr("eng.usage.by_model"))
    usage_table(ctx, records, prices, "provider", ctx.tr("eng.col.provider"), "usage-by-provider")
    button(ctx.tr("eng.usage.all"), kind="ghost", icon="payments", small=True, on_click=go("/usage")).mark("usage-open")


# ---- the run's audit entries ---------------------------------------------------------------------------------------
def audit_panel(ctx: UiContext, entries: Sequence[AuditEntry]) -> None:
    """This run's audit entries, as the gateway serves them (the audit screen's rows without its filters)."""
    if not entries:
        _empty(ctx, "audit.title")
        return
    rows: list[dict[str, object]] = [
        {
            "id": i,
            "at": stamp(e.at),
            "source": source_word(e.source, ctx.lang),
            "source_key": "idle" if e.source == "journal" else "info",
            "kind": event_word(e.kind, ctx.lang),
            "text": e.text,
        }
        for i, e in enumerate(entries)
    ]
    grid = table(
        [
            ("at", ctx.tr("col.at")),
            ("source", ctx.tr("col.source")),
            ("kind", ctx.tr("col.kind_event")),
            ("text", ctx.tr("col.text")),
        ],
        rows,
        row_key="id",
        mono_columns=("at", "kind"),
        wrap_columns=("text",),
    ).mark("run-audit")
    badge_column(grid, "source")
