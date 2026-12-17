"""Crash matrix for revit-mcp writes (plan 0019 T10; spec 0019 AC20, section 4.10).

The engine is killed at each write step, then resumed. There is no revit-mcp engine workflow rig
yet (the column workflow lands outside this adapter plan), so the matrix runs at the durable
ledger level the engine resume relies on: each step is journaled in the write ledger before its
send and its pre-image observation is kept beside the ledger; the cut step's reply is lost
through the fake's after-apply fault (the write applied and journaled server-side, the engine
never saw the reply). The engine flow is then abandoned (`kill`) and a fresh flow resumes from
the durable ledger and pre-images against the same fake process: every step is journaled, no
write is sent twice under one `op_id`, the cut step reconciles `applied` without a resend, the
remaining steps run, and an `unknown` outcome (a timed-out reconciliation) is presented to the
engineer before the resumed flow settles it.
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
from eng_harness.adapters.revit._errors_mcp import RevitMcpErrorMapper
from eng_harness.adapters.revit._reconcile_mcp import RevitMcpReconciler
from eng_harness.servers import CallEffect

_FAKE = Path(__file__).resolve().parents[1] / "fakes" / "revit_mcp" / "server.py"
_MODEL_ID = "mdl_fake0001"
_TARGET = HostTarget(product="Revit", pid=4242)
_FAMILY = "Concrete-Rectangular-Column"
_TOLERANCE = 0.01
_WRITE_TOOLS = frozenset(
    {
        "revit_create_family_type",
        "revit_set_family_type_parameters",
        "revit_set_element_parameters",
        "revit_set_element_type",
        "revit_open_document",
        "revit_save_document",
        "revit_save_document_as",
        "revit_save_document_checkpoint",
        "revit_apply_document_checkpoint",
    }
)


class Rpc:
    """Newline-delimited JSON-RPC over the fake's stdio, driven from a private event loop."""

    def __init__(self, *, timeout_after_apply: str = "") -> None:
        self.loop = asyncio.new_event_loop()
        env = dict(os.environ)
        if timeout_after_apply:
            env["FAKE_REVIT_TIMEOUT_AFTER_APPLY"] = timeout_after_apply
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

    def writes(self) -> list[tuple[str, dict[str, Any]]]:
        return [(tool, args) for tool, args in self.calls if tool in _WRITE_TOOLS]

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
                "parameters": [{"key": "b", "name": "b", "storage": "double", "value": 400.0, "unit": "mm"}],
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
    async def read(tool: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
        del effect
        if fail_reconcile and tool == "revit_reconcile_operation":
            raise ContractError(ErrorCode.TIMEOUT_UNKNOWN_OUTCOME, "reconcile timed out", retryable=False)
        result = await anyio.to_thread.run_sync(functools.partial(rpc.call, tool, arguments))
        body = result["structuredContent"]
        if isinstance(body, dict) and body.get("ok") is False:
            error = body["error"]
            from eng_contract.ids import FixedClock, SeededIdSource

            from eng_harness.adapters._errors import ErrorReply

            detail = RevitMcpErrorMapper(SeededIdSource(b"revit-resume", FixedClock(1_700_000_000_000, 1))).map(
                ErrorReply(
                    code=error.get("code") if isinstance(error.get("code"), str) else None,
                    message=str(error.get("message") or "failed"),
                    data={k: v for k, v in error.items() if k not in ("code", "message")},
                ),
                effect=CallEffect.READ,
                tool=tool,
                op_id="",
            )
            raise ContractError(detail.code, detail.message, retryable=detail.retryable, op_id=detail.op_id)
        assert isinstance(body, dict)
        return {str(key): value for key, value in body.items()}

    return read


class _Model(ParamModel):
    model: str = "m"
    type_id: int | None = None
    element_ids: list[Any] = Field(default_factory=list)
    expected_instances: list[int] = Field(default_factory=list)
    parameter_name: str | None = None
    value_mm: float | None = eng_param(default=None, unit="mm", ref_capable=True)
    value: Any = None
    unit: str | None = None
    family: str | None = None
    new_type_name: str | None = None


_READBACKS = {
    "revit_create_family_type": "revit_list_family_types",
    "revit_set_family_type_parameters": "revit_get_type_parameters",
    "revit_set_element_parameters": "revit_get_element_parameters",
    "revit_set_element_type": "revit_get_elements",
    "revit_save_document": "revit_get_model_status",
}


def _lost(tool: str, *, pre_image: Any, **fields: Any) -> LostWrite:
    return LostWrite(
        descriptor=ToolDescriptor(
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
        ),
        model=_Model(**fields),
        binding=Binding(target=_TARGET),
        known=True,
        pre_image=pre_image,
    )


def _run(coro: Any) -> Any:
    return anyio.run(lambda: coro)


# The write steps of the matrix sequence, in order: (step name, tool, edit kind or None, kwargs, model fields).
_STEPS: list[tuple[str, str, str | None, dict[str, Any], dict[str, Any]]] = [
    (
        "create",
        "revit_create_family_type",
        "create_family_type",
        {"family": _FAMILY, "name": "450x450"},
        {"family": _FAMILY, "new_type_name": "450x450"},
    ),
    (
        "set_type",
        "revit_set_family_type_parameters",
        "set_family_type_parameters",
        {"type_id": 300001, "parameter_name": "b", "value_mm": 450.0, "expected_instances": [2000001]},
        {"type_id": 300001, "parameter_name": "b", "value_mm": 450.0},
    ),
    (
        "set_elem_type",
        "revit_set_element_type",
        "set_element_type",
        {"element_ids": [2000001], "type_id": 300005},
        {"element_ids": [2000001], "type_id": 300005},
    ),
    (
        "set_elem_params",
        "revit_set_element_parameters",
        "set_element_parameters",
        {"element_ids": [2000001], "parameter_name": "Cross-Section Rotation", "value": 5.0, "unit": "deg"},
        {"element_ids": [2000001], "parameter_name": "Cross-Section Rotation", "value": 5.0, "unit": "deg"},
    ),
    ("save", "revit_save_document", None, {}, {}),
]


def _send_step(
    rpc: Rpc, ledger: WriteLedger, step: tuple[str, str, str | None, dict[str, Any], dict[str, Any]], op_id: str
) -> None:
    _name, tool, kind, kwargs, _fields = step
    if kind is not None:
        _run(
            send_edit(
                _host_call(rpc),
                ledger,
                _TARGET,
                bound_model_id=_MODEL_ID,
                kind=kind,
                prior=_prior(),
                op_id=op_id,
                **kwargs,
            )
        )
        return
    body = rpc.call(tool, {"op_id": op_id})["structuredContent"]
    if body.get("ok") is not True:
        code = str((body.get("error") or {}).get("code") or "HOST_ERROR")
        raise ContractError(ErrorCode(code), f"{tool} failed", retryable=False, op_id=op_id)


@pytest.mark.parametrize("cut_index", range(len(_STEPS)))
def test_crash_matrix(cut_index: int, tmp_path: Path) -> None:
    """AC20: killed at each write step, resumed from the ledger: journaled, never sent twice."""
    rpc = Rpc(timeout_after_apply=_STEPS[cut_index][1])
    presented: list[str] = []
    try:
        run_dir = tmp_path / "run"
        ledger = WriteLedger(run_dir)
        pre_images: dict[str, Any] = {}
        reconciler = RevitMcpReconciler(tolerance=lambda: _TOLERANCE)

        def observe(step: tuple[str, str, str | None, dict[str, Any], dict[str, Any]]) -> Any:
            _name, tool, _kind, _kwargs, fields = step
            return _run(reconciler.observe(_lost(tool, pre_image=None, **fields), _host_read(rpc)))

        # Phase 1 (killed): run the steps up to and including the cut; the cut reply is lost.
        for index, step in enumerate(_STEPS[: cut_index + 1]):
            pre_images[step[0]] = observe(step)
            op_id = f"op-crash-{index}"
            if index == cut_index:
                with pytest.raises(ContractError) as caught:
                    _send_step(rpc, ledger, step, op_id)
                expected = ErrorCode.TIMEOUT_UNKNOWN_OUTCOME
                assert caught.value.detail.code is expected
            else:
                _send_step(rpc, ledger, step, op_id)
        # The durable journal beside the ledger (the engine journal's pre-image refs).
        sidecar = run_dir / "preimages.json"
        sidecar.write_text(json.dumps(pre_images), encoding="utf-8")
        writes_before_kill = rpc.writes()

        # Phase 2 (resume): a fresh flow reads the durable ledger and pre-images back.
        resumed_ledger = WriteLedger(run_dir)
        resumed_pre_images = json.loads(sidecar.read_text(encoding="utf-8"))
        for index, step in enumerate(_STEPS[: cut_index + 1]):
            if step[2] is not None:  # the four edits journal in the write ledger
                assert resumed_ledger.find(f"op-crash-{index}") is not None, step[0]
        cut_name, cut_tool, _kind, _kwargs, cut_fields = _STEPS[cut_index]
        lost = _lost(cut_tool, pre_image=resumed_pre_images[cut_name], **cut_fields)
        # A timed-out reconciliation is unknown and reaches the engineer first.
        slow = _run(reconciler.decide(lost, _host_read(rpc, fail_reconcile=True), f"op-crash-{cut_index}"))
        if slow.outcome == "unknown":
            presented.append(f"revit_reconcile:{slow.outcome}")
        decision = _run(reconciler.decide(lost, _host_read(rpc), f"op-crash-{cut_index}"))
        assert decision.outcome == "applied", (cut_name, decision.evidence)
        # The remaining steps run after resume.
        for index, step in enumerate(_STEPS[cut_index + 1 :], cut_index + 1):
            _send_step(rpc, ledger, step, f"op-crash-{index}")

        # Every step journaled server-side; no write sent twice under one op_id.
        for index, step in enumerate(_STEPS):
            body = rpc.call("revit_reconcile_operation", {"op_id": f"op-crash-{index}"})["structuredContent"]
            assert body["data"]["status"] == "applied", (step[0], body)
        sent_op_ids = [args["op_id"] for _tool, args in rpc.writes() if "op_id" in args]
        assert sent_op_ids == [f"op-crash-{index}" for index in range(len(_STEPS))], sent_op_ids
        assert len(writes_before_kill) == cut_index + 1
        assert presented == ["revit_reconcile:unknown"]
        # Final state: the created type exists, b is 450, rotation is 5, col1 carries the round type.
        types_body = rpc.call("revit_list_family_types", {})["structuredContent"]
        names = {(row["family"], row["name"]) for row in types_body["data"]["items"]}
        assert (_FAMILY, "450x450") in names
        type_params = rpc.call("revit_get_type_parameters", {"type": {"unique_id": "type-col-400"}})[
            "structuredContent"
        ]
        assert type_params["data"]["parameters"][0]["value"] == 450.0
        elements = rpc.call("revit_get_elements", {"elements": [{"unique_id": "uid-test-col1"}]})["structuredContent"]
        assert elements["data"]["items"][0]["type_unique_id"] == "type-col-round"
    finally:
        rpc.close()
