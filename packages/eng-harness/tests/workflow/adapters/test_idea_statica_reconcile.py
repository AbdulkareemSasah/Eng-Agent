"""IDEA StatiCa reconciliation by reading on the synthetic fake (plan 0020 T8b; spec 0020 AC11, AC15).

A lost write is decided by the `idea_reconcile_operation` probe as evidence plus the harness read-back
(authoritative for load effects within the caller tolerance); `unknown` never re-sends and leaves the host
wedged. A lost calculation stays `unknown` without a re-run and is decided by a status read. The fake
wedges exactly one following host call after each timeout fault (status reads never consume it), which
the reconciler's single wedged retry absorbs. The fake runs as a real process through `ServerManager`
and the shared launcher; a stub-`HostRead` test covers the tool-port-shaped reconciler class.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.params import ParamModel
from fakes.idea_statica.launch import SERVER, config, control, manager, set_faults, wrapper

from eng_harness.adapters._args import HostTarget
from eng_harness.adapters._errors import HostHealth
from eng_harness.adapters._toolport import Binding, LostWrite
from eng_harness.adapters.idea_statica_mcp import idea_statica_mcp_allowlist
from eng_harness.adapters.idea_statica_mcp._calculate import run_calculation
from eng_harness.adapters.idea_statica_mcp._errors import apply_timeout, parse_idea_statica_error_reply
from eng_harness.adapters.idea_statica_mcp._reconcile import (
    LOAD_EFFECTS_TOOL,
    IdeaStaticaReconciler,
    reconcile_calculation,
    reconcile_write,
)
from eng_harness.servers import CallEffect

from .test_idea_statica_calculate import GUID, CountingCaller, _mapper, _open

HOST_KEY = "idea"


def _item(name: str, **values: float) -> dict[str, Any]:
    base: dict[str, Any] = {
        "connection_id": GUID,
        "load_effect_name": name,
        "member_id": 1,
        "position": 0,
        "n_kN": 1.0,
        "qy_kN": 2.0,
        "qz_kN": 3.0,
        "mx_kNm": 4.0,
        "my_kNm": 5.0,
        "mz_kNm": 6.0,
    }
    base.update(values)
    return base


ITEM_A = _item("synthetic-load-a")
ITEM_B = _item("synthetic-load-b", n_kN=10.0, qy_kN=20.0, qz_kN=30.0, mx_kNm=40.0, my_kNm=50.0, mz_kNm=60.0)


async def _lost_load_write(caller: CountingCaller, ctl: Path, fault: str, op_id: str = "op-lost") -> None:
    """Send the two load effects under a timeout fault; assert the lost-write envelope."""
    set_faults(ctl, [{"fault": fault, "tool": LOAD_EFFECTS_TOOL}])
    result = await caller.call(
        SERVER, "main", LOAD_EFFECTS_TOOL, {"items": [ITEM_A, ITEM_B], "op_id": op_id}, CallEffect.WRITE
    )
    assert result.is_error is True
    reply = parse_idea_statica_error_reply(result.model_dump(by_alias=True))
    assert reply is not None
    detail = _mapper().map(reply, effect=CallEffect.WRITE, tool=LOAD_EFFECTS_TOOL, op_id=op_id)
    assert detail.code is ErrorCode.TIMEOUT_UNKNOWN_OUTCOME
    assert detail.op_id == op_id


def test_calculate_unknown_no_rerun(tmp_path: Path) -> None:
    """AC11: a lost calculation is `unknown` until a status read decides it; never re-run automatically."""
    ctl = control(tmp_path, [])
    cfg = config(ctl, wrapper(tmp_path), "rest")
    health = HostHealth()

    async def body() -> None:
        async with manager(cfg, tmp_path) as mgr:
            caller = CountingCaller(mgr)
            await _open(caller, tmp_path)
            set_faults(ctl, [{"fault": "calculation_timeout", "tool": "idea_run_calculation"}])
            with pytest.raises(ContractError) as caught:
                await run_calculation(
                    caller,
                    server=SERVER,
                    role="main",
                    mapper=_mapper(),
                    design_code="synthetic",
                    route="rest",
                    load_map_confirmed=True,
                    wait=True,
                    op_id="calc-1",
                    health=health,
                    host_key=HOST_KEY,
                )
            assert caught.value.detail.code is ErrorCode.TIMEOUT_NO_EFFECT
            assert health.wedged(HOST_KEY) == "calc-1"

            decision = await reconcile_calculation(
                caller,
                server=SERVER,
                role="main",
                mapper=_mapper(),
                design_code="synthetic",
                route="rest",
                load_map_confirmed=True,
                op_id="calc-1",
                health=health,
                host_key=HOST_KEY,
            )
            assert decision.outcome == "unknown"
            assert decision.results is None
            assert decision.status is not None
            assert decision.status.analysis_current is False
            assert health.wedged(HOST_KEY) == "calc-1"  # still undecided, still wedged
            assert caller.tools().count("idea_run_calculation") == 1  # never re-run by the adapter

            # The fake wedges exactly one following host call; a status read does not consume it.
            wedged = await caller.call(SERVER, "main", "idea_list_connections", {}, CallEffect.READ)
            assert wedged.is_error is True

            # The engineer's own later run (not an adapter re-run) completes it; a status read decides.
            done = await run_calculation(
                caller,
                server=SERVER,
                role="main",
                mapper=_mapper(),
                design_code="synthetic",
                route="rest",
                load_map_confirmed=True,
                wait=True,
                op_id="calc-1",
                health=health,
                host_key=HOST_KEY,
            )
            assert done.verdicts.verdicts
            decided = await reconcile_calculation(
                caller,
                server=SERVER,
                role="main",
                mapper=_mapper(),
                design_code="synthetic",
                route="rest",
                load_map_confirmed=True,
                op_id="calc-1",
                health=health,
                host_key=HOST_KEY,
            )
            assert decided.outcome == "completed"
            assert decided.results is not None
            assert decided.results.verdicts.verdicts
            assert health.wedged(HOST_KEY) is None
            assert caller.tools().count("idea_run_calculation") == 2  # the second is the manual one above

    anyio.run(body)


# (fault, seed A present, read-back fault, expected outcome, expected missing)
CASES = [
    ("timeout_before_apply", False, False, "not_applied", ("synthetic-load-a", "synthetic-load-b")),
    ("timeout_after_apply", False, False, "applied", ()),
    ("timeout_before_apply", True, False, "partial", ("synthetic-load-b",)),
    ("timeout_after_apply", False, True, "unknown", ()),
]


@pytest.mark.parametrize(("fault", "seed_a", "readback_fault", "expected", "missing"), CASES)
def test_set_load_effects_outcomes(
    tmp_path: Path, fault: str, seed_a: bool, readback_fault: bool, expected: str, missing: tuple[str, ...]
) -> None:
    """AC15: probe plus harness read-back decide applied/partial/not_applied; unknown never re-sends."""
    seed = {"loads": [ITEM_A]} if seed_a else {}
    ctl = control(tmp_path, [], seed)
    cfg = config(ctl, wrapper(tmp_path), "rest")
    health = HostHealth()

    async def body() -> None:
        async with manager(cfg, tmp_path) as mgr:
            caller = CountingCaller(mgr)
            await _open(caller, tmp_path)
            await _lost_load_write(caller, ctl, fault)
            apply_timeout(health, HOST_KEY, tool=LOAD_EFFECTS_TOOL, effect=CallEffect.WRITE, op_id="op-lost")
            if readback_fault:
                set_faults(ctl, [{"fault": "read_timeout", "tool": "idea_list_load_effects"}])
            decision = await reconcile_write(
                caller,
                server=SERVER,
                role="main",
                mapper=_mapper(),
                tool=LOAD_EFFECTS_TOOL,
                op_id="op-lost",
                sent_effects=[ITEM_A, ITEM_B],
                tolerance_ratio=0.0,
                health=health,
                host_key=HOST_KEY,
            )
            assert decision.outcome == expected, decision.evidence
            assert decision.missing == missing
            assert decision.evidence["op_id"] == "op-lost"
            if expected == "partial":
                # The seeded A is read back but was never applied under op-lost: the probe says
                # not_applied while the authoritative read-back finds A present and B missing.
                probe = decision.evidence["probe"]
                assert isinstance(probe, dict)
                assert probe["verdict"] == "not_applied"
            if expected == "unknown":
                assert health.wedged(HOST_KEY) == "op-lost"  # undecided: the host stays wedged
            else:
                assert health.wedged(HOST_KEY) is None  # decided: the host is free
            assert caller.tools().count(LOAD_EFFECTS_TOOL) == 1  # unknown (and every outcome) never re-sends
            assert "idea_reconcile_operation" in caller.tools()

    anyio.run(body)


def test_reconcile_write_rejects_negative_tolerance(tmp_path: Path) -> None:
    """A negative caller tolerance is a programming error, never silently used."""

    async def body() -> None:
        with pytest.raises(ValueError, match="tolerance"):
            await reconcile_write(
                CountingCaller(None),
                server=SERVER,
                role="main",
                mapper=_mapper(),
                tool=LOAD_EFFECTS_TOOL,
                op_id="op-lost",
                sent_effects=[ITEM_A],
                tolerance_ratio=-0.1,
            )

    anyio.run(body)


class _StubModel(ParamModel):
    """A canonical-model stand-in carrying the sent items for the reconciler-class test."""

    items: list[dict[str, Any]]


def _envelope(data: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, "kind": "synthetic", "summary": {}, "data": data, "complete": True, "warnings": []}


def test_reconciler_class_decides_from_read_back() -> None:
    """The tool-port-shaped reconciler: probe evidence in, read-back decision out, no re-send."""

    async def body() -> None:
        sent: list[str] = []

        async def read(tool: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
            del effect
            sent.append(tool)
            if tool == "idea_reconcile_operation":
                return _envelope(
                    {
                        "op_id": arguments["op_id"],
                        "tool": LOAD_EFFECTS_TOOL,
                        "verdict": "applied",
                        "found_ids": ["synthetic-load-a"],
                        "missing_ids": [],
                        "evidence": {"source": "oplog"},
                        "model_revision": 1,
                    }
                )
            if tool == "idea_list_load_effects":
                return _envelope(
                    {
                        "items": [
                            {
                                "name": "synthetic-load-a",
                                "id": None,
                                "active": True,
                                "segments": [
                                    {
                                        "member_id": 1,
                                        "position": 0,
                                        "nx_kN": 1.0,
                                        "vy_kN": 2.0,
                                        "vz_kN": 3.0,
                                        "mx_kNm": 4.0,
                                        "my_kNm": 5.0,
                                        "mz_kNm": 6.0,
                                    }
                                ],
                                "connection_id": GUID,
                                "connection_name": "synthetic-connection",
                                "segment_count": 1,
                            }
                        ],
                        "total": 1,
                        "offset": 0,
                        "limit": 200,
                        "has_more": False,
                    }
                )
            raise AssertionError(f"unexpected read {tool}")

        lost = LostWrite(
            descriptor=idea_statica_mcp_allowlist().descriptor(LOAD_EFFECTS_TOOL),
            model=_StubModel(items=[ITEM_A]),
            binding=Binding(target=HostTarget(product="IDEA", pid=4242)),
            known=False,
            pre_image=None,
        )
        decision = await IdeaStaticaReconciler(
            server=SERVER, role="main", mapper=_mapper(), tolerance_ratio=0.0
        ).decide(lost, read, "op-lost")
        assert decision.outcome == "applied"
        probe = decision.evidence["probe"]
        assert isinstance(probe, dict)
        assert probe["verdict"] == "applied"
        assert sent == ["idea_reconcile_operation", "idea_list_load_effects"]  # reads only, never a re-send

    anyio.run(body)
