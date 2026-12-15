"""IDEA StatiCa working copy and path guards (plan 0020 T6; spec 0020 AC4, section 4.10)."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.store import LocationClass, ModelStateStore, Workspace
from fakes.idea_statica.launch import config as _fake_config
from fakes.idea_statica.launch import control as _fake_control
from fakes.idea_statica.launch import manager as _fake_manager
from fakes.idea_statica.launch import set_faults as _set_faults
from fakes.idea_statica.launch import wrapper as _fake_wrapper

from eng_harness.adapters._identity import IdentityStore
from eng_harness.adapters.idea_statica_mcp._session_ops import (
    IdeaHostPort,
    file_sha256,
    make_working_copy,
    new_out_path,
    require_inside_run,
    server_path,
)
from eng_harness.servers import CallEffect as _CallEffect
from eng_harness.servers import ServerManager, ServersConfig
from eng_harness.servers._hostlock import HostLocks as _HostLocks
from eng_harness.servers._procinfo import ProcessIdentity as _ProcessIdentity

_START = 1_700_000_000_000


def _identity(tmp_path: Path) -> IdentityStore:
    workspace = Workspace(root=tmp_path / "ws", classification=LocationClass.LOCAL)
    clock = FixedClock(_START)
    return IdentityStore(
        workspace=workspace,
        states=ModelStateStore(workspace, clock),
        ids=SeededIdSource(b"idea-statica-session", clock),
    )


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_working_copy_hash(tmp_path: Path) -> None:
    """AC4: the copy lands in the run folder with the original's hash and a derived identity."""
    run_dir = tmp_path / "run"
    original = tmp_path / "joint.ideaCon"
    original.write_bytes(b"synthetic ideaCon bytes (test fixture, not a model)")
    identity = _identity(tmp_path)
    original_resolution = identity.resolve(original)

    dest, resolution = make_working_copy(identity, original, run_dir / "copies", run_dir)

    assert dest.resolve().is_relative_to(run_dir.resolve())
    assert file_sha256(dest) == _sha(original) == _sha(dest)
    assert resolution.derived_from == original_resolution.model_id
    assert resolution.model_id != original_resolution.model_id
    # A second copy to the same folder is refused, never overwritten.
    with pytest.raises(ContractError) as caught:
        make_working_copy(identity, original, run_dir / "copies", run_dir)
    assert caught.value.detail.code is ErrorCode.CONFLICT


def test_out_path_new_and_distinct(tmp_path: Path) -> None:
    """AC4: `out_path` is a new file inside the run folder, distinct from `path`, every time."""
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    path = run_dir / "a.ideaCon"
    path.write_bytes(
        b"{}",
    )

    out = new_out_path(path, run_dir)
    assert out.resolve() != path.resolve()
    assert out.resolve().is_relative_to(run_dir.resolve())
    assert not out.exists()

    out.write_bytes(b"{}")
    again = new_out_path(path, run_dir)
    assert again.resolve() != path.resolve()
    assert again.resolve() != out.resolve()
    assert not again.exists()


def test_no_path_outside_run_folder(tmp_path: Path) -> None:
    """AC4: every path passed to the server lies inside the run folder."""
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    inside = run_dir / "copies" / "joint.ideaCon"
    inside.parent.mkdir(parents=True)
    inside.write_bytes(b"{}")
    assert require_inside_run(inside, run_dir) == inside.resolve()
    assert server_path(inside, run_dir) == str(inside.resolve())

    outside = tmp_path / "elsewhere" / "joint.ideaCon"
    outside.parent.mkdir()
    outside.write_bytes(b"{}")
    with pytest.raises(ContractError) as caught:
        require_inside_run(outside, run_dir)
    assert caught.value.detail.code is ErrorCode.INVALID_ARGUMENT
    assert caught.value.detail.field == "path"
    with pytest.raises(ContractError) as caught_server:
        server_path(outside, run_dir)
    assert caught_server.value.detail.code is ErrorCode.INVALID_ARGUMENT
    # The working-copy source may live outside (the engineer's file); the copy may not.
    identity = _identity(tmp_path)
    with pytest.raises(ContractError) as caught_copy:
        make_working_copy(identity, outside, tmp_path / "elsewhere-copy", run_dir)
    assert caught_copy.value.detail.code is ErrorCode.INVALID_ARGUMENT


# --- Session rules against the synthetic fake as a real process (AC5, AC6, AC12) ---

_GUID = "00000000-0000-0000-0000-000000000001"


