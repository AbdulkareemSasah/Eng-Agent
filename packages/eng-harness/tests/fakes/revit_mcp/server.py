"""Synthetic revit-mcp server: a test double, never packaged (spec 0019 section 4.13, ADR-0037 item 3).

Run as a script over stdio. The tool list is generated from ``schemas.json`` (the documented input
schemas of the 31 allowlisted ``revit_*`` tools at the pinned commit, with the toolset, server
timeout class, output kind and annotations each tool is listed with). Replies follow the
revit-mcp envelope shape: a success envelope (``ok``, ``kind``, ``summary``, ``data``,
``complete``, ``warnings``, ``provenance`` with ``host`` carrying program, version, pid,
``model_id`` and ``model_revision``) as both ``structuredContent`` and one JSON text block, and
``isError`` with the failure envelope on failure.

Served replies: ``revit_get_server_info`` and ``revit_get_model_status`` (the documented T2
replies), since plan 0019 T6 the read tools the state reader calls (`revit_list_levels`,
`revit_list_grids`, `revit_list_structural_columns`, `revit_list_structural_framing`,
`revit_get_elements`, `revit_get_element_parameters`, `revit_get_type_parameters`,
`revit_list_family_types`, `revit_list_structural_section_types`, `revit_list_worksets`,
`revit_get_model_warnings`) over one small fixed model, and since plan 0019 T7 the file tools
(`revit_open_document`, `revit_save_document`, `revit_save_document_as`,
`revit_save_document_checkpoint`, `revit_apply_document_checkpoint`,
`revit_list_document_checkpoints`) over a small stateful document session, all in the server's
real fake-mode shapes (observed from the pinned server's `--host-mode fake` replies over one
persistent stdio session; no server code is copied). Paged lists honour `offset`/`limit`. Since
plan 0019 T9 `revit_check_model` runs the server's §12 checks the fake model can evidence (a
structural element without a type, a column on no level, zero-length framing, and one grouped
`HOST_WARNING` per model warning). Since plan 0019 T8 the fake also serves the four write tools
(`revit_create_family_type`, `revit_set_family_type_parameters`, `revit_set_element_parameters`,
`revit_set_element_type`) against that model: writes mutate the stored types, parameters and
element types, bump the revision, and answer the real write envelope (``data`` with `model_id`
and `model_revision`, plus a top-level `changes` block beside `provenance`). Since plan 0019 T10
every write is journaled by `op_id` (the same key with the same inputs replays the first reply,
different inputs are `CONFLICT`, as the server journals it) and `revit_reconcile_operation`
answers `applied`/`not_applied` from that journal (`reason: unknown_op_id` when the server never
saw the key, also observed); `revit_list_change_records` and `revit_get_change_impact` report the
journaled writes as extra evidence. Fault injection by environment: `FAKE_REVIT_TIMEOUT_AFTER_APPLY`
and `FAKE_REVIT_TIMEOUT_NO_EFFECT` hold comma-separated tool names; the named fault fires once
per tool (the write is applied and journaled, then a `TIMEOUT_UNKNOWN_OUTCOME` failure envelope
answers instead of the reply; or the failure answers `TIMEOUT_NO_EFFECT` before anything is
applied). Every other allowlisted tool is refused with `INVALID_ARGUMENT`.
The fake imports no revit-mcp code: every reply shape above is written fresh from the documented
replies. Documented deviations from the live server: the fake reports its own process pid (the
real fake host reports the bound instance pid in provenance) where the live server stamps
``mdl_<ULID>`` for the bound Revit instance; ``capabilities`` is empty; the envelope timestamp and
duration are fixed. Revision moves mirror the real fake host: every committed write (open, save,
save-as, checkpoint save and apply) increments ``model_revision`` by one, so the adapter's own
save is an expected revision move, not outside change (deviation from spec 0019 AC22's "revision
kept", which the server does not do). The unreadable-rotation column carries
``rotation_deg: null`` where the live schema types the field as a number, so a reader can leave
its neutral row out (plan 0019 T6).
"""

import asyncio
import json
import os
from pathlib import Path, PureWindowsPath
from typing import Any

from mcp import types
from mcp.server import Server, ServerRequestContext
from mcp.server.stdio import stdio_server

SCHEMAS = json.loads((Path(__file__).resolve().parent / "schemas.json").read_text())
TOOLS: dict[str, dict[str, Any]] = {t["name"]: t["input_schema"] for t in SCHEMAS["tools"]}
META: dict[str, dict[str, Any]] = {
    t["name"]: {
        "timeout_class": t["timeout_class"],
        "toolset": t["toolset"],
        "outputKind": t["output_kind"],
    }
    for t in SCHEMAS["tools"]
}
DESCRIPTIONS: dict[str, str] = {t["name"]: t["description"] for t in SCHEMAS["tools"]}
ANNOTATIONS: dict[str, dict[str, bool]] = {t["name"]: t["annotations"] for t in SCHEMAS["tools"]}

