"""Footing report sections (spec 0010 AC29; spec 0006 4.6.1; CF 4.10).

Purpose: renderers for the footing result kinds inside the Results summary, the early
closures of a finished footing run, and one calculation note per verdict set. Every value
cell cites its stored result (spec 0006 AC52); no engineering value is recomputed here.
Units: those of the stored payloads. Errors: `ContractError` (`NOT_FOUND`) when a note
names a check the discovered registry does not hold.
"""

from collections.abc import Iterable, Mapping
from typing import Any, TypeGuard

from eng_contract.kinds.verdicts import VerdictSet
from eng_contract.refs import parse_ref
from eng_contract.store import ResultStore
from pydantic import JsonValue
from structural_codes.notes import render_html
from structural_codes.pack import Registry

from eng_harness._html import Element, Href, Node, SafeToken, Tag, Text, el, href
from eng_harness.report._sections import (
    SourceBook,
    _Page,
    _render_generic,
    register_renderer,
)

_NOTES_DIR = "notes"
"""The folder the calculation-note files live in next to the report (one file per verdict set)."""

_FOOTING_OUTPUT_KEYS = frozenset({"closures", "verdict_sets", "rounds", "accepted", "signed"})
"""The `FootingOutput` members that tell a footing workflow output apart (spec 0010 Q35)."""

_DESIGN_FIELDS = (
    "Lx_mm",
    "Ly_mm",
    "h_mm",
    "s_mm",
    "db_mm",
    "n_x",
    "n_y",
    "s_x_mm",
    "s_y_mm",
    "As_x_mm2",
    "As_y_mm2",
    "d_x_mm",
    "d_y_mm",
    "d_mm",
    "cover_mm",
    "end_cover_mm",
    "reaction_height_mm",
    "source",
    "plan_at_max",
    "depth_at_max",
    "spacing_at_min",
    "status",
    "reason",
)
"""The `DesignRow` members the schedule table shows, in payload order (spec 0010 4.2)."""

_FAMILIES = ("bearing", "one_way_shear", "punching", "flexure", "min_steel", "development")
"""The six check families of a status row (spec 0010 4.4.5)."""


def _page(book: SourceBook) -> _Page:
    """A renderer page holding only `book`: the footing tables cite stored values, nothing else."""
    page = _Page.__new__(_Page)
    page.book = book
    return page


