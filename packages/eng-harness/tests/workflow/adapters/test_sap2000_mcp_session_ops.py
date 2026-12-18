"""SAP2000 session operations on the fake (plan 0018 T3; spec 0018 AC6, AC7, AC8, section 4.2).

The server process drives one SAP2000 instance for its whole life, so the session confirms the bound
instance was launched by this run's server (its lock record naming this server process, and a host
start time no earlier than the server's), locks it, opens the working copy with `sap_open_model`, and
ends only started instances. The adapter import is inside the test so a missing module fails the test.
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

from . import _sap2000_mcp_case as case

_START = 1_700_000_000_000
FIRST_PID = 4242  # the pid the fake binds (tests/fakes/sap2000_mcp/server.py)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _writes(control: Path) -> list[dict[str, Any]]:
    return [call for call in case.sap_calls(control) if call["tool"] in ("sap_open_model", "sap_save_model")]


async def _open(
    tmp_path: Path, config: ServersConfig, control: Path, clock: FixedClock, ids: SeededIdSource
) -> tuple[Any, ServerManager, case.SapLaunchInspector, ModelStateStore, Workspace]:
    """The session, its server, the inspector, the model-state store and the workspace, inside `async with`."""
    from eng_harness.adapters.sap2000_mcp._session_ops import SapMcpSession, server_workspace

    workspace = Workspace(root=tmp_path / "ws", classification=LocationClass.LOCAL)
    states = ModelStateStore(workspace, clock)
    run_dir = tmp_path / "run"
    inspector = case.SapLaunchInspector(control)
    guard = ProcessGuard(inspector, run_dir, host_exes=[case.SAP2000_EXE])
    locks = HostLocks(
        tmp_path / "locks", run_id="b701", engine=ProcessIdentity(os.getpid(), "t0", "python"), clock=clock
    )
    manager = ServerManager(config, run_dir, helpers=guard)
    session = SapMcpSession(
        sessions=manager,
        guard=guard,
        inspector=inspector,
        locks=locks,
        ids=ids,
        workspace=server_workspace(config.servers["sap2000"].args),
    )
    return session, manager, inspector, states, workspace


def test_working_copy_sdb(tmp_path: Path, control: Path) -> None:
    """AC6: a hidden instance is launched and locked, the copy opens by path, hashes match, units and
    the derived-from identity are recorded; save, restore and close_started keep launch ownership."""
    from eng_harness.adapters._identity import IdentityStore

    clock = FixedClock(_START)
    ids = SeededIdSource(b"session", clock)

    async def body() -> None:
        session, manager, inspector, states, workspace = await _open(
            tmp_path, case.make_sap2000_config(tmp_path, control), control, clock, ids
        )
        source = tmp_path / "model.SDB"
        source.write_bytes(b"model-v1")
        identity = IdentityStore(workspace=workspace, states=states, ids=ids)
        original = identity.resolve(source)
        assert original.derived_from is None
        async with manager:
            working = await session.working_copy(source, tmp_path / "run" / "copies", clock.now())
            assert working.path.suffix == ".SDB"
            assert working.path.read_bytes() == source.read_bytes()
            assert working.instance.pid == FIRST_PID
            assert working.instance.exe_name == "SAP2000.exe"
            assert working.instance.visible is False
            assert working.units == "kN_mm_C"  # the fake's present units, recorded at open
            assert working.server_model_id != ""  # the server's own id, evidence only (ADR-0032 stays authoritative)
            copied = identity.resolve(working.path)
            assert copied.derived_from == original.model_id
            held = session._locks.holder(
                "SAP2000", ProcessIdentity(working.instance.pid, working.instance.started_at, "SAP2000.exe")
            )
            assert held is not None
            assert held.run_id == "b701"  # the instance is locked by this run

            saved = await session.save()
            assert saved["saved_to"] == str(working.path)
            writes = _writes(control)
            assert [call["tool"] for call in writes] == ["sap_open_model", "sap_save_model"]
            assert all(call.get("op_id") for call in writes)  # AC8: every write carries its ledger op_id
            assert len({call["op_id"] for call in writes}) == len(writes)  # one op_id per call
            opened = next(call for call in case.sap_calls(control) if call["tool"] == "sap_open_model")
            assert opened["path"] == str(working.path)

            restored = await session.restore(working.path, _sha(working.path), working.instance, clock.now())
            assert restored.pid == FIRST_PID
            assert len([c for c in case.sap_calls(control) if c["tool"] == "sap_open_model"]) == 2

            sent = len(case.sap_calls(control))
            with pytest.raises(ContractError, match="hash") as refused:
                await session.restore(working.path, "0" * 64, working.instance, clock.now())
            assert refused.value.detail.code is ErrorCode.CONFLICT
            assert len(case.sap_calls(control)) == sent  # refused before any call

            inspector.running[5000] = ProcessIdentity(5000, "t9", case.SAP2000_EXE)  # foreign: never passed
            started = StartedInstance(working.instance.pid, working.instance.started_at, "SAP2000.exe", False)
            await session.close([started])
            assert inspector.terminated == [
                ProcessIdentity(working.instance.pid, working.instance.started_at, "SAP2000.exe")
            ]
            assert 5000 in inspector.running

    anyio.run(body)


def test_close_started_stops_server(tmp_path: Path, control: Path) -> None:
    """AC8: `close_started` ends the started hidden instance, leaves the run's foreign instance alone,
    and run end stops the server itself (a new run rebinds the same lock)."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"close", clock)

    async def body() -> None:
        session, manager, inspector, _states, _workspace = await _open(
            tmp_path, case.make_sap2000_config(tmp_path, control), control, clock, ids
        )
        source = tmp_path / "model.SDB"
        source.write_bytes(b"model-v1")
        async with manager:
            working = await session.working_copy(source, tmp_path / "run" / "copies", clock.now())
            inspector.running[5001] = ProcessIdentity(5001, "t9", case.SAP2000_EXE)
            started = StartedInstance(working.instance.pid, working.instance.started_at, "SAP2000.exe", False)
            await session.close([started])
            assert inspector.terminated == [
                ProcessIdentity(working.instance.pid, working.instance.started_at, "SAP2000.exe")
            ]
            assert 5001 in inspector.running
            assert not (tmp_path / "run" / "hosts" / "left_open.json").exists()
            lock_pid = int((tmp_path / "sap2000-mcp-fake.lock").read_text().strip())

        try:
            os.kill(lock_pid, 0)
        except OSError:
            pass
        else:
            pytest.fail("the server process is still alive after run end")

        control2 = tmp_path / "control2.json"
        control2.write_text(json.dumps({"faults": [], "seed": {}}))
        session2, manager2, _inspector2, _states2, _workspace2 = await _open(
            tmp_path, case.make_sap2000_config(tmp_path, control2), control2, clock, ids
        )
        async with manager2:
            assert session2 is not None  # a new run rebinds the lock the stopped server held
            reply = await manager2.call("sap2000", "main", "sap_get_server_info", {}, CallEffect.READ)
            assert not reply.is_error

    anyio.run(body)


