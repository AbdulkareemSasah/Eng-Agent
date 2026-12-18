"""Column report sections and the verdict-source audit (spec 0013 section 4.10, AC21, AC30).

Purpose: renderers for the column result kinds inside the Results summary (columns and their verdict
sources, the size chain, the frame-element map, the Revit plan and read-back, the unsaved-document
notice and the draft marks) and `audit_verdict_sources`, which checks that every verdict a column
review references carries a source and a check id and, for `code_pack`, a clause. Every value cell
cites its stored result (spec 0006 AC52); no engineering value is recomputed here.
Units: those of the stored payloads. Errors: none raised; a verdict that cannot be read is a finding.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from eng_contract.errors import ContractError
from eng_contract.refs import parse_ref
from eng_contract.store import ResultStore
from eng_contract.verdicts import CODE_PACK_CHECK_ID, HOST_CHECK_ID
from pydantic import JsonValue

from eng_harness._html import Element, Node, Tag, Text, el
from eng_harness.journal import JournalReader
from eng_harness.journal import _events as ev
from eng_harness.report._sections import SourceBook, _Page, register_renderer

_REVIEW_KIND = "harness.column_review/1"
_REVIT_OUTPUT_KEYS = frozenset({"plan", "readback", "written", "revit_unsaved", "signed"})
_SOURCES = ("host", "code_pack")


@dataclass(frozen=True)
class VerdictFinding:
    """One verdict a column review references without a source, a check id or a required clause."""

    path: str
    frame_id: str
    detail: str


def _page(book: SourceBook) -> _Page:
    """A renderer page holding only `book`: the column tables cite stored values, nothing else."""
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


def _heading(text: str) -> Element:
    return el(Tag.H3, Text(text))


def _meta_table(page: _Page, result_id: str, payload: Mapping[str, JsonValue], fields: tuple[str, ...]) -> Element:
    """One Field/Value table citing each field under `fields` of the stored result."""
    shown = [el(Tag.TR, page.bdi(field), page.cite(payload.get(field), result_id, f"/{field}")) for field in fields]
    return page.table(shown, "Field", "Value")


def _selection(payload: dict[str, JsonValue], result_id: str, book: SourceBook) -> list[Node]:
    """The selected columns with section, shape, material, story and length (spec 0013 4.4.1)."""
    page = _page(book)
    nodes: list[Node] = [_heading("Columns"), _meta_table(page, result_id, payload, ("status", "draft"))]
    rows = []
    for index, row in enumerate(_rows(payload, "columns")):
        cells = [
            page.bdi(_text(row.get("frame_id"))),
            page.bdi(_text(row.get("section"))),
            page.bdi(_text(row.get("shape"))),
            page.bdi(_text(row.get("material"))),
            page.bdi(_text(row.get("story"))),
            page.cite(row.get("length_mm"), result_id, f"/columns/{index}/length_mm"),
        ]
        rows.append(el(Tag.TR, *cells))
    if rows:
        nodes.append(page.table(rows, "Frame", "Section", "Shape", "Material", "Story", "Length mm"))
    excluded = _rows(payload, "excluded")
    if excluded:
        nodes.append(_heading("Excluded frames"))
        nodes.append(
            page.table(
                [el(Tag.TR, page.bdi(_text(r.get("frame_id"))), page.bdi(_text(r.get("reason")))) for r in excluded],
                "Frame",
                "Reason",
            )
        )
    issues = _rows(payload, "issues")
    if issues:
        nodes.append(_heading("Selection issues"))
        nodes.append(
            page.table(
                [el(Tag.TR, page.bdi(_text(r.get("code"))), page.bdi(_text(r.get("name")))) for r in issues],
                "Code",
                "Name",
            )
        )
    return nodes


def _review(payload: dict[str, JsonValue], result_id: str, book: SourceBook) -> list[Node]:
    """The review by column (status per source, governing verdict) and the verdict-source members."""
    page = _page(book)
    nodes: list[Node] = [_heading("Column review"), _heading("Review state")]
    nodes.append(_meta_table(page, result_id, payload, ("complete", "draft")))
    nodes.append(
        page.table(
            [
                el(Tag.TR, page.bdi("Failing"), page.bdi(_text(payload.get("failing")))),
                el(Tag.TR, page.bdi("Attention"), page.bdi(_text(payload.get("attention")))),
            ],
            "Field",
            "Value",
        )
    )
    rows = []
    for index, row in enumerate(_rows(payload, "columns")):
        governing = row.get("governing")
        ref = governing.get("ref") if isinstance(governing, dict) else None
        ratio = governing.get("ratio") if isinstance(governing, dict) else None
        base = f"/columns/{index}/governing"
        cells = [
            page.bdi(_text(row.get("frame_id"))),
            page.bdi(_text(row.get("status"))),
            page.bdi(_text(row.get("host_status"))),
            page.bdi(_text(row.get("code_status"))),
            page.cite(ref, result_id, f"{base}/ref"),
            page.cite(ratio, result_id, f"{base}/ratio"),
            page.bdi(_text(row.get("not_checked"))),
            page.bdi(_text(row.get("gaps"))),
        ]
        rows.append(el(Tag.TR, *cells))
    if rows:
        nodes.append(page.table(rows, "Frame", "Status", "Host", "Code", "Governing", "Ratio", "Not checked", "Gaps"))
    members = []
    for index, member in enumerate(_rows(payload, "members")):
        base = f"/members/{index}"
        cells = [
            page.bdi(_text(member.get("frame_id"))),
            page.bdi(_text(member.get("source"))),
            page.bdi(_text(member.get("check_id"))),
            page.bdi(_text(member.get("status"))),
            page.cite(member.get("ratio"), result_id, f"{base}/ratio"),
        ]
        members.append(el(Tag.TR, *cells))
    if members:
        nodes.append(_heading("Verdict sources"))
        nodes.append(page.table(members, "Frame", "Source", "Check", "Status", "Ratio"))
    return nodes


def _quantity(page: _Page, result_id: str, pointer: str, body: JsonValue) -> Element:
    """A quantity cell: the value with its unit, citing the stored value field."""
    value = body.get("value") if isinstance(body, dict) else None
    unit = body.get("unit") if isinstance(body, dict) else None
    return page.cite(page.unit(_text(value), _text(unit)), result_id, f"{pointer}/value")


def _section_size(payload: dict[str, JsonValue], result_id: str, book: SourceBook) -> list[Node]:
    """The size chain of one rounded dimension: required, increment, rounded size (spec 0013 4.4.4)."""
    page = _page(book)
    rows = [
        el(Tag.TR, page.bdi("Required"), _quantity(page, result_id, "/required", payload.get("required"))),
        el(Tag.TR, page.bdi("Increment"), _quantity(page, result_id, "/increment", payload.get("increment"))),
        el(Tag.TR, page.bdi("Rounded size"), _quantity(page, result_id, "/size", payload.get("size"))),
        el(Tag.TR, page.bdi("Multiple"), page.cite(payload.get("multiple"), result_id, "/multiple")),
        el(Tag.TR, page.bdi("Status"), page.bdi(_text(payload.get("status")))),
        el(Tag.TR, page.bdi("Draft"), page.cite(payload.get("draft"), result_id, "/draft")),
    ]
    return [_heading("Size chain"), page.table(rows, "Field", "Value")]


def _match(payload: dict[str, JsonValue], result_id: str, book: SourceBook) -> list[Node]:
    """The match of the rounded size against the model sections: status, section, candidates."""
    page = _page(book)
    rows = [
        el(Tag.TR, page.bdi("Status"), page.bdi(_text(payload.get("status")))),
        el(Tag.TR, page.bdi("Section"), page.cite(payload.get("section"), result_id, "/section")),
        el(Tag.TR, page.bdi("Candidates"), page.bdi(_text(payload.get("names")))),
        el(Tag.TR, page.bdi("Draft"), page.cite(payload.get("draft"), result_id, "/draft")),
    ]
    return [_heading("Section match"), page.table(rows, "Field", "Value")]


def _change_set(payload: dict[str, JsonValue], result_id: str, book: SourceBook) -> list[Node]:
    """The generated change set: one frame-section item per accepted frame, and its issues."""
    page = _page(book)
    nodes: list[Node] = [_heading("Generated change set")]
    rows = []
    for index, item in enumerate(_rows(payload, "items")):
        cells = [
            page.bdi(_text(item.get("id"))),
            page.bdi(_text(item.get("kind"))),
            page.bdi(_text(item.get("frames"))),
            page.cite(item.get("section"), result_id, f"/items/{index}/section"),
        ]
        rows.append(el(Tag.TR, *cells))
    if rows:
        nodes.append(page.table(rows, "Item", "Kind", "Frames", "Section"))
    issues = [
        el(
            Tag.TR,
            page.bdi(_text(issue.get("frame_id"))),
            page.bdi(_text(issue.get("code"))),
            page.bdi(_text(issue.get("gap"))),
        )
        for issue in _rows(payload, "issues")
    ]
    if issues:
        nodes.append(page.table(issues, "Frame", "Code", "Gap"))
    return nodes


def _design_record(payload: dict[str, JsonValue], result_id: str, book: SourceBook) -> list[Node]:
    """The accepted design record: revision identity, hash, the changed frames, selection and review."""
    page = _page(book)
    nodes: list[Node] = [
        _heading("Design record"),
        _meta_table(page, result_id, payload, ("revision", "fingerprint", "file_sha256", "draft")),
    ]
    nodes.append(
        page.table(
            [
                el(Tag.TR, page.bdi("Selection"), page.cite(payload.get("selection"), result_id, "/selection")),
                el(Tag.TR, page.bdi("Review"), page.cite(payload.get("review"), result_id, "/review")),
            ],
            "Field",
            "Value",
        )
    )
    changed = []
    for index, row in enumerate(_rows(payload, "changed")):
        cells = [
            page.bdi(_text(row.get("frame_id"))),
            page.bdi(_text(row.get("from_section"))),
            page.cite(row.get("to_section"), result_id, f"/changed/{index}/to_section"),
        ]
        changed.append(el(Tag.TR, *cells))
    if changed:
        nodes.append(_heading("Changed frames"))
        nodes.append(page.table(changed, "Frame", "From section", "To section"))
    return nodes


def _frame_map(payload: dict[str, JsonValue], result_id: str, book: SourceBook) -> list[Node]:
    """The frame-element map: matched pairs with their distances, and every unpaired id (spec 0013 4.10)."""
    page = _page(book)
    nodes: list[Node] = [_heading("Frame element map"), _meta_table(page, result_id, payload, ("complete", "draft"))]
    rows = []
    for index, pair in enumerate(_rows(payload, "pairs")):
        base = f"/pairs/{index}"
        cells = [
            page.bdi(_text(pair.get("frame_id"))),
            page.bdi(_text(pair.get("unique_id"))),
            page.cite(pair.get("element_id"), result_id, f"{base}/element_id"),
            page.cite(pair.get("type_id"), result_id, f"{base}/type_id"),
            page.bdi(_text(pair.get("basis"))),
            page.cite(pair.get("lower_distance_mm"), result_id, f"{base}/lower_distance_mm"),
            page.cite(pair.get("upper_distance_mm"), result_id, f"{base}/upper_distance_mm"),
        ]
        rows.append(el(Tag.TR, *cells))
    if rows:
        nodes.append(page.table(rows, "Frame", "Element", "Element id", "Type id", "Basis", "Lower mm", "Upper mm"))
    ambiguous = [
        el(
            Tag.TR,
            page.bdi(_text(row.get("side"))),
            page.bdi(_text(row.get("id"))),
            page.bdi(_text(row.get("candidates"))),
        )
        for row in _rows(payload, "ambiguous")
    ]
    if ambiguous:
        nodes.append(_heading("Ambiguous"))
        nodes.append(page.table(ambiguous, "Side", "Id", "Candidates"))
    for key, label, field in (
        ("unmatched_frames", "Unmatched frames", "frame_id"),
        ("unmatched_elements", "Unmatched elements", "unique_id"),
    ):
        unmatched = [el(Tag.TR, page.bdi(_text(row.get(field)))) for row in _rows(payload, key)]
        if unmatched:
            nodes.append(_heading(label))
            nodes.append(page.table(unmatched, "Id"))
    conflicts = [
        el(
            Tag.TR,
            page.bdi(_text(row.get("frame_id"))),
            page.bdi(_text(row.get("unique_id"))),
            page.bdi(_text(row.get("geometric_unique_id"))),
        )
        for row in _rows(payload, "conflicts")
    ]
    if conflicts:
        nodes.append(_heading("Conflicts"))
        nodes.append(page.table(conflicts, "Frame", "Element", "Geometric element"))
    return nodes


def _revit_plan(payload: dict[str, JsonValue], result_id: str, book: SourceBook) -> list[Node]:
    """The Revit update plan: new types, assignments, unchanged and blocked pairs, orientation."""
    page = _page(book)
    nodes: list[Node] = [_heading("Revit update plan"), _meta_table(page, result_id, payload, ("complete", "draft"))]
    new_types = []
    for index, row in enumerate(_rows(payload, "new_types")):
        roles = row.get("roles")
        cells = [
            page.bdi(_text(row.get("family"))),
            page.bdi(_text(row.get("section"))),
            page.cite(row.get("name"), result_id, f"/new_types/{index}/name"),
            page.bdi(_text(row.get("from_unique_id"))),
            page.bdi(_text(row.get("origins"))),
            page.bdi(", ".join(sorted(roles)) if isinstance(roles, dict) else ""),
        ]
        new_types.append(el(Tag.TR, *cells))
    if new_types:
        nodes.append(_heading("New types"))
        nodes.append(page.table(new_types, "Family", "Section", "Name", "From element", "Origins", "Roles"))
    assignments = []
    for index, row in enumerate(_rows(payload, "assignments")):
        field = "new_type_name" if row.get("new_type_name") is not None else "type_id"
        cells = [
            page.bdi(_text(row.get("unique_id"))),
            page.bdi(_text(row.get("element_id"))),
            page.bdi(_text(row.get("from_type_id"))),
            page.cite(row.get(field), result_id, f"/assignments/{index}/{field}"),
            page.bdi(_text(row.get("origin"))),
        ]
        assignments.append(el(Tag.TR, *cells))
    if assignments:
        nodes.append(_heading("Assignments"))
        nodes.append(page.table(assignments, "Element", "Element id", "From type", "To type", "Origin"))
    no_change = [
        el(Tag.TR, page.bdi(_text(row.get("unique_id"))), page.bdi(_text(row.get("type_id"))))
        for row in _rows(payload, "no_change")
    ]
    if no_change:
        nodes.append(_heading("No change"))
        nodes.append(page.table(no_change, "Element", "Type id"))
    blocked = [
        el(Tag.TR, page.bdi(_text(row.get("frame_id"))), page.bdi(_text(row.get("code"))))
        for row in _rows(payload, "not_updatable")
    ]
    if blocked:
        nodes.append(_heading("Not updatable"))
        nodes.append(page.table(blocked, "Frame", "Code"))
    orientation = []
    for index, row in enumerate(_rows(payload, "orientation")):
        raw_rotations = row.get("rotations")
        rotations = raw_rotations if isinstance(raw_rotations, list) else []
        cells = [page.bdi(_text(row.get("frame_id")))]
        for position, ref in enumerate(rotations):
            cells.append(page.cite(ref, result_id, f"/orientation/{index}/rotations/{position}"))
        orientation.append(el(Tag.TR, *cells))
    if orientation:
        nodes.append(_heading("Orientation unverified"))
        nodes.append(page.table(orientation, "Frame", "ETABS rotation", "Revit rotation"))
    return nodes


def _revit_readback(payload: dict[str, JsonValue], result_id: str, book: SourceBook) -> list[Node]:
    """The Revit read-back: status, the revisions before and after, and every issue."""
    page = _page(book)
    nodes: list[Node] = [_heading("Revit read-back")]
    nodes.append(
        page.table(
            [
                el(Tag.TR, page.bdi("Status"), page.bdi(_text(payload.get("status")))),
                el(
                    Tag.TR,
                    page.bdi("Revision before"),
                    page.cite(payload.get("before_revision"), result_id, "/before_revision"),
                ),
                el(
                    Tag.TR,
                    page.bdi("Revision after"),
                    page.cite(payload.get("after_revision"), result_id, "/after_revision"),
                ),
                el(Tag.TR, page.bdi("Draft"), page.cite(payload.get("draft"), result_id, "/draft")),
            ],
            "Field",
            "Value",
        )
    )
    issues = [
        el(Tag.TR, page.bdi(_text(row.get("unique_id"))), page.bdi(_text(row.get("code"))))
        for row in _rows(payload, "issues")
    ]
    if issues:
        nodes.append(page.table(issues, "Element", "Code"))
    return nodes


def _run_output(payload: dict[str, JsonValue], result_id: str, book: SourceBook) -> list[Node]:
    """The Revit run output: plan and read-back references, the written count, the unsaved notice.

    A footing workflow output renders through the footing renderer and any other output through the
    generic renderer, so the reports of those workflows read exactly as before.
    """
    value = payload.get("value")
    if not (isinstance(value, dict) and value.keys() >= _REVIT_OUTPUT_KEYS):
        from eng_harness.report._footing import _run_output as footing_run_output

        return footing_run_output(payload, result_id, book)
    page = _page(book)
    rows = [
        el(Tag.TR, page.bdi("Plan"), page.cite(value.get("plan"), result_id, "/value/plan")),
        el(Tag.TR, page.bdi("Read-back"), page.cite(value.get("readback"), result_id, "/value/readback")),
        el(Tag.TR, page.bdi("Written"), page.cite(value.get("written"), result_id, "/value/written")),
        el(Tag.TR, page.bdi("Signed"), page.cite(value.get("signed"), result_id, "/value/signed")),
    ]
    nodes: list[Node] = [_heading("Revit update"), page.table(rows, "Field", "Value")]
    if value.get("revit_unsaved") is True:
        nodes.append(
            el(
                Tag.P,
                Text("The Revit document is unsaved: the harness neither saves nor closes it; save it in Revit."),
            )
        )
    return nodes


def _verdict_problem(verdict: Mapping[str, JsonValue], *, require_clause: bool = True) -> str:
    """Why a stored verdict fails the source rule, or empty when it carries source, check and clause.

    A review member is a summary without a clause (the clause is read on the verdict it keys), so
    members are checked with `require_clause` false.
    """
    source = verdict.get("source")
    if source not in _SOURCES:
        return f"source {source!r} is not host or code_pack"
    check_id = verdict.get("check_id")
    pattern = CODE_PACK_CHECK_ID if source == "code_pack" else HOST_CHECK_ID
    if not isinstance(check_id, str) or not re.fullmatch(pattern, check_id):
        return f"check id {check_id!r} does not belong to source {source}"
    if require_clause and source == "code_pack" and not verdict.get("clause"):
        return "a code_pack verdict has no clause"
    return ""


def _at(payload: JsonValue, tokens: tuple[str, ...]) -> JsonValue:
    """The node at a reference pointer (the kinds validate the shape; a miss raises)."""
    node: JsonValue = payload
    for token in tokens:
        if isinstance(node, list):
            node = node[int(token)]
        elif isinstance(node, dict):
            node = node[token]
        else:
            raise KeyError(token)
    return node


def audit_verdict_sources(reader: JournalReader, store: ResultStore) -> list[VerdictFinding]:
    """Every verdict a column review references without a source, a check id or a required clause.

    Beside the edit cycle's `audit_value_sources` (spec 0013 section 4.10, AC21): each member of each
    journaled `harness.column_review/1` must name its source and check, and each column's governing
    reference must resolve to a stored verdict that does the same, with a clause for `code_pack`.
    """
    found: list[VerdictFinding] = []
    for event in reader.events():
        step = event.payload
        if not isinstance(step, ev.StepCompleted) or step.result is None or event.path is None:
            continue
        result_id, _ = parse_ref(step.result.ref)
        if store.get(result_id).kind != _REVIEW_KIND:
            continue
        payload = store.payload(result_id)
        for member in _rows(payload, "members"):
            problem = _verdict_problem(member, require_clause=False)
            if problem:
                found.append(VerdictFinding(event.path, _text(member.get("frame_id")), problem))
        for column in _rows(payload, "columns"):
            governing = column.get("governing")
            ref = governing.get("ref") if isinstance(governing, dict) else None
            frame_id = _text(column.get("frame_id"))
            if ref is None:
                continue
            try:
                target_id, tokens = parse_ref(ref if isinstance(ref, str) else "")
                verdict = _at(store.payload(target_id), tokens)
            except (ContractError, KeyError, IndexError, TypeError, ValueError) as error:
                found.append(VerdictFinding(event.path, frame_id, f"governing verdict unreadable: {error}"))
                continue
            if not isinstance(verdict, dict):
                found.append(VerdictFinding(event.path, frame_id, "governing verdict is not an object"))
                continue
            if problem := _verdict_problem(verdict):
                found.append(VerdictFinding(event.path, frame_id, problem))
    return found


def register() -> None:
    """Register the column renderers (called from `_sections` and from `eng_harness.report`)."""
    register_renderer("harness.column_selection/1", _selection)
    register_renderer("harness.column_review/1", _review)
    register_renderer("harness.section_size/1", _section_size)
    register_renderer("harness.column_match/1", _match)
    register_renderer("harness.generated_change_set/1", _change_set)
    register_renderer("harness.column_design_record/1", _design_record)
    register_renderer("harness.frame_element_map/1", _frame_map)
    register_renderer("harness.revit_column_update/1", _revit_plan)
    register_renderer("harness.revit_column_readback/1", _revit_readback)
    register_renderer("harness.run_output/1", _run_output)
