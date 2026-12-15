"""IDEA StatiCa tool port and `build_ports` dispatch (plan 0020 T9a/T9b; spec 0020 AC7, AC8, AC10, AC11, AC15).

The synthetic fake runs as a real process through the shared launcher
(`tests/fakes/idea_statica/launch.py`). Load tests pass a map marked confirmed explicitly
(test-only data, named as such); the packaged map is owner-unconfirmed (IG-2, L4).
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import anyio
import pytest
from eng_contract.envelope import FailureEnvelope, HostInfo, Provenance, SuccessEnvelope
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.kinds.basis import BasisField, DesignBasis
from eng_contract.store import LocationClass, ModelStateStore, ResultStore, Workspace
from fakes.idea_statica.launch import config as _fake_config
from fakes.idea_statica.launch import control as _fake_control
from fakes.idea_statica.launch import manager as _fake_manager
from fakes.idea_statica.launch import wrapper as _fake_wrapper
from pydantic import JsonValue

from eng_harness._kinds import HARNESS_KINDS
from eng_harness.adapters import build_ports
from eng_harness.adapters._identity import IdentityStore
from eng_harness.adapters._ledger import WriteLedger
from eng_harness.adapters.idea_statica_mcp import _loads as loads
from eng_harness.adapters.idea_statica_mcp._errors import IdeaStaticaErrorMapper
from eng_harness.adapters.idea_statica_mcp._session_ops import IdeaHostPort
from eng_harness.adapters.idea_statica_mcp._toolport import IdeaStaticaBinder, IdeaStaticaToolPort
from eng_harness.ports import ServerCheck
from eng_harness.servers._hostlock import HostLocks
from eng_harness.servers._procinfo import ProcessIdentity

_START = 1_700_000_000_000
_MODEL = "mdl_01ARZ3NDEKTSV4RRFFQ69G5FAV"
_GUID = "00000000-0000-0000-0000-000000000001"


def _confirmed_test_map() -> loads.LoadMap:
    """Test-only data, named as such: the shipped correspondence marked confirmed explicitly."""
    shipped = loads.load_shipped_map()
    return replace(shipped, status="confirmed", source="test-only confirmed map (not shipped data)")


def _store(tmp_path: Path) -> ResultStore:
    workspace = Workspace(root=tmp_path / "store-ws", classification=LocationClass.LOCAL)
    clock = FixedClock(_START)
    return ResultStore(workspace, HARNESS_KINDS, SeededIdSource(b"idea-statica-toolport", clock), clock)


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
            ),
            "connection.design_code": BasisField(
                value="synthetic-code",
                unit=None,
                source="engineer:test@2026-01-01T00:00:00.000Z",
                confirmed=True,
                citation=None,
            ),
        },
    )


def _check() -> ServerCheck:
    return ServerCheck(
        server="idea",
        build="test-build",
        min_build="",
        fingerprint="d" * 64,
        expected_fingerprint="d" * 64,
        ok=True,
        reason=None,
    )


def _plan_args(rid: str, model_key: str) -> dict[str, JsonValue]:
    return cast(
        dict[str, JsonValue],
        {
            "model": model_key,
            "connection_id": _GUID,
            "member_map": {"B1": 1},
            "effects": [
                {"name": "LE1", "entries": [{"member": "B1", "position": 0, "row": {"$ref": f"{rid}#/rows/0"}}]}
            ],
        },
    )


class _Rig:
    """The fake process, host port and hand-wired tool port of one test."""

    def __init__(self, tmp_path: Path, route: str = "rest") -> None:
        tmp_path.mkdir(parents=True, exist_ok=True)
        self.tmp_path = tmp_path
        self.route = route
        self.clock = FixedClock(_START)
        self.ids = SeededIdSource(b"idea-statica-toolport", self.clock)
        self.workspace = Workspace(root=tmp_path / "ws", classification=LocationClass.LOCAL)
        self.store = _store(tmp_path)
        self.states = ModelStateStore(self.workspace, self.clock)
        self.identity = IdentityStore(workspace=self.workspace, states=self.states, ids=self.ids)
        self.control = _fake_control(tmp_path, [])
        self.config = _fake_config(self.control, _fake_wrapper(tmp_path), route)
        self.original = tmp_path / "joint.ideaCon"
        self.original.write_bytes(b"synthetic ideaCon bytes (test fixture, not a model)")
        self.run_dir = tmp_path / "run"
        self.sent: list[tuple[str, dict[str, Any]]] = []

    def host(self, manager: Any) -> IdeaHostPort:
        locks = HostLocks(
            self.tmp_path / "locks", run_id="t9", engine=ProcessIdentity(1, "t0", "python"), clock=self.clock
        )
        return IdeaHostPort(
            identity=self.identity,
            sessions=manager,
            locks=locks,
            clock=self.clock,
            ids=self.ids,
            run_dir=self.run_dir,
            files={"m": self.original},
            route=self.route,
            service_url="http://127.0.0.1:5000" if self.route == "rest" else None,
            store=self.store,
        )

    def tool_port(self, host: IdeaHostPort, manager: Any, **extra: Any) -> IdeaStaticaToolPort:
        outer = self

        class _Recorder:
            async def call(self, server: str, role: str, tool: str, arguments: Any, effect: Any) -> Any:
                outer.sent.append((tool, dict(arguments)))
                return await manager.call(server, role, tool, arguments, effect)

        binder = IdeaStaticaBinder(host=host, states=self.states, host_key="idea")
        return IdeaStaticaToolPort(
            binder=binder,
            config=self.config,
            server="idea",
            caller=_Recorder(),  # type: ignore[arg-type]
            host=host,
            store=self.store,
            ledger=WriteLedger(self.run_dir),
            clock=self.clock,
            ids=self.ids,
            check=_check(),
            route=self.route,
            errors=IdeaStaticaErrorMapper(self.ids),
            load_map=_confirmed_test_map(),
            basis_provider=_basis,
            run_dir=self.run_dir,
            **extra,
        )

    async def opened(self) -> tuple[Any, IdeaHostPort, IdeaStaticaToolPort, str]:
        """Enter the fake manager, working-copy and open the model; returns (manager, host, port, copy key)."""
        manager = _fake_manager(self.config, self.tmp_path)
        await manager.__aenter__()
        host = self.host(manager)
        port = self.tool_port(host, manager)
        copy_key = await host.working_copy("m", self.run_dir / "copies")
        await host.open(copy_key)
        return manager, host, port, copy_key


def test_build_ports_dispatches_idea_by_route(tmp_path: Path) -> None:
    """AC2/AC7: each route wires IdeaHostPort + IdeaStaticaToolPort; unserved tools refuse with nothing sent."""
    for route in ("legacy21", "rest"):
        rig = _Rig(tmp_path / route, route)
        clock, ids = rig.clock, rig.ids
        workspace = Workspace(root=tmp_path / route / "bp-ws", classification=LocationClass.LOCAL)

        async def body(
            rig: _Rig = rig,
            workspace: Workspace = workspace,
            route: str = route,
            clock: FixedClock = clock,
            ids: SeededIdSource = ids,
        ) -> None:
            ports = build_ports(
                rig.config,
                workspace,
                rig.store,
                rig.run_dir,
                clock,
                ids,
                lock_dir=tmp_path / route / "locks",
                files={"m": rig.original},
            )
            assert isinstance(ports.host_port, IdeaHostPort)
            assert isinstance(ports.tool_port, IdeaStaticaToolPort)
            assert ports.host_port.route == route
            assert (await ports.tool_port.describe("idea_set_load_effects")).name == "idea_set_load_effects"
            with pytest.raises(ContractError) as raised:
                await ports.tool_port.describe("idea_list_templates")
            if route == "legacy21":
                assert raised.value.detail.code is ErrorCode.NOT_SUPPORTED_BY_VERSION
            else:
                assert raised.value.detail.code is ErrorCode.INVALID_ARGUMENT
            sent: list[str] = []
            send = ports.servers.call

            async def record(server: str, role: str, name: str, arguments: Any, effect: Any) -> Any:
                sent.append(name)
                return await send(server, role, name, arguments, effect)

            ports.servers.call = record  # type: ignore[method-assign]
            refused = await ports.tool_port.call("idea_not_on_allowlist", {}, op_id="op-refused", model=None)
            assert isinstance(refused, FailureEnvelope), refused
            assert refused.error.code is ErrorCode.INVALID_ARGUMENT
            assert sent == []

        anyio.run(body)


def test_load_preview_call_and_read_back(tmp_path: Path) -> None:
    """AC7/AC8: the load preview builds with the plan sending nothing; call writes and reads back clean."""
    rig = _Rig(tmp_path, "rest")
    rid = _row_ref(rig.store)

    async def body() -> None:
        manager, host, port, copy_key = await rig.opened()
        try:
            args = _plan_args(rid, copy_key)
            preview = await port.preview("idea_set_load_effects", args)
            assert preview.models
            assert len(preview.items) == 1
            assert len(preview.items[0].refs) >= 2  # the canonical plan and the row reference
            assert "idea_set_load_effects" not in [tool for tool, _ in rig.sent]
            assert (await host.status()).model_revision == 0
            assert not (rig.run_dir / "adapter" / "ops.jsonl").exists()

            answer = await port.call("idea_set_load_effects", args, op_id="op-t9a-1", model=copy_key)
            assert isinstance(answer, SuccessEnvelope), answer
            payload = cast(dict[str, Any], rig.store.payload(answer.result_id))
            value = cast(dict[str, Any], payload["value"])
            assert value["op_id"] == "op-t9a-1"
            assert value["items"][0]["n_kN"] == 10.0
            assert value["read_back"][0]["name"] == "LE1"
            assert value["read_back"][0]["segments"][0]["n_kN"] == 10.0
            entry = WriteLedger(rig.run_dir).find("op-t9a-1")
            assert entry is not None
            assert entry.tool == "idea_set_load_effects"
            assert entry.pre_image_ref is not None
            assert entry.pre_image_ref.endswith("#/value/observed")

            observed = await port.read_back("idea_set_load_effects", args)
            assert isinstance(observed, SuccessEnvelope), observed
            observed_payload = cast(dict[str, Any], rig.store.payload(observed.result_id))
            effects = cast(list[Any], cast(dict[str, Any], observed_payload["value"])["observed"])
            assert effects[0]["name"] == "LE1"
            assert effects[0]["segments"][0]["mz_kNm"] == -4.0
        finally:
            await manager.__aexit__(None, None, None)

    anyio.run(body)
