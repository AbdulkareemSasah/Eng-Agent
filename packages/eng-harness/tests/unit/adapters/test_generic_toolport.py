"""The generic ToolPort over a reviewed profile (plan 0022 T3; spec 0022 AC3 to AC7).

The port validates arguments against the server's own `inputSchema`, passes values
through unchanged, sends `confirm: true` only under an approval, and journals a write
before the send. The host is a recording fake behind the caller seam, so nothing is
started; the profile and schemas are the reviewed T2 fake files. The adapter import is
at the top so a missing module fails the test.
"""

import asyncio
import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from eng_contract.envelope import FailureEnvelope, SuccessEnvelope
from eng_contract.errors import ContractError, ErrorCode, ErrorDetail
from eng_contract.store import ResultStore
from mcp import types

from eng_harness.adapters._args import HostTarget
from eng_harness.adapters._ledger import WriteLedger
from eng_harness.adapters.generic_mcp._profile import load_profile
from eng_harness.adapters.generic_mcp._toolport import GenericToolPort
from eng_harness.ctx import Preview
from eng_harness.errors import ToolFailed
from eng_harness.ports import ServerCheck, ToolInfo
from eng_harness.servers import CallEffect, ServersConfig

FAKE = Path(__file__).resolve().parents[2] / "fakes" / "generic_mcp"
TARGET = HostTarget(product="test-mcp", pid=4242)  # the fake's bound instance (tests/fakes/generic_mcp/server.py)
SHA = "d" * 64
CHECK = ServerCheck(
    server="test", build="test+abc", min_build="", fingerprint=SHA, expected_fingerprint=SHA, ok=True, reason=None,
)  # fmt: skip


def _profile() -> Any:
    """The reviewed T2 test profile."""
    return load_profile((FAKE / "profile.toml").read_text(encoding="utf-8"), "profile.toml")


def _schemas() -> dict[str, Any]:
    """The declared input schemas the fake serves (tests/fakes/generic_mcp/schemas.json)."""
    documented = json.loads((FAKE / "schemas.json").read_text(encoding="utf-8"))
    return {tool["name"]: tool["input_schema"] for tool in documented["tools"]}


def _config() -> ServersConfig:
    """One generic-mcp section with the single `main` role (spec 0022 section 4.3 rule 2)."""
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


_FINGERPRINT = "ab" * 32


def _custom(
    run_dir: Path, store: ResultStore, ids: Any, clock: Any, tools: str, schemas: dict[str, Any]
) -> tuple[GenericToolPort, FakeCaller]:
    """A port over an inline profile and the given live schemas."""
    profile = load_profile(
        'adapter = "generic-mcp"\n'
        'server = "test-mcp"\n'
        f'fingerprint = "{_FINGERPRINT}"\n'
        'fingerprint_source = "synthetic"\n'
        "[build]\n"
        'version = "0.1.0"\n' + tools,
        "custom.toml",
    )
    ledger = WriteLedger(run_dir)
    caller = FakeCaller(ledger)
    port = GenericToolPort(
        profile=profile,
        schemas=schemas,
        target=TARGET,
        config=_config(),
        server="test",
        caller=caller,
        store=store,
        ledger=ledger,
        clock=clock,
        ids=ids,
        check=CHECK,
    )
    return port, caller


class FakeCaller:
    """Record each host call and what the ledger held when it was sent; answer one scripted reply."""

    def __init__(self, ledger: WriteLedger) -> None:
        self.calls: list[tuple[str, str, str, dict[str, Any], CallEffect]] = []
        self.ledger_at_send: list[str] = []
        self.body: Any = {"ok": True}
        self.texts: list[str] | None = None  # raw text blocks, replacing the JSON body when set
        self.is_error = False
        self.failure: ToolFailed | None = None
        self._ledger = ledger

    async def call(
        self, server: str, role: str, tool: str, arguments: Mapping[str, Any], effect: CallEffect
    ) -> types.CallToolResult:
        self.calls.append((server, role, tool, dict(arguments), effect))
        self.ledger_at_send.append(self._ledger.path.read_text() if self._ledger.path.exists() else "")
        if self.failure is not None:
            raise self.failure
        blocks: list[
            types.TextContent | types.ImageContent | types.AudioContent | types.ResourceLink | types.EmbeddedResource
        ]
        if self.texts is None:
            blocks = [types.TextContent(type="text", text=json.dumps(self.body))]
        else:
            blocks = [types.TextContent(type="text", text=text) for text in self.texts]
        return types.CallToolResult(content=blocks, is_error=self.is_error)


