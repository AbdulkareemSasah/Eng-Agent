"""SAP2000 reconciliation through the server's report (plan 0018 T5; spec 0018 AC14, AC15, §4.6).

A write cut off by a timeout is reconciled by calling `sap_reconcile_operation` with the journaled
op_id; the stored report (`applied`, `partial` with the missing items, `not_applied`, with the
evidence) is the reconciliation evidence. A reconcile of an op_id the server never journaled is
`not_applied` (an error envelope `NOT_FOUND`), and the same op_id with different inputs is the
server's `CONFLICT`, mapped without retry. Analysis and design stay `unknown` whatever the host
answers (0002 H-G7 carries over). The cuts below drive the timed-out write straight over the session
(the port's dry_run-first path is covered fault-free in `test_sap2000_mcp_edits.py`); the port
reconciles. On machines without /proc these tests fail; the lead runs them on Linux.
The adapter imports are inside the tests so a missing module fails the test.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.envelope import FailureEnvelope, SuccessEnvelope
from eng_contract.errors import ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.params import ParamModel
from eng_contract.store import ResultStore

from eng_harness.adapters._args import HostTarget
from eng_harness.adapters._envelope import parse_reply
from eng_harness.adapters._toolport import Binding, LostWrite
from eng_harness.errors import ToolFailed
from eng_harness.ports import Reconciliation
from eng_harness.servers import CallEffect

from . import _sap2000_mcp_case as case
from .test_sap2000_mcp_edits import _PID, CHECK, HOST, Rig, _Binder, _run, _stub_config, _StubCaller

_MATERIAL = {
    "material_type": "concrete",
    "elastic_modulus_mpa": 30000.0,
    "poisson_ratio": 0.2,
    "thermal_coeff_per_c": 0.00001,
    "unit_weight_kn_m3": 25.0,
    "fc_mpa": 30.0,
}
_SECTION = {"material": "C30", "shape": {"kind": "rectangle", "depth_mm": 400.0, "width_mm": 400.0}}


class _Stub(ParamModel):
    """A placeholder canonical model for the long-tool branch, which reads no arguments."""

    model: str = "m"


def _port_items(tool: str) -> list[dict[str, Any]]:
    """Two canonical items for `tool` (the port call and its reconcile share the first)."""
    if tool == "sap_define_materials":
        return [{"name": "M9", **_MATERIAL}, {"name": "M10", **_MATERIAL}]
    if tool == "sap_define_frame_sections":
        return [{"name": "RS9", **_SECTION}, {"name": "RS10", **_SECTION}]
    if tool == "sap_assign_frame_sections":
        return [{"name": "F1", "section": "FSEC-R"}, {"name": "F2", "section": "FSEC-R"}]
    if tool == "sap_delete_definitions":
        return [{"kind": "load_pattern", "name": "PX1"}, {"kind": "load_pattern", "name": "PX2"}]
    if tool == "sap_add_frames":
        return [
            {"point1": "J1", "point2": "J3", "section": "FSEC-R"},
            {"point1": "J3", "point2": "J4", "section": "FSEC-R"},
        ]
    raise AssertionError(f"no canonical items for {tool}")


async def _reconcile(rig: Rig, tool: str, op_id: str) -> tuple[Reconciliation, dict[str, Any]]:
    """Reconcile `op_id` of `tool` through the port with its stored report."""
    from typing import cast

    found = await rig.port.reconcile(tool, {"model": "m", "items": _port_items(tool)}, op_id)
    assert isinstance(found, Reconciliation), found
    assert len(found.evidence) == 1
    return found, cast(dict[str, Any], rig.store.payload(found.evidence[0].ref)["value"])


# (tool, case, expected outcome, expected missing names)
CASES = [
    ("sap_define_materials", "cut_off", "applied", ()),
    ("sap_define_materials", "one_gone", "partial", ("M10",)),
    ("sap_define_materials", "all_gone", "not_applied", ("M9", "M10")),
    ("sap_define_materials", "before_apply", "not_applied", ()),
    ("sap_define_frame_sections", "cut_off", "applied", ()),
    ("sap_define_frame_sections", "one_gone", "partial", ("RS10",)),
    ("sap_define_frame_sections", "all_gone", "not_applied", ("RS9", "RS10")),
    ("sap_define_frame_sections", "before_apply", "not_applied", ()),
    ("sap_assign_frame_sections", "cut_off", "applied", ()),
    ("sap_assign_frame_sections", "before_apply", "not_applied", ()),
    ("sap_add_frames", "cut_off", "applied", ()),
    ("sap_add_frames", "before_apply", "not_applied", ()),
    ("sap_delete_definitions", "cut_off", "applied", ()),
    ("sap_delete_definitions", "one_back", "partial", ("PX2",)),
    ("sap_delete_definitions", "all_back", "not_applied", ("PX1", "PX2")),
    ("sap_delete_definitions", "before_apply", "not_applied", ()),
]


@pytest.mark.parametrize(("tool", "case", "expected", "missing"), CASES, ids=[f"{t}-{c}" for t, c, _, _ in CASES])
def test_reconcile_outcomes(
    tool: str,
    case: str,
    expected: str,
    missing: tuple[str, ...],
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """The server report decides: applied after the write, partial with the missing items, not_applied."""

    async def body(rig: Rig) -> None:
        op = "op-1"
        if tool == "sap_delete_definitions":
            await rig.raw(
                "sap_define_load_patterns",
                {
                    "op_id": "op-0",
                    "items": [{"name": "PX1", "pattern_type": "live"}, {"name": "PX2", "pattern_type": "live"}],
                },
            )
        rig.arm("timeout_before_apply" if case == "before_apply" else "timeout_after_apply", tool)
        reply = await rig.port.call(tool, {"model": "m", "items": _port_items(tool)}, op_id=op, model="m")
        assert isinstance(reply, FailureEnvelope), reply
        assert reply.error.code is (
            ErrorCode.TIMEOUT_NO_EFFECT if case == "before_apply" else ErrorCode.TIMEOUT_UNKNOWN_OUTCOME
        )
        if case == "one_gone":
            await _remove(rig, tool, keep_first=True)
        elif case == "all_gone":
            await _remove(rig, tool, keep_first=False)
        elif case == "one_back":
            await rig.raw(
                "sap_define_load_patterns", {"op_id": "op-2", "items": [{"name": "PX2", "pattern_type": "live"}]}
            )
        elif case == "all_back":
            await rig.raw(
                "sap_define_load_patterns",
                {
                    "op_id": "op-2",
                    "items": [{"name": "PX1", "pattern_type": "live"}, {"name": "PX2", "pattern_type": "live"}],
                },
            )
        found, report = await _reconcile(rig, tool, op)
        assert found.outcome == expected
        assert found.missing == missing
        assert report["op_id"] == op
        assert report["status"] == expected
        assert tuple(sorted(item["name"] for item in report["missing_items"])) == tuple(sorted(missing))

    _run(tmp_path, control, store, run_dir, clock, ids, body)


async def _remove(rig: Rig, tool: str, *, keep_first: bool) -> None:
    """Delete the written objects host-side: the second one, or both, so the report goes partial or not_applied."""
    if tool == "sap_define_materials":
        names = ["M10"] if keep_first else ["M9", "M10"]
        kinds = [("material", name) for name in names]
    elif tool == "sap_define_frame_sections":
        names = ["RS10"] if keep_first else ["RS9", "RS10"]
        kinds = [("frame_section", name) for name in names]
    else:
        raise AssertionError(f"no host delete for {tool}")
    await rig.raw(
        "sap_delete_definitions",
        {"op_id": "op-del", "confirm": True, "items": [{"kind": kind, "name": name} for kind, name in kinds]},
    )


def test_op_id_conflict(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """AC15: the same op_id with different inputs is `CONFLICT`, mapped without retry; the same
    inputs replay the first result."""

    async def body(rig: Rig) -> None:
        first = {"model": "m", "items": [{"name": "M9", **_MATERIAL}]}
        reply = await rig.port.call("sap_define_materials", first, op_id="op-1", model="m")
        assert isinstance(reply, SuccessEnvelope), reply
        changed = {"model": "m", "items": [{"name": "M10", **_MATERIAL}]}
        conflict = await rig.port.call("sap_define_materials", changed, op_id="op-1", model="m")
        assert isinstance(conflict, FailureEnvelope), conflict
        assert conflict.error.code is ErrorCode.CONFLICT
        assert [tool for _, tool in rig.recorder.sent].count("sap_define_materials") == 3  # dry, apply, dry
        replayed = await rig.raw(
            "sap_define_materials",
            {
                "op_id": "op-1",
                "items": [
                    {
                        "name": "M9",
                        "material_type": "concrete",
                        "elastic_modulus_MPa": 30000.0,
                        "poisson_ratio": 0.2,
                        "thermal_coeff_per_C": 0.00001,
                        "unit_weight_kN_m3": 25.0,
                        "fc_MPa": 30.0,
                    }
                ],
            },
        )
        assert replayed["data"]["op_id"] == "op-1"  # the server replays the first result for the same inputs
        assert [row["name"] for row in replayed["data"]["change_set"]["created"]] == ["M9"]
        assert any(warning.get("code") == "HOST_WARNING" for warning in replayed["warnings"])

    _run(tmp_path, control, store, run_dir, clock, ids, body)


def test_reconcile_unknown_op_id_not_applied(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """A reconcile of an op_id the server never journaled is `not_applied`, not `INTERNAL`:
    the `NOT_FOUND` error envelope maps to the spec outcome."""

    async def body(rig: Rig) -> None:
        args = {"model": "m", "items": [{"name": "F9", "section": "FSEC-R"}]}
        reply = await rig.port.call("sap_assign_frame_sections", args, op_id="op-1", model="m")
        assert isinstance(reply, FailureEnvelope), reply
        assert reply.error.code is ErrorCode.NOT_FOUND  # no frame F9: nothing was journaled
        found, report = await _reconcile(rig, "sap_assign_frame_sections", "op-1")
        assert found.outcome == "not_applied"
        assert found.missing == ()
        assert report["op_id"] == "op-1"

    _run(tmp_path, control, store, run_dir, clock, ids, body)


def test_reconcile_report_malformed() -> None:
    """A reconcile report without its rows is `UNEXPECTED_REPLY`, never a bare `KeyError`."""
    from eng_contract.errors import ContractError, ErrorCode

    from eng_harness.adapters.sap2000_mcp._reconcile import SapReconciler

    async def body() -> None:
        lost = LostWrite(
            descriptor=_descriptor("sap_define_materials"),
            model=_Stub(),
            binding=Binding(target=HostTarget(product="SAP2000", pid=_PID), host=HOST),
            known=False,
            pre_image=None,
        )

        async def read(name: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
            del name, arguments, effect
            return {"data": {"op_id": "op-1", "status": "applied"}}

        with pytest.raises(ContractError) as caught:
            await SapReconciler().decide(lost, read, "op-1")
        assert caught.value.detail.code is ErrorCode.HOST_ERROR
        assert caught.value.detail.host_code == "UNEXPECTED_REPLY"

    anyio.run(body)


def test_reconcile_unknown_status_malformed() -> None:
    """A reconcile report with an unknown status is `UNEXPECTED_REPLY`."""

    async def body() -> None:
        from eng_contract.errors import ContractError, ErrorCode

        from eng_harness.adapters.sap2000_mcp._reconcile import SapReconciler

        lost = LostWrite(
            descriptor=_descriptor("sap_define_materials"),
            model=_Stub(),
            binding=Binding(target=HostTarget(product="SAP2000", pid=_PID), host=HOST),
            known=False,
            pre_image=None,
        )

        async def read(name: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
            del name, arguments, effect
            return {"data": {"op_id": "op-1", "status": "bogus", "missing_items": [], "applied_items": []}}

        with pytest.raises(ContractError) as caught:
            await SapReconciler().decide(lost, read, "op-1")
        assert caught.value.detail.code is ErrorCode.HOST_ERROR
        assert caught.value.detail.host_code == "UNEXPECTED_REPLY"

    anyio.run(body)


def test_reconcile_propagates_non_timeout() -> None:
    """A reconcile read failure other than `NOT_FOUND` propagates to the caller."""
    from eng_contract.errors import ContractError, ErrorCode

    from eng_harness.adapters.sap2000_mcp._reconcile import SapReconciler

    async def body() -> None:
        lost = LostWrite(
            descriptor=_descriptor("sap_define_materials"),
            model=_Stub(),
            binding=Binding(target=HostTarget(product="SAP2000", pid=_PID), host=HOST),
            known=False,
            pre_image=None,
        )

        async def read(name: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
            del name, arguments, effect
            raise ContractError(ErrorCode.HOST_ERROR, "the host is down", retryable=False)

        with pytest.raises(ContractError) as caught:
            await SapReconciler().decide(lost, read, "op-1")
        assert caught.value.detail.code is ErrorCode.HOST_ERROR

    anyio.run(body)


def _descriptor(name: str) -> Any:
    """The packaged allowlist descriptor of `name` (imported late so a missing module fails the test)."""
    from eng_harness.adapters.sap2000_mcp import sap2000_mcp_allowlist

    return sap2000_mcp_allowlist().descriptor(name)


LONG = [
    ("sap_run_analysis", ErrorCode.TIMEOUT_UNKNOWN_OUTCOME),
    ("sap_run_design", ErrorCode.TIMEOUT_NO_EFFECT),
]


@pytest.mark.parametrize(("tool", "code"), LONG, ids=[f"{t}-{c.value}" for t, c in LONG])
def test_long_tools_unknown_without_proof_of_end(
    tool: str,
    code: ErrorCode,
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """Analysis and design are `unknown` whatever the host answers; the adapter sends no re-run."""

    async def body(rig: Rig) -> None:
        from eng_harness.adapters.sap2000_mcp._reconcile import SapReconciler

        saved = await rig.raw(
            "sap_save_model_as", {"op_id": "op-0", "path": str(tmp_path / "model.SDB")}, CallEffect.WRITE
        )
        assert saved["data"]["saved_to"] == str(tmp_path / "model.SDB")
        if tool == "sap_run_design":
            started = await rig.raw("sap_run_analysis", {"op_id": "op-1", "wait": True}, CallEffect.WRITE)
            assert started["data"]["status"] == "finished"  # the design needs current analysis results
        rig.arm("timeout_after_apply" if code is ErrorCode.TIMEOUT_UNKNOWN_OUTCOME else "timeout_before_apply", tool)
        result = await rig.raw_result(
            tool, {"op_id": "op-2", **({"wait": True} if "analysis" in tool else {"design_kind": "steel"})}
        )
        assert result.is_error  # the server answers the timeout as an error envelope; nothing is raised
        envelope = case.sap_body(result)
        assert envelope["error"]["code"] == code.value

        async def read(name: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
            result = await rig.recorder.call("sap2000", "main", name, arguments, effect)
            return parse_reply(result.model_dump(by_alias=True))

        lost = LostWrite(
            descriptor=_descriptor(tool),
            model=_Stub(),
            binding=Binding(target=HostTarget(product="SAP2000", pid=_PID), host=HOST),
            known=False,
            pre_image=None,
        )
        calls = len(rig.recorder.sent)
        found = await SapReconciler().decide(lost, read, "op-1")
        assert found.outcome == "unknown"
        assert found.missing == ()
        assert found.evidence["proof_of_end"] is False
        assert len(rig.recorder.sent) == calls + 1  # the status read only; no second run was sent

    _run(tmp_path, control, store, run_dir, clock, ids, body)


def test_long_malformed_status() -> None:
    """A model status without its lock flag is `UNEXPECTED_REPLY`, never a bare `KeyError`."""
    from eng_contract.errors import ContractError, ErrorCode

    from eng_harness.adapters.sap2000_mcp._reconcile import SapReconciler

    async def body() -> None:
        lost = LostWrite(
            descriptor=_descriptor("sap_run_analysis"),
            model=_Stub(),
            binding=Binding(target=HostTarget(product="SAP2000", pid=_PID), host=HOST),
            known=False,
            pre_image=None,
        )

        async def read(name: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
            del name, arguments, effect
            return {"data": {}}

        with pytest.raises(ContractError) as caught:
            await SapReconciler().decide(lost, read, "op-1")
        assert caught.value.detail.code is ErrorCode.HOST_ERROR
        assert caught.value.detail.host_code == "UNEXPECTED_REPLY"

    anyio.run(body)


def test_reconcile_unwired(
    tmp_path: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """Reconcile without a reconciler is `INVALID_ARGUMENT`."""
    from eng_contract.errors import ContractError, ErrorCode

    from eng_harness.adapters._ledger import WriteLedger
    from eng_harness.adapters.sap2000_mcp._edits import SapToolPort
    from eng_harness.adapters.sap2000_mcp._errors import SapErrorMapper

    async def scenario() -> None:
        port = SapToolPort(
            binder=_Binder(),
            config=_stub_config(),
            server="sap2000",
            caller=_StubCaller(_no_calls),
            store=store,
            ledger=WriteLedger(run_dir),
            clock=clock,
            ids=ids,
            check=CHECK,
            errors=SapErrorMapper(ids),
        )
        with pytest.raises(ContractError) as caught:
            await port.reconcile("sap_define_materials", {"model": "m"}, op_id="op-1")
        assert caught.value.detail.code is ErrorCode.INVALID_ARGUMENT

    anyio.run(scenario)


async def _no_calls(
    server: str,
    role: str,
    tool: str,
    arguments: dict[str, Any],
    effect: CallEffect,
) -> Any:
    del server, role, tool, arguments, effect
    raise AssertionError("no host call is sent")


def test_reconcile_read_timeout_unknown(
    tmp_path: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """A timed-out reconcile read is `unknown` with the read failure as evidence."""
    from eng_contract.errors import ContractError, ErrorCode
    from mcp import types

    from eng_harness.adapters._ledger import WriteLedger
    from eng_harness.adapters.sap2000_mcp._edits import SapToolPort
    from eng_harness.adapters.sap2000_mcp._errors import SapErrorMapper
    from eng_harness.adapters.sap2000_mcp._reconcile import SapReconciler

    async def scenario() -> None:
        async def call(
            server: str,
            role: str,
            tool: str,
            arguments: dict[str, Any],
            effect: CallEffect,
        ) -> types.CallToolResult:
            del server, role, arguments, effect
            if tool == "sap_reconcile_operation":
                raise ToolFailed(ContractError(ErrorCode.TIMEOUT_UNKNOWN_OUTCOME, "timed out", op_id="op-1").detail)
            body = {
                "ok": True,
                "kind": "sap.define_materials/1",
                "summary": {},
                "data": {"op_id": "op-1", "dry_run": True, "change_set": {}},
                "warnings": [],
                "provenance": {},
            }
            return types.CallToolResult(content=[types.TextContent(type="text", text=json.dumps(body))])

        port = SapToolPort(
            binder=_Binder(),
            config=_stub_config(),
            server="sap2000",
            caller=_StubCaller(call),
            store=store,
            ledger=WriteLedger(run_dir),
            clock=clock,
            ids=ids,
            check=CHECK,
            errors=SapErrorMapper(ids),
            reconciler=SapReconciler(),
        )
        args: dict[str, Any] = {
            "model": "m",
            "items": [
                {
                    "name": "M9",
                    "material_type": "concrete",
                    "elastic_modulus_mpa": 30000.0,
                    "poisson_ratio": 0.2,
                    "thermal_coeff_per_c": 0.00001,
                    "unit_weight_kn_m3": 25.0,
                }
            ],
        }
        found = await port.reconcile("sap_define_materials", args, op_id="op-1")
        assert found.outcome == "unknown"
        assert found.missing == ()
        assert store.payload(found.evidence[0].ref)["value"] == {"read_failed": ErrorCode.TIMEOUT_UNKNOWN_OUTCOME.value}

    anyio.run(scenario)


def test_dry_run_timeout_reconciles_not_applied(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """A timeout on the dry_run journals nothing: reconcile is not_applied and a fresh op_id succeeds."""

    async def body(rig: Rig) -> None:
        args: dict[str, Any] = {"model": "m", "items": [{"name": "M9", **_MATERIAL}]}
        rig.arm("timeout_before_apply", "sap_define_materials")
        reply = await rig.port.call("sap_define_materials", args, op_id="op-1", model="m")
        assert isinstance(reply, FailureEnvelope), reply
        assert reply.error.code is ErrorCode.TIMEOUT_NO_EFFECT
        found, report = await _reconcile(rig, "sap_define_materials", "op-1")
        assert found.outcome == "not_applied"
        assert found.missing == ()
        assert report["op_id"] == "op-1"
        retry = await rig.port.call(
            "sap_define_materials",
            {"model": "m", "items": [{"name": "M10", **_MATERIAL}]},
            op_id="op-2",
            model="m",
        )
        assert isinstance(retry, SuccessEnvelope), retry

    _run(tmp_path, control, store, run_dir, clock, ids, body)
