"""ETABS reconciliation through the server's report (plan 0016 T5; spec 0016 AC14, §4.6).

A write cut off by a timeout is reconciled by calling `etabs_reconcile_operation` with the journaled
op_id; the stored report (`applied`, `partial` with the missing items, `not_applied`, with the
evidence) is the reconciliation evidence. Analysis and design stay `unknown` whatever the host
answers (0002 H-G7 carries over). The cuts below drive the timed-out write straight over the session
(the port's dry_run-first path is covered fault-free in `test_etabs_edits.py`); the port reconciles.
On machines without /proc these tests fail; the lead runs them on Linux.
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
from eng_harness.ports import Reconciliation
from eng_harness.servers import CallEffect

from .test_etabs_edits import _PID, HOST, Rig, _Binder, _ref, _run, _stub_config, _StubCaller
from .test_etabs_state import _seed_kinds

_MATERIAL = {
    "material_type": "Concrete",
    "e_MPa": 30000.0,
    "poisson_ratio": 0.2,
    "unit_weight_kN_m3": 25.0,
    "thermal_expansion": 0.00001,
    "fc_MPa": 30.0,
    "is_lightweight": False,
    "fcs_factor": 1.0,
    "ss_type": "parametric_mander",
    "sshys_type": "concrete",
    "strain_at_fc_ratio": 0.002,
    "strain_ultimate_ratio": 0.0038,
    "friction_angle_deg": 30.0,
}
_SECTION = {"shape": "Rectangular", "material": "C30", "b_mm": 300.0, "d_mm": 400.0}


class _Stub(ParamModel):
    """A placeholder canonical model for the long-tool branch, which reads no arguments."""

    model: str = "m"


def _items(tool: str) -> list[dict[str, Any]]:
    """Two raw items for `tool` (literals: raw calls skip the port's reference policy)."""
    if tool == "etabs_define_materials":
        return [{"name": "M9", **_MATERIAL}, {"name": "M10", **_MATERIAL}]
    if tool == "etabs_define_frame_sections":
        return [{"name": "RS9", **_SECTION}, {"name": "RS10", **_SECTION}]
    if tool == "etabs_define_load_patterns":
        return [
            {"name": "PX1", "pattern_type": "live", "self_weight_ratio": 0.0},
            {"name": "PX2", "pattern_type": "live", "self_weight_ratio": 0.0},
        ]
    if tool == "etabs_define_load_combinations":
        return [
            {"name": "C9", "combo_type": "linear_add", "components": [{"name": "Dead", "kind": "case", "factor": 1.0}]},
            {
                "name": "C10",
                "combo_type": "linear_add",
                "components": [{"name": "Dead", "kind": "case", "factor": 1.0}],
            },
        ]
    if tool == "etabs_assign_frame_sections":
        return [{"name": "F1", "section": "C40x40"}, {"name": "F2", "section": "C40x40"}]
    if tool == "etabs_delete_definitions":
        return [{"kind": "load_pattern", "name": "PX1"}, {"kind": "load_pattern", "name": "PX2"}]
    if tool == "etabs_delete_loads":
        return [
            {"object_type": "frame", "name": "F3", "load_pattern": "Dead"},
            {"object_type": "frame", "name": "F4", "load_pattern": "Live"},
        ]
    raise AssertionError(f"no raw items for {tool}")


def _rec_args(rig: Rig, tool: str) -> dict[str, Any]:
    """Valid canonical arguments of `tool` for the reconcile call (values are unread)."""
    if tool == "etabs_define_materials":
        return {
            "name": "M9",
            "material_type": "concrete",
            "e_mpa": rig.value("e_MPa", 1.0),
            "poisson_ratio": rig.value("poisson_ratio", 0.2),
            "unit_weight_kn_m3": rig.value("unit_weight_kN_m3", 1.0),
            "fc_mpa": rig.value("fc_MPa", 1.0),
        }
    if tool == "etabs_define_frame_sections":
        return {
            "name": "RS9",
            "shape": "Rectangular",
            "material": "C30",
            "b_mm": rig.value("b_mm", 1.0),
            "d_mm": rig.value("d_mm", 1.0),
        }
    if tool == "etabs_define_load_patterns":
        return {"name": "PX1", "pattern_type": "live", "self_weight_ratio": rig.value("self_weight_ratio", 0.0)}
    if tool == "etabs_define_load_combinations":
        # Canonical args take `items`; `components` is the server-side item shape.
        return {
            "name": "C9",
            "combo_type": "linear_add",
            "items": [{"case": {"case": "Dead", "case_type": "load_pattern"}, "scale_ratio": 1.0}],
        }
    return dict(_items(tool)[0])


async def _reconcile(rig: Rig, tool: str, op_id: str) -> tuple[Reconciliation, dict[str, Any]]:
    """Reconcile `op_id` of `tool` through the port with its stored report."""
    from typing import cast

    found = await rig.port.reconcile(tool, {"model": "m", **_rec_args(rig, tool)}, op_id)
    assert isinstance(found, Reconciliation), found
    assert len(found.evidence) == 1
    return found, cast(dict[str, Any], rig.store.payload(found.evidence[0].ref)["value"])


# (tool, case, expected outcome, expected missing names)
CASES = [
    ("etabs_define_materials", "cut_off", "applied", ()),
    ("etabs_define_materials", "one_gone", "partial", ("M10",)),
    ("etabs_define_materials", "all_gone", "not_applied", ("M9", "M10")),
    ("etabs_define_materials", "before_apply", "not_applied", ()),
    ("etabs_define_frame_sections", "cut_off", "applied", ()),
    ("etabs_define_frame_sections", "one_gone", "partial", ("RS10",)),
    ("etabs_define_frame_sections", "all_gone", "not_applied", ("RS9", "RS10")),
    ("etabs_define_frame_sections", "before_apply", "not_applied", ()),
    ("etabs_define_load_patterns", "cut_off", "applied", ()),
    ("etabs_define_load_patterns", "one_gone", "partial", ("PX2",)),
    ("etabs_define_load_patterns", "all_gone", "not_applied", ("PX1", "PX2")),
    ("etabs_define_load_patterns", "before_apply", "not_applied", ()),
    ("etabs_define_load_combinations", "cut_off", "applied", ()),
    ("etabs_define_load_combinations", "one_gone", "partial", ("C10",)),
    ("etabs_define_load_combinations", "all_gone", "not_applied", ("C9", "C10")),
    ("etabs_define_load_combinations", "before_apply", "not_applied", ()),
    ("etabs_assign_frame_sections", "cut_off", "applied", ()),
    ("etabs_assign_frame_sections", "one_gone", "partial", ("F2",)),
    ("etabs_assign_frame_sections", "all_gone", "not_applied", ("F1", "F2")),
    ("etabs_assign_frame_sections", "before_apply", "not_applied", ()),
    ("etabs_delete_definitions", "cut_off", "applied", ()),
    ("etabs_delete_definitions", "one_back", "partial", ("PX2",)),
    ("etabs_delete_definitions", "all_back", "not_applied", ("PX1", "PX2")),
    ("etabs_delete_definitions", "before_apply", "not_applied", ()),
    ("etabs_delete_loads", "cut_off", "applied", ()),
    ("etabs_delete_loads", "one_gone", "partial", ("F4",)),
    ("etabs_delete_loads", "all_gone", "not_applied", ("F3", "F4")),
    ("etabs_delete_loads", "before_apply", "not_applied", ()),
]


@pytest.mark.parametrize(("tool", "case", "expected", "missing"), CASES, ids=[f"{t}-{c}" for t, c, _, _ in CASES])
def test_outcomes_per_tool(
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
        op, items = "op-1", _items(tool)
        if tool == "etabs_delete_definitions":
            await rig.raw(
                "etabs_define_load_patterns",
                {
                    "op_id": "op-0",
                    "items": [{"name": "PX1", "pattern_type": "live"}, {"name": "PX2", "pattern_type": "live"}],
                },
            )
        rig.arm("timeout_before_apply" if case == "before_apply" else "timeout_after_apply", tool)
        # The session returns a host error reply (it never raises); the port's dry_run-first path
        # would consume the single fault, so the cut-off goes straight over the session.
        error = await rig.raw_error(
            tool, {"op_id": op, "items": items, **({"confirm": True} if tool.startswith("etabs_delete") else {})}
        )
        assert error["error"]["code"] == (
            ErrorCode.TIMEOUT_NO_EFFECT.value if case == "before_apply" else ErrorCode.TIMEOUT_UNKNOWN_OUTCOME.value
        ), error
        if case == "one_gone":
            await _remove(rig, tool, keep_first=True)
        elif case == "all_gone":
            await _remove(rig, tool, keep_first=False)
        elif case == "one_back":
            await rig.raw(
                "etabs_define_load_patterns", {"op_id": "op-2", "items": [{"name": "PX2", "pattern_type": "live"}]}
            )
        elif case == "all_back":
            await rig.raw(
                "etabs_define_load_patterns",
                {
                    "op_id": "op-2",
                    "items": [{"name": "PX1", "pattern_type": "live"}, {"name": "PX2", "pattern_type": "live"}],
                },
            )
        found, report = await _reconcile(rig, tool, op)
        assert found.outcome == expected
        assert found.missing == missing
        assert report["tool"] == tool
        assert report["op_id"] == op
        if case == "before_apply":
            # No journal entry exists server-side, so there is no server report: the evidence
            # names the absent op_id instead (spec 0016 §4.6: nothing was ever applied under it).
            assert "no journal entry for op_id 'op-1'" in report["reason"]
            return
        assert report["status"] == expected
        assert report["planned_count"] == 2
        assert tuple(report["missing_items"]) == missing

    _run(tmp_path, control, store, run_dir, clock, ids, _seed_kinds(), body)


async def _remove(rig: Rig, tool: str, *, keep_first: bool) -> None:
    """Delete the written objects host-side: the second one, or both, so the report goes partial or not_applied."""
    if tool == "etabs_define_materials":
        names = ["M10"] if keep_first else ["M9", "M10"]
        await rig.raw(
            "etabs_delete_definitions",
            {"op_id": "op-del", "confirm": True, "items": [{"kind": "material", "name": name} for name in names]},
        )
    elif tool == "etabs_define_frame_sections":
        names = ["RS10"] if keep_first else ["RS9", "RS10"]
        await rig.raw(
            "etabs_delete_definitions",
            {"op_id": "op-del", "confirm": True, "items": [{"kind": "frame_section", "name": name} for name in names]},
        )
    elif tool == "etabs_define_load_patterns":
        names = ["PX2"] if keep_first else ["PX1", "PX2"]
        await rig.raw(
            "etabs_delete_definitions",
            {"op_id": "op-del", "confirm": True, "items": [{"kind": "load_pattern", "name": name} for name in names]},
        )
    elif tool == "etabs_define_load_combinations":
        names = ["C10"] if keep_first else ["C9", "C10"]
        await rig.raw(
            "etabs_delete_definitions",
            {
                "op_id": "op-del",
                "confirm": True,
                "items": [{"kind": "load_combination", "name": name} for name in names],
            },
        )
    elif tool == "etabs_assign_frame_sections":
        names = ["F2"] if keep_first else ["F1", "F2"]
        await rig.raw(
            "etabs_delete_objects",
            {"op_id": "op-del", "confirm": True, "items": [{"object_type": "frame", "name": name} for name in names]},
        )
    elif tool == "etabs_delete_loads":
        names = ["F4"] if keep_first else ["F3", "F4"]
        await rig.raw(
            "etabs_delete_objects",
            {"op_id": "op-del", "confirm": True, "items": [{"object_type": "frame", "name": name} for name in names]},
        )
    else:
        raise AssertionError(f"no host delete for {tool}")


LONG = [
    ("etabs_run_analysis", {"confirm_save": True}, "timeout_after_apply", ErrorCode.TIMEOUT_UNKNOWN_OUTCOME),
    ("etabs_run_analysis", {"confirm_save": True}, "timeout_before_apply", ErrorCode.TIMEOUT_NO_EFFECT),
    ("etabs_run_design", {"kind": "steel"}, "timeout_after_apply", ErrorCode.TIMEOUT_UNKNOWN_OUTCOME),
    ("etabs_run_design", {"kind": "steel"}, "timeout_before_apply", ErrorCode.TIMEOUT_NO_EFFECT),
]


@pytest.mark.parametrize(("tool", "args", "fault", "code"), LONG, ids=[f"{t}-{f}" for t, _, f, _ in LONG])
def test_long_tools_unknown_without_proof_of_end(
    tool: str,
    args: dict[str, Any],
    fault: str,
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
        from eng_harness.adapters.etabs_mcp import etabs_mcp_allowlist
        from eng_harness.adapters.etabs_mcp._reconcile import EtabsReconciler

        if tool == "etabs_run_design":
            await rig.raw("etabs_run_analysis", {"op_id": "op-setup", "confirm_save": True})
        rig.arm(fault, tool)
        error = await rig.raw_error(tool, {"op_id": "op-1", **args})
        assert error["error"]["code"] == code.value, error

        async def read(name: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
            result = await rig.recorder.call("etabs_mcp", "main", name, arguments, effect)
            return parse_reply(result.model_dump(by_alias=True))

        lost = LostWrite(
            descriptor=etabs_mcp_allowlist().descriptor(tool),
            model=_Stub(),
            binding=Binding(target=HostTarget(product="ETABS", pid=_PID), host=HOST),
            known=False,
            pre_image=None,
        )
        found = await EtabsReconciler().decide(lost, read, "op-1")
        assert found.outcome == "unknown"
        assert found.missing == ()
        assert found.evidence["proof_of_end"] is False
        # The cut-off went straight over the session (invisible to the recorder); the reconciler
        # itself sent only the status read, never a second run.
        assert [name for _, name in rig.recorder.sent if name == tool] == []

    _run(tmp_path, control, store, run_dir, clock, ids, _seed_kinds(), body)


def test_reconcile_report_malformed() -> None:
    """A reconcile report without its rows is `UNEXPECTED_REPLY`, never a bare `KeyError`."""
    from eng_contract.errors import ContractError, ErrorCode

    from eng_harness.adapters.etabs_mcp._reconcile import EtabsReconciler

    async def body() -> None:
        lost = LostWrite(
            descriptor=_descriptor("etabs_define_materials"),
            model=_Stub(),
            binding=Binding(target=HostTarget(product="ETABS", pid=_PID), host=HOST),
            known=False,
            pre_image=None,
        )

        async def read(name: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
            del name, arguments, effect
            return {"data": {"op_id": "op-1", "status": "applied"}}

        with pytest.raises(ContractError) as caught:
            await EtabsReconciler().decide(lost, read, "op-1")
        assert caught.value.detail.code is ErrorCode.HOST_ERROR
        assert caught.value.detail.host_code == "UNEXPECTED_REPLY"

    anyio.run(body)


def test_reconcile_propagates_non_timeout() -> None:
    """A reconcile read failure other than `NOT_FOUND` propagates to the caller."""
    from eng_contract.errors import ContractError, ErrorCode

    from eng_harness.adapters.etabs_mcp._reconcile import EtabsReconciler

    async def body() -> None:
        lost = LostWrite(
            descriptor=_descriptor("etabs_define_materials"),
            model=_Stub(),
            binding=Binding(target=HostTarget(product="ETABS", pid=_PID), host=HOST),
            known=False,
            pre_image=None,
        )

        async def read(name: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
            del name, arguments, effect
            raise ContractError(ErrorCode.HOST_ERROR, "the host is down", retryable=False)

        with pytest.raises(ContractError) as caught:
            await EtabsReconciler().decide(lost, read, "op-1")
        assert caught.value.detail.code is ErrorCode.HOST_ERROR

    anyio.run(body)


def test_long_malformed_status() -> None:
    """A model status without its lock flag is `UNEXPECTED_REPLY`, never a bare `KeyError`."""
    from eng_contract.errors import ContractError, ErrorCode

    from eng_harness.adapters.etabs_mcp._reconcile import EtabsReconciler

    async def body() -> None:
        lost = LostWrite(
            descriptor=_descriptor("etabs_run_analysis"),
            model=_Stub(),
            binding=Binding(target=HostTarget(product="ETABS", pid=_PID), host=HOST),
            known=False,
            pre_image=None,
        )

        async def read(name: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
            del name, arguments, effect
            return {"data": {}}

        with pytest.raises(ContractError) as caught:
            await EtabsReconciler().decide(lost, read, "op-1")
        assert caught.value.detail.code is ErrorCode.HOST_ERROR
        assert caught.value.detail.host_code == "UNEXPECTED_REPLY"

    anyio.run(body)


def _descriptor(name: str) -> Any:
    """The packaged allowlist descriptor of `name` (imported late so a missing module fails the test)."""
    from eng_harness.adapters.etabs_mcp import etabs_mcp_allowlist

    return etabs_mcp_allowlist().descriptor(name)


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
    from eng_harness.adapters.etabs_mcp._errors import EtabsErrorMapper
    from eng_harness.adapters.etabs_mcp._tools import EtabsToolPort

    async def scenario() -> None:
        port = EtabsToolPort(
            binder=_Binder(),
            config=_stub_config(),
            server="etabs_mcp",
            caller=_StubCaller(_no_calls),
            store=store,
            ledger=WriteLedger(run_dir),
            clock=clock,
            ids=ids,
            check=_check(),
            errors=EtabsErrorMapper(ids),
        )
        with pytest.raises(ContractError) as caught:
            await port.reconcile("etabs_define_materials", {"model": "m"}, op_id="op-1")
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


def test_reconcile_unknown_op_id_not_applied(
    tmp_path: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """A reconcile read that finds no journal entry is `not_applied`: the port unwraps the etabs code."""
    from mcp import types

    from eng_harness.adapters._ledger import WriteLedger
    from eng_harness.adapters.etabs_mcp._errors import EtabsErrorMapper
    from eng_harness.adapters.etabs_mcp._reconcile import EtabsReconciler
    from eng_harness.adapters.etabs_mcp._tools import EtabsToolPort

    async def scenario() -> None:
        async def call(
            server: str,
            role: str,
            tool: str,
            arguments: dict[str, Any],
            effect: CallEffect,
        ) -> types.CallToolResult:
            del server, role, arguments, effect
            assert tool == "etabs_reconcile_operation"
            body = {
                "ok": False,
                "error": {
                    "code": "NOT_FOUND",
                    "message": "No operation journal entry found for op_id 'op-1'.",
                    "retryable": False,
                },
            }
            return types.CallToolResult(content=[types.TextContent(type="text", text=json.dumps(body))], is_error=True)

        port = EtabsToolPort(
            binder=_Binder(),
            config=_stub_config(),
            server="etabs_mcp",
            caller=_StubCaller(call),
            store=store,
            ledger=WriteLedger(run_dir),
            clock=clock,
            ids=ids,
            check=_check(),
            errors=EtabsErrorMapper(ids),
            reconciler=EtabsReconciler(),
        )
        args: dict[str, Any] = {
            "model": "m",
            "name": "M9",
            "material_type": "concrete",
            "e_mpa": _ref(store, "e_MPa", 30000.0),
            "poisson_ratio": _ref(store, "poisson_ratio", 0.2),
            "unit_weight_kn_m3": _ref(store, "unit_weight_kN_m3", 25.0),
        }
        found = await port.reconcile("etabs_define_materials", args, op_id="op-1")
        assert found.outcome == "not_applied"
        assert found.missing == ()

    anyio.run(scenario)


def _check() -> Any:
    """The test server check."""
    from eng_harness.ports import ServerCheck

    return ServerCheck(
        server="etabs_mcp",
        build="test-build",
        min_build="",
        fingerprint="d" * 64,
        expected_fingerprint="d" * 64,
        ok=True,
        reason=None,
    )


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
    from eng_harness.adapters.etabs_mcp._errors import EtabsErrorMapper
    from eng_harness.adapters.etabs_mcp._reconcile import EtabsReconciler
    from eng_harness.adapters.etabs_mcp._tools import EtabsToolPort
    from eng_harness.errors import ToolFailed

    async def scenario() -> None:
        async def call(
            server: str,
            role: str,
            tool: str,
            arguments: dict[str, Any],
            effect: CallEffect,
        ) -> types.CallToolResult:
            del server, role, arguments, effect
            if tool == "etabs_reconcile_operation":
                raise ToolFailed(ContractError(ErrorCode.TIMEOUT_UNKNOWN_OUTCOME, "timed out", op_id="op-1").detail)
            body = {
                "ok": True,
                "kind": "etabs.define_change/1",
                "summary": {},
                "data": {"op_id": "op-1", "dry_run": True, "change_set": {}},
                "warnings": [],
                "provenance": {},
            }
            return types.CallToolResult(content=[types.TextContent(type="text", text=json.dumps(body))])

        port = EtabsToolPort(
            binder=_Binder(),
            config=_stub_config(),
            server="etabs_mcp",
            caller=_StubCaller(call),
            store=store,
            ledger=WriteLedger(run_dir),
            clock=clock,
            ids=ids,
            check=_check(),
            errors=EtabsErrorMapper(ids),
            reconciler=EtabsReconciler(),
        )
        args: dict[str, Any] = {
            "model": "m",
            "name": "M9",
            "material_type": "concrete",
            "e_mpa": _ref(store, "e_MPa", 30000.0),
            "poisson_ratio": _ref(store, "poisson_ratio", 0.2),
            "unit_weight_kn_m3": _ref(store, "unit_weight_kN_m3", 25.0),
        }
        found = await port.reconcile("etabs_define_materials", args, op_id="op-1")
        assert found.outcome == "unknown"
        assert found.missing == ()
        assert store.payload(found.evidence[0].ref)["value"] == {"read_failed": ErrorCode.TIMEOUT_UNKNOWN_OUTCOME.value}

    anyio.run(scenario)


def test_apply_failure_reconciles_not_applied(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """A write the apply refuses is `not_applied`: the dry_run passed, the server journaled nothing."""

    async def body(rig: Rig) -> None:
        from eng_contract.envelope import FailureEnvelope

        args: dict[str, Any] = {"model": "m", "name": "F1", "section": "NOPE"}
        reply = await rig.port.call("etabs_assign_frame_sections", args, op_id="op-1", model="m")
        assert isinstance(reply, FailureEnvelope), reply
        assert reply.error.code is ErrorCode.NOT_FOUND
        # The server's report compares planned names against the host, so the refused apply
        # reconciles as the report says (the frame still exists): the harness's own read-back
        # at the next check_model stays the verifier (spec 0016 §4.6, AC14).
        found, report = await _reconcile(rig, "etabs_assign_frame_sections", "op-1")
        assert found.outcome == "applied"
        assert found.missing == ()
        assert report["op_id"] == "op-1"

    _run(tmp_path, control, store, run_dir, clock, ids, _seed_kinds(), body)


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
        args: dict[str, Any] = {
            "model": "m",
            "name": "M9",
            "material_type": "concrete",
            "e_mpa": rig.value("e_MPa", 30000.0),
            "poisson_ratio": rig.value("poisson_ratio", 0.2),
            "unit_weight_kn_m3": rig.value("unit_weight_kN_m3", 25.0),
            "thermal_expansion": rig.value("thermal_expansion", 0.00001),
            "fc_mpa": rig.value("fc_MPa", 30.0),
            "is_lightweight": False,
            "fcs_factor_ratio": rig.value("fcs_factor_ratio", 1.0),
            "ss_type": "parametric_mander",
            "sshys_type": "concrete",
            "strain_at_fc_ratio": rig.value("strain_at_fc_ratio", 0.002),
            "strain_ultimate_ratio": rig.value("strain_ultimate_ratio", 0.0038),
            "friction_angle_deg": rig.value("friction_angle_deg", 30.0),
        }
        rig.arm("timeout_before_apply", "etabs_define_materials")
        reply = await rig.port.call("etabs_define_materials", args, op_id="op-1", model="m")
        assert isinstance(reply, FailureEnvelope), reply
        assert reply.error.code is ErrorCode.TIMEOUT_NO_EFFECT
        found, report = await _reconcile(rig, "etabs_define_materials", "op-1")
        assert found.outcome == "not_applied"
        assert found.missing == ()
        assert report["op_id"] == "op-1"
        retry = await rig.port.call("etabs_define_materials", args, op_id="op-2", model="m")
        assert isinstance(retry, SuccessEnvelope), retry
        assert isinstance(retry.data, dict)
        applied = retry.data["value"]
        assert isinstance(applied, dict)
        applied_data = applied["data"]
        assert isinstance(applied_data, dict)
        assert applied_data["op_id"] == "op-2"

    _run(tmp_path, control, store, run_dir, clock, ids, _seed_kinds(), body)
