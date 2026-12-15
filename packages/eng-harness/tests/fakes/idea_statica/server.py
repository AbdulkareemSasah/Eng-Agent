"""Synthetic idea-statica-mcp fake: faults, session rules and packaging (plan 0020 T2b).

A test-only stdio MCP process written fresh from the documented reply shapes of the
pinned server (commit 5c154b5); no server code is copied. Fixture quantities and ids
are sentinels, never engineering numbers. Shape sources
(``idea-statica-mcp@5c154b5:<path>:<lines>``):

- Envelopes and closed vocabularies: ``src/idea_statica_mcp/kinds/envelope.py:21-50``
  (``ErrorCode``, ``Precondition``), ``:99-110`` (success), ``:113-128`` (``ErrorDetail``),
  ``:224-245`` (failure omits unset fields).
- Listing rule and hidden-tool errors: ``src/idea_statica_mcp/server.py:81-124,154-163``
  and ``src/idea_statica_mcp/specs/coverage/__init__.py:97-133``.
- Session lifecycle: ``src/idea_statica_mcp/safety/session.py:151-160`` (second open),
  ``:209-219`` (``model_open``), ``:226-249`` (revision bump, dirty, analysis currency).
- Close/save: ``src/idea_statica_mcp/tools/file.py:461-501,504-555,592-676,744-761``;
  ``src/idea_statica_mcp/safety/workcopy.py:247-300``.
- Writes, ``dry_run``/``confirm``/``op_id``: ``src/idea_statica_mcp/safety/writes.py:104-156``,
  ``src/idea_statica_mcp/safety/idempotency.py:21-27,95-126``.
- Reconcile verdicts: ``src/idea_statica_mcp/safety/reconcile.py:22-27,58-80,104-141`` and
  ``src/idea_statica_mcp/tools/core.py:317-344``.
- Joint links: ``src/idea_statica_mcp/tools/link.py:273-355,399-403,443-456`` (apply
  records a fresh bundle fingerprint), ``src/idea_statica_mcp/service/member_rules.py:508-520``,
  ``src/idea_statica_mcp/joint/link.py:19,56-58,125-195,315-340`` (no stored link is
  ``NOT_FOUND`` at ``:315-323``), ``src/idea_statica_mcp/tools/read.py:258-330,1465-1545``.
- Stale fingerprint report: ``src/idea_statica_mcp/service/model_check.py:442-455``
  (``JOINT_LINK_STALE`` warning issue, only from ``idea_check_model``).
- Calculation and results: ``src/idea_statica_mcp/tools/analysis.py:44-61,81-99,148-190,217-223``
  (only ``connection_ids``/``wait``, no ``op_id`` field, non-mutating ``calculate``),
  ``src/idea_statica_mcp/tools/results.py:51-63,101-204``.
- Argument validation: ``src/idea_statica_mcp/server.py:60-78,181-185`` (an unknown
  field such as ``op_id`` on calculation is ``INVALID_ARGUMENT``).
- Timeouts: ``src/idea_statica_mcp/host/worker.py:169-178,292-330`` (non-mutating calls
  ``TIMEOUT_NO_EFFECT``, mutating calls ``TIMEOUT_UNKNOWN_OUTCOME``, then
  ``HOST_WEDGED``).
- REST license seat: ``src/idea_statica_mcp/host/rest/client.py:150-165``.

Documented deviations from the live server: tools the fake lists but does not simulate
answer ``HOST_ERROR`` with ``host_code`` ``FAKE_NOT_SIMULATED`` instead of driving a
host; after a calculation or write timeout the session answers exactly one host call
with ``HOST_WEDGED`` and then clears (the server wedges until the stuck call returns
or the bridge is killed, ``host/worker.py:321-330``), and ``idea_get_server_info`` /
``idea_get_model_status`` are not host calls so they never consume that wedged call;
``timeout_before_apply``, ``timeout_after_apply`` and ``calculation_timeout`` aimed at
``idea_run_calculation`` all collapse to the non-mutating ``TIMEOUT_NO_EFFECT`` with no
effect and no ``op_id`` (calculation has no oplog entry in the server); a
``read_timeout`` fault answers ``TIMEOUT_NO_EFFECT`` without wedging the next call;
faults come from the JSON control file named by ``STATICA_FAKE_CONTROL``. Seed keys:
``connections``, ``check_items``, ``check_connections``, ``kernel_messages``,
``joint_link``, ``loads``.
"""

import asyncio
import hashlib
import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from mcp import types
from mcp.server import Server, ServerRequestContext
from mcp.server.stdio import stdio_server

SCHEMAS = json.loads((Path(__file__).parent / "schemas.json").read_text(encoding="utf-8"))
TOOLS: dict[str, dict[str, Any]] = {x["name"]: x for x in SCHEMAS["tools"]}
CONTROL = os.environ.get("STATICA_FAKE_CONTROL")
MODEL_ID = "mdl_01ARZ3NDEKTSV4RRFFQ69G5FAV"
CONNECTION_GUID = "00000000-0000-0000-0000-000000000001"
T2A_TOOLS = (
    "idea_get_server_info",
    "idea_get_model_status",
    "idea_open_project",
    "idea_set_load_effects",
    "idea_list_load_effects",
    "idea_run_calculation",
    "idea_get_check_results",
    "idea_check_model",
    "idea_close_project",
)
SIMULATED = set(T2A_TOOLS) | {
    "idea_save_project",
    "idea_save_project_as",
    "idea_reconcile_operation",
    "idea_list_connections",
    "idea_set_joint_link",
    "idea_get_joint_link",
    "idea_apply_joint_loads",
    "idea_export_report",
}
WRITE_TOOLS = {
    "idea_set_load_effects",
    "idea_set_joint_link",
    "idea_apply_joint_loads",
    "idea_save_project",
    "idea_save_project_as",
    "idea_export_report",
}
SERVER_INFO: dict[str, Any] = {
    "server_name": "idea-statica-mcp",
    "server_version": "test",
    "python_version": "test",
    "host_mode": "auto",
    "enabled_toolsets": ["core", "file", "read", "results"],
    "backend": "none",
    "selected_version": None,
    "verified": False,
    "discovered_versions": [],
    "capabilities": {},
    "license": "unknown",
}


def _seeded_connections() -> list[dict[str, Any]]:
    return [
        {
            "id": 1,
            "identifier": CONNECTION_GUID,
            "name": "synthetic-connection",
            "description": "Synthetic connection.",
        }
    ]