def _text(value: JsonValue) -> str:
    """A stored scalar as text; lists join with `", "`; null shows empty (the `_show` rule of 4.6.1)."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return ""
    if isinstance(value, list):
        return ", ".join(_text(item) for item in value)
    return str(value)


def _rows(payload: Mapping[str, JsonValue], key: str) -> list[dict[str, Any]]:
    """The mapping rows under `key` (never a refusal: the kinds validate the shape)."""
    raw = payload.get(key)
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, dict)]


def _field_table(
    page: _Page, result_id: str, pointer: str, row: Mapping[str, JsonValue], fields: tuple[str, ...]
) -> Element:
    """One Field/Value table: every value cites `pointer` of the stored result (spec 0006 AC52)."""
    shown = [
        el(Tag.TR, page.bdi(field), page.cite(row.get(field), result_id, f"{pointer}/{field}")) for field in fields
    ]
    return page.table(shown, "Field", "Value")


def _family_row(page: _Page, result_id: str, base: str, families: Mapping[str, JsonValue], family: str) -> Element:
    """One family row: the status as text and the governing ratio cited (spec 0010 4.4.5)."""
    member = families.get(family)
    status = member.get("status") if isinstance(member, dict) else None
    ratio = member.get("ratio") if isinstance(member, dict) else None
    return el(
        Tag.TR,
        page.bdi(family),
        page.bdi(_text(status)),
        page.cite(ratio, result_id, f"{base}/families/{family}/ratio"),
    )


def _families_table(page: _Page, result_id: str, base: str, families: Mapping[str, JsonValue]) -> Element:
    """The six family statuses with the governing ratio cited (spec 0010 4.4.5)."""
    members = [_family_row(page, result_id, base, families, family) for family in _FAMILIES]
    return page.table(members, "Family", "Status", "Ratio")


def _schedule(payload: dict[str, JsonValue], result_id: str, book: SourceBook) -> list[Node]:
    """The footing schedule: one table per footing with its design, family statuses and reasons (AC29)."""
    page = _page(book)
    nodes: list[Node] = [el(Tag.H3, Text("Footing schedule"))]
    for index, row in enumerate(_rows(payload, "footings")):
        design = row.get("design")
        footing_id = design.get("id") if isinstance(design, dict) else None
        nodes.append(el(Tag.H3, Text(f"Footing {footing_id}")))
        base = f"/footings/{index}"
        if isinstance(design, dict):
            nodes.append(_field_table(page, result_id, f"{base}/design", design, _DESIGN_FIELDS))
        families = row.get("families")
        if isinstance(families, dict):
            nodes.append(_families_table(page, result_id, base, families))
        meta = [
            el(Tag.TR, page.bdi("Closure"), page.bdi(_text(row.get("closure")))),
            el(Tag.TR, page.bdi("Reasons"), page.bdi(_text(row.get("reasons")))),
            el(Tag.TR, page.bdi("Decisions"), page.bdi(_text(row.get("decisions")))),
            el(Tag.TR, page.bdi("Neighbour"), page.bdi(_text(row.get("neighbour")))),
        ]
        verdicts = row.get("verdict_sets")
        if isinstance(verdicts, list):
            for position, verdict_id in enumerate(verdicts):
                meta.append(
                    el(
                        Tag.TR,
                        page.bdi(f"Verdict set {position + 1}"),
                        page.cite(verdict_id, result_id, f"{base}/verdict_sets/{position}"),
                    )
                )
        nodes.append(page.table(meta, "Field", "Value"))
    return nodes


def _footings_table(
    payload: dict[str, JsonValue], result_id: str, book: SourceBook, key: str, fields: tuple[str, ...]
) -> list[Node]:
    """One cited Field/Value table per row of `key` (dims, design and status rows, spec 0010 4.2)."""
    page = _page(book)
    return [
        _field_table(page, result_id, f"/{key}/{index}", row, fields) for index, row in enumerate(_rows(payload, key))
    ]


def _subjects(payload: dict[str, JsonValue], result_id: str, book: SourceBook) -> list[Node]:
    """The footing subjects and the excluded joints with their reason (spec 0010 4.4.1)."""
    page = _page(book)
    nodes = _footings_table(
        payload, result_id, book, "subjects", ("id", "joint", "column", "x_mm", "y_mm", "cx_mm", "cy_mm")
    )
    excluded = _rows(payload, "excluded")
    if excluded:
        nodes.append(el(Tag.H3, Text("Excluded joints")))
        for index, row in enumerate(excluded):
            nodes.append(_field_table(page, result_id, f"/excluded/{index}", row, ("joint", "column", "reason")))
    return nodes


def _is_footing_output(value: JsonValue) -> TypeGuard[dict[str, JsonValue]]:
    """Whether a `harness.run_output/1` value is a footing workflow output (spec 0010 Q35)."""
    return isinstance(value, dict) and value.keys() >= _FOOTING_OUTPUT_KEYS


def _note_href(verdict_id: str) -> Href:
    """The site-relative address of the note file of one verdict set."""
    return href(SafeToken(_NOTES_DIR), SafeToken(f"{verdict_id}.html"))


def _verdict_id(entry: JsonValue) -> str:
    """The result id of a verdict-set entry: a `{"$ref": ...}` reference or a bare id."""
    if isinstance(entry, dict):
        found = entry.get("$ref")
        return parse_ref(found)[0] if isinstance(found, str) else ""
    return entry if isinstance(entry, str) else ""


def _run_output(payload: dict[str, JsonValue], result_id: str, book: SourceBook) -> list[Node]:
    """Early closures with status and reason, and one calculation note per verdict set (AC29).

    A value that is not a footing workflow output renders through the generic renderer, so the
    reports of other workflows read exactly as before.
    """
    value = payload.get("value")
    if not _is_footing_output(value):
        return _render_generic(payload, result_id, book)
    page = _page(book)
    closed = [
        el(
            Tag.TR,
            page.bdi(_text(item.get("id"))),
            page.cite(item.get("status"), result_id, f"/value/closures/{index}/status"),
            page.cite(item.get("reason"), result_id, f"/value/closures/{index}/reason"),
        )
        for index, item in enumerate(_rows(value, "closures"))
    ]
    verdict_sets = value.get("verdict_sets")
    entries = verdict_sets if isinstance(verdict_sets, list) else []
    notes = [
        el(
            Tag.TR,
            page.cite(entry, result_id, f"/value/verdict_sets/{index}"),
            el(Tag.TD, el(Tag.A, Text(f"Calculation note {_verdict_id(entry)}"), href=_note_href(_verdict_id(entry)))),
        )
        for index, entry in enumerate(entries)
    ]
    sections: list[Node] = [
        el(Tag.H3, Text("Footing closures")),
        page.table(closed, "Footing", "Status", "Reason"),
        el(Tag.H3, Text("Calculation notes")),
        page.table(notes, "Verdict set", "Note"),
    ]
    if value.get("safe_status") is not None:
        sections.append(el(Tag.H3, Text("SAFE cross-check")))
        sections.append(
            page.table(
                [
                    el(
                        Tag.TR,
                        page.bdi("Status"),
                        page.cite(value.get("safe_status"), result_id, "/value/safe_status"),
                    ),
                    el(
                        Tag.TR,
                        page.bdi("Reason"),
                        page.cite(value.get("safe_reason"), result_id, "/value/safe_reason"),
                    ),
                    el(Tag.TR, page.bdi("Warnings"), page.bdi(_text(value.get("safe_warnings")))),
                ],
                "Field",
                "Value",
            )
        )
    return sections


def footing_notes(store: ResultStore, result_ids: Iterable[str]) -> dict[str, str]:
    """One calculation-note document per verdict set, by file name (CF 4.10, spec 0010 AC29).

    Every engineering value comes from the stored payload; the discovered registry supplies
    titles and clause numbers only. The file of a set is `<result id>.html` under `notes/`.
    """
    registry = Registry.discover()
    notes: dict[str, str] = {}
    for result_id in result_ids:
        payload = VerdictSet.model_validate(store.payload(result_id))
        notes[f"{result_id}.html"] = render_html(payload, registry=registry, result_id=result_id)
    return notes


def _dims(payload: dict[str, JsonValue], result_id: str, book: SourceBook) -> list[Node]:
    """The plan-size rows with their origin and flags (spec 0010 4.4.2)."""
    dims_fields = (*_DESIGN_FIELDS[:4], "source", "plan_at_max", "depth_at_max", "spacing_at_min", "status", "reason")
    return _footings_table(payload, result_id, book, "footings", dims_fields)


def _design(payload: dict[str, JsonValue], result_id: str, book: SourceBook) -> list[Node]:
    """The layout rows: bars, depths, covers and reaction height (spec 0010 4.4.3)."""
    return _footings_table(payload, result_id, book, "footings", _DESIGN_FIELDS)


def _status(payload: dict[str, JsonValue], result_id: str, book: SourceBook) -> list[Node]:
    """The per-footing closure with its decision state (spec 0010 4.4.5)."""
    page = _page(book)
    nodes: list[Node] = []
    for index, row in enumerate(_rows(payload, "footings")):
        nodes.append(_field_table(page, result_id, f"/footings/{index}", row, ("id", "closure")))
        families = row.get("families")
        if isinstance(families, dict):
            nodes.append(_families_table(page, result_id, f"/footings/{index}", families))
        state = row.get("state")
        if isinstance(state, dict):
            nodes.append(
                _field_table(
                    page,
                    result_id,
                    f"/footings/{index}/state",
                    state,
                    (
                        "bearing",
                        "one_way_shear",
                        "punching",
                        "flexure",
                        "min_steel",
                        "development",
                        "plan_at_max",
                        "depth_at_max",
                        "spacing_at_min",
                        "engineer_sized",
                    ),
                )
            )
    return nodes


def register() -> None:
    """Register the footing renderers (called once, from `eng_harness.report`)."""
    register_renderer("harness.footing_schedule/1", _schedule)
    register_renderer("harness.footing_dims/1", _dims)
    register_renderer("harness.footing_design/1", _design)
    register_renderer("harness.footing_status/1", _status)
    register_renderer("harness.footing_subjects/1", _subjects)
    register_renderer("harness.run_output/1", _run_output)
