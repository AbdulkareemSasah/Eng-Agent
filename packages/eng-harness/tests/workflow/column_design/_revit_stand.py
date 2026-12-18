"""Stand of the `column_revit_update` workflow tests (plan 0013 T13; spec 0013 AC23 to AC28).

Test code, never shipped. Every model, basis and geometry value below is synthetic and labelled as a test input; no
case reproduces a project. The stand runs the real engine, the real calcs, the real decision cascade and the real
points and rules over an in-memory tool and host port: `build_ports` wires one server section, so the two fake
servers cannot be wired into one engine run today. The port serves the spec section 4.6 tool names, resolves the
Revit write references like `RevitToolPort` (element rows, type rows, write-result targets, length references) and
applies the writes to its synthetic Revit state. The Revit composed read is the real one
(`adapters/revit/_read_state_tool.read_model_state` over the merged reader) fed by a stand `HostCall` that answers
the reader's host tools from the synthetic state; the ETABS composed read, the Revit writes and the host replies
stay faked here. Declined dialogs and silent no-ops are faults the scenario selects.
"""

import asyncio
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import eng_contract
from eng_contract.envelope import Envelope, HostInfo, Provenance, SuccessEnvelope, make_failure
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource, new_model_id
from eng_contract.refs import Ref
from eng_contract.store import LocationClass, ResultStore, Workspace
from fakes.ports import FakeApprovalPort, FakeInputPort
from pydantic import JsonValue

from eng_harness._calc._approvals import ApprovalsFile
from eng_harness._calc._port import CalcSettings, HarnessCalcPort
from eng_harness._kinds import HARNESS_KINDS
from eng_harness.adapters._envelope import make_envelope
from eng_harness.adapters.revit._parameters import load_role_map
from eng_harness.adapters.revit._read_state_tool import read_model_state
from eng_harness.basis import StoreBasisPort
from eng_harness.block import Registry
from eng_harness.calcs import REGISTRY
from eng_harness.ctx import Preview, PreviewItem
from eng_harness.decisions import Cascade, LabelStore
from eng_harness.decisions._points import discover
from eng_harness.decisions._policy import DecisionSettings
from eng_harness.engine import (
    Engine,
    EnginePorts,
    EngineSettings,
    PermissionMode,
    RunOutcome,
    RunRequest,
    RunStatus,
    rule_guard,
)
from eng_harness.journal import Event, JournalReader
from eng_harness.journal import _events as ev
from eng_harness.ports import (
    ApprovalAnswer,
    ApprovalRequest,
    HostInstance,
    HostLease,
    HostModelState,
    InputAnswer,
    InputRequest,
    Reconciliation,
    RunClass,
    SavedModel,
    ServerCheck,
    ToolInfo,
    UnitsState,
)

# the eng-contract fixtures are found from the installed package, not the repository layout: the gate's mutation step
# runs the tests in a copy of packages/eng-harness alone (MU002)
_CONTRACT_KINDS = Path(eng_contract.__file__).resolve().parents[2] / "tests" / "data" / "kinds"

BY = "engineer:test"
SOURCE = "engineer:test@2026-01-01T00:00:00.000Z"
ENTERED_AT = "2026-01-01T00:00:00.000Z"
ETABS_NAME = "etabs-synthetic.EDB"
REVIT_NAME = "revit-synthetic.rvt"
FAMILY = "Synthetic-Rectangular-Column"

TOOLS = (
    ToolInfo(name="etabs_read_model_state", effect="read", action="plain", host_key="etabs", model_param="model"),
    ToolInfo(
        name="revit_open_model", effect="write", action="open", host_key="revit", model_param="model", attended=True
    ),
    ToolInfo(name="revit_read_model_state", effect="read", action="plain", host_key="revit", model_param="model"),
    ToolInfo(
        name="revit_duplicate_family_type",
        effect="write",
        action="plain",
        host_key="revit",
        model_param="model",
        attended=True,
    ),
    ToolInfo(
        name="revit_change_element_type",
        effect="write",
        action="plain",
        host_key="revit",
        model_param="model",
        attended=True,
    ),
    ToolInfo(
        name="revit_set_type_parameter_values",
        effect="write",
        action="plain",
        host_key="revit",
        model_param="model",
        attended=True,
        engineering_params=("value_mm",),
    ),
)
"""The tool descriptors of the stand (spec 0013 section 4.6 R2, R3, R7, R8 names)."""

ETABS_PARTS = (
    ("stories", "model.stories/1"),
    ("grids", "model.grid_system/1"),
    ("frames", "model.frame_placements/1"),
    ("areas", "model.area_placements/1"),
    ("sections", "model.sections/1"),
    ("materials", "model.materials/1"),
    ("loads", "model.load_set/1"),
    ("restraints", "model.joint_restraints/1"),
)
"""The composed `etabs_read_model_state` parts (spec 0016 section 4.10)."""

