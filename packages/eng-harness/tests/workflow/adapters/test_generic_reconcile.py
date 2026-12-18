"""Reconciliation and read-back of the generic ToolPort against the synthetic fake (plan 0022 T4; AC8, AC9).

The fake runs as a real server process through the harness launcher; a write cut off by a fault is reconciled
through the declared reconcile tool with its report stored as evidence, a server without reconcile support gives
`unknown` by construction, and the declared read-back tool shows the state a write left. The adapter import is at
the top so a missing module fails the test. Scripted-caller cases cover the report shapes the fake never serves
(`partial`, `unknown`, malformed); the control-fault cases run against the real fake.
"""

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

import anyio
import pytest
from eng_contract.envelope import FailureEnvelope, SuccessEnvelope
from eng_contract.errors import ContractError, ErrorCode, ErrorDetail
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.store import ResultStore
from mcp import types

from eng_harness.adapters._ledger import WriteLedger
from eng_harness.adapters.generic_mcp._profile import load_profile
from eng_harness.adapters.generic_mcp._toolport import GenericToolPort
from eng_harness.errors import ToolFailed
from eng_harness.ports import Reconciliation, ServerCheck
from eng_harness.servers import CallEffect, ServerManager, ServersConfig

from .test_generic_port import TARGET, Rig, _config, _open, _profile, _schemas

_SHA = "d" * 64
CHECK = ServerCheck(
    server="test", build="test+abc", min_build="", fingerprint=_SHA, expected_fingerprint=_SHA, ok=True, reason=None,
)  # fmt: skip

CASES = [
    ("test_add_entities", "timeout_after_apply", "applied"),
    ("test_add_entities", "timeout_before_apply", "not_applied"),
    ("test_import_drawing", "timeout_after_apply", "applied"),
    ("test_import_drawing", "timeout_before_apply", "not_applied"),
]


def _arm(control: Path, fault: str, tool: str) -> None:
    """Arm one fake fault, keeping the persisted model (tests/fakes/generic_mcp/server.py)."""
    data = json.loads(control.read_text(encoding="utf-8"))
    data.setdefault("faults", []).append({"fault": fault, "tool": tool})
    control.write_text(json.dumps(data), encoding="utf-8")


def _write_args(tool: str, drawing_id: str, op_id: str, run_dir: Path) -> dict[str, Any]:
    """Valid write arguments of `tool`; the port injects the journaled `op_id` itself."""
    if tool == "test_add_entities":
        return {"drawing_id": drawing_id, "items": [{"entity_type": "LINE", "x_mm": 1.0}]}
    assert tool == "test_import_drawing"
    return {"path": str(run_dir / "plan.dxf"), "source_format": "dxf"}


@pytest.mark.parametrize(("tool", "fault", "expected"), CASES, ids=[f"{t}-{f}" for t, f, _ in CASES])
def test_outcomes_per_tool(
    tool: str,
    fault: str,
    expected: str,
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    ids: SeededIdSource,
    clock: FixedClock,
) -> None:
    """AC8: the server report decides: applied after the write, not_applied when nothing was journaled."""

    async def body() -> None:
        config = _config(tmp_path, control)
        manager = ServerManager(config, tmp_path / "run")
        async with manager:
            rig = Rig(config, manager, store, run_dir, ids, clock)
            drawing_id = await _open(rig)
            op = "op-1"
            args = _write_args(tool, drawing_id, op, run_dir)
            _arm(control, fault, tool)
            # The session returns a host error reply (it never raises); the port carries the server's code.
            lost = await rig.port.call(tool, args, op_id=op, model=None, approved=True)
            assert isinstance(lost, FailureEnvelope)
            assert lost.error.code is ErrorCode.HOST_ERROR
            assert lost.error.host_code == (
                ErrorCode.TIMEOUT_UNKNOWN_OUTCOME.value
                if fault == "timeout_after_apply"
                else ErrorCode.TIMEOUT_NO_EFFECT.value
            )
            found = await rig.port.reconcile(tool, args, op)
            assert isinstance(found, Reconciliation)
            assert found.outcome == expected
            assert found.missing == ()
            assert len(found.evidence) == 1
            report = cast(dict[str, Any], rig.store.payload(found.evidence[0].ref)["value"])
            assert (report["tool"], report["op_id"], report["status"]) == (tool, op, expected)
            if expected == "not_applied":
                # No journal entry exists server-side, so there is no server report: the evidence
                # names the absent op_id instead (nothing was ever applied under it).
                assert "no journal entry for op_id 'op-1'" in report["reason"]
            # The port never resends: the open, the lost write, then the reconcile read.
            assert [call[2] for call in rig.caller.calls] == ["test_open_drawing", tool, "test_reconcile_operation"]

    anyio.run(body)


