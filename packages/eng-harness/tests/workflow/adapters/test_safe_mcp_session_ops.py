"""SAFE session operations on the fake (plan 0017 T3; spec 0017 AC6, AC7, AC8, section 4.2).

The server process drives one SAFE instance for its whole life, so the session confirms the bound
instance by before/after snapshot around `safe_get_server_info`, locks it, opens the working copy
with `safe_open_model`, and ends only started instances. The adapter import is inside the test so
a missing module fails the test.
"""

import hashlib
import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.store import LocationClass, ModelStateStore, Workspace
from mcp import types

from eng_harness.servers import CallEffect, ServerManager, ServersConfig
from eng_harness.servers._guard import ProcessGuard, Sessions, StartedInstance
from eng_harness.servers._hostlock import HostLocks
from eng_harness.servers._procinfo import ProcessIdentity

from . import _safe_mcp_case as case

_START = 1_700_000_000_000
FIRST_PID = 4242  # the pid the fake binds (tests/fakes/safe_mcp/server.py)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _writes(control: Path) -> list[dict[str, Any]]:
    return [call for call in case.safe_calls(control) if call["tool"] in ("safe_open_model", "safe_save_model")]


async def _open(
    tmp_path: Path, config: ServersConfig, control: Path, clock: FixedClock, ids: SeededIdSource
) -> tuple[Any, ServerManager, case.SafeLaunchInspector, ModelStateStore, Workspace]:
    """The session, its server, the inspector, the model-state store and the workspace, inside `async with`."""
    from eng_harness.adapters.safe_mcp._session_ops import SafeMcpSession

    workspace = Workspace(root=tmp_path / "ws", classification=LocationClass.LOCAL)
    states = ModelStateStore(workspace, clock)
    run_dir = tmp_path / "run"
    inspector = case.SafeLaunchInspector(control)
    guard = ProcessGuard(inspector, run_dir, host_exes=[case.SAFE_EXE])
    locks = HostLocks(
        tmp_path / "locks", run_id="b696", engine=ProcessIdentity(os.getpid(), "t0", "python"), clock=clock
    )
    manager = ServerManager(config, run_dir, helpers=guard)
    session = SafeMcpSession(sessions=manager, guard=guard, inspector=inspector, locks=locks, ids=ids)
    return session, manager, inspector, states, workspace


def test_working_copy_fdb(tmp_path: Path, control: Path) -> None:
    """AC6: a hidden instance is launched and locked, the copy opens by path, hashes match, units and
    the derived-from identity are recorded; save, restore and close_started keep launch ownership."""
    from eng_harness.adapters._identity import IdentityStore

    clock = FixedClock(_START)
    ids = SeededIdSource(b"session", clock)

    async def body() -> None:
        session, manager, inspector, states, workspace = await _open(
            tmp_path, case.make_safe_config(tmp_path, control), control, clock, ids
        )
        source = tmp_path / "model.FDB"
        source.write_bytes(b"model-v1")
        identity = IdentityStore(workspace=workspace, states=states, ids=ids)
        original = identity.resolve(source)
        assert original.derived_from is None
        async with manager:
            working = await session.working_copy(source, tmp_path / "run" / "copies", clock.now())
            assert working.path.suffix == ".FDB"
            assert working.path.read_bytes() == source.read_bytes()
            assert working.instance.pid == FIRST_PID
            assert working.instance.exe_name == "SAFE.exe"
            assert working.instance.visible is False
            assert working.units == "kN_m_C"  # the fake's present units, recorded at open
            assert working.server_model_id != ""  # the server's own id, evidence only (ADR-0032 stays authoritative)
            copied = identity.resolve(working.path)
            assert copied.derived_from == original.model_id
            held = session._locks.holder(
                "SAFE", ProcessIdentity(working.instance.pid, working.instance.started_at, "SAFE.exe")
            )
            assert held is not None
            assert held.run_id == "b696"  # the instance is locked by this run

            saved = await session.save()
            assert saved["saved_to"] == str(working.path)
            writes = _writes(control)
            assert [call["tool"] for call in writes] == ["safe_open_model", "safe_save_model"]
            assert all(call.get("op_id") for call in writes)  # AC8: every write carries its ledger op_id
            assert len({call["op_id"] for call in writes}) == len(writes)  # one op_id per call
            opened = next(call for call in case.safe_calls(control) if call["tool"] == "safe_open_model")
            assert opened["path"] == str(working.path)

            restored = await session.restore(working.path, _sha(working.path), working.instance, clock.now())
            assert restored.pid == FIRST_PID
            assert len([c for c in case.safe_calls(control) if c["tool"] == "safe_open_model"]) == 2

            sent = len(case.safe_calls(control))
            with pytest.raises(ContractError, match="hash") as refused:
                await session.restore(working.path, "0" * 64, working.instance, clock.now())
            assert refused.value.detail.code is ErrorCode.CONFLICT
            assert len(case.safe_calls(control)) == sent  # refused before any call

            inspector.running[5000] = ProcessIdentity(5000, "t9", case.SAFE_EXE)  # foreign: never passed, never touched
            started = StartedInstance(working.instance.pid, working.instance.started_at, "SAFE.exe", False)
            await session.close([started])
            assert inspector.terminated == [
                ProcessIdentity(working.instance.pid, working.instance.started_at, "SAFE.exe")
            ]
            assert 5000 in inspector.running

    anyio.run(body)