def _port(tmp_path: Path, manager: ServerManager, route: str, files: dict[str, Path]) -> IdeaHostPort:
    clock = FixedClock(_START)
    ids = SeededIdSource(b"idea-statica-session-rules", clock)
    workspace = Workspace(root=tmp_path / "ws", classification=LocationClass.LOCAL)
    locks = _HostLocks(tmp_path / "locks", run_id="t6", engine=_ProcessIdentity(1, "t0", "python"), clock=clock)
    return IdeaHostPort(
        identity=IdentityStore(workspace=workspace, states=ModelStateStore(workspace, clock), ids=ids),
        sessions=manager,
        locks=locks,
        clock=clock,
        ids=ids,
        run_dir=tmp_path / "run",
        files=files,
        route=route,
        service_url="http://127.0.0.1:5000" if route == "rest" else None,
    )


def _setup(tmp_path: Path, route: str, faults: list[dict[str, Any]]) -> tuple[Path, ServersConfig, Path]:
    ctl = _fake_control(tmp_path, faults)
    cfg = _fake_config(ctl, _fake_wrapper(tmp_path), route)
    original = tmp_path / "joint.ideaCon"
    original.write_bytes(b"synthetic ideaCon bytes (test fixture, not a model)")
    run_dir = tmp_path / "run"
    copy_path, _ = make_working_copy(_identity(tmp_path), original, run_dir / "copies", run_dir)
    return ctl, cfg, copy_path


def _load_item(name: str) -> dict[str, object]:
    return {
        "connection_id": _GUID,
        "load_effect_name": name,
        "member_id": 1,
        "position": 0,
        "n_kN": 10.0,
        "qy_kN": 1.0,
        "qz_kN": -2.0,
        "mx_kNm": 0.5,
        "my_kNm": 3.0,
        "mz_kNm": -4.0,
    }


def test_legacy21_route_requires_host(tmp_path: Path) -> None:
    """AC5: legacy21 with an absent IDEA version or a non-live open is HOST_NOT_CONNECTED, closed."""
    ctl, cfg, copy_path = _setup(tmp_path, "legacy21", [{"fault": "host_absent", "tool": "idea_open_project"}])

    async def body() -> None:
        async with _fake_manager(cfg, tmp_path) as mgr:
            port = _port(tmp_path, mgr, "legacy21", {"m": copy_path})
            with pytest.raises(ContractError) as caught:
                await port.open("m")
            assert caught.value.detail.code is ErrorCode.HOST_NOT_CONNECTED
            assert port.open_model_key is None
            assert (await port.status()).is_open is False
            # Absent selected version surfaces at the readiness check the same way.
            _set_faults(ctl, [{"fault": "host_absent", "tool": "idea_get_server_info"}])
            with pytest.raises(ContractError) as caught_info:
                await port.open("m")
            assert caught_info.value.detail.code is ErrorCode.HOST_NOT_CONNECTED
            assert (await port.status()).is_open is False

    anyio.run(body)


def test_rest_route_requires_ready_service(tmp_path: Path) -> None:
    """AC5: rest-signed service never ready / unreachable service_url is HOST_NOT_CONNECTED."""
    ctl, cfg, copy_path = _setup(tmp_path, "rest", [{"fault": "service_unreachable", "tool": "idea_get_server_info"}])

    async def body() -> None:
        async with _fake_manager(cfg, tmp_path) as mgr:
            port = _port(tmp_path, mgr, "rest", {"m": copy_path})
            with pytest.raises(ContractError) as caught:
                await port.open("m")
            assert caught.value.detail.code is ErrorCode.HOST_NOT_CONNECTED
            assert (await port.status()).is_open is False
            _set_faults(ctl, [{"fault": "service_unreachable", "tool": "idea_open_project"}])
            with pytest.raises(ContractError) as caught_open:
                await port.open("m")
            assert caught_open.value.detail.code is ErrorCode.HOST_NOT_CONNECTED
            assert (await port.status()).is_open is False

    anyio.run(body)


def test_single_open_conflict(tmp_path: Path) -> None:
    """AC6: a second open is CONFLICT and sends nothing (an armed fault stays pending)."""
    ctl, cfg, copy_path = _setup(tmp_path, "legacy21", [])

    async def body() -> None:
        async with _fake_manager(cfg, tmp_path) as mgr:
            port = _port(tmp_path, mgr, "legacy21", {"m": copy_path})
            await port.open("m")
            _set_faults(ctl, [{"fault": "host_absent", "tool": "idea_open_project"}])
            with pytest.raises(ContractError) as caught:
                await port.open("m")
            assert caught.value.detail.code is ErrorCode.CONFLICT
            assert port.open_model_key == "m"
            await port.close_project()
            # The fault was never consumed by the refused second open: it fires now.
            with pytest.raises(ContractError) as caught_next:
                await port.open("m")
            assert caught_next.value.detail.code is ErrorCode.HOST_NOT_CONNECTED

    anyio.run(body)


