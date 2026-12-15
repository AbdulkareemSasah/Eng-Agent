"""Synthetic generic-mcp server: a test double, never packaged (spec 0022 section 4.8).

Run as a script over stdio. The tool list is generated from the test profile in
``profile.toml`` (``GENERIC_MCP_FAKE_PROFILE`` overrides the path): every tool
the profile declares is served with its declared input schema from the sibling
``schemas.json``. Replies follow the documented dxf-mcp envelope shape: a
success envelope (``ok``, ``kind``, ``summary``, ``data``, ``complete``,
``warnings``, ``provenance`` with the drawing identity) as both
``structuredContent`` and one JSON text block, and ``isError`` with the failure
envelope on failure.

Sessions are keyed by path (a second open of the same path reuses the session,
at most 8 open), writes carry ``op_id`` idempotency (a repeated ``op_id`` with
the same inputs replays the stored reply, changed inputs are ``CONFLICT``),
lists page at the declared limits (``limit`` 5000 refused whole with
``LIMIT_EXCEEDED``), and the declared-unsupported ``dwg`` direction answers
``NOT_SUPPORTED_BY_VERSION``. Faults come from the JSON control file named by
the environment variable ``GENERIC_MCP_FAKE_CONTROL``::

    {"faults": [{"fault": "timeout_before_apply", "tool": "test_add_entities"}], "seed": {...}}

Every received call is appended to the control file's ``calls`` list (tool and arguments), so a test
can assert what the fake received. A fault fires once and is removed from the file. Faults:
``timeout_before_apply`` (the call fails ``TIMEOUT_NO_EFFECT``, nothing
applied), ``timeout_after_apply`` (a write applies, is journaled, then fails
``TIMEOUT_UNKNOWN_OUTCOME`` carrying the ``op_id``), ``crash_during_call``
(the process exits before applying), ``units_left_changed`` (open sessions go
unverified, with optional ``units``), ``changed_outside`` (the next read of an
open drawing carries ``MODEL_CHANGED_OUTSIDE`` once), ``bad_status_reply``
(the status tool answers without its ``drawings`` rows). With ``persist_model``
the sessions and the journal are written back to the control file after every
call, so a crash-matrix restart reconciles through the same file. The fake
never touches a host program and imports no server code: every reply shape
above is written fresh from the documented replies. Documented deviations from
the live server: paths are keys only (nothing is read); the fake reports the
profile's own version; ids are ``drw_fakeNNNN`` and ``HNNNN``; physical-range
bounds from the input schemas are not re-checked.
"""

import asyncio
import hashlib
import json
import os
import tomllib
from pathlib import Path
from typing import Any

from mcp import types
from mcp.server import Server, ServerRequestContext
from mcp.server.stdio import stdio_server

PROFILE_PATH = Path(
    os.environ.get("GENERIC_MCP_FAKE_PROFILE", "") or (Path(__file__).resolve().parent / "profile.toml")
)
_PROFILE = tomllib.loads(PROFILE_PATH.read_text(encoding="utf-8"))
SERVER_NAME: str = _PROFILE["server"]
VERSION: str = _PROFILE["build"]["version"]
PROFILE_TOOLS: list[str] = [tool["name"] for tool in _PROFILE["tool"]]
SCHEMAS = json.loads((Path(__file__).resolve().parent / "schemas.json").read_text(encoding="utf-8"))
_BY_NAME: dict[str, dict[str, Any]] = {tool["name"]: tool for tool in SCHEMAS["tools"]}
TOOLS: dict[str, dict[str, Any]] = {name: _BY_NAME[name]["input_schema"] for name in PROFILE_TOOLS}
META: dict[str, dict[str, str]] = {
    name: {
        "timeoutClass": _BY_NAME[name]["timeout_class"],
        "toolset": _BY_NAME[name]["toolset"],
        "outputKind": _BY_NAME[name]["output_kind"],
    }
    for name in PROFILE_TOOLS
}
KINDS: dict[str, str] = {name: _BY_NAME[name]["output_kind"] for name in PROFILE_TOOLS}
DESCRIPTIONS: dict[str, str] = {name: _BY_NAME[name]["description"] for name in PROFILE_TOOLS}
ANNOTATIONS: dict[str, dict[str, bool]] = {name: _BY_NAME[name]["annotations"] for name in PROFILE_TOOLS}
CONTROL = os.environ.get("GENERIC_MCP_FAKE_CONTROL")
PID = 4242  # the bound instance; the fake serves one instance with no target
STARTED_AT = "2026-01-01T00:00:00.000Z"  # the fake reports a fixed envelope timestamp
MAX_LIMIT = 5000  # every list tool refuses a larger limit with LIMIT_EXCEEDED
MAX_WRITE_BATCH = 5000  # every item-based write refuses a larger batch with LIMIT_EXCEEDED
MAX_OPEN = 8  # at most 8 drawings stay open (the server's drawing store)
WRITE_TOOLS = frozenset({"test_add_entities", "test_import_drawing", "test_save_drawing_as"})


