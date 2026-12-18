"""The run's Activity tab as one timeline: the agent's tool calls, the programs' own messages and the audit
entries of the run, newest first, in words. Raw arguments, result JSON and ids stay behind a Details expander on
each entry. Every value is copied from what the gateway already serves for the run; a host message carries no
time of its own, so its time is its step's journaled start when the steps give one, and otherwise none is shown."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from nicegui import ui

from eng_ui.catalog import ServerCatalog, catalog
from eng_ui.context import UiContext
from eng_ui.engineering import HostMessage, RunEngineering, ToolCall
from eng_ui.gateway import AuditEntry, StepView
from eng_ui.i18n import Lang, event_word, source_word
from eng_ui.i18n_requests import shown_in
from eng_ui.screens._common import mono, stamp

ACTORS = ("all", "agent", "programs", "engineer", "harness")
_ENGINEER_KINDS = {"answer", "control", "approval_resolved", "input_provided", "signed_off"}
_ROLES = ("leader", "executor")


@dataclass(frozen=True)
class ActivityEntry:
    """One line of the timeline, from one of the three records the gateway serves for a run."""

    at: datetime | None
    actor: str  # agent, programs, engineer or harness: the filter key
    program: str = ""
    kind: str = ""  # tool, message or audit
    text: str = ""  # a host message's or an audit entry's own text
    tool: str = ""  # the readable tool name, for a tool call
    ms: int | None = None
    ok: bool = True
    error: str = ""
    role: str = ""
    actor_name: str = ""  # a host message's program, shown as the actor
    details: tuple[tuple[str, str], ...] = ()  # (label key, raw value) behind the Details expander


def _server_catalog(server: str) -> ServerCatalog | None:
    """The catalog of a server, keyed by its adapter name or with underscores written as hyphens."""
    return catalog(server) or catalog(server.replace("_", "-"))


def _program_for_server(server: str) -> str:
    """The server's program (ETABS for etabs-mcp) from the catalog; the server itself when none is catalogued."""
    found = _server_catalog(server)
    return found.program if found is not None and found.program else server


def _readable_tool(server: str, tool: str, lang: Lang = "en") -> str:
    """The tool's readable name from the catalog (its description's first sentence), else the tool's own name. The
    catalog's descriptions are English only, so an Arabic screen shows the tool's own name, an identifier like a file
    name (lane 22, decided for v1)."""
    found = _server_catalog(server)
    if found is None or lang == "ar":
        return tool
    for entry in found.tools:
        if entry.name == tool:
            description = entry.description.strip()
            return description.split(". ")[0].rstrip(".") if description else tool
    return tool


def _find_error(value: object) -> str:
    """The error text inside a result: a message-like field, else the error's own code, copied as written."""
    if not isinstance(value, dict):
        return ""
    for key in ("message", "detail", "text", "reason", "msg"):
        item = value.get(key)
        if isinstance(item, str) and item.strip():
            return item.strip()
    error = value.get("error")
    if isinstance(error, str) and error.strip():
        return error.strip()
    if isinstance(error, dict):
        nested = _find_error(error)
        if nested:
            return nested
        code = error.get("code")
        if isinstance(code, str) and code.strip():
            return code.strip()
    code = value.get("code")
    return code.strip() if isinstance(code, str) and code.strip() else ""


def _error_text(result: str) -> str:
    """The error text a failed tool call's result holds; the result itself when it holds none that can be named."""
    try:
        parsed = json.loads(result)
    except TypeError, ValueError:
        return result.strip()
    return _find_error(parsed) or result.strip()


def _details(rows: Sequence[tuple[str, str]]) -> tuple[tuple[str, str], ...]:
    return tuple((key, value) for key, value in rows if value)