def test_save_timeout_no_effect_restores_on_same_instance(tmp_path: Path, control: Path) -> None:
    """AC7: after a timeout with no effect the session is not lost: restore reopens the copy on the
    launched instance instead of launching a new one."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"timeout", clock)

    async def body() -> None:
        session, manager, _inspector, _states, _workspace = await _open(
            tmp_path, case.make_safe_config(tmp_path, control), control, clock, ids
        )
        source = tmp_path / "model.FDB"
        source.write_bytes(b"model-v1")
        async with manager:
            working = await session.working_copy(source, tmp_path / "run" / "copies", clock.now())
            case.arm_fault(control, "timeout_before_apply", "safe_save_model")
            before = manager.role_session("safe", "main")
            with pytest.raises(ContractError) as timed_out:
                await session.save()
            assert timed_out.value.detail.code is ErrorCode.TIMEOUT_NO_EFFECT
            assert manager.role_session("safe", "main") == before  # the transport held: no session loss
            restored = await session.restore(working.path, _sha(working.path), working.instance, clock.now())
            assert restored.pid == working.instance.pid  # same launched instance, no new launch

    anyio.run(body)


def test_save_timeout_unknown_outcome_carries_op_id(tmp_path: Path, control: Path) -> None:
    """AC8: a write lost in flight reconciles by op_id: the error carries the op_id that was sent."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"unknown", clock)

    async def body() -> None:
        session, manager, _inspector, _states, _workspace = await _open(
            tmp_path, case.make_safe_config(tmp_path, control), control, clock, ids
        )
        source = tmp_path / "model.FDB"
        source.write_bytes(b"model-v1")
        async with manager:
            _working = await session.working_copy(source, tmp_path / "run" / "copies", clock.now())
            case.arm_fault(control, "timeout_after_apply", "safe_save_model")
            with pytest.raises(ContractError) as lost:
                await session.save()
            assert lost.value.detail.code is ErrorCode.TIMEOUT_UNKNOWN_OUTCOME
            sent = next(call for call in case.safe_calls(control) if call["tool"] == "safe_save_model")
            assert lost.value.detail.op_id == sent["op_id"]

    anyio.run(body)


