"""IDEA StatiCa load writes and joint loads on the synthetic fake (plan 0020 T7b/T7c; spec AC8, AC9).

The fake runs as a real process through the shared launcher (`tests/fakes/idea_statica/launch.py`).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import anyio
import pytest
from eng_contract.envelope import HostInfo, Provenance, SuccessEnvelope
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.kinds.basis import BasisField, DesignBasis
from eng_contract.store import LocationClass, ModelStateStore, ResultStore, Workspace
from fakes.idea_statica.launch import config as _fake_config
from fakes.idea_statica.launch import control as _fake_control
from fakes.idea_statica.launch import manager as _fake_manager
from fakes.idea_statica.launch import wrapper as _fake_wrapper
from pydantic import JsonValue

from eng_harness._kinds import HARNESS_KINDS
from eng_harness.adapters._identity import IdentityStore
from eng_harness.adapters.idea_statica_mcp import _loads as loads
from eng_harness.adapters.idea_statica_mcp._session_ops import IdeaHostPort
from eng_harness.servers import ServersConfig
from eng_harness.servers._hostlock import HostLocks
from eng_harness.servers._procinfo import ProcessIdentity

_START = 1_700_000_000_000
_MODEL = "mdl_01ARZ3NDEKTSV4RRFFQ69G5FAV"
_GUID = "00000000-0000-0000-0000-000000000001"


def _store(tmp_path: Path) -> ResultStore:
    workspace = Workspace(root=tmp_path / "store-ws", classification=LocationClass.LOCAL)
    clock = FixedClock(_START)
    return ResultStore(workspace, HARNESS_KINDS, SeededIdSource(b"idea-statica-loads", clock), clock)


def _row_ref(store: ResultStore) -> str:
    payload = cast(
        dict[str, JsonValue],
        {
            "sign_convention": "host_local/1",
            "rows": [
                {
                    "member": "B1",
                    "case": {"case": "DEAD", "case_type": "load_case"},
                    "end": "i",
                    "station_mm": 0.0,
                    "P_kN": 10.0,
                    "V2_kN": 1.0,
                    "V3_kN": -2.0,
                    "T_kNm": 0.5,
                    "M2_kNm": 3.0,
                    "M3_kNm": -4.0,
                }
            ],
        },
    )
    prov = Provenance(
        tool="harness",
        tool_version="1",
        host=HostInfo(program="ETABS", version="22", model_id=_MODEL, model_revision=1),
        inputs={},
        started_at="2026-01-01T00:00:00.000Z",
        duration_ms=0,
    )
    return store.put("forces.member_end/1", payload, prov).result_id


def _basis() -> DesignBasis:
    return DesignBasis(
        template=None,
        fields={
            "checks.readback_relative_tolerance_ratio": BasisField(
                value=0.001, unit="1", source="engineer:test@2026-01-01T00:00:00.000Z", confirmed=True, citation=None
            )
        },
    )


def _port(
    tmp_path: Path, manager: Any, route: str, files: dict[str, Path], store: ResultStore | None = None
) -> IdeaHostPort:
    clock = FixedClock(_START)
    ids = SeededIdSource(b"idea-statica-loads", clock)
    workspace = Workspace(root=tmp_path / "ws", classification=LocationClass.LOCAL)
    locks = HostLocks(tmp_path / "locks", run_id="t7", engine=ProcessIdentity(1, "t0", "python"), clock=clock)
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
        store=store,
    )


def _setup(tmp_path: Path, route: str, seed: dict[str, Any] | None = None) -> tuple[ServersConfig, Path]:
    ctl = _fake_control(tmp_path, [], seed)
    cfg = _fake_config(ctl, _fake_wrapper(tmp_path), route)
    original = tmp_path / "joint.ideaCon"
    original.write_bytes(b"synthetic ideaCon bytes (test fixture, not a model)")
    return cfg, original


def _confirmed_test_map() -> loads.LoadMap:
    """Test-only data, named as such: the shipped correspondence marked confirmed explicitly."""
    from dataclasses import replace

    shipped = loads.load_shipped_map()
    return replace(shipped, status="confirmed", source="test-only confirmed map (not shipped data)")


def _plan(rid: str) -> loads.LoadPlan:
    return loads.LoadPlan.model_validate(
        {
            "connection_id": _GUID,
            "member_map": {"B1": 1},
            "effects": [
                {
                    "name": "LE1",
                    "entries": [{"member": "B1", "position": 0, "row": {"$ref": f"{rid}#/rows/0"}}],
                }
            ],
        }
    )


def test_set_load_effects_writes_new_file(tmp_path: Path) -> None:
    """AC8: the write lands with an op_id, reads back clean, then save-as writes the new file."""
    cfg, original = _setup(tmp_path, "rest")
    store = _store(tmp_path)
    rid = _row_ref(store)

    async def body() -> None:
        async with _fake_manager(cfg, tmp_path) as mgr:
            port = _port(tmp_path, mgr, "rest", {"m": original})
            copy_key = await port.working_copy("m", tmp_path / "run" / "copies")
            await port.open(copy_key)
            result = await port.set_load_effects(
                copy_key,
                plan=_plan(rid),
                load_map=_confirmed_test_map(),
                source=store,
                current_revision=lambda _model_id: 1,
                basis=_basis(),
                op_id="op-loads-1",
            )
            assert result.op_id == "op-loads-1"
            assert result.issues == ()
            assert result.model_revision == 1
            assert result.tolerance_ratio == 0.001
            status = await port.status()
            assert status.model_revision == 1
            assert status.dirty is True

            bound_before = port.model_files(copy_key)[0]
            target, data = await port.save_as(copy_key)
            assert target.resolve() != bound_before.resolve()
            assert target.resolve().is_relative_to((tmp_path / "run").resolve())
            assert target.is_file()
            assert data["destination_path"].endswith(target.name)

    anyio.run(body)


def test_readback_mismatch_detected(tmp_path: Path) -> None:
    """AC8: a read-back differing beyond the basis tolerance raises the read-back issue."""
    seeded_wrong = {
        "connection_id": _GUID,
        "load_effect_name": "LE1",
        "member_id": 1,
        "position": 0,
        "n_kN": 999.0,
        "qy_kN": 1.0,
        "qz_kN": -2.0,
        "mx_kNm": 0.5,
        "my_kNm": 3.0,
        "mz_kNm": -4.0,
    }
    cfg, original = _setup(tmp_path, "legacy21", seed={"loads": [seeded_wrong]})
    store = _store(tmp_path)
    rid = _row_ref(store)

    async def body() -> None:
        async with _fake_manager(cfg, tmp_path) as mgr:
            port = _port(tmp_path, mgr, "legacy21", {"m": original})
            copy_key = await port.working_copy("m", tmp_path / "run" / "copies")
            await port.open(copy_key)
            result = await port.set_load_effects(
                copy_key,
                plan=_plan(rid),
                load_map=_confirmed_test_map(),
                source=store,
                current_revision=lambda _model_id: 1,
                basis=_basis(),
                op_id="op-loads-mismatch",
            )
            assert [issue.code for issue in result.issues] == ["READBACK_MISMATCH"]
            assert "n_kN" in result.issues[0].message
            # The issue is remembered for check_model, not silently kept (AC8).
            remembered = port.readback_issues(copy_key)
            assert [issue.code for issue in remembered] == ["READBACK_MISMATCH"]

    anyio.run(body)


def _link(bundle: Path, sha256: str, *, typical: bool) -> dict[str, Any]:
    member_map = [
        {
            "beam_segment_id": 1,
            "direction": [1.0, 0.0, 0.0],
            "frame": "B1",
            "idea_member": 1,
            "bearing": False,
            "position": 1.0,
        }
    ]
    return {
        "schema": "sasaah.idea-link/1",
        "idea_file": "joint.ideaCon",
        "connection_id": _GUID,
        "member_map": member_map,
        "typical": typical,
        "sources": [{"joint": "J1", "bundle_path": str(bundle), "bundle_sha256": sha256, "member_map": member_map}],
    }


def _sha256(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()


def test_joint_link_required(tmp_path: Path) -> None:
    """AC9: apply without a stored link is the server's NOT_FOUND naming the missing sidecar."""
    from eng_contract.errors import ContractError, ErrorCode

    cfg, original = _setup(tmp_path, "legacy21")

    async def body() -> None:
        async with _fake_manager(cfg, tmp_path) as mgr:
            port = _port(tmp_path, mgr, "legacy21", {"m": original})
            copy_key = await port.working_copy("m", tmp_path / "run" / "copies")
            await port.open(copy_key)
            with pytest.raises(ContractError) as caught:
                await port.apply_joint_loads(copy_key, connection_id=_GUID)
            assert caught.value.detail.code is ErrorCode.NOT_FOUND
            assert "sidecar" in caught.value.detail.message.lower()

    anyio.run(body)


