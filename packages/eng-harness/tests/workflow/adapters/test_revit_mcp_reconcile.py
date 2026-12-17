"""Revit-MCP reconciliation against the synthetic fake (plan 0019 T10; AC18, section 4.10).

The fake under `tests/fakes/revit_mcp/` is driven over stdio JSON-RPC (the pattern of
`test_revit_mcp_readback.py`) with the after-apply fault armed by environment for the tool under
test: the write is applied and journaled, then a `TIMEOUT_UNKNOWN_OUTCOME` failure answers instead
of the reply. The reconciler must call `revit_reconcile_operation` first, then verify by reading
against the recorded pre-image. A lost write through `send_edit` plus reconciliation is the
adapter-level shape the tool port settles with in T11.
"""

from __future__ import annotations

import asyncio
import functools
import json
import os
import sys
from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.params import ParamModel, eng_param
from pydantic import Field

from eng_harness.adapters._args import HostTarget
from eng_harness.adapters._descriptors import ToolDescriptor
from eng_harness.adapters._ledger import WriteLedger
from eng_harness.adapters._toolport import Binding, LostWrite
from eng_harness.adapters.revit._edits_mcp import send_edit
from eng_harness.adapters.revit._errors_mcp import RevitMcpErrorMapper, write_certainty
from eng_harness.adapters.revit._reconcile_mcp import RevitMcpReconciler
from eng_harness.servers import CallEffect

_FAKE = Path(__file__).resolve().parents[2] / "fakes" / "revit_mcp" / "server.py"
_MODEL_ID = "mdl_fake0001"
_TARGET = HostTarget(product="Revit", pid=4242)
_FAMILY = "Concrete-Rectangular-Column"
_TOLERANCE = 0.01  # the frozen checks.readback_relative_tolerance_ratio value of these tests