def test_attached_instance_never_replaced(tmp_path: Path, control: Path) -> None:
    """AC7: on an attached instance the working copy is never opened, replaced or closed: the refused
    `safe_open_model` is `PRECONDITION_FAILED` (`host_owned`), interim `CONFLICT`, and nothing else is sent."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"attached", clock)
    source = tmp_path / "model.FDB"
    source.write_bytes(b"model-v1")
    control.write_text(
        json.dumps(
            {
                "faults": [],
                "seed": {
                    "model_open": True,
                    "model_path": str(source),
                    "model_id": "mdl_fake0007",
                    "model_revision": 3,
                },
                "attached": True,
            }
        )
    )

    async def body() -> None:
        session, manager, _inspector, _states, _workspace = await _open(
            tmp_path, case.make_safe_config(tmp_path, control), control, clock, ids
        )
        async with manager:
            with pytest.raises(ContractError) as refused:
                await session.open_model(source, None, clock.now())
            assert refused.value.detail.code is ErrorCode.CONFLICT  # interim host_owned (spec 0017 section 4.7)
            assert [call["tool"] for call in case.safe_calls(control)] == [
                "safe_get_server_info",
                "safe_open_model",
            ]  # the launch read, then the one refused write: nothing replaced

    anyio.run(body)


def _reply(code: str | None, message: str = "no", **fields: Any) -> types.CallToolResult:
    """An isError safe-mcp reply carrying the failure envelope (or a non-envelope text when `code` is None)."""
    body: dict[str, Any] = (
        {"ok": False, "error": {"code": code, "message": message, **fields}} if code is not None else {"unexpected": 1}
    )
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(body))],
        structured_content=body,
        is_error=True,
    )


def _mapped(code: str | None, seed: bytes = b"map", **fields: Any) -> Any:
    """The contract detail of a synthetic safe-mcp error reply."""
    from eng_harness.adapters._errors import ErrorReply
    from eng_harness.adapters.safe_mcp._session_ops import SafeErrorMapper, parse_safe_error_reply

    reply = parse_safe_error_reply(_reply(code, **fields).model_dump(by_alias=True, mode="json"))
    assert isinstance(reply, ErrorReply)
    return SafeErrorMapper(SeededIdSource(seed, FixedClock(_START))).map(
        reply, effect=CallEffect.WRITE, tool="safe_save_model", op_id="op-1"
    )


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("INVALID_ARGUMENT", ErrorCode.INVALID_ARGUMENT),
        ("NOT_FOUND", ErrorCode.NOT_FOUND),
        ("CONFLICT", ErrorCode.CONFLICT),
        ("CONFIRMATION_REQUIRED", ErrorCode.CONFIRMATION_REQUIRED),
        ("HOST_LOCKED", ErrorCode.HOST_LOCKED),
        ("HOST_BUSY", ErrorCode.HOST_BUSY),
        ("NOT_SUPPORTED_BY_VERSION", ErrorCode.NOT_SUPPORTED_BY_VERSION),
        ("TIMEOUT_NO_EFFECT", ErrorCode.TIMEOUT_NO_EFFECT),
    ],
)
def test_error_table_passes_through(code: str, expected: ErrorCode) -> None:
    """Spec 0017 section 4.7: twin codes map 1:1 with the original code and message kept."""
    detail = _mapped(code, message="refused")
    assert detail.code is expected
    assert detail.message == f"{code}: refused"


@pytest.mark.parametrize(
    "precondition", ["model_open", "model_saved", "analysis_current", "units_verified", "local_workspace"]
)
def test_contract_preconditions_pass_through(precondition: str) -> None:
    """Spec 0017 section 4.7: the contract's own preconditions map 1:1."""
    detail = _mapped("PRECONDITION_FAILED", precondition=precondition)
    assert detail.code is ErrorCode.PRECONDITION_FAILED
    assert detail.precondition is not None
    assert detail.precondition.value == precondition


def test_interim_precondition_mapping() -> None:
    """Spec 0017 section 4.7: the minor-less preconditions map interim until the eng-contract minor lands."""
    assert _mapped("PRECONDITION_FAILED", precondition="model_unlocked").code is ErrorCode.HOST_LOCKED
    assert _mapped("PRECONDITION_FAILED", precondition="host_owned").code is ErrorCode.CONFLICT
    ascii_detail = _mapped("PRECONDITION_FAILED", precondition="model_path_ascii", field="other")
    assert ascii_detail.code is ErrorCode.INVALID_ARGUMENT
    assert ascii_detail.field == "model"
    host_detail = _mapped("PRECONDITION_FAILED", precondition="host_visible")
    # Spec 0017 section 4.7: host_visible is unreachable with the v1 allowlist; if ever seen it is
    # INTERNAL with an incident id (lane 12; the interim HOST_ERROR mapping is gone).
    assert host_detail.code is ErrorCode.INTERNAL
    assert host_detail.incident_id


def test_unmapped_replies_are_internal_with_incident() -> None:
    """Unknown codes, unknown preconditions and non-envelope texts are INTERNAL with a new incident id."""
    first = _mapped("SOME_FUTURE_CODE")
    assert first.code is ErrorCode.INTERNAL
    assert first.incident_id
    again = _mapped("PRECONDITION_FAILED", b"other", precondition="something_new")
    assert again.incident_id not in (None, first.incident_id)
    assert _mapped(None).code is ErrorCode.INTERNAL