def test_close_dirty_requires_confirm(tmp_path: Path) -> None:
    """AC6: closing a dirty project without approval is CONFIRMATION_REQUIRED (field confirm)."""
    _ctl, cfg, copy_path = _setup(tmp_path, "rest", [])

    async def body() -> None:
        async with _fake_manager(cfg, tmp_path) as mgr:
            port = _port(tmp_path, mgr, "rest", {"m": copy_path})
            await port.open("m")
            await port.call_tool(
                "idea_set_load_effects",
                {"items": [_load_item("LE-DIRTY")], "op_id": "op-dirty-1"},
                _CallEffect.WRITE,
                op_id="op-dirty-1",
            )
            assert (await port.status()).dirty is True
            with pytest.raises(ContractError) as caught:
                await port.close_project()
            assert caught.value.detail.code is ErrorCode.CONFIRMATION_REQUIRED
            assert caught.value.detail.field == "confirm"
            assert (await port.status()).is_open is True
            closed = await port.close_project(approved=True)
            assert closed["closed"] is True
            assert (await port.status()).is_open is False

    anyio.run(body)


def test_status_revision_lifecycle(tmp_path: Path) -> None:
    """AC12: model_id stable; revision bumps once per write; dirty clears only on check_model;
    analysis_current clears on every write (the server lifecycle, read through the port)."""
    _ctl, cfg, copy_path = _setup(tmp_path, "legacy21", [])

    async def body() -> None:
        async with _fake_manager(cfg, tmp_path) as mgr:
            port = _port(tmp_path, mgr, "legacy21", {"m": copy_path})
            await port.open("m")
            first = await port.status()
            assert first.model_id is not None
            assert first.model_revision == 0
            assert first.dirty is False
            assert first.analysis_current is False

            await port.call_tool(
                "idea_set_load_effects",
                {"items": [_load_item("LE-1")], "op_id": "op-life-1"},
                _CallEffect.WRITE,
                op_id="op-life-1",
            )
            written = await port.status()
            assert written.model_id == first.model_id
            assert written.model_revision == 1
            assert written.dirty is True
            assert written.analysis_current is False

            await port.call_tool("idea_run_calculation", {"wait": True}, _CallEffect.WRITE)
            calculated = await port.status()
            assert calculated.model_id == first.model_id
            assert calculated.model_revision == 1
            assert calculated.analysis_current is True

            await port.call_tool(
                "idea_set_load_effects",
                {"items": [_load_item("LE-2")], "op_id": "op-life-2"},
                _CallEffect.WRITE,
                op_id="op-life-2",
            )
            rewritten = await port.status()
            assert rewritten.model_id == first.model_id
            assert rewritten.model_revision == 2
            assert rewritten.analysis_current is False
            assert rewritten.dirty is True  # a write never clears dirty

            await port.call_tool("idea_check_model", {}, _CallEffect.READ)
            checked = await port.status()
            assert checked.dirty is False  # only check_model clears dirty
            assert checked.model_revision == 2
            assert port.last_status is not None
            assert port.last_status.model_id == first.model_id

    anyio.run(body)


def test_hostport_file_methods(tmp_path: Path) -> None:
    """Section 4.10: acquire/locate/model_state/read_units/save/restore/save_as/started (T6)."""
    _ctl, cfg, _copy_path = _setup(tmp_path, "rest", [])

    async def body() -> None:
        async with _fake_manager(cfg, tmp_path) as mgr:
            # The port binds the engineer's original; working_copy stages the run copy.
            original = tmp_path / "joint.ideaCon"
            port = _port(tmp_path, mgr, "rest", {"m": original})
            lease = await port.acquire("idea")
            assert lease.host_key == "idea"
            copy_key = await port.working_copy("m", tmp_path / "run" / "copies2")
            await port.release(lease)

            instance = await port.open(copy_key)
            held = await port.locate(copy_key)
            assert held is not None
            assert held.instance_id == instance.instance_id
            assert await port.locate("m") is None  # the original itself is not open
            state = await port.model_state(copy_key, instance.instance_id)
            assert state.loaded is True
            assert state.file_sha256 == _sha(port.model_files(copy_key)[0])
            units = await port.read_units(copy_key, instance.instance_id)
            assert units.loaded is True
            assert units.present == "kN,kN.m,mm,MPa,deg"

            saved = await port.save(copy_key, "baseline")
            assert saved.file_sha256 == state.file_sha256
            restored = await port.restore(copy_key, saved)
            assert restored.instance_id == instance.instance_id
            wrong = saved.model_copy(update={"file_sha256": "0" * 64})
            with pytest.raises(ContractError) as caught_restore:
                await port.restore(copy_key, wrong)
            assert caught_restore.value.detail.code is ErrorCode.CONFLICT

            target, data = await port.save_as(copy_key)
            assert data["destination_path"].endswith(".ideaCon")
            assert target.resolve() != port.model_files("m")[0].resolve()
            assert target.is_file()
            assert port.identity_store.resolve(target).model_id == saved.model_id

            started = await port.started_instances("idea")
            assert len(started) == 1
            assert started[0].pid is not None
            assert started[0].pid >= 1
            assert started[0].program == "idea"

    anyio.run(body)