PID = int(os.environ.get("FAKE_REVIT_PID") or os.getpid())  # the bound instance pid (a test may pin it)
PROGRAM = "Revit"
HOST_VERSION = "2026"  # the fake host version reported in provenance and status
SERVER_VERSION = "1.0.0rc1"  # the server version at the pinned commit
STARTED_AT = "2026-01-01T00:00:00.000Z"  # the fake reports a fixed envelope timestamp
# The six toolsets the allowlist section enables (spec 0019 section 4.4).
TOOLSETS = ("core", "read", "structure_read", "families", "file", "edit")
MODEL_ID = "mdl_fake0001"  # the live server stamps mdl_<ULID>; the fake stamps a fixed id
MODEL_REVISION = 41
DOCUMENT = "tower.rvt"
# The one stateful document session of plan 0019 T7 (the real fake host keeps the same fields
# across one serve session; each `call` of the real binary is a fresh session of its own).
_STATE: dict[str, Any] = {
    "model_id": MODEL_ID,
    "revision": MODEL_REVISION,
    "title": DOCUMENT,
    "path": "C:\\models\\tower.rvt",
    "dirty": False,
    "workshared": False,
    "checkpoints": [],
    "checkpoint_seq": 0,
    "open_seq": 0,
    "journal": {},
    "change_records": [{"id": "cr-1", "reason": "initial issue", "date": "2026-01-01"}],
    "changed": [],
    "change_seq": 1,
}


def _fault_tools(name: str) -> set[str]:
    return {tool.strip() for tool in os.environ.get(name, "").split(",") if tool.strip()}


_TIMEOUT_AFTER_APPLY: set[str] = _fault_tools("FAKE_REVIT_TIMEOUT_AFTER_APPLY")
_TIMEOUT_NO_EFFECT: set[str] = _fault_tools("FAKE_REVIT_TIMEOUT_NO_EFFECT")
_MM_PER_FT = 304.8  # the server converts internal feet to the `_mm` wire fields

# One small fixed model in the documented fake-mode shapes: three levels, two grids, two columns
# (one complete, one without a readable rotation or a complete section) and two beams (one
# complete, one with an incomplete section), four structural types plus one circular type with no
# instances. Element ids stay below the signed 64-bit ceiling the refs promise.
LEVELS: list[dict[str, Any]] = [
    {"unique_id": "level-l1", "element_id": 100001, "name": "L1", "elevation_mm": 0.0},
    {"unique_id": "level-l2", "element_id": 100002, "name": "L2", "elevation_mm": 3500.0},
    {"unique_id": "level-l3", "element_id": 100003, "name": "L3", "elevation_mm": 7000.0},
]
GRIDS: list[dict[str, Any]] = [
    {"unique_id": "grid-a", "element_id": 100011, "name": "A"},
    {"unique_id": "grid-1", "element_id": 100012, "name": "1"},
]
COLUMNS: list[dict[str, Any]] = [
    {
        "unique_id": "uid-test-col1",
        "element_id": 2000001,
        "name": "Column C1",
        "base_level": {"unique_id": "level-l1", "name": "L1"},
        "top_level": {"unique_id": "level-l2", "name": "L2"},
        "base_offset_mm": 0.0,
        "top_offset_mm": 0.0,
        "position": {"x_mm": 0.0, "y_mm": 0.0},
        "rotation_deg": 0.0,
        "slanted": False,
        "analytical_uid": None,
    },
    {
        "unique_id": "uid-test-col2",
        "element_id": 2000002,
        "name": "Column C2",
        "base_level": {"unique_id": "level-l2", "name": "L2"},
        "top_level": {"unique_id": "level-l3", "name": "L3"},
        "base_offset_mm": 0.0,
        "top_offset_mm": 0.0,
        "position": {"x_mm": 5000.0, "y_mm": 0.0},
        "rotation_deg": None,
        "slanted": False,
        "analytical_uid": None,
    },
]
FRAMING: list[dict[str, Any]] = [
    {
        "unique_id": "uid-test-beam1",
        "element_id": 2001001,
        "name": "Beam B1",
        "level": {"unique_id": "level-l2", "name": "L2"},
        "usage": "beam",
        "start": {"x_mm": 0.0, "y_mm": 0.0, "z_mm": 3500.0},
        "end": {"x_mm": 5000.0, "y_mm": 0.0, "z_mm": 3500.0},
        "length_mm": 5000.0,
        "join_start": True,
        "join_end": True,
        "analytical_uid": None,
    },
    {
        "unique_id": "uid-test-beam2",
        "element_id": 2001002,
        "name": "Beam B2",
        "level": {"unique_id": "level-l2", "name": "L2"},
        "usage": "beam",
        "start": {"x_mm": 0.0, "y_mm": 5000.0, "z_mm": 3500.0},
        "end": {"x_mm": 5000.0, "y_mm": 5000.0, "z_mm": 3500.0},
        "length_mm": 5000.0,
        "join_start": True,
        "join_end": True,
        "analytical_uid": None,
    },
]
# (unique_id, element_id, family, name, category) per type; dimensions in the section-types shape.
TYPES: list[dict[str, Any]] = [
    {
        "unique_id": "type-col-400",
        "element_id": 300001,
        "family": "Concrete-Rectangular-Column",
        "name": "400x400",
        "category": "OST_StructuralColumns",
        "shape": "rectangular",
        "dimensions": {"b_mm": 400.0, "d_mm": 400.0},
        "parameters": [
            {"key": "b", "name": "b", "storage": "double", "value": 400.0, "unit": "mm"},
            {"key": "h", "name": "h", "storage": "double", "value": 400.0, "unit": "mm"},
            {"key": "Material", "name": "Material", "storage": "text", "value": "Concrete C30", "unit": "none"},
        ],
    },
    {
        "unique_id": "type-col-partial",
        "element_id": 300002,
        "family": "Concrete-Rectangular-Column",
        "name": "400x-",
        "category": "OST_StructuralColumns",
        "shape": "rectangular",
        "dimensions": {"b_mm": 400.0},
        "parameters": [
            {"key": "b", "name": "b", "storage": "double", "value": 400.0, "unit": "mm"},
        ],
    },
    {
        "unique_id": "type-beam-300x600",
        "element_id": 300003,
        "family": "Concrete-Rectangular-Beam",
        "name": "300x600",
        "category": "OST_StructuralFraming",
        "shape": "rectangular",
        "dimensions": {"b_mm": 300.0, "d_mm": 600.0},
        "parameters": [
            {"key": "b", "name": "b", "storage": "double", "value": 300.0, "unit": "mm"},
            {"key": "h", "name": "h", "storage": "double", "value": 600.0, "unit": "mm"},
            {"key": "Material", "name": "Material", "storage": "text", "value": "Concrete C30", "unit": "none"},
        ],
    },
    {
        "unique_id": "type-beam-partial",
        "element_id": 300004,
        "family": "Concrete-Rectangular-Beam",
        "name": "300x-",
        "category": "OST_StructuralFraming",
        "shape": "rectangular",
        "dimensions": {"b_mm": 300.0},
        "parameters": [
            {"key": "b", "name": "b", "storage": "double", "value": 300.0, "unit": "mm"},
        ],
    },
    {
        "unique_id": "type-col-round",
        "element_id": 300005,
        "family": "Concrete-Circular-Column",
        "name": "D350",
        "category": "OST_StructuralColumns",
        "shape": "round",
        "dimensions": {"d_mm": 350.0},
        "parameters": [
            {"key": "Diameter", "name": "Diameter", "storage": "double", "value": 350.0, "unit": "mm"},
        ],
    },
]
_TYPE_BY_UID = {row["unique_id"]: row for row in TYPES}
# Instance type and parameters per element unique_id, as the fake host would store them.
ELEMENT_TYPE: dict[str, str] = {
    "uid-test-col1": "type-col-400",
    "uid-test-col2": "type-col-partial",
    "uid-test-beam1": "type-beam-300x600",
    "uid-test-beam2": "type-beam-partial",
}
ELEMENT_PARAMETERS: dict[str, list[dict[str, Any]]] = {
    "uid-test-col1": [
        {
            "key": "Cross-Section Rotation",
            "name": "Cross-Section Rotation",
            "storage": "double",
            "value": 0.0,
            "unit": "deg",
        },
    ],
    "uid-test-beam1": [
        {
            "key": "Cross-Section Rotation",
            "name": "Cross-Section Rotation",
            "storage": "double",
            "value": 0.0,
            "unit": "deg",
        },
    ],
}
WORKSETS: list[dict[str, Any]] = [
    {"name": "Shared Levels and Grids", "kind": "shared", "id": 1},
    {"name": "Workset1", "kind": "user", "id": 2},
]
MODEL_WARNINGS: list[dict[str, Any]] = [
    {
        "code": "WALL_JOIN",
        "description": "Wall and floor overlap slightly",
        "severity": "warning",
        "count": 1,
        "elements": ["uid-test-col1"],
    },
]
_CREATED_COUNT = 0  # created types are numbered from 1 (unique_id type-created-0001, ...)


