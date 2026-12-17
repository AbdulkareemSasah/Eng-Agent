"""ETABS ports wired by `build_ports` (plan 0016 T13; spec 0016 AC27, section 3.12).

A server section with `adapter = "etabs-mcp"` gets the `EtabsHostPort` and the `EtabsToolPort` of the merged T3, T5,
T6 and T10 tasks. The first test runs no host program: it checks the wiring, the descriptors and the refusal of a tool
outside the allowlist, with nothing sent. The second runs the composed model read over the synthetic etabs-mcp fake as
a real process; it runs on Windows too (lane 9 verified). The adapter imports are inside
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


def _section(args: tuple[str, ...], fingerprint: bool | None) -> Any:
    """A bare etabs-mcp section for the fingerprint rule: only `args` and the setting decide it."""
    from eng_harness.servers._config import ServerConfig

    return ServerConfig.model_construct(adapter="etabs-mcp", args=args, content_fingerprint=fingerprint)


def test_content_fingerprint_rule() -> None:
    """Lane 18 F1: unset defaults on for a visible or attached instance, off for a hidden launch; explicit wins."""
    from eng_harness.adapters.etabs_mcp._session_ops import content_fingerprint_enabled

    hidden = ("--host-mode", "launch")
    shown = ("--host-mode", "launch", "--keep-host-on-exit")
    attached = ("--host-mode", "attach", "--host-instance", "4242")
    assert content_fingerprint_enabled(_section(hidden, None)) is False
    assert content_fingerprint_enabled(_section(shown, None)) is True
    assert content_fingerprint_enabled(_section(hidden, None), visible=True) is True
    assert content_fingerprint_enabled(_section(attached, None)) is True
    assert content_fingerprint_enabled(_section((), None)) is True  # attach is the server default
    assert content_fingerprint_enabled(_section(hidden, True)) is True
    assert content_fingerprint_enabled(_section(attached, False)) is False
    assert content_fingerprint_enabled(_section(shown, False), visible=True) is False


_LAUNCH = ("--toolsets", "core,read", "--host-mode", "launch")


def test_build_ports_selects_the_fingerprint_reader(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """Lane 18 F1: `build_ports` passes the fingerprint reader exactly when the effective setting is on."""
    from eng_harness.adapters.etabs_mcp._session_ops import (
        EtabsHostPort,
        _FingerprintModelReader,
        _StatusModelReader,
    )

    def wired(args: tuple[str, ...], fingerprint: bool | None, *, visible: bool = False) -> Any:
        config = _etabs_config(control, *args, content_fingerprint=fingerprint)
        inspector = EtabsInspector()
        inspector.seed(os.getpid(), "t0", "python")
        workspace = Workspace(
            root=tmp_path / f"ws-{len(args)}-{fingerprint}-{visible}", classification=LocationClass.LOCAL
        )
        return build_ports(
            config,
            workspace,
            store,
            run_dir,
            clock,
            ids,
            inspector=inspector,
            launcher=platform_launcher(platform_inspector()),
            lock_dir=tmp_path / "locks",
            visible=visible,
        )

    shown = (*_LAUNCH, "--workspace", str(tmp_path / "srvws"))
    cases = [
        (shown, None, False, _StatusModelReader),  # hidden launch: off by default
        ((*shown, "--keep-host-on-exit"), None, False, _FingerprintModelReader),  # a visible launch: on
        (shown, None, True, _FingerprintModelReader),  # the visible run option: on
        (_ATTACH, None, False, _FingerprintModelReader),  # attached: on by default
        (_ATTACH, False, False, _StatusModelReader),  # explicit false wins over attach
        (shown, True, False, _FingerprintModelReader),  # explicit true wins over a hidden launch
    ]
    for args, fingerprint, visible, reader in cases:
        ports = wired(args, fingerprint, visible=visible)
        assert isinstance(ports.host_port, EtabsHostPort)
        assert isinstance(ports.host_port._reader, reader), (args, fingerprint, visible)


_NEW_MATERIAL = {
    "name": "NEW",
    "material_type": "Steel",
    "e_MPa": 210000.0,
    "poisson_ratio": 0.3,
    "unit_weight_kN_m3": 78.5,
    "thermal_expansion": 0.000012,
    "fy_MPa": 355.0,
    "fu_MPa": 490.0,
    "efy_MPa": 390.0,
    "efu_MPa": 540.0,
    "ss_type": "parametric_simple",
    "sshys_type": "isotropic",
    "strain_hardening_ratio": 0.01,
    "strain_at_max_stress_ratio": 0.02,
    "strain_rupture_ratio": 0.1,
}


def _fingerprint_ports(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
    fingerprint: bool | None,
) -> Any:
    """The build_ports etabs ports over the fake, attach mode, the seeded model not yet open."""
    seed = _seed_kinds()
    seed["model_open"] = False
    control.write_text(json.dumps({"faults": [], "attached": True, "seed": seed}), encoding="utf-8")
    original = tmp_path / "model.EDB"
    original.write_bytes(b"synthetic etabs model")
    inspector = EtabsInspector()
    inspector.seed(os.getpid(), "t0", "python")
    inspector.seed(FAKE_HOST_PID, "t1")
    workspace = Workspace(root=tmp_path / "ws", classification=LocationClass.LOCAL)
    return build_ports(
        _etabs_config(control, *_ATTACH, content_fingerprint=fingerprint),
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


def test_fingerprint_reader_sees_an_unsaved_window_edit(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """Lane 18 F1: with the setting on, an unsaved edit in the fake's memory changes only the fingerprint."""
    from eng_harness.servers import CallEffect

    ports = _fingerprint_ports(tmp_path, control, store, run_dir, clock, ids, None)  # attach: on by default
    host = ports.host_port

    async def body() -> None:
        async with ports:
            await host.ensure_launched()
            await host.open_original("model")
            held = await host.locate("model")
            assert held is not None
            before = await host.model_state("model", held.instance_id)
            assert before.fingerprint
            assert len(before.fingerprint) == 64
            edited = await ports.servers.call(
                "etabs_mcp",
                "main",
                "etabs_define_materials",
                {"op_id": ids.new_ulid(), "items": [_NEW_MATERIAL]},
                CallEffect.WRITE,
            )
            assert not edited.is_error
            after = await host.model_state("model", held.instance_id)
            assert after.fingerprint
            assert after.fingerprint != before.fingerprint
            assert (after.revision, after.file_sha256) == (before.revision, before.file_sha256)
            saved = await host.save("model", "revision")
            assert saved.fingerprint == after.fingerprint

    anyio.run(body)


def test_fingerprint_off_reports_empty_as_today(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """Lane 18 F1: with the setting off the port keeps today's empty fingerprint, in state and in save."""
    ports = _fingerprint_ports(tmp_path, control, store, run_dir, clock, ids, False)
    host = ports.host_port

    async def body() -> None:
        async with ports:
            await host.ensure_launched()
            await host.open_original("model")
            held = await host.locate("model")
            assert held is not None
            state = await host.model_state("model", held.instance_id)
            assert state.fingerprint == ""
            assert (await host.save("model", "revision")).fingerprint == ""

    anyio.run(body)