def test_single_joint_typical_refused(tmp_path: Path) -> None:
    """AC9: a single-joint update against a typical connection is refused by the server."""
    from eng_contract.errors import ContractError, ErrorCode

    bundle = tmp_path / "bundle-j1.json"
    bundle.write_bytes(b"synthetic joint bundle j1")
    cfg, original = _setup(
        tmp_path, "rest", seed={"joint_link": _link(bundle, _sha256(bundle.read_bytes()), typical=True)}
    )

    async def body() -> None:
        async with _fake_manager(cfg, tmp_path) as mgr:
            port = _port(tmp_path, mgr, "rest", {"m": original})
            copy_key = await port.working_copy("m", tmp_path / "run" / "copies")
            await port.open(copy_key)
            with pytest.raises(ContractError) as caught:
                await port.apply_joint_loads(
                    copy_key, connection_id=_GUID, bundle_paths=[bundle], op_id="op-joint-typical"
                )
            assert caught.value.detail.code is ErrorCode.CONFLICT
            assert (await port.status()).model_revision == 0

    anyio.run(body)


def test_bundle_fingerprint_mismatch(tmp_path: Path) -> None:
    """AC9: a changed bundle is refused by the harness with CONFLICT before sending."""
    from eng_contract.errors import ContractError, ErrorCode

    bundle = tmp_path / "bundle-j1.json"
    bundle.write_bytes(b"synthetic joint bundle j1")
    cfg, original = _setup(
        tmp_path, "legacy21", seed={"joint_link": _link(bundle, _sha256(bundle.read_bytes()), typical=False)}
    )

    async def body() -> None:
        async with _fake_manager(cfg, tmp_path) as mgr:
            port = _port(tmp_path, mgr, "legacy21", {"m": original})
            copy_key = await port.working_copy("m", tmp_path / "run" / "copies")
            await port.open(copy_key)
            applied = await port.apply_joint_loads(
                copy_key, connection_id=_GUID, bundle_paths=[bundle], op_id="op-joint-1"
            )
            assert applied["op_id"] == "op-joint-1"
            assert (await port.status()).model_revision == 1

            bundle.write_bytes(b"synthetic joint bundle j1 TAMPERED")
            with pytest.raises(ContractError) as caught:
                await port.apply_joint_loads(copy_key, connection_id=_GUID, bundle_paths=[bundle], op_id="op-joint-2")
            assert caught.value.detail.code is ErrorCode.CONFLICT
            assert caught.value.detail.field == "bundle_paths"
            # Nothing was sent: the revision did not move.
            assert (await port.status()).model_revision == 1

    anyio.run(body)