def test_save_timeout_no_effect_restores_on_same_instance(tmp_path: Path, control: Path) -> None:
    """AC7: after a timeout with no effect the session is not lost: restore reopens the copy on the
    launched instance instead of launching a new one."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"timeout", clock)

    async def body() -> None:
        session, manager, _inspector, _states, _workspace = await _open(
            tmp_path, case.make_sap2000_config(tmp_path, control), control, clock, ids
        )
        source = tmp_path / "model.SDB"
        source.write_bytes(b"model-v1")
        async with manager:
            working = await session.working_copy(source, tmp_path / "run" / "copies", clock.now())
            case.arm_fault(control, "timeout_before_apply", "sap_save_model")
            before = manager.role_session("sap2000", "main")
            with pytest.raises(ContractError) as timed_out:
                await session.save()
            assert timed_out.value.detail.code is ErrorCode.TIMEOUT_NO_EFFECT
            assert manager.role_session("sap2000", "main") == before  # the transport held: no session loss
            restored = await session.restore(working.path, _sha(working.path), working.instance, clock.now())
            assert restored.pid == working.instance.pid  # same launched instance, no new launch

    anyio.run(body)


def test_save_timeout_unknown_outcome_carries_op_id(tmp_path: Path, control: Path) -> None:
    """AC7: a write lost in flight reconciles by op_id: the error carries the op_id that was sent."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"unknown", clock)

    async def body() -> None:
        session, manager, _inspector, _states, _workspace = await _open(
            tmp_path, case.make_sap2000_config(tmp_path, control), control, clock, ids
        )
        source = tmp_path / "model.SDB"
        source.write_bytes(b"model-v1")
        async with manager:
            _working = await session.working_copy(source, tmp_path / "run" / "copies", clock.now())
            case.arm_fault(control, "timeout_after_apply", "sap_save_model")
            with pytest.raises(ContractError) as lost:
                await session.save()
            assert lost.value.detail.code is ErrorCode.TIMEOUT_UNKNOWN_OUTCOME
            sent = next(call for call in case.sap_calls(control) if call["tool"] == "sap_save_model")
            assert lost.value.detail.op_id == sent["op_id"]

    anyio.run(body)