class FakeError(Exception):
    """A failure envelope the fake answers with ``isError``."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        field: str | None = None,
        expected: Any = None,
        received: Any = None,
        hint: str | None = None,
        retryable: bool = False,
        host_code: str | None = None,
        op_id: str | None = None,
        precondition: str | None = None,
        incident_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable
        self.field = field
        self.expected = expected
        self.received = received
        self.hint = hint
        self.host_code = host_code
        self.op_id = op_id
        self.precondition = precondition
        self.incident_id = incident_id


def _error_dict(error: FakeError) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "code": error.code,
        "message": str(error),
        "retryable": error.retryable,
    }
    if error.field is not None:
        payload["field"] = error.field
    if error.expected is not None:
        payload["expected"] = error.expected
    if error.received is not None:
        payload["received"] = error.received
    if error.hint is not None:
        payload["hint"] = error.hint
    if error.host_code is not None:
        payload["host_code"] = error.host_code
    if error.op_id is not None:
        payload["op_id"] = error.op_id
    if error.precondition is not None:
        payload["precondition"] = error.precondition
    if error.incident_id is not None:
        payload["incident_id"] = error.incident_id
    return payload


def _input_hash(tool: str, args: dict[str, Any]) -> str:
    """A deterministic SHA-256 over the tool name and its canonicalized inputs."""
    canonical = json.dumps(
        {"inputs": args, "tool": tool}, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _seed_entities() -> list[dict[str, Any]]:
    """The entities every newly opened drawing holds (values travel unchanged, never converted)."""
    return [
        {"entity_type": "LINE", "handle": "E1", "layer": "Walls", "length_mm": 6000.0, "x_mm": 0.0, "y_mm": 0.0},
        {"entity_type": "LINE", "handle": "E2", "layer": "Walls", "length_mm": 5000.0, "x_mm": 6000.0, "y_mm": 0.0},
        {"entity_type": "TEXT", "handle": "E3", "height_mm": 250.0, "layer": "Notes", "x_mm": 1000.0, "y_mm": 1000.0},
    ]


class State:
    """The sessions, op journal and counters of the fake, with crash-matrix persistence."""

    def __init__(self) -> None:
        control = json.loads(Path(CONTROL).read_text()) if CONTROL else {}
        self.persist_model = bool(control.get("persist_model", False))
        self.sessions: dict[str, dict[str, Any]] = {}
        self.journal: dict[str, dict[str, Any]] = {}
        self._drawing_counter = 1
        self._handle_counter = 1
        if control.get("model") is not None:
            saved = dict(control["model"])
            self.sessions = dict(saved.get("sessions", {}))
            self.journal = dict(saved.get("journal", {}))
            self._drawing_counter = int(saved.get("drawing_counter", 1))
            self._handle_counter = int(saved.get("handle_counter", 1))

    def pop_fault(self, tool: str, kinds: set[str]) -> dict[str, Any] | None:
        """Remove and return the first pending fault of one of ``kinds`` aimed at ``tool``."""
        if not CONTROL:
            return None
        path = Path(CONTROL)
        data = json.loads(path.read_text())
        for index, entry in enumerate(data.get("faults", [])):
            if entry["fault"] in kinds and entry.get("tool", tool) == tool:
                del data["faults"][index]
                path.write_text(json.dumps(data))
                return dict(entry)
        return None

    def mint_drawing(self) -> str:
        """Mint the next deterministic fake drawing id."""
        drawing_id = f"drw_fake{self._drawing_counter:04d}"
        self._drawing_counter += 1
        return drawing_id

    def mint_handle(self) -> str:
        """Mint the next deterministic fake entity handle."""
        handle = f"H{self._handle_counter:04d}"
        self._handle_counter += 1
        return handle

    def find_by_path(self, path: str) -> dict[str, Any] | None:
        """The open session for ``path``; a second open of the same path reuses it."""
        for session in self.sessions.values():
            if session["path"] == path:
                return session
        return None

    def record_call(self, tool: str, args: dict[str, Any]) -> None:
        """Append one received call (tool and arguments) to the control file's `calls` list."""
        if not CONTROL:
            return
        path = Path(CONTROL)
        data = json.loads(path.read_text())
        data.setdefault("calls", []).append({"tool": tool, "args": dict(args)})
        path.write_text(json.dumps(data))

    def persist(self) -> None:
        """Write the sessions and the journal back to the control file (crash-matrix restarts)."""
        if not CONTROL or not self.persist_model:
            return
        path = Path(CONTROL)
        data = json.loads(path.read_text())
        data["model"] = {
            "drawing_counter": self._drawing_counter,
            "handle_counter": self._handle_counter,
            "journal": self.journal,
            "sessions": self.sessions,
        }
        path.write_text(json.dumps(data))