_TITLE = object()  # sentinel: provenance document is the current document title string


def _document_object() -> dict[str, Any]:
    """The document item of the file-tool replies (`{title, path, model_id, active, dirty}`)."""
    return {
        "title": _STATE["title"],
        "path": _STATE["path"],
        "model_id": _STATE["model_id"],
        "active": True,
        "dirty": _STATE["dirty"],
    }


def _host(document: Any = _TITLE) -> dict[str, Any]:
    """The provenance host block of the documented replies."""
    return {
        "program": PROGRAM,
        "version": HOST_VERSION,
        "pid": PID,
        "addin_version": "1.0.0.0",
        "document": _STATE["title"] if document is _TITLE else document,
        "model_id": _STATE["model_id"],
        "model_revision": _STATE["revision"],
    }


def _success(
    tool: str, summary: dict[str, Any], data: dict[str, Any], *, host_document: Any = _TITLE
) -> dict[str, Any]:
    """One documented success envelope (``revit.<suffix>/1`` kind from ``schemas.json``)."""
    return {
        "ok": True,
        "kind": META[tool]["outputKind"],
        "summary": summary,
        "data": data,
        "complete": True,
        "warnings": [],
        "provenance": {
            "tool": f"revit-mcp/{tool}",
            "tool_version": SERVER_VERSION,
            "host": _host(host_document),
            "started_at": STARTED_AT,
            "duration_ms": 30,
        },
    }


def _failure(tool: str, code: str, message: str, *, op_id: str | None = None) -> dict[str, Any]:
    """One documented failure envelope; `tool` is kept for the call sites that name it."""
    del tool
    error: dict[str, Any] = {"code": code, "message": message, "retryable": False}
    if op_id is not None:
        error["op_id"] = op_id
    return {"ok": False, "error": error}


def _journal_seen(tool: str, args: dict[str, Any]) -> dict[str, Any] | None:
    """The replayed reply or `CONFLICT` failure for a journaled `op_id`; `None` when unseen or keyless."""
    op_id = args.get("op_id")
    if not isinstance(op_id, str) or not op_id:
        return None
    journal: dict[str, tuple[str, dict[str, Any]]] = _STATE["journal"]
    seen = journal.get(op_id)
    if seen is None:
        return None
    if seen[0] == json.dumps(args, sort_keys=True):
        return seen[1]
    return _failure(tool, "CONFLICT", f"op_id {op_id!r} was already used with different inputs", op_id=op_id)