def test_attached_instance_never_replaced(tmp_path: Path, control: Path) -> None:
    """AC7: on an attached instance the working copy is never opened, replaced or closed: the refused
    `sap_open_model` is `PRECONDITION_FAILED` (`host_owned`), interim `CONFLICT`, and nothing else is sent."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"attached", clock)
    source = tmp_path / "model.SDB"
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
            tmp_path, case.make_sap2000_config(tmp_path, control), control, clock, ids
        )
        async with manager:
            with pytest.raises(ContractError) as refused:
                await session.open_model(source, None, clock.now())
            assert refused.value.detail.code is ErrorCode.CONFLICT  # interim host_owned (spec 0018 section 4.8)
            assert [call["tool"] for call in case.sap_calls(control)] == [
                "sap_get_server_info",
                "sap_open_model",
            ]  # the launch read, then the one refused write: nothing replaced

    anyio.run(body)


def _reply(code: str | None, message: str = "no", **fields: Any) -> types.CallToolResult:
    """An isError sap2000-mcp reply carrying the failure envelope (or a non-envelope text when `code` is None)."""
    body: dict[str, Any] = (
        {"ok": False, "error": {"code": code, "message": message, **fields}} if code is not None else {"unexpected": 1}
    )
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(body))],
        structured_content=body,
        is_error=True,
    )


def _mapped(code: str | None, seed: bytes = b"map", **fields: Any) -> Any:
    """The contract detail of a synthetic sap2000-mcp error reply."""
    from eng_harness.adapters._errors import ErrorReply
    from eng_harness.adapters.sap2000_mcp._errors import SapErrorMapper, parse_sap_error_reply

    reply = parse_sap_error_reply(_reply(code, **fields).model_dump(by_alias=True, mode="json"))
    assert isinstance(reply, ErrorReply)
    return SapErrorMapper(SeededIdSource(seed, FixedClock(_START))).map(
        reply, effect=CallEffect.WRITE, tool="sap_save_model", op_id="op-1"
    )


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("INVALID_ARGUMENT", ErrorCode.INVALID_ARGUMENT),
        ("OUT_OF_RANGE", ErrorCode.OUT_OF_RANGE),
        ("UNIT_MISMATCH", ErrorCode.UNIT_MISMATCH),
        ("NOT_FOUND", ErrorCode.NOT_FOUND),
        ("CONFLICT", ErrorCode.CONFLICT),
        ("CONFIRMATION_REQUIRED", ErrorCode.CONFIRMATION_REQUIRED),
        ("LIMIT_EXCEEDED", ErrorCode.LIMIT_EXCEEDED),
        ("NOT_SUPPORTED_BY_VERSION", ErrorCode.NOT_SUPPORTED_BY_VERSION),
        ("TIMEOUT_NO_EFFECT", ErrorCode.TIMEOUT_NO_EFFECT),
        ("HOST_NOT_CONNECTED", ErrorCode.HOST_NOT_CONNECTED),
        ("HOST_BUSY", ErrorCode.HOST_BUSY),
        ("HOST_WEDGED", ErrorCode.HOST_WEDGED),
        ("HOST_LOCKED", ErrorCode.HOST_LOCKED),
    ],
)
def test_error_table_passes_through(code: str, expected: ErrorCode) -> None:
    """Spec 0018 section 4.8: twin codes map 1:1 with the original code and message kept."""
    detail = _mapped(code, message="refused")
    assert detail.code is expected
    assert detail.message == f"{code}: refused"


@pytest.mark.parametrize(
    "precondition", ["model_open", "model_saved", "analysis_current", "units_verified", "local_workspace"]
)
def test_contract_preconditions_pass_through(precondition: str) -> None:
    """Spec 0018 section 4.8: the contract's own preconditions map 1:1."""
    detail = _mapped("PRECONDITION_FAILED", precondition=precondition)
    assert detail.code is ErrorCode.PRECONDITION_FAILED
    assert detail.precondition is not None
    assert detail.precondition.value == precondition


