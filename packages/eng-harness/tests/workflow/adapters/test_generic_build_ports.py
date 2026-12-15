"""The generic-mcp dispatch of `build_ports` over the synthetic generic fake (plan 0022 T8; spec 0022 AC15, AC16).

One `adapter = "generic-mcp"` section wires the profiled `GenericToolPort` lazily (no process at wiring time) and a
run host port with no host program. The fake's profile is not packaged under `profiles/`; the tests monkeypatch the
profile-text lookup (`_generic_profile_text`) to read the fake's own `profile.toml`, leaving no test data in `src/`.
"""

import json
import sys
from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.envelope import SuccessEnvelope
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.store import LocationClass, ResultStore, Workspace

from eng_harness import adapters
from eng_harness.adapters import build_ports
from eng_harness.adapters.generic_mcp._profile import load_profile
from eng_harness.errors import NotImplementedGap
from eng_harness.servers import ServersConfig

FAKE = Path(__file__).resolve().parents[2] / "fakes" / "generic_mcp"


def _config(control: Path, command: str | None = None) -> ServersConfig:
    """One generic-mcp section with the single `main` role driving the fake (spec 0022 section 4.3)."""
    return ServersConfig.model_validate(
        {
            "servers": {
                "test": {
                    "adapter": "generic-mcp",
                    "command": command if command is not None else sys.executable,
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


def _build(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    ids: SeededIdSource,
    clock: FixedClock,
    config: ServersConfig | None = None,
    profile_text: str | None = None,
) -> Any:
    """`build_ports` over the fake section, with the profile lookup pointed at the fake's test profile."""
    text = profile_text if profile_text is not None else (FAKE / "profile.toml").read_text(encoding="utf-8")
    monkeypatch.setattr(adapters, "_generic_profile_text", lambda _name: text, raising=False)
    workspace = Workspace(root=tmp_path / "ws-build", classification=LocationClass.LOCAL)
    return build_ports(
        config if config is not None else _config(control),
        workspace,
        store,
        run_dir,
        clock,
        ids,
        lock_dir=tmp_path / "locks",
    )


def _payload(store: ResultStore, envelope: SuccessEnvelope) -> Any:
    """The stored payload of a success envelope."""
    return store.payload(envelope.result_id)


def test_generic_section_wires_profiled_port(
    tmp_path: Path,
    control: Path,
    monkeypatch: pytest.MonkeyPatch,
    store: ResultStore,
    run_dir: Path,
    ids: SeededIdSource,
    clock: FixedClock,
) -> None:
    """AC15: a profiled read describes and calls through `build_ports`, and a profiled write is journaled."""

    async def body() -> None:
        ports = _build(monkeypatch, tmp_path, control, store, run_dir, ids, clock)
        assert not (run_dir / "servers").exists()  # wiring starts no process (AC16)
        async with ports:
            info = await ports.tool_port.describe("test_list_entities")
            assert (info.name, info.effect, info.host_key) == ("test_list_entities", "read", "test")
            opened = await ports.tool_port.call(
                "test_open_drawing",
                {"path": str(run_dir / "plan.dxf"), "drawing_units": "mm"},
                op_id=ids.new_ulid(),
                model=None,
            )
            assert isinstance(opened, SuccessEnvelope)
            drawing_id = _payload(store, opened)["value"]["data"]["drawing_id"]
            listed = await ports.tool_port.call(
                "test_list_entities", {"drawing_id": drawing_id}, op_id=ids.new_ulid(), model=None
            )
            assert isinstance(listed, SuccessEnvelope)
            items = _payload(store, listed)["value"]["data"]["items"]
            assert [item["handle"] for item in items] == ["E1", "E2", "E3"]
            write_op = ids.new_ulid()
            added = await ports.tool_port.call(
                "test_add_entities",
                {"drawing_id": drawing_id, "items": [{"entity_type": "LINE", "x_mm": 1.0}]},
                op_id=write_op,
                model=None,
                approved=True,
            )
            assert isinstance(added, SuccessEnvelope)
            [line] = (run_dir / "adapter" / "ops.jsonl").read_text(encoding="utf-8").splitlines()
            row = json.loads(line)
            assert (row["op_id"], row["tool"]) == (write_op, "test_add_entities")

    anyio.run(body)


def test_unprofiled_tool_refused_through_build_ports(
    tmp_path: Path,
    control: Path,
    monkeypatch: pytest.MonkeyPatch,
    store: ResultStore,
    run_dir: Path,
    ids: SeededIdSource,
    clock: FixedClock,
) -> None:
    """AC15: an unprofiled tool gives INVALID_ARGUMENT naming the tool, and no process starts or receives anything."""

    async def body() -> None:
        ports = _build(monkeypatch, tmp_path, control, store, run_dir, ids, clock)
        async with ports:
            with pytest.raises(ContractError) as described:
                await ports.tool_port.describe("test_delete_everything")
            detail = described.value.detail
            assert detail.code is ErrorCode.INVALID_ARGUMENT
            assert detail.field == "tool"
            assert "test_delete_everything" in detail.message
            with pytest.raises(ContractError) as called:
                await ports.tool_port.call("test_delete_everything", {}, op_id="op-x", model=None)
            assert called.value.detail.code is ErrorCode.INVALID_ARGUMENT
            assert "test_delete_everything" in called.value.detail.message
            assert not (run_dir / "servers").exists()  # no process started, so the fake received nothing
            assert not (run_dir / "adapter" / "ops.jsonl").exists()

    anyio.run(body)


def test_generic_host_port_has_no_host_program(
    tmp_path: Path,
    control: Path,
    monkeypatch: pytest.MonkeyPatch,
    store: ResultStore,
    run_dir: Path,
    ids: SeededIdSource,
    clock: FixedClock,
) -> None:
    """AC16: preflight is the generic build check and acquire/release take no lock.

    The fake's profile carries `[session]` (plan 0022 T9), so the host port is the drawing-session
    port: an unbound model locates to `None` instead of the G-0022-H1 gap, which now remains only
    for a profile without `[session]` (`test_generic_host_port_without_session_keeps_gap` below).
    The fake's live handshake version is the MCP SDK's (empty for an unversioned `Server`), not the
    profile's "0.1.0", so the check cannot be `ok`; its fingerprint still matches the profile, and
    the reason names the version (as in `test_session.py::test_generic_build_mismatch_stops_run`).
    """

    async def body() -> None:
        ports = _build(monkeypatch, tmp_path, control, store, run_dir, ids, clock)
        profile = load_profile((FAKE / "profile.toml").read_text(encoding="utf-8"), "profile.toml")
        async with ports:
            [check] = await ports.host_port.preflight({})
            assert check.server == "test"
            assert check.ok is False
            assert check.reason == "serverInfo version is not the pinned one"
            assert check.fingerprint == check.expected_fingerprint == profile.fingerprint
            assert ports.host_port.session_epoch("test") == ports.servers.session_epoch("test")
            lease = await ports.host_port.acquire("test")
            assert lease.host_key == "test"
            assert lease.lease_id
            await ports.host_port.release(lease)
            lock_dir = tmp_path / "locks"
            assert not lock_dir.exists() or not [p for p in lock_dir.rglob("*") if p.is_file()]
            assert await ports.host_port.started_instances("test") == []
            await ports.host_port.close_started("test", [])
            assert await ports.host_port.locate("plan.dxf") is None

    anyio.run(body)


def test_generic_host_port_without_session_keeps_gap(
    tmp_path: Path,
    control: Path,
    monkeypatch: pytest.MonkeyPatch,
    store: ResultStore,
    run_dir: Path,
    ids: SeededIdSource,
    clock: FixedClock,
) -> None:
    """AC16: a profile with no `[session]` table keeps the gap host port: locate is gap G-0022-H1."""

    async def body() -> None:
        text = (FAKE / "profile.toml").read_text(encoding="utf-8").split("\n[session]")[0]
        ports = _build(monkeypatch, tmp_path, control, store, run_dir, ids, clock, profile_text=text)
        async with ports:
            assert await ports.host_port.started_instances("test") == []
            with pytest.raises(NotImplementedGap) as gap:
                await ports.host_port.locate("plan.dxf")
            assert gap.value.evidence == ("G-0022-H1",)
            assert gap.value.code.value == "NOT_IMPLEMENTED"

    anyio.run(body)


def test_generic_preflight_start_failure_is_unchecked(
    tmp_path: Path,
    control: Path,
    monkeypatch: pytest.MonkeyPatch,
    store: ResultStore,
    run_dir: Path,
    ids: SeededIdSource,
    clock: FixedClock,
) -> None:
    """A server that cannot start is one unchecked `ServerCheck` (`ok=False` with the reason), not an exception."""

    async def body() -> None:
        ports = _build(
            monkeypatch,
            tmp_path,
            control,
            store,
            run_dir,
            ids,
            clock,
            config=_config(control, command=str(tmp_path / "no-such-command")),
        )
        async with ports:
            [check] = await ports.host_port.preflight({"test": "minimum-build"})
            assert check.server == "test"
            assert check.ok is False
            assert check.reason
            assert "cannot start" in check.reason
            assert check.min_build == "minimum-build"
            assert check.fingerprint == check.expected_fingerprint == ""

    anyio.run(body)