class Rig:
    """A generic ToolPort over the fakes, in a temporary run folder."""

    def __init__(self, run_dir: Path, store: ResultStore, ids: Any, clock: Any) -> None:
        self.run_dir = run_dir
        self.ledger = WriteLedger(run_dir)
        self.caller = FakeCaller(self.ledger)
        self.store = store
        self.port = GenericToolPort(
            profile=_profile(),
            schemas=_schemas(),
            target=TARGET,
            config=_config(),
            server="test",
            caller=self.caller,
            store=store,
            ledger=self.ledger,
            clock=clock,
            ids=ids,
            check=CHECK,
            allowed_roots=(run_dir,),
        )

    def call(self, tool: str, args: dict[str, Any], op_id: str = "op-1", **over: Any) -> Any:
        return asyncio.run(self.port.call(tool, args, op_id=op_id, model=None, **over))


@pytest.fixture
def rig(run_dir: Path, store: ResultStore, ids: Any, clock: Any) -> Rig:
    return Rig(run_dir, store, ids, clock)


def test_not_profiled(rig: Rig) -> None:
    """AC3: a tool outside the profile is INVALID_ARGUMENT for describe and call, and nothing is sent."""
    for name in ("test_run_script", "test_nothing"):
        with pytest.raises(ContractError) as described:
            asyncio.run(rig.port.describe(name))
        assert described.value.detail.code is ErrorCode.INVALID_ARGUMENT
        assert described.value.detail.field == "tool"
        with pytest.raises(ContractError) as called:
            rig.call(name, {"op_id": "op-1"})
        assert called.value.detail.code is ErrorCode.INVALID_ARGUMENT
        assert called.value.detail.field == "tool"
    assert rig.caller.calls == []
    assert not rig.ledger.path.exists()


def test_describe(rig: Rig) -> None:
    """AC3: describe names the profiled tool with its effect on the test host."""
    assert asyncio.run(rig.port.describe("test_add_entities")) == ToolInfo(
        name="test_add_entities",
        effect="write",
        action="plain",
        host_key="test",
        model_param=None,
        engineering_params=(),
    )
    assert asyncio.run(rig.port.describe("test_list_entities")) == ToolInfo(
        name="test_list_entities",
        effect="read",
        action="plain",
        host_key="test",
        model_param=None,
        engineering_params=(),
    )


def test_construction_refuses_a_tool_without_a_schema(run_dir: Path, store: ResultStore, ids: Any, clock: Any) -> None:
    """A profiled tool the live listing no longer names is a wiring error, never a silent skip."""
    schemas = _schemas()
    del schemas["test_add_entities"]
    ledger = WriteLedger(run_dir)
    with pytest.raises(ValueError, match="test_add_entities"):
        GenericToolPort(
            profile=_profile(),
            schemas=schemas,
            target=TARGET,
            config=_config(),
            server="test",
            caller=FakeCaller(ledger),
            store=store,
            ledger=ledger,
            clock=clock,
            ids=ids,
            check=CHECK,
        )


def test_construction_refuses_an_ungated_path_parameter(
    run_dir: Path, store: ResultStore, ids: Any, clock: Any
) -> None:
    """B-990 (spec 0022 section 4.7): a path-like parameter not declared in `path_params` is refused
    with `INVALID_ARGUMENT` naming the tool and the parameter, at port build."""
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {"output_path": {"type": "string"}},
        "additionalProperties": False,
    }
    with pytest.raises(ContractError) as caught:
        _custom(
            run_dir,
            store,
            ids,
            clock,
            _READ_TOOL.replace("test_pair", "test_open_out"),
            {"test_open_out": schema},
        )
    detail = caught.value.detail
    assert detail.code is ErrorCode.INVALID_ARGUMENT
    assert detail.field == "output_path"
    assert "test_open_out" in detail.message
    assert "output_path" in detail.message