def test_reconcile_unknown_op_id_not_applied(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    ids: SeededIdSource,
    clock: FixedClock,
) -> None:
    """AC8: a reconcile of an op_id the server never journaled is not_applied; nothing else is sent."""

    async def body() -> None:
        config = _config(tmp_path, control)
        manager = ServerManager(config, tmp_path / "run")
        async with manager:
            rig = Rig(config, manager, store, run_dir, ids, clock)
            drawing_id = await _open(rig)
            found = await rig.port.reconcile(
                "test_add_entities", _write_args("test_add_entities", drawing_id, "op-nope", run_dir), "op-nope"
            )
            assert isinstance(found, Reconciliation)
            assert found.outcome == "not_applied"
            assert found.missing == ()
            report = cast(dict[str, Any], rig.store.payload(found.evidence[0].ref)["value"])
            assert "no journal entry for op_id 'op-nope'" in report["reason"]
            assert [call[2] for call in rig.caller.calls] == ["test_open_drawing", "test_reconcile_operation"]

    anyio.run(body)


_VARIANT = """\
adapter = "generic-mcp"
server = "test-mcp"
fingerprint = "abababababababababababababababababababababababababababababababab"
fingerprint_source = "synthetic"

[build]
version = "0.1.0"

[[tool]]
name = "test_open_drawing"
path_params = ["path"]
kind = "session"
timeout_class = "normal"
effect = "read"

[[tool]]
name = "test_add_entities"
kind = "write"
timeout_class = "normal"
effect = "write"

[[tool]]
name = "test_list_entities"
kind = "read"
timeout_class = "normal"
effect = "read"
"""


def test_unknown_without_reconcile_support(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    ids: SeededIdSource,
    clock: FixedClock,
) -> None:
    """AC8: a profiled server without op_id or reconcile support gives unknown after a crash, never a resend."""

    async def body() -> None:
        config = _config(tmp_path, control)
        manager = ServerManager(config, tmp_path / "run")
        async with manager:
            profile = load_profile(_VARIANT, "variant.toml")
            ledger = WriteLedger(run_dir)
            caller = _Recorder(manager, ledger)
            port = GenericToolPort(
                profile=profile,
                schemas=_schemas(),
                target=TARGET,
                config=config,
                server="test",
                caller=caller,
                store=store,
                ledger=ledger,
                clock=clock,
                ids=ids,
                check=CHECK,
                allowed_roots=(run_dir,),
            )
            assert port.supports_reconcile("test_add_entities") is False
            assert port.supports_reconcile("test_nothing") is False
            opened = await port.call("test_open_drawing", {"path": str(run_dir / "plan.dxf")}, op_id="op-o", model=None)
            assert isinstance(opened, SuccessEnvelope)
            drawing_id = cast(dict[str, Any], store.payload(opened.result_id)["value"])["data"]["drawing_id"]
            _arm(control, "crash_during_call", "test_add_entities")
            op = "op-cut-1"
            lost = await port.call(
                "test_add_entities",
                {"drawing_id": drawing_id, "items": [{"entity_type": "LINE"}], "op_id": op},
                op_id=op,
                model=None,
                approved=True,
            )
            assert isinstance(lost, FailureEnvelope)
            assert lost.error.code is ErrorCode.TIMEOUT_UNKNOWN_OUTCOME
            assert lost.error.op_id == op
            with pytest.raises(ContractError) as refused:
                await port.reconcile(
                    "test_add_entities", {"drawing_id": drawing_id, "items": [{"entity_type": "LINE"}]}, op
                )
            assert refused.value.detail.code is ErrorCode.INVALID_ARGUMENT
            # Unknown by construction, escalated and never resent: only the open and the lost write went out.
            assert [call[2] for call in caller.calls] == ["test_open_drawing", "test_add_entities"]
            # Revive the role so the manager exits cleanly; the restart lost the session, which reads back as
            # the drawing precondition (the port still carries the server's code on the call path).
            revived = await port.call("test_list_entities", {"drawing_id": drawing_id}, op_id="op-r", model=None)
            assert isinstance(revived, FailureEnvelope)
            assert (revived.error.code, revived.error.host_code) == (
                ErrorCode.HOST_ERROR,
                "PRECONDITION_FAILED",
            )

    anyio.run(body)