_ROLE_MAP = {
    FAMILY: {
        "section_b": {"name": "section_b", "status": "candidate"},
        "section_h": {"name": "section_h", "status": "candidate"},
        "section_D": {"name": "section_D", "status": "candidate"},
        "rotation": {"name": "rotation", "status": "candidate"},
        "material": {"name": "material", "status": "candidate"},
    }
}
"""The stand family role map for the real composed Revit read (parameter names are the role names here)."""

_LENGTH_SPEC = "autodesk.spec.aec:length-2.0.0"  # the packaged specs table's length identifier (feet raw)
_FT_PER_MM = 1.0 / 304.8  # synthetic conversion to the reader's internal feet; values are test inputs in mm

BASIS_VALUES: dict[str, tuple[JsonValue, str | None]] = {  # synthetic test inputs, confirmed in the stand
    "compare.length_mm": (5.0, "mm"),
    "mapping.offset_x_mm": (0.0, "mm"),
    "mapping.offset_y_mm": (0.0, "mm"),
    "mapping.offset_z_mm": (0.0, "mm"),
    "checks.readback_relative_tolerance_ratio": (0.01, "1"),
    "attempts.approval_void": (2, None),
}


def _fixture(kind_dir: str) -> dict[str, Any]:
    """A committed valid contract fixture payload (synthetic by construction)."""
    path = _CONTRACT_KINDS / kind_dir / "valid.json"
    return cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8")))


def _frame(frame_id: str, section: str, x_mm: float, y_mm: float) -> dict[str, JsonValue]:
    """One synthetic vertical ETABS column frame (test geometry)."""
    return {
        "id": frame_id,
        "kind": "column",
        "section": section,
        "i": {"x_mm": x_mm, "y_mm": y_mm, "z_mm": 0.0},
        "j": {"x_mm": x_mm, "y_mm": y_mm, "z_mm": 3000.0},
        "story": "S1",
        "rotation_deg": 0.0,
    }


def etabs_parts(*, unmatched: bool = False) -> dict[str, JsonValue]:
    """The synthetic ETABS read set of the scenario: three mapped columns, optionally one frame with no element."""
    frames: list[JsonValue] = [
        _frame("F1", "C500x500", 0.0, 0.0),
        _frame("F2", "C450x450", 6000.0, 0.0),
        _frame("F3", "C305x305", 0.0, 5000.0),
    ]
    if unmatched:
        frames.append(_frame("F4", "C500x500", 6000.0, 5000.0))
    stories = _fixture("model.stories-1")
    stories["stories"] = [
        {"name": "S1", "elevation_mm": 3000.0, "height_mm": 3000.0, "master_story": True, "similar_to": None},
        {"name": "S2", "elevation_mm": 6000.0, "height_mm": 3000.0, "master_story": False, "similar_to": "S1"},
    ]
    return {
        "stories": stories,
        "grids": _fixture("model.grid_system-1"),
        "frames": {"frames": frames},
        "areas": _fixture("model.area_placements-1"),
        "sections": {
            "frame_sections": [
                {
                    "name": "C500x500",
                    "material": "C30",
                    "shape": {"type": "rectangular", "b_mm": 500.0, "h_mm": 500.0},
                },
                {
                    "name": "C450x450",
                    "material": "C30",
                    "shape": {"type": "rectangular", "b_mm": 450.0, "h_mm": 450.0},
                },
                {
                    "name": "C305x305",
                    "material": "C30",
                    "shape": {"type": "rectangular", "b_mm": 304.8, "h_mm": 304.8},
                },
            ],
            "area_sections": [],
        },
        "materials": _fixture("model.materials-1"),
        "loads": _fixture("model.load_set-1"),
        "restraints": _fixture("model.joint_restraints-1"),
    }


@dataclass
class LedgerCall:
    """One call that reached the stand host."""

    tool: str
    args: Mapping[str, JsonValue]
    op_id: str
    model: str | None