def _seeded_kernel_messages() -> list[dict[str, Any]]:
    return [
        {
            "connection_id": CONNECTION_GUID,
            "code": "SYNTHETIC_KERNEL",
            "severity": "warning",
            "message": "Synthetic kernel message.",
        }
    ]


def _subject(component: str) -> dict[str, Any]:
    return {
        "kind": "connection",
        "id": CONNECTION_GUID,
        "name": "synthetic-connection",
        "component": component,
        "case": "synthetic-load",
    }


def _seeded_check_items() -> list[dict[str, Any]]:
    return [
        {
            "source": "host",
            "check_id": "synthetic-pass",
            "name": "Synthetic pass check",
            "code": "synthetic",
            "subject": _subject("Plate"),
            "demand": {"value": 0.0, "unit": "%"},
            "capacity": {"value": 100.0, "unit": "%"},
            "ratio": 0.0,
            "ratio_limit": 1.0,
            "status": "PASS",
        },
        {
            "source": "host",
            "check_id": "synthetic-fail",
            "name": "Synthetic fail check",
            "code": "synthetic",
            "subject": _subject("Bolt"),
            "demand": {"value": 150.0, "unit": "%"},
            "capacity": {"value": 100.0, "unit": "%"},
            "ratio": 1.5,
            "ratio_limit": 1.0,
            "status": "FAIL",
        },
        {
            "source": "host",
            "check_id": "synthetic-error",
            "name": "Synthetic error check",
            "code": "synthetic",
            "subject": _subject("Weld"),
            "demand": None,
            "capacity": None,
            "ratio": None,
            "ratio_limit": None,
            "status": "ERROR",
        },
    ]


def _seeded_check_connections(kernel: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "identifier": CONNECTION_GUID,
            "name": "synthetic-connection",
            "calculated": True,
            "passed": False,
            "bolts": [],
            "plates": [],
            "welds": [],
            "kernel_messages": kernel,
        }
    ]