def test_check_model_combines_server_and_readback_issues(tmp_path: Path) -> None:
    """Section 4.10: check_model = server idea_check_model issues plus read-back issues."""
    seeded_wrong = {
        "connection_id": _GUID,
        "load_effect_name": "LE1",
        "member_id": 1,
        "position": 0,
        "n_kN": 999.0,
        "qy_kN": 1.0,
        "qz_kN": -2.0,
        "mx_kNm": 0.5,
        "my_kNm": 3.0,
        "mz_kNm": -4.0,
    }
    bundle = tmp_path / "bundle-j1.json"
    bundle.write_bytes(b"synthetic joint bundle j1")
    cfg, original = _setup(
        tmp_path,
        "legacy21",
        seed={
            "loads": [seeded_wrong],
            "joint_link": _link(bundle, _sha256(bundle.read_bytes()), typical=False),
        },
    )
    store = _store(tmp_path)
    rid = _row_ref(store)

    async def body() -> None:
        async with _fake_manager(cfg, tmp_path) as mgr:
            port = _port(tmp_path, mgr, "legacy21", {"m": original}, store=store)
            copy_key = await port.working_copy("m", tmp_path / "run" / "copies")
            await port.open(copy_key)
            # The bundle changes on disk: only idea_check_model reports it stale (AC9).
            bundle.write_bytes(b"synthetic joint bundle j1 CHANGED")
            result = await port.set_load_effects(
                copy_key,
                plan=_plan(rid),
                load_map=_confirmed_test_map(),
                source=store,
                current_revision=lambda _model_id: 1,
                basis=_basis(),
                op_id="op-check-1",
            )
            assert [issue.code for issue in result.issues] == ["READBACK_MISMATCH"]

            checked = await port.check_model(copy_key)
            assert isinstance(checked, SuccessEnvelope)
            data = checked.data
            assert isinstance(data, dict)
            issues = data["issues"]
            assert isinstance(issues, list)
            codes: list[JsonValue] = []
            for issue in issues:
                assert isinstance(issue, dict)
                codes.append(issue["code"])
            assert "JOINT_LINK_STALE" in codes
            assert "READBACK_MISMATCH" in codes
            summary = data["summary"]
            assert isinstance(summary, dict)
            assert summary["clean"] is False
            errors = summary["errors"]
            assert isinstance(errors, int)
            assert not isinstance(errors, bool)
            assert errors >= 1

    anyio.run(body)