def _record_change(tool: str, op_id: str, body: dict[str, Any]) -> None:
    """One change record plus its created/updated rows, as reconciliation evidence."""
    _STATE["change_seq"] += 1
    _STATE["change_records"].append(
        {"id": f"cr-{_STATE['change_seq']}", "reason": f"{tool} {op_id}", "date": "2026-01-01"}
    )
    raw_changes = body.get("changes")
    changes: dict[str, Any] = (
        {str(key): value for key, value in raw_changes.items()} if isinstance(raw_changes, dict) else {}
    )
    for kind in ("created", "updated"):
        for row in changes.get(kind) or []:
            if isinstance(row, dict):
                _STATE["changed"].append({**row, "kind": kind[:-1]})
    if "document" in (body.get("data") or {}):
        _STATE["changed"].append({"kind": "document", "tool": tool, "op_id": op_id})


def _lost_reply(tool: str, op_id: str) -> dict[str, Any] | None:
    """The `TIMEOUT_UNKNOWN_OUTCOME` failure of a consumed after-apply fault, else `None`."""
    if tool not in _TIMEOUT_AFTER_APPLY:
        return None
    _TIMEOUT_AFTER_APPLY.discard(tool)
    return _failure(tool, "TIMEOUT_UNKNOWN_OUTCOME", "reply lost after the write was applied", op_id=op_id)


def _no_effect_reply(tool: str, args: dict[str, Any]) -> dict[str, Any] | None:
    """The `TIMEOUT_NO_EFFECT` failure of a consumed before-apply fault, else `None`."""
    if tool not in _TIMEOUT_NO_EFFECT:
        return None
    _TIMEOUT_NO_EFFECT.discard(tool)
    op_id = args.get("op_id")
    return _failure(
        tool,
        "TIMEOUT_NO_EFFECT",
        "the request never started",
        op_id=op_id if isinstance(op_id, str) else None,
    )


def _paged(tool: str, items: list[dict[str, Any]], args: dict[str, Any]) -> dict[str, Any]:
    """One paged list reply: `offset`/`limit` slice `items` (server default 0/200, ceiling 5000)."""
    offset = int(args.get("offset") or 0)
    limit = int(args.get("limit") or 200)
    page = items[offset : offset + limit]
    summary = {"count": len(page), "total": len(items), "offset": offset, "limit": limit}
    return _success(tool, summary, {"items": page, "total": len(items), "offset": offset, "limit": limit})


def _server_info() -> dict[str, Any]:
    """The documented ``revit_get_server_info`` reply over the fixed fake instance."""
    data = {
        "server_version": SERVER_VERSION,
        "protocol_version": "1",
        "toolsets": list(TOOLSETS),
        "connected": True,
        "instances": [
            {
                "pid": PID,
                "revit_year": 2026,
                "addin_version": "1.0.0.0",
                "channel": f"revit-mcp-{PID}",
                "documents": [],
            }
        ],
        "capabilities": {},
        "plans_count": 0,
    }
    return _success("revit_get_server_info", {"count": 1}, data)


def _model_status() -> dict[str, Any]:
    """The documented ``revit_get_model_status`` reply over the current fake document."""
    data = {
        "connected": True,
        "model_id": _STATE["model_id"],
        "document": _STATE["title"],
        "path": _STATE["path"],
        "model_revision": _STATE["revision"],
        "dirty": _STATE["dirty"],
        "workshared": _STATE["workshared"],
    }
    return _success("revit_get_model_status", {"count": 1}, data)


def _level_of(row: dict[str, Any]) -> dict[str, Any] | None:
    ref = row.get("base_level") or row.get("level")
    return dict(ref) if isinstance(ref, dict) else None


def _location_of(row: dict[str, Any], *, category: str) -> dict[str, Any]:
    """The `get_elements` location record in the documented shape (point for columns, curve for framing)."""
    if category == "OST_StructuralFraming":
        start = row["start"]
        end = row["end"]
        return {
            "kind": "curve",
            "start_mm": [start["x_mm"], start["y_mm"], start["z_mm"]],
            "end_mm": [end["x_mm"], end["y_mm"], end["z_mm"]],
            "rotation_deg": 0.0,
        }
    level = _level_of(row) or {}
    elevation = next((item["elevation_mm"] for item in LEVELS if item["unique_id"] == level.get("unique_id")), 0.0)
    return {
        "kind": "point",
        "point_mm": [row["position"]["x_mm"], row["position"]["y_mm"], elevation + row["base_offset_mm"]],
        "rotation_deg": row["rotation_deg"],
    }


def _element_detail(row: dict[str, Any], *, category: str) -> dict[str, Any]:
    """One full element record for `revit_get_elements`, in the documented fake-mode shape."""
    type_row = _TYPE_BY_UID[ELEMENT_TYPE[row["unique_id"]]]
    level = _level_of(row)
    return {
        "unique_id": row["unique_id"],
        "element_id": row["element_id"],
        "name": row["name"],
        "category": category,
        "level_unique_id": level["unique_id"] if level else None,
        "level_name": level["name"] if level else None,
        "type_unique_id": type_row["unique_id"],
        "type_name": type_row["name"],
        "position_ft": [0.0, 0.0, 0.0],
        "design_option_unique_id": None,
        "host_uid": None,
        "location": _location_of(row, category=category),
        "level": level,
        "type": {"unique_id": type_row["unique_id"], "family": type_row["family"], "name": type_row["name"]},
        "material": None,
        "parameters": ELEMENT_PARAMETERS.get(row["unique_id"], []),
        "host_unique_id": None,
        "hosted_unique_ids": [],
        "length_ft": (row["length_mm"] / _MM_PER_FT) if category == "OST_StructuralFraming" else None,
        "connected": True,
    }