STATE = State()


def _leave_units_changed(fault: dict[str, Any] | None) -> None:
    """Apply the units_left_changed fault: open sessions stay changed and unverified."""
    if fault is None:
        return
    for session in STATE.sessions.values():
        if "units" in fault:
            session["units"] = str(fault["units"])
        session["verified"] = False


def _mark_changed_outside(fault: dict[str, Any] | None) -> None:
    """Apply the changed_outside fault: the next read of an open drawing warns once."""
    if fault is None:
        return
    for session in STATE.sessions.values():
        session["changed"] = True
        session["reported"] = False


def _check_args(name: str, args: dict[str, Any]) -> None:
    """Refuse unknown or missing arguments with INVALID_ARGUMENT (the documented shapes)."""
    schema = TOOLS[name]
    properties = schema.get("properties", {})
    unknown = sorted(key for key in args if key not in properties)
    if unknown:
        raise FakeError(
            "INVALID_ARGUMENT",
            f"Input does not match schema for {name}: {len(unknown)} error(s).",
            hint=f"Unknown argument(s) {', '.join(unknown)} for {name}.",
        )
    missing = sorted(field for field in schema.get("required", []) if field not in args)
    if missing:
        raise FakeError(
            "INVALID_ARGUMENT",
            f"Input does not match schema for {name}: {len(missing)} error(s).",
            hint=f"Missing required argument(s) {', '.join(missing)} for {name}.",
        )


def _paged(items: list[dict[str, Any]], offset: int, limit: int) -> tuple[dict[str, Any], list[Any]]:
    """Slice a page; an over-large limit is refused whole, never truncated."""
    if offset < 0:
        raise FakeError("OUT_OF_RANGE", f"offset must be >= 0 (got {offset}).")
    if limit < 1:
        raise FakeError("OUT_OF_RANGE", f"limit must be >= 1 (got {limit}).")
    if limit > MAX_LIMIT:
        raise FakeError(
            "LIMIT_EXCEEDED",
            f"limit {limit} exceeds maximum {MAX_LIMIT}.",
            hint=f"Request at most {MAX_LIMIT} items per page and advance offset.",
        )
    page = items[offset : offset + limit]
    summary = {"count": len(page), "limit": limit, "offset": offset, "total": len(items)}
    return summary, page