def test_interim_precondition_mapping() -> None:
    """Spec 0018 section 4.8: the minor-less preconditions map interim until the eng-contract minor lands."""
    assert _mapped("PRECONDITION_FAILED", precondition="model_unlocked").code is ErrorCode.HOST_LOCKED
    assert _mapped("PRECONDITION_FAILED", precondition="host_owned").code is ErrorCode.CONFLICT
    assert _mapped("PRECONDITION_FAILED", precondition="host_visible").code is ErrorCode.CONFLICT
    # Lane 9b: the real server emits model_path_ascii (run analysis on a non-ASCII model path); the
    # contract names no such precondition, so it maps as on etabs-mcp (HOST_ERROR, precondition kept).
    path_ascii = _mapped("PRECONDITION_FAILED", precondition="model_path_ascii")
    assert path_ascii.code is ErrorCode.HOST_ERROR
    assert path_ascii.host_code == "model_path_ascii"
    assert path_ascii.retryable is False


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
    detail = _mapped("HOST_ERROR", host_code="SapObject", host_method="Analysis", hint="retry later", field="path")
    assert (detail.host_code, detail.host_method, detail.hint, detail.field) == (
        "SapObject",
        "Analysis",
        "retry later",
        "path",
    )
    assert detail.retryable is False
    assert _mapped("HOST_ERROR", host_code=7).host_code == "7"  # the server sends ints as well as strings
    assert _mapped("NOT_FOUND", host_code="X").host_code is None  # kept on HOST_ERROR only (spec 0018 4.8)
    assert _mapped("NOT_FOUND", field="row").field == "row"
    assert isinstance(_mapped("NOT_FOUND").retryable, bool)
    assert _mapped("TIMEOUT_UNKNOWN_OUTCOME").op_id == "op-1"


