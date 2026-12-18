"""The generic ToolPort against the synthetic fake (plan 0022 T3; spec 0022 AC4 to AC7).

The fake runs as a real server process through the harness launcher; the real engine path
(the real `ServerManager` with the real generic port) validates arguments against the fake's
live schemas, passes values through unchanged, gates `confirm` on an approval, and journals
a write before sending it. The adapter import is at the top so a missing module fails the test.
"""

import json
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import anyio
from eng_contract.canonical import payload_sha256
from eng_contract.envelope import FailureEnvelope, SuccessEnvelope
from eng_contract.errors import ErrorCode
from eng_contract.ids import SeededIdSource
from eng_contract.store import ResultStore
from mcp import types

from eng_harness.adapters._args import HostTarget
from eng_harness.adapters._ledger import WriteLedger
from eng_harness.adapters.generic_mcp._profile import load_profile
from eng_harness.adapters.generic_mcp._toolport import GenericToolPort
from eng_harness.ports import ServerCheck
from eng_harness.servers import CallEffect, ServerManager, ServersConfig

FAKE = Path(__file__).resolve().parents[2] / "fakes" / "generic_mcp"
TARGET = HostTarget(product="test-mcp", pid=4242)  # the fake's bound instance (tests/fakes/generic_mcp/server.py)