class _Recorder:
    """Record each host call like the sibling `SpyCaller`, for the variant-profile port of this file."""

    def __init__(self, manager: ServerManager, ledger: WriteLedger) -> None:
        self.calls: list[tuple[str, str, str, dict[str, Any], CallEffect]] = []
        self._manager, self._ledger = manager, ledger

    async def call(
        self, server: str, role: str, tool: str, arguments: Mapping[str, Any], effect: CallEffect
    ) -> types.CallToolResult:
        self.calls.append((server, role, tool, dict(arguments), effect))
        return await self._manager.call(server, role, tool, arguments, effect)


def test_read_back_after_write(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    ids: SeededIdSource,
    clock: FixedClock,
) -> None:
    """AC9: after a write succeeds the declared read-back runs with only its own arguments, and is stored."""

    async def body() -> None:
        config = _config(tmp_path, control)
        manager = ServerManager(config, tmp_path / "run")
        async with manager:
            rig = Rig(config, manager, store, run_dir, ids, clock)
            drawing_id = await _open(rig)
            args = _write_args("test_add_entities", drawing_id, "op-rb-1", run_dir)
            added = await rig.port.call("test_add_entities", args, op_id="op-rb-1", model=None, approved=True)
            assert isinstance(added, SuccessEnvelope)
            seen = await rig.port.read_back("test_add_entities", args)
            assert isinstance(seen, SuccessEnvelope)
            value = cast(dict[str, Any], rig.store.payload(seen.result_id)["value"])
            assert value["data"]["issues"] == []
            assert seen.summary == {}
            assert rig.caller.calls[-1] == (
                "test",
                "main",
                "test_check_model",
                {"drawing_id": drawing_id},
                CallEffect.READ,
            )

    anyio.run(body)


def test_read_back_mismatch_is_an_error_issue(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    ids: SeededIdSource,
    clock: FixedClock,
) -> None:
    """AC9: a read-back that finds the drawing changed outside is stored with the mismatch marked."""

    async def body() -> None:
        config = _config(tmp_path, control)
        manager = ServerManager(config, tmp_path / "run")
        async with manager:
            rig = Rig(config, manager, store, run_dir, ids, clock)
            drawing_id = await _open(rig)
            args = _write_args("test_add_entities", drawing_id, "op-rb-2", run_dir)
            added = await rig.port.call("test_add_entities", args, op_id="op-rb-2", model=None, approved=True)
            assert isinstance(added, SuccessEnvelope)
            _arm(control, "changed_outside", "test_check_model")
            seen = await rig.port.read_back("test_add_entities", args)
            assert isinstance(seen, SuccessEnvelope)
            assert seen.summary == {"mismatch": "MODEL_CHANGED_OUTSIDE"}
            value = cast(dict[str, Any], rig.store.payload(seen.result_id)["value"])
            assert any(warning.get("code") == "MODEL_CHANGED_OUTSIDE" for warning in value["warnings"])

    anyio.run(body)


def test_no_readback_tool_uses_check_model(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    ids: SeededIdSource,
    clock: FixedClock,
) -> None:
    """AC9: with no declared read-back tool the port answers none; the read-back runs at the next check_model."""

    async def body() -> None:
        config = _config(tmp_path, control)
        manager = ServerManager(config, tmp_path / "run")
        async with manager:
            rig = Rig(config, manager, store, run_dir, ids, clock)
            await _open(rig)
            assert await rig.port.read_back("test_list_entities", {"drawing_id": "drw_fake0001"}) is None
            assert (
                await rig.port.read_back(
                    "test_import_drawing",
                    {"path": str(run_dir / "plan.dxf"), "source_format": "dxf", "op_id": "op-rb-3"},
                )
                is None
            )
            assert rig.caller.calls == [
                (
                    "test",
                    "main",
                    "test_open_drawing",
                    {"path": str(run_dir / "plan.dxf"), "drawing_units": "mm"},
                    CallEffect.READ,
                )
            ]

    anyio.run(body)