def _all_elements() -> list[dict[str, Any]]:
    """Every structural element detail, columns first (the order the reader asks for them)."""
    return [_element_detail(row, category="OST_StructuralColumns") for row in COLUMNS] + [
        _element_detail(row, category="OST_StructuralFraming") for row in FRAMING
    ]


def _find_element(ref: Any) -> dict[str, Any] | None:
    if not isinstance(ref, dict):
        return None
    for row in _all_elements():
        if ref.get("unique_id") == row["unique_id"] or ref.get("element_id") == row["element_id"]:
            return row
    return None


def _type_summary(type_row: dict[str, Any]) -> dict[str, Any]:
    return {
        "unique_id": type_row["unique_id"],
        "element_id": type_row["element_id"],
        "family": type_row["family"],
        "name": type_row["name"],
        "category": type_row["category"],
    }


def _write_success(tool: str, extra: dict[str, Any]) -> dict[str, Any]:
    """One documented write envelope: summary/data carry the change counts and the payload, the
    envelope also carries the top-level ``changes`` object the pinned server sends on writes."""
    summary = {"created": 0, "updated": 0, "deleted": 0, "model_revision": _STATE["revision"], **extra}
    data = {"model_id": _STATE["model_id"], "model_revision": _STATE["revision"], **extra}
    body = _success(tool, summary, data, host_document=_document_object())
    body["changes"] = {"created": [], "updated": [], "deleted": [], **extra, "model_revision": _STATE["revision"]}
    return body


def _need_path(tool: str, args: dict[str, Any]) -> dict[str, Any] | None:
    """The failure envelope when `path` is not a non-empty string, else `None`."""
    value = args.get("path")
    if not isinstance(value, str) or not value:
        return {
            "ok": False,
            "error": {
                "code": "INVALID_ARGUMENT",
                "message": "path is required",
                "field": "path",
                "expected": "absolute path",
                "received": value,
                "retryable": False,
                "op_id": args.get("op_id"),
            },
        }
    del tool
    return None


def _file_reply(tool: str, args: dict[str, Any]) -> dict[str, Any] | None:
    """The documented file-tool replies of plan 0019 T7 over the stateful session; `None` otherwise.

    Revision moves mirror the pinned fake host over one persistent session: every committed
    write (open, save, save-as, checkpoint save and apply) increments it by one. Save-as keeps
    the stamped `model_id`; open mints a new one. The
    same `op_id` with the same arguments replays the first reply; with different arguments it is
    `CONFLICT`, as the server journals it.
    """
    if tool == "revit_list_document_checkpoints":
        items = [dict(row) for row in _STATE["checkpoints"]]
        return _success(
            tool, {"count": len(items), "total": len(items)}, {"items": items, "total": len(items)}, host_document=None
        )
    if tool not in (
        "revit_open_document",
        "revit_save_document",
        "revit_save_document_as",
        "revit_save_document_checkpoint",
        "revit_apply_document_checkpoint",
    ):
        return None
    op_id = args.get("op_id")
    if not isinstance(op_id, str) or not op_id:
        return _failure(tool, "INVALID_ARGUMENT", "op_id is required")
    key = json.dumps(args, sort_keys=True)
    seen = _journal_seen(tool, args)
    if seen is not None:
        return seen
    if (lost := _no_effect_reply(tool, args)) is not None:
        return lost
    body: dict[str, Any]
    if tool == "revit_open_document":
        bad = _need_path(tool, args)
        if bad is not None:
            return bad
        _STATE["open_seq"] += 1
        _STATE["model_id"] = f"mdl_fake{_STATE['open_seq'] + 1:04d}"
        _STATE["path"] = args["path"]
        _STATE["title"] = PureWindowsPath(str(args["path"])).name
        _STATE["revision"] += 1
        body = _write_success(tool, {"document": _document_object()})
        _STATE["dirty"] = True  # the pinned fake host reports the opened document dirty in status
    elif tool == "revit_save_document":
        _STATE["dirty"] = False
        _STATE["revision"] += 1  # the real fake host commits every write with one revision bump
        body = _write_success(tool, {"document": _document_object()})
    elif tool == "revit_save_document_as":
        bad = _need_path(tool, args)
        if bad is not None:
            return bad
        source = Path(str(_STATE["path"]))
        if source.is_file():
            dest = Path(str(args["path"]))
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(source.read_bytes())
        _STATE["path"] = args["path"]
        _STATE["title"] = PureWindowsPath(str(args["path"])).name
        _STATE["dirty"] = False
        _STATE["revision"] += 1
        body = _write_success(tool, {"document": _document_object()})
    elif tool == "revit_save_document_checkpoint":
        _STATE["checkpoint_seq"] += 1
        checkpoint = {
            "id": f"cp-{_STATE['checkpoint_seq']}",
            "name": args.get("name") or f"checkpoint-{_STATE['checkpoint_seq']}",
            "revision": _STATE["revision"],
        }
        _STATE["checkpoints"].append(checkpoint)
        _STATE["revision"] += 1
        body = _write_success(tool, {"checkpoint": {"id": checkpoint["id"], "name": checkpoint["name"]}})
    else:  # revit_apply_document_checkpoint
        if args.get("confirm") is not True:
            return _failure(tool, "CONFIRMATION_REQUIRED", "confirm: true is required", op_id=op_id)
        ref = args.get("checkpoint")
        found = next(
            (
                row
                for row in _STATE["checkpoints"]
                if isinstance(ref, dict) and (row["id"] == ref.get("id") or row["name"] == ref.get("name"))
            ),
            None,
        )
        if found is None:
            return _failure(tool, "NOT_FOUND", f"checkpoint {ref} was not found", op_id=op_id)
        _STATE["revision"] += 1
        body = _write_success(tool, {"checkpoint": dict(found)})
    _STATE["journal"][op_id] = (key, body)
    _record_change(tool, op_id, body)
    return _lost_reply(tool, op_id) or body