def test_construction_refuses_an_unusable_schema(run_dir: Path, store: ResultStore, ids: Any, clock: Any) -> None:
    """A schema document the validator cannot read is a wiring error naming the tool."""
    schemas = _schemas() | {"test_add_entities": {"$schema": 5}}
    ledger = WriteLedger(run_dir)
    with pytest.raises(ValueError, match="test_add_entities"):
        GenericToolPort(
            profile=_profile(),
            schemas=schemas,
            target=TARGET,
            config=_config(),
            server="test",
            caller=FakeCaller(ledger),
            store=store,
            ledger=ledger,
            clock=clock,
            ids=ids,
            check=CHECK,
        )


_READ_TOOL = """
[[tool]]
name = "test_pair"
kind = "read"
timeout_class = "fast"
effect = "read"
"""

_TUPLE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"pair": {"type": "array", "items": [{"type": "integer"}, {"type": "string"}]}},
    "additionalProperties": False,
}
"""Tuple items are draft-07: 2020-12 has `prefixItems` instead (ADR-0006: the schema's own draft applies)."""


def test_schema_draft_with_fallback(run_dir: Path, store: ResultStore, ids: Any, clock: Any) -> None:
    """ADR-0006: the schema's own draft applies, falling back to 2020-12 when it declares none."""
    port, caller = _custom(
        run_dir,
        store,
        ids,
        clock,
        _READ_TOOL,
        {"test_pair": {**_TUPLE_SCHEMA, "$schema": "http://json-schema.org/draft-07/schema#"}},
    )
    caller.body = {"ok": True}
    envelope = asyncio.run(port.call("test_pair", {"pair": [1, "a"]}, op_id="op-1", model=None))
    assert isinstance(envelope, SuccessEnvelope)
    assert caller.calls == [(("test", "main", "test_pair", {"pair": [1, "a"]}, CallEffect.READ))]

    fallback, untouched = _custom(run_dir, store, ids, clock, _READ_TOOL, {"test_pair": _TUPLE_SCHEMA})
    refused = asyncio.run(fallback.call("test_pair", {"pair": [1, "a"]}, op_id="op-2", model=None))
    assert isinstance(refused, FailureEnvelope)
    assert refused.error.code is ErrorCode.INVALID_ARGUMENT
    assert "cannot be resolved" in refused.error.message
    assert untouched.calls == []


_REMOTE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"p": {"$ref": "https://example.invalid/schema.json#/definitions/p"}},
    "additionalProperties": False,
}


def test_remote_reference_is_never_resolved(run_dir: Path, store: ResultStore, ids: Any, clock: Any) -> None:
    """ADR-0006: a remote `$ref` fails INVALID_ARGUMENT without any send (a profiled server is untrusted)."""
    port, caller = _custom(
        run_dir, store, ids, clock, _READ_TOOL.replace("test_pair", "test_remote"), {"test_remote": _REMOTE_SCHEMA}
    )
    refused = asyncio.run(port.call("test_remote", {"p": 1}, op_id="op-1", model=None))
    assert isinstance(refused, FailureEnvelope)
    assert refused.error.code is ErrorCode.INVALID_ARGUMENT
    assert caller.calls == []


_NESTED_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "items": {"type": "array", "items": {"type": "object", "properties": {"x": {"type": "integer"}}}},
    },
    "additionalProperties": False,
}


