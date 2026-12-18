"""SAFE ports wired by `build_ports` (plan 0017 T15; spec 0017 AC28, section 3.8).

A server section with `adapter = "safe-mcp"` gets the run host port over the T3 session
operations with the T5 state reader and the T14 `SafeToolPort`. The first test runs no host
program: it checks the wiring, the descriptors and the refusal of a tool outside the served
set, with nothing sent. The others run against the SAFE fake as a real process over stdio
(the lead runs them on Linux, or in WSL on Windows). The adapter imports are inside the
tests so a missing module fails the test.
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
from workflow.adapters._safe_mcp_case import SafeLaunchInspector, make_safe_config, safe_calls
from workflow.adapters.test_safe_mcp_read_state import PARTS, STATUS_KIND

_SEED_RESULTS = {  # the fake's seeded analysis results (soil pressures and base reactions)
    "model": {
        "soil_pressures": [
            {
                "area": "A1",
                "joint": "P1",
                "spring": "SOIL",
                "load_case": "CASE1",
                "step_type": "",
                "step_num": 0.0,
                "ks_kN_m3": 20000.0,
                "u3_mm": -3.0,
                "nonlinearity": "compression_only",
            }
        ],
        "base_reactions": {
            "centroid_x_mm": 3000.0,
            "centroid_y_mm": 3000.0,
            "centroid_z_mm": 0.0,
            "items": [
                {
                    "load_case": "CASE1",
                    "step_type": "",
                    "step_num": 0.0,
                    "fx_kN": 1.0,
                    "fy_kN": 0.0,
                    "fz_kN": 300.0,
                    "mx_kNm": 0.0,
                    "my_kNm": 0.0,
                    "mz_kNm": 0.0,
                }
            ],
        },
    }
}


def _as_obj(value: Any) -> dict[str, Any]:
    """A stored/envelope JSON value narrowed to the object it must be at this point."""
    assert isinstance(value, dict)
    return value


def _as_list(value: Any) -> list[Any]:
    """A stored/envelope JSON value narrowed to the list it must be at this point."""
    assert isinstance(value, list)
    return value


def _ports(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
    *,
    files: dict[str, Path] | None = None,
    pin: tuple[str, str, str] | None = None,
) -> Any:
    """The wired ports over the fake; the inspector knows this test process as the engine.

    `pin` (commit, lock hash, version) replaces the shape pin, for the preflight slice.
    """
    inspector = SafeLaunchInspector(control)
    engine = platform_inspector().identity(os.getpid())
    assert engine is not None
    inspector.running[os.getpid()] = engine
    workspace = Workspace(root=tmp_path / "ws", classification=LocationClass.LOCAL)
    config = (
        make_safe_config(tmp_path, control)
        if pin is None
        else make_safe_config(tmp_path, control, commit=pin[0], lock=pin[1], version=pin[2])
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
        files=files or {},
    )


def test_safe_section_wires_host_and_tool_ports(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC28: the SAFE server section is wired to its host and tool ports; unserved tools send nothing."""
    from eng_harness.adapters import SafeRunHostPort
    from eng_harness.adapters.safe_mcp._tools import SafeToolPort

    async def body() -> None:
        ports = _ports(tmp_path, control, store, run_dir, clock, ids)
        assert isinstance(ports.host_port, SafeRunHostPort)
        assert isinstance(ports.tool_port, SafeToolPort)
        assert (await ports.tool_port.describe("safe_run_analysis")).name == "safe_run_analysis"
        assert (await ports.tool_port.describe("safe_read_model_state")).name == "safe_read_model_state"
        with pytest.raises(ContractError) as raised:
            await ports.tool_port.describe("safe_run_plan")
        assert raised.value.detail.code == ErrorCode.INVALID_ARGUMENT
        assert raised.value.detail.field == "tool"
        sent: list[str] = []
        send = ports.servers.call

        async def record(server: str, role: str, name: str, arguments: Any, effect: Any) -> Any:
            sent.append(name)
            return await send(server, role, name, arguments, effect)

        monkeypatch.setattr(ports.servers, "call", record)
        refused = await ports.tool_port.call("safe_run_plan", {"model": "model"}, op_id="op-refused", model=None)
        assert isinstance(refused, FailureEnvelope), refused
        assert refused.error.code == ErrorCode.INVALID_ARGUMENT
        assert refused.error.field == "tool"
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
    """AC28: the composed model read answers through the port that `build_ports` wires, over the fake."""
    from eng_harness.adapters import SafeRunHostPort

    async def body() -> None:
        original = tmp_path / "model.FDB"
        original.write_bytes(b"synthetic safe model")
        ports = _ports(tmp_path, control, store, run_dir, clock, ids, files={"model": original})
        host = ports.host_port
        assert isinstance(host, SafeRunHostPort)
        async with ports:
            copy_key = await host.working_copy("model", tmp_path / "copies")
            assert copy_key == "model@copy"
            answer = await ports.tool_port.call(
                "safe_read_model_state", {"model": copy_key}, op_id=ids.new_ulid(), model=copy_key
            )
        assert isinstance(answer, SuccessEnvelope), answer
        assert answer.kind == STATUS_KIND
        assert set(answer.summary) == set(PARTS)
        for key, kind in PARTS.items():
            summary_value = answer.summary[key]
            assert isinstance(summary_value, str), key
            assert store.get(summary_value).kind == kind, key

    anyio.run(body)