def test_parse_ignores_success() -> None:
    """A success envelope is not an error reply."""
    from eng_harness.adapters.sap2000_mcp._errors import parse_sap_error_reply

    body = {"ok": True, "kind": "sap.file_write/1", "summary": {}, "data": {}, "complete": True}
    result = types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(body))], structured_content=body, is_error=False
    )
    assert parse_sap_error_reply(result.model_dump(by_alias=True, mode="json")) is None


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
    from eng_harness.adapters.sap2000_mcp._session_ops import SapMcpSession

    clock = FixedClock(_START)
    ids = SeededIdSource(b"stub", clock)
    body = {"ok": True, "kind": "sap.file_write/1", "summary": {}, "data": None, "complete": True}
    result = types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(body))], structured_content=body, is_error=False
    )
    inspector = case.SapLaunchInspector(control)
    session = SapMcpSession(
        sessions=_StubSessions(result),
        guard=ProcessGuard(inspector, tmp_path / "run", host_exes=[case.SAP2000_EXE]),
        inspector=inspector,
        locks=HostLocks(
            tmp_path / "locks", run_id="stub", engine=ProcessIdentity(os.getpid(), "t0", "python"), clock=clock
        ),
        ids=ids,
    )

    async def body_call() -> None:
        with pytest.raises(ContractError) as broken:
            await session._call("sap_save_model", {"op_id": "op-9"}, CallEffect.WRITE)
        assert broken.value.detail.code is ErrorCode.INTERNAL

    anyio.run(body_call)


def test_open_model_reuses_the_owned_live_instance(tmp_path: Path, control: Path) -> None:
    """Opening again on the owned live instance sends no second launch read: the instance is reused."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"reuse", clock)

    async def body() -> None:
        session, manager, _inspector, _states, _workspace = await _open(
            tmp_path, case.make_sap2000_config(tmp_path, control), control, clock, ids
        )
        source = tmp_path / "model.SDB"
        source.write_bytes(b"model-v1")
        async with manager:
            first = await session.open_model(source, None, clock.now())
            second = await session.open_model(source, first, clock.now())
            assert second == first
            assert [call["tool"] for call in case.sap_calls(control)] == [
                "sap_get_server_info",
                "sap_open_model",
                "sap_open_model",
            ]

    anyio.run(body)


def _instance_lock(tmp_path: Path) -> Path:
    """The fake's per-instance lock record for the bound pid, as the real server writes it."""
    return tmp_path / ".eng" / "state" / "locks" / f"instance-{FIRST_PID}.lock.json"


async def _start_fake(manager: ServerManager) -> None:
    """Start the fake server (it writes its instance lock record at bind before serving)."""
    reply = await manager.call("sap2000", "main", "sap_get_server_info", {}, CallEffect.READ)
    assert not reply.is_error


def _assert_nothing_recorded(session: Any, inspector: case.SapLaunchInspector) -> None:
    """A refused launch records nothing: no guard launch, no host lock, nothing terminated."""
    assert session._guard._launches == {}
    held = session._locks.holder("SAP2000", ProcessIdentity(FIRST_PID, inspector.host_started_at, case.SAP2000_EXE))
    assert held is None
    assert inspector.terminated == []


def test_launch_refused_without_lock_record(tmp_path: Path, control: Path) -> None:
    """A bound pid with no lock record naming this server is not adopted as launched (nothing recorded)."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"nolock", clock)

    async def body() -> None:
        session, manager, inspector, _states, _workspace = await _open(
            tmp_path, case.make_sap2000_config(tmp_path, control), control, clock, ids
        )
        async with manager:
            await _start_fake(manager)
            lock = _instance_lock(tmp_path)
            assert lock.is_file()  # the fake wrote the record the real server writes at bind
            lock.unlink()
            with pytest.raises(ContractError, match="launched instance not identified") as refused:
                await session.launch(clock.now())
            assert refused.value.detail.code is ErrorCode.CONFLICT
            _assert_nothing_recorded(session, inspector)

    anyio.run(body)


def test_launch_refused_for_another_servers_lock_record(tmp_path: Path, control: Path) -> None:
    """A lock record naming another server pid does not prove this run launched the instance."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"otherlock", clock)

    async def body() -> None:
        session, manager, inspector, _states, _workspace = await _open(
            tmp_path, case.make_sap2000_config(tmp_path, control), control, clock, ids
        )
        async with manager:
            await _start_fake(manager)
            lock = _instance_lock(tmp_path)
            record = json.loads(lock.read_text())
            record["server_pid"] = 999999
            lock.write_text(json.dumps(record))
            with pytest.raises(ContractError, match="launched instance not identified") as refused:
                await session.launch(clock.now())
            assert refused.value.detail.code is ErrorCode.CONFLICT
            _assert_nothing_recorded(session, inspector)

    anyio.run(body)