def test_validation_names_a_nested_path(run_dir: Path, store: ResultStore, ids: Any, clock: Any) -> None:
    """AC4: a failure inside an array names the index on the failing path."""
    port, _ = _custom(
        run_dir, store, ids, clock, _READ_TOOL.replace("test_pair", "test_nested"), {"test_nested": _NESTED_SCHEMA}
    )
    refused = asyncio.run(port.call("test_nested", {"items": [{"x": "bad"}]}, op_id="op-1", model=None))
    assert isinstance(refused, FailureEnvelope)
    assert refused.error.code is ErrorCode.INVALID_ARGUMENT
    assert refused.error.field == "items[0].x"


_WRITE_TOOLS = """
[[tool]]
name = "test_write_a"
kind = "write"
timeout_class = "normal"
effect = "write"
op_id_param = "op_id"

[[tool]]
name = "test_write_b"
kind = "write"
timeout_class = "normal"
effect = "write"
op_id_param = "op_id"
"""


def test_declared_op_id_missing_from_the_schema_sends_without_it(
    run_dir: Path, store: ResultStore, ids: Any, clock: Any
) -> None:
    """The journaled op_id is injected only when the tool's schema carries it (spec 0022 section 4.5)."""
    port, caller = _custom(
        run_dir,
        store,
        ids,
        clock,
        _WRITE_TOOLS,
        {
            "test_write_a": {
                "type": "object",
                "properties": {"drawing_id": {"type": "string"}},
                "required": ["drawing_id"],
                "additionalProperties": False,
            },
            "test_write_b": {"type": "object", "additionalProperties": False},
        },
    )
    caller.body = {"ok": True}
    for tool, args in (("test_write_a", {"drawing_id": "d1"}), ("test_write_b", {})):
        envelope = asyncio.run(port.call(tool, args, op_id="op-1", model=None, approved=True))
        assert isinstance(envelope, SuccessEnvelope)
    assert [call[3] for call in caller.calls] == [
        {"drawing_id": "d1", "confirm": True},
        {"confirm": True},
    ]  # no op_id: neither schema carries it


def test_error_reply_carries_the_server_code(rig: Rig) -> None:
    """T3 carries an error reply as HOST_ERROR with the server's code; T4 interprets it (spec 0022 section 4.6)."""
    rig.caller.body = {"ok": False, "error": {"code": "TIMEOUT_NO_EFFECT", "message": "timed out", "retryable": True}}
    rig.caller.is_error = True
    envelope = rig.call("test_list_entities", {"drawing_id": "d1"})
    assert isinstance(envelope, FailureEnvelope)
    assert envelope.error.code is ErrorCode.HOST_ERROR
    assert envelope.error.host_code == "TIMEOUT_NO_EFFECT"
    assert envelope.error.retryable is True

    rig.caller.texts = ['"boom"']
    failed = rig.call("test_list_entities", {"drawing_id": "d1"})
    assert isinstance(failed, FailureEnvelope)
    assert (failed.error.code, failed.error.host_code, failed.error.message) == (
        ErrorCode.HOST_ERROR,
        "UNEXPECTED_REPLY",
        '"boom"',
    )

    rig.caller.texts = [""]
    silent = rig.call("test_list_entities", {"drawing_id": "d1"})
    assert isinstance(silent, FailureEnvelope)
    assert silent.error.host_code == "UNEXPECTED_REPLY"
    assert silent.error.message == "test_list_entities failed without a message"