class RevitStandHost:
    """In-memory ToolPort and HostPort for both servers of the scenario (synthetic state, scripted faults)."""

    def __init__(
        self,
        store: ResultStore,
        clock: FixedClock,
        ids: SeededIdSource,
        *,
        etabs: Mapping[str, JsonValue],
        decline_changes: frozenset[str] = frozenset(),
        noop_changes: frozenset[str] = frozenset(),
        ambiguous: bool = False,
    ) -> None:
        self._store, self._clock, self._ids = store, clock, ids
        self._etabs = dict(etabs)
        self._decline, self._noop = set(decline_changes), set(noop_changes)
        self._tools = {tool.name: tool for tool in TOOLS}
        self.ledger: list[LedgerCall] = []
        self.saved: list[SavedModel] = []
        self.restores = 0
        self._succeeded: set[str] = set()
        self._leases: dict[str, HostLease] = {}
        self._epochs: dict[str, int] = {}
        self._bound: dict[str, str] = {}
        self._instances: dict[str, list[HostInstance]] = {}
        self._states: dict[str, HostModelState] = {}
        self._units: dict[str, UnitsState] = {}
        self._revisions: dict[str, int] = {}
        small = {"section_b": 304.8, "section_h": 304.8}
        self._elements: list[dict[str, Any]] = [
            self._element("col-3001", 3001, 2001, "C300x300", 0.0, 0.0),
            self._element("col-3002", 3002, 2001, "C300x300", 6000.0, 0.0),
            self._element("col-3003", 3003, 2003, "C305x305", 0.0, 5000.0),
        ]
        if ambiguous:
            self._elements.append(self._element("col-3004", 3004, 2001, "C300x300", 0.0, 0.0))
        self._types: list[dict[str, Any]] = [
            {"type_id": 2001, "family": FAMILY, "name": "C300x300", "parameters": dict(small)},
            {
                "type_id": 2002,
                "family": FAMILY,
                "name": "C450x450",
                "parameters": {"section_b": 450.0, "section_h": 450.0},
            },
            {"type_id": 2003, "family": FAMILY, "name": "C305x305", "parameters": dict(small)},
        ]
        self._next_type_id = 2100

    @staticmethod
    def _element(
        unique_id: str, element_id: int, type_id: int, type_name: str, x_mm: float, y_mm: float
    ) -> dict[str, Any]:
        return {
            "unique_id": unique_id,
            "element_id": element_id,
            "type_id": type_id,
            "type_name": type_name,
            "i": {"x_mm": x_mm, "y_mm": y_mm, "z_mm": 0.0},
            "j": {"x_mm": x_mm, "y_mm": y_mm, "z_mm": 3000.0},
            "rotation_deg": 0.0,
        }

    def add_model(self, key: str, host_key: str) -> HostModelState:
        """Open a synthetic model at revision 0 on a fresh fake instance."""
        instance = HostInstance(
            instance_id=str(self._ids.new_ulid()), pid=4242, process_started_at=self._clock.now(), program=host_key
        )
        self._instances.setdefault(host_key, []).append(instance)
        self._bound[key] = instance.instance_id
        self._revisions[key] = 0
        state = HostModelState(
            loaded=True, model_id=new_model_id(self._ids), revision=0, fingerprint="fp0", file_sha256="0" * 64
        )
        self._states[key] = state
        self._units[key] = UnitsState(loaded=True, ok=True, present="synthetic", expected="synthetic")
        return state

    def _base(self, key: str) -> str:
        return key.removesuffix("@copy")

    def _state_of(self, key: str) -> HostModelState:
        return self._states[self._base(key)]

    def _check(self) -> ServerCheck:
        return ServerCheck(
            server="stand",
            build="synthetic",
            min_build="",
            fingerprint="f",
            expected_fingerprint="f",
            ok=True,
            reason=None,
        )

    def _host_info(self, key: str) -> HostInfo:
        state = self._state_of(key)
        return HostInfo(
            program=self._base(key),
            version="",
            model_id=cast(Any, state.model_id),
            model_revision=self._revisions[self._base(key)],
        )

    def _save_result(
        self, tool: str, kind: str, payload: Mapping[str, JsonValue], key: str, summary: Mapping[str, JsonValue]
    ) -> Envelope:
        return make_envelope(
            self._store,
            tool=tool,
            kind=kind,
            payload=dict(payload),
            summary=dict(summary),
            reply={},
            check=self._check(),
            host=self._host_info(key),
            inputs={},
            started_at=self._clock.now(),
            duration_ms=0,
        )

    def _value(self, ref: Any) -> Any:
        """The stored value a reference string selects (test-side resolution, as the ports resolve)."""
        text = ref.get("$ref") if isinstance(ref, Mapping) else ref
        result_id, _, pointer = str(text).partition("#")
        node: Any = self._store.payload(result_id)
        for token in pointer.split("/"):
            if token:
                node = node[int(token)] if isinstance(node, list) else node[token]
        return node

    def _bump(self, key: str) -> None:
        base = self._base(key)
        self._revisions[base] += 1
        state = self._states[base]
        self._states[base] = state.model_copy(
            update={"revision": self._revisions[base], "fingerprint": f"fp{self._revisions[base]}"}
        )

    # ToolPort
    async def describe(self, tool: str) -> ToolInfo:
        if tool not in self._tools:
            raise ContractError(ErrorCode.INVALID_ARGUMENT, "tool is not in the allowlist", received=tool)
        return self._tools[tool]

    def unreleased_tools(self) -> Mapping[str, str]:
        return {}

    async def call(self, tool: str, args: Mapping[str, JsonValue], *, op_id: str, model: str | None) -> Envelope:
        info = await self.describe(tool)
        self.ledger.append(LedgerCall(tool, dict(args), op_id, model))
        handlers: dict[str, Callable[[Mapping[str, JsonValue], str], Envelope]] = {
            "etabs_read_model_state": self._etabs_read,
            "revit_open_model": self._revit_open,
            "revit_duplicate_family_type": self._duplicate,
            "revit_change_element_type": self._change,
            "revit_set_type_parameter_values": self._set_type,
        }
        declined = tool == "revit_change_element_type" and any(
            str(self._value(ref)["unique_id"]) in self._decline
            for ref in cast(Sequence[Any], args.get("element_ids") or [])
        )
        if info.effect == "write" and tool != "revit_open_model" and not declined:
            self._bump(str(args.get("model")))
        # The Revit composed read is the real async reader over the stand HostCall; the rest stay sync handlers.
        if tool == "revit_read_model_state":
            envelope = await self._revit_read(dict(args), op_id)
        else:
            envelope = handlers[tool](dict(args), op_id)
        if envelope.ok and info.effect == "write":
            self._succeeded.add(op_id)
        return envelope

    def _etabs_read(self, args: Mapping[str, JsonValue], op_id: str) -> Envelope:
        del op_id
        key = str(args["model"])
        summary: dict[str, JsonValue] = {}
        for name, kind in ETABS_PARTS:
            part = self._save_result(
                "etabs-mcp/etabs_read_model_state", kind, cast(Mapping[str, JsonValue], self._etabs[name]), key, {}
            )
            assert isinstance(part, SuccessEnvelope), part
            summary[name] = part.result_id
        return self._save_result(
            "etabs-mcp/etabs_read_model_state", "harness.run_output/1", {"value": {}}, key, summary
        )

    def _revit_open(self, args: Mapping[str, JsonValue], op_id: str) -> Envelope:
        del op_id
        return self._save_result(
            "sasaah-revit-mcp/revit_open_model",
            "harness.run_output/1",
            {"value": {"path": args.get("path")}},
            str(args["model"]),
            {},
        )

    @staticmethod
    def _mcp(body: Mapping[str, JsonValue]) -> dict[str, Any]:
        """One stand host reply in the dumped MCP result shape the merged reader parses."""
        return {"content": [{"type": "text", "text": json.dumps(dict(body))}], "isError": False}

    @staticmethod
    def _length_rows(parameters: Mapping[str, float]) -> list[dict[str, Any]]:
        """Host parameter rows for the stand type roles: raw feet, converted back to millimetres by the reader."""
        return [
            {
                "name": role,
                "rawValue": value * _FT_PER_MM,
                "displayValue": f"{value} mm",
                "specId": _LENGTH_SPEC,
                "builtInParameter": role.upper(),
                "storageType": "Double",
                "isReadOnly": False,
            }
            for role, value in sorted(parameters.items())
        ]

    async def _revit_host_call(self, tool: str, arguments: dict[str, Any], effect: Any) -> dict[str, Any]:
        """The stand `HostCall` of the real composed read: reader tools answered from the synthetic state."""
        del effect
        types = {row["type_id"]: row for row in self._types}
        elements = sorted(self._elements, key=lambda item: item["unique_id"])
        element_ids = {int(item) for item in cast(list[Any], arguments.get("elementIds") or [])}
        type_ids = {int(item) for item in cast(list[Any], arguments.get("typeIds") or [])}
        rotation: dict[str, JsonValue] = {
            "name": "rotation",
            "rawValue": 0.0,
            "displayValue": "0",
            "specId": "",
            "builtInParameter": "STRUCTURAL_BEND_DIR_ANGLE",
            "storageType": "Double",
            "isReadOnly": False,
        }
        handlers: dict[str, Callable[[], dict[str, Any]]] = {
            "revit_get_model_metadata": lambda: {
                "path": REVIT_NAME,
                "title": "revit-synthetic",
                "is_workshared": False,
                "revit_version": "2026",
            },
            "revit_list_levels": lambda: {"levels": [{"element_id": 100, "name": "Level 1", "elevation_mm": 0.0}]},
            "revit_list_grids": lambda: {"grids": []},
            "revit_list_elements": lambda: {
                "items": [
                    {"element_id": row["element_id"]}
                    for row in elements
                    if arguments.get("category") == "OST_StructuralColumns"
                ]
            },
            "revit_get_element_details": lambda: {
                "items": [
                    {
                        "element_id": row["element_id"],
                        "unique_id": row["unique_id"],
                        "category": "OST_StructuralColumns",
                        "family": FAMILY,
                        "type_id": row["type_id"],
                        "type_name": types[row["type_id"]]["name"],
                        "level_id": 100,
                        "level_name": "Level 1",
                        "location_kind": "curve",
                        "i": row["i"],
                        "j": row["j"],
                    }
                    for row in elements
                    if row["element_id"] in element_ids
                ]
            },
            "revit_get_element_parameters": lambda: {
                "items": [
                    {"id": row["element_id"], "parameters": [rotation]}
                    for row in elements
                    if row["element_id"] in element_ids
                ]
            },
            "revit_get_type_parameters": lambda: {
                "items": [
                    {"id": row["type_id"], "parameters": self._length_rows(row["parameters"])}
                    for row in sorted(self._types, key=lambda item: item["type_id"])
                    if row["type_id"] in type_ids
                ]
            },
            "revit_list_family_types_in_family": lambda: {
                "items": [
                    {
                        "type_id": row["type_id"],
                        "family": row["family"],
                        "name": row["name"],
                        "instance_ids": sorted(
                            el["element_id"] for el in self._elements if el["type_id"] == row["type_id"]
                        ),
                        "parameters": self._length_rows(row["parameters"]),
                    }
                    for row in sorted(self._types, key=lambda item: item["type_id"])
                    if row["family"] == arguments.get("family_name")
                ]
            },
            "revit_list_worksets": lambda: {"items": []},
            "revit_connection_status": lambda: {"catalog_version": "synthetic", "ping_status": "ok"},
        }
        return self._mcp(handlers[tool]())

    async def _revit_read(self, args: Mapping[str, JsonValue], op_id: str) -> Envelope:
        """The real composed read over the stand `HostCall`, stored as its own results like the port stores them."""
        del op_id
        key = str(args["model"])
        parts = await read_model_state(
            self._revit_host_call, bound_path=Path(REVIT_NAME), role_map=load_role_map(_ROLE_MAP)
        )
        summary: dict[str, JsonValue] = {}
        for part_key, kind, payload in parts:
            stored = self._save_result("sasaah-revit-mcp/revit_read_model_state", kind, payload, key, {})
            assert isinstance(stored, SuccessEnvelope), stored
            summary[part_key] = stored.result_id
        return self._save_result(
            "sasaah-revit-mcp/revit_read_model_state", "harness.run_output/1", {"value": {}}, key, summary
        )

    def _write_result(
        self, tool: str, op_id: str, args: Mapping[str, JsonValue], targets: Sequence[Mapping[str, JsonValue]]
    ) -> Envelope:
        payload: dict[str, JsonValue] = {
            "tool": tool,
            "op_id": op_id,
            "targets": [dict(target) for target in targets],
            "reply_summary": f"{tool} ok",
        }
        return self._save_result(
            f"sasaah-revit-mcp/{tool}", "harness.revit_write_result/1", payload, str(args["model"]), {}
        )

    def _duplicate(self, args: Mapping[str, JsonValue], op_id: str) -> Envelope:
        source_id = int(self._value(args.get("source_type_id")))
        source = next(row for row in self._types if row["type_id"] == source_id)
        name = str(args["new_type_name"])
        new_id = self._next_type_id
        self._next_type_id += 1
        self._types.append(
            {"type_id": new_id, "family": source["family"], "name": name, "parameters": dict(source["parameters"])}
        )
        return self._write_result("revit_duplicate_family_type", op_id, args, [{"type_id": new_id}])

    def _change(self, args: Mapping[str, JsonValue], op_id: str) -> Envelope:
        rows = [self._value(ref) for ref in cast(Sequence[Any], args.get("element_ids") or [])]
        type_id = int(self._value(args.get("type_id")))
        if any(str(row["unique_id"]) in self._decline for row in rows):
            return make_failure(ContractError(ErrorCode.CONFIRMATION_REQUIRED, "the Revit dialog was declined"))
        target = next(row for row in self._types if row["type_id"] == type_id)
        targets: list[dict[str, Any]] = []
        for row in rows:
            targets.append({"unique_id": row["unique_id"], "element_id": row["element_id"], "type_id": type_id})
            if str(row["unique_id"]) in self._noop:
                continue
            element = next(item for item in self._elements if item["unique_id"] == row["unique_id"])
            element["type_id"], element["type_name"] = type_id, target["name"]
        return self._write_result("revit_change_element_type", op_id, args, targets)

    def _set_type(self, args: Mapping[str, JsonValue], op_id: str) -> Envelope:
        raw_type_ids = args.get("type_ids")
        assert isinstance(raw_type_ids, list)
        assert raw_type_ids
        type_id = int(self._value(raw_type_ids[0]))
        row = next(item for item in self._types if item["type_id"] == type_id)
        expected = sorted(int(item) for item in cast(Sequence[Any], args.get("expected_instances") or []))
        actual = sorted(el["element_id"] for el in self._elements if el["type_id"] == type_id)
        if expected != actual:
            return make_failure(
                ContractError(ErrorCode.CONFLICT, "shared type instances differ from expected_instances")
            )
        row["parameters"][str(args["parameter_name"])] = float(self._value(args.get("value_mm")))
        return self._write_result("revit_set_type_parameter_values", op_id, args, [{"type_id": type_id}])

    def supports_reconcile(self, tool: str) -> bool:
        return self._tools[tool].effect == "write"

    async def reconcile(self, tool: str, args: Mapping[str, JsonValue], op_id: str) -> Reconciliation:
        del args
        if op_id in self._succeeded:
            return Reconciliation(outcome="applied")
        return Reconciliation(outcome="not_applied", result=None) if tool else Reconciliation(outcome="not_applied")

    async def read_back(self, tool: str, args: Mapping[str, JsonValue]) -> Envelope | None:
        del tool, args
        return None

    async def preview(self, tool: str, args: Mapping[str, JsonValue]) -> Preview:
        await self.describe(tool)
        return Preview(
            items=(PreviewItem(id=tool, label=tool, refs=()),), diff_ref=None, models=(str(args.get("model") or ""),)
        )

    # HostPort
    async def preflight(self, min_builds: Mapping[str, str]) -> list[ServerCheck]:
        return [
            ServerCheck(server=s, build=b, min_build=b, fingerprint="f", expected_fingerprint="f", ok=True, reason=None)
            for s, b in sorted(min_builds.items())
        ]

    async def acquire(self, host_key: str) -> HostLease:
        if host_key in self._leases:
            raise ContractError(ErrorCode.HOST_LOCKED, "host is leased", received=host_key)
        lease = HostLease(host_key=host_key, lease_id=self._ids.new_ulid())
        self._leases[host_key] = lease
        return lease

    async def release(self, lease: HostLease) -> None:
        self._leases.pop(lease.host_key, None)

    def session_epoch(self, host_key: str) -> int:
        return self._epochs.get(host_key, 0)

    async def locate(self, model_key: str) -> HostInstance | None:
        state = self._states.get(model_key)
        if state is None or not state.loaded:
            return None
        iid = self._bound[model_key]
        return next(item for group in self._instances.values() for item in group if item.instance_id == iid)

    async def model_state(self, model_key: str, instance_id: str) -> HostModelState:
        if self._bound.get(model_key) != instance_id:
            return HostModelState(loaded=False)
        return self._states.get(self._base(model_key), HostModelState(loaded=False))

    async def check_model(self, model_key: str) -> Envelope:
        clean: dict[str, JsonValue] = {"errors": 0, "warnings": 0, "infos": 0, "clean": True}
        payload: dict[str, JsonValue] = {"summary": clean, "issues": []}
        return self._save_result("stand/check_model", "issues.model_check/1", payload, model_key, clean)

    async def save(self, model_key: str, role: str) -> SavedModel:
        state = self._state_of(model_key)
        revision = self._revisions[self._base(model_key)]
        saved = SavedModel(
            model_id=cast(Any, state.model_id),
            revision=revision,
            fingerprint=state.fingerprint or "",
            file_sha256=f"{revision:064x}",
            file_name=f"{role}-{revision}.rvt",
        )
        self.saved.append(saved)
        return saved

    async def read_units(self, model_key: str, instance_id: str) -> UnitsState:
        if self._bound.get(model_key) != instance_id or not self._state_of(model_key).loaded:
            return UnitsState(loaded=False, ok=True, present=None, expected="synthetic")
        return self._units[self._base(model_key)]

    async def working_copy(self, model_key: str, folder: Path) -> str:
        del folder
        copy_key = f"{model_key}@copy"
        self._bound[copy_key] = self._bound[model_key]
        self._states[copy_key] = self._states[model_key]
        self._units[copy_key] = self._units[model_key]
        self._revisions[copy_key] = self._revisions[model_key]
        return copy_key

    async def restore(self, model_key: str, saved: SavedModel) -> HostInstance:
        del saved
        self.restores += 1
        held = await self.locate(model_key)
        assert held is not None
        return held

    def model_files(self, model_key: str) -> tuple[Path, ...]:
        return (Path(model_key),)

    async def started_instances(self, host_key: str) -> list[HostInstance]:
        return list(self._instances.get(host_key, []))

    async def close_started(self, host_key: str, instances: Sequence[HostInstance]) -> None:
        del host_key, instances
        return None

    def element_type(self, unique_id: str) -> tuple[int, str]:
        """The stand's current (type_id, type_name) of one element, for assertions."""
        row = next(item for item in self._elements if item["unique_id"] == unique_id)
        return int(row["type_id"]), str(row["type_name"])

    def type_parameters(self, name: str) -> dict[str, float]:
        """The stand's current role parameters of the type called `name` (mm), for assertions."""
        row = next(item for item in self._types if item["name"] == name)
        return {role: float(value) for role, value in row["parameters"].items()}

    def tool_names(self) -> list[str]:
        """The tool names the run called, in order."""
        return [call.tool for call in self.ledger]