def _require_open(drawing_id: str) -> dict[str, Any]:
    """The session for ``drawing_id``; an unknown one was never opened."""
    session = STATE.sessions.get(drawing_id)
    if session is None:
        raise FakeError(
            "PRECONDITION_FAILED",
            f"Drawing '{drawing_id}' is not open.",
            field="drawing_id",
            received=drawing_id,
            precondition="drawing_open",
            hint="Call test_open_drawing first.",
        )
    return session


def _require_verified(session: dict[str, Any]) -> None:
    """Refuse a write while the drawing units stay unconfirmed (the interim mapping: no precondition value)."""
    if not session["verified"]:
        raise FakeError(
            "PRECONDITION_FAILED",
            "The drawing units are not confirmed; writes need confirmed units.",
            hint="Open the drawing with drawing_units, then write again.",
        )


def _require_confirm(name: str, args: dict[str, Any]) -> None:
    """Refuse a write sent without confirm:true under an approval."""
    if args.get("confirm") is not True:
        raise FakeError(
            "CONFIRMATION_REQUIRED",
            f"Tool '{name}' needs confirm:true under an approval.",
            hint="Send confirm:true under an approval.",
        )


def _journaled(name: str, drawing_id: str, op_id: str, input_hash: str) -> dict[str, Any] | None:
    """Replay the stored reply for a repeated op_id, or raise CONFLICT on changed inputs."""
    entry = STATE.journal.get(op_id)
    if entry is None:
        return None
    if entry["tool"] != name or entry["input_hash"] != input_hash:
        raise FakeError(
            "CONFLICT",
            f"op_id '{op_id}' was already used with different inputs.",
            field="op_id",
            received=op_id,
            op_id=op_id,
            hint="An op_id stays with its first inputs; use a new op_id for changed inputs.",
        )
    replayed = dict(entry["body"])
    warnings = list(replayed.get("warnings", []))
    warnings.append({"code": "HOST_WARNING", "message": f"op_id '{op_id}' replayed without re-applying."})
    replayed["warnings"] = warnings
    return replayed


def _take_changed_warning(session: dict[str, Any]) -> list[dict[str, Any]]:
    """The MODEL_CHANGED_OUTSIDE warning once after a changed_outside fault."""
    if session.get("changed") and not session.get("reported"):
        session["reported"] = True
        return [{"code": "MODEL_CHANGED_OUTSIDE", "message": "The source drawing changed on disk after opening."}]
    return []