class Rpc:
    """Newline-delimited JSON-RPC over the fake's stdio, driven from a private event loop."""

    def __init__(self, *, timeout_after_apply: str = "", timeout_no_effect: str = "") -> None:
        self.loop = asyncio.new_event_loop()
        env = dict(os.environ)
        if timeout_after_apply:
            env["FAKE_REVIT_TIMEOUT_AFTER_APPLY"] = timeout_after_apply
        if timeout_no_effect:
            env["FAKE_REVIT_TIMEOUT_NO_EFFECT"] = timeout_no_effect
        self.proc = self.loop.run_until_complete(
            asyncio.create_subprocess_exec(
                sys.executable,
                str(_FAKE),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                limit=2**20,
                env=env,
            )
        )
        self._id = 0
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.request(
            "initialize",
            {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}},
        )
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def send(self, message: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write((json.dumps(message) + "\n").encode())
        self.loop.run_until_complete(self.proc.stdin.drain())

    def readline(self) -> str:
        assert self.proc.stdout is not None
        return self.loop.run_until_complete(asyncio.wait_for(self.proc.stdout.readline(), 30)).decode()

    def wait(self) -> int:
        return self.loop.run_until_complete(asyncio.wait_for(self.proc.wait(), 10))

    def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self._id += 1
        self.send({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params})
        line = self.readline()
        assert line, "the fake closed its output"
        reply = json.loads(line)
        assert reply["id"] == self._id
        result = reply["result"]
        assert isinstance(result, dict)
        return result

    def call(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((tool, dict(arguments)))
        result = self.request("tools/call", {"name": tool, "arguments": arguments})
        return {
            "content": result["content"],
            "structuredContent": result["structuredContent"],
            "isError": bool(result.get("isError")),
        }

    def close(self) -> None:
        assert self.proc.stdin is not None
        if not self.proc.stdin.is_closing():
            self.proc.stdin.close()
        self.wait()
        self.loop.close()


def _prior() -> dict[str, Any]:
    return {
        "elements": [
            {
                "unique_id": "uid-test-col1",
                "element_id": 2000001,
                "type_id": 300001,
                "parameters": [
                    {"key": "b", "name": "b", "storage": "double", "value": 400.0, "unit": "mm"},
                    {
                        "key": "Cross-Section Rotation",
                        "name": "Cross-Section Rotation",
                        "storage": "double",
                        "value": 0.0,
                        "unit": "deg",
                    },
                ],
            }
        ],
        "types": [
            {
                "type_id": 300001,
                "unique_id": "type-col-400",
                "family": _FAMILY,
                "name": "400x400",
                "instance_ids": [2000001],
                "parameters": [
                    {"key": "b", "name": "b", "storage": "double", "value": 400.0, "unit": "mm"},
                ],
            },
            {
                "type_id": 300005,
                "unique_id": "type-col-round",
                "family": "Concrete-Circular-Column",
                "name": "D350",
                "instance_ids": [],
                "parameters": [],
            },
        ],
    }


def _host_call(rpc: Rpc) -> Any:
    async def call(tool: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
        del effect
        return await anyio.to_thread.run_sync(functools.partial(rpc.call, tool, arguments))

    return call


def _host_read(rpc: Rpc, *, fail_reconcile: bool = False) -> Any:
    """The reconciler's `HostRead`: parsed reply bodies, failures mapped through the T4 mapper."""

    async def read(tool: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
        if fail_reconcile and tool == "revit_reconcile_operation":
            raise ContractError(ErrorCode.TIMEOUT_UNKNOWN_OUTCOME, "reconcile timed out", retryable=False)
        result = await anyio.to_thread.run_sync(functools.partial(rpc.call, tool, arguments))
        body = result["structuredContent"]
        if isinstance(body, dict) and body.get("ok") is False:
            error = body["error"]
            detail = RevitMcpErrorMapper(_ids()).map(_error_reply(error), effect=CallEffect.READ, tool=tool, op_id="")
            raise ContractError(detail.code, detail.message, retryable=detail.retryable, op_id=detail.op_id)
        assert isinstance(body, dict)
        return {str(key): value for key, value in body.items()}

    return read


def _ids() -> Any:
    from eng_contract.ids import FixedClock, SeededIdSource

    return SeededIdSource(b"revit-mcp-reconcile", FixedClock(1_700_000_000_000, 1))


def _error_reply(error: dict[str, Any]) -> Any:
    from eng_harness.adapters._errors import ErrorReply

    return ErrorReply(
        code=error.get("code") if isinstance(error.get("code"), str) else None,
        message=str(error.get("message") or "failed"),
        data={key: value for key, value in error.items() if key not in ("code", "message")},
    )


class _Model(ParamModel):
    """The canonical write shape the reconciler reads its requested state from (direct path)."""

    model: str = "m"
    type_id: int | None = None
    type_unique_id: str | None = None
    element_ids: list[Any] = Field(default_factory=list)
    expected_instances: list[int] = Field(default_factory=list)
    parameter_name: str | None = None
    value_mm: float | None = eng_param(default=None, unit="mm", ref_capable=True)
    value: Any = None
    unit: str | None = None
    family: str | None = None
    new_type_name: str | None = None
    path: str | None = None


_READBACKS = {
    "revit_create_family_type": "revit_list_family_types",
    "revit_set_family_type_parameters": "revit_get_type_parameters",
    "revit_set_element_parameters": "revit_get_element_parameters",
    "revit_set_element_type": "revit_get_elements",
    "revit_open_document": "revit_get_model_status",
    "revit_save_document": "revit_get_model_status",
    "revit_save_document_as": "revit_get_model_status",
}


def _descriptor(tool: str) -> ToolDescriptor:
    return ToolDescriptor(
        name=tool,
        kind="write",
        timeout_class="call",
        effect="write",
        action="plain",
        args_model="TestModel",
        units="none",
        confirm="never",
        readback=_READBACKS[tool],
        products=("Revit",),
    )


def _run(coro: Any) -> Any:
    return anyio.run(lambda: coro)


def _lost(tool: str, *, pre_image: Any, **fields: Any) -> LostWrite:
    return LostWrite(
        descriptor=_descriptor(tool),
        model=_Model(**fields),
        binding=Binding(target=_TARGET),
        known=pre_image is not None,
        pre_image=pre_image,
    )


async def _observe(rpc: Rpc, tool: str, **fields: Any) -> Any:
    reconciler = RevitMcpReconciler(tolerance=lambda: _TOLERANCE)
    return await reconciler.observe(_lost(tool, pre_image=None, **fields), _host_read(rpc))


def _status_revision(rpc: Rpc) -> int:
    body = rpc.call("revit_get_model_status", {})["structuredContent"]
    return int(body["data"]["model_revision"])


# One row per write tool of the section 4.10 table: (tool, edit kind or direct tool, send kwargs,
# lost-write model fields). The save-as and open rows send through the fake's file tools directly.
_CASES: list[tuple[str, str, dict[str, Any], dict[str, Any]]] = [
    (
        "revit_create_family_type",
        "create_family_type",
        {"family": _FAMILY, "name": "450x450"},
        {"family": _FAMILY, "new_type_name": "450x450"},
    ),
    (
        "revit_set_family_type_parameters",
        "set_family_type_parameters",
        {"type_id": 300001, "parameter_name": "b", "value_mm": 450.0, "expected_instances": [2000001]},
        {"type_id": 300001, "parameter_name": "b", "value_mm": 450.0},
    ),
    (
        "revit_set_element_parameters",
        "set_element_parameters",
        {"element_ids": [2000001], "parameter_name": "Cross-Section Rotation", "value": 5.0, "unit": "deg"},
        {"element_ids": [2000001], "parameter_name": "Cross-Section Rotation", "value": 5.0, "unit": "deg"},
    ),
    (
        "revit_set_element_type",
        "set_element_type",
        {"element_ids": [2000001], "type_id": 300005},
        {"element_ids": [2000001], "type_id": 300005},
    ),
]


@pytest.mark.parametrize(("tool", "kind", "kwargs", "model_fields"), _CASES, ids=[row[0] for row in _CASES])
def test_timeout_then_server_reconcile(
    tool: str, kind: str, kwargs: dict[str, Any], model_fields: dict[str, Any], tmp_path: Path
) -> None:
    """AC18: a lost reply reconciles `applied` from the server journal, verified by reading."""
    rpc = Rpc(timeout_after_apply=tool)
    try:
        pre_image = _run(_observe(rpc, tool, **model_fields))
        ledger = WriteLedger(tmp_path / "run")
        with pytest.raises(ContractError) as caught:
            _run(
                send_edit(
                    _host_call(rpc),
                    ledger,
                    _TARGET,
                    bound_model_id=_MODEL_ID,
                    kind=kind,
                    prior=_prior(),
                    op_id="op-lost-1",
                    **kwargs,
                )
            )
        assert caught.value.detail.code is ErrorCode.TIMEOUT_UNKNOWN_OUTCOME
        assert ledger.find("op-lost-1") is not None  # journaled before the send
        lost = _lost(tool, pre_image=pre_image, **model_fields)
        decision = _run(RevitMcpReconciler(tolerance=lambda: _TOLERANCE).decide(lost, _host_read(rpc), "op-lost-1"))
        assert decision.outcome == "applied", decision.evidence
        server = decision.evidence["server"]
        assert isinstance(server, dict)
        assert server["status"] == "applied"
        assert decision.evidence["read_verdict"] == "applied"
        assert decision.evidence["change_records"]
    finally:
        rpc.close()


def test_timeout_then_server_reconcile_file_tools(tmp_path: Path) -> None:
    """AC18: open and save-as reconcile by the model-status path reading (section 4.10 table)."""
    del tmp_path
    for tool, path in (
        ("revit_save_document_as", "C:\\models\\copy.rvt"),
        ("revit_open_document", "C:\\models\\opened.rvt"),
    ):
        rpc = Rpc(timeout_after_apply=tool)
        try:
            pre_image = _run(_observe(rpc, tool, path=path))
            body = rpc.call(tool, {"op_id": f"op-{tool}", "path": path})["structuredContent"]
            assert body["ok"] is False, body
            assert body["error"]["code"] == "TIMEOUT_UNKNOWN_OUTCOME", body
            lost = _lost(tool, pre_image=pre_image, path=path)
            decision = _run(
                RevitMcpReconciler(tolerance=lambda: _TOLERANCE).decide(lost, _host_read(rpc), f"op-{tool}")
            )
            assert decision.outcome == "applied", (tool, decision.evidence)
        finally:
            rpc.close()


def test_timeout_no_effect_certain(tmp_path: Path) -> None:
    """AC18: TIMEOUT_NO_EFFECT is certain not applied and is never reconciled into doubt."""
    rpc = Rpc(timeout_no_effect="revit_set_family_type_parameters")
    try:
        ledger = WriteLedger(tmp_path / "run")
        with pytest.raises(ContractError) as caught:
            _run(
                send_edit(
                    _host_call(rpc),
                    ledger,
                    _TARGET,
                    bound_model_id=_MODEL_ID,
                    kind="set_family_type_parameters",
                    prior=_prior(),
                    op_id="op-no-effect-1",
                    type_id=300001,
                    parameter_name="b",
                    value_mm=450.0,
                    expected_instances=[2000001],
                )
            )
        assert caught.value.detail.code is ErrorCode.TIMEOUT_NO_EFFECT
        assert write_certainty(caught.value.detail, effect=CallEffect.WRITE) == "not_applied"
        # Nothing was journaled under the op: the server answers not_applied/unknown_op_id.
        entry_op = "op-no-effect-1"
        assert ledger.find(entry_op) is not None  # journaled locally before the send, as the rule requires
        body = rpc.call("revit_reconcile_operation", {"op_id": entry_op})["structuredContent"]
        assert body["data"]["status"] == "not_applied"
        assert body["data"]["reason"] == "unknown_op_id"
        # The stored value is unchanged.
        params = rpc.call("revit_get_type_parameters", {"type": {"unique_id": "type-col-400"}})["structuredContent"]
        assert params["data"]["parameters"][0]["value"] == 400.0
    finally:
        rpc.close()


def test_idempotent_retry_applied(tmp_path: Path) -> None:
    """AC18: retrying an idempotent setter under its op_id replays; reconcile answers applied."""
    rpc = Rpc(timeout_after_apply="revit_set_family_type_parameters")
    try:
        ledger = WriteLedger(tmp_path / "run")
        kwargs: dict[str, Any] = {
            "type_id": 300001,
            "parameter_name": "b",
            "value_mm": 450.0,
            "expected_instances": [2000001],
        }
        pre_image = _run(
            _observe(rpc, "revit_set_family_type_parameters", type_id=300001, parameter_name="b", value_mm=450.0)
        )
        with pytest.raises(ContractError) as caught:
            _run(
                send_edit(
                    _host_call(rpc),
                    ledger,
                    _TARGET,
                    bound_model_id=_MODEL_ID,
                    kind="set_family_type_parameters",
                    prior=_prior(),
                    op_id="op-idem-1",
                    **kwargs,
                )
            )
        assert caught.value.detail.code is ErrorCode.TIMEOUT_UNKNOWN_OUTCOME
        revision_after_apply = _status_revision(rpc)
        # The retry under the same op_id and inputs replays the first reply: no second application.
        result = _run(
            send_edit(
                _host_call(rpc),
                ledger,
                _TARGET,
                bound_model_id=_MODEL_ID,
                kind="set_family_type_parameters",
                prior=_prior(),
                op_id="op-idem-1",
                **kwargs,
            )
        )
        assert result.op_id == "op-idem-1"
        assert _status_revision(rpc) == revision_after_apply
        lost = _lost(
            "revit_set_family_type_parameters",
            pre_image=pre_image,
            type_id=300001,
            parameter_name="b",
            value_mm=450.0,
        )
        decision = _run(RevitMcpReconciler(tolerance=lambda: _TOLERANCE).decide(lost, _host_read(rpc), "op-idem-1"))
        assert decision.outcome == "applied", decision.evidence
        # The same op_id with different inputs is a certain CONFLICT (never retried).
        with pytest.raises(ContractError) as conflict:
            _run(
                send_edit(
                    _host_call(rpc),
                    ledger,
                    _TARGET,
                    bound_model_id=_MODEL_ID,
                    kind="set_family_type_parameters",
                    prior=_prior(),
                    op_id="op-idem-1",
                    **{**kwargs, "value_mm": 500.0},
                )
            )
        assert conflict.value.detail.code is ErrorCode.CONFLICT
    finally:
        rpc.close()


def test_reconcile_timeout_unknown(tmp_path: Path) -> None:
    """Section 4.10: a reconciliation that times out is unknown; the engineer decides."""
    rpc = Rpc(timeout_after_apply="revit_set_family_type_parameters")
    try:
        ledger = WriteLedger(tmp_path / "run")
        pre_image = _run(
            _observe(rpc, "revit_set_family_type_parameters", type_id=300001, parameter_name="b", value_mm=450.0)
        )
        with pytest.raises(ContractError):
            _run(
                send_edit(
                    _host_call(rpc),
                    ledger,
                    _TARGET,
                    bound_model_id=_MODEL_ID,
                    kind="set_family_type_parameters",
                    prior=_prior(),
                    op_id="op-slow-rec",
                    type_id=300001,
                    parameter_name="b",
                    value_mm=450.0,
                    expected_instances=[2000001],
                )
            )
        lost = _lost(
            "revit_set_family_type_parameters",
            pre_image=pre_image,
            type_id=300001,
            parameter_name="b",
            value_mm=450.0,
        )
        decision = _run(
            RevitMcpReconciler(tolerance=lambda: _TOLERANCE).decide(
                lost, _host_read(rpc, fail_reconcile=True), "op-slow-rec"
            )
        )
        assert decision.outcome == "unknown"
        assert "timeout" in str(decision.evidence["server_reconcile"])
    finally:
        rpc.close()


def test_not_applied_when_write_never_applied(tmp_path: Path) -> None:
    """Section 4.10: a write the server never journaled reconciles `not_applied` from both answers."""
    rpc = Rpc(timeout_no_effect="revit_set_family_type_parameters")
    try:
        ledger = WriteLedger(tmp_path / "run")
        pre_image = _run(
            _observe(rpc, "revit_set_family_type_parameters", type_id=300001, parameter_name="b", value_mm=450.0)
        )
        with pytest.raises(ContractError) as caught:
            _run(
                send_edit(
                    _host_call(rpc),
                    ledger,
                    _TARGET,
                    bound_model_id=_MODEL_ID,
                    kind="set_family_type_parameters",
                    prior=_prior(),
                    op_id="op-never-1",
                    type_id=300001,
                    parameter_name="b",
                    value_mm=450.0,
                    expected_instances=[2000001],
                )
            )
        assert caught.value.detail.code is ErrorCode.TIMEOUT_NO_EFFECT
        lost = _lost(
            "revit_set_family_type_parameters",
            pre_image=pre_image,
            type_id=300001,
            parameter_name="b",
            value_mm=450.0,
        )
        decision = _run(RevitMcpReconciler(tolerance=lambda: _TOLERANCE).decide(lost, _host_read(rpc), "op-never-1"))
        assert decision.outcome == "not_applied", decision.evidence
        server = decision.evidence["server"]
        assert isinstance(server, dict)
        assert server["status"] == "not_applied"
        assert decision.evidence["read_verdict"] == "not_applied"
    finally:
        rpc.close()


def test_unknown_when_element_missing_after_set_element_type() -> None:
    """Section 4.10: an element not found by unique_id after set_element_type is `unknown`."""
    rpc = Rpc()
    try:
        lost = _lost(
            "revit_set_element_type",
            pre_image=None,
            element_ids=["uid-gone"],
            type_id=300005,
        )
        decision = _run(RevitMcpReconciler(tolerance=lambda: _TOLERANCE).decide(lost, _host_read(rpc), "op-gone-1"))
        assert decision.outcome == "unknown", decision.evidence
        assert decision.evidence["read_verdict"] == "unreadable"
    finally:
        rpc.close()


def test_save_reconciles_applied_from_server() -> None:
    """Section 4.10: a lost save defers to the server journal (the dirty flag pre/post is unchanged)."""
    rpc = Rpc(timeout_after_apply="revit_save_document")
    try:
        pre_image = _run(_observe(rpc, "revit_save_document"))
        body = rpc.call("revit_save_document", {"op_id": "op-save-1"})["structuredContent"]
        assert body["ok"] is False, body
        assert body["error"]["code"] == "TIMEOUT_UNKNOWN_OUTCOME", body
        lost = _lost("revit_save_document", pre_image=pre_image)
        decision = _run(RevitMcpReconciler(tolerance=lambda: _TOLERANCE).decide(lost, _host_read(rpc), "op-save-1"))
        assert decision.outcome == "applied", decision.evidence
        server = decision.evidence["server"]
        assert isinstance(server, dict)
        assert server["status"] == "applied"
    finally:
        rpc.close()