@dataclass
class Stand:
    """One test's workspace, store, scripted engineer and stand host."""

    workspace: Workspace
    store: ResultStore
    clock: FixedClock
    ids: SeededIdSource
    host: RevitStandHost
    basis_ref: str
    run_id: str
    etabs_file_ref: str
    revit_file_ref: str
    design_record_ref: str
    approvals: FakeApprovalPort = field(default_factory=FakeApprovalPort)
    inputs: FakeInputPort = field(default_factory=FakeInputPort)
    decisions: list[str] = field(default_factory=list)
    reject_items: tuple[str, ...] = ()
    labels: list[LabelStore] = field(default_factory=list)

    @property
    def run_dir(self) -> Path:
        return self.workspace.root / "runs" / self.run_id

    def engine(self) -> Engine:
        """An engine over the real calc port and decision cascade, the stand as tool and host port."""
        from eng_harness.workflows.column_design import column_revit_update

        calc = HarnessCalcPort(
            REGISTRY,
            ApprovalsFile.model_validate({"schema": 1, "approvals": [], "withdrawn": []}),
            self.store,
            CalcSettings(max_items=10_000),
            RunClass.TRIAL,
            self.clock,
            self.ids,
        )
        labels = LabelStore(self.workspace.root.parent, DecisionSettings(), self.clock, self.ids)
        self.labels.append(labels)
        cascade = Cascade(
            discover(),
            DecisionSettings(),
            labels,
            clock=self.clock,
            monotonic=lambda: 0.0,
            rule_guard=rule_guard,
            max_concurrent_decisions=EngineSettings().max_concurrent_decisions,
        )
        ports = EnginePorts(
            tool=self.host,
            host=self.host,
            calc=calc,
            basis=StoreBasisPort(self.store),
            approvals=self.approvals,
            inputs=self.inputs,
            decision=cascade,
        )
        return Engine(
            self.workspace, Registry((column_revit_update,)), ports, self.store, EngineSettings(), self.clock, self.ids
        )

    def request(self, *, mode: PermissionMode = PermissionMode.APPROVE_EACH_WRITE) -> RunRequest:
        return RunRequest(
            workflow="column_revit_update",
            input={
                "etabs_model": {"$ref": self.etabs_file_ref},
                "revit_model": {"$ref": self.revit_file_ref},
                "design_record": {"$ref": self.design_record_ref},
            },
            basis_ref=self.basis_ref,
            run_class=RunClass.TRIAL,
            mode=mode,
            run_id=self.run_id,
        )

    def shown(self, request_id: str) -> InputRequest | ApprovalRequest:
        found: list[InputRequest | ApprovalRequest] = [
            r for r in self.approvals.presented if r.request_id == request_id
        ]
        found += [r for r in self.inputs.presented if r.request_id == request_id]
        assert found, request_id
        return found[-1]

    def choose(self, request: InputRequest, option: str) -> InputAnswer:
        props: dict[str, Any] = cast(dict[str, Any], request.fields_schema["properties"])
        choices = {name: option for name, prop in props.items() if "enum" in prop and option in prop["enum"]}
        assert choices, (option, props)
        return InputAnswer(
            request_id=request.request_id, shown_sha256=request.fields_schema_sha256, choices=choices, by=BY
        )

    def answer_approval(self, request: ApprovalRequest) -> ApprovalAnswer:
        """Approve everything, except `reject_items` of the change-set approval (with reasons)."""
        rejected = self.reject_items if request.title.startswith("Revit column update") else ()
        return ApprovalAnswer(
            request_id=request.request_id,
            shown_sha256=request.shown_sha256,
            decision="approve",
            rejected_items=rejected,
            item_reasons=dict.fromkeys(rejected, "rejected by the test engineer"),
            by=BY,
        )

    def play(self) -> RunOutcome:
        """Start the run in `approve_each_write` and answer every pause until it ends."""

        async def body() -> RunOutcome:
            engine = self.engine()
            outcome = await engine.start(self.request())
            for _ in range(60):
                if outcome.status is not RunStatus.PAUSED:
                    break
                [pending] = outcome.pending
                shown = self.shown(pending)
                if isinstance(shown, ApprovalRequest):
                    self.approvals.script(shown.request_id, self.answer_approval(shown))
                else:
                    assert self.decisions, shown
                    self.inputs.script(shown.request_id, self.choose(shown, self.decisions.pop(0)))
                outcome = await engine.resume(outcome.run_id)
            assert outcome.status is not RunStatus.PAUSED, f"pause budget exceeded: {outcome}"
            return outcome

        try:
            return asyncio.run(body())
        finally:
            for store in self.labels:
                store.close()
            self.labels.clear()

    def events(self) -> list[Event]:
        reader = JournalReader(self.run_dir)
        try:
            return reader.events()
        finally:
            reader.close()

    def steps(self, kind: str | None = None) -> list[ev.StepStarted]:
        return [
            e.payload for e in self.events() if isinstance(e.payload, ev.StepStarted) and kind in (None, e.payload.kind)
        ]