def _config(tmp_path: Path, control: Path) -> ServersConfig:
    """One generic-mcp section with the single `main` role driving the fake (spec 0022 section 4.3)."""
    return ServersConfig.model_validate(
        {
            "servers": {
                "test": {
                    "adapter": "generic-mcp",
                    "command": sys.executable,
                    "args": [str(FAKE / "server.py")],
                    "env": {"GENERIC_MCP_FAKE_CONTROL": str(control)},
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


def _profile() -> Any:
    """The reviewed T2 test profile."""
    return load_profile((FAKE / "profile.toml").read_text(encoding="utf-8"), "profile.toml")


def _schemas() -> dict[str, Any]:
    """The declared input schemas the fake serves (tests/fakes/generic_mcp/schemas.json)."""
    documented = json.loads((FAKE / "schemas.json").read_text(encoding="utf-8"))
    return {tool["name"]: tool["input_schema"] for tool in documented["tools"]}


class SpyCaller:
    """Record each host call and what the ledger held when it was sent; delegate to the manager."""

    def __init__(self, manager: ServerManager, ledger: WriteLedger) -> None:
        self.calls: list[tuple[str, str, str, dict[str, Any], CallEffect]] = []
        self.ledger_at_send: list[str] = []
        self._manager, self._ledger = manager, ledger

    async def call(
        self, server: str, role: str, tool: str, arguments: Mapping[str, Any], effect: CallEffect
    ) -> types.CallToolResult:
        self.calls.append((server, role, tool, dict(arguments), effect))
        self.ledger_at_send.append(self._ledger.path.read_text() if self._ledger.path.exists() else "")
        return await self._manager.call(server, role, tool, arguments, effect)


class Rig:
    """A generic ToolPort over the real manager against the fake, in a temporary run folder."""

    def __init__(
        self,
        config: ServersConfig,
        manager: ServerManager,
        store: ResultStore,
        run_dir: Path,
        ids: SeededIdSource,
        clock: Any,
    ) -> None:
        self.run_dir = run_dir
        self.ledger = WriteLedger(run_dir)
        self.caller = SpyCaller(manager, self.ledger)
        self.store, self.ids = store, ids
        profile = _profile()
        self.port = GenericToolPort(
            profile=profile,
            schemas=_schemas(),
            target=TARGET,
            config=config,
            server="test",
            caller=self.caller,
            store=store,
            ledger=self.ledger,
            clock=clock,
            ids=ids,
            check=ServerCheck(
                server="test",
                build="test+abc",
                min_build="",
                fingerprint=profile.fingerprint,
                expected_fingerprint=profile.fingerprint,
                ok=True,
                reason=None,
            ),
            allowed_roots=(run_dir,),
        )


def _payload(rig: Rig, envelope: SuccessEnvelope) -> Any:
    """The stored payload of a success envelope."""
    return rig.store.payload(envelope.result_id)


async def _open(rig: Rig, path: str | None = None) -> str:
    """Open a drawing through the port; fail the test on anything but success."""
    if path is None:
        path = str(rig.run_dir / "plan.dxf")
    envelope = await rig.port.call(
        "test_open_drawing", {"path": path, "drawing_units": "mm"}, op_id=rig.ids.new_ulid(), model=None
    )
    assert isinstance(envelope, SuccessEnvelope)
    drawing_id = _payload(rig, envelope)["value"]["data"]["drawing_id"]
    assert isinstance(drawing_id, str)
    return drawing_id


def test_schema_violation_refused(
    tmp_path: Path, control: Path, store: ResultStore, run_dir: Path, ids: SeededIdSource, clock: Any
) -> None:
    """AC4: arguments that violate the live inputSchema fail INVALID_ARGUMENT with the path; nothing is sent."""

    async def body() -> None:
        config = _config(tmp_path, control)
        manager = ServerManager(config, tmp_path / "run")
        async with manager:
            rig = Rig(config, manager, store, run_dir, ids, clock)
            drawing_id = await _open(rig)
            failed = await rig.port.call(
                "test_list_entities", {"drawing_id": drawing_id, "limit": 5001}, op_id="op-bad", model=None
            )
            assert isinstance(failed, FailureEnvelope)
            assert failed.error.code is ErrorCode.INVALID_ARGUMENT
            assert failed.error.field == "limit"
            missing = await rig.port.call("test_list_entities", {}, op_id="op-bad-2", model=None)
            assert isinstance(missing, FailureEnvelope)
            assert missing.error.code is ErrorCode.INVALID_ARGUMENT
            assert [call[2] for call in rig.caller.calls] == ["test_open_drawing"]  # nothing sent after the open
            assert not rig.ledger.path.exists()  # and nothing journaled

    anyio.run(body)


def test_valid_arguments_passed(
    tmp_path: Path, control: Path, store: ResultStore, run_dir: Path, ids: SeededIdSource, clock: Any
) -> None:
    """AC4: valid arguments are sent exactly as validated, on the role that serves the tool's class."""

    async def body() -> None:
        config = _config(tmp_path, control)
        manager = ServerManager(config, tmp_path / "run")
        async with manager:
            rig = Rig(config, manager, store, run_dir, ids, clock)
            drawing_id = await _open(rig)
            assert rig.caller.calls == [
                (
                    "test",
                    "main",
                    "test_open_drawing",
                    {"path": str(run_dir / "plan.dxf"), "drawing_units": "mm"},
                    CallEffect.READ,
                )
            ]
            listed = await rig.port.call(
                "test_list_entities",
                {"drawing_id": drawing_id, "limit": 200, "offset": 0},
                op_id="op-r-2",
                model=None,
            )
            assert isinstance(listed, SuccessEnvelope)
            assert rig.caller.calls[-1] == (
                "test",
                "main",
                "test_list_entities",
                {"drawing_id": drawing_id, "limit": 200, "offset": 0},
                CallEffect.READ,
            )
            assert not rig.ledger.path.exists()  # a read journals nothing

    anyio.run(body)


def test_values_pass_through(
    tmp_path: Path, control: Path, store: ResultStore, run_dir: Path, ids: SeededIdSource, clock: Any
) -> None:
    """AC5: suffixed reply values travel unchanged; the generic path performs no conversion."""

    async def body() -> None:
        config = _config(tmp_path, control)
        manager = ServerManager(config, tmp_path / "run")
        async with manager:
            rig = Rig(config, manager, store, run_dir, ids, clock)
            drawing_id = await _open(rig)
            listed = await rig.port.call("test_list_entities", {"drawing_id": drawing_id}, op_id="op-r-3", model=None)
            assert isinstance(listed, SuccessEnvelope)
            # the fake's seeded entities, exactly as served (tests/fakes/generic_mcp/server.py)
            assert _payload(rig, listed)["value"]["data"]["items"] == [
                {
                    "entity_type": "LINE",
                    "handle": "E1",
                    "layer": "Walls",
                    "length_mm": 6000.0,
                    "x_mm": 0.0,
                    "y_mm": 0.0,
                },
                {
                    "entity_type": "LINE",
                    "handle": "E2",
                    "layer": "Walls",
                    "length_mm": 5000.0,
                    "x_mm": 6000.0,
                    "y_mm": 0.0,
                },
                {
                    "entity_type": "TEXT",
                    "handle": "E3",
                    "height_mm": 250.0,
                    "layer": "Notes",
                    "x_mm": 1000.0,
                    "y_mm": 1000.0,
                },
            ]
            checked = await rig.port.call(
                "test_check_model", {"drawing_id": drawing_id, "tolerance_mm": 1.0}, op_id="op-r-4", model=None
            )
            assert isinstance(checked, SuccessEnvelope)
            assert _payload(rig, checked)["value"]["data"]["issues"] == []

    anyio.run(body)


def test_confirm_only_under_approval(
    tmp_path: Path, control: Path, store: ResultStore, run_dir: Path, ids: SeededIdSource, clock: Any
) -> None:
    """AC6: a write without an approval sends no confirm and the refusal passes through; with one it sends it."""

    async def body() -> None:
        config = _config(tmp_path, control)
        manager = ServerManager(config, tmp_path / "run")
        async with manager:
            rig = Rig(config, manager, store, run_dir, ids, clock)
            drawing_id = await _open(rig)
            refused = await rig.port.call(
                "test_add_entities",
                {"drawing_id": drawing_id, "items": [{"entity_type": "LINE", "x_mm": 1.0}], "op_id": "op-w-1"},
                op_id="op-w-1",
                model=None,
            )
            assert isinstance(refused, FailureEnvelope)
            assert refused.error.code is ErrorCode.HOST_ERROR
            assert refused.error.host_code == "CONFIRMATION_REQUIRED"
            assert "confirm" not in rig.caller.calls[-1][3]
            added = await rig.port.call(
                "test_add_entities",
                {"drawing_id": drawing_id, "items": [{"entity_type": "LINE", "x_mm": 2.0}]},
                op_id="op-w-2",
                model=None,
                approved=True,
            )
            assert isinstance(added, SuccessEnvelope)
            sent = rig.caller.calls[-1][3]
            assert sent["confirm"] is True
            assert sent["op_id"] == "op-w-2"  # the journaled op_id is injected before validation

    anyio.run(body)


def test_write_journaled_before_send(
    tmp_path: Path, control: Path, store: ResultStore, run_dir: Path, ids: SeededIdSource, clock: Any
) -> None:
    """AC7: a write's ledger entry with its op_id is on disk before the send; a ledger failure sends nothing."""

    async def body() -> None:
        config = _config(tmp_path, control)
        manager = ServerManager(config, tmp_path / "run")
        async with manager:
            rig = Rig(config, manager, store, run_dir, ids, clock)
            drawing_id = await _open(rig)
            rig.ledger.path.parent.write_text("not a folder", encoding="utf-8")
            failed = await rig.port.call(
                "test_add_entities",
                {"drawing_id": drawing_id, "items": [{"entity_type": "LINE"}], "op_id": "op-j-1"},
                op_id="op-j-1",
                model=None,
                approved=True,
            )
            assert isinstance(failed, FailureEnvelope)
            assert failed.error.code is ErrorCode.INTERNAL
            assert failed.error.incident_id is not None
            assert [call[2] for call in rig.caller.calls] == ["test_open_drawing"]  # the write was never sent
            rig.ledger.path.parent.unlink()
            sent_args: dict[str, Any] = {
                "drawing_id": drawing_id,
                "items": [{"entity_type": "LINE"}],
                "op_id": "op-j-2",
            }
            envelope = await rig.port.call("test_add_entities", sent_args, op_id="op-j-2", model=None, approved=True)
            assert isinstance(envelope, SuccessEnvelope)
            [line] = rig.caller.ledger_at_send[-1].splitlines()  # the entry was on disk when the host was called
            row = json.loads(line)
            assert (row["op_id"], row["tool"]) == ("op-j-2", "test_add_entities")
            assert row["args_sha256"] == payload_sha256(sent_args)
            assert row["target"] == {"product": "test-mcp", "pid": 4242}
            assert row["pre_image_ref"] is None
            assert sorted(row) == ["args_sha256", "op_id", "pre_image_ref", "sent_at", "target", "tool"]
            assert row["sent_at"] >= envelope.provenance.started_at

    anyio.run(body)
