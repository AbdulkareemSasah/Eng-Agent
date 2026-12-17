"""Revit-MCP ports wired by `build_ports` (plan 0019 T11; spec 0019 AC13, AC18, AC19, AC20, section 4.12).

The server section dispatches on the adapter name, the synthetic fake runs as a real process
through the platform launcher, and one write runs the full port settlement: preview from the
arguments and the pre-image, the ledgered call, the mandatory read-back, and the work-on-copy
save. A lost write reconciles through the tool port without a resend.
"""

from pathlib import Path
from typing import Any

import anyio
from eng_contract.envelope import FailureEnvelope, Provenance, SuccessEnvelope
from eng_contract.errors import ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.refs import parse_ref
from eng_contract.store import LocationClass, ResultStore, Workspace

from eng_harness.adapters import build_ports
from eng_harness.servers._platform import platform_inspector, platform_launcher
from workflow.adapters._revit_mcp_case import make_revit_mcp_config

_TOOL = "revit_set_family_type_parameters"


def _ports(
    tmp_path: Path, store: ResultStore, run_dir: Path, clock: FixedClock, ids: SeededIdSource, **config_kwargs: Any
) -> Any:
    workspace = Workspace(root=tmp_path / "ws2", classification=LocationClass.LOCAL)
    source = tmp_path / "src" / "tower.rvt"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(b"fake-rvt-bytes-original")
    return build_ports(
        make_revit_mcp_config(tmp_path, **config_kwargs),
        workspace,
        store,
        run_dir,
        clock,
        ids,
        inspector=platform_inspector(),
        launcher=platform_launcher(platform_inspector()),
        lock_dir=tmp_path / "locks",
        files={"model": source},
    )


def _value_ref(store: ResultStore, clock: FixedClock, value: float) -> dict[str, str]:
    """A stored engineering quantity the canonical `value_mm` reference resolves to."""
    record = store.put(
        "harness.run_output/1",
        {"value": {"value": value, "unit": "mm"}},
        Provenance(
            tool="test/value",
            tool_version="test",
            host=None,
            inputs={},
            files=[],
            started_at=clock.now(),
            duration_ms=0,
        ),
        parents=[],
    )
    return {"$ref": f"{record.result_id}#/value"}


def _write_args(model_key: str, value_ref: dict[str, str]) -> dict[str, Any]:
    return {
        "model": model_key,
        "type_id": 300001,
        "expected_instances": [2000001],
        "parameter_name": "b",
        "value_mm": value_ref,
    }


async def _observed_b(ports: Any, store: ResultStore, model_key: str, value_ref: dict[str, str]) -> Any:
    envelope = await ports.tool_port.read_back(_TOOL, _write_args(model_key, value_ref))
    assert envelope is not None
    payload = store.get(envelope.result_id).payload
    assert isinstance(payload, dict)
    value = payload["value"]
    assert isinstance(value, dict)
    targets = value["targets"]
    assert isinstance(targets, dict)
    type_entry = targets["type-col-400"]
    assert isinstance(type_entry, dict)
    parameters = type_entry["parameters"]
    assert isinstance(parameters, dict)
    return parameters["name:b"]


def test_build_ports_dispatches_revit_mcp(
    tmp_path: Path, store: ResultStore, run_dir: Path, clock: FixedClock, ids: SeededIdSource
) -> None:
    """Section 4.12: a `revit-mcp` section gets the MCP host port and tool port; sasaah keeps 0011."""
    from eng_harness.adapters.revit._session_mcp import RevitMcpHostPort
    from eng_harness.adapters.revit._toolport_mcp import RevitMcpToolPort

    async def body() -> None:
        ports = _ports(tmp_path, store, run_dir, clock, ids)
        assert isinstance(ports.host_port, RevitMcpHostPort)
        assert isinstance(ports.tool_port, RevitMcpToolPort)
        assert (await ports.tool_port.describe("revit_create_family_type")).name == "revit_create_family_type"
        assert ports.tool_port.supports_reconcile(_TOOL)
        async with ports:
            checks = await ports.host_port.preflight({})
            assert checks, checks
            assert checks[0].ok, checks

    anyio.run(body)