class _ScriptedCaller:
    """Answer queued tool results without a server; record every call (the shapes the fake never serves)."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str, dict[str, Any], CallEffect]] = []
        self.queued: list[types.CallToolResult | Exception] = []

    async def call(
        self, server: str, role: str, tool: str, arguments: Mapping[str, Any], effect: CallEffect
    ) -> types.CallToolResult:
        self.calls.append((server, role, tool, dict(arguments), effect))
        item = self.queued.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _ok(body: dict[str, Any]) -> types.CallToolResult:
    """A success tool result carrying `body` as its only text block."""
    return types.CallToolResult(content=[types.TextContent(type="text", text=json.dumps(body))], is_error=False)


def _failed(code: str, message: str = "nope", **fields: Any) -> types.CallToolResult:
    """An `isError` tool result in the documented failure-envelope shape."""
    text = json.dumps({"ok": False, "error": {"code": code, "message": message, **fields}})
    return types.CallToolResult(content=[types.TextContent(type="text", text=text)], is_error=True)


def _unit_config() -> ServersConfig:
    """One generic-mcp section with the single `main` role; never started behind the scripted caller."""
    return ServersConfig.model_validate(
        {
            "servers": {
                "test": {
                    "adapter": "generic-mcp",
                    "command": os.path.abspath(os.sep + "opt"),
                    "client_grace_s": 5,
                    "max_restarts_per_run": 1,
                    "shutdown_grace_s": 5,
                    "build": {"version": "0.1.0"},
                    "host_key": "test",
                    "profile": "test_fake",
                    "roles": {"main": {"classes": ["session", "call", "long"], "call_timeout_s": 30}},
                }
            }
        }
    )


def _scripted(
    run_dir: Path, store: ResultStore, ids: SeededIdSource, clock: FixedClock
) -> tuple[GenericToolPort, _ScriptedCaller]:
    """A generic ToolPort over the T2 profile with a scripted caller and no server behind it."""
    ledger = WriteLedger(run_dir)
    caller = _ScriptedCaller()
    port = GenericToolPort(
        profile=_profile(),
        schemas=_schemas(),
        target=TARGET,
        config=_unit_config(),
        server="test",
        caller=caller,
        store=store,
        ledger=ledger,
        clock=clock,
        ids=ids,
        check=CHECK,
    )
    return port, caller


def _add_args() -> dict[str, Any]:
    """Valid `test_add_entities` arguments; the port injects the journaled `op_id`."""
    return {"drawing_id": "d1", "items": [{"entity_type": "LINE"}]}


def test_partial_report_lists_the_missing_items(
    run_dir: Path, store: ResultStore, ids: SeededIdSource, clock: FixedClock
) -> None:
    """AC8: a `partial` report reconciles with the missing items and the report as evidence."""

    async def body() -> None:
        port, caller = _scripted(run_dir, store, ids, clock)
        caller.queued.append(_ok({"ok": True, "data": {"op_id": "op-1", "status": "partial", "missing_items": ["E9"]}}))
        found = await port.reconcile("test_add_entities", _add_args(), "op-1")
        assert isinstance(found, Reconciliation)
        assert found.outcome == "partial"
        assert found.missing == ("E9",)
        report = cast(dict[str, Any], store.payload(found.evidence[0].ref)["value"])
        assert (report["tool"], report["op_id"], report["status"]) == ("test_add_entities", "op-1", "partial")
        assert caller.calls == [(("test", "main", "test_reconcile_operation", {"op_id": "op-1"}, CallEffect.READ))]

    anyio.run(body)


def test_unknown_report_stays_unknown(
    run_dir: Path, store: ResultStore, ids: SeededIdSource, clock: FixedClock
) -> None:
    """AC8: an `unknown` report reconciles unknown and is never resent."""

    async def body() -> None:
        port, caller = _scripted(run_dir, store, ids, clock)
        caller.queued.append(_ok({"ok": True, "data": {"op_id": "op-1", "status": "unknown"}}))
        found = await port.reconcile("test_add_entities", _add_args(), "op-1")
        assert found.outcome == "unknown"
        assert found.missing == ()
        assert cast(dict[str, Any], store.payload(found.evidence[0].ref)["value"])["status"] == "unknown"
        assert [call[2] for call in caller.calls] == ["test_reconcile_operation"]

    anyio.run(body)


@pytest.mark.parametrize("body", [{"ok": True}, {"ok": True, "data": {"status": "partial", "missing_items": "E9"}}])
def test_malformed_report_is_an_unexpected_reply(
    body: dict[str, Any], run_dir: Path, store: ResultStore, ids: SeededIdSource, clock: FixedClock
) -> None:
    """AC8: a reconcile report without its rows is `HOST_ERROR` (`UNEXPECTED_REPLY`), never a bare `KeyError`."""

    async def scenario() -> None:
        port, caller = _scripted(run_dir, store, ids, clock)
        caller.queued.append(_ok(body))
        with pytest.raises(ContractError) as caught:
            await port.reconcile("test_add_entities", _add_args(), "op-1")
        assert caught.value.detail.code is ErrorCode.HOST_ERROR
        assert caught.value.detail.host_code == "UNEXPECTED_REPLY"

    anyio.run(scenario)


def test_reconcile_propagates_the_mapped_error(
    run_dir: Path, store: ResultStore, ids: SeededIdSource, clock: FixedClock
) -> None:
    """A reconcile read failure other than `NOT_FOUND` raises the mapped contract error."""

    async def body() -> None:
        port, caller = _scripted(run_dir, store, ids, clock)
        caller.queued.append(_failed("CONFLICT", "already journaled"))
        with pytest.raises(ContractError) as caught:
            await port.reconcile("test_add_entities", _add_args(), "op-1")
        assert caught.value.detail.code is ErrorCode.CONFLICT

    anyio.run(body)


def test_reconcile_timeout_read_is_unknown(
    run_dir: Path, store: ResultStore, ids: SeededIdSource, clock: FixedClock
) -> None:
    """A timed-out reconcile read is `unknown` with the timed-out code as evidence, never a resend."""

    async def body() -> None:
        port, caller = _scripted(run_dir, store, ids, clock)
        caller.queued.append(
            ToolFailed(ErrorDetail(code=ErrorCode.TIMEOUT_UNKNOWN_OUTCOME, message="lost", retryable=False))
        )
        found = await port.reconcile("test_add_entities", _add_args(), "op-1")
        assert found.outcome == "unknown"
        report = cast(dict[str, Any], store.payload(found.evidence[0].ref)["value"])
        assert (report["status"], report["read_failed"]) == ("unknown", "TIMEOUT_UNKNOWN_OUTCOME")

    anyio.run(body)


def test_reconcile_invalid_arguments_send_nothing(
    run_dir: Path, store: ResultStore, ids: SeededIdSource, clock: FixedClock
) -> None:
    """Arguments that violate the write schema fail `INVALID_ARGUMENT` before any reconcile read."""

    async def body() -> None:
        port, caller = _scripted(run_dir, store, ids, clock)
        with pytest.raises(ContractError) as caught:
            await port.reconcile("test_add_entities", {}, "op-1")
        assert caught.value.detail.code is ErrorCode.INVALID_ARGUMENT
        assert caller.calls == []

    anyio.run(body)


def test_read_back_issues_are_a_mismatch(
    run_dir: Path, store: ResultStore, ids: SeededIdSource, clock: FixedClock
) -> None:
    """AC9: a read-back whose issues are not empty is stored with the mismatch marked."""

    async def body() -> None:
        port, caller = _scripted(run_dir, store, ids, clock)
        caller.queued.append(_ok({"ok": True, "data": {"issues": [{"code": "E1", "message": "gap"}]}, "warnings": []}))
        seen = await port.read_back("test_add_entities", _add_args())
        assert isinstance(seen, SuccessEnvelope)
        assert seen.summary == {"mismatch": "issues"}

    anyio.run(body)


def test_read_back_timeout_returns_the_failure(
    run_dir: Path, store: ResultStore, ids: SeededIdSource, clock: FixedClock
) -> None:
    """A read-back lost in flight returns its failure instead of raising, so the engine can stop on it."""

    async def body() -> None:
        port, caller = _scripted(run_dir, store, ids, clock)
        caller.queued.append(ToolFailed(ErrorDetail(code=ErrorCode.TIMEOUT_NO_EFFECT, message="late", retryable=True)))
        seen = await port.read_back("test_add_entities", _add_args())
        assert isinstance(seen, FailureEnvelope)
        assert seen.error.code is ErrorCode.TIMEOUT_NO_EFFECT

    anyio.run(body)