def test_end_to_end_cycle_through_build_ports(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """AC28: composed read, one loads batch, save, analysis, status and results, first call to last stored result."""
    from eng_harness.adapters import SafeRunHostPort

    control.write_text(json.dumps({"faults": [], "seed": _SEED_RESULTS}), encoding="utf-8")

    async def body() -> None:
        original = tmp_path / "model.FDB"
        original.write_bytes(b"synthetic safe model")
        ports = _ports(tmp_path, control, store, run_dir, clock, ids, files={"model": original})
        host = ports.host_port
        assert isinstance(host, SafeRunHostPort)
        async with ports:
            copy_key = await host.working_copy("model", tmp_path / "copies")
            located = await host.locate(copy_key)
            assert located is not None
            assert located.program == "SAFE"
            state = await host.model_state(copy_key, located.instance_id)
            assert state.loaded
            assert state.fingerprint
            assert state.model_id is not None

            read = await ports.tool_port.call(
                "safe_read_model_state", {"model": copy_key}, op_id=ids.new_ulid(), model=copy_key
            )
            assert isinstance(read, SuccessEnvelope), read
            assert read.kind == STATUS_KIND
            assert set(read.summary) == set(PARTS)

            load_op = ids.new_ulid()
            loads = await ports.tool_port.call(
                "safe_assign_joint_loads",
                {
                    "model": copy_key,
                    "loads": [
                        {
                            "joint": "P1",
                            "pattern": "Dead",
                            "FX_kN": 10.0,
                            "FY_kN": 20.0,
                            "FZ_kN": -150.0,
                            "MX_kNm": 1.0,
                            "MY_kNm": 2.0,
                            "MZ_kNm": 3.0,
                        }
                    ],
                },
                op_id=load_op,
                model=copy_key,
            )
            assert isinstance(loads, SuccessEnvelope), loads

            saved = await ports.tool_port.call(
                "safe_save_model", {"model": copy_key}, op_id=ids.new_ulid(), model=copy_key
            )
            assert isinstance(saved, SuccessEnvelope), saved

            ran = await ports.tool_port.call(
                "safe_run_analysis", {"model": copy_key}, op_id=ids.new_ulid(), model=copy_key
            )
            assert isinstance(ran, SuccessEnvelope), ran
            ran_payload = store.get(ran.result_id).payload
            assert _as_obj(_as_obj(_as_obj(ran_payload)["value"])["data"])["locked"] is True

            status = await ports.tool_port.call(
                "safe_get_analysis_status", {"model": copy_key}, op_id=ids.new_ulid(), model=copy_key
            )
            assert isinstance(status, SuccessEnvelope), status
            assert status.kind == "harness.safe_analysis_status/1"
            status_data = _as_obj(status.data)
            assert status_data["locked"] is True
            assert "CASE1" in {_as_obj(row)["case"] for row in _as_list(status_data["cases"])}

            soil = await ports.tool_port.call(
                "safe_get_soil_pressures",
                {"model": copy_key, "load_cases": ["CASE1"]},
                op_id=ids.new_ulid(),
                model=copy_key,
            )
            assert isinstance(soil, SuccessEnvelope), soil
            assert soil.kind == "harness.safe_soil_pressures/1"
            soil_rows = _as_list(_as_obj(soil.data)["rows"])
            assert _as_obj(soil_rows[0])["pressure_kPa"] == pytest.approx(60.0)

            base = await ports.tool_port.call(
                "safe_get_base_reactions",
                {"model": copy_key, "load_cases": ["CASE1"]},
                op_id=ids.new_ulid(),
                model=copy_key,
            )
            assert isinstance(base, SuccessEnvelope), base
            assert base.kind == "harness.base_reactions/1"
            base_data = _as_obj(base.data)
            base_rows = _as_list(base_data["rows"])
            assert _as_obj(base_rows[0])["FZ_kN"] == pytest.approx(300.0)
            assert base_data["centroid_x_mm"] == pytest.approx(3000.0)

        # From the first call to the last stored result: every answer is stored, and the
        # fake saw the batch under the journaled op_id in the cycle's order.
        for answer in (read, loads, saved, ran, status, soil, base):
            assert store.get(answer.result_id).kind == answer.kind
        sent = safe_calls(control)
        assign = [call for call in sent if call["tool"] == "safe_assign_joint_loads"]
        assert len(assign) == 1
        assert assign[0]["op_id"] == load_op
        order = [
            "safe_assign_joint_loads",
            "safe_save_model",
            "safe_run_analysis",
            "safe_get_analysis_status",
            "safe_get_soil_pressures",
            "safe_get_base_reactions",
        ]
        # The assign batch and its read-back precede the save; analysis then precedes its reads.
        # (The read-back itself reads the status, so the status tool appears before the save too.)
        first = {tool: next(index for index, call in enumerate(sent) if call["tool"] == tool) for tool in order}
        assert first["safe_assign_joint_loads"] < first["safe_save_model"] < first["safe_run_analysis"]
        after_run = [call["tool"] for call in sent[first["safe_run_analysis"] + 1 :]]
        assert [tool for tool in after_run if tool in order[3:]] == order[3:]

    anyio.run(body)


def test_readback_tolerance_frozen_after_build_ports(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The basis frozen after `build_ports` supplies the tolerance of a later write's read-back.

    `build_ports` runs before the journal header freezes the basis, so the port must hold the
    `_FrozenTolerance` provider itself, not its (then missing) value. The sent FX is altered by
    10% in transit: within the frozen 0.25 it reads back, with no tolerance it would be
    `READBACK_UNAVAILABLE` and with a zero tolerance `READBACK_MISMATCH`.
    """
    from eng_contract.envelope import Provenance

    from eng_harness.adapters import _FrozenTolerance
    from eng_harness.journal import EventType, JournalWriter

    async def body() -> None:
        original = tmp_path / "model.FDB"
        original.write_bytes(b"synthetic safe model")
        ports = _ports(tmp_path, control, store, run_dir, clock, ids, files={"model": original})
        host = ports.host_port
        async with ports:
            copy_key = await host.working_copy("model", tmp_path / "copies")
            assert _FrozenTolerance(run_dir, store)() is None

            # Freeze the basis in the journal header, after the ports were built (the engine's timing).
            provenance = Provenance(
                tool="test/wiring", tool_version="1", inputs={}, started_at=clock.now(), duration_ms=0
            )
            basis: dict[str, Any] = {
                "template": None,
                "fields": {
                    "checks.readback_relative_tolerance_ratio": {
                        "value": 0.25,
                        "unit": "1",
                        "source": f"engineer:test@{clock.now()}",
                        "confirmed": True,
                        "citation": None,
                    }
                },
            }
            basis_ref = store.put("basis.design_basis/1", basis, provenance).result_id
            sha = "a" * 64
            writer = JournalWriter(run_dir, store, clock, ids)
            try:
                writer.append(
                    EventType.RUN_STARTED,
                    {
                        "run_id": run_dir.name,
                        "workflow": "w",
                        "block": {"name": "b", "version": "1", "code_sha256": sha},
                        "input_ref": basis_ref,
                        "input_sha256": sha,
                        "basis_ref": basis_ref,
                        "mode": "work_on_copy",
                        "run_class": "trial",
                        "engine_version": "1",
                        "contract_version": "eng-contract/1",
                        "settings_sha256": sha,
                        "servers": [],
                        "always_ask": [],
                    },
                )
            finally:
                writer.close()
            assert _FrozenTolerance(run_dir, store)() == 0.25

            send = ports.servers.call

            async def tampering(server: str, role: str, name: str, arguments: Any, effect: Any) -> Any:
                if name == "safe_assign_joint_loads":
                    arguments = dict(arguments)
                    items = [dict(item) for item in arguments["items"]]
                    items[0]["fx_kN"] = 11.0
                    arguments["items"] = items
                return await send(server, role, name, arguments, effect)

            monkeypatch.setattr(ports.servers, "call", tampering)
            answer = await ports.tool_port.call(
                "safe_assign_joint_loads",
                {
                    "model": copy_key,
                    "loads": [
                        {
                            "joint": "P1",
                            "pattern": "Dead",
                            "FX_kN": 10.0,
                            "FY_kN": 20.0,
                            "FZ_kN": -150.0,
                            "MX_kNm": 1.0,
                            "MY_kNm": 2.0,
                            "MZ_kNm": 3.0,
                        }
                    ],
                },
                op_id=ids.new_ulid(),
                model=copy_key,
            )
        assert isinstance(answer, SuccessEnvelope), answer
        issues = _as_list(_as_obj(_as_obj(_as_obj(store.get(answer.result_id).payload)["value"])["readback"])["issues"])
        codes = [_as_obj(issue)["code"] for issue in issues]
        assert "READBACK_UNAVAILABLE" not in codes
        assert "READBACK_MISMATCH" not in codes

    anyio.run(body)


def test_preflight_write_and_save_through_build_ports(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """Lane 12 (task item 8): the end-to-end slice through `build_ports` against the fake with the
    section pinned to the allowlist's real commit, lock hash and version: preflight (the build
    check: fingerprint over the fake's listed schemas, `safe_get_server_info` facts), then a
    state read, one write with read-back, and a save.

    The phases run on separate port instances on purpose: `SafeMcpSession.launch` confirms the
    instance by before/after snapshot (spec 0017 section 4.2), and a preflight on the same
    session starts the fake's instance before that snapshot, so the launched pid is no longer
    new. That ordering interaction is pre-existing; it is reported in the lane 12 handoff, not hidden.
    """
    from eng_harness.adapters.safe_mcp import safe_mcp_allowlist

    allowlist = safe_mcp_allowlist()
    # The pinned lock hash (the one the allowlist header and the doctor name for this commit).
    pin = (
        allowlist.sasaah_commit,
        "c91dd105848db7fafcd1e9934a22f869d56ee23e8b32e437998534573455a59d",
        "0.1.0",
    )
    source = tmp_path / "model.FDB"
    source.write_bytes(b"model-v1")

    async def body() -> None:
        preflight_ports = _ports(tmp_path, control, store, run_dir / "preflight", clock, ids, pin=pin)
        async with preflight_ports:
            checks = await preflight_ports.host_port.preflight({})
            assert [check.ok for check in checks] == [True], checks
            assert checks[0].server == "safe"
        # A fresh control for the second phase: the preflight fake's launch record (and bind) names
        # the same pid, and the launch snapshot must start from no launched instance (as a fresh
        # run does), so the second phase drives its own fake process over its own control file.
        control2 = tmp_path / "control2.json"
        control2.write_text(json.dumps({"faults": [], "seed": {}}), encoding="utf-8")
        ports = _ports(tmp_path, control2, store, run_dir, clock, ids, files={"model": source}, pin=pin)
        async with ports:
            copy_key = await ports.host_port.working_copy("model", tmp_path / "copies")
            state_answer = await ports.tool_port.call(
                "safe_read_model_state", {"model": copy_key}, op_id=ids.new_ulid(), model=copy_key
            )
            assert isinstance(state_answer, SuccessEnvelope), state_answer
            assert set(state_answer.summary) == set(PARTS)
            outcome = await ports.tool_port.call(
                "safe_assign_joint_loads",
                {
                    "model": copy_key,
                    "loads": [
                        {
                            "joint": "P1",
                            "pattern": "Dead",
                            "FX_kN": 1.0,
                            "FY_kN": 0.0,
                            "FZ_kN": -100.0,
                            "MX_kNm": 0.0,
                            "MY_kNm": 0.0,
                            "MZ_kNm": 0.0,
                        }
                    ],
                },
                op_id="op-slice-1",
                model=copy_key,
            )
            assert isinstance(outcome, SuccessEnvelope), outcome
            saved = await ports.tool_port.call(
                "safe_save_model", {"model": copy_key}, op_id=ids.new_ulid(), model=copy_key
            )
            assert isinstance(saved, SuccessEnvelope), saved

    anyio.run(body)


def test_safe_write_result_carries_host_model_revision(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """Lane 18 H1: a write on a bound model stamps `producer.host` from the host port's `model_state`.

    Through `build_ports` over the synthetic safe-mcp fake (`--include-unverified` in
    `make_safe_config`): `safe_assign_joint_loads` on `model@copy` stores a result whose
    `producer.host.model_id`/`model_revision` equal the `model_state` the host port reports
    for that model, instead of `producer.host is None`.
    """
    from eng_harness.adapters import SafeRunHostPort

    async def body() -> None:
        original = tmp_path / "model.FDB"
        original.write_bytes(b"synthetic safe model")
        ports = _ports(tmp_path, control, store, run_dir, clock, ids, files={"model": original})
        host = ports.host_port
        assert isinstance(host, SafeRunHostPort)
        async with ports:
            copy_key = await host.working_copy("model", tmp_path / "copies")
            located = await host.locate(copy_key)
            assert located is not None
            state = await host.model_state(copy_key, located.instance_id)
            assert state.model_id is not None
            assert state.revision is not None

            answer = await ports.tool_port.call(
                "safe_assign_joint_loads",
                {
                    "model": copy_key,
                    "loads": [
                        {
                            "joint": "P1",
                            "pattern": "Dead",
                            "FX_kN": 10.0,
                            "FY_kN": 20.0,
                            "FZ_kN": -150.0,
                            "MX_kNm": 1.0,
                            "MY_kNm": 2.0,
                            "MZ_kNm": 3.0,
                        }
                    ],
                },
                op_id=ids.new_ulid(),
                model=copy_key,
            )
            assert isinstance(answer, SuccessEnvelope), answer
            producer_host = store.get(answer.result_id).producer.host
            assert producer_host is not None
            assert producer_host.model_id == state.model_id
            assert producer_host.model_revision == state.revision
            assert producer_host.program == "safe"

    anyio.run(body)


def test_safe_check_model_envelope_summary_is_payload_summary(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """H3: the `issues.model_check/1` envelope summary is the payload's `CheckModelSummary`."""
    from eng_contract.issues import CheckModelSummary

    from eng_harness.adapters import SafeRunHostPort

    async def body() -> None:
        original = tmp_path / "model.FDB"
        original.write_bytes(b"synthetic safe model")
        ports = _ports(tmp_path, control, store, run_dir, clock, ids, files={"model": original})
        host = ports.host_port
        assert isinstance(host, SafeRunHostPort)
        async with ports:
            copy_key = await host.working_copy("model", tmp_path / "copies")
            envelope = await host.check_model(copy_key)
        assert isinstance(envelope, SuccessEnvelope), envelope
        assert envelope.kind == "issues.model_check/1"
        payload = store.get(envelope.result_id).payload
        assert isinstance(payload, dict)
        assert CheckModelSummary.model_validate(envelope.summary) == CheckModelSummary.model_validate(
            payload["summary"]
        )

    anyio.run(body)


def test_locate_opens_original_once_and_never_reopens_a_dead_instance(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """Spec 0017 AC6: the first bind of a known, never-bound file opens the original once on the launched
    instance; a bound key whose instance died stays unlocated instead of being reopened implicitly."""
    from eng_harness.adapters import SafeRunHostPort
    from eng_harness.servers._procinfo import ProcessIdentity

    async def body() -> None:
        original = tmp_path / "model.FDB"
        original.write_bytes(b"synthetic safe model")
        ports = _ports(tmp_path, control, store, run_dir, clock, ids, files={"model": original})
        host = ports.host_port
        assert isinstance(host, SafeRunHostPort)
        async with ports:
            located = await host.locate("model")
            assert located is not None
            assert located.program == "SAFE"
            opens = [call for call in safe_calls(control) if call["tool"] == "safe_open_model"]
            assert len(opens) == 1
            assert opens[0]["path"] == str(original.resolve())

            again = await host.locate("model")
            assert again is not None
            assert again.instance_id == located.instance_id
            assert len([call for call in safe_calls(control) if call["tool"] == "safe_open_model"]) == 1

            inspector = host._session._inspector
            assert isinstance(inspector, SafeLaunchInspector)
            assert located.pid is not None
            inspector.running[located.pid] = ProcessIdentity(located.pid, "died", "SAFE.exe")
            assert await host.locate("model") is None
            assert len([call for call in safe_calls(control) if call["tool"] == "safe_open_model"]) == 1

    anyio.run(body)