def _provenance(tool: str, drawing_id: str | None, files: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    drawing: dict[str, Any] | None = None
    if drawing_id is not None:
        session = STATE.sessions[drawing_id]
        drawing = {
            "codepage": "ANSI_1252",
            "drawing_id": drawing_id,
            "format": "DXF",
            "revision": session["revision"],
            "units": session["units"] if session["units"] is not None else "drawing",
        }
    return {
        "drawing": drawing,
        "duration_ms": 0,
        "files": files or [],
        "started_at": STARTED_AT,
        "tool": f"{SERVER_NAME}/{tool}",
        "tool_version": VERSION,
    }


def _success(
    tool: str,
    summary: dict[str, Any],
    data: dict[str, Any],
    drawing_id: str | None = None,
    *,
    complete: bool = True,
    warnings: list[dict[str, Any]] | None = None,
    files: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "complete": complete,
        "data": data,
        "kind": KINDS[tool],
        "ok": True,
        "provenance": _provenance(tool, drawing_id, files),
        "summary": summary,
        "warnings": warnings or [],
    }


def _open_session(path: str, units: str | None, verified: bool) -> dict[str, Any]:
    """Open ``path`` or reuse its session; at most 8 drawings stay open.

    A re-open that supplies units confirms them on the reused session (the
    engineer-confirmed-units path of the harness session tests).
    """
    session = STATE.find_by_path(path)
    if session is not None:
        if units is not None:
            session["units"], session["verified"] = units, verified
        return session
    if len(STATE.sessions) >= MAX_OPEN:
        raise FakeError("LIMIT_EXCEEDED", "Maximum open drawings reached.")
    drawing_id = STATE.mint_drawing()
    session = {
        "changed": False,
        "dirty": False,
        "drawing_id": drawing_id,
        "entities": _seed_entities(),
        "path": path,
        "reported": True,
        "revision": 0,
        "units": units,
        "verified": verified,
    }
    STATE.sessions[drawing_id] = session
    return session


def _drawing_bytes(session: dict[str, Any]) -> bytes:
    """The bytes a save or conversion of ``session`` writes: its file's, or a synthetic DXF body."""
    path = Path(str(session["path"]))
    if path.is_file():
        return path.read_bytes()
    return b"0\nSECTION\n2\nHEADER\n9\n-ACADVER\n1\nAC1032\n0\nENDSEC\n0\nEOF\n"


def _session_sha256(session: dict[str, Any]) -> str:
    """The SHA-256 the status tool reports: the session file's hash when it is on disk."""
    path = Path(str(session["path"]))
    if path.is_file():
        return hashlib.sha256(path.read_bytes()).hexdigest()
    seed = f"{session['path']}:{session['revision']}".encode()
    return hashlib.sha256(seed).hexdigest()


def _change_set(drawing_id: str, revision: int, added: list[dict[str, Any]], *, dry_run: bool) -> dict[str, Any]:
    return {
        "added": added,
        "deleted": [],
        "drawing_revision": revision,
        "dry_run": dry_run,
        "handles": [item["handle"] for item in added],
        "modified": [],
    }


def _handle_info(args: dict[str, Any]) -> dict[str, Any]:
    """Serve the fake version, toolsets and capability flags."""
    del args
    toolsets = sorted({META[name]["toolset"] for name in PROFILE_TOOLS})
    return _success(
        "test_get_server_info",
        {"toolsets_count": len(toolsets), "version": VERSION},
        {
            "capabilities": {"dwg_conversion": False, "reconcile": True, "sessions": True},
            "server": SERVER_NAME,
            "toolsets": toolsets,
            "version": VERSION,
        },
    )


def _handle_open(args: dict[str, Any]) -> dict[str, Any]:
    """Open a path or reuse its session; drawing_units confirms the units."""
    units = args.get("drawing_units")
    session = _open_session(str(args["path"]), str(units) if units is not None else None, units is not None)
    drawing_id = str(session["drawing_id"])
    body = {"confirmed_units": session["units"], "drawing_id": drawing_id, "revision": session["revision"]}
    return _success("test_open_drawing", body, body, drawing_id)


def _handle_close(args: dict[str, Any]) -> dict[str, Any]:
    """Close an open session and release its handle."""
    drawing_id = str(args["drawing_id"])
    _require_open(drawing_id)
    del STATE.sessions[drawing_id]
    return _success("test_close_drawing", {"closed": True, "drawing_id": drawing_id}, {"drawing_id": drawing_id})


def _handle_list(args: dict[str, Any]) -> dict[str, Any]:
    """List the entities of an open drawing with paging to the end."""
    session = _require_open(str(args["drawing_id"]))
    summary, page = _paged(list(session["entities"]), int(args.get("offset", 0)), int(args.get("limit", 200)))
    return _success(
        "test_list_entities",
        summary,
        {"items": page},
        str(session["drawing_id"]),
        complete=int(args.get("offset", 0)) + len(page) >= len(session["entities"]),
        warnings=_take_changed_warning(session),
    )


def _handle_check(args: dict[str, Any]) -> dict[str, Any]:
    """Check an open drawing; the seed holds no issues."""
    session = _require_open(str(args["drawing_id"]))
    summary, page = _paged([], int(args.get("offset", 0)), int(args.get("limit", 200)))
    summary["by_code"] = {}
    return _success(
        "test_check_model",
        summary,
        {"issues": page},
        str(session["drawing_id"]),
        warnings=_take_changed_warning(session),
    )


def _handle_add(args: dict[str, Any]) -> dict[str, Any]:
    """Add entities with op_id idempotency; dry_run plans without mutating."""
    session = _require_open(str(args["drawing_id"]))
    _require_verified(session)
    _require_confirm("test_add_entities", args)
    op_id = str(args["op_id"])
    items = list(args["items"])
    if len(items) > MAX_WRITE_BATCH:
        raise FakeError(
            "LIMIT_EXCEEDED",
            f"{len(items)} items exceed the {MAX_WRITE_BATCH}-item batch limit.",
            hint=f"Send at most {MAX_WRITE_BATCH} items per call.",
        )
    drawing_id = str(session["drawing_id"])
    replayed = _journaled("test_add_entities", drawing_id, op_id, _input_hash("test_add_entities", args))
    if replayed is not None:
        return replayed
    if args.get("dry_run") is True:
        planned = [{"handle": f"dry-{index}", **item} for index, item in enumerate(items)]
        change_set = _change_set(drawing_id, int(session["revision"]), planned, dry_run=True)
        return _success(
            "test_add_entities",
            {"added": len(items), "drawing_id": drawing_id, "dry_run": True, "revision": session["revision"]},
            {"change_set": change_set, "drawing_id": drawing_id, "dry_run": True},
            drawing_id,
        )
    added = [{"handle": STATE.mint_handle(), **item} for item in items]
    session["entities"].extend(added)
    session["dirty"] = True
    session["revision"] = int(session["revision"]) + 1
    change_set = _change_set(drawing_id, int(session["revision"]), added, dry_run=False)
    body = _success(
        "test_add_entities",
        {"added": len(items), "drawing_id": drawing_id, "dry_run": False, "revision": session["revision"]},
        {"change_set": change_set, "drawing_id": drawing_id},
        drawing_id,
    )
    STATE.journal[op_id] = {
        "body": body,
        "drawing_id": drawing_id,
        "input_hash": _input_hash("test_add_entities", args),
        "revision": session["revision"],
        "tool": "test_add_entities",
    }
    return body


def _handle_import(args: dict[str, Any]) -> dict[str, Any]:
    """Import a drawing file; the dwg direction has no converter and is unsupported.

    With ``output_path`` the import converts to that DXF file and answers in
    the documented import shape (``data.path``, ``data.verification`` and the
    output in ``provenance.files``), as the dxf-mcp import does; without it
    the legacy session-opening shape stands for the older callers.
    """
    if args.get("source_format") == "dwg" and "output_path" not in args:
        raise FakeError(
            "NOT_SUPPORTED_BY_VERSION",
            "source_format 'dwg' needs a converter and none is detected.",
            hint="Import a DXF working copy instead.",
        )
    if "output_path" in args:
        op_id = str(args.get("op_id", ""))
        source = Path(str(args["path"]))
        content = source.read_bytes() if source.is_file() else b"0\nSECTION\n2\nHEADER\n-converted-\n0\nEOF\n"
        destination = Path(str(args["output_path"]))
        replayed = (
            _journaled("test_import_drawing", "", op_id, _input_hash("test_import_drawing", args)) if op_id else None
        )
        if replayed is not None:
            return replayed
        # A conversion to a fresh output file overwrites nothing, so it needs no confirm; only an
        # import that would overwrite an existing file does (the host port's own writes are fresh).
        if destination.exists():
            _require_confirm("test_import_drawing", args)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)
        session = _open_session(str(destination), None, False)
        drawing_id = str(session["drawing_id"])
        digest = hashlib.sha256(content).hexdigest()
        body = _success(
            "test_import_drawing",
            {"drawing_id": drawing_id, "path": str(destination), "revision": session["revision"]},
            {
                "drawing_id": drawing_id,
                "path": str(destination),
                "revision": session["revision"],
                "verification": {"ok": True, "sha256": digest},
            },
            drawing_id,
            files=[{"name": destination.name, "sha256": digest, "size": len(content)}],
        )
        if op_id:
            STATE.journal[op_id] = {
                "body": body,
                "drawing_id": drawing_id,
                "input_hash": _input_hash("test_import_drawing", args),
                "revision": session["revision"],
                "tool": "test_import_drawing",
            }
        return body
    _require_confirm("test_import_drawing", args)
    op_id = str(args["op_id"])
    session = _open_session(str(args["path"]), "dxf", True)
    drawing_id = str(session["drawing_id"])
    replayed = _journaled("test_import_drawing", drawing_id, op_id, _input_hash("test_import_drawing", args))
    if replayed is not None:
        return replayed
    change_set = _change_set(drawing_id, int(session["revision"]), [], dry_run=False)
    body = _success(
        "test_import_drawing",
        {"drawing_id": drawing_id, "revision": session["revision"]},
        {"change_set": change_set, "drawing_id": drawing_id, "revision": session["revision"]},
        drawing_id,
    )
    STATE.journal[op_id] = {
        "body": body,
        "drawing_id": drawing_id,
        "input_hash": _input_hash("test_import_drawing", args),
        "revision": session["revision"],
        "tool": "test_import_drawing",
    }
    return body