def test_launch_refused_when_host_started_before_server(tmp_path: Path, control: Path) -> None:
    """A host process older than this server process is the engineer's own instance, never adopted."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"olderhost", clock)

    async def body() -> None:
        session, manager, inspector, _states, _workspace = await _open(
            tmp_path, case.make_sap2000_config(tmp_path, control), control, clock, ids
        )
        inspector.host_started_at = "500"  # before the server inspector's "1000": already open
        async with manager:
            await _start_fake(manager)
            with pytest.raises(ContractError, match="launched instance not identified") as refused:
                await session.launch(clock.now())
            assert refused.value.detail.code is ErrorCode.CONFLICT
            _assert_nothing_recorded(session, inspector)

    anyio.run(body)


def test_launch_without_workspace_uses_creation_time_alone(tmp_path: Path, control: Path) -> None:
    """With no known server workspace the lock record is not consulted; the creation-time rule binds."""
    from eng_harness.adapters.sap2000_mcp._session_ops import SapMcpSession

    clock = FixedClock(_START)
    ids = SeededIdSource(b"nows", clock)

    async def body() -> None:
        _session, manager, inspector, _states, _workspace = await _open(
            tmp_path, case.make_sap2000_config(tmp_path, control), control, clock, ids
        )
        async with manager:
            await _start_fake(manager)
            _instance_lock(tmp_path).unlink()  # gone, and never read: the workspace is unknown here
            plain = SapMcpSession(
                sessions=manager,
                guard=_session._guard,
                inspector=inspector,
                locks=_session._locks,
                ids=ids,
                workspace=None,
            )
            opened = await plain.launch(clock.now())
            assert opened.pid == FIRST_PID

    anyio.run(body)


def test_launch_helpers_reject_garbage() -> None:
    """The bound-pid, status-field and section helpers refuse unusable replies before any state changes."""
    from eng_harness.adapters.sap2000_mcp._session_ops import _bound_pid, _required_str, _section

    ids = SeededIdSource(b"helpers", FixedClock(_START))
    missing: list[Mapping[str, Any]] = [{}, {"running_instances": []}, {"running_instances": [{}, {}]}]
    for info in missing:
        with pytest.raises(ContractError, match="launched instance") as refused:
            _bound_pid(info)
        assert refused.value.detail.code is ErrorCode.CONFLICT
    unusable: list[Mapping[str, Any]] = [
        {"running_instances": [{"pid": "4242"}]},
        {"running_instances": [{"pid": True}]},
    ]
    for info in unusable:
        with pytest.raises(ContractError, match="unusable") as refused:
            _bound_pid(info)
        assert refused.value.detail.code is ErrorCode.CONFLICT
    assert _bound_pid({"running_instances": [{"pid": 4242}]}) == 4242
    with pytest.raises(ContractError, match="no usable current_units") as refused:
        _required_str({}, "current_units", ids)
    assert refused.value.detail.code is ErrorCode.INTERNAL
    with pytest.raises(ContractError, match="no usable model_id") as refused:
        _required_str({"model_id": ""}, "model_id", ids)
    assert refused.value.detail.code is ErrorCode.INTERNAL
    with pytest.raises(ContractError, match="no usable data") as refused:
        _section({}, tool="sap_save_model", name="data", ids=ids)
    assert refused.value.detail.code is ErrorCode.INTERNAL
    assert _section({"data": {"a": 1}}, tool="sap_save_model", name="data", ids=ids) == {"a": 1}