def _read_reply(tool: str, args: dict[str, Any]) -> dict[str, Any] | None:
    """The documented read replies of plan 0019 T6; `None` for a tool the fake does not serve."""
    if tool == "revit_list_levels":
        return _paged(tool, LEVELS, args)
    if tool == "revit_list_grids":
        return _paged(tool, GRIDS, args)
    if tool == "revit_list_structural_columns":
        return _paged(tool, COLUMNS, args)
    if tool == "revit_list_structural_framing":
        return _paged(tool, FRAMING, args)
    if tool == "revit_list_family_types":
        return _paged(tool, [_type_summary(row) for row in TYPES], args)
    if tool == "revit_list_structural_section_types":
        items = [{**_type_summary(row), "shape": row["shape"], "dimensions": row["dimensions"]} for row in TYPES]
        return _paged(tool, items, args)
    if tool == "revit_get_elements":
        items = [row for ref in args.get("elements") or [] if (row := _find_element(ref)) is not None]
        return _success(tool, {"count": len(items), "total": len(items)}, {"items": items, "total": len(items)})
    if tool == "revit_get_element_parameters":
        row = _find_element(args.get("element"))
        if row is None:
            return _failure(tool, "NOT_FOUND", "element not found")
        element = {
            key: row[key]
            for key in (
                "unique_id",
                "element_id",
                "name",
                "category",
                "level_unique_id",
                "level_name",
                "type_unique_id",
                "type_name",
                "position_ft",
                "design_option_unique_id",
                "host_uid",
                "location",
            )
        }
        return _success(tool, {"count": len(row["parameters"])}, {"element": element, "parameters": row["parameters"]})
    if tool == "revit_get_type_parameters":
        type_row: dict[str, Any] | None = None
        ref = args.get("type")
        if isinstance(ref, dict):
            if ref.get("unique_id") in _TYPE_BY_UID:
                type_row = _TYPE_BY_UID[str(ref["unique_id"])]
            else:
                type_row = next(
                    (row for row in TYPES if row["family"] == ref.get("family") and row["name"] == ref.get("type")),
                    None,
                )
        if type_row is None and args.get("element") is not None:
            found = _find_element(args.get("element"))
            if found is not None:
                type_row = _TYPE_BY_UID.get(found["type_unique_id"])
        if type_row is None:
            return _failure(tool, "NOT_FOUND", "type not found")
        return _success(
            tool,
            {"count": len(type_row["parameters"])},
            {"type": _type_summary(type_row), "parameters": type_row["parameters"]},
        )
    if tool == "revit_list_worksets":
        return _success(
            tool, {"count": len(WORKSETS), "total": len(WORKSETS)}, {"items": WORKSETS, "total": len(WORKSETS)}
        )
    if tool == "revit_get_model_warnings":
        return _success(
            tool, {"count": len(MODEL_WARNINGS)}, {"warnings": MODEL_WARNINGS, "total": len(MODEL_WARNINGS)}
        )
    if tool == "revit_reconcile_operation":
        return _reconcile_reply(args)
    if tool == "revit_list_change_records":
        items = _STATE["change_records"]
        return _success(tool, {"count": len(items), "total": len(items)}, {"items": items, "total": len(items)})
    if tool == "revit_get_change_impact":
        offset = int(args.get("offset") or 0)
        limit = int(args.get("limit") or 200)
        page = _STATE["changed"][offset : offset + limit]
        summary = {"count": len(page), "total": len(_STATE["changed"]), "offset": offset, "limit": limit}
        return _success(tool, summary, {"changed": page, "total": len(_STATE["changed"])})
    return None


def _edit_write_success(tool: str, *, created: list[dict[str, Any]], updated: list[dict[str, Any]]) -> dict[str, Any]:
    """One real edit write reply: `revit.write/1` kind, `changes` beside the envelope (observed fake mode)."""
    _STATE["revision"] += 1
    body = _success(
        tool,
        {
            "created": len(created),
            "updated": len(updated),
            "deleted": 0,
            "model_revision": _STATE["revision"],
        },
        {"model_id": _STATE["model_id"], "model_revision": _STATE["revision"]},
        host_document=_document_object(),
    )
    body["changes"] = {
        "created": created,
        "updated": updated,
        "deleted": [],
        "model_revision": _STATE["revision"],
    }
    return body


def _apply_parameters(records: list[dict[str, Any]], entries: Any) -> list[dict[str, Any]]:
    """Apply `{parameter, value, unit?}` entries to stored parameter records (match by name/key)."""
    applied = []
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict):
            continue
        raw_ref = entry.get("parameter")
        ref: dict[str, Any] = {str(k): v for k, v in raw_ref.items()} if isinstance(raw_ref, dict) else {}
        key = next(iter(ref.values()), None)
        record = next(
            (row for row in records if key is not None and key in (row.get("name"), row.get("key"))),
            None,
        )
        if record is None:
            record = {
                "key": str(key),
                "name": str(key),
                "storage": "double" if isinstance(entry.get("value"), (int, float)) else "text",
                "value": entry.get("value"),
                "unit": entry.get("unit") or "none",
            }
            records.append(record)
        else:
            record["value"] = entry.get("value")
            if isinstance(entry.get("unit"), str):
                record["unit"] = entry["unit"]
        applied.append(record)
    return applied


