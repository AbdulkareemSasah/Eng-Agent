"""ETABS ports wired by `build_ports` (plan 0016 T13; spec 0016 AC27, section 3.12).

A server section with `adapter = "etabs-mcp"` gets the `EtabsHostPort` and the `EtabsToolPort` of the merged T3, T5,
T6 and T10 tasks. The first test runs no host program: it checks the wiring, the descriptors and the refusal of a tool
outside the allowlist, with nothing sent. The second runs the composed model read over the synthetic etabs-mcp fake as
a real process, which needs /proc (the lead runs it on Linux, or in WSL on Windows). The adapter imports are inside
the tests so a missing module fails the test.
"""

import json
import os
from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.envelope import FailureEnvelope, SuccessEnvelope
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.store import LocationClass, ResultStore, Workspace

from eng_harness.adapters import build_ports
from eng_harness.servers._platform import platform_inspector, platform_launcher
from workflow.adapters.test_etabs_read_state import MODEL_PARTS, STATUS_KIND
from workflow.adapters.test_etabs_session_ops import FAKE_HOST_PID, EtabsInspector, _etabs_config
from workflow.adapters.test_etabs_state import _seed_kinds

_ATTACH = (
    "--toolsets",
    "core,read,results,file,define,edit,loads,analysis,tables,host_design",
    "--host-mode",
    "attach",
    "--host-instance",
    str(FAKE_HOST_PID),
)


def test_etabs_section_wires_host_and_tool_ports(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC27: the section gets both etabs ports; a tool off the allowlist is refused with nothing sent."""
    from eng_harness.adapters.etabs_mcp._session_ops import EtabsHostPort
    from eng_harness.adapters.etabs_mcp._tools import EtabsToolPort

    async def body() -> None:
        config = _etabs_config(control, *_ATTACH)
        inspector = EtabsInspector()
        inspector.seed(os.getpid(), "t0", "python")  # build_ports reads the engine's own identity
        workspace = Workspace(root=tmp_path / "ws", classification=LocationClass.LOCAL)
        ports = build_ports(
            config,
            workspace,
            store,
            run_dir,
            clock,
            ids,
            inspector=inspector,
            launcher=platform_launcher(platform_inspector()),
            lock_dir=tmp_path / "locks",
        )
        assert isinstance(ports.host_port, EtabsHostPort)
        assert isinstance(ports.tool_port, EtabsToolPort)
        assert (await ports.tool_port.describe("etabs_run_analysis")).name == "etabs_run_analysis"
        with pytest.raises(ContractError) as raised:
            await ports.tool_port.describe("etabs_not_on_allowlist")
        assert raised.value.detail.code == ErrorCode.INVALID_ARGUMENT
        sent: list[str] = []
        send = ports.servers.call

        async def record(server: str, role: str, name: str, arguments: Any, effect: Any) -> Any:
            sent.append(name)
            return await send(server, role, name, arguments, effect)

        monkeypatch.setattr(ports.servers, "call", record)
        refused = await ports.tool_port.call("etabs_not_on_allowlist", {}, op_id="op-refused", model=None)
        assert isinstance(refused, FailureEnvelope), refused
        assert refused.error.code == ErrorCode.INVALID_ARGUMENT
        assert sent == []

    anyio.run(body)


def test_composed_read_served_through_build_ports(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """AC27 and §4.10: the composed model read answers through the port that `build_ports` wires, over the fake."""
    from eng_harness.adapters.etabs_mcp._session_ops import EtabsHostPort

    async def body() -> None:
        seed = _seed_kinds()
        seed["model_open"] = False  # attach + open: the open below binds the model
        control.write_text(json.dumps({"faults": [], "attached": True, "seed": seed}), encoding="utf-8")
        original = tmp_path / "model.EDB"
        original.write_bytes(b"synthetic etabs model")
        config = _etabs_config(control, *_ATTACH)
        inspector = EtabsInspector()
        inspector.seed(os.getpid(), "t0", "python")
        inspector.seed(FAKE_HOST_PID, "t1")
        workspace = Workspace(root=tmp_path / "ws", classification=LocationClass.LOCAL)
        ports = build_ports(
            config,
            workspace,
            store,
            run_dir,
            clock,
            ids,
            inspector=inspector,
            launcher=platform_launcher(platform_inspector()),
            lock_dir=tmp_path / "locks",
            files={"model": original},
        )
        host = ports.host_port
        assert isinstance(host, EtabsHostPort)
        async with ports:
            await host.ensure_launched()
            await host.open_original("model")
            answer = await ports.tool_port.call(
                "etabs_read_model_state", {"model": "model"}, op_id=ids.new_ulid(), model="model"
            )
        assert isinstance(answer, SuccessEnvelope), answer
        assert answer.kind == STATUS_KIND
        assert set(answer.summary) == set(MODEL_PARTS)

    anyio.run(body)
