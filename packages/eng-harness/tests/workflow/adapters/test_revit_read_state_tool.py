"""`revit_read_model_state`, the adapter-local composed read of the Revit tool port (plan 0013 T13 R3, R8).

The port is built directly over a canned caller and a stub host, so the composed read (the merged state
reader over the caller) runs without a server process on any platform; the reader against the synthetic
fake server is covered by `test_revit_state.py`, and the workflow over the stand by the column tests. The
composed read stores exactly the parts `column_revit_update` reads from the summary, each as its own
result with its kind, and a read failure passes through unchanged.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.envelope import FailureEnvelope, HostInfo, SuccessEnvelope
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.store import LocationClass, ResultStore, Workspace
from mcp import types

from eng_harness._kinds import HARNESS_KINDS
from eng_harness.adapters._args import HostTarget
from eng_harness.adapters._descriptors import ToolDescriptor
from eng_harness.adapters._toolport import Binding
from eng_harness.adapters.revit import revit_allowlist, revit_tool_allowlist
from eng_harness.adapters.revit._checks import WrittenItems
from eng_harness.adapters.revit._toolport import RevitToolPort
from eng_harness.errors import ToolFailed
from eng_harness.ports import ServerCheck
from eng_harness.servers import CallEffect, ServersConfig
from eng_harness.servers._config import ServerConfig

from . import _revit_edit_helpers as helpers

_TOOL = "revit_read_model_state"
_PARTS = {"structure": "harness.revit_structure/1", "frames": "model.frame_placements/1"}
_LENGTH_SPEC = "autodesk.spec.aec:length-2.0.0"


def _dump(body: dict[str, Any]) -> types.CallToolResult:
    """A success `CallToolResult` carrying one host reply body as its single JSON text."""
    return types.CallToolResult(content=[types.TextContent(type="text", text=json.dumps(body))])


def _length_row(name: str, raw_ft: float) -> dict[str, Any]:
    return {
        "name": name,
        "rawValue": raw_ft,
        "displayValue": f"{raw_ft} ft",
        "specId": _LENGTH_SPEC,
        "builtInParameter": name.upper(),
        "storageType": "Double",
        "isReadOnly": False,
    }


def _rotation_row() -> dict[str, Any]:
    return {
        "name": "rotation",
        "rawValue": 0.0,
        "displayValue": "0",
        "specId": "",
        "builtInParameter": "STRUCTURAL_BEND_DIR_ANGLE",
        "storageType": "Double",
        "isReadOnly": False,
    }


class _Caller:
    """Canned host caller: the reader's tools answered for one complete column, or a scripted failure."""

    def __init__(self, *, fail_tool: str | None = None) -> None:
        self.fail_tool = fail_tool
        self.sent: list[tuple[str, dict[str, Any]]] = []

    async def call(
        self, server: str, role: str, tool: str, arguments: Mapping[str, Any], effect: CallEffect
    ) -> types.CallToolResult:
        assert (server, effect) == ("revit", CallEffect.READ)
        assert role == "read"
        self.sent.append((tool, dict(arguments)))
        if tool == self.fail_tool:
            raise ToolFailed(
                ContractError(
                    ErrorCode.HOST_ERROR,
                    "synthetic read failure",
                    retryable=False,
                    host_code="UNEXPECTED_REPLY",
                    host_method=tool,
                    field="items",
                ).detail
            )
        if tool == "revit_get_model_metadata":
            return _dump(
                {
                    "path": str(helpers.BOUND),
                    "title": "state",
                    "is_workshared": False,
                    "revit_version": "2026",
                }
            )
        if tool == "revit_list_levels":
            return _dump({"levels": [{"element_id": 100, "name": "Level 1", "elevation_mm": 0.0}]})
        if tool == "revit_list_grids":
            return _dump({"grids": []})
        if tool == "revit_list_elements":
            items = [{"element_id": 3001}] if arguments.get("category") == "OST_StructuralColumns" else []
            return _dump({"items": items})
        if tool == "revit_get_element_details":
            return _dump(
                {
                    "items": [
                        {
                            "element_id": 3001,
                            "unique_id": "col-3001",
                            "category": "OST_StructuralColumns",
                            "family": helpers.FAMILY,
                            "type_id": 2001,
                            "type_name": "C300x300",
                            "level_id": 100,
                            "level_name": "Level 1",
                            "location_kind": "curve",
                            "i": {"x_mm": 0.0, "y_mm": 0.0, "z_mm": 0.0},
                            "j": {"x_mm": 0.0, "y_mm": 0.0, "z_mm": 3000.0},
                        }
                    ]
                }
            )
        if tool == "revit_get_element_parameters":
            return _dump({"items": [{"id": 3001, "parameters": [_rotation_row()]}]})
        if tool == "revit_get_type_parameters":
            return _dump({"items": [{"id": 2001, "parameters": [_length_row("b", 1.0), _length_row("h", 1.0)]}]})
        if tool == "revit_list_family_types_in_family":
            return _dump(
                {
                    "items": [
                        {
                            "type_id": 2001,
                            "family": helpers.FAMILY,
                            "name": "C300x300",
                            "instance_ids": [3001],
                            "parameters": [_length_row("b", 1.0), _length_row("h", 1.0)],
                        }
                    ]
                }
            )
        if tool == "revit_list_worksets":
            return _dump({"items": []})
        if tool == "revit_connection_status":
            return _dump({"catalog_version": "test-catalog", "ping_status": "ok"})
        raise AssertionError(f"unexpected host tool {tool}")  # pragma: no cover