def _find_type(ref: Any) -> dict[str, Any] | None:
    """One stored type by `unique_id` or `{family, type}` (the server's family-type ref shapes)."""
    if not isinstance(ref, dict):
        return None
    if isinstance(ref.get("unique_id"), str) and ref["unique_id"] in _TYPE_BY_UID:
        return _TYPE_BY_UID[ref["unique_id"]]
    return next(
        (row for row in TYPES if row["family"] == ref.get("family") and row["name"] == ref.get("type")),
        None,
    )


def _apply_write(tool: str, args: dict[str, Any]) -> dict[str, Any] | None:
    """The four write applications of plan 0019 T8; `None` for a tool the fake does not serve."""
    global _CREATED_COUNT
    items = args.get("items")
    if tool == "revit_create_family_type":
        if not isinstance(items, list) or not items:
            return _failure(tool, "INVALID_ARGUMENT", "items must be a non-empty array")
        created = []
        for entry in items:
            family_ref = entry.get("family") if isinstance(entry, dict) else None
            family_name = family_ref.get("name") if isinstance(family_ref, dict) else None
            new_name = entry.get("name") if isinstance(entry, dict) else None
            if not isinstance(family_name, str) or not isinstance(new_name, str):
                return _failure(tool, "INVALID_ARGUMENT", "items need {family: {name}, name}")
            _CREATED_COUNT += 1
            source = next((row for row in TYPES if row["family"] == family_name), None)
            row = {
                "unique_id": f"type-created-{_CREATED_COUNT:04d}",
                "element_id": 300100 + _CREATED_COUNT,
                "family": family_name,
                "name": new_name,
                "category": source["category"] if source else "OST_StructuralColumns",
                "shape": source["shape"] if source else "rectangular",
                "dimensions": dict(source["dimensions"]) if source else {},
                "parameters": [dict(param) for param in source["parameters"]] if source else [],
            }
            TYPES.append(row)
            _TYPE_BY_UID[row["unique_id"]] = row
            created.append({"unique_id": row["unique_id"], "element_id": row["element_id"], "name": row["name"]})
        return _edit_write_success(tool, created=created, updated=[])
    if tool == "revit_set_family_type_parameters":
        if not isinstance(items, list) or not items:
            return _failure(tool, "INVALID_ARGUMENT", "items must be a non-empty array")
        updated = []
        for entry in items:
            type_row = _find_type(entry.get("type") if isinstance(entry, dict) else None)
            if type_row is None:
                return _failure(tool, "NOT_FOUND", f"family type {entry.get('type')!r} was not found")
            _apply_parameters(type_row["parameters"], entry.get("parameters"))
            updated.append(
                {
                    "unique_id": type_row["unique_id"],
                    "element_id": type_row["element_id"],
                    "name": type_row["name"],
                }
            )
        return _edit_write_success(tool, created=[], updated=updated)
    if tool == "revit_set_element_parameters":
        if not isinstance(items, list) or not items:
            return _failure(tool, "INVALID_ARGUMENT", "items must be a non-empty array")
        updated = []
        for entry in items:
            element = _find_element(entry.get("element") if isinstance(entry, dict) else None)
            if element is None:
                return _failure(tool, "NOT_FOUND", f"element {entry.get('element')!r} was not found")
            records = ELEMENT_PARAMETERS.setdefault(element["unique_id"], [])
            _apply_parameters(records, entry.get("parameters"))
            element["parameters"] = records
            updated.append(
                {
                    "unique_id": element["unique_id"],
                    "element_id": element["element_id"],
                    "name": element["name"],
                }
            )
        return _edit_write_success(tool, created=[], updated=updated)
    if tool == "revit_set_element_type":
        if not isinstance(items, list) or not items:
            return _failure(tool, "INVALID_ARGUMENT", "items must be a non-empty array")
        updated = []
        for entry in items:
            element = _find_element(entry.get("element") if isinstance(entry, dict) else None)
            if element is None:
                return _failure(tool, "NOT_FOUND", f"element {entry.get('element')!r} was not found")
            type_row = _find_type(entry.get("type") if isinstance(entry, dict) else None)
            if type_row is None:
                return _failure(tool, "NOT_FOUND", f"family type {entry.get('type')!r} was not found")
            ELEMENT_TYPE[element["unique_id"]] = type_row["unique_id"]
            updated.append(
                {
                    "unique_id": element["unique_id"],
                    "element_id": element["element_id"],
                    "name": element["name"],
                    "type_uid": type_row["unique_id"],
                }
            )
        return _edit_write_success(tool, created=[], updated=updated)
    return None


def _write_reply(tool: str, args: dict[str, Any]) -> dict[str, Any] | None:
    """One journaled edit write (plan 0019 T10); `None` for a tool the fake does not serve.

    The same `op_id` with the same inputs replays the first reply without re-applying; with
    different inputs it is `CONFLICT`. A successful application is journaled before the
    after-apply fault may lose its reply. Failure replies are never journaled.
    """
    if tool not in (
        "revit_create_family_type",
        "revit_set_family_type_parameters",
        "revit_set_element_parameters",
        "revit_set_element_type",
    ):
        return None
    op_id = args.get("op_id")
    if not isinstance(op_id, str) or not op_id:
        return _failure(tool, "INVALID_ARGUMENT", "op_id is required")
    seen = _journal_seen(tool, args)
    if seen is not None:
        return seen
    if (lost := _no_effect_reply(tool, args)) is not None:
        return lost
    body = _apply_write(tool, args)
    if body is None or not body["ok"]:
        return body
    _STATE["journal"][op_id] = (json.dumps(args, sort_keys=True), body)
    _record_change(tool, op_id, body)
    return _lost_reply(tool, op_id) or body