def test_lost_write_carries_its_op_id(rig: Rig) -> None:
    """A write lost in flight fails with its op_id for the T4 reconcile (spec 0022 section 4.5)."""
    rig.caller.body = {"ok": True}
    rig.caller.failure = ToolFailed(
        ErrorDetail(code=ErrorCode.TIMEOUT_UNKNOWN_OUTCOME, message="lost", retryable=False)
    )
    envelope = rig.call(
        "test_add_entities", {"drawing_id": "d1", "items": [{"x": 1}], "op_id": "op-9"}, op_id="op-9", approved=True
    )
    assert isinstance(envelope, FailureEnvelope)
    assert envelope.error.code is ErrorCode.TIMEOUT_UNKNOWN_OUTCOME
    assert envelope.error.op_id == "op-9"

    rig.caller.failure = ToolFailed(
        ErrorDetail(code=ErrorCode.TIMEOUT_UNKNOWN_OUTCOME, message="lost", retryable=False, op_id="op-old")
    )
    kept = rig.call(
        "test_add_entities", {"drawing_id": "d1", "items": [{"x": 1}], "op_id": "op-10"}, op_id="op-10", approved=True
    )
    assert isinstance(kept, FailureEnvelope)
    assert kept.error.op_id == "op-old"

    rig.caller.failure = ToolFailed(ErrorDetail(code=ErrorCode.TIMEOUT_NO_EFFECT, message="backstop", retryable=True))
    untouched = rig.call("test_list_entities", {"drawing_id": "d1"}, op_id="op-r")
    assert isinstance(untouched, FailureEnvelope)
    assert untouched.error.code is ErrorCode.TIMEOUT_NO_EFFECT
    assert untouched.error.op_id is None


def test_journaled_op_id_wins_over_a_stale_argument(rig: Rig) -> None:
    """The call's op_id replaces a stale op_id argument before validation (spec 0022 section 4.5)."""
    rig.caller.body = {"ok": True}
    envelope = rig.call(
        "test_add_entities",
        {"drawing_id": "d1", "items": [{"x": 1}], "op_id": "op-stale"},
        op_id="op-fresh",
        approved=True,
    )
    assert isinstance(envelope, SuccessEnvelope)
    assert rig.caller.calls[-1][3]["op_id"] == "op-fresh"


def test_read_sends_no_confirm_even_when_approved(rig: Rig) -> None:
    """Reads never carry confirm (spec 0022 section 4.2 rule 4)."""
    rig.caller.body = {"ok": True}
    envelope = rig.call("test_list_entities", {"drawing_id": "d1"}, op_id="op-r", approved=True)
    assert isinstance(envelope, SuccessEnvelope)
    assert "confirm" not in rig.caller.calls[-1][3]


def test_port_surface_with_reconcile(rig: Rig) -> None:
    """T4 serves describe, call, preview, reconcile and read-back; unprofiled tools still refuse."""
    from eng_harness.ports import Reconciliation

    assert rig.port.supports_reconcile("test_add_entities") is True
    assert rig.port.supports_reconcile("test_list_entities") is False
    assert rig.port.supports_reconcile("test_nothing") is False
    assert rig.port.unreleased_tools() == {}
    with pytest.raises(ContractError) as unknown:
        asyncio.run(rig.port.reconcile("test_nothing", {}, op_id="op-1"))
    assert unknown.value.detail.code is ErrorCode.INVALID_ARGUMENT
    rig.caller.body = {"ok": True, "data": {"op_id": "op-1", "status": "applied"}}
    found = asyncio.run(rig.port.reconcile("test_add_entities", {"drawing_id": "d1", "items": [{"x": 1}]}, "op-1"))
    assert isinstance(found, Reconciliation)
    assert found.outcome == "applied"
    assert len(found.evidence) == 1
    rig.caller.body = {"ok": True, "data": {"issues": []}, "warnings": []}
    seen = asyncio.run(rig.port.read_back("test_add_entities", {"drawing_id": "d1", "items": [{"x": 1}]}))
    assert isinstance(seen, SuccessEnvelope)
    assert seen.summary == {}
    assert (
        asyncio.run(
            rig.port.read_back(
                "test_import_drawing",
                {"path": str(rig.run_dir / "plan.dxf"), "source_format": "dxf", "op_id": "op-2"},
            )
        )
        is None
    )
    with pytest.raises(ContractError):
        asyncio.run(rig.port.read_back("test_nothing", {}))
    preview = asyncio.run(
        rig.port.preview("test_add_entities", {"drawing_id": "d1", "items": [{"x": 1}], "op_id": "op-p"})
    )
    assert isinstance(preview, Preview)
    assert [item.id for item in preview.items] == ["test_add_entities"]
    assert preview.models == ()
    assert preview.diff_ref is None
    assert len(preview.items[0].refs) == 1