class _Host:
    """Stub binder and file book of the bound synthetic document (no server process)."""

    def __init__(self, clock: FixedClock) -> None:
        self._clock = clock
        self.host = HostInfo(
            program="revit", version="2026", model_id="mdl_00000000000000000000000000", model_revision=0
        )

    async def binding(self, host_key: str, model: str | None, descriptor: ToolDescriptor) -> Binding:
        assert (host_key, descriptor.name) == ("revit", _TOOL)
        return Binding(target=HostTarget(product="revit", pid=4242), host=self.host)

    def revision(self, model_id: str) -> int | None:
        return 0

    def model_files(self, model_key: str) -> tuple[Path, ...]:
        return (helpers.BOUND,)

    def session_epoch(self, host_key: str) -> int:
        return 0


def _config(tmp_path: Path) -> ServersConfig:
    wrapper = tmp_path / "sasaah-revit-mcp"
    wrapper.write_bytes(b"synthetic wrapper")
    addin = tmp_path / "addin.dll"
    addin.write_bytes(b"revit-addin-bytes")
    section = ServerConfig.model_validate(
        {
            "adapter": "sasaah-revit-mcp",
            "command": str(wrapper),
            "pipe_name": helpers.PIPE,
            "client_grace_s": 5,
            "host_key": "revit",
            "parameters": {
                helpers.FAMILY: {
                    "section_b": {"name": "b", "status": "candidate"},
                    "section_h": {"name": "h", "status": "candidate"},
                    "rotation": {"name": "rotation", "status": "candidate"},
                }
            },
            "build": {
                "sasaah_commit": revit_allowlist().sasaah_commit,
                "exe_sha256": hashlib.sha256(wrapper.read_bytes()).hexdigest(),
                "addin_paths": [str(addin)],
                "addin_sha256": [hashlib.sha256(addin.read_bytes()).hexdigest()],
            },
            "roles": {
                "read": {"classes": ["session", "call"], "call_timeout_s": 10},
                "write": {"classes": ["attended"], "call_timeout_s": 90},
            },
        }
    )
    return ServersConfig(servers={"revit": section})


def _port(tmp_path: Path, caller: _Caller) -> tuple[RevitToolPort, ResultStore]:
    clock = FixedClock(1_700_000_000_000, 1)
    ids = SeededIdSource(b"revit-read-state-tool", clock)
    run_dir = tmp_path / "run"
    run_dir.mkdir(parents=True, exist_ok=True)
    store: ResultStore = ResultStore(
        Workspace(root=tmp_path / "ws", classification=LocationClass.LOCAL), HARNESS_KINDS, ids, clock
    )
    check = ServerCheck(
        server="revit", build="synthetic", min_build="", fingerprint="f", expected_fingerprint="f", ok=True, reason=None
    )
    port = RevitToolPort(
        config=_config(tmp_path),
        allowlist=revit_allowlist(),  # the packaged file: the local tool arrives beside it, in the port
        server="revit",
        caller=caller,
        host=_Host(clock),
        store=store,
        run_dir=run_dir,
        clock=clock,
        ids=ids,
        check=check,
        written=WrittenItems(),
        tolerance=lambda: 0.001,
    )
    return port, store