def _handle_status(args: dict[str, Any]) -> dict[str, Any]:
    """List the open drawings (spec 0022 section 4.10); a ``drawing_id`` argument is refused, as at the pin."""
    if "drawing_id" in args:
        raise FakeError(
            "NOT_FOUND",
            f"Drawing '{args['drawing_id']}' was not found.",
            field="drawing_id",
            received=args["drawing_id"],
        )
    if STATE.pop_fault("test_get_model_status", {"bad_status_reply"}) is not None:
        return _success("test_get_model_status", {}, {})
    drawings = [
        {
            "confirmed_units": session["units"],
            "dirty": bool(session.get("dirty", False)),
            "drawing_id": session["drawing_id"],
            "name": Path(str(session["path"])).name,
            "revision": session["revision"],
            "sha256": _session_sha256(session),
        }
        for session in STATE.sessions.values()
    ]
    return _success("test_get_model_status", {"count": len(drawings)}, {"drawings": drawings})


def _handle_save_as(args: dict[str, Any]) -> dict[str, Any]:
    """Save an open drawing to a new path; the open source path itself is ``CONFLICT``."""
    session = _require_open(str(args["drawing_id"]))
    drawing_id = str(session["drawing_id"])
    op_id = str(args.get("op_id", ""))
    replayed = (
        _journaled("test_save_drawing_as", drawing_id, op_id, _input_hash("test_save_drawing_as", args))
        if op_id
        else None
    )
    if replayed is not None:
        return replayed
    destination = Path(str(args["path"]))
    if destination.resolve() == Path(str(session["path"])).resolve():
        raise FakeError(
            "CONFLICT",
            "The save destination is the opened source path.",
            field="path",
            received=str(destination),
            hint="Save to a new revision path inside the run.",
        )
    content = _drawing_bytes(session)
    digest = hashlib.sha256(content).hexdigest()
    if args.get("dry_run") is not True:
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)
        session["dirty"] = False
    body = _success(
        "test_save_drawing_as",
        {"drawing_id": drawing_id, "path": str(destination), "revision": session["revision"], "sha256": digest},
        {"drawing_id": drawing_id, "path": str(destination), "revision": session["revision"]},
        drawing_id,
        files=[{"name": destination.name, "sha256": digest, "size": len(content)}],
    )
    if op_id and args.get("dry_run") is not True:
        STATE.journal[op_id] = {
            "body": body,
            "drawing_id": drawing_id,
            "input_hash": _input_hash("test_save_drawing_as", args),
            "revision": session["revision"],
            "tool": "test_save_drawing_as",
        }
    return body