def _reconcile_reply(args: dict[str, Any]) -> dict[str, Any]:
    """The documented `revit_reconcile_operation` reply over the write journal (observed fake mode)."""
    op_id = args.get("op_id")
    if not isinstance(op_id, str) or not op_id:
        return _failure("revit_reconcile_operation", "INVALID_ARGUMENT", "op_id is required")
    seen = _STATE["journal"].get(op_id)
    if seen is None:
        data: dict[str, Any] = {
            "op_id": op_id,
            "status": "not_applied",
            "reason": "unknown_op_id",
            "model_id": _STATE["model_id"],
            "model_revision": _STATE["revision"],
        }
    else:
        recorded = seen[1].get("data") if isinstance(seen[1].get("data"), dict) else {}
        data = {
            "op_id": op_id,
            "status": "applied",
            "model_id": recorded.get("model_id") or _STATE["model_id"],
            "model_revision": recorded.get("model_revision", _STATE["revision"]),
        }
    return _success("revit_reconcile_operation", {"op_id": op_id, "status": data["status"]}, data)


def _check_model_reply() -> dict[str, Any]:
    """The §12 findings the fake model evidences, with the server's summary counts (plan 0019 T9)."""
    issues: list[dict[str, Any]] = []

    def add(code: str, severity: str, message: str, elements: list[str] | None = None) -> None:
        issue: dict[str, Any] = {"code": code, "severity": severity, "message": message}
        if elements:
            issue["elements"] = elements
        issues.append(issue)

    for row in COLUMNS + FRAMING:
        uid = row["unique_id"]
        if ELEMENT_TYPE.get(uid) not in _TYPE_BY_UID:
            add("ELEMENT_WITHOUT_TYPE", "error", "structural element has no valid type", [uid])
    for row in COLUMNS:
        if _level_of(row) is None:
            add("COLUMN_NOT_ATTACHED_TO_LEVEL", "error", "column has no base or top level", [row["unique_id"]])
    for row in FRAMING:
        if row["length_mm"] == 0:
            add("FRAMING_ZERO_LENGTH", "error", "framing element has zero length", [row["unique_id"]])
    for warning in MODEL_WARNINGS:
        add(
            "HOST_WARNING",
            "warning",
            str(warning.get("description", "model warning")),
            [str(uid) for uid in warning.get("elements", [])] or None,
        )
    errors = sum(1 for issue in issues if issue["severity"] == "error")
    warnings = sum(1 for issue in issues if issue["severity"] == "warning")
    return _success(
        "revit_check_model",
        {"issue_count": len(issues), "errors": errors, "warnings": warnings},
        {"issues": issues, "total": len(issues)},
    )


def _reply(body: dict[str, Any], *, error: bool) -> types.CallToolResult:
    text = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=text)],
        structured_content=body,
        is_error=error,
    )


async def on_list_tools(
    ctx: ServerRequestContext[Any], params: types.PaginatedRequestParams | None
) -> types.ListToolsResult:
    """Serve the tool list generated from ``schemas.json``."""
    del ctx, params
    return types.ListToolsResult(
        tools=[
            types.Tool(
                name=name,
                description=DESCRIPTIONS[name],
                input_schema=TOOLS[name],
                annotations=types.ToolAnnotations(
                    read_only_hint=ANNOTATIONS[name]["read_only_hint"],
                    destructive_hint=ANNOTATIONS[name]["destructive_hint"],
                    idempotent_hint=ANNOTATIONS[name]["idempotent_hint"],
                    open_world_hint=ANNOTATIONS[name]["open_world_hint"],
                ),
                _meta=META[name],
            )
            for name in TOOLS
        ]
    )


async def on_call_tool(ctx: ServerRequestContext[Any], params: types.CallToolRequestParams) -> types.CallToolResult:
    """Answer the documented replies; refuse every other tool until a later task wires it."""
    del ctx
    if params.name == "revit_get_server_info":
        return _reply(_server_info(), error=False)
    if params.name == "revit_get_model_status":
        return _reply(_model_status(), error=False)
    if params.name not in TOOLS:
        return _reply(
            _failure(params.name, "INVALID_ARGUMENT", f"unknown tool {params.name!r}"),
            error=True,
        )
    file_body = _file_reply(params.name, dict(params.arguments or {}))
    if file_body is not None:
        return _reply(file_body, error=not file_body["ok"])
    body = _read_reply(params.name, dict(params.arguments or {}))
    if body is not None:
        return _reply(body, error=not body["ok"])
    body = _write_reply(params.name, dict(params.arguments or {}))
    if body is not None:
        return _reply(body, error=not body["ok"])
    if params.name == "revit_check_model":
        return _reply(_check_model_reply(), error=False)
    return _reply(
        _failure(
            params.name,
            "INVALID_ARGUMENT",
            f"{params.name} is not served by the synthetic fake yet (plan 0019 T6 serves the "
            "state-reader read tools; T7 the file tools; T8 the four write tools)",
        ),
        error=True,
    )


async def main() -> None:
    """Serve over stdio until the client closes the pipe."""
    server: Server[Any] = Server(
        "revit-mcp-fake", version=SERVER_VERSION, on_list_tools=on_list_tools, on_call_tool=on_call_tool
    )
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