def _field(value: JsonValue, unit: str | None) -> dict[str, JsonValue]:
    return {"value": value, "unit": unit, "source": SOURCE, "confirmed": True, "citation": None}


def build_stand(
    root: Path,
    *,
    unmatched: bool = False,
    altered_fingerprint: bool = False,
    decline_changes: frozenset[str] = frozenset(),
    noop_changes: frozenset[str] = frozenset(),
) -> Stand:
    """A stand with the synthetic scenario seeded (values synthetic, labelled synthetic in every payload name)."""
    root.mkdir(parents=True, exist_ok=True)
    clock = FixedClock(1_700_000_000_000, 1)
    ids = SeededIdSource(b"b292-" + root.name.encode(), clock)
    workspace = Workspace(root=root / "workspace", classification=LocationClass.LOCAL)
    store = ResultStore(workspace, HARNESS_KINDS, ids, clock)
    producer = Provenance(tool="test/revit-update", tool_version="1", inputs={}, started_at=clock.now(), duration_ms=0)
    parts = etabs_parts(unmatched=unmatched)
    host = RevitStandHost(
        store,
        clock,
        ids,
        etabs=parts,
        decline_changes=decline_changes,
        noop_changes=noop_changes,
        ambiguous=unmatched,
    )
    etabs_state = host.add_model(ETABS_NAME, "etabs")
    host.add_model(REVIT_NAME, "revit")
    host_info = HostInfo(program="etabs", version="", model_id=cast(Any, etabs_state.model_id), model_revision=0)
    part_producer = producer.model_copy(update={"host": host_info})
    part_refs: dict[str, Ref] = {}
    for name, kind in ETABS_PARTS:
        record = store.put(kind, cast(dict[str, JsonValue], parts[name]), part_producer)
        part_refs[name] = Ref.model_validate({"$ref": record.result_id})
    calc = HarnessCalcPort(
        REGISTRY,
        ApprovalsFile.model_validate({"schema": 1, "approvals": [], "withdrawn": []}),
        store,
        CalcSettings(max_items=10_000),
        RunClass.TRIAL,
        clock,
        ids,
    )
    design_parts = {name: ref for name, ref in part_refs.items() if name != "grids"}  # as column_design records them
    sealed = calc.run("harness.model_fingerprint", {name: {"$ref": ref.ref} for name, ref in design_parts.items()})
    assert sealed.ok
    fingerprint = str(store.payload(sealed.result_id)["fingerprint"])
    if altered_fingerprint:
        fingerprint = "fp1:" + "0" * 64
    fields: dict[str, JsonValue] = {path: _field(value, unit) for path, (value, unit) in BASIS_VALUES.items()}
    basis_id = store.put("basis.design_basis/1", {"template": None, "fields": fields}, producer).result_id
    etabs_file = store.put(
        "harness.file_input/1", {"name": ETABS_NAME, "sha256": "a" * 64, "size_bytes": 1}, producer
    ).result_id
    revit_file = store.put(
        "harness.file_input/1", {"name": REVIT_NAME, "sha256": "b" * 64, "size_bytes": 1}, producer
    ).result_id
    sealed_record = calc.run(
        "harness.column_design_record",
        {
            "revision": "synthetic-revision-1",
            "fingerprint": fingerprint,
            "file_sha256": "c" * 64,
            "changed": [{"frame_id": "F1", "from_section": "C300x300", "to_section": "C500x500"}],
            "selection": part_refs["frames"].ref,
            "review": basis_id,
        },
    )
    assert sealed_record.ok
    design_record_id = sealed_record.result_id
    return Stand(
        workspace=workspace,
        store=store,
        clock=clock,
        ids=ids,
        host=host,
        basis_ref=basis_id,
        run_id=f"run_{ids.new_ulid()}",
        etabs_file_ref=etabs_file,
        revit_file_ref=revit_file,
        design_record_ref=design_record_id,
    )