def _handle_reconcile(args: dict[str, Any]) -> dict[str, Any]:
    """Reconcile a write by op_id against the journal; an unknown op_id was never journaled."""
    op_id = str(args["op_id"])
    entry = STATE.journal.get(op_id)
    if entry is None or ("drawing_id" in args and entry["drawing_id"] != args["drawing_id"]):
        raise FakeError(
            "NOT_FOUND",
            f"Operation '{op_id}' was not found in the operation journal.",
            field="op_id",
            received=op_id,
            op_id=op_id,
            hint="Verify the op_id matches a previously submitted write operation.",
        )
    evidence = {
        "input_hash": entry["input_hash"],
        "recorded": True,
        "revision": entry["revision"],
        "tool": entry["tool"],
    }
    return _success(
        "test_reconcile_operation",
        {"drawing_id": entry["drawing_id"], "op_id": op_id, "status": "applied"},
        {"drawing_id": entry["drawing_id"], "evidence": evidence, "op_id": op_id, "status": "applied"},
        str(entry["drawing_id"]),
    )


_HANDLERS = {
    "test_add_entities": _handle_add,
    "test_check_model": _handle_check,
    "test_close_drawing": _handle_close,
    "test_get_model_status": _handle_status,
    "test_get_server_info": _handle_info,
    "test_import_drawing": _handle_import,
    "test_list_entities": _handle_list,
    "test_open_drawing": _handle_open,
    "test_reconcile_operation": _handle_reconcile,
    "test_save_drawing_as": _handle_save_as,
}