def _tool_entry(call: ToolCall, lang: Lang = "en") -> ActivityEntry:
    return ActivityEntry(
        at=call.at,
        actor="agent",
        program=_program_for_server(call.server) if call.server else "",
        kind="tool",
        tool=_readable_tool(call.server, call.tool, lang),
        ms=call.ms,
        ok=call.ok,
        error="" if call.ok else _error_text(call.result),
        role=call.role,
        details=_details(
            (
                ("activity.detail.server", call.server),
                ("activity.detail.tool", call.tool),
                ("activity.detail.effect", call.effect),
                ("col.step", call.step_id),
                ("activity.detail.call_id", call.call_id),
                ("eng.call.arguments", call.arguments),
                ("eng.call.result", call.result),
            )
        ),
    )


def _message_entry(message: HostMessage, at: datetime | None) -> ActivityEntry:
    """A program's own message; its time is its step's journaled start, copied, never worked out here."""
    return ActivityEntry(
        at=at,
        actor="programs",
        program=message.program,
        kind="message",
        text=message.text,
        actor_name=message.program,
        details=_details(
            (
                ("eng.col.program", message.program),
                ("eng.col.severity", message.severity.value),
                ("eng.col.member", message.subject),
                ("eng.col.code", message.code),
                ("col.step", message.step_id),
            )
        ),
    )


def _audit_entry(entry: AuditEntry, lang: Lang = "en") -> ActivityEntry:
    """An audit entry: the engineer when its kind is an answer or a control, otherwise the harness."""
    actor = "engineer" if entry.kind in _ENGINEER_KINDS else "harness"
    program = _program_for_server(entry.source) if entry.source not in ("", "journal") else ""
    return ActivityEntry(
        at=entry.at,
        actor=actor,
        program=program,
        kind="audit",
        text=entry.text,
        details=_details(
            (("col.source", source_word(entry.source, lang)), ("col.kind_event", event_word(entry.kind, lang)))
        ),
    )


def _when(at: datetime | None) -> float:
    return at.timestamp() if at is not None else float("-inf")


def build_timeline(
    engineering: RunEngineering | None,
    entries: Sequence[AuditEntry] | None,
    steps: Sequence[StepView] = (),
    lang: Lang = "en",
) -> list[ActivityEntry]:
    """Tool calls, program messages and audit entries of one run merged, newest first; undated entries last."""
    eng = engineering if engineering is not None else RunEngineering("")
    starts = {step.step_id: step.started_at for step in steps}
    merged: list[ActivityEntry] = [_tool_entry(call, lang) for call in eng.tool_calls]
    merged += [_message_entry(message, starts.get(message.step_id)) for message in eng.messages]
    merged += [_audit_entry(entry, lang) for entry in entries or ()]
    indexed = list(enumerate(merged))
    indexed.sort(key=lambda pair: (_when(pair[1].at), pair[0]), reverse=True)
    return [entry for _index, entry in indexed]


def filter_timeline(timeline: Sequence[ActivityEntry], actor: str = "all", program: str = "all") -> list[ActivityEntry]:
    """The loaded timeline narrowed by actor and by program; ``all`` keeps everything of that facet."""
    return [
        entry
        for entry in timeline
        if (actor == "all" or entry.actor == actor) and (program == "all" or entry.program == program)
    ]


def _actor_label(ctx: UiContext, entry: ActivityEntry) -> str:
    if entry.actor == "agent":
        label = ctx.tr("activity.actor.agent")
        return f"{label} · {ctx.tr(f'actor.{entry.role}')}" if entry.role in _ROLES else label
    if entry.actor == "programs":
        return entry.actor_name or ctx.tr("activity.actor.programs")
    if entry.actor == "engineer":
        return ctx.tr("actor.engineer")
    return ctx.tr("activity.actor.harness")


def _line(ctx: UiContext, entry: ActivityEntry) -> str:
    """One entry in words: a tool call by its outcome, a message or an audit entry by its own text."""
    if entry.kind != "tool":
        return shown_in(entry.text, ctx.lang)
    if entry.ok:
        return ctx.tr("activity.tool_done", tool=entry.tool, program=entry.program, ms=entry.ms)
    return ctx.tr("activity.tool_failed", tool=entry.tool, program=entry.program, error=entry.error)