def test_carried_fields() -> None:
    """The error keeps its hint, field, host code and method; an unknown outcome keeps the call's op_id."""
    detail = _mapped("HOST_ERROR", host_code="CsiApi", host_method="SapObject", hint="retry later", field="path")
    assert (detail.host_code, detail.host_method, detail.hint, detail.field) == (
        "CsiApi",
        "SapObject",
        "retry later",
        "path",
    )
    assert detail.retryable is False
    assert _mapped("HOST_ERROR", host_code=7).host_code == "7"  # the server sends ints as well as strings
    assert _mapped("NOT_FOUND", host_code="X").host_code is None  # kept on HOST_ERROR only (spec 0017 4.7)
    assert _mapped("NOT_FOUND", field="row").field == "row"
    assert isinstance(_mapped("NOT_FOUND").retryable, bool)
    assert _mapped("TIMEOUT_UNKNOWN_OUTCOME").op_id == "op-1"


def test_server_retryable_expected_and_received_survive() -> None:
    """Lane 12 (review 6.2): the server's retryable flag decides a HOST_ERROR (its transient COM
    codes can be retryable), and structured expected/received reach the contract detail."""
    retryable = _mapped("HOST_ERROR", retryable=True)
    assert retryable.retryable is True
    assert _mapped("HOST_ERROR", retryable=False).retryable is False
    detail = _mapped("LIMIT_EXCEEDED", expected=5000, received=6000)
    assert detail.expected == {"value": 5000}  # wrapped as the object the contract requires
    assert detail.received == 6000
    structured = _mapped("OUT_OF_RANGE", expected={"max": 10}, received={"got": 99})
    assert structured.expected == {"max": 10}
    assert structured.received == {"got": 99}


def test_parse_ignores_success() -> None:
    """A success envelope is not an error reply."""
    from eng_harness.adapters.safe_mcp._session_ops import parse_safe_error_reply

    body = {"ok": True, "kind": "safe.file_write/1", "summary": {}, "data": {}, "complete": True}
    result = types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(body))], structured_content=body, is_error=False
    )
    assert parse_safe_error_reply(result.model_dump(by_alias=True, mode="json")) is None


class _StubSessions(Sessions):
    """A canned role: the session's reply mapping without a server process."""

    def __init__(self, result: types.CallToolResult) -> None:
        self._result = result

    def role_session(self, server: str, role: str) -> int:
        """The launch-ownership counter, always zero here."""
        return 0

    async def call(
        self, server: str, role: str, tool: str, arguments: Mapping[str, Any], effect: CallEffect
    ) -> types.CallToolResult:
        """The canned reply, ignoring the call."""
        return self._result


def test_call_rejects_an_unusable_success(tmp_path: Path, control: Path) -> None:
    """A success reply without data is INTERNAL: the session never acts on a reply it cannot read."""
    from eng_harness.adapters.safe_mcp._session_ops import SafeMcpSession

    clock = FixedClock(_START)
    ids = SeededIdSource(b"stub", clock)
    body = {"ok": True, "kind": "safe.file_write/1", "summary": {}, "data": None, "complete": True}
    result = types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(body))], structured_content=body, is_error=False
    )
    inspector = case.SafeLaunchInspector(control)
    session = SafeMcpSession(
        sessions=_StubSessions(result),
        guard=ProcessGuard(inspector, tmp_path / "run", host_exes=[case.SAFE_EXE]),
        inspector=inspector,
        locks=HostLocks(
            tmp_path / "locks", run_id="stub", engine=ProcessIdentity(os.getpid(), "t0", "python"), clock=clock
        ),
        ids=ids,
    )

    async def body_call() -> None:
        with pytest.raises(ContractError) as broken:
            await session._call("safe_save_model", {"op_id": "op-9"}, CallEffect.WRITE)
        assert broken.value.detail.code is ErrorCode.INTERNAL

    anyio.run(body_call)


def test_open_model_reuses_the_owned_live_instance(tmp_path: Path, control: Path) -> None:
    """Opening again on the owned live instance sends no second launch read: the instance is reused."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"reuse", clock)

    async def body() -> None:
        session, manager, _inspector, _states, _workspace = await _open(
            tmp_path, case.make_safe_config(tmp_path, control), control, clock, ids
        )
        source = tmp_path / "model.FDB"
        source.write_bytes(b"model-v1")
        async with manager:
            first = await session.open_model(source, None, clock.now())
            second = await session.open_model(source, first, clock.now())
            assert second == first
            assert [call["tool"] for call in case.safe_calls(control)] == [
                "safe_get_server_info",
                "safe_open_model",
                "safe_open_model",
            ]

    anyio.run(body)


def test_launch_binds_instance_started_by_the_server_check(tmp_path: Path, control: Path) -> None:
    """The server check starts the server (and its instance) before the first launch: the launch binds
    the instance it names although no process is new at the snapshot (lane 18 footing walk)."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"prelaunched", clock)

    async def body() -> None:
        session, manager, _inspector, _states, _workspace = await _open(
            tmp_path, case.make_safe_config(tmp_path, control), control, clock, ids
        )
        source = tmp_path / "model.FDB"
        source.write_bytes(b"model-v1")
        async with manager:
            await manager.call("safe", "main", "safe_get_server_info", {}, CallEffect.READ)  # the server check
            opened = await session.open_model(source, None, clock.now())
            assert opened.pid == FIRST_PID
            held = session._locks.holder("SAFE", ProcessIdentity(opened.pid, opened.started_at, opened.exe_name))
            assert held is not None  # adopted means bound: locked by this run
            assert [call["tool"] for call in case.safe_calls(control)] == [
                "safe_get_server_info",
                "safe_get_server_info",
                "safe_open_model",
            ]

    anyio.run(body)