def test_local_tool_beside_the_allowlist_file() -> None:
    """Not in the server's tool list, so not in the allowlist file; the port's allowlist adds it beside them."""
    assert _TOOL not in {tool.name for tool in revit_allowlist().tools}
    assert _TOOL in {tool.name for tool in revit_tool_allowlist().tools}
    descriptor = revit_tool_allowlist().descriptor(_TOOL)
    assert (descriptor.effect, descriptor.action, descriptor.args_model) == ("read", "plain", "ModelArgs")


def test_composed_read_stores_the_parts_with_their_kinds(tmp_path: Path) -> None:
    """R3, R8: the summary maps each part `column_revit_update` reads to its stored reference and kind."""

    async def scenario() -> None:
        caller = _Caller()
        port, store = _port(tmp_path, caller)
        info = await port.describe(_TOOL)
        assert (info.effect, info.action, info.host_key, info.model_param) == ("read", "plain", "revit", "model")
        assert info.attended is False
        assert port.supports_reconcile(_TOOL) is False
        answer = await port.call(_TOOL, {"model": "m@copy"}, op_id="op-read-1", model="m@copy")
        assert isinstance(answer, SuccessEnvelope), answer
        assert answer.kind == "harness.run_output/1"
        assert answer.provenance.tool == "sasaah-revit-mcp/revit_read_model_state"
        assert set(answer.summary) == set(_PARTS)
        for key, kind in _PARTS.items():
            ref = answer.summary[key]
            assert isinstance(ref, str)
            assert store.get(ref).kind == kind, key
        structure: Any = store.payload(str(answer.summary["structure"]))
        assert [row["unique_id"] for row in structure["elements"]] == ["col-3001"]
        assert structure["types"][0]["parameters"]["section_b"]["value"] == pytest.approx(304.8)
        frames: Any = store.payload(str(answer.summary["frames"]))
        assert [(row["id"], row["kind"], row["section"]) for row in frames["frames"]] == [
            ("col-3001", "column", f"{helpers.FAMILY}: C300x300")
        ]
        sent_tools = {tool for tool, _arguments in caller.sent}
        assert _TOOL not in sent_tools  # the composed read sends only allowlisted host reads
        assert {"revit_get_model_metadata", "revit_list_elements", "revit_get_element_details"} <= sent_tools

    anyio.run(scenario)


def test_read_failure_passes_through_unchanged(tmp_path: Path) -> None:
    """A host read failure is the failure envelope itself: same code, message and host fields, nothing stored."""

    async def scenario() -> None:
        caller = _Caller(fail_tool="revit_list_levels")
        port, _store = _port(tmp_path, caller)
        answer = await port.call(_TOOL, {"model": "m@copy"}, op_id="op-read-2", model="m@copy")
        assert isinstance(answer, FailureEnvelope), answer
        assert answer.error.code is ErrorCode.HOST_ERROR
        assert answer.error.message == "synthetic read failure"
        assert answer.error.host_code == "UNEXPECTED_REPLY"
        assert answer.error.host_method == "revit_list_levels"
        assert answer.error.field == "items"
        assert answer.error.retryable is False

    anyio.run(scenario)


def test_arguments_are_checked(tmp_path: Path) -> None:
    """The composed read takes only `model`; an unknown argument is refused before any host call."""

    async def scenario() -> None:
        caller = _Caller()
        port, _store = _port(tmp_path, caller)
        answer = await port.call(_TOOL, {"model": "m@copy", "limit": 5}, op_id="op-read-3", model="m@copy")
        assert isinstance(answer, FailureEnvelope), answer
        assert answer.error.code is ErrorCode.INVALID_ARGUMENT
        assert caller.sent == []

    anyio.run(scenario)