def _call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Run one tool with the timeout, crash, units and outside-change faults armed."""
    STATE.record_call(name, args)
    if name not in TOOLS:
        raise FakeError("INVALID_ARGUMENT", f"Unknown tool: {name}.")
    _check_args(name, args)
    if STATE.pop_fault(name, {"crash_during_call"}):
        os._exit(1)
    after = None
    if name in WRITE_TOOLS and args.get("dry_run") is not True:
        # A dry_run journals nothing, so losing its reply has no effect: the fault stays armed for the apply.
        after = STATE.pop_fault(name, {"timeout_after_apply"})
    if STATE.pop_fault(name, {"timeout_before_apply"}):
        _leave_units_changed(STATE.pop_fault(name, {"units_left_changed"}))
        _mark_changed_outside(STATE.pop_fault(name, {"changed_outside"}))
        STATE.persist()
        raise FakeError(
            "TIMEOUT_NO_EFFECT",
            f"Fake call {name!r} timed out before dispatch.",
            retryable=True,
        )
    # Units and outside changes left while the call was away are visible starting with this call.
    _leave_units_changed(STATE.pop_fault(name, {"units_left_changed"}))
    _mark_changed_outside(STATE.pop_fault(name, {"changed_outside"}))
    env = _HANDLERS[name](args)
    if after is not None:
        op_id = str(args.get("op_id", ""))
        STATE.persist()
        raise FakeError(
            "TIMEOUT_UNKNOWN_OUTCOME",
            f"Write call {name!r} timed out while executing; reconcile before retrying.",
            op_id=op_id,
            hint=f"Call test_reconcile_operation(op_id={op_id!r}).",
        )
    return env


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
    """Serve the tool list generated from the test profile's declared schemas."""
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
            for name in PROFILE_TOOLS
        ]
    )


async def on_call_tool(ctx: ServerRequestContext[Any], params: types.CallToolRequestParams) -> types.CallToolResult:
    """Run one tool and answer in the documented dxf-mcp envelope shape."""
    del ctx
    args = dict(params.arguments or {})
    try:
        return _reply(_call(params.name, args), error=False)
    except FakeError as error:
        return _reply({"ok": False, "error": _error_dict(error)}, error=True)
    finally:
        STATE.persist()  # os._exit on crash_during_call skips this


async def main() -> None:
    """Serve over stdio until the client closes the pipe."""
    server: Server[Any] = Server(f"{SERVER_NAME}-fake", on_list_tools=on_list_tools, on_call_tool=on_call_tool)
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