def _entry_row(ctx: UiContext, index: int, entry: ActivityEntry) -> None:
    with ui.row().classes("eng-row w-full items-start no-wrap gap-3").mark(f"activity-{index}"):
        ui.label(stamp(entry.at) if entry.at is not None else "—").classes("eng-mono eng-small eng-muted")
        with ui.column().classes("gap-1 col"):
            with ui.row().classes("items-center gap-2"):
                ui.label(_actor_label(ctx, entry)).classes("eng-label eng-muted").mark("activity-actor")
                if entry.program and entry.actor != "programs":
                    ui.label(entry.program).classes("eng-small eng-muted").mark("activity-program")
            ui.label(_line(ctx, entry)).classes("eng-body").mark("activity-text")
            if entry.details:
                with ui.expansion(ctx.tr("details")).classes("w-full eng-expansion").mark(f"activity-details-{index}"):
                    for key, value in entry.details:
                        with ui.row().classes("items-start gap-2"):
                            ui.label(ctx.tr(key)).classes("eng-label eng-muted")
                            mono(value).classes("eng-small")


def _programs_present(timeline: Sequence[ActivityEntry]) -> list[str]:
    programs: list[str] = []
    for entry in timeline:
        if entry.program and entry.program not in programs:
            programs.append(entry.program)
    return programs


def run_activity_panel(
    ctx: UiContext,
    run_id: str,
    engineering: RunEngineering | None,
    entries: Sequence[AuditEntry] | None,
    steps: Sequence[StepView] = (),
) -> None:
    """The Activity tab's one timeline, with actor and program filters over what is already loaded."""
    timeline = build_timeline(engineering, entries, steps, ctx.lang)
    with ui.column().classes("w-full gap-3").mark("tab-programs", "tab-agent", "tab-audit", "activity-timeline"):
        if not timeline:
            ui.label(ctx.tr("activity.empty")).classes("eng-body eng-muted").mark("activity-empty")
            return
        shown = {"actor": "all", "program": "all"}

        @ui.refreshable
        def listing() -> None:
            picked = [
                (index, entry)
                for index, entry in enumerate(timeline)
                if (shown["actor"] == "all" or entry.actor == shown["actor"])
                and (shown["program"] == "all" or entry.program == shown["program"])
            ]
            if not picked:
                ui.label(ctx.tr("activity.none_matching")).classes("eng-body eng-muted").mark("activity-none")
                return
            with ui.column().classes("w-full gap-1").mark("activity-list"):
                for index, entry in picked:
                    _entry_row(ctx, index, entry)

        def pick_actor(value: object) -> None:
            shown["actor"] = str(value)
            listing.refresh()

        def pick_program(value: object) -> None:
            shown["program"] = str(value)
            listing.refresh()

        actor_options: dict[str, str] = {
            "all": ctx.tr("eng.filter.all"),
            "agent": ctx.tr("activity.actor.agent"),
            "programs": ctx.tr("activity.actor.programs"),
            "engineer": ctx.tr("actor.engineer"),
            "harness": ctx.tr("activity.actor.harness"),
        }
        program_options: dict[str, str] = {
            "all": ctx.tr("eng.filter.all"),
            **{p: p for p in _programs_present(timeline)},
        }
        with ui.row().classes("items-center gap-2"):
            ui.select(
                actor_options,
                value="all",
                label=ctx.tr("activity.filter_actor"),
                on_change=lambda event: pick_actor(event.value),
            ).props("outlined dense options-dense").classes("w-44").mark("activity-filter-actor")
            ui.select(
                program_options,
                value="all",
                label=ctx.tr("activity.filter_program"),
                on_change=lambda event: pick_program(event.value),
            ).props("outlined dense options-dense").classes("w-44").mark("activity-filter-program")
        listing()
