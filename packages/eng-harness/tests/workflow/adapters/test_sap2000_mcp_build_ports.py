"""SAP2000 ports wired by `build_ports` (plan 0018 T11; spec 0018 AC24)."""

import json
import os
from pathlib import Path

import anyio
from eng_contract.envelope import SuccessEnvelope
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.store import LocationClass, ResultStore, Workspace

from eng_harness.adapters import build_ports
from eng_harness.servers._platform import platform_inspector, platform_launcher
from workflow.adapters._sap2000_mcp_case import SapLaunchInspector, make_sap2000_config


def test_sap2000_section_wires_host_and_tool_ports(
    tmp_path: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """AC24: the SAP2000 server section is wired to its host and tool ports."""
    from eng_harness.adapters.sap2000_mcp._edits import SapToolPort

    async def body() -> None:
        control = tmp_path / "control.json"
        control.write_text(json.dumps({"faults": [], "seed": {}}), encoding="utf-8")
        inspector = SapLaunchInspector(control)
        engine = platform_inspector().identity(os.getpid())
        assert engine is not None
        inspector.running[os.getpid()] = engine
        workspace = Workspace(root=tmp_path / "ws", classification=LocationClass.LOCAL)
        ports = build_ports(
            make_sap2000_config(tmp_path, control),
            workspace,
            store,
            run_dir,
            clock,
            ids,
            inspector=inspector,
            launcher=platform_launcher(platform_inspector()),
            lock_dir=tmp_path / "locks",
        )
        assert ports.host_port.__class__.__name__ == "SapRunHostPort"
        assert isinstance(ports.tool_port, SapToolPort)
        assert (await ports.tool_port.describe("sap_add_frames")).name == "sap_add_frames"

    anyio.run(body)


def test_write_tool_served_through_build_ports(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """AC24: a typed SAP2000 write reaches the synthetic server through the wired port."""

    async def body() -> None:
        control.write_text(json.dumps({"faults": [], "seed": {}}), encoding="utf-8")
        inspector = SapLaunchInspector(control)
        engine = platform_inspector().identity(os.getpid())
        assert engine is not None
        inspector.running[os.getpid()] = engine
        workspace = Workspace(root=tmp_path / "ws", classification=LocationClass.LOCAL)
        ports = build_ports(
            make_sap2000_config(tmp_path, control),
            workspace,
            store,
            run_dir,
            clock,
            ids,
            inspector=inspector,
            launcher=platform_launcher(platform_inspector()),
            lock_dir=tmp_path / "locks",
        )
        async with ports:
            answer = await ports.tool_port.call(
                "sap_define_load_patterns",
                {
                    "model": "model",
                    "items": [{"name": "DL", "pattern_type": "dead", "self_weight_multiplier_ratio": 1.0}],
                },
                op_id=ids.new_ulid(),
                model=None,
            )
        assert isinstance(answer, SuccessEnvelope), answer
        assert any(call["tool"] == "sap_define_load_patterns" for call in json.loads(control.read_text())["calls"])

    anyio.run(body)