def test_write_preview_call_and_read_back(
    tmp_path: Path, store: ResultStore, run_dir: Path, clock: FixedClock, ids: SeededIdSource
) -> None:
    """Section 4.12: preview (arguments plus pre-image, nothing sent), ledgered call, read-back, save."""

    async def body() -> None:
        ports = _ports(tmp_path, store, run_dir, clock, ids)
        async with ports:
            host = ports.host_port
            copy_key = await host.working_copy("model", tmp_path / "work")
            held = await host.locate(copy_key)
            assert held is not None
            before = await host.model_state(copy_key, held.instance_id)
            value_ref = _value_ref(store, clock, 450.0)
            args = _write_args(copy_key, value_ref)
            assert await _observed_b(ports, store, copy_key, value_ref) == 400.0
            preview = await ports.tool_port.preview(_TOOL, args)
            assert preview.items
            assert len(preview.items[0].refs) >= 2  # canonical arguments and pre-image
            assert preview.models
            assert preview.models[0].model_key == copy_key
            assert preview.models[0].model_id != host.stamped_model_id(copy_key)  # harness id; stamp rides the ledger
            assert await _observed_b(ports, store, copy_key, value_ref) == 400.0  # the preview sent nothing
            answer = await ports.tool_port.call(_TOOL, args, op_id="op-write-1", model=copy_key)
            assert isinstance(answer, SuccessEnvelope), answer
            assert answer.kind == "harness.revit_write_result/1"
            assert await _observed_b(ports, store, copy_key, value_ref) == 450.0
            after = await host.model_state(copy_key, held.instance_id)
            # One bump for the write and one for the work-on-copy save settlement.
            assert after.revision == (before.revision or 0) + 2

    anyio.run(body)


def test_reconcile_lost_write_through_tool_port(
    tmp_path: Path, store: ResultStore, run_dir: Path, clock: FixedClock, ids: SeededIdSource
) -> None:
    """AC18: a lost reply wedges the host; reconcile through the port answers applied, no resend."""

    async def body() -> None:
        ports = _ports(
            tmp_path,
            store,
            run_dir,
            clock,
            ids,
            env_extra={"FAKE_REVIT_TIMEOUT_AFTER_APPLY": _TOOL},
        )
        async with ports:
            host = ports.host_port
            copy_key = await host.working_copy("model", tmp_path / "work")
            held = await host.locate(copy_key)
            assert held is not None
            before = await host.model_state(copy_key, held.instance_id)
            value_ref = _value_ref(store, clock, 450.0)
            args = _write_args(copy_key, value_ref)
            answer = await ports.tool_port.call(_TOOL, args, op_id="op-lost-1", model=copy_key)
            assert isinstance(answer, FailureEnvelope), answer
            assert answer.error.code is ErrorCode.TIMEOUT_UNKNOWN_OUTCOME
            outcome = await ports.tool_port.reconcile(_TOOL, args, "op-lost-1")
            assert outcome.outcome == "applied"
            (evidence_ref,) = outcome.evidence
            result_id, _path = parse_ref(evidence_ref.ref)
            evidence = store.get(result_id).payload
            assert isinstance(evidence, dict)
            evidence_value = evidence["value"]
            assert isinstance(evidence_value, dict)
            evidence_server = evidence_value["server"]
            assert isinstance(evidence_server, dict)
            assert evidence_server["status"] == "applied"
            assert await _observed_b(ports, store, copy_key, value_ref) == 450.0
            after = await host.model_state(copy_key, held.instance_id)
            # Applied exactly once on the server: one revision bump, no resend, no save settlement.
            assert after.revision == (before.revision or 0) + 1

    anyio.run(body)
