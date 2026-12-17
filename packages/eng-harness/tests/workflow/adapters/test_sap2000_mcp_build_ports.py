"""SAP2000 ports wired by `build_ports` (plan 0018 T11; spec 0018 AC24)."""

import json
import os
from pathlib import Path

import anyio
from eng_contract.envelope import SuccessEnvelope
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.store import LocationClass, ResultStore, Workspace

from eng_harness.adapters import build_ports
from eng_harness.servers import ServersConfig
from eng_harness.servers._platform import platform_inspector, platform_launcher
from workflow.adapters._sap2000_mcp_case import SapLaunchInspector, make_sap2000_config, section_dict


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


# The real sap2000-mcp pin of lane 9b (commit 251c68e..., its uv.lock SHA-256): the shared case
# config carries a shape-only pin because its suites never run a build-checked preflight.
_SAP2000_REAL_COMMIT = "251c68e8076f1ed6ff6e1de59716d237f124f632"
_SAP2000_REAL_LOCK = "4306a23fc1a7441b51113589a7fdead85ee1367f50e41716a60e94605cdde07e"


def _pinned_config(tmp_path: Path, control: Path) -> ServersConfig:
    """The case config with the real build pin, so the preflight build check can pass."""
    data = section_dict(make_sap2000_config(tmp_path, control).servers["sap2000"])
    data["build"] = {
        "server_commit": _SAP2000_REAL_COMMIT,
        "uv_lock_sha256": _SAP2000_REAL_LOCK,
        "version": "0.1.0",
    }
    return ServersConfig.model_validate({"servers": {"sap2000": data}})


def test_end_to_end_slice_through_build_ports(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """Lane 9b: one slice on Windows through `build_ports` against the synthetic fake: preflight,
    working copy, state read, one write with typed read-back, check and save."""

    async def body() -> None:
        control.write_text(json.dumps({"faults": [], "seed": {}}), encoding="utf-8")
        source = tmp_path / "model.SDB"
        source.write_bytes(b"model-v1")
        inspector = SapLaunchInspector(control)
        engine = platform_inspector().identity(os.getpid())
        assert engine is not None
        inspector.running[os.getpid()] = engine
        workspace = Workspace(root=tmp_path / "ws", classification=LocationClass.LOCAL)
        ports = build_ports(
            _pinned_config(tmp_path, control),
            workspace,
            store,
            run_dir,
            clock,
            ids,
            inspector=inspector,
            launcher=platform_launcher(platform_inspector()),
            lock_dir=tmp_path / "locks",
            files={"model": source},
        )
        async with ports:
            checks = await ports.host_port.preflight({})
            assert checks, checks
            assert all(check.ok for check in checks), checks
            copy_key = await ports.host_port.working_copy("model", run_dir / "copies")
            instance = await ports.host_port.locate(copy_key)
            assert instance is not None
            state = await ports.host_port.model_state(copy_key, instance.instance_id)
            assert state.loaded
            assert state.fingerprint is not None
            assert len(state.fingerprint) == 64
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
            assert isinstance(answer.data, dict), answer
            payload = answer.data["value"]
            assert isinstance(payload, dict)
            read_back = payload["read_back"]
            assert isinstance(read_back, list)
            first_row = read_back[0]
            assert isinstance(first_row, dict), answer
            assert first_row["name"] == "DL"
            checked = await ports.host_port.check_model(copy_key)
            assert isinstance(checked, SuccessEnvelope), checked
            assert checked.kind == "issues.model_check/1"
            saved = await ports.host_port.save(copy_key, "main")
            assert len(saved.fingerprint) == 64
            assert saved.file_name == "model.SDB"
            assert source.read_bytes() == b"model-v1"  # only the working copy was written

    anyio.run(body)


def test_sap_check_model_envelope_summary_is_payload_summary(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """H3: the `issues.model_check/1` envelope summary is the payload's `CheckModelSummary`."""
    from eng_contract.issues import CheckModelSummary

    async def body() -> None:
        control.write_text(json.dumps({"faults": [], "seed": {}}), encoding="utf-8")
        source = tmp_path / "model.SDB"
        source.write_bytes(b"model-v1")
        inspector = SapLaunchInspector(control)
        engine = platform_inspector().identity(os.getpid())
        assert engine is not None
        inspector.running[os.getpid()] = engine
        workspace = Workspace(root=tmp_path / "ws", classification=LocationClass.LOCAL)
        ports = build_ports(
            _pinned_config(tmp_path, control),
            workspace,
            store,
            run_dir,
            clock,
            ids,
            inspector=inspector,
            launcher=platform_launcher(platform_inspector()),
            lock_dir=tmp_path / "locks",
            files={"model": source},
        )
        async with ports:
            checks = await ports.host_port.preflight({})
            assert checks, checks
            assert all(check.ok for check in checks), checks
            copy_key = await ports.host_port.working_copy("model", run_dir / "copies")
            envelope = await ports.host_port.check_model(copy_key)
        assert isinstance(envelope, SuccessEnvelope), envelope
        assert envelope.kind == "issues.model_check/1"
        payload = store.get(envelope.result_id).payload
        assert isinstance(payload, dict)
        assert CheckModelSummary.model_validate(envelope.summary) == CheckModelSummary.model_validate(
            payload["summary"]
        )

    anyio.run(body)


def _project_config(tmp_path: Path, control: Path, checkout: Path) -> ServersConfig:
    """The pinned case config launching through `uv run --project <checkout>` (spec 0018 section 4.1)."""
    data = section_dict(make_sap2000_config(tmp_path, control).servers["sap2000"])
    data["build"] = {
        "server_commit": _SAP2000_REAL_COMMIT,
        "uv_lock_sha256": _SAP2000_REAL_LOCK,
        "version": "0.1.0",
    }
    # After the fake's script path: the interpreter ignores later tokens, and `--project` is read from args.
    data["args"] = [*data["args"], "--project", str(checkout)]
    return ServersConfig.model_validate({"servers": {"sap2000": data}})


def test_preflight_pins_the_project_checkout(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """Lane 9b (spec 0018 section 4.1, Q8): preflight against the synthetic fake fails when the checkout named
    by `--project` is not at the pinned commit, even though the section pin strings are the real ones."""
    checkout = tmp_path / "sap2000-mcp"
    checkout.mkdir()
    (checkout / "uv.lock").write_bytes(b"fixture uv.lock\n")

    from helpers.tasklog_git import git as _git

    identity = ("-c", "user.name=test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false")
    _git(checkout, *identity, "init", "-q")
    _git(checkout, *identity, "add", "uv.lock")
    _git(checkout, *identity, "commit", "-q", "-m", "pin")

    async def body() -> None:
        control.write_text(json.dumps({"faults": [], "seed": {}}), encoding="utf-8")
        inspector = SapLaunchInspector(control)
        engine = platform_inspector().identity(os.getpid())
        assert engine is not None
        inspector.running[os.getpid()] = engine
        workspace = Workspace(root=tmp_path / "ws", classification=LocationClass.LOCAL)
        ports = build_ports(
            _project_config(tmp_path, control, checkout),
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
            checks = await ports.host_port.preflight({})
        assert checks, checks
        assert not all(check.ok for check in checks), checks
        reason = next(check.reason for check in checks if not check.ok and check.reason)
        assert "checkout HEAD differs" in reason, reason

    anyio.run(body)
