"""The revit-mcp end-to-end slice through `build_ports` (owner's rule; plan 0019 T11/T14 wiring).

One column type update from the first call to the last result against the synthetic fake (no host
program started): preflight and build check, the pid-keyed lock, `model_state`, `working_copy`, a
column type creation and a type parameter write with read-back, `check_model`, `save`, release.
The durable ledger entries of both writes carry the pid-and-`model_id` target (spec 0019 section
4.12), and the work-on-copy save settlement follows the parameter write.
"""

import json
from pathlib import Path
from typing import Any

import anyio
from eng_contract.envelope import Provenance, SuccessEnvelope
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.store import LocationClass, ResultStore, Workspace

from eng_harness.adapters import build_ports
from eng_harness.adapters.revit._session_mcp import RevitMcpHostPort
from eng_harness.ctx import ModelHandle
from eng_harness.servers._platform import platform_inspector, platform_launcher
from workflow.adapters._revit_mcp_case import make_revit_mcp_config

_SET_TYPE_PARAMETERS = "revit_set_family_type_parameters"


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


def _payload(store: ResultStore, envelope: SuccessEnvelope) -> dict[str, Any]:
    payload = store.get(envelope.result_id).payload
    assert isinstance(payload, dict)
    return payload


def test_column_type_update_end_to_end(
    tmp_path: Path, store: ResultStore, run_dir: Path, clock: FixedClock, ids: SeededIdSource
) -> None:
    """Preflight, lock, copy, create a column type, write its neighbour's parameter, check, save."""
    source = tmp_path / "src" / "tower.rvt"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(b"fake-rvt-bytes-original")
    ports = build_ports(
        make_revit_mcp_config(tmp_path),
        Workspace(root=tmp_path / "ws2", classification=LocationClass.LOCAL),
        store,
        run_dir,
        clock,
        ids,
        inspector=platform_inspector(),
        launcher=platform_launcher(platform_inspector()),
        lock_dir=tmp_path / "locks",
        files={"model": source},
    )

    async def body() -> None:
        host, tool_port = ports.host_port, ports.tool_port
        async with ports:
            checks = await host.preflight({})
            assert checks, checks
            assert checks[0].ok, checks
            lease = await host.acquire("revit")
            try:
                copy_key = await host.working_copy("model", tmp_path / "work")
                held = await host.locate(copy_key)
                assert held is not None
                assert held.pid is not None
                before = await host.model_state(copy_key, held.instance_id)
                assert before.loaded
                assert before.model_id is not None
                assert before.revision is not None

                created = await tool_port.call(
                    "revit_create_family_type",
                    {
                        "model": copy_key,
                        "family": "Concrete-Rectangular-Column",
                        "new_type_name": "450x450",
                    },
                    op_id="op-slice-create",
                    model=copy_key,
                )
                assert isinstance(created, SuccessEnvelope), created
                created_payload = _payload(store, created)
                assert created_payload["tool"] == "revit_create_family_type"
                assert created_payload["targets"] == [
                    {"element_id": None, "unique_id": "type-created-0001", "type_id": 300101}
                ]

                value_ref = _value_ref(store, clock, 450.0)
                write_args: dict[str, Any] = {
                    "model": copy_key,
                    "type_id": 300001,
                    "expected_instances": [2000001],
                    "parameter_name": "b",
                    "value_mm": value_ref,
                }
                written = await tool_port.call(_SET_TYPE_PARAMETERS, write_args, op_id="op-slice-write", model=copy_key)
                assert isinstance(written, SuccessEnvelope), written
                preview = await tool_port.preview(_SET_TYPE_PARAMETERS, write_args)
                assert preview.models
                assert isinstance(preview.models[0], ModelHandle)
                assert preview.models[0].model_key == copy_key
                read_back = await tool_port.read_back(_SET_TYPE_PARAMETERS, write_args)
                assert isinstance(read_back, SuccessEnvelope)
                observed = _payload(store, read_back)["value"]
                assert observed["targets"]["type-col-400"]["parameters"]["name:b"] == 450.0

                # The durable ledger target of every write: the bound pid and stamped model_id.
                assert isinstance(host, RevitMcpHostPort)
                stamped = host.stamped_model_id(copy_key)
                assert stamped
                ledger = [
                    json.loads(line)
                    for line in (run_dir / "adapter" / "ops.jsonl").read_text(encoding="utf-8").splitlines()
                ]
                by_op = {entry["op_id"]: entry for entry in ledger}
                assert set(by_op) == {"op-slice-create", "op-slice-write"}
                for entry in by_op.values():
                    assert entry["target"] == {"product": "Revit", "pid": held.pid, "model_id": stamped}

                checked = await host.check_model(copy_key)
                assert isinstance(checked, SuccessEnvelope)
                assert checked.kind == "issues.model_check/1"

                saved = await host.save(copy_key, "main")
                assert saved.model_id == before.model_id
                after = await host.model_state(copy_key, held.instance_id)
                assert after.revision is not None
                assert before.revision is not None
                assert after.revision > before.revision
                assert await host.started_instances("revit") == []
            finally:
                await host.release(lease)

    anyio.run(body)


def test_check_model_envelope_summary_is_payload_summary(
    tmp_path: Path, store: ResultStore, run_dir: Path, clock: FixedClock, ids: SeededIdSource
) -> None:
    """H3: the `issues.model_check/1` envelope summary is the payload's `CheckModelSummary`."""
    from eng_contract.issues import CheckModelSummary

    source = tmp_path / "src" / "tower.rvt"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(b"fake-rvt-bytes-original")
    ports = build_ports(
        make_revit_mcp_config(tmp_path),
        Workspace(root=tmp_path / "ws2", classification=LocationClass.LOCAL),
        store,
        run_dir,
        clock,
        ids,
        inspector=platform_inspector(),
        launcher=platform_launcher(platform_inspector()),
        lock_dir=tmp_path / "locks",
        files={"model": source},
    )

    async def body() -> None:
        host = ports.host_port
        async with ports:
            checks = await host.preflight({})
            assert checks, checks
            assert checks[0].ok, checks
            lease = await host.acquire("revit")
            try:
                copy_key = await host.working_copy("model", tmp_path / "work")
                envelope = await host.check_model(copy_key)
            finally:
                await host.release(lease)
        assert isinstance(envelope, SuccessEnvelope), envelope
        assert envelope.kind == "issues.model_check/1"
        payload = _payload(store, envelope)
        assert CheckModelSummary.model_validate(envelope.summary) == CheckModelSummary.model_validate(
            payload["summary"]
        )

    anyio.run(body)