def _before(started_at: str) -> str:
    """The start stamp just before `started_at` in its own shape (a FILETIME decimal, or POSIX boot:ticks)."""
    prefix, separator, tail = started_at.rpartition(":")
    if separator and tail.isdigit():
        return f"{prefix}:{int(tail) - 1}"
    return str(int(started_at) - 1)


def test_launch_refuses_instance_started_before_the_server(tmp_path: Path, control: Path) -> None:
    """An instance that predates this run's server role process (opened by hand) is never adopted: the
    launch refuses `CONFLICT`, and the instance is neither locked nor recorded as launched."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"handopened", clock)

    async def body() -> None:
        session, manager, inspector, _states, _workspace = await _open(
            tmp_path, case.make_safe_config(tmp_path, control), control, clock, ids
        )
        source = tmp_path / "model.FDB"
        source.write_bytes(b"model-v1")
        async with manager:
            await manager.call("safe", "main", "safe_get_server_info", {}, CallEffect.READ)  # the server check
            since = manager.role_started_at("safe", "main")
            assert since is not None
            hand_opened = ProcessIdentity(FIRST_PID, _before(since), case.SAFE_EXE)
            inspector.running[FIRST_PID] = hand_opened  # running before the role process started
            with pytest.raises(ContractError, match="launched instance not identified") as refused:
                await session.open_model(source, None, clock.now())
            assert refused.value.detail.code is ErrorCode.CONFLICT
            assert session._locks.holder("SAFE", hand_opened) is None
            assert session._guard._launches == {}
            assert [call["tool"] for call in case.safe_calls(control)] == [
                "safe_get_server_info",
                "safe_get_server_info",
            ]  # the check and the launch read only: nothing was opened on the refused instance

    anyio.run(body)


def test_launch_helpers_reject_garbage() -> None:
    """The bound-pid, status-field and section helpers refuse unusable replies before any state changes."""
    from eng_harness.adapters.safe_mcp._session_ops import _bound_pid, _required_str, _section

    ids = SeededIdSource(b"helpers", FixedClock(_START))
    missing: list[Mapping[str, Any]] = [{}, {"running_instances": []}, {"running_instances": [{}, {}]}]
    for info in missing:
        with pytest.raises(ContractError, match="launched instance") as refused:
            _bound_pid(info)
        assert refused.value.detail.code is ErrorCode.CONFLICT
    unusable: list[Mapping[str, Any]] = [
        {"running_instances": [{"pid": "4242"}]},
        {"running_instances": [{"pid": True}]},
        {"running_instances": [{"pid": 0}]},  # lane 12: the server's unknown-pid sentinel is not a pid
        {"running_instances": [{"pid": -1}]},
    ]
    for info in unusable:
        with pytest.raises(ContractError, match="unusable") as refused:
            _bound_pid(info)
        assert refused.value.detail.code is ErrorCode.CONFLICT
    assert _bound_pid({"running_instances": [{"pid": 4242}]}) == 4242
    with pytest.raises(ContractError, match="no usable present_units") as refused:
        _required_str({}, "present_units", ids)
    assert refused.value.detail.code is ErrorCode.INTERNAL
    with pytest.raises(ContractError, match="no usable model_id") as refused:
        _required_str({"model_id": ""}, "model_id", ids)
    assert refused.value.detail.code is ErrorCode.INTERNAL
    with pytest.raises(ContractError, match="no usable summary") as refused:
        _section({}, tool="safe_save_model", name="summary", ids=ids)
    assert refused.value.detail.code is ErrorCode.INTERNAL
    assert _section({"summary": {"a": 1}}, tool="safe_save_model", name="summary", ids=ids) == {"a": 1}