class FakeError(Exception):
    """Structured failure mirroring the server ``ErrorDetail`` fields."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        field: str | None = None,
        hint: str | None = None,
        retryable: bool = False,
        host_code: str | None = None,
        host_method: str | None = None,
        op_id: str | None = None,
        precondition: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.field = field
        self.hint = hint
        self.retryable = retryable
        self.host_code = host_code
        self.host_method = host_method
        self.op_id = op_id
        self.precondition = precondition

    def envelope(self) -> dict[str, Any]:
        detail: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
        }
        for key in ("field", "hint", "host_code", "host_method", "op_id", "precondition"):
            value = getattr(self, key)
            if value is not None:
                detail[key] = value
        return {"ok": False, "error": detail}


class AppliedTimeoutError(Exception):
    """Internal signal: a write effect was applied but the reply timed out."""

    def __init__(self, op_id: str) -> None:
        super().__init__(op_id)
        self.op_id = op_id


class Config:
    """Fake argv configuration; no argv keeps the T2a nine-tool behaviour."""

    def __init__(self, argv: list[str]) -> None:
        self.argv_mode = bool(argv)
        self.host_mode = "auto"
        self.toolsets: list[str] = ["core", "file", "read", "results"]
        self.host_instance: str | None = None
        self.service_url: str | None = None
        value_flags = {
            "--toolsets",
            "--host-mode",
            "--host-instance",
            "--service-url",
            "--timeout-fast",
            "--timeout-normal",
            "--timeout-long",
            "--workspace",
            "--log-level",
        }
        index = 0
        while index < len(argv):
            flag = argv[index]
            value = argv[index + 1] if flag in value_flags and index + 1 < len(argv) else None
            if flag == "--toolsets" and value is not None:
                parsed = {part.strip().lower() for part in value.split(",") if part.strip()}
                parsed.add("core")
                self.toolsets = sorted(parsed)
            elif flag == "--host-mode" and value is not None:
                self.host_mode = value.strip().lower()
            elif flag == "--host-instance" and value is not None:
                self.host_instance = value
            elif flag == "--service-url" and value is not None:
                self.service_url = value
            index += 2 if flag in value_flags else 1
        if self.argv_mode and "--toolsets" not in argv:
            self.toolsets = ["core", "read", "results"]

    @property
    def major(self) -> int | None:
        if self.host_mode == "legacy21":
            return 21
        if self.host_mode == "rest":
            return 24
        return None

    @property
    def backend(self) -> str:
        if self.host_mode == "legacy21":
            return "legacy21"
        if self.host_mode == "rest":
            return "rest"
        return "none"


def _read_control() -> dict[str, Any]:
    if not CONTROL:
        return {}
    try:
        data = json.loads(Path(CONTROL).read_text(encoding="utf-8"))
    except OSError, ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _write_control(data: dict[str, Any]) -> None:
    if CONTROL:
        Path(CONTROL).write_text(json.dumps(data), encoding="utf-8")


def _json_copy(value: Any) -> Any:
    return json.loads(json.dumps(value))


class State:
    """One session, seeded connections/results, joint link and in-memory oplog."""

    def __init__(self, config: Config) -> None:
        self.config = config
        seed = _read_control().get("seed", {})
        self.seed: dict[str, Any] = seed if isinstance(seed, dict) else {}
        self.path: str | None = None
        self.model_id: str | None = None
        self.revision = 0
        self.dirty = self.analysis = False
        self.loads: list[dict[str, Any]] = []
        self.connections: list[dict[str, Any]] = self._seed_connections()
        self.kernel_messages: list[dict[str, Any]] = self._seed_kernel()
        self.check_items: list[dict[str, Any]] = self._seed_check_items()
        self.check_connections: list[dict[str, Any]] = self._seed_check_connections()
        link = self.seed.get("joint_link")
        self.joint_link: dict[str, Any] | None = json.loads(json.dumps(link)) if link else None
        self.link_op_id: str | None = None
        self.apply_op_id: str | None = None
        self.oplog: dict[str, dict[str, Any]] = {}
        self._effected_ops: set[str] = set()
        self.op_counter = 0
        self.zero_next = False
        self.wedged = False

    def _seed_connections(self) -> list[dict[str, Any]]:
        seeded = self.seed.get("connections")
        source = seeded if isinstance(seeded, list) else _seeded_connections()
        return cast(list[dict[str, Any]], _json_copy(source))

    def _seed_kernel(self) -> list[dict[str, Any]]:
        seeded = self.seed.get("kernel_messages")
        source = seeded if isinstance(seeded, list) else _seeded_kernel_messages()
        return cast(list[dict[str, Any]], _json_copy(source))

    def _seed_check_items(self) -> list[dict[str, Any]]:
        seeded = self.seed.get("check_items")
        if seeded is None and isinstance(self.seed.get("check_results"), dict):
            seeded = self.seed["check_results"].get("items")
        source = seeded if isinstance(seeded, list) else _seeded_check_items()
        return cast(list[dict[str, Any]], _json_copy(source))

    def _seed_check_connections(self) -> list[dict[str, Any]]:
        seeded = self.seed.get("check_connections")
        if seeded is None and isinstance(self.seed.get("check_results"), dict):
            seeded = self.seed["check_results"].get("connections")
        source = seeded if isinstance(seeded, list) else _seeded_check_connections(self.kernel_messages)
        return cast(list[dict[str, Any]], _json_copy(source))

    def pop_fault(self, tool: str, kinds: set[str]) -> dict[str, Any] | None:
        """Remove and return the first pending fault of ``kinds`` aimed at ``tool``."""
        if not CONTROL:
            return None
        path = Path(CONTROL)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except OSError, ValueError:
            return None
        faults = data.get("faults", []) if isinstance(data, dict) else []
        for index, entry in enumerate(faults):
            if isinstance(entry, dict) and entry.get("fault") in kinds and entry.get("tool", tool) == tool:
                del faults[index]
                data["faults"] = faults
                _write_control(data)
                return dict(entry)
        return None

    def listed_names(self) -> list[str]:
        if not self.config.argv_mode:
            return [name for name in TOOLS if name in T2A_TOOLS]
        major = self.config.major
        names: list[str] = []
        for name, entry in TOOLS.items():
            if entry["toolset"] not in self.config.toolsets:
                continue
            if major is None:
                if entry["toolset"] == "core":
                    names.append(name)
            elif entry["support"][str(major)] != "unsupported":
                names.append(name)
        return names

    def backend_version(self) -> tuple[str, str | None]:
        if not self.config.argv_mode:
            return ("legacy21", "21") if self.path else ("none", None)
        major = self.config.major
        return self.config.backend, str(major) if major is not None else None

    def host(self) -> dict[str, Any]:
        backend, version = self.backend_version()
        return {
            "backend": backend,
            "version": version,
            "project_path": self.path,
            "model_id": self.model_id,
            "model_revision": self.revision if self.path else None,
        }

    def envelope(self, name: str, data: dict[str, Any]) -> dict[str, Any]:
        return {
            "ok": True,
            "kind": TOOLS[name]["output_kind"],
            "summary": {},
            "data": data,
            "complete": True,
            "warnings": [],
            "provenance": {
                "tool": name,
                "tool_version": "test",
                "host": self.host(),
                "started_at": "test",
                "duration_ms": 0,
            },
        }

    def require_open(self) -> None:
        if self.path is None:
            raise FakeError(
                "PRECONDITION_FAILED",
                "No project is currently open.",
                precondition="model_open",
                hint="Open a project with idea_open_project first.",
            )

    def sidecar_path(self) -> str:
        return f"{self.path}.sasaah-link.json" if self.path else ".sasaah-link.json"

    def reset_session(self) -> None:
        self.path = None
        self.model_id = None
        self.revision = 0
        self.dirty = self.analysis = False
        self.loads = []
        self.connections = self._seed_connections()
        self.wedged = False

    def status(self) -> dict[str, Any]:
        backend, version = self.backend_version()
        return {
            "is_open": self.path is not None,
            "original_path": self.path,
            "working_copy_path": self.path,
            "dirty": self.dirty,
            "analysis_current": self.analysis,
            "backend": backend,
            "version": version,
            "model_id": self.model_id,
            "model_revision": self.revision if self.path else None,
            "outside_change_detected": False,
        }

    def server_info(self) -> dict[str, Any]:
        if not self.config.argv_mode:
            return cast(dict[str, Any], _json_copy(SERVER_INFO))
        major = self.config.major
        backend = self.config.backend
        version = str(major) if major is not None else None
        discovered: list[dict[str, Any]] = []
        if major is not None:
            discovered = [
                {
                    "version": version,
                    "backend": backend,
                    "install_dir": self.config.host_instance or "synthetic",
                    "verified": False,
                    "is_fallback": False,
                    "warning": None,
                }
            ]
        return {
            "server_name": "idea-statica-mcp",
            "server_version": "test",
            "python_version": "test",
            "host_mode": self.config.host_mode,
            "enabled_toolsets": list(self.config.toolsets),
            "backend": backend,
            "selected_version": version,
            "verified": False,
            "discovered_versions": discovered,
            "capabilities": {},
            "license": "unknown",
        }

    def resolve_op_id(self, args: dict[str, Any]) -> str:
        raw = args.get("op_id")
        if raw is None:
            self.op_counter += 1
            return f"op_fake{self.op_counter:04d}"
        resolved = str(raw).strip()
        if not resolved:
            raise FakeError("INVALID_ARGUMENT", "op_id must not be blank.", field="op_id")
        return resolved

    @staticmethod
    def input_hash(tool: str, args: dict[str, Any]) -> str:
        canonical = json.dumps({"tool": tool, "payload": args}, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def planned_ids(self, name: str, args: dict[str, Any]) -> list[str]:
        if name == "idea_set_load_effects":
            return [str(item.get("load_effect_name")) for item in args.get("items", [])]
        if name == "idea_set_joint_link":
            return [self.sidecar_path()]
        if name == "idea_apply_joint_loads":
            return [str(args.get("connection_id"))]
        if name == "idea_save_project":
            return [str(self.path)]
        if name == "idea_save_project_as":
            return [str(args.get("path") or args.get("out_path"))]
        if name == "idea_export_report":
            return [str(args.get("out_path"))]
        return []

    def present_ids(self, record: dict[str, Any]) -> set[str]:
        tool = str(record["tool"])
        op_id = str(record["op_id"])
        if tool == "idea_set_load_effects":
            return {str(x.get("load_effect_name")) for x in self.loads if x.get("_op_id") == op_id}
        if tool == "idea_set_joint_link":
            return {self.sidecar_path()} if self.link_op_id == op_id else set()
        if tool == "idea_apply_joint_loads":
            return {str(record["planned"][0])} if record["planned"] and self.apply_op_id == op_id else set()
        if tool in WRITE_TOOLS:
            return set(record["planned"]) if op_id in self._effected_ops else set()
        return set()

    def execute_write(
        self,
        name: str,
        args: dict[str, Any],
        *,
        destructive: bool,
        mutates: bool,
        apply_fn: Callable[[str], list[str]],
        result_fn: Callable[[str, bool, bool, int, bool, list[str]], dict[str, Any]],
        apply_only: bool = False,
    ) -> dict[str, Any]:
        """Server write pipeline: dry-run, confirm, idempotency, oplog, revision."""
        self.require_open()
        items = args.get("items")
        if isinstance(items, list) and len(items) > 500:
            raise FakeError(
                "LIMIT_EXCEEDED",
                f"Batch contains {len(items)} items, exceeding the maximum of 500 items per write.",
                field="items",
                hint="Split the write into batches of at most 500 items.",
            )
        op_id = self.resolve_op_id(args)
        planned = self.planned_ids(name, args)
        if bool(args.get("dry_run", False)):
            return result_fn(op_id, True, False, self.revision, self.dirty, [])
        if destructive and not bool(args.get("confirm", False)):
            raise FakeError(
                "CONFIRMATION_REQUIRED",
                f"Destructive operation '{name}' requires confirm=true.",
                field="confirm",
                hint="Preview with dry_run=true, then re-run with confirm=true.",
            )
        digest = self.input_hash(name, args)
        existing = self.oplog.get(op_id)
        if existing is not None:
            if existing["tool"] != name or existing["input_hash"] != digest:
                raise FakeError(
                    "CONFLICT",
                    f"op_id '{op_id}' was already recorded with different inputs or tool.",
                    field="op_id",
                    op_id=op_id,
                    hint="Supply a new op_id for a different write operation.",
                )
            if existing["status"] == "applied":
                stored: dict[str, Any] = cast(dict[str, Any], _json_copy(existing["result"]))
                stored["replayed"] = True
                stored["dry_run"] = False
                return stored
            if existing["status"] in {"unknown", "started"}:
                raise FakeError(
                    "CONFLICT",
                    f"op_id '{op_id}' is in uncertain state '{existing['status']}'; reconcile it before retrying.",
                    field="op_id",
                    op_id=op_id,
                    hint="Call idea_reconcile_operation with this op_id first.",
                )
            raise FakeError(
                "CONFLICT",
                f"op_id '{op_id}' previously failed and cannot be replayed; use a new op_id to retry.",
                field="op_id",
                op_id=op_id,
                hint="Generate a fresh op_id after resolving the cause of failure.",
            )
        revision_before = self.revision
        host_ids = apply_fn(op_id)
        self._effected_ops.add(op_id)
        if apply_only:
            self.oplog[op_id] = {
                "op_id": op_id,
                "tool": name,
                "input_hash": digest,
                "status": "unknown",
                "revision_before": revision_before,
                "revision_after": None,
                "planned": planned,
                "host_ids": host_ids,
                "result": None,
            }
            raise AppliedTimeoutError(op_id)
        if mutates:
            self.revision += 1
            self.dirty = True
            self.analysis = False
        data = result_fn(op_id, False, False, self.revision, self.dirty, host_ids)
        self.oplog[op_id] = {
            "op_id": op_id,
            "tool": name,
            "input_hash": digest,
            "status": "applied",
            "revision_before": revision_before,
            "revision_after": self.revision,
            "planned": planned,
            "host_ids": host_ids,
            "result": json.loads(json.dumps(data)),
        }
        return data

    def effective_sources(self, link: dict[str, Any]) -> list[dict[str, Any]]:
        sources = link.get("sources")
        if isinstance(sources, list) and sources:
            return [dict(s) for s in sources if isinstance(s, dict)]
        source = link.get("source", {}) if isinstance(link.get("source"), dict) else {}
        return [
            {
                "bundle_path": "",
                "joint": source.get("joint") or "unknown",
                "member_map": link.get("member_map", []),
                "bundle_sha256": None,
            }
        ]

    def link_is_typical(self, link: dict[str, Any]) -> bool:
        if len(self.effective_sources(link)) > 1:
            return True
        if link.get("typical") is not None:
            return bool(link["typical"])
        return bool(link.get("member_rules"))

    def _calc_targets(self, args: dict[str, Any]) -> list[dict[str, Any]]:
        wanted = args.get("connection_ids")
        if wanted is None:
            return list(self.connections)
        by_id = {c["identifier"]: c for c in self.connections}
        targets: list[dict[str, Any]] = []
        for raw in wanted:
            conn = by_id.get(str(raw))
            if conn is None:
                raise FakeError(
                    "NOT_FOUND",
                    f"Connection {raw!r} was not found in the open project.",
                    field="connection_ids",
                )
            if conn not in targets:
                targets.append(conn)
        return targets

    @staticmethod
    def _page(args: dict[str, Any]) -> tuple[int, int]:
        return int(args.get("offset", 0)), int(args.get("limit", 200))

    def _save_data(
        self,
        dest: str,
        overwrote: bool,
        op_id: str,
        dry_run: bool,
        replayed: bool,
        revision: int,
        dirty: bool,
    ) -> dict[str, Any]:
        return {
            "op_id": op_id,
            "dry_run": dry_run,
            "replayed": replayed,
            "destination_path": dest,
            "overwrote_original": overwrote,
            "backup_path": None if dry_run else f"{dest}.bak",
            "sha256": None if dry_run else hashlib.sha256(f"synthetic-save:{dest}".encode()).hexdigest(),
            "size_bytes": None if dry_run else 0,
            "model_revision": revision,
            "dirty": dirty,
            "change_set": {},
        }

    def dispatch(self, name: str, args: dict[str, Any], apply_only: bool = False) -> dict[str, Any]:
        if name not in SIMULATED:
            raise FakeError(
                "HOST_ERROR",
                f"Synthetic fake does not simulate {name!r}.",
                host_code="FAKE_NOT_SIMULATED",
                host_method=name,
            )
        data: dict[str, Any]
        if name == "idea_get_server_info":
            data = self.server_info()
        elif name == "idea_get_model_status":
            data = self.status()
        elif name == "idea_open_project":
            if self.path is not None:
                raise FakeError(
                    "CONFLICT",
                    f"Project '{self.path}' is already open; close it before opening another project.",
                    hint="Call idea_close_project first.",
                )
            self.path = str(args["path"])
            self.model_id = MODEL_ID
            self.revision = 0
            self.dirty = self.analysis = False
            seeded_loads = self.seed.get("loads")
            self.loads = json.loads(json.dumps(seeded_loads)) if isinstance(seeded_loads, list) else []
            self.connections = [] if self.zero_next else self._seed_connections()
            self.zero_next = False
            data = {
                "model_id": MODEL_ID,
                "model_revision": 0,
                "original_path": self.path,
                "working_copy_path": self.path,
                "project_name": "synthetic",
                "design_code": "synthetic",
                "connections": json.loads(json.dumps(self.connections)),
                "dirty": False,
                "analysis_current": False,
            }
        elif name == "idea_close_project":
            self.require_open()
            if self.dirty and not bool(args.get("confirm", False)):
                raise FakeError(
                    "CONFIRMATION_REQUIRED",
                    "The open project has unsaved or unchecked modifications (dirty=true); "
                    "closing it requires confirm=true.",
                    field="confirm",
                    hint="Save or run idea_check_model first, or call idea_close_project with confirm=true.",
                )
            data = {
                "closed": True,
                "model_id": self.model_id,
                "original_path": self.path,
                "was_dirty": self.dirty,
                "close_path": None,
            }
            reply = self.envelope(name, data)
            self.reset_session()
            return reply
        elif name == "idea_check_model":
            self.require_open()
            issues: list[dict[str, Any]] = []
            if self.joint_link is not None:
                for source in self.effective_sources(self.joint_link):
                    recorded = source.get("bundle_sha256")
                    raw_path = str(source.get("bundle_path") or "")
                    if not recorded or not raw_path.strip():
                        continue
                    bundle = Path(raw_path)
                    if not bundle.is_file():
                        continue
                    current = hashlib.sha256(bundle.read_bytes()).hexdigest()
                    if current.lower() != str(recorded).lower():
                        joint = source.get("joint") or "unknown"
                        issues.append(
                            {
                                "severity": "warning",
                                "code": "JOINT_LINK_STALE",
                                "subject": {"kind": "joint_bundle", "id": joint},
                                "message": (
                                    f"Joint bundle for joint '{joint}' changed on disk "
                                    "(SHA-256 mismatch with recorded link fingerprint)."
                                ),
                            }
                        )
            self.dirty = False
            data = {
                "issues": issues,
                "not_evaluated": [],
                "checked_connections": len(self.connections),
                "dirty_cleared": True,
            }
        elif name == "idea_list_connections":
            self.require_open()
            items = list(self.connections)
            needle = args.get("name_contains")
            if needle:
                items = [c for c in items if str(needle).lower() in c["name"].lower()]
            offset, limit = self._page(args)
            data = {
                "items": items[offset : offset + limit],
                "total": len(items),
                "offset": offset,
                "limit": limit,
                "has_more": offset + limit < len(items),
            }
        elif name == "idea_list_load_effects":
            self.require_open()
            rows = list(self.loads)
            if args.get("connection_id"):
                rows = [x for x in rows if x.get("connection_id") == args["connection_id"]]
            if args.get("name_contains"):
                needle = str(args["name_contains"]).lower()
                rows = [x for x in rows if needle in str(x.get("load_effect_name", "")).lower()]
            items = []
            for x in rows:
                conn = next(
                    (c for c in self.connections if c["identifier"] == x.get("connection_id")),
                    None,
                )
                items.append(
                    {
                        "name": x["load_effect_name"],
                        "id": None,
                        "active": True,
                        "segments": [
                            {
                                "member_id": x["member_id"],
                                "position": x["position"],
                                "nx_kN": x["n_kN"],
                                "vy_kN": x["qy_kN"],
                                "vz_kN": x["qz_kN"],
                                "mx_kNm": x["mx_kNm"],
                                "my_kNm": x["my_kNm"],
                                "mz_kNm": x["mz_kNm"],
                            }
                        ],
                        "connection_id": x["connection_id"],
                        "connection_name": conn["name"] if conn else "synthetic-connection",
                        "segment_count": 1,
                    }
                )
            offset, limit = self._page(args)
            data = {
                "items": items[offset : offset + limit],
                "total": len(items),
                "offset": offset,
                "limit": limit,
                "has_more": offset + limit < len(items),
            }
        elif name == "idea_set_load_effects":

            def apply_loads(op_id: str) -> list[str]:
                for item in args.get("items", []):
                    row = dict(item)
                    row["_op_id"] = op_id
                    self.loads.append(row)
                return []

            data = self.execute_write(
                name,
                args,
                destructive=False,
                mutates=True,
                apply_fn=apply_loads,
                result_fn=lambda op_id, dry, replayed, rev, dirty, _h: {
                    "op_id": op_id,
                    "dry_run": dry,
                    "replayed": replayed,
                    "model_revision": rev,
                    "dirty": dirty,
                    "change_set": {},
                    "host_ids": [],
                },
                apply_only=apply_only,
            )
        elif name == "idea_run_calculation":
            self.require_open()
            targets = self._calc_targets(args)
            if not targets:
                raise FakeError("NOT_FOUND", "No connections exist in the open project to calculate.")
            if not bool(args.get("wait", True)):
                data = {
                    "status": "queued",
                    "completed": False,
                    "analysis_current": self.analysis,
                    "connections": [],
                    "pending_connections": [c["identifier"] for c in targets],
                }
            else:
                self.analysis = True
                kernel = [
                    {
                        "code": m["code"],
                        "severity": m["severity"],
                        "message": m["message"],
                    }
                    for m in self.kernel_messages
                ]
                data = {
                    "status": "completed",
                    "completed": True,
                    "analysis_current": True,
                    "connections": [
                        {
                            "identifier": c["identifier"],
                            "connection_name": c["name"],
                            "calculated": True,
                            "passed": False,
                            "check_count": len(self.check_items),
                            "kernel_messages": kernel,
                        }
                        for c in targets
                    ],
                    "pending_connections": [],
                }
        elif name == "idea_get_check_results":
            self.require_open()
            if not self.analysis:
                raise FakeError(
                    "PRECONDITION_FAILED",
                    "Analysis results are missing or out of date for the current model_revision.",
                    precondition="analysis_current",
                    hint="Run idea_run_calculation before reading results.",
                )
            wanted = args.get("connection_id")
            if wanted is not None and wanted not in {c["identifier"] for c in self.connections}:
                raise FakeError(
                    "NOT_FOUND",
                    f"Connection {wanted!r} was not found in the open project.",
                    field="connection_id",
                )
            items = [x for x in self.check_items if wanted is None or x.get("subject", {}).get("id") == wanted]
            conns = [x for x in self.check_connections if wanted is None or x.get("identifier") == wanted]
            kernel = [x for x in self.kernel_messages if wanted is None or x.get("connection_id") == wanted]
            data = {
                "items": json.loads(json.dumps(items)),
                "connections": json.loads(json.dumps(conns)),
                "kernel_messages": json.loads(json.dumps(kernel)),
            }
        elif name == "idea_save_project":
            self.require_open()
            dest = str(self.path)
            data = self.execute_write(
                name,
                args,
                destructive=True,
                mutates=False,
                apply_fn=lambda _op: [dest],
                result_fn=lambda op_id, dry, replayed, rev, dirty, _h: self._save_data(
                    dest, True, op_id, dry, replayed, rev, dirty
                ),
                apply_only=apply_only,
            )
        elif name == "idea_save_project_as":
            self.require_open()
            dest = str(args.get("path") or args.get("out_path"))
            if not dest.lower().endswith(".ideacon"):
                raise FakeError(
                    "INVALID_ARGUMENT",
                    f"Output project path must use the '.ideaCon' extension: {dest}",
                    field="path",
                )
            if Path(dest).resolve() == Path(str(self.path)).resolve():
                raise FakeError(
                    "CONFLICT",
                    "idea_save_project_as path must be new and different from the open project path.",
                    field="path",
                )
            replay_candidate = bool(args.get("op_id")) and str(args["op_id"]) in self.oplog
            destructive = Path(dest).exists() and not replay_candidate

            def apply_copy(_op_id: str) -> list[str]:
                return [dest]

            def copy_result(
                op_id: str, dry: bool, replayed: bool, rev: int, dirty: bool, _h: list[str]
            ) -> dict[str, Any]:
                return self._save_data(dest, False, op_id, dry, replayed, rev, dirty)

            data = self.execute_write(
                name,
                args,
                destructive=destructive,
                mutates=False,
                apply_fn=apply_copy,
                result_fn=copy_result,
                apply_only=apply_only,
            )
        elif name == "idea_export_report":
            self.require_open()
            dest = str(args.get("out_path"))
            wanted = args.get("connection_id")
            if wanted is not None and wanted not in {c["identifier"] for c in self.connections}:
                raise FakeError(
                    "NOT_FOUND",
                    f"Connection {wanted!r} was not found in the open project.",
                    field="connection_id",
                )
            replay_candidate = bool(args.get("op_id")) and str(args["op_id"]) in self.oplog
            destructive = Path(dest).exists() and not replay_candidate
            fmt = str(args.get("format", "pdf"))

            def export_result(
                op_id: str, dry: bool, replayed: bool, _rev: int, _dirty: bool, _h: list[str]
            ) -> dict[str, Any]:
                return {
                    "op_id": op_id,
                    "dry_run": dry,
                    "replayed": replayed,
                    "out_path": dest,
                    "format": fmt,
                    "size_bytes": None if dry else 0,
                    "sha256": None if dry else hashlib.sha256(f"synthetic-report:{dest}".encode()).hexdigest(),
                    "change_set": {},
                }

            data = self.execute_write(
                name,
                args,
                destructive=destructive,
                mutates=False,
                apply_fn=lambda _op: [dest],
                result_fn=export_result,
                apply_only=apply_only,
            )
        elif name == "idea_get_joint_link":
            self.require_open()
            if self.joint_link is None:
                data = {"linked": False, "sidecar_path": self.sidecar_path(), "link": None}
            elif args.get("connection_id") is not None and (
                self.joint_link.get("connection_id") != args["connection_id"]
            ):
                raise FakeError(
                    "NOT_FOUND",
                    f"Joint link sidecar is bound to connection {self.joint_link.get('connection_id')!r}, "
                    f"not {args['connection_id']!r}.",
                    field="connection_id",
                )
            else:
                data = {
                    "linked": True,
                    "sidecar_path": self.sidecar_path(),
                    "link": json.loads(json.dumps(self.joint_link)),
                }
        elif name == "idea_set_joint_link":
            self.require_open()
            link = args.get("link", {}) if isinstance(args.get("link"), dict) else {}
            if args.get("connection_id") != link.get("connection_id"):
                raise FakeError(
                    "CONFLICT",
                    "Link connection_id does not match the requested connection.",
                    field="connection_id",
                )

            def apply_link(op_id: str) -> list[str]:
                self.joint_link = json.loads(json.dumps(link))
                self.link_op_id = op_id
                return [self.sidecar_path()]

            data = self.execute_write(
                name,
                args,
                destructive=True,
                mutates=True,
                apply_fn=apply_link,
                result_fn=lambda op_id, dry, replayed, rev, dirty, host_ids: {
                    "op_id": op_id,
                    "dry_run": dry,
                    "replayed": replayed,
                    "model_revision": rev,
                    "dirty": dirty,
                    "change_set": {},
                    "host_ids": host_ids,
                },
                apply_only=apply_only,
            )
        elif name == "idea_apply_joint_loads":
            self.require_open()
            if self.joint_link is None:
                raise FakeError(
                    "NOT_FOUND",
                    f"Joint link sidecar does not exist: {self.sidecar_path()}",
                    hint="The project is not linked to an ETABS joint bundle.",
                )
            link = self.joint_link
            if link.get("connection_id") != args.get("connection_id"):
                raise FakeError(
                    "CONFLICT",
                    "Requested connection does not match joint-link sidecar.",
                    field="connection_id",
                )
            sources = self.effective_sources(link)
            if args.get("bundle_paths") is None:
                raw_paths = [str(s.get("bundle_path", "")) for s in sources]
                if any(not p.strip() for p in raw_paths):
                    raise FakeError(
                        "INVALID_ARGUMENT",
                        "Joint bundle has no stored bundle path; pass 'bundle_paths'.",
                        field="bundle_paths",
                    )
            else:
                raw_paths = [str(p) for p in args["bundle_paths"]]
            typical = self.link_is_typical(link)
            if typical and len(raw_paths) < 2:
                raise FakeError(
                    "CONFLICT",
                    "A typical connection cannot be updated from a single joint bundle.",
                    field="bundle_paths",
                    hint="Provide bundles for every joint governed by the typical connection and member_rules.",
                )
            if len(raw_paths) != len(sources):
                raise FakeError(
                    "CONFLICT",
                    "Bundle count does not match linked joint sources.",
                    hint="Provide each source joint bundle and its member_rules.",
                )
            rules = args.get("member_rules") or link.get("member_rules")
            if typical and len(raw_paths) > 1 and not rules:
                raise FakeError(
                    "CONFLICT",
                    "Typical multi-joint links require member rules.",
                    field="member_rules",
                    hint="Provide member_rules to resolve IDEA members consistently across joints.",
                )

            def apply_joint(op_id: str) -> list[str]:
                self.apply_op_id = op_id
                stored_sources = link.get("sources")
                if isinstance(stored_sources, list):
                    for source, raw_path in zip(stored_sources, raw_paths, strict=False):
                        if not isinstance(source, dict):
                            continue
                        source["bundle_path"] = raw_path
                        bundle = Path(raw_path)
                        if bundle.is_file():
                            source["bundle_sha256"] = hashlib.sha256(bundle.read_bytes()).hexdigest()
                return [str(args.get("connection_id"))]

            data = self.execute_write(
                name,
                args,
                destructive=False,
                mutates=True,
                apply_fn=apply_joint,
                result_fn=lambda op_id, dry, replayed, rev, dirty, host_ids: {
                    "op_id": op_id,
                    "dry_run": dry,
                    "replayed": replayed,
                    "model_revision": rev,
                    "dirty": dirty,
                    "change_set": {},
                    "host_ids": host_ids,
                },
                apply_only=apply_only,
            )
        elif name == "idea_reconcile_operation":
            data = self._reconcile(str(args.get("op_id", "")))
        else:  # pragma: no cover - dispatch is only called for simulated tools
            raise FakeError(
                "HOST_ERROR",
                f"Synthetic fake does not simulate {name!r}.",
                host_code="FAKE_NOT_SIMULATED",
                host_method=name,
            )
        return self.envelope(name, data)

    def _reconcile(self, op_id: str) -> dict[str, Any]:
        record = self.oplog.get(op_id)
        if record is None:
            self.require_open()
            raise FakeError(
                "NOT_FOUND",
                f"Operation '{op_id}' was not found in the operation log.",
                field="op_id",
                op_id=op_id,
            )
        planned: list[str] = list(record["planned"])
        if record["status"] == "applied":
            return {
                "op_id": op_id,
                "tool": record["tool"],
                "verdict": "applied",
                "found_ids": planned,
                "missing_ids": [],
                "evidence": {"source": "oplog", "status": "applied"},
                "model_revision": record["revision_after"],
            }
        if record["status"] == "failed":
            return {
                "op_id": op_id,
                "tool": record["tool"],
                "verdict": "not_applied",
                "found_ids": [],
                "missing_ids": planned,
                "evidence": {"source": "oplog", "status": "failed"},
                "model_revision": record["revision_before"],
            }
        present = self.present_ids(record)
        found = [p for p in planned if p in present]
        missing = [p for p in planned if p not in present]
        if not planned or not missing:
            verdict = "applied"
        elif not found:
            verdict = "not_applied"
        else:
            verdict = "partial"
        evidence = {"source": "probe", "status": record["status"]}
        if verdict == "applied":
            mutates = record["tool"] in {
                "idea_set_load_effects",
                "idea_set_joint_link",
                "idea_apply_joint_loads",
            }
            if mutates and self.path is not None:
                self.revision += 1
                self.dirty = True
                self.analysis = False
                model_revision: int | None = self.revision
            else:
                model_revision = self.revision if self.path is not None else record["revision_before"]
            record["status"] = "applied"
            record["revision_after"] = model_revision
            stored = record.get("result")
            if isinstance(stored, dict):
                stored["model_revision"] = (
                    model_revision if model_revision is not None else stored.get("model_revision")
                )
        elif verdict == "partial":
            if self.path is not None:
                self.dirty = True
                self.analysis = False
            model_revision = self.revision if self.path is not None else record["revision_before"]
        else:
            model_revision = self.revision if self.path is not None else record["revision_before"]
            record["status"] = "failed"
            record["revision_after"] = model_revision
        return {
            "op_id": op_id,
            "tool": record["tool"],
            "verdict": verdict,
            "found_ids": found,
            "missing_ids": missing,
            "evidence": evidence,
            "model_revision": model_revision,
        }

    def hidden_error(self, name: str) -> FakeError:
        entry = TOOLS.get(name)
        major = self.config.major
        if entry is not None and major is not None and entry["support"][str(major)] == "unsupported":
            reason = entry["unsupported_reason"][str(major)]
            detail = f" {reason}" if reason else ""
            return FakeError(
                "NOT_SUPPORTED_BY_VERSION",
                f"Tool {name!r} is not supported on IDEA StatiCa {major}.x.{detail}",
            )
        return FakeError(
            "NOT_FOUND",
            f"Tool {name!r} is not available in enabled toolsets.",
            hint=(
                "Inspect available tools via tools/list, enable the required toolset, "
                "or pass --include-unverified for unverified IDEA versions."
            ),
        )

    def immediate_fault(self, fault: dict[str, Any], name: str) -> FakeError:
        kind = str(fault["fault"])
        if kind == "service_unreachable":
            return FakeError(
                "HOST_NOT_CONNECTED",
                "The IDEA StatiCa service is unreachable.",
                hint="Check the service URL and that the service is running.",
                retryable=True,
                host_method=name,
            )
        if kind == "host_absent":
            return FakeError(
                "HOST_NOT_CONNECTED",
                "The selected IDEA StatiCa version is absent.",
                hint="Install the selected IDEA StatiCa version or set --host-instance.",
                retryable=True,
                host_method=name,
            )
        if kind == "read_timeout":
            return FakeError(
                "TIMEOUT_NO_EFFECT",
                f"Host operation '{name}' timed out.",
                host_method=name,
                retryable=True,
            )
        # license_refused
        if self.config.host_mode == "rest":
            return FakeError(
                "PRECONDITION_FAILED",
                "No IDEA StatiCa license seat is available.",
                hint="Free a license seat and retry.",
                retryable=True,
                host_method=name,
                precondition="license_seat",
            )
        return FakeError(
            "HOST_NOT_CONNECTED",
            "IDEA StatiCa license seat refused.",
            hint="Free a license seat and retry.",
            retryable=True,
            host_method=name,
        )

    async def handle_call(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        """Apply hidden-tool, fault and dispatch rules; return one envelope dict."""
        try:
            if name != "idea_get_server_info" and name not in self.listed_names():
                raise self.hidden_error(name)
            entry = TOOLS.get(name)
            if entry is not None:
                for required in entry["input_schema"].get("required", []) or []:
                    if required not in args:
                        raise FakeError(
                            "INVALID_ARGUMENT",
                            "Field required",
                            field=str(required),
                        )
            if name == "idea_run_calculation" and entry is not None:
                allowed = set((entry["input_schema"].get("properties") or {}).keys())
                for key in args:
                    if key not in allowed:
                        raise FakeError(
                            "INVALID_ARGUMENT",
                            "Extra inputs are not permitted",
                            field=key,
                        )
            if self.wedged and name not in {"idea_get_server_info", "idea_get_model_status"}:
                self.wedged = False
                operation = "calculate" if name == "idea_run_calculation" else name
                raise FakeError(
                    "HOST_WEDGED",
                    f"Cannot execute '{operation}': host session is wedged after a prior timeout. "
                    "Wait for the in-flight call to return or recover by terminating the bridge.",
                    host_method=operation,
                    retryable=True,
                )
            if self.pop_fault(name, {"crash_during_call"}) is not None:
                os._exit(1)
            hang = self.pop_fault(name, {"license_hang"})
            if hang is not None:
                await asyncio.sleep(float(hang.get("seconds", 1)))
            immediate = self.pop_fault(
                name,
                {"service_unreachable", "host_absent", "license_refused", "read_timeout"},
            )
            if immediate is not None:
                raise self.immediate_fault(immediate, name)
            if name == "idea_open_project" and self.pop_fault(name, {"zero_connections"}):
                self.zero_next = True
            if (
                name == "idea_run_calculation"
                and self.pop_fault(name, {"timeout_before_apply", "timeout_after_apply", "calculation_timeout"})
                is not None
            ):
                self.require_open()
                self.wedged = True
                raise FakeError(
                    "TIMEOUT_NO_EFFECT",
                    "Host operation 'calculate' timed out; "
                    "session is now HOST_WEDGED until the call returns or the bridge is killed.",
                    host_method="calculate",
                    retryable=True,
                )
            is_write = name in WRITE_TOOLS
            if is_write and self.pop_fault(name, {"timeout_before_apply"}) is not None:
                self.require_open()
                op_id = self.resolve_op_id(args)
                self.oplog[op_id] = {
                    "op_id": op_id,
                    "tool": name,
                    "input_hash": self.input_hash(name, args),
                    "status": "unknown",
                    "revision_before": self.revision,
                    "revision_after": None,
                    "planned": self.planned_ids(name, args),
                    "host_ids": self.planned_ids(name, args),
                    "result": None,
                }
                self.wedged = True
                raise FakeError(
                    "TIMEOUT_UNKNOWN_OUTCOME",
                    f"Host operation '{name}' timed out before applying; reconcile before retrying.",
                    host_method=name,
                    op_id=op_id,
                )
            if is_write and self.pop_fault(name, {"timeout_after_apply"}) is not None:
                try:
                    self.dispatch(name, args, apply_only=True)
                except AppliedTimeoutError as applied:
                    self.wedged = True
                    raise FakeError(
                        "TIMEOUT_UNKNOWN_OUTCOME",
                        f"Host operation '{name}' timed out while executing; reconcile before retrying.",
                        host_method=name,
                        op_id=applied.op_id,
                    ) from applied
                self.wedged = True  # pragma: no cover - apply_only always raises or errors
                raise FakeError(  # pragma: no cover - apply_only always raises or errors
                    "TIMEOUT_UNKNOWN_OUTCOME",
                    f"Host operation '{name}' timed out while executing; reconcile before retrying.",
                    host_method=name,
                    op_id=str(args.get("op_id", "")),
                )
            reply = self.dispatch(name, args)
            if self.pop_fault(name, {"unexpected_shape"}) is not None:
                required = TOOLS[name]["output_schema"].get("required", []) or []
                if required and isinstance(reply.get("data"), dict) and required[0] in reply["data"]:
                    del reply["data"][required[0]]
            return reply
        except FakeError as err:
            return err.envelope()


STATE = State(Config([]))


def envelope_output_schema(data_schema: dict[str, Any]) -> dict[str, Any]:
    """The listed output schema: the envelope with the documented data schema nested (plan 0020 T8a).

    Mirrors the pinned server (`idea-statica-mcp@5c154b5:src/idea_statica_mcp/kinds/envelope.py`
    `envelope_output_schema`, `src/idea_statica_mcp/server.py` `_envelope_to_call_result`): the wire
    reply is the whole envelope as structured content, so the listed schema is the envelope union,
    not the bare data schema held in `schemas.json`. Replies and faults are unchanged.
    """
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            "ok": {"type": "boolean"},
            "kind": {"type": "string"},
            "summary": {"type": "object"},
            "data": {"anyOf": [data_schema, {"type": "null"}], "default": None},
            "complete": {"type": "boolean"},
            "warnings": {"type": "array"},
            "provenance": {"type": "object"},
            "error": {"type": "object"},
        },
        "required": ["ok"],
    }
    defs = data_schema.get("$defs")
    if isinstance(defs, dict):
        schema["$defs"] = defs  # hoisted so `#/$defs/...` refs in the nested copy resolve at the root
    return schema


async def on_list_tools(
    ctx: ServerRequestContext[Any], params: types.PaginatedRequestParams | None
) -> types.ListToolsResult:
    del ctx, params
    tools: list[types.Tool] = []
    for name in STATE.listed_names():
        entry = TOOLS[name]
        annotations = entry.get("annotations", {})
        tools.append(
            types.Tool(
                name=name,
                description=f"Documented IDEA StatiCa {name} shape.",
                input_schema=entry["input_schema"],
                output_schema=envelope_output_schema(entry["output_schema"]),
                annotations=types.ToolAnnotations(
                    read_only_hint=bool(annotations.get("read_only", False)),
                    destructive_hint=bool(annotations.get("destructive", False)),
                    idempotent_hint=bool(annotations.get("idempotent", False)),
                    open_world_hint=bool(annotations.get("open_world", False)),
                ),
                _meta={"timeout_class": entry.get("timeout_class", "normal")},
            )
        )
    return types.ListToolsResult(tools=tools)


async def on_call_tool(ctx: ServerRequestContext[Any], params: types.CallToolRequestParams) -> types.CallToolResult:
    del ctx
    body = await STATE.handle_call(params.name, dict(params.arguments or {}))
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(body, separators=(",", ":")))],
        structured_content=body,
        is_error=not bool(body.get("ok", False)),
    )


async def main() -> None:
    import sys

    global STATE
    STATE = State(Config(sys.argv[1:]))
    server: Server[Any] = Server("idea-statica-fake", on_list_tools=on_list_tools, on_call_tool=on_call_tool)
    async with stdio_server() as (reader, writer):
        await server.run(reader, writer, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
